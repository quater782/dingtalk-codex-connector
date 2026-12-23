"""Supervisor-owned, durable at-most-once send attempts. No model tools."""
import hashlib
import audience_scope
import owner_context
import json
import time
import threading

class NewMessages(ValueError):
    """Regenerate automatically; normal conversation is not a human decision."""

class EditedMessage(NewMessages):
    pass


def target_args(event):
    if event['channel']=='mention' or event.get('type')==audience_scope.MENTION:
        return ['--group',event['conversation_id']]
    return ['--open-dingtalk-id',event['sender_open_dingtalk_id']]


def history_args(event, limit=20):
    return ['chat','+chat-messages',*target_args(event),'--limit',str(limit),'--no-reactions']


def preflight(events, history, cfg, own_ack=None, context_head=None, manual=False):
    if history.get('partial') or history.get('failures') or history.get('failedCount'):
        raise ValueError('最新聊天读取不完整，暂不自动回复')
    messages=history.get('messages')
    if not isinstance(messages,list):
        raise ValueError('无法验证最新聊天结构')
    source=events[-1]
    positions=[]
    for event in events:
        found=[(i,m) for i,m in enumerate(messages) if m.get('messageId')==event['message_id']]
        if len(found)!=1:
            raise ValueError('触发消息不在最近聊天中，暂不自动回复')
        i,m=found[0]
        if m.get('conversationId')!=event['conversation_id'] or m.get('senderId')!=event['sender_open_dingtalk_id']:
            raise ValueError('触发消息的会话或发送人不符')
        if not manual and (m.get('text') or '').strip()!=(event.get('content') or '').strip():
            raise EditedMessage('对方修改了原消息，读取修改后的内容继续回答')
        positions.append(i)
    # DWS message-list.v1 returns newest first. A human reply takes precedence.
    owned=set(own_ack or []) if isinstance(own_ack,list) else {own_ack}
    def relevant(m):
        return m.get('messageId') not in owned and not owner_context.automatic_history(m, cfg['self_open_id'])
    newer=[m for m in messages[:min(positions)] if relevant(m)]
    self_test=cfg.get('self_test_enabled') and source['sender_open_dingtalk_id']==cfg['self_open_id'] and source['conversation_id']==cfg.get('self_test_conversation_id')
    if not manual and not self_test and any(m.get('senderId')==cfg['self_open_id'] for m in newer):
        return '本人已经回复，跳过自动发送'
    if manual:
        return None
    known_head=next((i for i,m in enumerate(messages) if m.get('messageId')==context_head),None)
    unexpected=[m for m in messages[:known_head] if relevant(m)] if known_head is not None else newer
    if cfg.get('continuous_conversations'):
        known_inputs={e['message_id'] for e in events}
        unexpected=[m for m in unexpected if m.get('senderId')==source['sender_open_dingtalk_id'] and m.get('messageId') not in known_inputs]
        if self_test:unexpected=[m for m in unexpected if m.get('messageAiSendFlag')!='DWS']
    if unexpected:
        raise NewMessages('对方有新补充，合并后继续回答')
    return None


def receipt_fields(receipt):
    # Do not traverse referencedMessage: its ID is the incoming message ID.
    nodes=[receipt]
    for key in ('data','result','sendReceipt','messageRef'):
        if isinstance(receipt.get(key),dict):
            nodes.append(receipt[key])
    if isinstance(receipt.get('result'),dict) and isinstance(receipt['result'].get('result'),dict):
        nodes.append(receipt['result']['result'])
    mid=task=None
    for node in nodes:
        mid=mid or node.get('messageId') or node.get('openMessageId')
        task=task or node.get('openTaskId')
    return mid,task


def resolve_message_id(receipt,cfg,run_dws):
    """Resolve an asynchronous send receipt with bounded reads, never resend."""
    import time
    mid,task=receipt_fields(receipt)
    if not task or mid:return mid
    for attempt in range(3):
        value=run_dws(['chat','+messages-query-send-status','--open-task-id',task],cfg,12)
        mid,_=receipt_fields(value)
        if mid:return mid
        if attempt<2:time.sleep(.5)
    return None


def body_matches_readback(expected, actual):
    """Accept only observed numeric en/em-dash normalization in a full readback."""
    expected,actual=expected.strip(),actual.strip()
    if len(expected)!=len(actual):
        return False
    # DWS live readbacks on 2026-10-13 changed 15:49—15:57 and 10–20 to
    # ASCII '-', but preserved word dashes and U+2212 mathematical minus.
    # Keep this directional and character-exact everywhere else; no fuzzy
    # matching, Unicode-wide normalization, digit changes, or truncation.
    return all(a==e or (a=='-' and e in '\u2013\u2014' and 0<i<len(expected)-1
        and expected[i-1] in '0123456789' and expected[i+1] in '0123456789')
        for i,(e,a) in enumerate(zip(expected,actual)))


