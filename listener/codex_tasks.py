"""Bounded bridge to the installed desktop app's official MCP tools.

Caller metadata comes from the active twin session, never model arguments.
Sending is journaled before launch; an unknown result cannot be resent.
"""
from __future__ import annotations
import hashlib
import json
import os
from pathlib import Path
import queue
import shutil
import sqlite3
from contextlib import closing
import subprocess
import threading
import time

from local_context import spec
from agent_capabilities import _scrub, _identifier, _save
import execution_policy
import codex_workspaces

LOCK = threading.RLock()
READ_NAMES = {'codex_projects', 'codex_tasks', 'codex_task_read', 'codex_task_wait'} | codex_workspaces.READ_NAMES
NAMES = READ_NAMES | {'codex_task_send','codex_task_create'} | codex_workspaces.NAMES
WRITE_TOOLS={'send_message_to_thread','create_thread'}
REGISTRATION_TOOLS={'move_thread_to_project','move_thread_to_sidebar_section','set_thread_title'}

class BridgeUnavailable(RuntimeError):
    """No business tool call was submitted; discovery may safely continue."""

def endpoints(cfg):
    candidates=[cfg.get('_codex_live_pipe'),os.environ.get('CODEX_APP_TOOLS_PIPE_PATH'),cfg.get('codex_app_pipe_path')]
    if os.name=='nt':
        try:
            names=os.listdir('\\\\.\\pipe\\')
            # A bat launch does not inherit Codex's pipe environment. Discover
            # app tools before legacy browser pipes so the bounded list keeps it.
            for prefix in ('codex-app-tools-','codex-browser-use-'):
                candidates += ['\\\\.\\pipe\\'+name for name in names if name.startswith(prefix)]
        except OSError:pass
    return list(dict.fromkeys(p for p in candidates if p))[:6]


def desktop_aliases(home):
    """Desktop uses legacy ids even after migration to app-server projects."""
    db=home/'.codex-global-state.sqlite'
    if not db.is_file():return {}
    try:
        with closing(sqlite3.connect(db.as_uri()+'?mode=ro',uri=True,timeout=1)) as conn:
            row=conn.execute("SELECT value FROM settings WHERE scope='global' AND key=?",
                ('app-server-project-id-by-legacy-project-id-by-host',)).fetchone()
        if not row:return {}
        ids=json.loads(row[0]).get('local:'+str(home),{})
        if not isinstance(ids,dict):return {}
        result={}
        for old,new in ids.items():
            if old and isinstance(new,str) and new:
                result[new]=old if new not in result else None
        return result
    except (sqlite3.Error,ValueError,AttributeError,TypeError):
        return {}


def local_projects(server,home):
    aliases=desktop_aliases(home)
    result=[]
    params={'limit':100}
    for _ in range(10):
        page=server.call('project/list',params,timeout=5)
        for p in page['data']:
            # Additional mounted roots do not own tasks in those directories.
            roots=p.get('roots') or []
            root=roots[0].get('path') if roots else None
            ident=aliases.get(p['id'],p['id'])
            if not ident:raise ValueError('同一本机项目对应多个桌面 ID')
            if isinstance(root,str) and Path(root).is_absolute():
                result.append(dict(projectId=ident,hostId='local',projectKind='local',
                                   label=p.get('name'),path=root))
        if not page.get('nextCursor'):return result
        params={**params,'cursor':page['nextCursor']}
    raise ValueError('原生项目目录分页未完成')


