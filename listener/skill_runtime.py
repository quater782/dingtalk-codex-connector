"""Forward Codex-selected tools to installed skill workers; no domain routing."""
import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time

import codex_approvals
import execution_policy

from business_extensions import digest, catalog, specs, snapshot

ROOT = Path(__file__).resolve().parent


def validate(args, spec):
    schema = spec['inputSchema']; props = schema.get('properties', {})
    if not isinstance(args,dict) or set(args)-set(props) or set(schema.get('required',[]))-set(args):
        raise ValueError('技能工具参数与声明不一致')
    for name,value in args.items():
        item=props[name];kind=item.get('type')
        valid={'string':isinstance(value,str), 'array':isinstance(value,list),
            'integer':type(value) is int,'boolean':type(value) is bool,'object':isinstance(value,dict)}
        if kind in valid and not valid[kind]:raise ValueError('技能工具参数类型不符：'+name)
        if 'enum' in item and value not in item['enum']:raise ValueError('技能工具参数值不符：'+name)


def directory_employee(session, sender):
    """Bind a real chat sender to the current directory, preserving leading zeros."""
    from twin_listener import run_dws
    def employees(data):
        if (data.get('success') is not True or data.get('partial') or data.get('failures')
                or data.get('hasMore') or data.get('complete') is False):raise ValueError('当前通讯录核验未完成')
        raw=data.get('result');records=raw if isinstance(raw,list) else [raw]
        return [r.get('orgEmployeeModel',{}) for r in records if isinstance(r,dict)]
    if sender == session.cfg.get('self_open_id'):
        owners=employees(run_dws(['contact','user','get-self'],session.cfg,timeout=20))
        if len(owners)!=1:raise ValueError('未取得当前账号的唯一通讯录身份')
        uid=owners[0].get('userId')
        if not isinstance(uid,str) or not uid:raise ValueError('当前账号通讯录未返回 userId，不能猜测工号')
    else:
        people=[p for p in session.cfg.get('allowlist',[]) if p.get('open_id')==sender and p.get('user_id')]
        if len(people)!=1:raise ValueError('缺少该发起人的唯一通讯录映射')
        uid=people[0]['user_id']
    people=employees(run_dws(['contact','user','get','--ids',uid],session.cfg,timeout=20))
    people=[p for p in people if p.get('orgUserId')==uid and isinstance(p.get('jobNumber'),str) and p['jobNumber']]
    if len(people)!=1:raise ValueError('未取得发起人的唯一真实工号')
    return people[0]['jobNumber']


def invoke(item, name, args, session, guard, timeout=300):
    """A bounded local worker gets only current-session host primitives over stdio."""
    validate(args,item['spec'])
    def authorized():
        if item['skill'] not in session.cfg.get('authorized_tool_skills',[]) or session.cfg.get('_public_information_context'):raise ValueError('扩展没有授权')
        flag=item.get('authorization')
        if flag and session.cfg.get(flag) is not True:
            raise ValueError('此技能工具的授权已关闭')
    authorized()
    if digest(item['base'])!=item['sha256']:raise ValueError('技能内容已更新，须重载会话后调用')
    if item['mutating']:execution_policy.ensure_mutation_allowed(session.cfg,name)
    session.ensure_allowed()
    cfg={k:v for k,v in session.cfg.items() if k in ('profile','self_open_id','mode','send_authorized','execution_policy') or k.endswith('_authorized')}
    batch=[dict(r) for r in session.batch[:session.fed]]
    request={'tool':name,'arguments':args,'context':{'cfg':cfg,'key':session.key,
        'thread_id':session.thread_id,'turn_id':session.turn_id,'folder':str(session.store.folder),
        'job':str(session.job or session.store.folder),'batch':batch}}
    proc=subprocess.Popen([sys.executable,'-X','utf8',str(ROOT/'skill_worker.py'),item['entry']],
        stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
        text=True,encoding='utf-8',cwd=ROOT,creationflags=0x08000000 if os.name=='nt' else 0)
    lines=queue.Queue()
    def read():
        try:
            for line in proc.stdout:
                if len(line)>2_000_000:break
                lines.put(line)
        finally:lines.put(None)
    threading.Thread(target=read,daemon=True).start()
    active_guard=None
    def write(value):
        proc.stdin.write(json.dumps(value,ensure_ascii=False)+'\n');proc.stdin.flush()
    try:
        write(request);deadline=time.monotonic()+timeout
        while time.monotonic()<deadline:
            try:line=lines.get(timeout=min(1,max(.01,deadline-time.monotonic())))
            except queue.Empty:
                session.ensure_allowed()
                continue
            if line is None:raise ValueError('技能工作进程未返回结果；不得自动重试写入')
            message=json.loads(line)
            if 'result' in message:
                authorized()
                session.ensure_allowed()
                return message['result']
            if 'error' in message:
                error=message['error']
                if isinstance(error,dict):
                    safe={k:error[k] for k in ('code','stage','error_type','message') if k in error}
                    raise ValueError(json.dumps(safe,ensure_ascii=False))
                raise ValueError(error)
            method=message['method'];params=message.get('params',{})
            try:
                session.ensure_allowed()
                authorized()
                if method=='source':value=session.source({'reply_to_message_id':params['message_id']})
                elif method=='directory':
                    source=json.loads(session.source({})['payload'])
                    if params['sender']!=source.get('sender_open_dingtalk_id'):raise ValueError('身份查询必须绑定当前真实发起人')
                    if not item['mutating'] and getattr(session,'access_context_configured',False) and session.isolated_reply():
                        import consultation_data
                        value=consultation_data.employee_number(session,params['sender'])
                    else:value=directory_employee(session,params['sender'])
                elif method=='approve':
                    if not item['mutating']:raise ValueError('只读技能不能申请写入')
                    with guard():pass
                    value=codex_approvals.request(session,{**params['request'],'turnId':session.turn_id},
                        approval_scope=params['scope'],desktop_only=True)
                elif method=='begin':
                    if not item['mutating'] or active_guard is not None:raise ValueError('执行门禁状态无效')
                    if digest(item['base'])!=item['sha256']:raise ValueError('技能内容已变化，当前批准不能继续执行')
                    execution_policy.ensure_mutation_allowed(session.cfg,name)
                    current=guard();current.__enter__();active_guard=current;value=True
                elif method=='end':
                    if active_guard is None:raise ValueError('执行门禁未开启')
                    current=active_guard;active_guard=None;current.__exit__(None,None,None);value=True
                elif method=='send':
                    if not item['mutating']:raise ValueError('只读技能不能发送业务回执')
                    value=session.send(params['args'],params['call_id'],wait=True,sensitive=True)
                elif method=='ask_owner':value=session.ask_owner(params)
                else:raise ValueError('未知的会话桥接方法')
                write({'result':dict(value) if hasattr(value,'keys') else value})
            except Exception as exc:
                # Host errors contain only transport/identity state, never worker output.
                write({'error':str(exc)[:500]})
        raise TimeoutError('技能工作进程超时；请核对执行记录，不自动重试写入')
    finally:
        if proc.poll() is None:proc.kill()
        proc.wait(timeout=5)
        for stream in (proc.stdin,proc.stdout):stream.close()
        if active_guard is not None:active_guard.__exit__(None,None,None)
