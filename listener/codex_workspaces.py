"""Owner-only directory preparation; only the desktop can establish membership.

There is no project-registration tool in the installed App Tools catalog. Do
not edit global-state.json or synthesize projects. Reconcile through list_projects.
"""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import time

from agent_capabilities import _identifier, _save
import execution_policy

READ_NAMES = {'codex_workspace_read', 'codex_workspace_status'}
NAMES = READ_NAMES | {'codex_workspace_create'}


def owner(session):
    if not execution_policy.owner_request(session):
        raise ValueError('工作区操作仅接受本人原始私聊或真实 @自己')


def checked_path(value, cfg):
    if not isinstance(value, str) or not value or len(value) > 500 or any(ord(c) < 32 for c in value):
        raise ValueError('需要明确的绝对目录路径')
    path = Path(value)
    if not path.is_absolute() or value.startswith(('\\\\', '//')):
        raise ValueError('只接受本机绝对路径，不接受相对路径、UNC 或设备路径')
    for part in path.parts[1:]:
        if (part in ('.', '..') or part.startswith('.') or part.endswith((' ', '.'))
                or any(c in part for c in ':<>"|?*')
                or re.fullmatch(r'(?i)(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?', part)):
            raise ValueError('路径含隐藏、保留或歧义目录名')
    # Path drops explicit '.' segments; reject them before normalization too.
    if any(p in ('.', '..') for p in re.split(r'[/\\]', value)):
        raise ValueError('不接受 . 或 .. 路径段')
    roots = cfg.get('codex_workspace_roots', [])
    if not isinstance(roots, list) or not roots:
        raise ValueError('尚未配置工作区允许根目录；不能借用文档写入权限')
    allowed = []
    for item in roots:
        root = Path(item)
        if not root.is_absolute() or not root.is_dir():
            raise ValueError('工作区允许根目录必须是现存绝对目录')
        allowed.append(root)
    # Reject junctions/symlinks even if their current destination is in a root.
    for item in [path, *path.parents]:
        if item.exists() or item.is_symlink():
            info = item.lstat()
            if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
                raise ValueError('工作区路径不能经过符号链接或目录联接')
    resolved = path.resolve()
    if not any(resolved != r.resolve() and resolved.is_relative_to(r.resolve()) for r in allowed):
        raise ValueError('工作区必须在允许根目录之下，不能使用根目录本身')
    if path.exists() and not path.is_dir():
        raise ValueError('工作区目标不是目录')
    if not path.exists() and not path.parent.is_dir():
        raise ValueError('父目录不存在；不递归创建路径')
    return resolved


def identity(path):
    info = path.stat()
    return [info.st_dev, info.st_ino, info.st_ctime_ns if os.name == 'nt' else getattr(info, 'st_birthtime_ns', 0)]


def snapshot(path):
    exists = path.exists()
    value = {'path': str(path), 'exists': exists,
             'identity': identity(path) if exists else None, 'parent_identity': identity(path.parent),
             'modified_ns': path.stat().st_mtime_ns if exists else None}
    digest = hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest() if exists else None
    return {**value, 'sha256': digest}


def original_source(session, mid):
    """Bind the intent to a current original inbox message, never model claims."""
    # Message IDs are opaque transport data; authority comes from inbox equality.
    if not isinstance(mid, str) or not mid or len(mid) > 256:
        raise ValueError('需要当前本人来信的消息 ID')
    rows = getattr(session, 'batch', [])[:getattr(session, 'fed', 0)]
    if not rows or json.loads(rows[-1]['payload']).get('message_id') != mid:
        raise ValueError('需要绑定当前最新本人来信，不能复用历史或转发授权')
    source = json.loads(session.source({'reply_to_message_id': mid})['payload'])
    text = source.get('content', '')
    owner_channel = source.get('channel') == 'direct' or (
        source.get('channel') == 'mention' and source.get('type') == 'user_im_message_receive_at')
    if (not owner_channel or source.get('sender_open_dingtalk_id') != session.cfg['self_open_id']
            or source.get('forward_messages') or source.get('quoted_message') or source.get('message_ai_send_flag')
            or source.get('messageAiSendFlag') or not isinstance(text, str)):
        raise ValueError('工作区创建需要本人原始私聊，引用、转发或自动消息不能授权')
    return mid, text


def explicit_source(session, args, path):
    mid, text = original_source(session, args.get('source_message_id'))
    normalized = text.replace('/', '\\').casefold()
    if (str(path).replace('/', '\\').casefold() not in normalized
            or not re.search(r'(?:创建|新建|建立|create|add).{0,20}(?:工作区|项目|workspace|project)', text, re.I)
            or re.search(r'不要|不用|别创建|禁止|不需要|如何|怎么|do not|don.t create', text, re.I)):
        raise ValueError('当前本人来信须明确要求创建工作区并包含目标绝对路径；含糊请求请先确认')
    return mid


def explicit_session_source(session, mid):
    mid, text = original_source(session, mid)
    if (not re.search(r'(?:创建|新建|建立|create|start).{0,20}(?:session|会话|任务|thread|chat)', text, re.I)
            or re.search(r'不要|不用|别创建|禁止|不需要|如何|怎么|do not|don.t create', text, re.I)):
        raise ValueError('当前本人原始来信须明确要求新建 Session，工作区创建本身不授权执行任务')
    return mid


def record_path(session, ident):
    key = hashlib.sha256(json.dumps([session.cfg.get('profile'), session.key, ident]).encode()).hexdigest()
    return session.store.folder / 'codex-workspaces' / (key + '.json')


