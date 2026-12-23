"""Owner acknowledgement is independent of message delivery and model outcomes."""
import hashlib
import json
import time
import datetime as dt
import audience_scope

ATTENTION = ('needs_user', 'owner_attention', 'draft_ready', 'send_unknown')
ITEM_STATES = {'todo': '待办', 'in_progress': '处理中', 'done': '已处理'}
ITEM_KINDS = {'business_request': '业务需求', 'content_issue': '内容异议', 'decision': '需要决定', 'attention': '需要关注'}


def initialize_items(store):
    store.db.execute('''CREATE TABLE IF NOT EXISTS owner_items (
        id TEXT PRIMARY KEY, scope TEXT NOT NULL, source_key TEXT NOT NULL,
        sender TEXT NOT NULL, source TEXT NOT NULL, title TEXT NOT NULL,
        question TEXT NOT NULL, context TEXT NOT NULL, kind TEXT NOT NULL,
        status TEXT NOT NULL, token TEXT NOT NULL, revision INTEGER NOT NULL,
        created REAL NOT NULL, updated REAL NOT NULL)''')
    if 'source_version' not in {r['name'] for r in store.db.execute('PRAGMA table_info(owner_items)')}:
        store.db.execute('ALTER TABLE owner_items ADD COLUMN source_version REAL NOT NULL DEFAULT 0')
    columns = {r['name'] for r in store.db.execute('PRAGMA table_info(owner_items)')}
    for name, default in (('importance','normal'), ('urgency','normal'), ('priority_reason','')):
        if name not in columns:
            store.db.execute(f"ALTER TABLE owner_items ADD COLUMN {name} TEXT NOT NULL DEFAULT '{default}'")
    for name in ('ding_state','ding_task_id','ding_owner','ding_profile','ding_reply_token'):
        if name not in columns:
            store.db.execute(f"ALTER TABLE owner_items ADD COLUMN {name} TEXT NOT NULL DEFAULT ''")


def _item_specs(row):
    from chat_context import scope_key
    row = dict(row)
    event = json.loads(row['payload'])
    result = json.loads(row.get('result') or '{}')
    scope = scope_key(event)
    try:
        version = max(dt.datetime.fromisoformat(row.get('finished') or '').timestamp(), row.get('received') or 0)
    except (ValueError, TypeError):
        version = row.get('received') or 0
    for notice in result.get('owner_notices') or []:
        if not isinstance(notice, dict) or not str(notice.get('question') or '').strip():
            continue
        question = str(notice['question']).strip()
        context = str(notice.get('context') or '').strip()
        title = str(notice.get('title') or question.splitlines()[0])[:160]
        kind = notice.get('kind') if notice.get('kind') in ITEM_KINDS else 'attention'
        importance = 'high' if notice.get('importance') == 'high' else 'normal'
        urgency = 'urgent' if notice.get('urgency') == 'urgent' else 'normal'
        priority_reason = str(notice.get('priority_reason') or '')[:500]
        content = json.dumps([title, question, context, kind], ensure_ascii=False)
        if importance != 'normal' or urgency != 'normal' or priority_reason:
            content = json.dumps([title, question, context, kind, importance, urgency, priority_reason], ensure_ascii=False)
        digest = hashlib.sha256(content.encode()).hexdigest()
        identity = notice.get('id') or str(result.get('batch_id') or row['key']) + ':' + digest
        ident = hashlib.sha256((scope + ':' + str(identity)).encode()).hexdigest()
        yield {'id': ident, 'scope': scope, 'source_key': row['key'],
               'sender': event.get('sender_open_dingtalk_id', ''),
               'source': json.dumps(event, ensure_ascii=False), 'title': title,
               'question': question, 'context': context, 'kind': kind, 'token': digest,
               'created': row.get('received') or time.time(), 'source_version': version,
               'dingtalk': notice.get('dingtalk'),
               'importance': importance, 'urgency': urgency, 'priority_reason': priority_reason}


