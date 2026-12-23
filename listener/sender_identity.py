"""Verify DWS message authors before permitting automatic dialogue."""
import json
import re
import time

import audience_scope


def _matching_message(event, result):
    matches = [message for message in result if isinstance(message,dict)
               and event.get('message_id') and message.get('openMessageId') == event['message_id']]
    if len(matches) != 1:
        return None
    message = matches[0]
    if (message.get('openConversationId') == event.get('conversation_id')
            and message.get('senderOpenDingTalkId') == event.get('sender_open_dingtalk_id')):
        return message


def _directory_candidate(sender, candidates, *, contacts=False):
    matches = [row for row in candidates if isinstance(row,dict) and row.get('openDingTalkId') == sender]
    for row in matches:
        meta = row.get('meta') or {}
        if isinstance(meta,dict) and (meta.get('botOpenDingTalkId') or meta.get('functionId')):
            return 'automated', None
    people = {row['userId'] for row in matches
              if row.get('sourceType','person' if contacts else None) == 'person' and _text(row.get('userId'))}
    return (None,people.pop()) if len(people) == 1 else ('unverified',None)


def _text(value):
    return isinstance(value,str) and value.strip().casefold() not in ('','null','none')


def _query_error(exc):
    error = getattr(exc, 'error', None)
    if isinstance(error, dict):
        for field in ('server_error_code', 'reason', 'category'):
            code = str(error.get(field) or '')
            if re.fullmatch(r'[A-Za-z0-9_.-]{1,64}', code):
                return code
    return type(exc).__name__


def _employee_checks(rows):
    by_id = {}
    for entry in rows:
        person = entry.get('orgEmployeeModel') if isinstance(entry,dict) else None
        if not isinstance(person,dict) or not _text(person.get('orgUserId')):
            continue
        by_id.setdefault(person['orgUserId'],[]).append(person)
    result = {}
    for ident, matches in by_id.items():
        if len(matches)!=1:
            result[ident] = '员工记录重复'
            continue
        person=matches[0]
        dept = any(_text(row.get('deptName')) for row in person.get('depts') or [] if isinstance(row,dict))
        position = _text(person.get('orgTitle')) or any(
            _text(row.get('title')) for row in person.get('positions') or [] if isinstance(row,dict))
        role = any(_text(row.get('name')) for row in person.get('labels') or [] if isinstance(row,dict))
        missing = [name for name,ok in [('工号',_text(person.get('jobNumber'))),
                   ('部门',dept),('职位或角色',position or role)] if not ok]
        result[ident] = '缺少'+'、'.join(missing) if missing else ''
    return result


