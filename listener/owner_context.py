"""Human outgoing messages update a bound DM, without becoming reply tasks."""
import hashlib
import json
import time

import audience_scope
from chat_context import message_time

DIRECT = 'user_im_message_receive_o2o'
# Build the set of outgoing IDs once per query, including IDs in late receipts.
ECHO_IDS = """
    SELECT json_extract(result,'$.sent_message_id') FROM outbox
        WHERE json_extract(result,'$.sent_message_id') IS NOT NULL
    UNION ALL
    SELECT r.value FROM outbox o,json_tree(o.receipt) r
        WHERE r.key IN ('messageId','openMessageId') AND r.value IS NOT NULL"""
NOT_ECHO = f"(json_extract(owner_context.payload,'$.message_id') IN ({ECHO_IDS})) IS NOT TRUE"


def automatic_card(content, kind=None):
    """DWS streams card JSON but flattens the same card on history reads."""
    if not isinstance(content, str) or not content.startswith('* 仅你和对方可见'):
        return False
    lines = content.splitlines()
    if len(lines) < 2 or lines[0].strip() != '* 仅你和对方可见':
        return False
    if lines[1].startswith('['):
        try:
            _, end = json.JSONDecoder().raw_decode('\n'.join(lines[1:]))
            header, _ = json.JSONDecoder().raw_decode('\n'.join(lines[1:])[end:].lstrip())
        except (ValueError, RecursionError):
            return False
        title = header.get('title') if isinstance(header, dict) else None
        return isinstance(title, dict) and title.get('text') == '自动回复'
    return kind == 'interactiveCard'


def automatic_history(message, owner):
    return bool(owner and message.get('senderId') == owner and
                automatic_card(message.get('text'), message.get('messageType')))


# Old cards stay in the original record, outside every manual context query.
NOT_ECHO += " AND NOT owner_auto_card(json_extract(owner_context.payload,'$.content'))"


def initialize(store):
    store.db.create_function('owner_auto_card', 1, automatic_card, deterministic=True)
    store.db.executescript('''
        CREATE TABLE IF NOT EXISTS owner_context (
            key TEXT PRIMARY KEY, scope TEXT NOT NULL, conversation TEXT NOT NULL,
            received REAL NOT NULL, payload TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS owner_context_scope ON owner_context(scope);
        CREATE TABLE IF NOT EXISTS owner_context_cursors (
            session TEXT PRIMARY KEY, position INTEGER NOT NULL);
    ''')


def candidate(cfg, event):
    return bool(event and cfg.get('self_open_id')
        and event.get('type') == DIRECT
        and event.get('channel') in (None, 'direct')
        and event.get('sender_open_dingtalk_id') == cfg['self_open_id']
        and event.get('conversation_id')
        and event['conversation_id'] != cfg.get('self_test_conversation_id')
        and event.get('message_id') and not audience_scope.automated(event))


def allowed(cfg, scope):
    cfg = audience_scope.current(cfg)
    return (scope.startswith('direct:') and bool(scope[7:]) and scope[7:] != cfg.get('self_open_id')
            and (cfg.get('global_dialogue_enabled') is True or
                 any(p['open_id'] == scope[7:] for p in cfg['allowlist'])))


def accept(store, cfg, event):
    cfg = audience_scope.current(cfg)
    if not candidate(cfg, event) or automatic_card(event.get('content'), event.get('messageType')):
        return False
    cid, mid = event['conversation_id'], event['message_id']
    # Bind to a previously verified incoming DM. Never route by the owner's
    # sender ID, a display name, or a peer ID supplied in the event payload.
    with store.lock:
        peers = {r[0] for r in store.db.execute(
            "SELECT DISTINCT sender FROM inbox WHERE conversation=? "
            "AND json_extract(payload,'$.channel')='direct' AND sender!=?",
            (cid, cfg['self_open_id']))}
    if len(peers) != 1:
        return False
    scope = 'direct:' + next(iter(peers))
    if not allowed(cfg, scope):
        return False
    stamp = message_time({'createTime': event.get('create_time')})
    if store.history_reset_at and stamp and stamp <= store.history_reset_at:
        return False
    key = hashlib.sha256((cfg['profile']+'\0'+cid+'\0'+mid).encode()).hexdigest()
    payload = {k: event.get(k) for k in (
        'type','message_id','conversation_id','content','create_time','event_time',
        'quoted_message','forward_messages','sender_open_dingtalk_id','messageAiSendFlag',
        'fileName','fileId','quotedMessage','forwardMessages','forwarded')}
    if isinstance(event.get('resourceRefs'),list):
        payload['resourceRefs']=[r for r in event['resourceRefs'] if isinstance(r,dict) and r.get('contentType')=='file']
    payload.update(sender='本人本人', channel='direct', context_only=True, context_profile=cfg['profile'])
    from input_revision import scope_lock
    with scope_lock(store, scope), store.lock, store.db:
        if not allowed(cfg, scope):
            return False
        if store.db.execute('SELECT 1 FROM cleared_messages WHERE key=?', (key,)).fetchone():
            return False
        # Some transports omit the DWS flag; an exact sent ID still proves echo.
        if store.db.execute("SELECT 1 FROM outbox WHERE json_extract(result,'$.sent_message_id')=?", (mid,)).fetchone():
            return False
        cur = store.db.execute('INSERT OR IGNORE INTO owner_context VALUES(?,?,?,?,?)',
            (key, scope, cid, time.time(), json.dumps(payload, ensure_ascii=False)))
        return cur.rowcount == 1


def latest(store, cfg, scope):
    if not allowed(cfg, scope):
        return 0
    with store.lock:
        return store.db.execute(f"SELECT COALESCE(MAX(rowid),0) FROM owner_context WHERE {NOT_ECHO} AND scope=? "
            "AND json_extract(payload,'$.context_profile')=? AND json_extract(payload,'$.sender_open_dingtalk_id')=?",
            (scope,cfg['profile'],cfg.get('self_open_id'))).fetchone()[0]


def cursor(store, session):
    with store.lock:
        row = store.db.execute('SELECT position FROM owner_context_cursors WHERE session=?', (session,)).fetchone()
    return row[0] if row else 0


def pending(store, cfg, scope, after, conversation=None):
    if not allowed(cfg, scope):
        return []
    with store.lock:
        return [dict(r) for r in store.db.execute(
            f"SELECT rowid context_rowid,* FROM owner_context WHERE {NOT_ECHO} AND scope=? AND rowid>? "
            "AND json_extract(payload,'$.context_profile')=? AND json_extract(payload,'$.sender_open_dingtalk_id')=? "
            "AND (? IS NULL OR conversation=?) ORDER BY rowid LIMIT 100",
            (scope,after,cfg['profile'],cfg.get('self_open_id'),conversation,conversation))]


def acknowledge(store, session, position):
    with store.lock, store.db:
        store.db.execute('INSERT INTO owner_context_cursors VALUES(?,?) '
            'ON CONFLICT(session) DO UPDATE SET position=MAX(position,excluded.position)', (session, position))


def timeline(store, cfg, scope):
    if not allowed(cfg, scope):
        return []
    with store.lock:
        return [dict(r) for r in store.db.execute(
            f"SELECT * FROM owner_context WHERE {NOT_ECHO} AND scope=? AND json_extract(payload,'$.context_profile')=? "
            "AND json_extract(payload,'$.sender_open_dingtalk_id')=? ORDER BY rowid DESC LIMIT 80",
            (scope,cfg['profile'],cfg.get('self_open_id')))]
