"""One private, serial, read-only DWS worker per running supervisor."""
import base64
import hashlib
import json
import os
from pathlib import Path
import queue
import re
import subprocess
import threading
import time

VENDOR = '5db4b69420e145a68571a6f857130b91ecd315485d98008cfc71ec3d0c196748'
WORKER = '74c62c86cf18d5eb3c1679d0481ae620b665f3359f062e4a5a80206dd2540b9b'


def executable():
    return Path(os.environ['LOCALAPPDATA'])/'DigitalTwin'/'reader'/WORKER/'TwinDwsReader.exe'


def command(args):
    a = list(args)
    if a == ['chat','+at-me','--days','1','--limit','100','--no-reactions']:
        return {'Op':'at'}
    if len(a)<4 or not re.fullmatch(r'[a-zA-Z0-9_+/=:][a-zA-Z0-9_+/=:.@-]{0,511}', a[3]):
        return None
    if (len(a)==7 and a[:2]==['chat','+chat-messages'] and a[2] in ('--open-dingtalk-id','--group')
            and a[4]=='--limit' and re.fullmatch(r'[1-9][0-9]?|100',a[5]) and a[6]=='--no-reactions'):
        return {'Op':a[2][2:], 'Target':a[3], 'Limit':int(a[5])}
    if a==['chat','+messages-mget','--msg-ids',a[3],'--no-reactions','--no-threads']:
        return {'Op':'get','Target':a[3]}
    if len(a)==4 and a[0]=='doc' and a[1] in ('+fetch','+inspect','+version-list') and a[2]=='--node':
        return {'Op':a[1][1:],'Target':a[3]}


def signature(path):
    stat = path.stat()
    return path, stat.st_mtime_ns, stat.st_size, stat.st_ino


def pump(pipe, replies):
    with pipe:
        while True:
            line = pipe.readline(24<<20)
            replies.put_nowait(line)
            if not line or not line.endswith(b'\n'):
                return


class Reader:
    def __init__(self, cfg):
        self.profile = cfg['profile']
        self.lock = threading.Lock()
        self.proc = self.stamp = None
        self.closed = False
        self.retry = 0
        self.stats = dict(starts=0, completed=0, faults=0, busy=0, state='waiting', pid=None)

    def _stop(self):
        p, self.proc = self.proc, None
        self.stats.update(pid=None)
        if p is not None:
            try:
                p.stdin.close()
            except OSError:
                pass
            try:
                p.wait(timeout=.5)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait(timeout=2)

    def close(self):
        self.closed = True
        with self.lock:
            self._stop()
            self.stats.update(state='closed')

    def _start(self, vendor, env):
        exe = executable()
        stamp = signature(vendor), signature(exe)
        if self.proc is not None and (self.proc.poll() is not None or self.stamp!=stamp
                or self.count>=500 or time.monotonic()-self.born>1800):
            self._stop()
        if self.proc is None:
            if self.stamp!=stamp:
                for path, digest in ((vendor,VENDOR),(exe,WORKER)):
                    with path.open('rb') as f:
                        if hashlib.file_digest(f,'sha256').hexdigest()!=digest:
                            raise ValueError('vendor_mismatch' if path == vendor else 'reader_mismatch')
                self.stamp = stamp
            self.proc = subprocess.Popen([str(exe),self.profile], cwd=exe.parent,
                env=dict(env, GOMAXPROCS='3', DO_NOT_TRACK='1'), creationflags=0x08000000,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            self.replies = queue.Queue()
            threading.Thread(target=pump,args=(self.proc.stdout,self.replies),daemon=True).start()
            self.born, self.count = time.monotonic(), 0
            self.stats.pop('reason', None)
            self.stats.update(starts=self.stats['starts']+1, pid=self.proc.pid, state='ready', version='1.0.72')

    def run(self, vendor, args, cfg, timeout, env):
        if self.profile!=cfg.get('profile') or self.closed or self.retry>time.monotonic():
            return None
        request = command(args)
        if not request:
            return None
        if not self.lock.acquire(blocking=False):
            self.stats['busy']+=1
            return None
        submitted = False
        start = time.monotonic()
        try:
            if self.closed:
                return None
            self._start(Path(vendor),env)
            self.count+=1
            packet = json.dumps(dict(request,ID=self.count)).encode()+b'\n'
            submitted = True
            self.proc.stdin.write(packet)
            self.proc.stdin.flush()
            line = self.replies.get(timeout=max(0,timeout-(time.monotonic()-start)))
            reply = json.loads(line)
            if reply['ID']!=self.count or not line.endswith(b'\n'):
                raise ValueError('unexpected reply')
            out,err = (base64.b64decode(reply[k] or '',validate=True) for k in ('Out','Err'))
            if not out and not err:
                raise ValueError('missing response')
            self.stats.update(completed=self.stats['completed']+1, last_ms=round((time.monotonic()-start)*1000))
            return subprocess.CompletedProcess(args,reply['Code'],out,err)
        except Exception as exc:
            self.retry = time.monotonic()+60
            reason = str(exc) if isinstance(exc, ValueError) and str(exc) in ('vendor_mismatch','reader_mismatch') else type(exc).__name__
            self.stats.update(faults=self.stats['faults']+1, state='fallback', reason=reason)
            self._stop()
            # Only a pre-launch failure can use the CLI for this same request.
            if not submitted:
                return None
            if isinstance(exc,queue.Empty):
                raise subprocess.TimeoutExpired(args[:2],timeout) from None
            raise RuntimeError('DWS 常驻查询中断，未重复请求') from None
        finally:
            self.lock.release()