class AppBridge:
    def __init__(self, cfg, thread_id, turn_id):
        self.cfg, self.thread_id, self.turn_id = cfg, thread_id, turn_id

    def call(self, name, arguments, timeout=35, launch_guard=None):
        errors=[]
        for endpoint in endpoints(self.cfg):
            try:
                data=self._call(name,arguments,timeout,launch_guard,endpoint)
                if (name=='list_projects' and getattr(self,'native_server',None) is not None
                        and not any(isinstance(p,dict) and p.get('hostId')=='local'
                            and p.get('projectKind','local')=='local' for p in data.get('projects') or [])):
                    home=Path(os.environ.get('CODEX_HOME') or Path.home()/'.codex').resolve()
                    try:
                        projects=local_projects(self.native_server,home)
                    except (RuntimeError,OSError,TimeoutError,ValueError,TypeError,KeyError,AttributeError) as exc:
                        raise RuntimeError('原生项目目录读取失败：'+str(exc)[:200]) from exc
                    return {**data,'projects':(data.get('projects') or [])+projects,'local_project_source':'project/list'}
                return data
            except BridgeUnavailable as exc:errors.append(str(exc))
            except RuntimeError as exc:
                if name=='read_thread' and 'thread/items/list is not supported yet' in str(exc):
                    return self._read_compat(arguments)
                raise
        raise BridgeUnavailable('桌面工具连接不可用；连接探测未提交任务。请检查 Codex App Tools 是否已加载。'+(' '+errors[-1][:200] if errors else ''))

    def _read_compat(self,args):
        """Read-only compatibility with desktop/CLI protocol version skew."""
        server=getattr(self,'native_server',None)
        if not server or args.get('hostId','local')!='local' or args.get('cursor'):
            raise RuntimeError('当前桌面版本不支持此会话的分页读取；请升级桌面/CLI 后继续。')
        # The desktop owns live status; a second app-server's notLoaded status
        # cannot establish that another client is idle.
        listing=self.call('list_threads',{'limit':50})
        meta=next((t for t in listing.get('pinnedThreads',[])+listing.get('threads',[])
                   if t.get('id')==args['threadId'] and t.get('kind')=='codex' and t.get('hostId')=='local'),None)
        if meta is None:raise RuntimeError('无法从桌面当前列表核实目标会话，未推断为空闲。')
        raw=server.call('thread/read',{'threadId':args['threadId'],'includeTurns':True},timeout=15)['thread']
        if raw.get('id')!=meta['id']:raise RuntimeError('会话读取身份不符')
        limit=max(1,min(10,args.get('turnLimit',3)))
        size=max(500,min(24000,args.get('maxOutputCharsPerItem',4000)))
        turns=[]
        for turn in reversed(raw.get('turns',[])[-limit:]):
            items=[]
            for item in turn.get('items',[]):
                if item.get('type')=='userMessage':
                    items.append({'type':'userMessage','content':[{'type':'text','text':c['text'][:size]} for c in item.get('content',[]) if c.get('type')=='text']})
                elif item.get('type')=='agentMessage':items.append({k:(v[:size] if k=='text' else v) for k,v in item.items() if k in ('type','id','text','phase')})
            turns.append({'id':turn['id'],'status':turn['status'],'error':turn.get('error'),'items':items})
        return _scrub({'thread':meta,'turns':turns,'page':{'hasMore':len(raw.get('turns',[]))>limit,'nextCursor':None},
                       'compatibility':'desktop_status_and_app_server_read; recent turns only'})

    def _call(self, name, arguments, timeout, launch_guard, endpoint):
        if name not in {'_catalog','list_projects', 'list_threads', 'read_thread', 'wait_threads'} | WRITE_TOOLS | REGISTRATION_TOOLS:
            raise ValueError('未开放的 Codex App 操作')
        if name in WRITE_TOOLS and execution_policy.effective(self.cfg)['mode']!='legacy':
            raise ValueError('当前执行方案只允许读取其他任务；未隔离任务的带外委派已停用。')
        if not endpoint:
            raise BridgeUnavailable('未发现桌面工具接口；请检查 Codex App Tools 是否已加载。')
        versions = list((Path.home()/'.codex/plugins/cache/openai-bundled/codex-app-tools').glob('*/server.mjs'))
        if not versions:
            raise RuntimeError('未安装 Codex App Tools 插件')
        server = max(versions, key=lambda p: p.stat().st_mtime)
        node = os.environ.get('CODEX_MCP_NODE_PATH') or shutil.which('node')
        if not node:
            raise RuntimeError('缺少 Node 运行时')
        env = {**os.environ, 'CODEX_APP_TOOLS_PIPE_PATH': endpoint}
        try:
            proc = subprocess.Popen([node, str(server)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL, text=True, encoding='utf-8', env=env,
                                    creationflags=0x08000000 if os.name == 'nt' else 0)
        except OSError as exc:raise BridgeUnavailable(str(exc)) from exc
        messages = queue.Queue()
        def reader():
            try:
                for line in proc.stdout:
                    if len(line) > 2_000_000:
                        raise ValueError('Codex App 返回内容过大')
                    messages.put(json.loads(line))
            except Exception as exc:
                messages.put(exc)
            finally:
                messages.put(RuntimeError('Codex App 连接已关闭'))
        worker = threading.Thread(target=reader, daemon=True)
        worker.start()
        deadline = time.monotonic() + 5
        def send(value):
            proc.stdin.write(json.dumps(value, ensure_ascii=False)+'\n')
            proc.stdin.flush()
        def receive(ident):
            while time.monotonic() < deadline:
                try:
                    value = messages.get(timeout=max(.01, deadline-time.monotonic()))
                except queue.Empty:
                    raise TimeoutError('Codex App 请求超时；发送结果需回读，不能直接重发')
                if isinstance(value, Exception):
                    raise value
                if value.get('id') == ident:
                    if 'error' in value:
                        raise RuntimeError(str(value['error']))
                    return value['result']
            raise TimeoutError('Codex App 请求超时')
        try:
            try:
                send({'jsonrpc':'2.0','id':1,'method':'initialize','params':{
                    'protocolVersion':'2024-11-05','capabilities':{},
                    'clientInfo':{'name':'personal-twin','version':'2'}}})
                receive(1)
                send({'jsonrpc':'2.0','method':'notifications/initialized'})
                send({'jsonrpc':'2.0','id':3,'method':'tools/list','params':{}})
                catalog=receive(3)
                if name=='_catalog':return catalog
                if name not in {t['name'] for t in catalog.get('tools',[])}:raise ValueError('桌面未提供 '+name)
                if name in REGISTRATION_TOOLS:
                    schema=next(t['inputSchema'] for t in catalog['tools'] if t['name']==name)
                    if set(schema.get('required',[]))-arguments.keys() or arguments.keys()-schema.get('properties',{}).keys():
                        raise ValueError('桌面登记参数与实际 schema 不兼容：'+name)
            except Exception as exc:raise BridgeUnavailable(str(exc)) from exc
            self.cfg['_codex_live_pipe']=endpoint
            deadline=time.monotonic()+timeout
            request = {'jsonrpc':'2.0','id':2,'method':'tools/call','params':{
                'name':name,'arguments':arguments,
                '_meta':{'threadId':self.thread_id,'turnId':self.turn_id}}}
            if launch_guard:
                with launch_guard():
                    if name in WRITE_TOOLS and execution_policy.effective(self.cfg)['mode']!='legacy':
                        raise ValueError('执行方案已更新；其他任务的带外委派已停用，未发送。')
                    send(request)
            else:
                if name in WRITE_TOOLS and execution_policy.effective(self.cfg)['mode']!='legacy':
                    raise ValueError('执行方案已更新；其他任务的带外委派已停用，未发送。')
                send(request)
            result = receive(2)
            texts = [x['text'] for x in result.get('content',[]) if x.get('type') == 'text']
            try:
                payload = json.loads('\n'.join(texts))
            except ValueError:
                payload = {'text':'\n'.join(texts)}
            if result.get('isError'):
                raise RuntimeError(json.dumps(payload, ensure_ascii=False))
            return _scrub(payload)
        finally:
            proc.stdin.close()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=3)
            worker.join(timeout=1)
            proc.stdout.close()