def verify_pending(store, cfg, run_dws, cache, *, clock=time.time):
    """Batch exact-message lookups. Resolve unfamiliar people by exact directory ID."""
    audience, allowed = audience_scope.sql(cfg, verified_only=False)
    now = clock()
    with store.lock:
        rows = store.db.execute(f"""SELECT key,payload,received FROM inbox
            WHERE status='pending' AND ({audience}) AND sender!=?
              AND COALESCE(json_extract(payload,'$.sender_identity'),'') IN ('','human')
              AND COALESCE(json_extract(payload,'$.sender_check_after'),0)<=?
            ORDER BY rowid LIMIT 50""", [*allowed,cfg.get('self_open_id',''),now]).fetchall()
    if not rows:
        return {}
    events = [json.loads(row['payload']) for row in rows]
    # Allow slow CLI startup on retries without delaying the normal path.
    retry_timeout = max((0, 35, 60)[min(2, max(0, event.get('sender_check_attempt',0)))] for event in events)
    ids = list(dict.fromkeys(event['message_id'] for event in events
                             if isinstance(event.get('message_id'),str) and ',' not in event['message_id']))
    outcome = {}
    message_error = ''
    messages = []
    try:
        if ids:
            result = run_dws(['chat','message','list-by-ids','--msg-ids',','.join(ids)],cfg,retry_timeout or 15)
            if not isinstance(result['result']['messages'],list):
                raise ValueError('消息身份回读结构不符')
            messages = result['result']['messages']
    except Exception as exc:
        message_error = _query_error(exc)
    known = {person['open_id']:person.get('user_id') for person in audience_scope.current(cfg)['allowlist']}
    looked_up = {}
    employee_ids = {}
    checked = []
    bot_accounts = set()
    for row,event in zip(rows,events):
        message = _matching_message(event,messages)
        decision = None
        key = None
        stage = '原消息回读'
        error = message_error
        if not error:
            matches = [m for m in messages if isinstance(m,dict) and m.get('openMessageId') == event.get('message_id')]
            if not matches:
                error = '未返回原消息'
            elif len(matches)>1:
                error = '原消息重复'
            elif message is None:
                error = '会话不匹配' if matches[0].get('openConversationId') != event.get('conversation_id') else '发送人不匹配'
            else:
                error = '缺少发送类型'
        if message is not None:
            sender = event['sender_open_dingtalk_id']
            if audience_scope.dws_sent(message):
                event['messageAiSendFlag'] = 'DWS'
            if audience_scope.automated(message,cfg,intake=True):
                if audience_scope.bot_author(message):
                    bot_accounts.add(sender)
                decision = 'automated'
            elif str(message.get('sendType') or '').casefold() == 'user':
                display = str(message.get('sender') or '').strip()
                key = (sender,display)
                previous = cache.get(key)
                if previous and previous[0] == audience_scope.VERIFIED_SENDER and previous[1] > now:
                    decision = previous[0]
                elif _text(known.get(sender)):
                    employee_ids[key] = known[sender]
                elif _text(display):
                    alternate = any(f['stage']=='人员搜索' for f in event.get('sender_check_failures',[]))
                    stage = '通讯录搜索' if alternate else '人员搜索'
                    lookup = (key,stage)
                    if lookup not in looked_up:
                        if len(looked_up)>=5:
                            continue
                        try:
                            if alternate:
                                response = run_dws(['contact','+search-user','--query',display],cfg,retry_timeout or 25)
                                people = response['data']['users'] if response.get('ok') is True else None
                            else:
                                people = run_dws(['aisearch','person','--query',display,'--dimension','name'],cfg,retry_timeout or 12)['result']
                            if not isinstance(people,list) or not all(isinstance(p,dict) for p in people):
                                looked_up[lookup] = (None,None,'人员查询结构不符')
                            elif not people:
                                looked_up[lookup] = (None,None,'未返回人员')
                            else:
                                candidate, uid = _directory_candidate(sender,people,contacts=alternate)
                                looked_up[lookup] = (candidate,uid,'发送人开放 ID 未匹配唯一员工')
                        except Exception as exc:
                            looked_up[lookup] = (None,None,_query_error(exc))
                    decision,uid,error = looked_up[lookup]
                    if decision == 'automated':
                        bot_accounts.add(sender)
                    if uid:
                        employee_ids[key] = uid
                else:
                    error = '缺少发送人姓名'
                    decision = 'unverified'
            elif message.get('sendType'):
                error = '非用户发送类型'
                decision = 'unverified'
        checked.append((row,event,decision,key,stage,error))
    ids = list(dict.fromkeys(uid for uid in employee_ids.values() if ',' not in uid))
    employees = {}
    contact_error = ''
    if ids:
        try:
            records = run_dws(['contact','user','get','--ids',','.join(ids)],cfg,retry_timeout or 15)
            if not isinstance(records['result'],list):
                raise ValueError('员工通讯录回读结构不符')
            employees = _employee_checks(records['result'])
        except Exception as exc:
            contact_error = _query_error(exc)
    finished = clock()
    for row,event,decision,key,stage,error in checked:
        if key in employee_ids:
            stage = '员工详情'
            uid = employee_ids[key]
            error = contact_error or employees.get(uid,'未返回对应员工')
            if not error:
                decision = audience_scope.VERIFIED_SENDER
                cache[key] = (decision,finished+3600)
            elif uid in employees:
                decision = 'unverified'
        event.pop('sender_check_after',None)
        attempt = event.pop('sender_check_attempt',0)+1
        if decision in (None,'unverified'):
            issue = dict(stage=stage,reason=error,attempt=attempt,at=finished)
            event['sender_check_failures'] = (event.get('sender_check_failures',[])+[issue])[-3:]
            outcome['error'] = stage+'：'+error
            delay = 5 if attempt==1 else 15
            if decision is None and attempt<3 and finished+delay-row['received'] < cfg.get('max_reply_age_seconds',3600):
                event.update(sender_check_attempt=attempt,sender_check_after=finished+delay)
            else:
                decision = 'unverified'
        if decision:
            event['sender_identity'] = decision
        status = 'pending' if decision in (None,audience_scope.VERIFIED_SENDER) else 'ignore'
        result = None
        if status == 'ignore':
            reason = ('钉钉机器人或应用消息，已跳过自动回复。' if decision == 'automated'
                      else f'身份核验第{attempt}次失败（{stage}）：{error}，未触发自动回复。')
            result = json.dumps({'decision':'ignore','summary':reason,'reason':reason},ensure_ascii=False)
        with store.lock,store.db:
            cursor = store.db.execute("""UPDATE inbox SET payload=?,status=?,result=COALESCE(?,result)
                WHERE key=? AND payload=? AND status='pending'""",
                (json.dumps(event,ensure_ascii=False),status,result,row['key'],row['payload']))
            if cursor.rowcount and event['sender_open_dingtalk_id'] in bot_accounts:
                store.db.execute("INSERT OR IGNORE INTO app_state(key,value) VALUES(?,?)",
                                 ('focus_bot:'+event['sender_open_dingtalk_id'], 'dingtalk'))
        if cursor.rowcount:
            outcome[decision or 'retry'] = outcome.get(decision or 'retry',0)+1
    for key,previous in list(cache.items()):
        if previous[0]!=audience_scope.VERIFIED_SENDER or previous[1]<=finished:
            cache.pop(key,None)
    return outcome