def verified_message(data, mid, event, body, cfg, quoted_id=None, *, mention_body=None):
    nodes=data.get('messages',[])
    if isinstance(data.get('data'),dict):
        nodes=nodes or data['data'].get('messages',[])
    if (not mid or not event.get('conversation_id') or not cfg.get('self_open_id')
            or data.get('partial') or data.get('complete') is False or data.get('success') is False
            or data.get('failures') or data.get('failedCount')):
        return False
    matches=[m for m in nodes if isinstance(m,dict) and m.get('messageId')==mid]
    if len(matches)!=1:return False
    m=matches[0]
    if (m.get('conversationId')!=event['conversation_id'] or m.get('senderId')!=cfg['self_open_id']
            or (quoted_id and (m.get('quotedMessage') or {}).get('messageId')!=quoted_id)):
        return False
    expected=(body,mention_body) if mention_body else (body,)
    actual=m.get('text') or ''
    if any(body_matches_readback(text,actual) for text in expected):return True
    # Only accept the exact DWS group quote prefix for this original sender.
    if m.get('messageAiSendFlag')!='DWS':return False
    if (quoted_id and quoted_id==event.get('message_id') and event.get('conversation_kind')=='group'
            and event.get('sender') and event.get('sender_open_dingtalk_id') not in (None,'',cfg['self_open_id'])
            and not mention_body and actual=='@'+event['sender']+'  '+body):
        return True
    # DWS flattens a line break to exactly two spaces in some quoted texts.
    if not quoted_id or quoted_id!=event.get('message_id') or mention_body:return False
    if '\n' in body and '  ' not in body and actual.replace('  ','\n')==body:return True
    # One inline-code span rendered as emphasis, with the entire content intact.
    return (body.count('`')==2 and '**' not in body and '\n' not in body
            and actual==body.replace('`','**'))


def save_result(store,batch,result):
    if result.get('purpose') in ('ack','holding'):
        pending=dict(result['pending_result'])
        phase=result['purpose']
        pending.update({phase+'_state':result['decision'],phase+'_text':result['reply_draft'],
            phase+'_sent_message_id':result.get('sent_message_id'),phase+'_reason':result.get('reason')})
        store.finish(batch,pending)
    else:
        store.finish(batch,result)


def send_reply(batch, result, cfg, store, notifier, run_dws, now, cancel=None):
    event=json.loads(batch[-1]['payload'])
    key=(event['conversation_id'],event['sender_open_dingtalk_id'])
    with store.lock:lock=store.send_locks.setdefault(key,threading.RLock())
    with lock:return _send_reply(batch,result,cfg,store,notifier,run_dws,now,cancel)


