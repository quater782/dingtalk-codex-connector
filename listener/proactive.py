"""Explicit owner-initiated speaking, bound to one authorized conversation."""
import audience_scope
import json
import time
from chat_context import SCOPE_SQL, scope_key


def initialize(store):
    with store.lock,store.db:
        store.db.execute('CREATE TABLE IF NOT EXISTS proactive_actions (id TEXT PRIMARY KEY, scope TEXT NOT NULL, status TEXT NOT NULL, result TEXT NOT NULL, created REAL NOT NULL)')
        interrupted=[dict(r) for r in store.db.execute("SELECT * FROM proactive_actions WHERE status='running'")]
    for row in interrupted:
        complete(store,row['id'],{'decision':'needs_user','reason':'主动发言任务因服务退出而中断；请先查看发送记录，未自动重试。'})


def resolve(store,cfg,scope,ident,*,manual=True):
    if not isinstance(scope,str) or not scope.startswith(('direct:','group:')):raise ValueError('请选择明确的私聊或群聊')
    audience,params=audience_scope.sql(cfg,manual=manual)
    with store.lock:
        row=store.db.execute(f'SELECT * FROM inbox WHERE ({SCOPE_SQL})=? AND ({audience}) ORDER BY received DESC LIMIT 1',[scope,*params]).fetchone()
    if row:return dict(row)
    audience_scope.require_scope(cfg,scope,store)
    if scope.startswith('group:'):raise ValueError('群聊尚无已验证的授权会话记录')
    # A configured contact can be selected before their first message arrives.
    cfg=audience_scope.current(cfg)
    person=next((p for p in cfg['allowlist'] if p['open_id']==scope[7:]),None)
    if person is None:raise ValueError('私聊尚无已验证的联系人或会话记录')
    source={'channel':'direct','type':'user_im_message_receive_o2o','sender':person['name'],
            'sender_open_dingtalk_id':person['open_id'],'conversation_id':cfg.get('self_test_conversation_id','') if person.get('self_test') else '',
            'message_id':'','content':''}
    return {'key':'owner-request:'+ident,'sender':person['open_id'],'conversation':source['conversation_id'],
            'received':time.time(),'status':'owner_request','payload':json.dumps(source,ensure_ascii=False)}


def resolve_task_return(store,cfg,scope,task):
    """Rebind a result to its original persisted input, never the latest peer message."""
    audience,params=audience_scope.sql(cfg)
    source_key=task.get('source_input_key')
    revision=str(task.get('source_revision') or '').partition(':')[0]
    if not source_key and not revision.isdecimal():return None  # Early task records lacked an input anchor.
    selector='key=?' if source_key else 'rowid=?'
    with store.lock:
        row=store.db.execute(f"SELECT * FROM inbox WHERE {selector} AND ({SCOPE_SQL})=? AND ({audience})",
                            (source_key or int(revision),scope,*params)).fetchone()
    if not row or (not source_key and json.loads(row['result'] or '{}').get('thread_id')!=task['source_thread_id']):
        raise ValueError('原任务来信未在当前授权会话中核实，已保留结果，未切换主会话或发送')
    return dict(row)


def validate_grant(store,row,metadata):
    ident=metadata.get('owner_action_id')
    with store.lock:
        grant=store.db.execute('SELECT scope,status FROM proactive_actions WHERE id=?',(ident,)).fetchone()
    if not grant or grant['status']!='running' or grant['scope']!=scope_key(json.loads(row['payload'])):
        raise ValueError('主动发言缺少本人当前会话的有效请求')


def input_text(session,run_dws=None):
    request=session.proactive_request;source=json.loads(session.batch[0]['payload'])
    anchor=source.get('message_id') or 'owner-request:'+request['id']
    target=session.key if session.key.startswith('group:') else source['sender']
    if request.get('consultation_wake'):
        return ('原会话的专家咨询有新进展，继续处理此前已授权的业务问题。\n'+request['text']+'\n发送锚点：'+anchor)
    if request.get('task_return'):
        return ('此前已授权的桌面任务需要回传结果到原会话。只报告实际完成状态和可用产物，不重复派发。\n'+request['text']+'\n发送锚点：'+anchor)
    if request.get('maintenance_return'):
        return ('这是原任务在维护完成后的持久续办事件，不是新的业务授权。\n'+request['text']+'\n原消息锚点：'+anchor)
    from execution_policy import owner_request
    if not request['text'].strip() and owner_request(session):
        return ('本人在自己的私聊请求继续处理原消息中尚未完成的请求，交付实际结果。'
            '先核对已有处理与发送记录；已完成、已提交或结果未知的操作不重复执行。\n'
            +'原消息：\n'+session.input_text(session.batch)+'\n发送锚点：'+anchor)
    return ('账号本人请求向 '+target+' 主动发言并发送。\n'
        +(request['text'] or '结合当前会话自然接话；需要时可以连续发送多条消息。')+'\n'
        +'发送锚点：'+anchor)


def complete(store,ident,result):
    from twin_listener import write_json
    state=result['decision']
    with store.lock,store.db:
        store.db.execute('UPDATE proactive_actions SET status=?,result=? WHERE id=?',(state,json.dumps(result,ensure_ascii=False),ident))
    import owner_handling
    owner_handling.capture_proactive_items(store,ident)
    write_json(store.folder/'action-results'/(ident+'.json'),{'id':ident,'state':state,'reason':result.get('reason') or result.get('summary','')})