def capture_items(store, row):
    """Persist owner concerns before a later turn can overwrite its inbox result.

    The caller owns the store transaction. Repeated snapshots and multi-input
    batches reuse the same notice ID; completed concerns are never reopened by
    a delivery receipt or an unchanged replay.
    """
    marks = acknowledgements(store)
    created=False
    for item in _item_specs(row):
        previous = store.db.execute('SELECT token,source_version FROM owner_items WHERE id=?', (item['id'],)).fetchone()
        if previous and previous['source_version'] > item['source_version']:
            continue
        if previous and previous['token'] == item['token']:
            if previous['source_version'] < item['source_version']:
                store.db.execute('UPDATE owner_items SET source_version=? WHERE id=?', (item['source_version'], item['id']))
            continue
        stamp = time.time()
        state = 'done' if handled(row, marks) else 'todo'
        if previous:
            store.db.execute('''UPDATE owner_items SET title=?,question=?,context=?,kind=?,
                token=?,status='todo',revision=revision+1,updated=?,source_version=? WHERE id=?''',
                (item['title'], item['question'], item['context'], item['kind'], item['token'], stamp, item['source_version'], item['id']))
        else:
            created=True
            store.db.execute('INSERT INTO owner_items(id,scope,source_key,sender,source,title,question,context,kind,status,token,revision,created,updated,source_version) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                tuple(item[k] for k in ('id', 'scope', 'source_key', 'sender', 'source', 'title', 'question', 'context', 'kind'))
                + (state, item['token'], 1, item['created'], stamp, item['source_version']))
            if item['dingtalk']:
                sync=item['dingtalk']
                store.db.execute("UPDATE owner_items SET ding_state='queued',ding_owner=?,ding_profile=?,ding_reply_token=? WHERE id=?",
                                 (sync['owner'],sync['profile'],sync.get('reply_token') or '',item['id']))
        store.db.execute('UPDATE owner_items SET importance=?,urgency=?,priority_reason=? WHERE id=?',
                         (item['importance'], item['urgency'], item['priority_reason'], item['id']))
    return created


def _proactive_row(store, ident):
    from chat_context import SCOPE_SQL
    action = store.db.execute('SELECT * FROM proactive_actions WHERE id=?', (ident,)).fetchone()
    if not action:
        return None
    source = store.db.execute(f'SELECT * FROM inbox WHERE ({SCOPE_SQL})=? ORDER BY received DESC LIMIT 1', (action['scope'],)).fetchone()
    event = json.loads(source['payload']) if source else {
        'channel': 'mention' if action['scope'].startswith('group:') else 'direct',
        'conversation_id': action['scope'].split(':', 1)[1],
        'sender_open_dingtalk_id': action['scope'].split(':', 1)[1],
        'sender': action['scope'].split(':', 1)[1], 'content': '本人发起的主动发言', 'message_id': ''}
    return {'key': 'proactive:' + ident, 'payload': json.dumps(event),
            'result': action['result'], 'status': action['status'], 'received': action['created']}


def capture_proactive_items(store, ident):
    with store.lock, store.db:
        row = _proactive_row(store, ident)
        if row:
            capture_items(store, row)


def items_snapshot(store, cfg):
    """Migrate old notices and expose a separate, durable owner work queue."""
    from chat_context import cached_group
    cfg = audience_scope.current(cfg)
    allowed = {} if cfg.get('global_dialogue_enabled') is True else {p['open_id']: p['name'] for p in cfg['allowlist']}
    with store.lock, store.db:
        for row in store.db.execute("SELECT * FROM inbox WHERE json_array_length(result,'$.owner_notices')>0").fetchall():
            capture_items(store, row)
        for row in store.db.execute("SELECT id FROM proactive_actions WHERE json_array_length(result,'$.owner_notices')>0").fetchall():
            capture_proactive_items(store, row['id'])
        items = []
        for raw in store.db.execute("SELECT * FROM owner_items ORDER BY created DESC,id"):
            item = dict(raw)
            source = json.loads(item.pop('source'))
            if not audience_scope.event_allowed(cfg, source, allow_configured_contact=item['source_key'].startswith('proactive:'), manual=True):
                continue
            item.pop('source_version')
            for field in ('ding_owner','ding_profile','ding_reply_token'):item.pop(field)
            item['token'] += ':' + str(item.pop('revision'))
            known_name = allowed.get(item['sender'])
            if item['scope'].startswith('group:'):
                cid = source.get('conversation_id') or ''
                item['source_name'] = cached_group(store, cid).get('title') or '群聊 · ' + cid
                sender_name = source.get('sender') or known_name or '群成员'
            else:
                sender_name = source.get('sender') or known_name or '私聊联系人'
                item['source_name'] = known_name or sender_name
            item.update(source_message=source.get('content') or '[非文字消息]',
                        source_message_id=source.get('message_id', ''),
                        source_sender=sender_name,
                        status_label=ITEM_STATES[item['status']], kind_label=ITEM_KINDS[item['kind']])
            items.append(item)
        return items


