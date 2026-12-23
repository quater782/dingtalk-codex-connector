"""Owner-scoped, version-checked maintenance of this twin's own sources."""
from __future__ import annotations
import ast
import execution_policy
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import tomllib

from local_context import spec
from agent_capabilities import _identifier, _save
from update_service import source_lock

PROJECT = Path(__file__).resolve().parent.parent
INSTALLED = Path.home()/'.codex/skills/personal-twin'
MANAGED_SKILLS = {p.parent.name for p in (PROJECT/'skills').glob('*/SKILL.md')}
LOCK = threading.RLock()
NAMES = {'self_update_read','self_update_apply','self_update_status'}
CONFIG_KEYS = {'consultation_experts','consultation_max_attempts','consultation_max_per_expert',
               'debounce_seconds','context_limit','conversation_timeout_seconds','codex_timeout_seconds',
               'immediate_ack','acknowledge_uncertainty','quote_replies'}
BASE_TESTS = ['test_agent_capabilities','test_intelligence_integration','test_codex_transport',
              'test_codex_tasks','test_codex_workspaces','test_skill_runtime','test_self_maintenance']


def installed_path(path):
    parts=path.relative_to(PROJECT).parts
    base=INSTALLED if parts[1]=='personal-twin' else INSTALLED.with_name(parts[1])
    return base.joinpath(*parts[2:]),base


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None


def regular_path(path, root):
    for item in [path,*path.parents]:
        if item == root.parent:break
        if item.exists() or item.is_symlink():
            info=item.lstat()
            if item.is_symlink() or getattr(info,'st_file_attributes',0) & getattr(stat,'FILE_ATTRIBUTE_REPARSE_POINT',0x400):
                raise ValueError('不能维护符号链接或目录联接')
    if path.exists() and (not path.is_file() or path.stat().st_nlink>1):
        raise ValueError('目标不是普通文件')


def target(name, project=None):
    project = project or PROJECT
    if not isinstance(name,str) or '\\' in name or ':' in name or '\x00' in name:
        raise ValueError('需要本项目内的相对路径，使用 / 分隔')
    parts = name.split('/')
    if any(not p or p in ('.','..') or p.startswith('.') or p.endswith((' ','.')) for p in parts):
        raise ValueError('不允许歧义、隐藏或越界路径')
    skill = len(parts)>=3 and parts[0]=='skills' and parts[1] in MANAGED_SKILLS
    code = len(parts) == 2 and parts[0] == 'listener'
    path = project.joinpath(*parts)
    if not (skill or code) or path.suffix.lower() not in {'.md','.py','.json','.toml','.ps1','.bat','.cs'}:
        raise ValueError('仅维护本项目已安装 Skill 和 listener 自身源文件')
    regular_path(path,project)
    if not path.resolve().is_relative_to(project.resolve()):
        raise ValueError('路径超出自身项目')
    return path


def validate(stage, files, tests):
    for name in files:
        path = stage/name
        text = path.read_text(encoding='utf-8-sig')
        if path.suffix == '.py':
            ast.parse(text,filename=name)
        elif path.suffix == '.json':
            json.loads(text)
        elif path.suffix == '.toml':
            tomllib.loads(text)
        if name in {f'skills/{skill}/SKILL.md' for skill in MANAGED_SKILLS}:
            skill=name.split('/')[1]
            if not text.startswith('---\n') or f'\nname: {skill}\n' not in text or '\ndescription:' not in text:
                raise ValueError('Skill 入口缺少合法元数据')
    config_path = stage/'listener/config.json'
    if 'listener/config.json' in files:
        old = json.loads((PROJECT/'listener/config.json').read_text(encoding='utf-8-sig'))
        new = json.loads(config_path.read_text(encoding='utf-8-sig'))
        changed = {key for key in old.keys() | new.keys() if old.get(key) != new.get(key)}
        if changed-CONFIG_KEYS:
            raise ValueError('自我维护不能新增授权、改账号或修改控制开关：'+','.join(sorted(changed-CONFIG_KEYS)))
    if any(name.startswith('listener/') or name.endswith('.py') or name.endswith('/tools.json') for name in files):
        commands = list(dict.fromkeys(BASE_TESTS+tests))
        if any(not n.startswith('test_') or not n.replace('_','').isalnum() or not (stage/'listener'/(n+'.py')).is_file() for n in commands):
            raise ValueError('校验只能运行本项目存在的 test_* 模块')
        result = subprocess.run([sys.executable,'-X','utf8','-m','unittest',*commands,'-q'],
                                cwd=stage/'listener',capture_output=True,timeout=90)
        log = (result.stdout+result.stderr).decode('utf-8',errors='replace')[-12000:]
        if result.returncode:
            raise ValueError('隔离验证未通过，未修改正式文件：\n'+log)
        return {'tests':commands,'log':log}
    return {'syntax_checked':list(files)}