@contextmanager
def exclusive(session, folder_name='codex-workspaces', label='工作区'):
    """No waiting, including across processes. A crash lock needs owner inspection."""
    folder = session.store.folder / folder_name
    folder.mkdir(exist_ok=True)
    lock = folder / 'mutation.lock'
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        raise ValueError(label+'有并发请求或中断锁；核对已有记录后再处理，不自动抢锁') from None
    try:
        os.write(fd, str(os.getpid()).encode())
        yield
    finally:
        os.close(fd)
        lock.unlink()


def reconcile(record, session, bridge):
    record = {k: v for k, v in record.items() if k not in ('project_id', 'verified_at')}
    if record['status'] == 'preparing':
        return {**record, 'status': 'unknown', 'reason': '上次目录准备中断，需核对；不自动重放'}
    path = checked_path(record['path'], session.cfg)
    if not path.is_dir() or identity(path) != record.get('directory_identity'):
        return {**record, 'status': 'conflict', 'reason': '目录不存在或已被替换；未创建 Session'}
    try:
        data = bridge.call('list_projects', {})
        if not isinstance(data.get('projects'), list):
            raise ValueError('桌面未返回可核验的项目列表')
        matches = [p for p in data['projects'] if isinstance(p, dict)
                   and p.get('hostId') == 'local' and p.get('projectKind') == 'local'
                   and isinstance(p.get('path'), str) and Path(p['path']).is_absolute()
                   and os.path.normcase(os.path.normpath(p['path'])) == os.path.normcase(str(path))]
        if len(matches) > 1:
            return {**record, 'status': 'conflict', 'reason': '桌面存在相同路径的多个项目，需人工核对'}
        if matches and isinstance(matches[0].get('projectId'), str) and matches[0]['projectId']:
            return {**record, 'status': 'verified', 'project_id': matches[0]['projectId'],
                    'verified_at': time.time(), 'reason': '已从桌面真实列表核实本机目录与项目 ID'}
        record = {k: v for k, v in record.items() if k not in ('project_id', 'verified_at')}
        return {**record, 'status': 'pending_registration',
                'reason': '目录已就绪；当前 App Tools 无注册项目接口。请本人在桌面添加该目录或刷新，再回读状态；尚未创建 Session'}
    except Exception:
        record = {k: v for k, v in record.items() if k not in ('project_id', 'verified_at')}
        return {**record, 'status': 'verification_unavailable', 'reason': '桌面列表回读失败；尚未核实项目，不创建 Session'}


def load_verified(session, ident, bridge):
    owner(session)
    cfg=execution_policy.for_session(session)
    if not cfg.get('codex_tasks_authorized') or not cfg.get('codex_task_create_authorized'):
        raise ValueError('当前配置已停止授权创建 Session')
    path = record_path(session, _identifier(ident, 'workspace_request_id'))
    if not path.exists():
        raise ValueError('当前本人私聊没有此工作区请求')
    record = reconcile(json.loads(path.read_text(encoding='utf-8')), session, bridge)
    if record['status'] != 'verified':
        raise ValueError(record['reason'])
    return record


def public(record):
    return {k: v for k, v in record.items() if k not in ('signature', 'directory_identity')}


def call(name, args, session, guard, bridge):
    owner(session)
    if name == 'codex_workspace_read':
        return snapshot(checked_path(args.get('path'), session.cfg))
    ident = _identifier(args.get('request_id'), 'request_id')
    journal = record_path(session, ident)
    if name == 'codex_workspace_status':
        if not journal.exists():
            return {'status': 'not_found'}
        return public(reconcile(json.loads(journal.read_text(encoding='utf-8')), session, bridge))
    if name != 'codex_workspace_create':
        raise ValueError('未知工作区操作')
    if not session.cfg.get('codex_workspace_create_authorized'):
        raise ValueError('尚未授权工作区创建')
    if execution_policy.effective(session.cfg)['mode'] != 'legacy':
        raise ValueError('当前执行方案禁止桌面工作区及 Session 写入')
    path = checked_path(args.get('path'), session.cfg)
    mid = explicit_source(session, args, path)
    create = args.get('create_directory', False)
    if type(create) is not bool or 'expected_sha256' not in args:
        raise ValueError('须提供目录摘要（不存在为 null）及布尔 create_directory')
    signature = hashlib.sha256(json.dumps([str(path), create, args['expected_sha256'], mid], sort_keys=True).encode()).hexdigest()
    with exclusive(session):
        if journal.exists():
            record = json.loads(journal.read_text(encoding='utf-8'))
            if record['signature'] != signature:
                raise ValueError('同一 request_id 不能更改工作区路径或请求摘要')
            return public(reconcile(record, session, bridge))
        before = snapshot(path)
        if before['sha256'] != args['expected_sha256']:
            return {'status': 'conflict', 'written': False, 'current_sha256': before['sha256']}
        if not before['exists'] and not create:
            raise ValueError('目录不存在；明确 create_directory=true 才可创建')
        record = {'request_id': ident, 'path': str(path), 'signature': signature, 'status': 'preparing',
                  'source_message_id': mid, 'created': time.time(), 'directory_created': False}
        import manual_edits
        approved = manual_edits.authorize(session, name, args)
        with execution_policy.guard(approved, name, args, guard)():
            # Approval/new input may have changed path identity or the live policy.
            if execution_policy.effective(session.cfg)['mode'] != 'legacy':
                raise ValueError('执行方案已更新，未创建工作区')
            checked_path(str(path), session.cfg)
            if snapshot(path) != before:
                return {'status': 'conflict', 'written': False, 'reason': '审批期间目录状态发生变化'}
            _save(journal, record)  # Crash after this point is never automatically replayed.
            if not before['exists']:
                path.mkdir()
                record['directory_created'] = True
            record.update(status='pending_registration', directory_identity=identity(path))
            _save(journal, record)
        record = reconcile(record, session, bridge)
        _save(journal, record)
        return public(record)
