"""Interruptible pipe readers and conservative consumer recovery decisions."""
import datetime as dt
import json
import os
import re
import time

SUBSCRIPTION_START_TIMEOUT = 65


def process_started_at():
    """Use the same creation time as the workbench's Process.StartTime."""
    if os.name != 'nt':
        return dt.datetime.now().astimezone().isoformat(timespec='seconds')
    import ctypes
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.GetCurrentProcess.restype = ctypes.c_void_p
    kernel.GetProcessTimes.argtypes = [ctypes.c_void_p] + [ctypes.POINTER(ctypes.c_uint64)] * 4
    times = [ctypes.c_uint64() for _ in range(4)]
    if not kernel.GetProcessTimes(kernel.GetCurrentProcess(), *map(ctypes.byref, times)):
        raise ctypes.WinError(ctypes.get_last_error())
    epoch = dt.datetime(1601, 1, 1, tzinfo=dt.timezone.utc)
    return (epoch + dt.timedelta(microseconds=times[0].value // 10)).astimezone().isoformat(timespec='seconds')


def stop_token(folder):
    """Fingerprint the stop request observed before launching, not a later stop."""
    import hashlib
    try:return hashlib.sha256((folder/'stop.request').read_bytes()).hexdigest()
    except FileNotFoundError:return 'absent'


def accept_start(folder, expected, automatic=False):
    from reply_control import ReplyControl
    with ReplyControl(folder).barrier():
        current=stop_token(folder)
        if current!=expected or automatic and current!='absent':return False
        (folder/'stop.request').unlink(missing_ok=True)
        return True


def read_pipe(stream, channel, output, stop, decode):
    # Descendants can inherit a Windows pipe and keep it open after the
    # consumer exits. Never block on readline/EOF when managing its lifetime.
    pending = b''
    try:
        if os.name == 'nt':
            import ctypes
            import msvcrt
            kernel = ctypes.WinDLL('kernel32', use_last_error=True)
            peek = kernel.PeekNamedPipe
            peek.argtypes = [ctypes.c_void_p,ctypes.c_void_p,ctypes.c_uint32,ctypes.c_void_p,ctypes.POINTER(ctypes.c_uint32),ctypes.c_void_p]
            peek.restype = ctypes.c_int
            handle = ctypes.c_void_p(msvcrt.get_osfhandle(stream.fileno()))
        else:
            import select
        while not stop.is_set():
            if os.name == 'nt':
                available = ctypes.c_uint32()
                if not peek(handle,None,0,None,ctypes.byref(available),None):break
                if not available.value:
                    stop.wait(.05);continue
                block = stream.read(min(65536,available.value))
            else:
                if not select.select([stream],[],[],.1)[0]:continue
                block = os.read(stream.fileno(),65536)
            if not block:break
            pending += block
            while b'\n' in pending:
                line,pending = pending.split(b'\n',1)
                output.put((channel,decode(line+b'\n')))
    finally:
        if pending:output.put((channel,decode(pending)))
        stream.close()
        output.put((channel,None))


def structured_error(text):
    try:
        data=json.loads(text)
        return data.get('error',data) if isinstance(data,dict) else {}
    except (ValueError,TypeError):return {}


def retry_plan(failure, attempts, now=None):
    """DWS 0/2/1 budget, with auth/guard failures always held for inspection."""
    now = time.time() if now is None else now
    error = failure.get('structured_error') or {}
    combined = json.dumps(error,ensure_ascii=False)+' '+failure.get('error','')
    if re.search(r'(?i)in_flight|cooldown|terminal_hold|unauthori[sz]ed|forbidden|auth_required|invalid_token|permission_denied|身份|登录|权限|订阅保护',combined):
        return None
    if failure.get('process_alive') or error.get('retryable') is False:return None
    # Only established consumers get an automatic recovery attempt. A failed
    # initial subscription creation needs inspection, not an implicit retry.
    if not failure.get('was_ready'):return None
    limit = 2 if error.get('retryable') is True else 1
    if attempts >= limit:return None
    delay = min(60,5*(2**attempts))
    try:delay = max(delay,float(error.get('retry_after_seconds') or 0))
    except (ValueError,TypeError):pass
    for key in ('next_retry_at','nextRetryAt'):
        try:
            value=error.get(key)
            if value:
                when=float(value) if isinstance(value,(float,int)) else dt.datetime.fromisoformat(value.replace('Z','+00:00')).timestamp()
                delay=max(delay,when-now)
        except (ValueError,TypeError,OverflowError):pass
    return max(0,delay)