def _send_reply(batch, result, cfg, store, notifier, run_dws, now, cancel=None):
    if (cfg.get('mode')!='auto_reply' and not result.get('manual_reply')) or not cfg.get('send_authorized') or result['decision']!='draft_ready':
        return result
    events=[json.loads(row['payload']) for row in batch]
    source=events[-1]
    body=result['reply_draft'].strip()
    allowed={p['open_id'] for p in cfg['allowlist']}
    phase=result['purpose']+':' if result.get('purpose') in ('ack','holding') else ''
    if result.get('manual_reply') and result.get('manual_action_id'):
        import re
        if not re.fullmatch('[a-f0-9]{32}',result['manual_action_id']):
            raise ValueError('Invalid desktop action id')
        phase='manual:'+result['manual_action_id']+':'
    ident='twin-'+hashlib.sha256((phase+cfg['profile']+'\0'+'\0'.join(sorted(r['key'] for r in batch))).encode()).hexdigest()[:48]
    reserved=False
    try:
        if result.get('reply_to_message_id'):
            quoted=next((e for e in events if e['message_id']==result['reply_to_message_id']),None)
            if quoted is None:
                raise ValueError('引用目标必须是本轮同一会话的真实来信')
            source=quoted
        manual=result.get('manual_reply') is True
        if not cfg.get('self_open_id') or any(not audience_scope.event_allowed(cfg,e,manual=manual) or e['type'] not in ('user_im_message_receive_o2o','user_im_message_receive_at') for e in events):
            raise ValueError('发送范围验证失败')
        if any(e['conversation_id']!=source['conversation_id'] or e['sender_open_dingtalk_id']!=source['sender_open_dingtalk_id'] for e in events):
            raise ValueError('禁止混合会话或发送人的发送任务')
        if result.get('proposed_updates') or not body or len(body)>2000:
            raise ValueError('回复包含待执行事项或正文不符合发送限制')
        if not result.get('manual_reply') and time.time()-min(r['received'] for r in batch)>cfg.get('max_reply_age_seconds',1800):
            raise ValueError('消息已超过自动回复时限，保留草稿供本人处理')
        with store.lock:
            existing=store.db.execute('SELECT * FROM outbox WHERE id=?',(ident,)).fetchone()
            if existing:
                return json.loads(existing['result'])
            if result.get('manual_reply') and store.db.execute("SELECT 1 FROM outbox o JOIN outbox_inputs i ON i.outbox_id=o.id WHERE o.status IN ('unknown','sending') AND o.body=? AND i.input_key LIKE ? LIMIT 1",(body,'%'+batch[-1]['key'])).fetchone():
                raise ValueError('相同内容上次发送结果尚未核实，已阻止重复发送')
            if not result.get('manual_reply'):
                for previous in store.db.execute('SELECT inputs,result FROM outbox WHERE created>?',(min(r['received'] for r in batch),)):
                    if not json.loads(previous['result']).get('manual_reply'):continue
                    for input_key in json.loads(previous['inputs']):
                        original=store.db.execute('SELECT conversation,sender FROM inbox WHERE key=?',(input_key,)).fetchone()
                        if original and original['conversation']==source['conversation_id'] and original['sender']==source['sender_open_dingtalk_id']:
                            result={**result,'decision':'ignore','reason':'本人已在工作台接管回复'}
                            save_result(store,batch,result)
                            return result
            if not result.get('manual_reply') and store.db.execute('SELECT COUNT(*) FROM outbox WHERE created>?',(time.time()-3600,)).fetchone()[0]>=cfg.get('max_replies_per_hour',20):
                raise ValueError('本小时自动回复次数已达上限')
        with store.lock:
            ours=[v.get('sent_message_id') for r in store.db.execute("SELECT result FROM outbox WHERE status='sent'")
                if not (v:=json.loads(r[0])).get('manual_reply')]
        # A workbench click is the user's final authorization. The reply shortcut
        # validates the source message identity itself; no model or stale-draft gate.
        skip=None if result.get('manual_reply') else preflight(events,run_dws(history_args(source,min(100,max(30,len(events)*2+10))),cfg),cfg,
            ours+[result.get('ack_sent_message_id'),result.get('holding_sent_message_id')],result.get('context_head_id'),False)
        if skip:
            result={**result,'decision':'ignore','reason':skip}
            save_result(store,batch,result)
            return result
        if cancel and cancel.is_set():
            raise ValueError('监听正在停止，保留草稿')
        if cfg.get('continuous_conversations') and not result.get('manual_reply'):
            with store.lock:
                newer_pending=store.db.execute("SELECT 1 FROM inbox WHERE conversation=? AND sender=? AND status='pending' LIMIT 1",
                    (source['conversation_id'],source['sender_open_dingtalk_id'])).fetchone()
            if newer_pending:
                raise NewMessages('发送前收到新补充，继续合并处理')
        # Reserve intent before any network write. UNIQUE inputs prevents overlap.
        result={**result,'decision':'sending','idempotency_key':ident}
        if cfg.get('quote_replies') or source['channel']!='direct':
            result['quoted_message_id']=source['message_id']
        with store.lock,store.db:
            store.db.execute('INSERT INTO outbox VALUES(?,?,?,?,?,?,?,?)',
                (ident,time.time(),now(),'sending',json.dumps([r['key'] for r in batch]),body,None,json.dumps(result,ensure_ascii=False)))
            store.db.executemany('INSERT INTO outbox_inputs VALUES(?,?)',[(phase+r['key'],ident) for r in batch])
            store.db.executemany("UPDATE inbox SET status='sending',result=? WHERE key=?",[(json.dumps(result,ensure_ascii=False),r['key']) for r in batch])
        reserved=True
        if cfg.get('quote_replies') or source['channel']!='direct':
            target=target_args(source)
            args=['chat','+messages-reply','--as','user',*target,'--message-id',source['message_id'],'--content',body]
        elif source['channel']=='direct':
            args=['chat','+messages-send','--as','user',*target_args(source),'--text',body]
        else:
            args=['chat','+messages-reply','--as','user','--group',source['conversation_id'],'--message-id',source['message_id'],'--content',body]
        receipt=run_dws([*args,'--idempotency-key',ident,'--yes'],cfg,45)
        with store.lock,store.db:
            store.db.execute('UPDATE outbox SET receipt=?,updated=? WHERE id=?',(json.dumps(receipt,ensure_ascii=False),now(),ident))
        mid,task=receipt_fields(receipt)
        for attempt in range(3):
            if task and not mid:
                status=run_dws(['chat','+messages-query-send-status','--open-task-id',task],cfg,20)
                with store.lock,store.db:
                    store.db.execute('UPDATE outbox SET receipt=? WHERE id=?',(json.dumps({'send':receipt,'query':status},ensure_ascii=False),ident))
                mid,_=receipt_fields(status)
            if mid:
                readback=run_dws(history_args(source,30),cfg,20)
                if verified_message(readback,mid,source,body,cfg,result.get('quoted_message_id')):
                    result.update(decision='sent',reason='已发送并在原会话读回核验。',sent_message_id=mid)
                    break
            if attempt<2:
                time.sleep(1)
        else:
            raise ValueError('发送请求已提交，但尚未取得完整回读证据；不自动重发')
        with store.lock,store.db:
            store.db.execute("UPDATE outbox SET status='sent',updated=?,result=? WHERE id=?",(now(),json.dumps(result,ensure_ascii=False),ident))
        save_result(store,batch,result)
        try:
            notifier.alert(source['sender']+' · 已发送',body,kind='success')
        except Exception:
            pass  # A local notification failure must not undo verified delivery.
        return result
    except NewMessages as exc:
        if cfg.get('continuous_conversations') and not reserved:
            return {**result,'decision':'processing','needs_regeneration':True,'reason':str(exc)}
        result={**result,'decision':'needs_user','reason':str(exc)}
        save_result(store,batch,result)
        notifier.alert(source['sender']+' · 自动回复已暂停',str(exc))
        return result
    except Exception as exc:
        result={**result,'decision':'send_unknown' if reserved else 'needs_user','reason':str(exc)}
        if reserved:
            with store.lock,store.db:
                store.db.execute("UPDATE outbox SET status='unknown',updated=?,result=? WHERE id=?",(now(),json.dumps(result,ensure_ascii=False),ident))
        save_result(store,batch,result)
        notifier.alert(source['sender']+' · '+('发送结果待核实' if reserved else '自动回复已暂停'),str(exc))
        return result


