"""Stage relocatable runtimes. Only the build machine needs the source installation."""
import csv
import hashlib
import json
import os
import shutil
import sys
import tarfile
import zipfile
from pathlib import Path, PurePosixPath

from runtime_assets import CACHE, ROOT, LOCK

host = Path(os.environ.get('MAAC_HOST', ROOT.parent/'Multi-Auto-Clip/runtime/host13'))
skill = Path(os.environ.get('SHORT_SKILL',Path.home()/'.codex/skills/short-download-skill'))
stage = ROOT/'.build/runtime'
site = host/'runtime/python-a/Lib/site-packages'
skip = shutil.ignore_patterns('__pycache__','*.pyc','*.pyo','.git','.env*','*.log','direct_url.json',
                              'pip','pip-*.dist-info','Scripts','ruff*','pytest*','_pytest','*.mp4','*.mkv')

def copy(src, dst):
    if src.is_dir():
        shutil.copytree(src, dst, ignore=skip, dirs_exist_ok=True, copy_function=shutil.copyfile)
    else:
        dst.parent.mkdir(parents=True,exist_ok=True)
        shutil.copyfile(src,dst)

def put(dst,data):
    dst.parent.mkdir(parents=True,exist_ok=True)
    dst.write_bytes(data)

def extract(z,root):
    for item in z.infolist():
        if item.is_dir(): continue
        name = item.filename
        if '..' in PurePosixPath(name).parts or name.startswith('/'): raise ValueError(name)
        put(root/name,z.read(item))

def native(arch):
    dest=stage/arch
    win=arch=='win32-x64'
    machine='win' if win else arch.split('-')[1]
    lib=dest/'python'/('Lib' if win else 'lib/python3.11')/'site-packages'
    if win:
        copy(host/'runtime/python311',dest/'python')
        copy(site,lib)
        for name in ('ffmpeg.exe','ffprobe.exe'):
            copy(host/'tools'/name,dest/'bin'/name)
        # Paddle uses a different NumPy ABI. Keep it in its own full interpreter.
        ocr=dest/'.cache/hive-ocr'
        copy(host/'runtime/python311',ocr)
        copy(host/'.cache/hive-ocr/Lib/site-packages',ocr/'Lib/site-packages')
        copy(host/'.cache/hive-ocr/models',ocr/'models')
    else:
        # Reuse only universal distributions from the deployed CPython 3.11 environment.
        for meta in site.glob('*.dist-info'):
            if 'none-any' not in (meta/'WHEEL').read_text() or meta.name.startswith(('pytest','pluggy','iniconfig','colorama')): continue
            for line in csv.reader((meta/'RECORD').read_text(encoding='utf8').splitlines()):
                p=PurePosixPath(line[0])
                if '..' in p.parts or p.is_absolute() or p.suffix in ('.pyc','.exe') or p.name=='direct_url.json':continue
                if (site/p).is_file(): copy(site/p,lib/p)
    copy(ROOT/'.build/yc-lib' if (ROOT/'.build/yc-lib').exists() else skill/'.local/yc-lib',lib)
    for name, spec in json.loads(LOCK.read_text()).items():
        if spec['arch'] not in (machine,'both') or win and spec['arch']!='win':continue
        src=CACHE/name
        if hashlib.sha256(src.read_bytes()).hexdigest()!=spec['sha256']:raise ValueError(name)
        if name.startswith('cpython-'):
            with tarfile.open(src) as tar:
                for entry in tar:
                    if not entry.isfile() or not entry.name.startswith(('python/lib/', 'python/bin/python3.11','python/licenses/')): continue
                    if '/site-packages/' in entry.name or '..' in PurePosixPath(entry.name).parts:continue
                    put(dest/entry.name,tar.extractfile(entry).read())
        elif name=='ffprobe-arm64.tgz':
            with tarfile.open(src) as tar:
                put(dest/'bin/ffprobe',tar.extractfile('package/ffprobe').read())
                for n in tar.getnames():
                    if 'license' in n.lower():put(dest/'licenses/ffprobe.txt',tar.extractfile(n).read())
        else:
            with zipfile.ZipFile(src) as z:
                if name.startswith(('ffmpeg_binaries','imageio_ffmpeg')):
                    for f in z.namelist():
                        if '/binaries/ffmpeg' in f:put(dest/'bin/ffmpeg',z.read(f))
                        if '/binaries/ffprobe' in f:put(dest/'bin/ffprobe',z.read(f))
                        if '/LICENSE' in f:put(dest/'licenses/ffmpeg.txt',z.read(f))
                else:extract(z,lib)
    print(arch,'staged',flush=True)

if __name__=='__main__':
    models=host/'.cache/models'
    for name in ('silero_vad.onnx','faster-whisper-base.en/config.json','faster-whisper-base.en/model.bin',
                 'faster-whisper-base.en/tokenizer.json','faster-whisper-base.en/vocabulary.txt'):
        copy(models/name,stage/'common/.cache/models'/name)
    for arch in sys.argv[1:] or ['win32-x64','darwin-arm64','darwin-x64']:native(arch)