def sync_next_todo(store, cfg, launch_guard, run_dws):
    """Mirror one new owner notice. Persist submission before the non-idempotent write."""
    from contextlib import contextmanager
    from reply_control import RepliesPaused, stopped_reply
    owner=cfg.get('self_user_id')
    if not owner or ',' in owner:return
    with store.lock,store.db:
        item=store.db.execute("""SELECT * FROM owner_items WHERE ding_owner=? AND ding_profile=?
            AND ding_state IN ('queued','submitting') ORDER BY CASE ding_state WHEN 'submitting' THEN 0 ELSE 1 END,created LIMIT 1""",
            (owner,cfg['profile'])).fetchone()
        if item is None:return
        if item['ding_state']=='queued' and (item['status']=='done' or stopped_reply(store,item['scope'],item['ding_reply_token'])):
            store.db.execute("UPDATE owner_items SET ding_state='cancelled' WHERE id=?",(item['id'],))
            return
        store.db.execute("UPDATE owner_items SET ding_state='submitting' WHERE id=?",(item['id'],))
    marker='[分身 '+item['id'][:12]+']'
    title=marker+' '+' '.join(item['title'].split())[:100]
    priority='40' if item['urgency']=='urgent' else '30' if item['importance']=='high' else '20'
    task_id=item['ding_task_id']
    state='unknown'
    @contextmanager
    def before_create():
        with launch_guard():
            if stopped_reply(store,item['scope'],item['ding_reply_token']):
                raise RepliesPaused('来源回复已终止')
            yield
    if item['ding_state']=='queued':
        try:
            result=run_dws(['todo','task','create','--title',title,'--executors',owner,'--priority',priority],
                           cfg,15,launch_guard=before_create)
            created=result.get('result',result)
            task_id=created.get('taskId') or created.get('todoTaskId') or ''
            if task_id:
                with store.lock,store.db:
                    store.db.execute('UPDATE owner_items SET ding_task_id=? WHERE id=?',(task_id,item['id']))
        except RepliesPaused:
            state='queued'
        except Exception as exc:
            error=getattr(exc,'error',{})
            if isinstance(error,dict) and error.get('reason') in (
                    'confirmation_required','invalid_argument','permission_denied','unauthorized'):
                state='failed'
    try:
        if not task_id and state=='unknown':
            found=run_dws(['todo','task','list','--role-types','executor','--page','1','--size','20'],cfg,15)
            matches={row.get('taskId') or row.get('id') for row in found['result']['todoCards']
                     if row.get('subject',row.get('title'))==title}
            if len(matches)==1:task_id=matches.pop() or ''
        if task_id:
            state='unverified'
            result=run_dws(['todo','task','get','--task-id',task_id],cfg,15)
            detail=result['result']['todoDetailModel']
            if detail.get('taskId')==task_id and detail.get('subject')==title and owner in detail.get('executorIds',[]):
                state='synced'
    except Exception:
        pass  # Keep the original write state and ID for owner reconciliation.
    with store.lock,store.db:
        store.db.execute('UPDATE owner_items SET ding_state=?,ding_task_id=? WHERE id=?',(state,task_id,item['id']))


def set_item_status(store, cfg, ident, expected, state):
    if state not in ITEM_STATES:
        raise ValueError('事项状态无效')
    with store.lock, store.db:
        item = store.db.execute('SELECT * FROM owner_items WHERE id=?', (ident,)).fetchone()
        if not item or not audience_scope.event_allowed(cfg, json.loads(item['source']), allow_configured_contact=item['source_key'].startswith('proactive:'), manual=True):
            raise ValueError('找不到当前名单内的关注事项')
        if item['token'] + ':' + str(item['revision']) != expected:
            return {'state': 'stale', 'reason': '事项已经更新，请查看最新内容后再处理。'}
        if item['status'] != state:
            stamp = time.time()
            store.db.execute('UPDATE owner_items SET status=?,revision=revision+1,updated=? WHERE id=?', (state, stamp, ident))
            # Mark the old conversation-level concern only when all its current
            # independent notices are done. No message or delivery is changed.
            candidates = [dict(r) for r in store.db.execute("SELECT * FROM inbox WHERE json_array_length(result,'$.owner_notices')>0")]
            candidates.extend(_proactive_row(store, r['id']) for r in store.db.execute("SELECT id FROM proactive_actions WHERE json_array_length(result,'$.owner_notices')>0").fetchall())
            for row in candidates:
                specs = list(_item_specs(row))
                if not any(s['id'] == ident for s in specs):
                    continue
                statuses = [store.db.execute('SELECT status,token FROM owner_items WHERE id=?', (s['id'],)).fetchone() for s in specs]
                all_done = all(s and s['status'] == 'done' and s['token'] == spec['token'] for s, spec in zip(statuses, specs))
                if all_done and token(row):
                    store.db.execute('INSERT INTO owner_handling VALUES(?,?,?) ON CONFLICT(key) DO UPDATE SET token=excluded.token,handled_at=excluded.handled_at', (row['key'], token(row), stamp))
                else:
                    store.db.execute('DELETE FROM owner_handling WHERE key=?', (row['key'],))
    return {'state': 'done', 'item_id': ident, 'item_status': state, 'reason': '此事项已标为' + ITEM_STATES[state] + '。'}


