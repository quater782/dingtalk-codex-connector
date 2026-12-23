"""One bounded idle reload requested by a verified owner maintenance operation."""
import argparse
import ctypes
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import uuid

from reply_control import ReplyControl
from agent_capabilities import _save
from listener_lifecycle import SUBSCRIPTION_START_TIMEOUT


def idle(status):
    if status.get('processing_tasks'):return False
    if 'cli_active_conversations' in status:return status['cli_active_conversations']==0
    # Before the first successful auth probe there is no conversation engine.
    # Missing counts alone are not evidence of idleness.
    return (not status.get('cli_state') and not status.get('listeners') and
            status.get('state') in ('钉钉连接待恢复','等待钉钉验证','正在验证钉钉') and
            status.get('auth_state') in ('check_failed','required','mismatch'))


def reload_state(status, old_pid, expected_build):
    if not status.get('pid') or status['pid']==old_pid or status.get('build')!=expected_build:return None
    if status.get('cli_state')=='ready' and status.get('auth_state')=='ready' and status.get('network_connected'):
        return 'activated'
    if (not status.get('cli_state') and not status.get('listeners') and idle(status) and
            status.get('auth_state') in ('check_failed','required','mismatch')):
        return 'reloaded_auth_pending'
    return None


def wait_for_idle(runtime, idle_timeout=600):
    deadline=time.monotonic()+idle_timeout
    while time.monotonic()<deadline:
        status=json.loads((runtime/'status.json').read_text(encoding='utf-8-sig'))
        if (runtime/'stop.request').exists() or status.get('state') in ('已停止','启动失败'):
            return 'deferred_owner_stop'
        if idle(status):return None
        time.sleep(2)
    return 'deferred_busy'


def wait_for_activation(runtime, old_pid, expected_build, expected_listeners=1):
    started=time.monotonic()
    while True:
        status=json.loads((runtime/'status.json').read_text(encoding='utf-8-sig'))
        if (runtime/'stop.request').exists():return 'deferred_owner_stop',status
        if status.get('pid')!=old_pid and status.get('build') and status['build']!=expected_build:
            raise RuntimeError('source_changed: 新进程加载的源码与已验证版本不同')
        activation=reload_state(status,old_pid,expected_build)
        if activation:return activation,status
        # The supervisor starts its subscriptions serially before the AI worker
        # and connection health check. Each registered listener has its own budget.
        count=max(1,expected_listeners,len(status.get('listeners',{})))
        if time.monotonic()-started >= count*SUBSCRIPTION_START_TIMEOUT+60:
            raise TimeoutError('重载尚未就绪，保留暂停以便检查')
        time.sleep(.5)


def restore_pause(runtime, record):
    control=ReplyControl(runtime)
    with control.barrier():
        if (runtime/'stop.request').exists():return
        if control.snapshot()['generation']==record.get('maintenance_generation') and not record.get('original_paused',True):
            control.set_paused(False,maintenance_from=record.get('original_generation'))
        return control.snapshot()


def current_listener(command, runtime, status):
    """A verified installation may share its runtime junction across releases."""
    import re
    from package_app import fingerprint
    expected=Path(__file__).resolve().with_name('twin_listener.py')
    match=re.match(r'^\s*(?:"[^"]+"|\S+)\s+(?:"([^"]+)"|(\S+))\s+run(?:\s|$)',command)
    if not match:return False
    script=Path(match[1] or match[2])
    if script==expected:return True
    if not script.is_absolute() or script.name!='twin_listener.py' or not script.is_file():return False
    if (script.parent/'runtime').resolve()!=Path(runtime).resolve():return False
    instance=status.get('instance')
    if not instance or not re.search(r'\s--instance\s+'+re.escape(instance)+r'(?:\s|$)',command):return False
    if not status.get('config_sha256') or status['config_sha256']!=hashlib.sha256(
            (script.parent/'config.json').read_bytes()).hexdigest():return False
    # fingerprint() reports the updater's VERSION. The old source digest
    # already covers that installation's package_app.py, including its version.
    digest=status.get('build',{}).get('source_sha256')
    return bool(digest and digest==fingerprint(script.parent)['source_sha256'])


