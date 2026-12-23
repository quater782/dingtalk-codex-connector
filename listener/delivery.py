"""Message IO only: submit promptly, verify asynchronously, never judge prose."""
import concurrent.futures
import hashlib
import json
import threading
import time
import uuid
from contextlib import contextmanager, nullcontext
import dws_traffic
import input_revision
import delivery_errors
from auto_reply import history_args, receipt_fields, saved_delivery_id, target_args, verified_message
from reply_control import ReplyControl, RepliesPaused
import audience_scope
import file_delivery
import group_mentions
import message_tags
from pathlib import Path
from chat_context import scope_key


def save_delivery(store, now, ident, result, status):
    with store.lock, store.db:
        store.db.execute('UPDATE outbox SET status=?,updated=?,result=? WHERE id=?',
            (status, now(), json.dumps(result, ensure_ascii=False), ident))
        # A late receipt cannot overwrite a newer turn or an owner decision.
        for row in store.db.execute("SELECT key,result FROM inbox WHERE status IN ('sending','send_unknown','owner_attention')").fetchall():
            prior = json.loads(row['result'] or '{}')
            if ident in prior.get('delivery_ids', [prior.get('idempotency_key')]):
                states = []
                for delivery_id in prior.get('delivery_ids', [ident]):
                    delivery_row = store.db.execute('SELECT result FROM outbox WHERE id=?', (delivery_id,)).fetchone()
                    if delivery_row:states.append(json.loads(delivery_row[0]))
                aggregate = next((s for s in states if s['decision']=='send_unknown'), None)
                aggregate = aggregate or next((s for s in states if s['decision']=='sending'), None)
                aggregate = aggregate or result
                merged={**prior, **aggregate}
                if prior.get('owner_notices'):merged.update(decision='owner_attention',delivery_decision=aggregate['decision'],reason=prior.get('reason',''))
                store.db.execute('UPDATE inbox SET status=?,result=?,finished=? WHERE key=?',
                    (merged['decision'], json.dumps(merged, ensure_ascii=False), now(), row['key']))
        for row in store.db.execute("SELECT id,result FROM proactive_actions WHERE status IN ('sending','send_unknown','owner_attention')").fetchall():
            prior=json.loads(row['result'])
            ids=prior.get('delivery_ids',[prior.get('idempotency_key')])
            if ident not in ids:continue
            states=[json.loads(r[0]) for delivery_id in ids for r in store.db.execute('SELECT result FROM outbox WHERE id=?',(delivery_id,))]
            aggregate=next((s for s in states if s['decision']=='send_unknown'),None)
            aggregate=aggregate or next((s for s in states if s['decision']=='sending'),None) or result
            from proactive import complete
            merged={**prior,**aggregate,'delivery_ids':ids}
            if prior.get('owner_notices'):merged.update(decision='owner_attention',delivery_decision=aggregate['decision'],reason=prior.get('reason',''))
            complete(store,row['id'],merged)



