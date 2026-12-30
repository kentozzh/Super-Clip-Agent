"""Portable CLI for the bundled Multi-Auto-Clip engines. Jobs never listen on a port."""
import asyncio
import json
import os
import shutil
import sys
import subprocess
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory, gettempdir

ROOT = Path(__file__).resolve().parent
SETTINGS = json.loads((ROOT/'models.json').read_text('utf8'))
from workbench.portable import snapshot, windows
from workbench.prefix import install

def emit(**row):
    print(json.dumps(row, ensure_ascii=False), flush=True)

def config():
    return snapshot(SETTINGS['snapshot']).with_editing_strategy('enhanced' if os.name=='nt' else 'original')

def check():
    import av, cv2, onnxruntime, faster_whisper, pymysql
    from clipper.speech import _detector
    from clipper import batch
    from auto_clip.jobs import runner
    from auto_clip.providers.local_model import model_fingerprint
    cfg=config()
    _detector()
    model_fingerprint(cfg.config.profiles['asr_default'].options.model_path)
    assert Path('.cache/models/silero_vad.onnx').is_file()
    for tool in ('ffmpeg','ffprobe'):
        assert Path(shutil.which(tool)).resolve().parent==Path('bin').resolve()
        subprocess.run([tool,'-version'],check=True,stdout=subprocess.DEVNULL)
    if os.name=='nt':
        from auto_clip.enhanced import ocr
        assert ocr.model_key()!='unavailable'
    emit(ready=True, strategy=cfg.config.output.editing_strategy)

def export(src, folder, variant, label):
    # Only verified native outputs reach the public output directory.
    temp=folder/(label+'.partial')
    dest=folder/(label+'.mp4')
    if dest.exists():raise FileExistsError(label)
    shutil.copyfile(src,temp)
    try:
        subprocess.run(['ffmpeg','-v','error','-xerror','-nostdin','-i',str(temp),
                        '-map','0:v:0','-map','0:a:0','-f','null','-'],check=True)
        temp.replace(dest)
    finally:
        temp.unlink(missing_ok=True)
    emit(file=str(dest),variant=variant)

def mix(spec, files, out, work):
    from auto_clip.jobs.store import JobStore, EpisodeUpload, ENHANCED_PIPELINE, OUTPUT_FIRST_PIPELINE
    from auto_clip.jobs.runner import run_job
    from auto_clip.media.render import _ENCODER_ARGS
    _ENCODER_ARGS['libx264']=['-c:v','libx264','-preset','veryfast','-crf','20','-threads:v',str(min(6,os.cpu_count() or 1))]
    cfg=config()
    pipeline=ENHANCED_PIPELINE if cfg.config.output.editing_strategy=='enhanced' else OUTPUT_FIRST_PIPELINE
    store=JobStore(work/'mix')
    for left,right in windows(1,len(files),spec.get('count')):
        start=spec['first']+left-1
        last=spec['first']+right-1
        emit(progress=f'混剪第 {start} 至 {last} 集')
        with ExitStack() as stack:
            uploads=tuple(EpisodeUpload(f'ep{i}', i, f.name, stack.enter_context(f.open('rb')))
                          for i,f in enumerate(files[left-1:right],start))
            job=store.submit_uploads(uploads,cfg,pipeline=pipeline)
        result=asyncio.run(run_job(job,store))
        usage=store.history(limit=1,offset=0)['jobs'][0]['usage']
        emit(cost=usage.get('estimated_cost_cny'),state=result.status)
        if result.status=='succeeded':
            export(store.artifact_path(job,'clip.mp4'),out,'mix',f'混剪 第{start}-{last}集')
        elif result.status!='no_suitable_clip':
            emit(issue='混剪未完成，阶段 '+str(result.current_stage))
            break

def highlights(spec,files,out,work):
    from clipper import batch, media
    from clipper.model import QwenModel
    from clipper.store import Store
    install(batch,work,background=False)
    original=media.export
    def software(*args,**kwargs):
        kwargs['prefer_nvenc']=False
        return original(*args,**kwargs)
    media.export=batch.export=software
    store=Store(work/'highlights')
    emit(progress='正在分析和筛选高光')
    with ExitStack() as stack:
        batch_id=store.create_batch([(f.name,stack.enter_context(f.open('rb'))) for f in files],
                                    set(spec['variants']),spec['count'],first_index=spec['first'])
    job=store.claim_next()
    batch.run_batch(job,store,QwenModel())
    result=store.snapshot(batch_id)
    stats=result.get('timings',{})
    emit(cost=stats.get('model_cost',{}).get('estimated_cny'),state=result['state'],
         guard=stats.get('prefix_guard_ms'),skips=stats.get('opening_skips',0))
    if 'prefixed' in spec['variants'] and result.get('highlights') and stats.get('prefix_guard_ms')!=15000:
        raise RuntimeError('missing opening guard')
    for rank in range(1,spec['count']+1):
        for variant in spec['variants']:
            src=store.ready_output(job.id,variant,rank)
            label='高光接原片' if variant=='prefixed' else '独立高光'
            if src:export(src,out,variant,f'{label} {rank:02}')
    if result['state']!='completed':emit(issue='高光候选未通过审核或导出未完成')

def scratch_directory(work, action):
    if action=='highlights' and (os.name=='nt' or sys.platform=='darwin'):
        # Review paths include two UUIDs and a full digest. Resolve /var on
        # macOS so the store and the renderer use the same physical directory.
        encoding='utf-16-le' if os.name=='nt' else 'utf-8'
        work=min((Path(gettempdir()).resolve(),work.resolve()),key=lambda p:len(str(p).encode(encoding)))
    if os.name=='nt' and action=='highlights':
        longest=work/'tmp12345678'/'highlights'/('b'*32)/('j'*32)/'work'/'tmp12345678'/('fixed-'+'f'*64+'.mp4')
        if len(str(longest).encode('utf-16-le'))>=520:
            raise ValueError('Windows temporary directory too long')
    return TemporaryDirectory(dir=work,ignore_cleanup_errors=True)

def main():
    os.environ.update(QWEN_MODEL=SETTINGS['models']['model'],QWEN_REVIEW_MODEL=SETTINGS['models']['review_model'])
    spec=json.load(sys.stdin)
    if spec['action']=='check':return check()
    files=list(map(Path,spec['files']))
    out=Path(spec['out'])
    work=Path(spec['work'])
    out.mkdir(parents=True,exist_ok=True)
    work.mkdir(parents=True,exist_ok=True)
    # Each engine creates native input copies and intermediate encodes.
    # Keep original imports, verified deliveries and UI receipts outside scratch.
    try:
        scratch_dir=scratch_directory(work,spec['action'])
    except ValueError:
        emit(issue='Windows 临时目录过长，请将 TEMP 指向更短的可写路径后重试。')
        return
    with scratch_dir as scratch:
        if spec['action']=='mix':mix(spec,files,out,Path(scratch))
        elif spec['action']=='highlights':highlights(spec,files,out,Path(scratch))
        else:raise ValueError('unsupported mode')

if __name__=='__main__':
    main()
