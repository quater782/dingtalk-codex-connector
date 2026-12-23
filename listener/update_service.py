"""One serialized validation/activation path for desktop and owner self updates."""
from contextlib import contextmanager
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time
import uuid

from agent_capabilities import _save as save_json
from maintenance_reload import reload_when_idle, reload_state, wait_for_idle, restore_pause
from reply_control import ReplyControl, RepliesPaused
from reply_policy import Settings

ROOT=Path(__file__).resolve().parent
PENDING={'queued','applied_pending_reload','deferred_busy'}
FINISHED={'verified','reloaded_auth_pending','superseded','update_failed','deferred_owner_stop'}
LABELS={'queued':'更新等待当前会话结束','validating':'正在验证更新','validated':'等待空闲重载','reloading':'正在重载',
        'activated':'后台已加载，正在核对工作台','verified':'更新已生效',
        'reloaded_auth_pending':'代码已加载，等待连接恢复','update_failed':'更新未完成，请查看诊断',
        'deferred_busy':'更新等待空闲','deferred_owner_stop':'更新已随服务停止'}


def read(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))


def _save(path,record):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    save_json(path,record)


@contextmanager
def update_lock(runtime, name, timeout):
    # Reuse the abandoned-safe OS mutex, separately from reply controls.
    deadline=time.monotonic()+timeout
    while True:
        lock=ReplyControl(Path(runtime)/name).barrier()
        try:
            lock.__enter__();break
        except RepliesPaused:
            if time.monotonic()>=deadline:raise
            time.sleep(1)
    try:yield
    finally:lock.__exit__(None,None,None)


def source_lock(runtime,timeout=0):return update_lock(runtime,'update-source-lock',timeout)


def coordinator_lock(runtime,timeout=1200):return update_lock(runtime,'update-coordinator-lock',timeout)


def source_snapshot(root=ROOT):
    from package_app import fingerprint
    from skill_runtime import digest, snapshot
    cfg=read(root/'config.json')
    return {'build':fingerprint(root),'skill_tool_capability':snapshot(cfg),
            'config_sha256':hashlib.sha256((root/'config.json').read_bytes()).hexdigest(),
            'skills':{p.parent.name:digest(p.parent) for p in sorted((root.parent/'skills').glob('*/SKILL.md'))}}


def pending_records(runtime, receipt):
    paths={Path(receipt)}
    for directory in ('self-maintenance','updates'):
        for path in (runtime/directory).glob('*/result.json'):
            record=read(path)
            # Recover request receipts left mid-batch by an exited coordinator;
            # historical batch receipts themselves are immutable evidence.
            recoverable=(record.get('status')=='update_failed' and record.get('continuation',{}).get('state')=='pending')
            if not record.get('id') and (record.get('status') in PENDING or recoverable or
                    record.get('update_id') and record.get('status') in {'validating','validated','reloading','activated'}):paths.add(path)
    return sorted(paths)


def publish(runtime, record, paths):
    # Immutable batch location + a single current pointer; preserve request provenance.
    record['label']=LABELS.get(record['status'],'更新待处理')
    _save(Path(record['receipt']),record)
    _save(runtime/'update.json',record)
    for path in paths:
        request=read(path)
        if str(path)==record['receipt']:continue
        request.update(status=record['status'],update_id=record['id'],update_receipt=record['receipt'])
        for key in ('error','build','pid','connection_verified','auth_state'):
            if key in record:request[key]=record[key]
            else:request.pop(key,None)
        _save(path,request)


def run_check(folder, name, command, timeout):
    with (folder/(name+'.log')).open('wb') as log:
        subprocess.run(command,cwd=ROOT,stdin=subprocess.DEVNULL,stdout=log,
                       stderr=subprocess.STDOUT,timeout=timeout,check=True)


