"""Owner requests run directly; other actors need exact desktop consent."""
import difflib
import hashlib
import json
from pathlib import Path
import time

import agent_capabilities as capabilities
import codex_approvals
import self_maintenance
import execution_policy
import controlled_commands
import subprocess
import file_delivery


def _grant_path(folder, cfg, node):
    identity = [cfg['profile'], cfg.get('self_open_id'), node]
    key = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
    return Path(folder)/'document-edit-grants'/(key+'.json')


def document_granted(folder, cfg, node):
    try:
        item = json.loads(_grant_path(folder,cfg,node).read_text(encoding='utf-8'))
    except FileNotFoundError:
        return False
    # A malformed/unreadable grant must fail closed, never imply approval.
    return (item.get('state')=='approved' and item.get('node_id')==node
            and item.get('profile')==cfg['profile'] and item.get('owner_open_id')==cfg.get('self_open_id'))


def save_document_grant(session, node):
    node = capabilities._identifier(node, 'node_id')
    path = _grant_path(session.store.folder,session.cfg,node)
    path.parent.mkdir(parents=True,exist_ok=True)
    capabilities._save(path, {'state':'approved','profile':session.cfg['profile'],
        'owner_open_id':session.cfg.get('self_open_id'),'node_id':node,'approved_at':time.time(),
        'thread_id':session.thread_id,'turn_id':session.turn_id,'scope':session.key})


def granted_documents(folder, cfg):
    result=[]
    for path in (Path(folder)/'document-edit-grants').glob('*.json'):
        item=json.loads(path.read_text(encoding='utf-8'))
        node=item.get('node_id')
        if isinstance(node,str) and document_granted(folder,cfg,node):result.append(node)
    return sorted(set(result))


def _change(path, before, after):
    return {'path':str(path),'kind':{'type':'update' if before is not None else 'add'},
            'diff':''.join(difflib.unified_diff((before or '').splitlines(keepends=True),
                after.splitlines(keepends=True),fromfile=str(path),tofile=str(path)))}


def authorize(session, name, args):
    """Return a request-local config; callers still enforce their mutation guard."""
    cfg=execution_policy.for_session(session)
    execution_policy.ensure_mutation_allowed(cfg,name)
    if cfg['_owner_request_authorized']:
        if name=='run_local_command':cfg['_approved_local_command']=controlled_commands.validate(args)
        return cfg
    changes=[]
    command_preview=None
    reason=''
    scope='仅本次本机文件修改；不授权后续修改'
    if name=='run_local_command':
        if execution_policy.effective(cfg)['mode']!='approve_writes':raise ValueError('通用命令仅在“写入需批准”方案下开放')
        command_preview=controlled_commands.validate(args)
        reason='命令影响：'+command_preview['impact']+'\n目标：'+'；'.join(command_preview['targets'])+'\n超时：'+str(command_preview['timeout_seconds'])+' 秒'
        scope='仅本次展示的具体命令、目录、目标与影响；不保存任何后续批准'
    elif name=='send_file':
        path=file_delivery.validate(args.get('path'),cfg)
        digest=hashlib.sha256(path.read_bytes()).hexdigest()
        changes=[{'path':str(path),'kind':{'type':'send'},
                  'diff':'发送到当前会话的附件：'+path.name+'\nSHA-256: '+digest+'\n大小：'+str(path.stat().st_size)+' 字节'}]
        reason='文档附件发送：'+str(path)
        scope='仅本次发送此 SHA-256 的附件到当前会话'
        cfg={**cfg,'_approved_attachment_sha256':digest}
    elif name=='write_local_markdown':
        if not session.cfg.get('markdown_write_authorized'):raise ValueError('尚未授权本地文档写入')
        path=capabilities._markdown_path(args.get('path'),session.cfg)
        content=capabilities._text(args.get('content'),'正文')
        if path.exists() and path.stat().st_size>capabilities.MAX_DOCUMENT_BYTES:raise ValueError('文档超过大小限制')
        before=path.read_text(encoding='utf-8-sig') if path.exists() else None
        after=(before or '')+content if args.get('mode')=='append' else content
        changes=[_change(path,before,after)]
        reason='本地文档修改：'+str(path)
    elif name=='codex_workspace_create':
        import codex_workspaces
        codex_workspaces.owner(session)
        path=codex_workspaces.checked_path(args.get('path'),session.cfg)
        changes=[{'path':str(path),'kind':{'type':'add' if not path.exists() else 'verify'},
                  'diff':'仅准备此目录并回读桌面项目；不修改目录内文件，不写全局配置。'}]
        reason='本人指定工作区目录准备；桌面项目注册需真实回读，不包含新 Session 的任务执行授权。'
    elif name=='self_update_apply':
        if session.key!='direct:'+session.cfg.get('self_open_id',''):
            raise ValueError('自身维护仅接受本人私聊')
        for item in args.get('changes',[]):
            path=self_maintenance.target(item['path'])
            if path.exists() and path.stat().st_size>2_000_000:raise ValueError('维护文件超过大小限制')
            before=path.read_text(encoding='utf-8-sig') if path.exists() else None
            changes.append(_change(path,before,item['content']))
        reason='分身自身维护：'+str(args.get('reason',''))
    elif name=='write_dingtalk_document':
        if not session.cfg.get('document_write_authorized'):raise ValueError('尚未授权钉钉文档写入')
        action=args.get('action')
        if action not in ('create','append','replace'):raise ValueError('不支持的文档操作')
        node=capabilities._identifier(args.get('node_id'),'node_id') if action!='create' else None
        target=('https://alidocs.dingtalk.com/i/nodes/'+node) if node else ('新建钉钉文档：'+capabilities._text(args.get('title'),'标题',300))
        scope='仅本次对此文档的具体修改；后续修改需要重新批准'
        changes=[{'path':target,'kind':{'type':action},'diff':capabilities._text(args.get('content'),'正文')}]
        reason='钉钉文档编辑授权。操作：'+action+'；'+target
    else:
        return session.cfg
    params={'requestMethod':'item/commandExecution/requestApproval' if command_preview else 'item/fileChange/requestApproval',
        'threadId':session.thread_id,'turnId':session.turn_id,'reason':reason}
    if command_preview:params.update(command=subprocess.list2cmdline(command_preview['command']),cwd=command_preview['cwd'],operation='run_local_command')
    answer=codex_approvals.request(session, params,
        proposed_changes={'changes':changes},approval_scope=scope,desktop_only=True)
    if answer.get('decision')!='accept':raise ValueError('本人未批准此编辑请求（拒绝、超时或任务已失效），未执行写入。')
    approved=execution_policy.approved_config(cfg,name,args)
    if command_preview:approved['_approved_local_command']=command_preview
    if name=='write_dingtalk_document' and node:
        return {**approved,'document_write_node_ids':list(set(session.cfg.get('document_write_node_ids',[])+[node]))}
    return approved
