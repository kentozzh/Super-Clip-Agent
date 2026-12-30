import ctypes as ct
import json, os, sys, re
from pathlib import Path
import pymysql

class Blob(ct.Structure):
    _fields_ = [('size', ct.c_uint32), ('data', ct.c_void_p)]

def config():
    if os.environ.get('YC_HOST'):
        return dict(host=os.environ['YC_HOST'],port=int(os.getenv('YC_PORT') or 3306),
                    user=os.environ['YC_USER'],password=os.environ['YC_PASSWORD'],database=os.environ['YC_DATABASE'])
    raw = (Path(os.environ['LOCALAPPDATA'])/'short-download-skill'/'yc.dpapi').read_bytes()
    buf = ct.create_string_buffer(raw)
    src, dst = Blob(len(raw),ct.addressof(buf)), Blob()
    if not ct.windll.crypt32.CryptUnprotectData(ct.byref(src),None,None,None,None,1,ct.byref(dst)):
        raise ct.WinError()
    try:
        return json.loads(ct.string_at(dst.data,dst.size))
    finally:
        ct.memset(dst.data,0,dst.size)
        ct.windll.kernel32.LocalFree(ct.c_void_p(dst.data))

def main():
    sql = sys.stdin.buffer.read().decode()
    if not sql.startswith('SELECT '):
        raise ValueError()
    with pymysql.connect(**config(),charset='utf8mb4',connect_timeout=12,read_timeout=35) as db:
        with db.cursor() as c:
            def utf8_literal(match):
                return db.escape(bytes.fromhex(match[1]).decode('utf8'))
            sql = re.sub(r'CONVERT\(0x([0-9a-f]+) USING utf8mb4\)', utf8_literal, sql)
            c.execute(sql)
            for row in c:
                print('\t'.join('NULL' if x is None else str(x) for x in row))

if __name__=='__main__':
    try:
        main()
    except Exception as exc:
        print(type(exc).__name__,file=sys.stderr)
        sys.exit(1)
