"""Native Codex requests answered only by this workbench's owner, once."""
import json
import os
import threading
import time
import uuid
from pathlib import Path
from local_context import clean
from reply_control import RepliesPaused
import input_revision
import execution_policy

METHODS = {'item/commandExecution/requestApproval', 'item/fileChange/requestApproval',
           'item/permissions/requestApproval', 'item/tool/requestUserInput'}

def record_response(folder, answer):
    """Publish a complete answer once, shared with the desktop's no-replace move."""
    path=Path(folder)/'codex-approval-responses'/(answer['id']+'.json')
    path.parent.mkdir(exist_ok=True)
    temp=path.with_name(path.name+'.tmp-'+uuid.uuid4().hex)
    try:
        temp.write_text(json.dumps(answer,ensure_ascii=False),encoding='utf-8')
        try:os.link(temp,path)
        except FileExistsError:return False
        return True
    finally:temp.unlink(missing_ok=True)

def pending(folder):
    result=[]
    for path in (Path(folder)/'codex-approvals').glob('*.json'):
        try:
            item=json.loads(path.read_text(encoding='utf-8-sig'))
            if item.get('state')=='pending' and item.get('expires',0)>time.time():result.append(item)
        except (OSError,ValueError):continue
    ranks={'high':0,'normal':1,'low':2}
    urgency_ranks={'urgent':0,'high':0,'normal':1,'low':2}
    return sorted(result,key=lambda r:(urgency_ranks.get(r.get('urgency'),1),ranks.get(r.get('importance'),1),r['created']))

def response(method, approved=False, params=None, answers=None):
    if method=='item/permissions/requestApproval':
        return {'permissions':params.get('permissions',{}) if approved else {},'scope':'turn','strictAutoReview':False}
    if method=='item/tool/requestUserInput':return {'answers':answers or {}}
    return {'decision':'accept' if approved else 'decline'}

