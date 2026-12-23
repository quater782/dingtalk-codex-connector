"""Durable owner pause and a cross-process, short send-launch barrier."""
import contextlib
import ctypes
import hashlib
import json
import os
from pathlib import Path
import threading
import time
import uuid


class RepliesPaused(ValueError):
    pass


class ReplyStopped(RepliesPaused):
    """The owner ended this reply while leaving its conversation enabled."""


def stopped_reply(store, scope, token):
    if not token:
        return False
    with store.lock:
        row = store.db.execute("SELECT value FROM app_state WHERE key=?", ('stopped-reply:' + token,)).fetchone()
    return bool(row and row[0] == scope)


_locks = {}
_locks_guard = threading.Lock()


class ReplyControl:
    def __init__(self, folder, enabled=True):
        self.folder = Path(folder).resolve()
        self.path = self.folder / 'ai-replies.json'
        self.enabled = enabled
        name = str(self.folder).rstrip('\\/').lower()
        self.mutex_name = 'Local\\OwnerTwinReplies_' + hashlib.sha256(name.encode('utf-8')).hexdigest()[:24]
        with _locks_guard:
            self.local_lock = _locks.setdefault(name, threading.RLock())

    def snapshot(self):
        try:
            state = json.loads(self.path.read_text(encoding='utf-8-sig'))
            if type(state.get('paused')) is not bool or not isinstance(state.get('generation'), str) or not state['generation']:
                raise ValueError('Invalid reply control')
            return {**state, 'paused':state['paused'] or not self.enabled}
        except FileNotFoundError:
            return {'paused':not self.enabled, 'generation':'initial'}
        except (OSError, ValueError, TypeError, AttributeError):
            return {'paused':True, 'generation':'unreadable', 'error':'AI 开关读取失败，已禁止自动发送'}

    def scope_path(self, scope):
        if not isinstance(scope,str) or not scope.startswith(('direct:','group:')) or len(scope)>512:
            raise ValueError('无效的会话范围')
        return self.folder/'conversation-controls'/(hashlib.sha256(scope.encode('utf-8')).hexdigest()+'.json')

    def scope_snapshot(self, scope):
        try:
            state=json.loads(self.scope_path(scope).read_text(encoding='utf-8-sig'))
            if state.get('scope')!=scope or type(state.get('paused')) is not bool or not isinstance(state.get('generation'),str) or not state['generation']:
                raise ValueError('Invalid scope control')
            return state
        except FileNotFoundError:return {'scope':scope,'paused':False,'generation':'initial'}
        except (OSError,ValueError,TypeError,AttributeError):return {'scope':scope,'paused':True,'generation':'unreadable'}

    def set_scope_paused(self, scope, paused):
        with self.barrier():
            path=self.scope_path(scope);current=self.scope_snapshot(scope)
            if current['paused']==paused and current['generation']!='unreadable' and path.exists():return current
            state={'scope':scope,'paused':bool(paused),'generation':uuid.uuid4().hex,'changed_at':time.time()}
            path.parent.mkdir(parents=True,exist_ok=True)
            temporary=path.with_name(path.name+'.'+uuid.uuid4().hex+'.tmp')
            try:
                temporary.write_text(json.dumps(state,ensure_ascii=False),encoding='utf-8');os.replace(temporary,path)
            finally:temporary.unlink(missing_ok=True)
            return state

    @contextlib.contextmanager
    def barrier(self):
        # Same named mutex as the desktop controller. Never hold it while
        # waiting for network receipts; only state writes / subprocess launch.
        if not self.local_lock.acquire(timeout=.75):
            raise RepliesPaused('AI 发送开关忙，尚未提交发送')
        handle = None
        try:
            if os.name == 'nt':
                api = ctypes.WinDLL('kernel32', use_last_error=True)
                api.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
                api.CreateMutexW.restype = ctypes.c_void_p
                api.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
                api.ReleaseMutex.argtypes = [ctypes.c_void_p]
                api.CloseHandle.argtypes = [ctypes.c_void_p]
                handle = api.CreateMutexW(None, False, self.mutex_name)
                if not handle:raise RepliesPaused('无法核验 AI 发送开关，尚未提交发送')
                result = api.WaitForSingleObject(handle, 750)
                if result not in (0, 0x80):
                    api.CloseHandle(handle);handle = None
                    raise RepliesPaused('AI 发送开关忙，尚未提交发送')
            yield
        finally:
            if handle:
                api.ReleaseMutex(handle);api.CloseHandle(handle)
            self.local_lock.release()

    def set_paused(self, paused, *, maintenance_from=None):
        with self.barrier():
            current = self.snapshot()
            if current['paused'] == paused and 'error' not in current and self.path.exists():return current
            state = {'paused':bool(paused), 'generation':uuid.uuid4().hex, 'changed_at':time.time()}
            if not paused and maintenance_from:
                state['maintenance_from']=maintenance_from
            self.folder.mkdir(parents=True, exist_ok=True)
            temporary = self.path.with_name(self.path.name+'.'+uuid.uuid4().hex+'.tmp')
            try:
                temporary.write_text(json.dumps(state, ensure_ascii=False), encoding='utf-8')
                os.replace(temporary, self.path)
            finally:
                temporary.unlink(missing_ok=True)
            return state

    def ensure_allowed(self, generation=None, scope=None, scope_generation=None):
        state = self.snapshot()
        if state['paused']:
            raise RepliesPaused('AI 回复已暂停，尚未提交发送')
        if generation is not None and generation != state['generation']:
            raise RepliesPaused('回复开关已变更，旧轮次已取消，尚未提交发送')
        if scope:
            scoped=self.scope_snapshot(scope)
            if scoped['paused']:
                raise RepliesPaused('此会话的 AI 回复已停止，本轮未提交的内容已取消')
            if scope_generation is not None and scoped['generation']!=scope_generation:
                raise RepliesPaused('此会话开关已变更，旧轮次已取消，尚未提交发送')
        return state['generation']

    @contextlib.contextmanager
    def send_guard(self, generation=None, cancel=None, manual=False, scope=None, scope_generation=None):
        with self.barrier():
            if cancel and cancel.is_set():raise RepliesPaused('服务正在停止，尚未提交发送')
            if not manual:self.ensure_allowed(generation,scope,scope_generation)
            yield
