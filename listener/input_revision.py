"""Fence model sends against newly accepted input, including the launch race."""
from contextlib import contextmanager
import threading
import audience_scope
import owner_context
from chat_context import SCOPE_SQL

class NewerInput(ValueError):
    pass

def scope_lock(store, scope):
    with store.lock:
        return store.send_locks.setdefault(('input-scope', scope), threading.RLock())

def latest(store, cfg, scope):
    audience,allowed=audience_scope.sql(cfg)
    with store.lock:
        row = store.db.execute(f"SELECT COALESCE(MAX(rowid),0) FROM inbox WHERE ({SCOPE_SQL})=? AND ({audience})", [scope, *allowed]).fetchone()
        return compose(row[0], owner_context.latest(store,cfg,scope))


def compose(incoming, owner):
    return str(incoming or 0) + (':owner:'+str(owner) if owner else '')


def consultation_current(store, cfg, scope, expected):
    """A late, verified receipt can remove the last fed DM from owner context."""
    with store.lock:
        current = latest(store, cfg, scope)
        if current == expected:return True
        if not isinstance(expected, str) or not owner_context.allowed(cfg, scope):return False
        incoming, _, seen = expected.partition(':owner:')
        latest_incoming, _, human = current.partition(':owner:')
        if (incoming != latest_incoming or not seen.isdecimal() or len(seen)>19
                or int(seen) <= int(human or 0)):return False
        # Only the exact original DM and the sent ID qualify. A receipt fragment,
        # an identical text, a different account or an unknown send cannot do so.
        return store.db.execute("""
            SELECT 1 FROM owner_context oc
            JOIN outbox o ON json_extract(o.result,'$.sent_message_id')=json_extract(oc.payload,'$.message_id')
            JOIN inbox i ON i.key=json_extract(o.inputs,'$[0]') AND i.conversation=oc.conversation
            WHERE oc.rowid=? AND oc.scope=? AND i.sender=?
              AND json_extract(oc.payload,'$.context_profile')=?
              AND json_extract(oc.payload,'$.sender_open_dingtalk_id')=?
              AND o.status='sent' AND json_extract(o.result,'$.decision')='sent'
            LIMIT 1""", (seen, scope, scope[7:], cfg['profile'], cfg['self_open_id'])).fetchone() is not None


@contextmanager
def guard(store, cfg, scope, expected, *, consultation=False):
    with scope_lock(store, scope):
        if expected is not None and not (consultation_current(store, cfg, scope, expected)
                                         if consultation else latest(store, cfg, scope) == expected):
            raise NewerInput('此会话已收到新消息。旧回复未发送，请先处理最新补充，再用新的 input_revision 发送。')
        yield