def token(row):
    if row['status'] not in ATTENTION:return ''
    result = json.loads(row['result'] or '{}')
    fields = ('batch_id', 'idempotency_key', 'delivery_ids', 'reply_draft')
    if row['status'] != 'send_unknown':
        fields += ('reason', 'summary', 'proposed_updates')
        if result.get('owner_notices'):fields += ('owner_notices',)
    # Receipt diagnostics can change while delivery remains unknown. They do
    # not create a new owner task; a new decision, draft or send does.
    value = [row['status'], {k:result.get(k) for k in fields}]
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def acknowledgements(store):
    with store.lock:
        return {r['key']:dict(r) for r in store.db.execute('SELECT * FROM owner_handling')}


def handled(row, marks):
    mark = marks.get(row['key'])
    return bool(mark and token(row) and mark['token'] == token(row))


def mark_done(store, cfg, anchor, items=None):
    from chat_context import SCOPE_SQL, scope_key
    scope = scope_key(json.loads(anchor['payload']))
    audience_scope.require_event(cfg,json.loads(anchor['payload']),allow_configured_contact=anchor['key'].startswith('owner-request:'),manual=True)
    if items is not None and (not isinstance(items, list) or len(items) > 80):
        raise ValueError('待处理事项列表无效，请刷新后重试')
    with store.lock, store.db:
        rows = {r['key']:r for r in store.db.execute(f'SELECT * FROM inbox WHERE ({SCOPE_SQL})=?', (scope,)) if audience_scope.event_allowed(cfg,json.loads(r['payload']),manual=True)}
        rows.update({'proactive:'+r['id']:{'key':'proactive:'+r['id'],'status':r['status'],'result':r['result']}
                     for r in store.db.execute('SELECT id,status,result FROM proactive_actions WHERE scope=?',(scope,))})
        if items is None:items = [{'key':r['key'], 'token':token(r)} for r in rows.values() if token(r)]
        # Validate every key before writing anything; never acknowledge a task
        # from another chat or a newer version than the one the user saw.
        if any(not isinstance(i, dict) or i.get('key') not in rows for i in items):
            raise ValueError('只能处理当前会话内的事项')
        marks = acknowledgements(store)
        changed = count = 0
        stamp = time.time()
        for key, expected in {i['key']:i.get('token') for i in items}.items():
            row = rows[key]
            current = token(row)
            if not current or current != expected:changed += 1;continue
            if handled(row, marks):continue
            store.db.execute('INSERT INTO owner_handling VALUES(?,?,?) ON CONFLICT(key) DO UPDATE SET token=excluded.token,handled_at=excluded.handled_at',
                             (key, current, stamp))
            count += 1
            # Legacy batch acknowledgement still updates the same independent
            # items, but the board itself always sends exactly one item ID.
            source = _proactive_row(store, key[len('proactive:'):]) if key.startswith('proactive:') else row
            for item in _item_specs(source):
                store.db.execute("UPDATE owner_items SET status='done',revision=revision+1,updated=? WHERE id=? AND status!='done'", (stamp, item['id']))
    reason = f'已将 {count} 条记录标为本人已处理，发送回执仍保留。' if count else '当前已无可标记的待处理事项。'
    if changed:reason += f' {changed} 条记录状态已更新，请查看最新事项。'
    return {'state':'done' if count or not changed else 'stale', 'reason':reason, 'handled_count':count, 'changed_count':changed}
