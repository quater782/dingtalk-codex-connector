"""Exact, expiring owner responses; ordinary chat never becomes blanket consent."""
import datetime as dt
import hashlib
import json
from pathlib import Path
import re
import time
from local_context import clean
from reply_control import ReplyControl
import input_revision

PATTERN=re.compile(r'^(?:(同意(?:请)?回复|不同意请回复|拒绝回复)\s*[：:]\s*)?(批准|拒绝)\s+([0-9a-f]{8}|[0-9a-f]{32})$')

def preview(item):
    body={'操作':item['reason'],'范围':item['approval_scope']}
    for key in ('command','cwd','changes','permissions'):
        if item.get(key):body[key]=item[key]
    return clean(json.dumps(body,ensure_ascii=False,indent=2))

def notify(session,item,*,publish=None):
    if item.get('native'):return notify_native(session,item,publish=publish)
    if item.get('desktop_only'):return
    if not session.cfg.get('remote_approval_enabled') or session.key!='direct:'+session.cfg.get('self_open_id',''):return
    if item['method']=='item/tool/requestUserInput':return
    # Never reinterpret a remote reply as a session-wide filesystem grant.
    if item['method']=='item/permissions/requestApproval':return
    source=json.loads(session.batch[-1]['payload'])
    if source.get('conversation_id')!=session.cfg.get('self_test_conversation_id'):return
    body=preview(item);item['preview_sha256']=hashlib.sha256(body.encode()).hexdigest()
    prefix='这项操作需要你确认，批准仅对下方展示的操作和授权范围有效。\n'
    if len(body)>1100:
        folder=session.store.folder/'approval-previews';folder.mkdir(exist_ok=True)
        path=folder/(item['id']+'.txt');path.write_text(body,encoding='utf-8')
        receipt=session.send({'text':'','reply_to_message_id':source['message_id']},'approval-preview-'+item['id'],file_path=str(path.resolve()),wait=True)
        if receipt.get('decision')!='sent':raise ValueError('审批预览附件尚未核验送达，保留桌面审批')
        body='完整操作内容见附件 '+path.name+'。\n摘要：'+item['reason'][:400]
    text=(prefix+body+'\n\n有效期至 '+dt.datetime.fromtimestamp(item['expires']).astimezone().strftime('%H:%M:%S')+
          '\n同意请回复：批准 '+item['id']+'\n不同意请回复：拒绝 '+item['id'])
    # Publish immutable preview identity before sending, so a fast human reply
    # is not discarded while the transport is doing its readback.
    from twin_listener import write_json
    item['remote_notified']=True
    write_json(session.store.folder/'codex-approvals'/(item['id']+'.json'),item)
    receipt=session.send({'text':text,'reply_to_message_id':source['message_id']},'approval-request-'+item['id'],wait=True)
    item['remote_notified']=receipt.get('decision')=='sent'
    item['remote_notification']=receipt

def consume(store,cfg,event):
    if (event.get('type')!='user_im_message_receive_o2o' or event.get('sender_open_dingtalk_id')!=cfg.get('self_open_id')
            or event.get('conversation_id')!=cfg.get('self_test_conversation_id')
            or event.get('messageAiSendFlag')=='DWS' or event.get('forward_messages')):return False
    text=event.get('content','')
    match=PATTERN.fullmatch(text.strip()) if isinstance(text,str) else None
    if not match:return False
    prefix,decision,ident=match.groups()
    if prefix and (prefix.startswith('同意'))!=(decision=='批准'):return False
    if len(ident)==8:
        matches=[p for p in (store.folder/'codex-approvals').glob(ident+'*.json')]
        if len(matches)!=1:return False
        ident=matches[0].stem
    path=store.folder/'codex-approvals'/(ident+'.json')
    try:item=json.loads(path.read_text(encoding='utf-8'))
    except (OSError,ValueError):return False
    if not cfg.get('remote_approval_enabled') and not item.get('native'):return False
    if item.get('desktop_only'):return False
    if (not item.get('native') and item.get('scope')!='direct:'+cfg.get('self_open_id','')) or item.get('profile')!=cfg.get('profile'):return False
    mid=event.get('message_id')
    if not mid:return False
    now=time.time();state='rejected';reason='请求已失效或未完成钉钉预览'
    with input_revision.scope_lock(store,item['scope']),store.lock,store.db:
        store.db.execute('CREATE TABLE IF NOT EXISTS remote_approval_inputs (message_id TEXT PRIMARY KEY, approval_id TEXT, decision TEXT, state TEXT, reason TEXT, received REAL)')
        if store.db.execute('SELECT 1 FROM remote_approval_inputs WHERE message_id=?',(mid,)).fetchone():return True
        try:
            stamp=dt.datetime.fromisoformat(event['create_time'].replace('Z','+00:00')).timestamp()
            valid_time=item['created']-1<=stamp<=now+10
        except (KeyError,TypeError,ValueError):valid_time=False
        if (item.get('state')=='pending' and (item.get('remote_notified') or (item.get('native') and item.get('remote_notification_state')=='sending')) and item.get('expires',0)>now and valid_time
                and input_revision.latest(store,cfg,item['scope'])==item.get('input_revision')):
            try:
                ReplyControl(store.folder,cfg.get('processing_enabled',True)).ensure_allowed(item.get('reply_generation'),item['scope'],item.get('scope_generation'))
                response={'id':ident,'scope':item['scope'],'turn_id':item['turn_id'],'decision':'accept' if decision=='批准' else 'decline',
                          'source':'dingtalk_owner','message_id':mid,'preview_sha256':item['preview_sha256']}
                from codex_approvals import record_response
                if record_response(store.folder,response):
                    state='recorded';reason='本次审批回复已记录；实际执行仍由当前轮次核对'
                else:reason='本次请求已有决定，保留最先提交的结果'
            except (OSError,ValueError,RuntimeError) as exc:reason=str(exc)[:300]
        store.db.execute('INSERT INTO remote_approval_inputs VALUES(?,?,?,?,?,?)',(mid,ident,decision,state,reason,now))
    # Deliberately kept outside inbox: a valid approval must not advance the
    # input revision and cancel the operation it is approving.
    return True