def save_recovered_delivery(store, now, row, result, status):
    """Recovery updates transport evidence, never restores an old model decision."""
    from delivery import save_delivery
    save_delivery(store,now,row['id'],result,status)
    if result.get('purpose') not in ('ack','holding'):return
    phase=result['purpose']
    for key in json.loads(row['inputs']):
        current=store.db.execute('SELECT result FROM inbox WHERE key=?',(key,)).fetchone()
        prior=json.loads(current['result'] or '{}') if current else {}
        if (prior.get(phase+'_state') not in ('sending','send_unknown')
                or prior.get(phase+'_text')!=result['reply_draft']):continue
        prior.update({phase+'_state':result['decision'],phase+'_reason':result['reason']})
        if result.get('sent_message_id'):prior[phase+'_sent_message_id']=result['sent_message_id']
        store.db.execute('UPDATE inbox SET result=? WHERE key=?',
            (json.dumps(prior,ensure_ascii=False),key))


def recover_sends(store, notifier, now):
    """Never retry after a crash or overwrite newer business/owner decisions."""
    with store.lock,store.db:
        for row in store.db.execute("SELECT * FROM outbox WHERE status='sending'").fetchall():
            result=json.loads(row['result'])
            result.update(decision='send_unknown',reason='发送时进程中断，结果待核实；不会自动重发。')
            save_recovered_delivery(store,now,row,result,'unknown')
            for key in json.loads(row['inputs']):
                current=store.db.execute('SELECT * FROM inbox WHERE key=?',(key,)).fetchone()
                # An initial native send may have crashed before its first
                # result was saved. Settle that exact input to prevent replay.
                if current and current['status'] in ('pending','processing') and not current['result']:
                    store.finish([dict(current)],result)
            notifier.alert('发送结果待核实',result['reason'],kind='delivery')


