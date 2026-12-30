"""Offline exercise of both native engines with the packaged interpreter and synthetic media."""
from pathlib import Path
import sys, os, subprocess, tempfile, json
from unittest.mock import patch
from contextlib import ExitStack

sys.path.insert(0, os.environ['PYTHONPATH'])
import worker
from auto_clip.jobs.store import JobStore, EpisodeUpload, ENHANCED_PIPELINE, OUTPUT_FIRST_PIPELINE
from auto_clip.media import boundaries
from faster_whisper import WhisperModel
from clipper import media, batch
from clipper.store import Store
from clipper.timeline import index_sources
from workbench.prefix import touches_opening
from workbench.portable import windows

assert not os.environ.get('DASHSCOPE_API_KEY')
worker.check()
cfg=worker.config()
asr=cfg.config.profiles['asr_default'].options.model_path
model=WhisperModel(str(asr),device='cpu',compute_type='int8',local_files_only=True)
assert model
import onnxruntime as ort
ort.InferenceSession(str(boundaries.DEFAULT_MODEL),providers=['CPUExecutionProvider'])
print('ASR and VAD weights loaded',flush=True)
if os.name=='nt' or sys.platform=='darwin':
    # Reproduce the actual depth and longest review name on both platforms.
    with tempfile.TemporaryDirectory() as spot:
        deep=Path(spot)/('p'*64)/'local-jobs'/('b'*36)
        deep.mkdir(parents=True)
        with worker.scratch_directory(deep,'highlights') as folder:
            review=Path(folder)/'highlights'/('b'*32)/('j'*32)/'work'/'tmp12345678'
            review.mkdir(parents=True)
            target=review/('fixed-'+'f'*64+'.mp4')
            assert Path(folder).parent==Path(tempfile.gettempdir()).resolve()
            if os.name=='nt':
                assert len(str(target).encode('utf-16-le'))//2 < 260
            staged=review/'.export-12345678.mp4'
            staged.write_bytes(b'test')
            staged.replace(target)
            assert target.read_bytes()==b'test'
        assert not Path(folder).exists()
if os.name=='nt':
    from auto_clip.enhanced import ocr
    subprocess.run([ocr._paths(None)[0],'-IB','-X','utf8','-c',
                    'import sys;sys.path.insert(0,sys.argv[1]); import ocr;ocr._engine()',
                    str(Path(ocr.__file__).parent)],check=True,timeout=90)
    print('Paddle OCR loaded',flush=True)

with tempfile.TemporaryDirectory() as folder, ExitStack() as stack:
    work=Path(folder)
    files=[work/f'E{i:03}.mp4' for i in (1,2)]
    for i,f in enumerate(files):
        subprocess.run(['ffmpeg','-nostdin','-v','error','-f','lavfi','-i','testsrc2=size=180x320:rate=24',
            '-f','lavfi','-i',f'anullsrc=r={44100+i*3900}:cl=stereo','-t','21','-c:v','libx264',
            '-preset','ultrafast','-c:a','aac',f],check=True)
    store=JobStore(work/'mix')
    job=store.submit_uploads(tuple(EpisodeUpload(f'ep{i}',i,f.name,stack.enter_context(f.open('rb')))
        for i,f in enumerate(files,1)),cfg,pipeline=ENHANCED_PIPELINE if os.name=='nt' else OUTPUT_FIRST_PIPELINE)
    assert store.get(job).status=='queued' and windows(1,5,1)==[(1,4)]
    print('Mix submission accepted',flush=True)
    from datetime import datetime, timedelta, timezone
    from auto_clip.media.prepare import prepare_media
    from auto_clip.media.render import render_bundle_clip
    from auto_clip.models import BundleClipPolicy, BundleRenderMap, BundleRenderSegment
    from auto_clip.editing.output_first import EditPlan
    from auto_clip.media.timeline import fraction, rational
    deadline=datetime.now(timezone.utc)+timedelta(minutes=3)
    policy=BundleClipPolicy()
    inputs,segments={},[]
    for i,f in enumerate(files):
        key=f'ep{i+1}'
        src=inputs[key]=prepare_media(f,work/key,policy,deadline,output_first=True)
        tb=src.timeline.streams[0].original_time_base
        start=fraction(src.timeline.common_origin)+i
        segments.append(BundleRenderSegment(episode_id=key,episode_index=i+1,source_hash=src.source.sha256,
            source_start_ms=i*1000,source_end_ms=i*1000+4000,
            source_start_pts=rational(start/fraction(tb)),source_end_pts=rational((start+4)/fraction(tb)),
            source_time_base=tb,output_start_ms=i*4000,output_end_ms=i*4000+4000))
    plan=EditPlan(candidate_id='test',bundle_hash=store.get(job).bundle.bundle_hash,
                  render_map=BundleRenderMap(segments=tuple(segments)))
    mixed=render_bundle_clip(inputs,plan,policy,work/'renders',deadline,output_first=True)
    assert mixed.duration_ms==8000
    worker.export(mixed.media.path,work,'mix','validated-mix')
    clips=Store(work/'high')
    clips.create_batch([(f.name,stack.enter_context(f.open('rb'))) for f in files],{'highlight','prefixed'},1)
    item=clips.claim_next()
    print('High submission accepted',flush=True)
    timeline=index_sources(item.sources)
    assert touches_opening(timeline,0) and not touches_opening(timeline,16000)
    for v in ('highlight','prefixed'):
        out=work/(v+'.mp4')
        batch.render(item.sources,timeline,media.Span(16000,19500),out,variant=v)
        worker.export(out,work,v,'validated-'+v)
        assert out.stat().st_size>0
    print('Native renders and full decoding OK')
    # Supply a fixed offline nomination, retaining the native checkpoint, export,
    # guard, verification and receipt path. There is no API key or network call.
    def fixed_timeline(self):
        self.timeline=index_sources(self.sources)
    fixed=dict(start_ms=16000,end_ms=19500,first_episode=1,last_episode=1)
    out=work/'delivered'
    out.mkdir()
    with patch('clipper.model.QwenModel',return_value=object()), \
         patch.object(batch.Batch,'analyze',fixed_timeline), \
         patch.object(batch.Batch,'_decision',return_value=None), \
         patch.object(batch.Batch,'select',return_value=dict(highlights=[fixed],issues=[],shortage_reason='')):
        worker.highlights(dict(first=1,count=1,variants=['highlight','prefixed']),files,out,work/'offline')
    assert len(list(out.glob('*.mp4')))==2