class Delivery:
    def __init__(self, store, cfg, notifier, run_dws, now):
        self.store, self.cfg, self.notifier = store, cfg, notifier
        self.run_dws, self.now = run_dws, now
        self.control = ReplyControl(store.folder, cfg.get('processing_enabled', True))
        self.closing = threading.Event()
        self.pool = concurrent.futures.ThreadPoolExecutor(max_workers=4, thread_name_prefix='twin-receipts')

    def close(self):
        self.closing.set()
        self.pool.shutdown(wait=True)

    def wait_for_limit(self, delay, cancel=None, check=None):
        # Do not hold the launch barrier, database or input lock while waiting.
        until=time.monotonic()+delay
        while True:
            if self.closing.is_set() or (cancel and cancel.is_set()):return False
            if check:check()
            left=until-time.monotonic()
            if left<=0:return True
            if self.closing.wait(min(1,left) if check else left):return False

    def receipt_read(self, args):
        # A read throttle can only repeat the read, never the accepted write.
        try:
            return self.run_dws(args,self.cfg,30)
        except Exception as exc:
            error=dws_traffic.error_of(exc)
            code=str(error.get('server_error_code'))
            if code not in ('430104','RATE_LIMIT_ERROR'):raise
            delay=dws_traffic.retry_delay(error,60 if code=='RATE_LIMIT_ERROR' else 15)
            if delay>120 or not self.wait_for_limit(delay):raise
        return self.run_dws(args,self.cfg,30)

    def save(self, ident, result, status):
        save_delivery(self.store,self.now,ident,result,status)

    def submit(self, row, text, metadata=None, wait=False, cancel=None, input_guard=None, file_path=None, file_cfg=None,
               mentions=()):
        metadata = metadata or {}
        file_cfg = file_cfg if file_cfg is not None else self.cfg
        generation = metadata.get('reply_generation', self.control.snapshot()['generation'])
        source = json.loads(row['payload'])
        scope=scope_key(source)
        scope_generation=metadata.get('scope_generation',self.control.scope_snapshot(scope)['generation'])
        proactive=metadata.get('proactive') is True
        quote_reply=not proactive and metadata.get('quote_reply',self.cfg.get('quote_replies',True))
        if not isinstance(quote_reply,bool):raise ValueError('引用选项必须为布尔值')
        tag=metadata.get('reaction_tag')
        if mentions != () and not isinstance(mentions,list):
            raise ValueError('mentions 必须是群成员姓名或 openDingTalkId 的列表。')
        if mentions and (tag is not None or file_path is not None or metadata.get('sensitive_reply') is True):
            raise ValueError('原生 @ 只适用于群聊普通文字或引用回复。')
        if tag is not None:
            if tag not in message_tags.TAGS or text or proactive or quote_reply or file_path is not None:
                raise ValueError('选择一个受支持的文字标签，并单独贴到当前会话的原消息。')
            text=f'[标签] {tag}'
        def require_recipient():
            if proactive:
                from proactive import validate_grant
                validate_grant(self.store,row,metadata)
            audience_scope.require_event(self.cfg,source,allow_configured_contact=proactive,
                                         manual=metadata.get('manual_reply') is True or metadata.get('workbench_action') is True)
            if (source.get('message_id') and metadata.get('manual_reply') is not True
                    and not audience_scope.human_sender(self.cfg,source)):
                raise ValueError('发送者尚未核实为真人，未提交自动回复')
        if file_path is not None:
            if text:raise ValueError('附件与正文须分别发送')
            quote_reply=False
            file_delivery.validate(file_path,file_cfg)
            text='[文件] '+Path(file_path).name
        if not isinstance(text, str) or not text.strip() or len(text) > 2000:
            raise ValueError('消息正文应为 1–2000 字；长回复可以分段发送。')
        text = text.strip()
        sensitive=metadata.get('sensitive_reply') is True
        if not self.cfg.get('send_authorized'):
            raise ValueError('尚未授权发送消息')
        require_recipient()
        if not proactive and (source['type'] not in ('user_im_message_receive_o2o', 'user_im_message_receive_at') or not source.get('message_id') or not source.get('conversation_id')):
            raise ValueError('缺少真实的来信及引用目标')
        if source['channel']=='mention' and not source.get('conversation_id'):raise ValueError('缺少真实群会话')
        if source['channel']=='direct' and source['sender_open_dingtalk_id'] == self.cfg['self_open_id'] and source['conversation_id'] != self.cfg.get('self_test_conversation_id'):
            raise ValueError('自己的测试入口必须是指定私聊')
        if cancel and cancel.is_set():
            raise ValueError('服务正在停止，尚未提交发送')
        visible=text
        result = {**metadata, 'decision':'draft_ready', 'reply_draft':visible, 'reason':'', 'proposed_updates':[], 'evidence':[]}
        if self.cfg['mode'] != 'auto_reply' and not metadata.get('manual_reply') and not proactive:
            if tag:return {**result,'reply_draft':'','reason':f'仅草稿模式，未贴「{tag}」标签'}
            return {**result, 'reason':'仅草稿模式，尚未发送'}
        # One durable identity per actual tool invocation/click, never per body or input.
        # A second deliberate call with identical text is a new permitted send.
        token = metadata.get('delivery_id') or metadata.get('manual_action_id') or uuid.uuid4().hex
        if tag:
            # A tag is an action on an existing message, not a new chat entry.
            token = json.dumps(['tag', source['conversation_id'], source['message_id'], tag], ensure_ascii=False)
        ident = 'twin-' + hashlib.sha256((self.cfg['profile'] + ':' + token).encode()).hexdigest()[:48]
        key = (source['conversation_id'], source['sender_open_dingtalk_id'])
        with self.store.lock:
            lock = self.store.send_locks.setdefault(key, threading.RLock())
        with lock:
            with self.store.lock:
                existing = self.store.db.execute('SELECT result FROM outbox WHERE id=?', (ident,)).fetchone()
            if existing:
                return json.loads(existing[0])
            manual = metadata.get('manual_reply') is True
            # Check again after waiting for another send in this conversation.
            if not manual:self.control.ensure_allowed(generation,scope,scope_generation)
            mention_args=[]
            if mentions:
                if input_guard is not None:input_guard()
                text,visible,member_ids=group_mentions.prepare(text,mentions,source,self.cfg,self.run_dws)
                if len(text)>2000 or len(visible)>2000:
                    raise ValueError('加入 @ 后正文超过 2000 字，请分段发送。')
                result.update(reply_draft=visible,mention_body=text,mentioned_open_ids=member_ids)
                mention_args=['--at-open-dingtalk-ids',','.join(member_ids)]
            if file_path is not None:
                result.update(file_delivery.snapshot(file_path,file_cfg,self.store.folder/'delivery-files'/ident))
                expected=file_cfg.get('_approved_attachment_sha256')
                if expected and expected!=result['file_sha256']:
                    raise ValueError('附件内容在批准后发生变化，尚未提交发送；请重新确认具体文件')
                if expected or file_cfg.get('_owner_request_authorized'):
                    result['approved_file']=result['file_sha256']
            result.update(decision='sending', idempotency_key=ident, quoted_message_id=source['message_id'] if quote_reply else None,proactive_scope=scope if proactive else None,
                          reason='已提交发送，正在后台确认送达')
            target = target_args(source)
            @contextmanager
            def authorized():
                with self.control.send_guard(generation,cancel,manual,scope,scope_generation):
                    require_recipient()
                    if input_guard is not None:input_guard()
                    yield

            try:
                if tag:
                    template=message_tags.prepare(self.store,self.cfg,self.run_dws,tag,authorized)
                    result.update(reaction_message_id=source['message_id'], reaction_emotion_id=template['emotionId'],
                                  reason='标签已提交，正在核对原消息')
                    command=message_tags.add_command(source,tag,template)
                elif quote_reply:
                    peer=target if target[0]=='--open-dingtalk-id' else []
                    command=['chat','+messages-reply','--as','user','--group',source['conversation_id'],
                             *peer,'--message-id',source['message_id'],'--content',text,*mention_args,'--idempotency-key',ident,'--yes']
                else:
                    body=['--file',result['file_name']] if file_path is not None else ['--text',text]
                    command=['chat','+messages-send','--as','user',*target,*body,*mention_args,'--idempotency-key',ident,'--yes']

                revision=None
                @contextmanager
                def guard():
                    nonlocal revision
                    fence=input_revision.guard(self.store,self.cfg,scope,revision) if attempt else nullcontext()
                    with authorized(), fence:
                        if not attempt and quote_reply:
                            revision=input_revision.latest(self.store,self.cfg,scope)
                        with self.store.lock, self.store.db:
                            if not attempt:
                                self.store.db.execute('INSERT INTO outbox VALUES(?,?,?,?,?,?,?,?)',
                                    (ident, time.time(), self.now(), 'sending', json.dumps([row['key']]), visible, None, json.dumps(result, ensure_ascii=False)))
                            else:
                                changed=self.store.db.execute(
                                    "UPDATE outbox SET updated=?,result=? WHERE id=? AND status='sending' AND receipt IS NULL",
                                    (self.now(),json.dumps(result,ensure_ascii=False),ident))
                                if changed.rowcount!=1:raise ValueError('发送记录已变化，已停止等待')
                        yield

                def check_wait():
                    if not manual:self.control.ensure_allowed(generation,scope,scope_generation)
                    if input_guard is not None:input_guard()

                extra={'cwd':str(Path(result['file_snapshot']).parent)} if file_path is not None else {}
                waited=0
                for attempt in range(4):
                    try:
                        if getattr(self.run_dws, 'supports_launch_guard', False) is True:
                            receipt = self.run_dws(command, self.cfg, 60 if file_path is not None else 30, launch_guard=guard,**extra)
                        else:
                            with guard():receipt = self.run_dws(command, self.cfg, 60 if file_path is not None else 30,**extra)
                        break
                    except Exception as exc:
                        if not quote_reply or getattr(exc,'quote_read_limited',False) is not True:raise
                        delay=dws_traffic.retry_delay(exc.error,15*2**attempt)
                        if attempt==3 or waited+delay>120:
                            return self.unknown(ident,result,source,exc,phase='preflight')
                        waited+=delay
                        result['quote_waits']=attempt+1
                        pending={**result,'reason':'钉钉限制了原消息查询，尚未发出。等待后继续。',
                                 'quote_retry_at':time.time()+delay}
                        with self.store.lock,self.store.db:
                            self.store.db.execute(
                                "UPDATE outbox SET updated=?,result=? WHERE id=? AND status='sending' AND receipt IS NULL",
                                (self.now(),json.dumps(pending,ensure_ascii=False),ident))
                        if not self.wait_for_limit(delay,cancel,check_wait):
                            raise RepliesPaused('等待期间服务停止，尚未提交发送')
                with self.store.lock, self.store.db:
                    saved=receipt
                    self.store.db.execute('UPDATE outbox SET receipt=? WHERE id=?', (json.dumps(saved, ensure_ascii=False), ident))
            except (RepliesPaused,input_revision.NewerInput):
                # The launch barrier rejected it: definitely NOT submitted.
                with self.store.lock, self.store.db:
                    self.store.db.execute('DELETE FROM outbox WHERE id=?', (ident,))
                raise
            except Exception as exc:
                with self.store.lock:
                    submitted = self.store.db.execute('SELECT 1 FROM outbox WHERE id=?', (ident,)).fetchone()
                if not submitted:raise
                return self.unknown(ident, result, source, exc)
        if wait:
            return self.verify(ident, result, source, receipt,text if sensitive else None)
        self.pool.submit(self.verify, ident, dict(result), source, receipt,text if sensitive else None)
        return result

    def unknown(self, ident, result, source, exc, phase='submission'):
        if result.get('sensitive_reply'):exc=ValueError('账号密码消息送达待核实，未自动重发')
        result = delivery_errors.unknown_result(result,exc,phase)
        self.save(ident, result, 'unknown')
        title='钉钉限流，送达待核实' if delivery_errors.rate_limited(result) else '发送结果待核实'
        if phase=='preflight':title='引用查询限流，未发出'
        self.notifier.alert(source['sender']+' · '+title, result['reply_draft']+'\n'+result['reason'], kind='delivery')
        return result

    @staticmethod
    def receipt_metadata(receipt):
        mid,task=receipt_fields(receipt)
        return {'messageId':mid,'openTaskId':task}

    def verify(self, ident, result, source, receipt,verification_text=None):
        try:
            if result.get('reaction_tag'):
                for attempt in range(3):
                    if message_tags.verified(self.run_dws,self.cfg,result,receipt):
                        result.update(decision='sent',reason='已在原消息核验标签')
                        self.save(ident,result,'sent')
                        return result
                    if attempt < 2:time.sleep(.5)
                raise ValueError('标签提交后暂未在原消息核实；未自动重贴。')
            mid, task = receipt_fields(receipt)
            exact=False
            for attempt in range(3):
                if task and not mid:
                    query = self.receipt_read(['chat', '+messages-query-send-status', '--open-task-id', task])
                    mid, _ = receipt_fields(query)
                    exact=bool(saved_delivery_id(query,task,source) and isinstance(mid,str)
                               and ',' not in mid and not mid.startswith('-') and not result.get('file_name')
                               and not result.get('sensitive_reply') and not result.get('quoted_message_id'))
                    with self.store.lock, self.store.db:
                        self.store.db.execute('UPDATE outbox SET receipt=? WHERE id=?',
                            (json.dumps({'send':receipt, 'query':query}, ensure_ascii=False), ident))
                if mid:
                    # A complete task receipt can identify the message even outside the latest chat page.
                    args=(['chat','+messages-mget','--msg-ids',mid,'--no-reactions','--no-threads']
                          if exact else history_args(source, 30))
                    exact=False
                    history = self.receipt_read(args)
                    if result.get('proactive') and source['channel']=='direct' and not source.get('conversation_id'):
                        matches=[m for m in history.get('messages',[]) if m.get('messageId')==mid and m.get('conversationId') and m.get('senderId')==self.cfg['self_open_id']]
                        if len(matches)==1:source['conversation_id']=matches[0]['conversationId']
                    verified=(file_delivery.verified(history,mid,source,result,self.cfg) if result.get('file_name') else
                              verified_message(history, mid, source, verification_text if verification_text is not None else result['reply_draft'],
                                               self.cfg, result['quoted_message_id'], mention_body=result.get('mention_body')))
                    if verified and result.get('sensitive_reply'):
                        verified=any(m.get('messageId')==mid and m.get('text')==verification_text for m in history.get('messages',[]))
                    if verified:
                        result.update(decision='sent', reason='已发送并在原会话核验', sent_message_id=mid)
                        self.save(ident, result, 'sent')
                        try:
                            self.notifier.alert(source['sender']+' · 已发送', result['reply_draft'], kind='success')
                        except Exception:
                            pass
                        return result
                if attempt < 2:
                    time.sleep(.5)
            raise ValueError('请求已提交，暂未查到完整送达回执；未自动重发。')
        except Exception as exc:
            return self.unknown(ident, result, source, exc,phase='verification')


def send_reply(batch, result, cfg, store, notifier, run_dws, now, cancel=None):
    """The desktop click is final authorization; only IO checks run here."""
    mid = result.get('reply_to_message_id')
    row = next((r for r in batch if json.loads(r['payload'])['message_id'] == mid), None) if mid else batch[-1]
    if row is None:
        raise ValueError('引用消息不存在')
    delivery = Delivery(store, cfg, notifier, run_dws, now)
    try:
        answer = delivery.submit(row, result['reply_draft'], result, wait=True, cancel=cancel)
        store.finish([row], answer)
        return answer
    finally:
        delivery.close()