def validate_update(folder):
    if not list(ROOT.glob('test_*.py')):raise RuntimeError('更新包缺少验证程序，未重载')
    run_check(folder,'tests',[sys.executable,'-X','utf8','-m','unittest','discover','-s',str(ROOT),'-q'],600)
    run_check(folder,'workbench',['powershell.exe','-NoProfile','-NonInteractive','-STA',
              '-File',str(ROOT/'run-workbench.ps1'),'-ValidateOnly'],60)
    run_check(folder,'workbench-build',['powershell.exe','-NoProfile','-NonInteractive',
              '-File',str(ROOT/'build-workbench.ps1')],90)


def activate(runtime, receipt, target, *, policy=None):
    reload_when_idle(runtime,receipt,idle_timeout=120,expected_build=target['build'],restore=False)
    record=read(receipt)
    if record['status'] not in ('activated','reloaded_auth_pending'):
        raise RuntimeError('更新未激活：'+record['status'])
    if record.get('reload_workbench', False):
        run_check(receipt.parent,'workbench-reload',['powershell.exe','-NoProfile','-NonInteractive',
                  '-File',str(ROOT/'reload-workbench-ui.ps1')],65)
    else:
        record['workbench_reload'] = 'skipped_by_request'
    status=read(runtime/'status.json')
    activation=reload_state(status,record['old_pid'],target['build'])
    if source_snapshot()!=target:raise RuntimeError('source_changed: 验证期间源码或技能发生变化')
    if activation is None:raise RuntimeError('新进程尚未就绪，不能报告已生效')
    if status.get('config_sha256')!=target['config_sha256']:raise RuntimeError('运行配置与已验证版本不同')
    if activation=='activated' and status.get('skill_tool_capability')!=target['skill_tool_capability']:
        raise RuntimeError('运行技能摘要与已验证版本不同')
    # A queued message may be claimed immediately after restore_pause. Publish
    # the reviewed settings under the same send barrier before releasing it.
    gate=ReplyControl(runtime)
    with gate.barrier():
        if policy is not None:
            state=gate.snapshot()
            if ((runtime/'stop.request').exists() or not state['paused'] or state.get('error')
                    or state['generation']!=record['maintenance_generation']):
                raise RuntimeError('更新期间暂停或停止状态已变化，未修改回复限制')
            record['reply_policy_version']=Settings(runtime).save(policy)['version']
        control=restore_pause(runtime,record)
    if control is None:raise RuntimeError('本人已停止服务，未恢复自动回复')
    record.update(status='verified' if activation=='activated' else activation,
                  build=status['build'],skill_tool_capability=status.get('skill_tool_capability',{}),
                  pid=status['pid'],connection_verified=activation=='activated',auth_state=status.get('auth_state'),
                  current_paused=control['paused'],resume_generation=control['generation'])
    return record