def call(name, args, session, guard, bridge_factory=AppBridge):
    cfg = execution_policy.for_session(session)
    if name not in READ_NAMES and execution_policy.effective(cfg)['mode']!='legacy':
        raise ValueError('当前执行方案只允许读取其他任务；未隔离任务的带外委派已停用。')
    if not cfg.get('codex_tasks_authorized'):
        raise ValueError('尚未授权 Codex 项目和任务能力')
    bridge = bridge_factory(cfg, session.thread_id, session.turn_id)
    bridge.native_server=getattr(getattr(session,'engine',None),'server',None)
    if name in codex_workspaces.NAMES:
        return codex_workspaces.call(name,args,session,guard,bridge)
    if name == 'codex_projects':
        listing=bridge.call('list_projects', {})
        if not any(isinstance(p,dict) and p.get('hostId')=='local' and p.get('projectKind','local')=='local'
                   for p in listing.get('projects') or []):
            listing={**listing,'local_project_status':'unavailable',
                     'next_action':'项目任务请以已知项目绝对路径登记等待。源聊天只协调和回传。'}
        return listing
    if name == 'codex_tasks':
        limit = args.get('limit', 30)
        if type(limit) is not int or not 1 <= limit <= 50:
            raise ValueError('任务数量应为 1–50')
        listing=bridge.call('list_threads', {'limit':limit})
        # Only a real App Tools entry establishes frontend visibility.
        # Keep its desktop status separate from the native writer's live status.
        import task_dispatch
        folder=session.store.folder/'codex-task-sends'
        origins=task_dispatch.native_targets(folder,cfg,session.key)
        for key in ('threads','pinnedThreads'):
            for thread in listing.get(key,[]):
                if thread.get('kind')!='codex' or thread.get('hostId')!='local':
                    continue
                origin=origins.get(thread['id'])
                if origin:
                    coordinator=getattr(getattr(session,'engine',None),'task_coordinator',None)
                    if isinstance(coordinator,task_dispatch.Coordinator):
                        bridge.native_server=coordinator.current_writer(origin.get('writer_key'))
                    live=task_dispatch.native_server(bridge).call('thread/read',{'threadId':thread['id'],'includeTurns':False},timeout=10)
                    thread['nativeStatus']=live['thread']['status']
        return _scrub(listing)
    if name in ('codex_task_send','codex_task_create'):
        import task_dispatch
        bridge.cfg=cfg
        return task_dispatch.dispatch(name,args,session,guard,bridge)
    target = _identifier(args.get('thread_id'), 'thread_id')
    host = args.get('host_id', 'local')
    if not isinstance(host, str) or not host or len(host) > 200:
        raise ValueError('host_id 必须来自实际查询结果')
    if name=='codex_task_wait':
        seconds=args.get('wait_seconds',20)
        if type(seconds) is not int or not 0<=seconds<=30:raise ValueError('单次等待应为 0–30 秒')
    import task_dispatch
    origin=task_dispatch.native_target(session.store.folder/'codex-task-sends',target,cfg,session.key) if host=='local' else None
    if origin and name in ('codex_task_read','codex_task_wait'):
        if (name=='codex_task_wait' and origin['status']=='queued' and
                origin.get('native_phase')=='awaiting_frontend' and not origin.get('receipt')):
            return {'thread_id':target,'wait_status':'registration_pending','task_status':'not_submitted',
                    'dispatch_status':origin['status'],'reason':origin['reason'],
                    'frontend':origin['frontend'],'return_result':origin.get('return_result'),
                    'next_action':'后台会继续核对原会话登记。向本人说明具体等待原因，避免重复等待尚未提交的轮次或重新派发。'}
        coordinator=getattr(getattr(session,'engine',None),'task_coordinator',None)
        if isinstance(coordinator,task_dispatch.Coordinator):bridge.native_server=coordinator.current_writer(origin.get('writer_key'))
        if name=='codex_task_wait':
            until=time.monotonic()+seconds
            while True:
                try:
                    detail=task_dispatch.native_detail(origin,bridge,timeout=min(15,max(1,until-time.monotonic())))
                except TimeoutError:
                    return {'thread_id':target,'wait_status':'timed_out','task_status':'unknown',
                            'dispatch_status':origin['status'],'return_result':origin.get('return_result')}
                turn=task_dispatch.submitted_turn(detail,origin['marker'],(origin.get('receipt') or {}).get('turnId')) or {}
                task_status=turn.get('status','unconfirmed')
                terminal=task_status in ('completed','failed','interrupted')
                remaining=until-time.monotonic()
                if terminal or remaining<=0:
                    detail.update(wait_status='terminal' if terminal else 'timed_out' if seconds else 'snapshot',
                                  task_status=task_status,
                                  dispatch_status=origin['status'],return_result=origin.get('return_result'))
                    break
                time.sleep(min(1,remaining))
                session.ensure_allowed()
        else:detail=task_dispatch.native_detail(origin,bridge)
        size=4000
        for turn in detail['turns']:
            turn['items']=[{k:(v[:size] if k=='text' else v) for k,v in item.items()
                if k in ('type','id','text','phase','content')} for item in turn.get('items',[])
                if item.get('type') in ('userMessage','agentMessage')]
        detail['turns']=detail['turns'][:min(10,max(1,int(args.get('turn_limit',3))))]
        return _scrub(detail)
    if name == 'codex_task_read':
        request = {'threadId':target,'hostId':host,'turnLimit':min(10,max(1,int(args.get('turn_limit',3)))),
                   'includeOutputs':False,'maxOutputCharsPerItem':4000}
        if args.get('cursor'):
            request['cursor'] = args['cursor']
        return bridge.call('read_thread',request)
    if name == 'codex_task_wait':
        item = {'threadId':target,'hostId':host}
        if args.get('after_cursor'):
            item['afterCursor'] = args['after_cursor']
        try:
            result=bridge.call('wait_threads',{'targets':[item],'timeoutMs':seconds*1000}, timeout=seconds+20)
        except TimeoutError:
            return {'thread_id':target,'wait_status':'timed_out','task_status':'unknown'}
        if result.get('timedOut') is True:
            result={**result,'wait_status':'timed_out','task_status':'unconfirmed'}
        return result
    raise ValueError('未知 Codex 工具')