def notify_native(session,item,*,publish=None):
    """Route native execution approval to the owner, never to the requester."""
    from twin_listener import run_dws,write_json
    from auto_reply import receipt_fields,verified_message,resolve_message_id
    owner=session.cfg.get('self_open_id');cid=session.cfg.get('self_test_conversation_id')
    if not owner or not cid:raise ValueError('尚未连接本人的钉钉审批私聊')
    body=preview(item);item['preview_sha256']=hashlib.sha256(body.encode()).hexdigest()
    code=item.get('short_code') or item['id'][:8]
    minutes=max(1,int((item['expires']-time.time())/60))
    # The original request remains pending even if transport outcome is unknown;
    # journal before launch and never automatically resend this approval intent.
    ident='approval-'+item['id'];path=session.store.folder/'codex-approvals'/(item['id']+'.json')
    def save():
        if publish:publish(item)
        else:write_json(path,item)
    item.update(remote_notified=False,remote_notification_state='sending',owner_conversation_id=cid)
    save()
    def guard():
        from contextlib import contextmanager
        @contextmanager
        def protected():
            with ReplyControl(session.store.folder).barrier(), input_revision.guard(session.store,session.cfg,session.key,item['input_revision']):
                session.ensure_allowed()
                if item.get('turn_id') and session.turn_id != item['turn_id']:
                    raise ValueError('所属轮次已结束，未发送审批通知')
                current=json.loads(path.read_text(encoding='utf-8'))
                if (current.get('state')!='pending' or time.time()>=item['expires']
                        or (session.store.folder/'codex-approval-responses'/(item['id']+'.json')).exists()):
                    raise ValueError('审批已结束，取消尚未发出的通知')
                yield
        return protected()
    try:
        if len(body)>1200:
            import file_delivery
            folder=session.store.folder/'approval-previews';folder.mkdir(exist_ok=True)
            attachment=folder/(item['id']+'.txt');attachment.write_text(body,encoding='utf-8')
            receipt=run_dws(['chat','+messages-send','--as','user','--open-dingtalk-id',owner,'--file',attachment.name,
                '--idempotency-key',ident+'-preview','--yes'],session.cfg,60,launch_guard=guard,cwd=str(folder.resolve()))
            mid=resolve_message_id(receipt,session.cfg,run_dws)
            history=run_dws(['chat','+chat-messages','--open-dingtalk-id',owner,'--limit','20','--no-reactions'],session.cfg,20)
            if not mid or not file_delivery.verified(history,mid,{'conversation_id':cid},{'file_name':attachment.name},session.cfg):
                item['remote_notification_state']='unknown';return
            body='完整操作预览见刚发送的附件 '+attachment.name+'。\n摘要：'+item['reason'][:400]
        text=('Codex 执行权限确认（不是咨询信息提供确认）\n原会话：'+session.key+'\n'+body+
            '\n\n约 '+str(minutes)+' 分钟内有效，截止 '+dt.datetime.fromtimestamp(item['expires']).astimezone().strftime('%H:%M:%S')+
            '\n同意回复：批准 '+code+'\n拒绝回复：拒绝 '+code+
            '\n也可在电脑浮窗确认；两处共用本次审批，以最先提交的决定为准。')
        receipt=run_dws(['chat','+messages-send','--as','user','--open-dingtalk-id',owner,'--text',text,
            '--idempotency-key',ident,'--yes'],session.cfg,30,launch_guard=guard)
        _,item['remote_task_id']=receipt_fields(receipt)
        save()
        mid=resolve_message_id(receipt,session.cfg,run_dws)
        if not mid:item['remote_notification_state']='unknown';return
        readback=run_dws(['chat','+chat-messages','--open-dingtalk-id',owner,'--limit','20','--no-reactions'],session.cfg,20)
        sent=verified_message(readback,mid,{'conversation_id':cid},text,session.cfg)
        item.update(remote_notified=sent,remote_notification_state='sent' if sent else 'unknown',remote_message_id=mid)
    except Exception as exc:
        item['remote_notification_state']='unknown'
        item['remote_notification_error']=type(exc).__name__
    finally:save()