def execute(runtime, requested_receipt, idle_timeout=600, *, reload_workbench=False, policy=None):
    runtime=Path(runtime)
    with coordinator_lock(runtime):
        if policy is not None:
            # Never let another helper coalesce a policy update as a plain
            # reload. Only the local caller supplies settings, never a receipt.
            if requested_receipt is not None:raise ValueError('回复限制更新不能复用旧回执')
            Settings.validate(policy)
            if policy.get('version')!=Settings(runtime).snapshot()['version']:
                raise ValueError('回复限制已变更，未开始重载')
            requested_receipt=runtime/'updates'/uuid.uuid4().hex/'result.json'
            _save(requested_receipt,{'status':'queued','started_at':time.time()})
        requested_receipt=Path(requested_receipt)
        prior=read(requested_receipt)
        if prior.get('status') in FINISHED:return prior
        # Do not block a conversation's next patch while waiting for it to finish.
        deferred=wait_for_idle(runtime,idle_timeout)
        if deferred:
            prior.update(status=deferred,label=LABELS[deferred])
            _save(requested_receipt,prior);_save(runtime/'update.json',prior);return prior
        with source_lock(runtime,timeout=120):
            paths=pending_records(runtime,requested_receipt)
            target=source_snapshot()
            ident=uuid.uuid4().hex;folder=runtime/'updates'/ident;folder.mkdir(parents=True)
            receipt=folder/'result.json'
            record={'id':ident,'receipt':str(receipt),'status':'validating','started_at':time.time(),
                    'requests':[str(p) for p in paths],'source':str(ROOT),'target':target,'reload_workbench':reload_workbench}
            if (runtime/'update.json').exists():
                previous=read(runtime/'update.json');control=ReplyControl(runtime).snapshot()
                if (previous.get('maintenance_generation')==control['generation'] and
                        previous.get('original_paused') is False and control['paused']):
                    record['inherited_pause']={k:previous[k] for k in ('maintenance_generation','original_generation')}
            publish(runtime,record,paths)
            try:
                validate_update(folder)
                if source_snapshot()!=target:raise RuntimeError('source_changed: 测试期间源码或技能变化，未重载')
                record['status']='validated';publish(runtime,record,paths)
                record=activate(runtime,receipt,target,policy=policy) if policy is not None else activate(runtime,receipt,target)
                revision=subprocess.run(['git','rev-parse','--short','HEAD'],cwd=ROOT,
                                        capture_output=True,text=True,timeout=5)
                record.update(git_revision=revision.stdout.strip() if revision.returncode==0 else None,finished_at=time.time())
                publish(runtime,record,paths)
                return record
            except Exception as exc:
                record={**record,**read(receipt),'status':'update_failed','error':str(exc)[:1000],'finished_at':time.time()}
                publish(runtime,record,paths)
                raise


def reconcile_connection(runtime, live):
    """Complete a pending connection against the same verified activation."""
    path=Path(runtime)/'update.json'
    if not path.exists():return
    record=read(path);target=record.get('target',{})
    if (record.get('status')!='reloaded_auth_pending' or live.get('pid')!=record.get('pid') or
            live.get('auth_state')!='ready' or not live.get('network_connected') or
            any(live.get(k)!=target.get(k) for k in ('build','config_sha256','skill_tool_capability'))):return
    record.update(status='verified',connection_verified=True,auth_state='ready',connection_verified_at=time.time())
    publish(Path(runtime),record,[Path(p) for p in record.get('requests',[])])


def status_view(runtime):
    try:record=read(Path(runtime)/'update.json')
    except FileNotFoundError:return {}
    except (ValueError,OSError):return {'status':'unreadable','label':'更新状态不可读'}
    return {**{k:record[k] for k in ('id','status','build','pid','connection_verified','error','receipt') if k in record},
            'label':LABELS.get(record.get('status'),'更新待处理')}


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--runtime',type=Path,default=ROOT/'runtime')
    source=parser.add_mutually_exclusive_group()
    source.add_argument('--record',type=Path)
    source.add_argument('--reply-policy',type=Path,help='恢复接单前应用带当前版本号的本机回复设置')
    desktop = parser.add_mutually_exclusive_group()
    desktop.add_argument('--no-workbench',action='store_true',help='仅重载后台（默认），兼容既有更新命令')
    desktop.add_argument('--reload-workbench',action='store_true',help='本次已明确授权桌面操作时，额外重载工作台')
    args=parser.parse_args()
    receipt=args.record
    policy=read(args.reply_policy) if args.reply_policy else None
    if args.reply_policy and not isinstance(policy,dict):parser.error('回复设置必须是对象')
    if receipt is None and policy is None:
        receipt=args.runtime/'updates'/uuid.uuid4().hex/'result.json'
        _save(receipt,{'status':'queued','started_at':time.time()})
    result=execute(args.runtime.resolve(),receipt.resolve() if receipt else None,
                   reload_workbench=args.reload_workbench,policy=policy)
    print(json.dumps({k:result.get(k) for k in ('status','pid','receipt')},ensure_ascii=False))
    if result.get('status') not in ('verified','reloaded_auth_pending'):sys.exit(1)


if __name__=='__main__':main()
