"""Fetch only pinned, hash-checked build artifacts. No network at installation."""
import hashlib, json, time, urllib.request, urllib.error, http.client
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT/'.build/vendor'
LOCK = ROOT/'tools/runtime-lock.json'


def fetch(name, spec):
    file = CACHE/name
    file.parent.mkdir(parents=True, exist_ok=True)
    if file.exists() and hashlib.sha256(file.read_bytes()).hexdigest() == spec['sha256']:
        return file
    part = file.with_suffix(file.suffix+'.part')
    count, levels, limit = 0, [], None
    for retry in range(12):
        offset = part.stat().st_size if part.exists() else 0
        req = urllib.request.Request(spec['url'], headers={'Range': f'bytes={offset}-'} if offset else {})
        start = since = time.monotonic()
        size = 0
        try:
            with urllib.request.urlopen(req, timeout=45) as resp, part.open('ab' if offset and resp.status==206 else 'wb') as stream:
                if resp.status == 206 and not resp.headers['Content-Range'].startswith(f'bytes {offset}-'):
                    raise ValueError('Wrong range')
                while chunk := resp.read(128*1024):
                    stream.write(chunk)
                    size += len(chunk)
                    now = time.monotonic()
                    if limit and now-since >= 300:
                        limit, since = levels.pop(), now
                        print(name,'restore',limit,flush=True)
                    if limit:
                        time.sleep(max(0, size/limit-(now-start)))
                if resp.headers.get('Content-Length') and size != int(resp.headers['Content-Length']):
                    raise ConnectionError('short read')
        except urllib.error.HTTPError:
            raise
        except (OSError, http.client.HTTPException) as e:
            print(type(e).__name__,flush=True)
            count += 1
            speed = size / max(.001,time.monotonic()-start)
            print(name,'disconnect',retry+1,round(speed/1e6,2),'MB/s',flush=True)
            if count >= 3 and (limit or speed) > 1e6:
                levels.append(limit)
                limit = max(1e6,(limit or speed)*.8)
                print(name,'cap',limit,flush=True)
                count = 0
            time.sleep(2)
            continue
        if hashlib.sha256(part.read_bytes()).hexdigest() != spec['sha256']:
            raise RuntimeError(f'Bad checksum: {name}')
        part.replace(file)
        print(name,round(size/1e6,2),'MB',round(size/max(.001,time.monotonic()-start)/1e6,2),'MB/s',flush=True)
        return file
    raise RuntimeError(name)


if __name__ == '__main__':
    for name, spec in json.loads(LOCK.read_text()).items():
        fetch(name, spec)