def request(session, params, timeout=240, *, proposed_changes=None, approval_scope=None, desktop_only=False, native=False):
    from twin_listener import write_json
    method=params['requestMethod']
    if method not in METHODS:raise ValueError('不支持的 Codex 本人请求：'+method)
    native=bool(native and method!='item/tool/requestUserInput')
    fallback=response(method)
    if method!='item/tool/requestUserInput':
        try:execution_policy.ensure_mutation_allowed(session.cfg,method)
        except ValueError:return fallback
    if params.get('turnId')!=session.turn_id or session.owner.stop.is_set():return fallback
    revision=input_revision.latest(session.store,session.cfg,session.key)
    if session.steering or revision!=session.input_revision:return fallback
    if not native and method=='item/permissions/requestApproval' and any('filesystem'==''.join(c for c in key.lower() if c.isalnum()) for key in (params.get('permissions') or {})):
        session.ask_owner({'question':'目录写入授权可能让同一轮后续修改跳过审批，本次未授权。请提交明确文件路径和具体内容，通过 write_local_markdown、self_update_apply 或 run_local_command 申请工作台单次批准。'})
        return fallback
    changes={}
    if method=='item/fileChange/requestApproval':
        changes=proposed_changes if proposed_changes is not None else session.engine.server.item(session.thread_id,params.get('itemId'))
        if not isinstance(changes,dict):changes=session.native_items.get(params.get('itemId'),{})
        if not changes.get('changes'):
            session.ask_owner({'question':'Codex 未提供具体文件改动，本次未执行；请先提供文件路径和改动内容，再请求桌面审批。'})
            return fallback
    if native:desktop_only=False
    elif not execution_policy.owner_request(session):desktop_only=True
    ident=uuid.uuid4().hex
    path=session.store.folder/'codex-approvals'/(ident+'.json')
    answer_path=session.store.folder/'codex-approval-responses'/(ident+'.json')
    item={'id':ident,'scope':session.key,'thread_id':session.thread_id,'turn_id':session.turn_id,
          'profile':session.cfg.get('profile'),'reply_generation':getattr(session,'reply_generation',None),
          'scope_generation':getattr(session,'scope_generation',None),
          'input_revision':revision,'method':method,'state':'pending','created':time.time(),
          'desktop_only':bool(desktop_only),'native':native,'short_code':ident[:8],
          'expires':time.time()+timeout,'reason':clean(params.get('reason') or ''),
          'command':clean(params.get('command') or ''),'cwd':params.get('cwd'),
          'grant_root':params.get('grantRoot'),'permissions':params.get('permissions'),
          'questions':params.get('questions',[]),'approval_scope':approval_scope or ('仅本轮请求的权限，不保存到后续会话' if method=='item/permissions/requestApproval' else '仅本次操作')}
    if method=='item/fileChange/requestApproval':item['changes']=changes
    item.update(execution_policy.approval_priority(params,changes))
    # Secret entry belongs to the product's login flow, never to inbox artifacts.
    if any(q.get('isSecret') for q in item['questions']):
        session.ask_owner({'question':'Codex 需要私密信息，请在对应产品完成登录或验证后再继续。'})
        return fallback
    publish_lock=threading.Lock()
    notification_done=threading.Event()
    def publish_notification(notification):
        with publish_lock:
            item.update({k:v for k,v in notification.items() if k.startswith('remote_') or k in ('preview_sha256','owner_conversation_id')})
            write_json(path,item)
    def notify_native():
        notification=dict(item)
        try:
            import remote_approvals
            remote_approvals.notify(session,notification,publish=publish_notification)
        except Exception as exc:notification['remote_notification_error']=type(exc).__name__
        finally:
            try:publish_notification(notification)
            finally:notification_done.set()
    write_json(path,item)
    if not desktop_only:
        if native:
            # Desktop decisions must not wait for a slow or failed IM transport.
            threading.Thread(target=notify_native,name='approval-notify-'+ident[:8],daemon=True).start()
        else:
            try:
                import remote_approvals
                remote_approvals.notify(session,item)
            except Exception as exc:item['remote_notification_error']=type(exc).__name__
            write_json(path,item)
    label='等待你回答' if method=='item/tool/requestUserInput' else '等待你允许一次操作'
    session.tool_started(ident,label)
    result=fallback
    try:
        while time.time()<item['expires']:
            try:session.ensure_allowed()
            except RepliesPaused:item['state']='cancelled';break
            if session.owner.stop.is_set() or session.turn_id!=item['turn_id'] or input_revision.latest(session.store,session.cfg,session.key)!=revision:
                item['state']='superseded';break
            if answer_path.exists():
                try:answer=json.loads(answer_path.read_text(encoding='utf-8-sig'))
                except (OSError,ValueError):answer={}
                if answer.get('id')!=ident or answer.get('scope')!=session.key or answer.get('turn_id')!=item['turn_id']:
                    item['state']='invalid';break
                if native and answer.get('source')=='dingtalk_owner' and not notification_done.is_set():
                    session.owner.stop.wait(.15);continue
                approved=answer.get('decision')=='accept'
                if answer.get('source') not in ('desktop_popup','dingtalk_owner'):approved=False
                if desktop_only and answer.get('source')!='desktop_popup':approved=False
                if answer.get('source')=='dingtalk_owner' and (not item.get('remote_notified') or answer.get('preview_sha256')!=item.get('preview_sha256')):
                    approved=False
                answers=answer.get('answers',{})
                if method=='item/tool/requestUserInput':
                    valid={q['id'] for q in item['questions']}
                    if not isinstance(answers,dict) or set(answers)-valid:approved=False;answers={}
                    for value in answers.values():
                        if not isinstance(value,dict) or not isinstance(value.get('answers'),list) or any(not isinstance(s,str) or len(s)>4000 for s in value['answers']):approved=False;answers={};break
                # Recheck under the same input fence used by sending.
                with input_revision.guard(session.store,session.cfg,session.key,revision):
                    session.ensure_allowed()
                    if approved and method!='item/tool/requestUserInput':
                        try:execution_policy.ensure_mutation_allowed(session.cfg,method)
                        except ValueError:approved=False;item['policy_changed']=True
                    result=response(method,approved,params,answers if approved else {})
                item['state']='accepted' if approved else 'declined';break
            session.owner.stop.wait(.15)
        else:item['state']='expired'
    except (input_revision.NewerInput,RepliesPaused):item['state']='superseded'
    finally:
        with publish_lock:
            item['finished']=time.time();write_json(path,item)
        session.tool_finished(ident)
        session.log({'event':'owner_request','id':ident,'method':method,'state':item['state'],'at':time.time()})
    return result
