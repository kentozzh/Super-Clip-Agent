"""Portable packaging. Preserve macOS file modes and framework symlinks."""
import ctypes as ct
import hashlib
import json
import shutil
import plistlib
import struct
import sys
import zipfile
from pathlib import Path
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
DIST = ROOT / 'dist'
CACHE = ROOT / '.build'
VERSION = '45.8.3'
NAME = 'Super Clip'
RELEASE = json.loads((ROOT/'package.json').read_text('utf8'))['version']
DOCS = {
    'README.md': 'README.md',
    'README-zh.md': 'README-zh.md',
    '使用说明.md': 'README-zh.md',
    'LICENSE': 'LICENSE',
    'config/yc-schema.example.json': 'config/yc-schema.example.json',
}
APP = [ROOT/'package.json', *(ROOT/'src'/(n+'.cjs') for n in ('main','preload','agent','download','local','planner')),
       *(p for p in sorted((ROOT/'kernels').rglob('*')) if p.is_file() and p.suffix in ('.py','.mjs','.js','.json','.md','.webp','.css','.html')
         and not {'tests','.local','.super-clip'} & set(p.parts) and not p.name.lower().endswith(('.local.json','yc-schema.json'))),
       *(p for p in sorted((ROOT/'ui').iterdir()) if p.is_file() and p.suffix in ('.html','.js','.css','.svg','.png'))]
DIST.mkdir(exist_ok=True)
icon = Image.open(ROOT/'ui/icon.png')
icon.save(CACHE/'icon.ico',sizes=[(i,i) for i in (16,24,32,48,64,128,256)])
icon.save(CACHE/'icon.icns',format='ICNS')

def winicon(exe):
    dll = ct.WinDLL('kernel32',use_last_error=True)
    begin, update, end = dll.BeginUpdateResourceW, dll.UpdateResourceW, dll.EndUpdateResourceW
    P,I = ct.c_void_p,ct.c_int
    begin.argtypes,begin.restype = (ct.c_wchar_p,I),P
    update.argtypes = (P,P,P,ct.c_ushort,P,ct.c_uint)
    end.argtypes = (P,I)
    h = begin(str(exe),False)
    if not h:
        raise ct.WinError(ct.get_last_error())
    def put(t,n,data):
        if not update(h,t,n,1033,data,len(data)):
            raise ct.WinError(ct.get_last_error())
    blob = (CACHE/'icon.ico').read_bytes()
    group = blob[:6]
    try:
        for i in range(struct.unpack_from('<H',blob,4)[0]):
            pos = 6 + 16*i
            size,offset = struct.unpack_from('<II',blob,pos+8)
            group += blob[pos:pos+12]+struct.pack('<H',i+1)
            put(3,i+1,blob[offset:offset+size])
        put(14,1,group)
    except Exception:
        end(h,True)
        raise
    if not end(h,False):
        raise ct.WinError(ct.get_last_error())

def add_runtime(writer,arch,prefix):
    seen=set()
    for tree in (CACHE/'runtime/common',CACHE/'runtime'/arch):
        for f in sorted(tree.rglob('*')):
            if not f.is_file():continue
            rel=f.relative_to(tree).as_posix()
            if rel in seen:continue
            if set(f.parts)&{'__pycache__','.local','.git'} or f.suffix in ('.pyc','.dpapi','.sqlite3','.log','.mp4') or f.name.startswith('.env'):continue
            seen.add(rel)
            item=zipfile.ZipInfo(prefix+rel)
            item.create_system=3
            executable=rel.startswith(('bin/','python/bin/')) or rel.endswith(('.so','.dylib'))
            item.external_attr=(0o100755 if executable else 0o100644)<<16
            item.compress_type=zipfile.ZIP_DEFLATED
            item._compresslevel=2
            with f.open('rb') as source,writer.open(item,'w') as dest:
                shutil.copyfileobj(source,dest,1024*1024)
    exe='.exe' if arch=='win32-x64' else ''
    if not {'bin/ffmpeg'+exe,'bin/ffprobe'+exe,'.cache/models/faster-whisper-base.en/model.bin',
            'python/python.exe' if exe else 'python/bin/python3.11'}<=seen:raise RuntimeError('missing runtime assets')

