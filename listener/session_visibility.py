"""Register an existing native identity in the App; never create or run work."""
import time
from pathlib import Path
from agent_capabilities import _save


def find_thread(listing, ident):
    return next((t for key in ('threads','pinnedThreads') for t in listing.get(key,[])
                 if t.get('id')==ident and t.get('kind')=='codex' and t.get('hostId')=='local'),None)


def pin_empty_session(record, path, bridge):
    """Expose a verified, empty native session without starting a turn."""
    ident=record['thread_id']
    params={'threadId':ident,'hostId':'local'}
    thread=bridge.call('read_thread',{**params,'includeTurns':False}).get('thread',{})
    if (not find_thread({'threads':[thread]},ident) or thread.get('preview')!='' or
            not thread.get('cwd') or Path(thread['cwd'])!=Path(record['native_cwd'])):
        raise ValueError('桌面未核实同一目录中的原空会话，未登记至侧栏')
    if thread.get('title')!=record['title']:
        bridge.call('set_thread_title',{'threadId':ident,'title':record['title']})
    record['frontend']['temporary_pin']=True
    _save(path,record)
    bridge.call('move_thread_to_sidebar_section',{**params,'sectionId':'pinned'})
    listing=bridge.call('list_threads',{'limit':50})
    thread=find_thread(listing,ident)
    if not thread:raise RuntimeError('原空会话已请求登记，桌面侧栏尚未读到它')
    return thread


def release_registration_pin(record,path,bridge):
    state=record.get('frontend',{})
    if not state.get('temporary_pin'):return
    params={'threadId':record['thread_id'],'hostId':'local'}
    try:
        listing=bridge.call('list_threads',{'limit':50})
        if find_thread({'threads':listing.get('pinnedThreads',[])},record['thread_id']):
            bridge.call('move_thread_to_sidebar_section',{**params,'sectionId':'threads'})
            thread=find_thread(bridge.call('list_threads',{'limit':50}),record['thread_id'])
            if not thread or thread.get('projectId')!=record['target']['projectId']:
                bridge.call('move_thread_to_sidebar_section',{**params,'sectionId':'pinned'})
        state.pop('temporary_pin',None)
        _save(path,record)
    except Exception:
        # Sidebar cleanup must not delay the result or repeat the turn.
        return


def reconcile(record, path, bridge, *, before_submit=False):
    if record.get('backend')!='native' or not record.get('thread_id'):return
    state=record.setdefault('frontend',{'status':'pending'})
    if not before_submit and (state.get('status')=='verified' or state.get('next_check',0)>time.time()):return
    state.update(status='pending',next_check=time.time()+60)
    _save(path,record)
    try:
        ident=record['thread_id'];project=record.get('target',{}).get('projectId')
        listing=bridge.call('list_threads',{'limit':50})
        thread=find_thread(listing,ident)
        if not thread:
            # Older tasks may only appear in the official paginated history.
            params={'mode':'history','source':'codex','hostId':'local','archived':False,'limit':50}
            for page in range(5):
                history=bridge.call('list_threads',params)
                candidate=find_thread(history,ident)
                if candidate:
                    # History proves identity, not sidebar membership.
                    if candidate.get('cwd') and Path(candidate['cwd'])!=Path(record['native_cwd']):
                        raise ValueError('原生会话工作目录与桌面历史不符')
                    break
                cursor=history.get('nextCursor')
                if not cursor:break
                params={**params,'cursor':cursor}
        def matches(t):
            return t and t.get('title') and t.get('status') and (not project or t.get('projectId')==project) and (not record.get('title') or t.get('title')==record['title'])
        if not matches(thread):
            catalog={t['name'] for t in bridge.call('_catalog',{}).get('tools',[])}
            needed={'move_thread_to_project'} if project else {'move_thread_to_sidebar_section'}
            if record.get('title'):needed.add('set_thread_title')
            if not needed<=catalog:raise RuntimeError('App Tools 缺少登记接口：'+', '.join(sorted(needed-catalog)))
            # Journal before metadata mutations. Unknown results are read back
            # on the next pass; only idempotent assignments may be repeated.
            state['status']='registering';_save(path,record)
            if (not thread and project and before_submit and
                    record.get('operation')=='codex_task_create' and not record.get('receipt') and
                    'move_thread_to_sidebar_section' in catalog):
                thread=pin_empty_session(record,path,bridge)
            if project and (not thread or thread.get('projectId')!=project):
                bridge.call('move_thread_to_project',{'threadId':ident,'hostId':'local','projectId':project})
            elif not thread:
                bridge.call('move_thread_to_sidebar_section',{'threadId':ident,'hostId':'local','sectionId':'threads'})
            if record.get('title') and (not thread or thread.get('title')!=record['title']):
                bridge.call('set_thread_title',{'threadId':ident,'title':record['title']})
            if not matches(thread):thread=find_thread(bridge.call('list_threads',{'limit':50}),ident)
        if not matches(thread):raise RuntimeError('登记后尚未在 App Tools 列表核实同一会话、标题及项目')
        state.update(status='verified',verified_at=time.time(),thread={k:thread.get(k) for k in
                     ('id','title','projectId','hostId','kind','status')})
        state.pop('error',None)
    except Exception as exc:
        state.update(status='pending',error=str(exc)[:800])
    _save(path,record)
