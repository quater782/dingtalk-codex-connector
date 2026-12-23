"""Search captured work conversations, retaining source dates and delivery evidence."""
import datetime as dt
import json
import time
from local_context import clean, query_matchers, spec
from chat_context import scope_key


def timestamp(value):
    if not value:return None
    try:
        if isinstance(value, (int, float)) or str(value).replace('.', '', 1).isdigit():
            stamp = float(value)
            return stamp / 1000 if stamp > 100000000000 else stamp
        parsed = dt.datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        # Source dates without an offset are DingTalk's China business time.
        if parsed.tzinfo is None:parsed = parsed.replace(tzinfo=dt.timezone(dt.timedelta(hours=8)))
        return parsed.timestamp()
    except (ValueError, TypeError, OverflowError):return None


def search(store, cfg, query, limit=8):
    if not isinstance(query, str) or not 2 <= len(query) <= 100:
        raise ValueError('用 2–100 字的系统名与问题关键词检索，空格分隔')
    if type(limit) is not int or not 1 <= limit <= 20:raise ValueError('返回条数应为 1–20')
    allowed = [p['open_id'] for p in cfg['allowlist'] if not p.get('self_test')]
    if not allowed:return {'hits': [], 'partial': True, 'scope': '仅本工作台已收录的授权同事消息'}
    matchers = query_matchers(query)
    marks = ','.join('?' for _ in allowed)
    with store.lock:
        rows = store.db.execute(f'SELECT * FROM inbox WHERE sender IN ({marks}) ORDER BY received DESC LIMIT 3001', allowed).fetchall()
        outbound = store.db.execute('SELECT * FROM outbox ORDER BY created DESC LIMIT 3001').fetchall()
    replies = {}
    for raw in outbound[:3000]:
        sent = dict(raw)
        for key in json.loads(sent['inputs']):replies.setdefault(key, []).append(sent)
    hits = []; deadline = time.monotonic() + 3; scanned = 0
    for raw in rows[:3000]:
        if time.monotonic() > deadline:break
        scanned += 1; row = dict(raw); event = json.loads(row['payload'])
        content = str(event.get('content') or '')
        answer_rows = replies.get(row['key'], [])
        corpus = content + '\n' + '\n'.join(r['body'] for r in answer_rows)
        if sum(bool(p.search(corpus)) for p in matchers) < min(2, len(matchers)):continue
        source_time = timestamp(event.get('create_time')) or timestamp(event.get('event_time'))
        stamp = source_time or row['received']
        answers = [{'text': clean(r['body'])[:6000], 'created_at': r['created'],
                    'delivery': r['status'], 'verified_sent': r['status'] == 'sent',
                    'message_id': json.loads(r['result']).get('sent_message_id'),
                    'business_confirmed': False} for r in answer_rows[:5]]
        hits.append({'message_id': event['message_id'], 'conversation_id': row['conversation'],
                     'scope': scope_key(event), 'sender': event['sender'],
                     'source_time': event.get('create_time') or event.get('event_time'),
                     'sort_time': stamp, 'time_basis': 'source' if source_time else 'received_fallback',
                     'text': clean(content)[:6000], 'replies': answers,
                     'replies_partial': len(answer_rows) > 5})
    hits.sort(key=lambda r: r['sort_time'], reverse=True)
    return {'query': query, 'hits': hits[:limit], 'order': 'source_time_desc',
            'partial': True, 'local_scan_limited': scanned < len(rows) or len(outbound) > 3000,
            'has_more_matches': len(hits) > limit,
            'scope': '仅本工作台已收录的授权工作会话，不包含完整钉钉历史；继续用实时消息搜索和原文读取核验。',
            'warning': '匹配按原消息时间从新到旧；发送成功不等于方案获业务确认。比较相同场景的最终确认/生效时间；草稿、AI回复和接收时间不能覆盖已确认方案。其他会话的个人信息不得转发。'}


TOOLS = [spec('solution_history_search',
    '咨询先查：搜索已收录工作聊天及对应回复，按原消息时间倒序，返回来源与投递状态。命中后结合钉钉原始前后文核验最新有效方案；本地无命中不等于历史没有解法。',
    {'query': {'type': 'string'}, 'limit': {'type': 'integer', 'minimum': 1, 'maximum': 20}}, ['query'])]