def saved_delivery_id(query,task,source):
    # Expired task IDs can no longer be looked up. Use only an already matched
    # terminal receipt, then still read the exact message from DingTalk.
    result=query.get('result') or {}
    mid=result.get('openMessageId')
    if (task and source.get('conversation_id') and query.get('openTaskId')==task and query.get('success') is True
            and query.get('readyForMessageActions') is True and result.get('sendStatus')=='SUCCESS'
            and result.get('openConversationId')==source.get('conversation_id')
            and mid and receipt_fields(query)[0]==mid):
        return mid


def reconcile_outbox(store,cfg,run_dws,now,stop=None):
    """Resolve receipts, then batch exact message reads. Never submit a write."""
    import message_tags
    from delivery import save_delivery
    with store.lock:
        rows=store.db.execute("""SELECT * FROM outbox WHERE status='unknown'
            AND (receipt IS NOT NULL OR json_extract(result,'$.reaction_emotion_id') IS NOT NULL)
            ORDER BY created DESC LIMIT 20""").fetchall()
    pending=[]
    for row in rows:
        if stop is not None and stop.is_set():return
        try:
            result=json.loads(row['result'])
            receipt=json.loads(row['receipt']) if row['receipt'] else None
            if result.get('reaction_tag'):
                if stop is not None and stop.wait(2):return
                if message_tags.verified(run_dws,cfg,result,receipt):
                    result.update(decision='sent',reason='已在原消息核验标签')
                    save_delivery(store,now,row['id'],result,'sent')
                continue
            original=receipt.get('send',receipt)
            mid,task=receipt_fields(original)
            key=json.loads(row['inputs'])[-1]
            with store.lock:
                payload=store.db.execute('SELECT payload FROM inbox WHERE key=?',(key,)).fetchone()
            if not payload:continue
            source=json.loads(payload['payload'])
            query=receipt.get('query') or {}
            saved=saved_delivery_id(query,task,source)
            if task and not saved:
                if stop is not None and stop.wait(2):return
                query=run_dws(['chat','+messages-query-send-status','--open-task-id',task],cfg,15)
                mid,_=receipt_fields(query)
                saved=saved_delivery_id(query,task,source)
                if query.get('openTaskId') and not saved:continue
                if saved:
                    # Keep the task-to-message link even if the next read times out.
                    with store.lock,store.db:
                        store.db.execute("UPDATE outbox SET receipt=? WHERE id=? AND status='unknown'",
                            (json.dumps({'send':original,'query':query},ensure_ascii=False),row['id']))
            mid=saved or mid
            if not mid:continue
            exact=bool(saved and not result.get('file_name') and not result.get('sensitive_reply')
                       and isinstance(mid,str) and ',' not in mid and not mid.startswith('-'))
            pending.append((row,result,original,query,source,mid,exact))
        except Exception as exc:
            if str((getattr(exc,'error',None) or {}).get('server_error_code')) in ('430104','RATE_LIMIT_ERROR'):
                return
            continue
    ids=','.join(dict.fromkeys(mid for *_,mid,exact in pending if exact))
    cached=None
    if ids:
        if stop is not None and stop.wait(5):return
        try:
            cached=run_dws(['chat','+messages-mget','--msg-ids',ids,'--no-reactions','--no-threads'],cfg,25)
        except Exception as exc:
            if str((getattr(exc,'error',None) or {}).get('server_error_code')) in ('430104','RATE_LIMIT_ERROR'):
                return
    for row,result,original,query,source,mid,exact in pending:
        if stop is not None and stop.is_set():return
        try:
            if exact:
                if not cached:continue
                history=cached
            else:
                if stop is not None and stop.wait(2):return
                history=run_dws(history_args(source,30),cfg,15)
            if result.get('file_name'):
                import file_delivery
                verified=file_delivery.verified(history,mid,source,result,cfg)
            else:
                verified=verified_message(history,mid,source,row['body'],cfg,result.get('quoted_message_id'),
                                          mention_body=result.get('mention_body'))
            if not verified:
                continue
            result.update(decision='sent',reason='发送回执与原会话已核验，未重复发送。',sent_message_id=mid)
            with store.lock,store.db:
                store.db.execute('UPDATE outbox SET receipt=? WHERE id=?',
                    (json.dumps({'send':original,'query':query},ensure_ascii=False),row['id']))
                save_recovered_delivery(store,now,row,result,'sent')
        except Exception as exc:
            if str((getattr(exc,'error',None) or {}).get('server_error_code')) in ('430104','RATE_LIMIT_ERROR'):
                return
            # Prior uncertainty remains visible; a failed read cannot authorize a retry.
            continue
