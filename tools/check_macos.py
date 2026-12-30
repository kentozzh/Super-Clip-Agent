"""Check Mach-O slice, minimum OS and non-system dependency names from a Windows build host."""
import struct
from pathlib import Path
from collections import Counter

base=Path(__file__).resolve().parents[1]/'.build/runtime'
for arch,cpu in [('arm64',0x100000c),('x64',0x1000007)]:
    p=base/('darwin-'+arch)
    names={f.name for f in p.rglob('*') if f.is_file()}
    deps,versions=Counter(),Counter()
    for f in [*p.rglob('*.dylib'),*p.rglob('*.so'),p/'python/bin/python3.11',p/'bin/ffmpeg',p/'bin/ffprobe']:
        raw=f.read_bytes()
        if raw[:4]==b'\xca\xfe\xba\xbe':
            i=next(i for i in range(struct.unpack_from('>I',raw,4)[0]) if struct.unpack_from('>I',raw,8+20*i)[0]==cpu)
            raw=raw[struct.unpack_from('>I',raw,16+20*i)[0]:]
        assert struct.unpack_from('<II',raw)==(0xfeedfacf,cpu),f
        n=struct.unpack_from('<I',raw,16)[0]
        offset=32
        for i in range(n):
            cmd,size=struct.unpack_from('<II',raw,offset)
            if cmd in (0xc,0x80000018,0x8000001f):
                path=raw[offset+struct.unpack_from('<I',raw,offset+8)[0]:offset+size].split(b'\0')[0].decode()
                if not path.startswith(('/usr/lib/','/System/Library/')) and Path(path).name not in names:
                    deps[path]+=1
            if cmd in (0x32,0x24):
                v=struct.unpack_from('<I',raw,offset+(12 if cmd==0x32 else 8))[0]
                versions[(v>>16,(v>>8)&255)]+=1
            offset+=size
    print(arch,len(names),'native files',sum(versions.values()),'minOS',max(versions),'unresolved',deps)
    assert not deps