def reload_when_idle(runtime, record_path, idle_timeout=600, expected_build=None, restore=True):
    from package_app import fingerprint
    read=lambda p:json.loads(p.read_text(encoding='utf-8-sig'))
    record=read(record_path)
    def save():
        if record.get('id') and record.get('receipt'):
            from update_service import publish
            publish(runtime,record,[])
        else:_save(record_path,record)
    control=ReplyControl(runtime)
    stop=runtime/'stop.request'
    deferred=wait_for_idle(runtime,idle_timeout)
    if deferred:
        record.update(status=deferred,reason='监听器未空闲或已停止，已保存改动，尚未重载。')
        save();return
    status=read(runtime/'status.json')
    expected_build=expected_build or fingerprint()
    if fingerprint()!=expected_build:raise RuntimeError('source_changed: 验证后源码发生变化，未重载')
    record['expected_build']=expected_build
    # Only the actual current listener process may be stopped by this helper.
    pid=int(status['pid'])
    check=subprocess.run(['powershell.exe','-NoProfile','-NonInteractive','-Command',
        '[Console]::OutputEncoding=[Text.UTF8Encoding]::new(); '+
        f'Get-CimInstance Win32_Process -Filter "ProcessId={pid}" -OperationTimeoutSec 10 | Select-Object -ExpandProperty CommandLine'],
        capture_output=True,timeout=15)
    command=check.stdout.decode('utf-8',errors='replace')
    if check.returncode or not current_listener(command,runtime,status):
        raise RuntimeError('无法核验当前监听进程，未重载')
    with control.barrier():
        latest=read(runtime/'status.json')
        if stop.exists() or latest['pid']!=pid or latest.get('instance')!=status.get('instance') or not idle(latest):
            record.update(status='deferred_busy');save();return
        original=control.snapshot()
        if original.get('error'):raise RuntimeError('当前暂停开关不可读')
        ours=control.set_paused(True)
        stop_token='maintenance:'+uuid.uuid4().hex
        stop.write_text(stop_token,encoding='utf-8')
        record.update(status='reloading',old_pid=pid,original_paused=original['paused'],
                      original_generation=original['generation'],maintenance_generation=ours['generation'])
        inherited=record.get('inherited_pause',{})
        if inherited.get('maintenance_generation')==original['generation']:
            record.update(original_paused=False,original_generation=inherited['original_generation'])
        save()
    api=ctypes.WinDLL('kernel32',use_last_error=True)
    api.OpenProcess.argtypes=[ctypes.c_uint32,ctypes.c_int,ctypes.c_uint32]
    api.OpenProcess.restype=ctypes.c_void_p
    api.WaitForSingleObject.argtypes=[ctypes.c_void_p,ctypes.c_uint32]
    api.CloseHandle.argtypes=[ctypes.c_void_p]
    handle=api.OpenProcess(0x00100000,False,pid)
    if handle:
        try:
            if api.WaitForSingleObject(handle,150000)!=0:raise TimeoutError('原监听进程未按时退出，未启动第二个进程')
        finally:api.CloseHandle(handle)
    if not stop.exists() or stop.read_text(encoding='utf-8')!=stop_token:
        record.update(status='deferred_owner_stop');save();return
    script=Path(__file__).resolve().with_name('control.ps1')
    with (record_path.parent/'start.log').open('ab') as log:
        subprocess.run(['powershell.exe','-NoProfile','-NonInteractive','-File',str(script),'-Action','start','-NoDashboard','-ExpectedStop',hashlib.sha256(stop_token.encode()).hexdigest()],
                       stdout=log,stderr=log,timeout=55,check=True)
    activation,status=wait_for_activation(runtime,pid,expected_build,len(latest.get('listeners',{})))
    if activation=='deferred_owner_stop' or stop.exists():
        record.update(status='deferred_owner_stop');save();return
    if restore:restore_pause(runtime,record)
    record.update(status=activation,pid=status['pid'],activated_at=time.time(),
                  connection_verified=activation=='activated',auth_state=status.get('auth_state'),
                  current_paused=control.snapshot()['paused'])
    save()


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--runtime',required=True,type=Path)
    parser.add_argument('--record',required=True,type=Path)
    args=parser.parse_args()
    # Compatibility for already-running hosts that still launch this script.
    from update_service import execute
    execute(args.runtime.resolve(),args.record.resolve())