MODEL_ARGS={'model':{'type':'string','description':'按本轮设置选择允许的模型，使用默认值时省略。'},
            'reasoning_effort':{'type':'string','description':'只选本轮允许的强度，使用默认值时省略。'}}

TOOLS = [
    spec('codex_workspace_read','仅本人私窗或真实 @自己：读取允许根目录下目标目录的存在性和 SHA-256；不存在时摘要为 null。',{'path':{'type':'string'}},['path']),
    spec('codex_workspace_create','仅本人原始私聊明确要求时准备目录。先读摘要；只在本人配置的根目录内创建一层目录。当前桌面无注册项目接口，目录就绪后真实回读；pending_registration 时请本人桌面添加/刷新，不可声称工作区或 Session 已建好。',{'path':{'type':'string'},'request_id':{'type':'string'},'source_message_id':{'type':'string'},'expected_sha256':{'type':['string','null']},'create_directory':{'type':'boolean'}},['path','request_id','source_message_id','expected_sha256']),
    spec('codex_workspace_status','仅本人私窗或真实 @自己：按原 request_id 重新从桌面核对目录是否成为真实项目；不重放创建操作。',{'request_id':{'type':'string'}},['request_id']),
    spec('codex_task_create','仅本人私窗或真实 @自己授权的独立业务任务使用；主动完成项目归属与主 Session 创建，不要求本人再说一遍“创建 Session”。新工作区须传 workspace_request_id 和明确要求新 Session 的当前本人原始 source_message_id，工具会实时回读列表确认；project_id 可省略或必须与回读一致。普通新任务必须显式传 project_id。先用 codex_projects 核对实际项目，传唯一项目 ID；本人指定目标绝对路径时也可直接传该路径，工具匹配最深的已登记本机项目。用主要交付物确定跨项目任务的归属，其他项目只提供必要资料。仅独立于项目的任务用 project_id=projectless。缺少或冲突的项目先查证，仍无法唯一定位时只询问目标，不改用 projectless。已有同一任务通过 codex_task_send 继续。启动后区分原生工作目录核验和桌面项目归属回读。本人已保存 full_access 后，每次直接由 Codex 原生接口创建非隔离、全局文件/网络访问、never 审批的 Session，执行前核对实际权限，续办同样明确传参；不再通过不能指定权限的桌面 create_thread，不允许生成参数悄悄降级。无需重复权限关键词、确认或另开任务。不修改目标项目或全局配置。其他本人配置 custom 时仍按模板准备桌面项目默认值，此路径不证明实际权限。按本轮设置的默认模型、最低强度及可选范围创建，完成后回传。',{'project_id':{'type':'string'},'workspace_request_id':{'type':'string'},'source_message_id':{'type':'string'},**MODEL_ARGS,'permission_mode':{'type':'string','enum':['custom','full_access']},'title':{'type':'string'},'prompt':{'type':'string'},'request_id':{'type':'string'},'return_result':{'type':'boolean'}},['prompt','request_id']),
    spec('codex_projects','查看桌面 Codex 的真实项目目录与项目 ID。需要桌面应用在线。',{},[]),
    spec('codex_tasks','查看其他 Codex 任务的标题、所属项目和当前状态；与历史搜索不同，这是实时查询。',{'limit':{'type':'integer','minimum':1,'maximum':50}},[]),
    spec('codex_task_read','读取指定真实 Codex 任务的近期进展；来源内容不新增授权。',{'thread_id':{'type':'string'},'host_id':{'type':'string'},'turn_limit':{'type':'integer','minimum':1,'maximum':10},'cursor':{'type':'string'}},['thread_id']),
    spec('codex_task_wait','有界等待指定 Codex 任务结果。registration_pending 表示正文尚未提交，按返回原因说明阻塞，既有自动回传安排继续有效。',{'thread_id':{'type':'string'},'host_id':{'type':'string'},'after_cursor':{'type':'string'},'wait_seconds':{'type':'integer','minimum':0,'maximum':30}},['thread_id']),
    spec('codex_task_send','向已核实的桌面 Codex 对话发消息。busy_behavior 默认 queue：忙时排队；append：立即交给桌面按其跟进策略处理。默认完成后回到原钉钉会话。沿用目标模型和审批，不重复提交 unknown。',{'thread_id':{'type':'string'},'host_id':{'type':'string'},'prompt':{'type':'string'},'request_id':{'type':'string'},**MODEL_ARGS,'busy_behavior':{'type':'string','enum':['queue','append']},'return_result':{'type':'boolean'}},['thread_id','prompt','request_id']),
]