def build(arch):
    win=arch=='win32-x64'
    name=f'electron-v{VERSION}-{arch}.zip'
    src=CACHE/name
    lines=(CACHE/'checksums.txt').read_text().splitlines()
    digest=next(line.split()[0] for line in lines if line.endswith('*'+name))
    if hashlib.sha256(src.read_bytes()).hexdigest()!=digest:
        raise ValueError('Electron checksum mismatch')
    target=DIST/(f'SuperClip-{RELEASE}-'+arch.replace('darwin','macOS').replace('win32','Windows')+'.zip')
    prefix='SuperClip/' if win else ''
    appdir=prefix+'resources/app/' if win else NAME+'.app/Contents/Resources/app/'
    archive=CACHE/(arch+'-base.zip' if win else f'{arch}-{RELEASE}-base.zip')
    if not archive.exists() or '--fresh' in sys.argv:
      with zipfile.ZipFile(src) as reader,zipfile.ZipFile(archive,'w',zipfile.ZIP_DEFLATED,compresslevel=3) as writer:
        for member in reader.infolist():
            old=member.filename
            if old.endswith('/default_app.asar') or old=='version':
                continue
            data=reader.read(member)
            new=prefix+old.replace('Electron.app/',NAME+'.app/',1)
            if win and old=='electron.exe':
                exe=CACHE/'Super Clip.exe'
                exe.write_bytes(data)
                winicon(exe)
                data=exe.read_bytes()
                new=prefix+exe.name
            elif old=='Electron.app/Contents/Info.plist':
                info=plistlib.loads(data)
                info.update(CFBundleName=NAME,CFBundleDisplayName=NAME,CFBundleIdentifier='studio.superclip.agent',
                            CFBundleVersion=RELEASE,CFBundleShortVersionString=RELEASE,
                            LSMinimumSystemVersion='14.0', LSApplicationCategoryType='public.app-category.video')
                info.pop('ElectronAsarIntegrity',None)
                data=plistlib.dumps(info)
            elif old=='Electron.app/Contents/Resources/electron.icns':
                data=(CACHE/'icon.icns').read_bytes()
            member.filename=new
            writer.writestr(member,data)
        add_runtime(writer,arch,appdir[:-4]+'runtime/')
    shutil.copyfile(archive,target)
    with zipfile.ZipFile(target,'a',zipfile.ZIP_DEFLATED,compresslevel=5) as writer:
        for file in APP:
            writer.write(file,appdir+file.relative_to(ROOT).as_posix())
        for name, source in DOCS.items():
            writer.write(ROOT/source, prefix+name)
    with zipfile.ZipFile(target) as z:
        assert z.testzip() is None
        assert appdir+'src/main.cjs' in z.namelist()
        assert not any('/.local/' in x or '/.hallmark/' in x for x in z.namelist())
        if win:
            folder=DIST/RELEASE
            for member in z.infolist():
                if '/resources/app/' in member.filename or member.filename.removeprefix(prefix) in DOCS or not (folder/member.filename).exists() or '--fresh' in sys.argv:
                    z.extract(member,folder)
        else:
            assert z.getinfo(NAME+'.app/Contents/MacOS/Electron').external_attr>>16 & 0o111
            assert any((x.external_attr>>16)&0o170000==0o120000 for x in z.infolist())
    print(target,target.stat().st_size,flush=True)

for arch in [a for a in sys.argv[1:] if a!='--fresh'] or ['win32-x64','darwin-arm64','darwin-x64']:
    build(arch)
(DIST/'SHA256SUMS.txt').write_text(''.join(hashlib.sha256(p.read_bytes()).hexdigest()+'  '+p.name+'\n'
                                         for p in sorted(DIST.glob('SuperClip-*.zip'))))