def queue_reload(folder, record_path):
    log = (record_path.parent/'reload.log').open('ab')
    try:
        proc = subprocess.Popen([sys.executable,'-X','utf8',str(PROJECT/'listener/update_service.py'),
                                 '--runtime',str(folder),'--record',str(record_path)],
                                stdout=log,stderr=log,stdin=subprocess.DEVNULL,
                                creationflags=0x08000000 if os.name == 'nt' else 0)
        from update_service import LABELS
        _save(folder/'update.json',{'status':'queued','label':LABELS['queued'],'requested_at':time.time()})
        return proc.pid
    finally:
        log.close()


def call(name, args, session, guard):
    if not session.cfg.get('self_maintenance_authorized'):
        raise ValueError('尚未授权分身自我维护')
    if not execution_policy.owner_request(session):
        raise ValueError('自我维护只接受本人私窗或真实 @自己；其他会话的问题先整理到本人看板')
    if name == 'self_update_read':
        names = args.get('paths',[])
        if not names:
            return {'files':sorted(str(p.relative_to(PROJECT)).replace('\\','/')
                                  for base in (PROJECT/'listener',*(PROJECT/'skills'/skill for skill in sorted(MANAGED_SKILLS)))
                                  for p in (base.glob('*') if base.name=='listener' else base.rglob('*'))
                                  if p.is_file() and p.suffix in {'.py','.md','.json','.toml','.ps1','.bat','.cs'}),
                    'config_editable_keys':sorted(CONFIG_KEYS)}
        if not isinstance(names,list) or len(names)>8:
            raise ValueError('每次最多读取 8 个源文件')
        result=[]
        for value in names:
            path=target(value)
            if path.exists() and path.stat().st_size>250000:
                raise ValueError('单文件超过 250 KB')
            text=path.read_text(encoding='utf-8-sig') if path.exists() else None
            # Config exposes only business fields; full-file replacement is built server-side.
            if value=='listener/config.json' and text is not None:
                text=json.dumps({k:v for k,v in json.loads(text).items() if k in CONFIG_KEYS},ensure_ascii=False,indent=2)
            result.append({'path':value,'sha256':digest(path),'content':text})
        return {'files':result}
    ident=_identifier(args.get('request_id'),'request_id')
    folder=session.store.folder/'self-maintenance'/ident
    record_path=folder/'result.json'
    if name=='self_update_status':
        if not record_path.exists():return {'status':'not_found'}
        record=json.loads(record_path.read_text(encoding='utf-8'))
        continuation=record.get('continuation',{})
        if continuation.get('action_id'):
            with session.store.lock:
                action=session.store.db.execute('SELECT status FROM proactive_actions WHERE id=?',(continuation['action_id'],)).fetchone()
            if action:continuation['action_status']=action[0]
        from update_service import status_view
        record['current_update']=status_view(session.store.folder)
        status_path=session.store.folder/'status.json'
        if status_path.exists():
            live=json.loads(status_path.read_text(encoding='utf-8-sig'))
            record['runtime']={k:live.get(k) for k in ('pid','build','skill_tool_capability','auth_state','network_connected','heartbeat')}
        return record
    if name!='self_update_apply':
        raise ValueError('未知自我维护工具')
    changes=args.get('changes')
    if not isinstance(changes,list) or not 1<=len(changes)<=12 or not args.get('reason'):
        raise ValueError('需说明修改原因，并提供 1–12 个源文件改动')
    signature=hashlib.sha256(json.dumps(changes,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
    with LOCK, source_lock(session.store.folder):
        if record_path.exists():
            prior=json.loads(record_path.read_text(encoding='utf-8'))
            if prior['signature']!=signature:
                raise ValueError('request_id 已用于不同改动')
            return prior
        originals={}
        desired={}
        for change in changes:
            path=target(change.get('path'))
            if str(path) in originals:
                raise ValueError('同一文件不能重复修改')
            if change['path'].startswith('listener/') and not session.cfg.get('self_code_authorized'):
                if change['path']!='listener/config.json':raise ValueError('尚未授权自身代码修改')
            if digest(path)!=change.get('expected_sha256'):
                return {'status':'conflict','path':change['path'],'written':False,'current_sha256':digest(path)}
            content=change.get('content')
            if not isinstance(content,str) or '\x00' in content or len(content.encode('utf-8'))>250000:
                raise ValueError('源文件内容无效或超过 250 KB')
            if change['path']=='listener/config.json':
                business=json.loads(content)
                if not isinstance(business,dict) or business.keys()-CONFIG_KEYS:
                    raise ValueError('配置只接受已列出的业务字段')
                content=json.dumps({**json.loads(path.read_text(encoding='utf-8-sig')),**business},ensure_ascii=False,indent=2)+'\n'
            originals[str(path)]=path.read_bytes() if path.exists() else None
            desired[str(path)]=content.encode('utf-8')
            if change['path'].startswith('skills/'):
                install,install_root=installed_path(path)
                regular_path(install,install_root)
                # Installed/source drift must be resolved explicitly, never overwritten silently.
                if install.exists() and install.read_bytes()!=originals[str(path)]:
                    raise ValueError('安装版 Skill 已独立变化，请先核对两份来源')
                originals[str(install)]=install.read_bytes() if install.exists() else None
                desired[str(install)]=content.encode('utf-8')
        with tempfile.TemporaryDirectory(prefix='twin-maintenance-') as work:
            stage=Path(work)
            (stage/'listener').mkdir()
            for p in (PROJECT/'listener').glob('*'):
                if p.is_file() and p.suffix in {'.py','.json','.toml','.ps1'}:
                    shutil.copy2(p,stage/'listener'/p.name)
            for skill in MANAGED_SKILLS:
                source=PROJECT/'skills'/skill
                if source.exists():
                    shutil.copytree(source,stage/'skills'/skill,ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
            for change in changes:
                staged=stage/change['path'];staged.parent.mkdir(parents=True,exist_ok=True)
                staged.write_bytes(desired[str(target(change['path']))])
            checks=validate(stage,[c['path'] for c in changes],args.get('tests',[]))
        folder.mkdir(parents=True,exist_ok=True)
        record={'request_id':ident,'signature':signature,'status':'validated','reason':args['reason'],
                'source_thread_id':session.thread_id,'source_turn_id':session.turn_id,'at':time.time(),
                'files':[c['path'] for c in changes],'validation':checks,'sha256':{p:hashlib.sha256(b).hexdigest() for p,b in desired.items()},
                'previous_sha256':{p:hashlib.sha256(b).hexdigest() if b is not None else None for p,b in originals.items()}}
        if getattr(session,'input_revision',None) is not None:
            record['continuation']={'scope':session.key,'profile':session.cfg.get('profile'),
                'revision':session.input_revision,'scope_generation':session.scope_generation,
                'reply_generation':session.reply_generation,'source_reply_token':getattr(session,'reply_token',None),'state':'pending'}
        written=[]
        with guard():
            for name,old in originals.items():
                path=Path(name)
                install_root=next((INSTALLED if skill=='personal-twin' else INSTALLED.with_name(skill)
                                   for skill in MANAGED_SKILLS
                                   if path.is_relative_to(INSTALLED if skill=='personal-twin' else INSTALLED.with_name(skill))),None)
                regular_path(path,install_root or PROJECT)
                if (path.read_bytes() if path.exists() else None)!=old:
                    raise ValueError('验证期间源文件有新变化，未覆盖')
                if old is not None:
                    (folder/(hashlib.sha256(name.encode()).hexdigest()+'.backup')).write_bytes(old)
            _save(record_path,record)
            try:
                for name,data in desired.items():
                    path=Path(name);path.parent.mkdir(parents=True,exist_ok=True)
                    temporary=path.with_name(path.name+'.maintenance-'+ident)
                    temporary.write_bytes(data);os.replace(temporary,path);written.append(name)
                record.update(status='applied_pending_reload',verified=all(digest(Path(p))==h for p,h in record['sha256'].items()))
                if not record['verified']:raise RuntimeError('写后回读不一致')
                _save(record_path,record)
                record['reload_pid']=queue_reload(session.store.folder,record_path)
                _save(record_path,record)
            except Exception:
                for name in reversed(written):
                    path=Path(name)
                    if path.read_bytes()!=desired[name]:continue
                    old=originals[name]
                    if old is None:path.unlink()
                    else:path.write_bytes(old)
                record['status']='rolled_back';_save(record_path,record)
                raise
        return record


def resume_pending(engine):
    """Use the existing durable proactive queue, once per original turn and update."""
    from reply_control import RepliesPaused
    lock=source_lock(engine.store.folder)
    try:lock.__enter__()
    except RepliesPaused:return
    try:_resume_pending(engine)
    finally:lock.__exit__(None,None,None)


def _resume_pending(engine):
    import input_revision
    from chat_context import SCOPE_SQL
    from update_service import read, reconcile_connection
    reconcile_connection(engine.store.folder,{**engine.owner.status,'skill_tool_capability':engine.skill_tool_capability})
    groups={}
    for path in (engine.store.folder/'self-maintenance').glob('*/result.json'):
        record=read(path);continuation=record.get('continuation',{})
        if (record.get('status')=='deferred_busy' and continuation.get('state')=='pending' and
                continuation.get('profile')==engine.cfg.get('profile') and engine.cfg.get('self_maintenance_authorized') and
                not engine.owner.stop.is_set() and not engine.delivery.control.snapshot()['paused'] and
                not any(not f.done() for f in engine.active.values())):
            record['status']='applied_pending_reload';_save(path,record)
            record['reload_pid']=queue_reload(engine.store.folder,path);_save(path,record)
            continue
        if record.get('status') not in ('verified','reloaded_auth_pending') or continuation.get('state')!='pending':continue
        if continuation.get('profile')!=engine.cfg.get('profile'):continue
        group=(record['update_id'],continuation['scope'],record.get('source_turn_id'))
        groups.setdefault(group,[]).append((path,record))
    for (update_id,scope,turn),items in groups.items():
        record=items[-1][1];continuation=record['continuation']
        batch=read(record['update_receipt']);control=engine.delivery.control
        state=control.snapshot();scoped=control.scope_snapshot(scope)
        if state['paused'] or scoped['paused'] or engine.owner.stop.is_set():continue
        # An automatic pause/restore is expected; a user cancellation is not.
        from reply_control import stopped_reply
        cancelled=(stopped_reply(engine.store,scope,continuation.get('source_reply_token')) or
                   scoped['generation']!=continuation['scope_generation'] or
                   batch.get('original_generation')!=continuation['reply_generation'] or
                   state['generation']!=batch.get('resume_generation'))
        with engine.lock, input_revision.scope_lock(engine.store,scope):
            if input_revision.latest(engine.store,engine.cfg,scope)!=continuation['revision']:cancelled=True
            if cancelled:
                for path,item in items:
                    item['continuation'].update(state='cancelled',reason='暂停、取消或新输入已取代原恢复点；交由最新会话处理。');_save(path,item)
                continue
            with engine.store.lock:
                pending=engine.store.db.execute(f"SELECT 1 FROM inbox WHERE ({SCOPE_SQL})=? AND status IN ('pending','processing') LIMIT 1",(scope,)).fetchone()
            if pending or (scope in engine.active and not engine.active[scope].done()):continue
            live=engine.owner.status
            if (not live.get('network_connected') or live.get('auth_state')!='ready' or
                    live.get('build')!=batch.get('target',{}).get('build') or
                    engine.skill_tool_capability!=batch.get('target',{}).get('skill_tool_capability')):continue
            action='maintenance-return-'+hashlib.sha256((update_id+scope+str(turn)).encode()).hexdigest()[:32]
            text=('此前本会话的自我维护已通过统一验证并加载，继续原来尚未完成的工作。'
                  '先阅读原会话及业务执行记录；维护成功不表示业务成功。已提交或结果未知的写入只核对，不重放。'
                  '核对最新授权与原请求，必要审批仍逐次执行。不要要求对方发送“继续”来触发恢复。'
                  '\n维护请求：'+', '.join(item['request_id'] for _,item in items))
            engine.start_proactive(action,scope,text,maintenance_return=True)
            for path,item in items:
                item['continuation'].update(state='scheduled',action_id=action);_save(path,item)


TOOLS=[
    spec('self_update_read','本人私窗或真实 @自己：列出或读取分身自身 Skill、业务配置和程序源文件，返回版本摘要。配置只显示可修改业务字段。',{'paths':{'type':'array','items':{'type':'string'},'maxItems':8}},[]),
    spec('self_update_apply','本人私窗或真实 @自己：按 expected_sha256 修改自身文件；先隔离验证、备份并同步 Skill，连续修改合并到统一更新队列。结束本轮后验证和重载，成功后自动唤醒原任务；无需让用户发继续。应用不等于激活或业务完成，用状态工具核对。config.json 只填需更新的业务字段 JSON。',{
        'request_id':{'type':'string'},'reason':{'type':'string'},'tests':{'type':'array','items':{'type':'string'}},
        'changes':{'type':'array','minItems':1,'maxItems':12,'items':{'type':'object','properties':{'path':{'type':'string'},'expected_sha256':{'type':['string','null']},'content':{'type':'string'}},'required':['path','expected_sha256','content'],'additionalProperties':False}}},['request_id','reason','changes']),
    spec('self_update_status','本人私窗或真实 @自己：读取自我维护的验证、应用、重载或失败状态。',{'request_id':{'type':'string'}},['request_id']),
]
