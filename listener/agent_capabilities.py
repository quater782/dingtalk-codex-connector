"""Scoped document writes and explicitly registered read APIs; never a shell escape.

Pass the persistent Store folder, not a per-turn job folder, to ``call``. The
owner's config is the authority; model arguments cannot change roots, profile,
remote document allowlists, endpoint URLs or authentication headers.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import threading
import urllib.error
import urllib.parse
import urllib.request
from contextlib import nullcontext
from pathlib import Path

import local_context
import execution_policy

MAX_DOCUMENT_BYTES = 200_000
MAX_API_BYTES = 128_000
LOCK = threading.RLock()
PRIVATE_PARTS = local_context.PRIVATE_PARTS | {
    '.agents', '.codex', '.ssh', '.aws', '.azure', 'skills', 'memories',
    'capability-state', 'codex-approvals', 'codex-approval-responses',
}
CONTROL_NAMES = {'agents.md', 'skill.md', 'claude.md', 'gemini.md', 'policy.md', 'system.md'}
SECRET_KEY = re.compile(r'(?i)(?:password|passwd|secret|token|authorization|cookie|api.?key|private.?key|credential)')


def _text(value, label, maximum=MAX_DOCUMENT_BYTES):
    if not isinstance(value, str) or not value.strip() or '\x00' in value or len(value.encode('utf-8')) > maximum:
        raise ValueError(label + '为空、过长或包含无效字符')
    # Refuse instead of silently publishing damaged/redacted content.
    if _scrub(value) != '\n'.join(value.splitlines()):
        raise ValueError(label + '包含凭证类内容，不能写入文档')
    return value


def _identifier(value, label='ID'):
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', value):
        raise ValueError(label + '必须是真实返回的稳定 ID，不能是路径、URL 或参数')
    return value


def _message_identifier(value, label='message_id'):
    """Validate DingTalk message IDs without treating their base64 alphabet as a path."""
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_+/=-]{1,256}', value):
        raise ValueError(label + '必须是真实返回的稳定消息 ID，不能是路径、URL 或参数')
    return value


def _scrub(value, secrets=()):
    if isinstance(value, dict):
        return {k: '[credential omitted]' if SECRET_KEY.search(str(k)) else _scrub(v, secrets) for k, v in value.items()}
    if isinstance(value, list):
        return [_scrub(v, secrets) for v in value]
    if isinstance(value, str):
        for secret in secrets:
            if secret:
                value = value.replace(secret, '[credential omitted]')
        value = re.sub(r'(?i)((?:token|secret|password|api[_-]?key|authorization|cookie)\s*[=:]\s*)[^\s&"<>]+', r'\1[credential omitted]', value)
        return local_context.clean(value)
    return value


def _state(folder):
    if folder is None:
        raise ValueError('能力调用必须提供持久化工作台目录')
    path = Path(folder) / 'capability-state'
    path.mkdir(parents=True, exist_ok=True)
    return path


def _save(path, data):
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    os.replace(temp, path)


def _roots(cfg):
    values = cfg.get('markdown_write_roots', [])
    if not isinstance(values, list):
        raise ValueError('markdown_write_roots 配置必须是目录列表')
    return [Path(p).resolve() for p in values if isinstance(p, str) and Path(p).is_absolute()]


def _markdown_path(value, cfg):
    if not isinstance(value, str) or not value or '\x00' in value:
        raise ValueError('需要明确的 Markdown 绝对路径')
    raw = Path(value)
    if not raw.is_absolute() or '..' in raw.parts:
        raise ValueError('Markdown 路径必须为授权目录内的绝对路径，不允许 ..')
    # Check lexical components before resolving: links/junctions must never
    # turn a harmless-looking project path into a config or credential target.
    for part in raw.parts[1:]:
        lower = part.lower()
        if lower.startswith('.') or lower in PRIVATE_PARTS or lower in local_context.PRIVATE_NAMES or lower in CONTROL_NAMES:
            raise ValueError('禁止写入私密目录、运行目录或 Agent 控制文件')
        if any(c in part for c in (':', '*', '?', '<', '>', '|')) or part.endswith((' ', '.')):
            raise ValueError('Markdown 路径包含非法或歧义组件')
    if raw.suffix.lower() != '.md':
        raise ValueError('只允许写 Markdown (.md) 文件')
    for part in [raw, *raw.parents]:
        if part.exists() or part.is_symlink():
            info = part.lstat()
            if part.is_symlink() or getattr(info, 'st_file_attributes', 0) & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0x400):
                raise ValueError('不允许通过符号链接或目录联接写入')
    target = raw.resolve()
    if not cfg.get('_owner_request_authorized') and not any(target.is_relative_to(root) and target != root for root in _roots(cfg)):
        raise ValueError('不在本人配置的 Markdown 写入目录中')
    if target.exists() and (not target.is_file() or target.stat().st_nlink > 1):
        raise ValueError('目标必须是普通文件，不能是硬链接')
    return target


def markdown_write(args, folder, cfg, launch_guard=None):
    execution_policy.require_approved(cfg,'write_local_markdown',args)
    launch_guard=execution_policy.guard(cfg,'write_local_markdown',args,launch_guard)
    if not cfg.get('markdown_write_authorized'):
        raise ValueError('尚未授权本地 Markdown 写入')
    content = _text(args.get('content'), '正文')
    mode = args.get('mode', 'create')
    if mode not in ('create', 'append', 'replace'):
        raise ValueError('本地文档动作仅支持 create/append/replace')
    with LOCK:
        target = _markdown_path(args.get('path'), cfg)
        exists = target.exists()
        if mode == 'create' and exists:
            raise ValueError('目标已存在；先读取，再带 expected_sha256 更新')
        if mode != 'create' and not exists:
            raise ValueError('待更新文档不存在')
        old = target.read_bytes() if exists and target.stat().st_size <= MAX_DOCUMENT_BYTES else b''
        if exists and target.stat().st_size > MAX_DOCUMENT_BYTES:
            raise ValueError('现有文档超过 200 KB，不能由此工具覆盖')
        previous = hashlib.sha256(old).hexdigest() if exists else None
        if exists and args.get('expected_sha256') != previous:
            return {'status': 'conflict', 'written': False, 'path': str(target), 'current_sha256': previous,
                    'reason': '文档已变化或缺少版本摘要。重新 local_read 核对后使用本摘要，不能盲目覆盖。'}
        data = ((old.decode('utf-8-sig') + content) if mode == 'append' else content).encode('utf-8')
        if len(data) > MAX_DOCUMENT_BYTES:
            raise ValueError('更新后的文档超过 200 KB')
        if old and _scrub(old.decode('utf-8-sig')) != '\n'.join(old.decode('utf-8-sig').splitlines()):
            raise ValueError('现有文件包含凭证类内容，不能作为普通文档修改')
        target.parent.mkdir(parents=True, exist_ok=True)
        _markdown_path(str(target), cfg)
        # An exclusive staging file plus replace avoids following hardlinks and
        # keeps readers from seeing half-written Markdown.
        fd, staging_name = tempfile.mkstemp(prefix='document-', suffix='.tmp', dir=target.parent)
        staging = Path(staging_name)
        try:
            with os.fdopen(fd, 'wb') as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            with launch_guard() if launch_guard else nullcontext():
                _markdown_path(str(target), cfg)
                if exists:
                    if hashlib.sha256(target.read_bytes()).hexdigest() != previous:
                        raise ValueError('保存前文档已变化，请重新读取')
                    # Preserve the previous document in the protected workbench
                    # state before replacing it, keyed by its content hash.
                    backup = _state(folder) / ('markdown-backup-' + previous + '.txt')
                    if not backup.exists():
                        backup.write_bytes(old)
                    os.replace(staging, target)
                else:
                    # Link the complete staging file without replacing any target
                    # that appeared meanwhile, then remove the staging name.
                    os.link(staging, target)
        finally:
            staging.unlink(missing_ok=True)
        actual = hashlib.sha256(target.read_bytes()).hexdigest()
        verified = actual == hashlib.sha256(data).hexdigest()
        return {'status': 'verified' if verified else 'changed_after_write', 'written': True, 'path': str(target), 'sha256': actual,
                'bytes': len(data), 'previous_sha256': previous, 'verified': verified}


class _LaunchNotStarted(RuntimeError):
    pass


def _dws(argv, cfg, content=None, launch_guard=None):
    from runtime_dependencies import dws_executable
    from dws_traffic import child_env
    binary = Path(dws_executable())
    command = [str(binary), *argv, '--profile', cfg['profile'], '--format', 'json']
    try:
        with launch_guard() if launch_guard else nullcontext():
            process = subprocess.Popen(command, env=child_env(), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                       creationflags=0x08000000 if os.name == 'nt' else 0)
    except Exception as exc:
        raise _LaunchNotStarted('本轮已暂停、输入已更新或文档 CLI 无法启动，本次未提交写入。') from exc
    # The input/pause barrier covers launch only: a slow document service must
    # never prevent the listener from accepting new messages or pausing.
    try:
        stdout, stderr = process.communicate(content.encode('utf-8') if content is not None else b'', timeout=45)
    except subprocess.TimeoutExpired:
        process.kill()
        try:
            process.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            pass
        raise
    return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)


def _node_from(value):
    if not isinstance(value, dict):
        return None
    for candidate in (value, value.get('data'), value.get('content'), value.get('target')):
        if isinstance(candidate, dict):
            node = candidate.get('nodeId')
            if isinstance(node, str) and re.fullmatch(r'[A-Za-z0-9_-]{1,128}', node):
                return node
    return None


def _verified(value):
    return isinstance(value, dict) and value.get('status') == 'success' and value.get('complete') is not False and (
        value.get('verified') is True or isinstance(value.get('data'), dict) and value['data'].get('verified') is True)


def document_write(args, folder, cfg, launch_guard=None):
    execution_policy.require_approved(cfg,'write_dingtalk_document',args)
    launch_guard=execution_policy.guard(cfg,'write_dingtalk_document',args,launch_guard)
    if not cfg.get('document_write_authorized'):
        raise ValueError('尚未授权钉钉文档写入')
    request_id = _identifier(args.get('request_id'), 'request_id')
    action = args.get('action')
    content = _text(args.get('content'), '正文')
    if action not in ('create', 'append', 'replace'):
        raise ValueError('文档动作仅支持 create/append/replace（整篇替换自动创建恢复点）')
    root = _state(folder)
    profile_hash = hashlib.sha256(cfg['profile'].encode()).hexdigest()[:16]
    registry_path = root / ('documents-' + profile_hash + '.json')
    with LOCK:
        registry = json.loads(registry_path.read_text(encoding='utf-8')) if registry_path.exists() else []
        node = None
        if action == 'create':
            title = _text(args.get('title'), '标题', 300)
            if '\n' in title or '\r' in title:
                raise ValueError('标题不能包含换行')
            argv = ['doc', '+create', '--name=' + title, '--content', '-', '--doc-format', 'markdown']
            folder_id, workspace_id = cfg.get('document_create_folder_id'), cfg.get('document_create_workspace_id')
            if folder_id and workspace_id:
                raise ValueError('目标文件夹与知识库配置互斥')
            if folder_id:
                argv += ['--folder', _identifier(folder_id)]
            if workspace_id:
                argv += ['--workspace', _identifier(workspace_id)]
        else:
            node = _identifier(args.get('node_id'), 'node_id')
            if not cfg.get('_owner_request_authorized') and node not in registry and node not in cfg.get('document_write_node_ids', []):
                raise ValueError('该文档不在本人写入白名单，也不是本能力创建的文档')
            if action == 'append':
                argv = ['doc', '+update', '--node', node, '--command', 'append', '--content', '-', '--yes']
            else:
                argv = ['doc', '+checkpoint-update', '--node', node, '--mode', 'overwrite', '--content', '-', '--yes']
        fingerprint = hashlib.sha256(json.dumps([cfg['profile'], argv, content], ensure_ascii=False).encode()).hexdigest()
        receipt_path = root / ('write-' + profile_hash + '-' + request_id + '.json')
        if receipt_path.exists():
            prior = json.loads(receipt_path.read_text(encoding='utf-8'))
            if prior.get('fingerprint') != fingerprint:
                raise ValueError('request_id 已用于另一项写入，请勿复用')
            return {**prior, 'replayed_receipt': True}
        result = {'request_id': request_id, 'fingerprint': fingerprint, 'status': 'commit_unknown',
                  'verified': False, 'node_id': node, 'reason': '写入结果尚未确定；不得自动重发，先按原目标回读。'}
        _save(receipt_path, result)
        try:
            proc = _dws(argv, cfg, content, launch_guard=launch_guard)
        except subprocess.TimeoutExpired:
            return result
        except _LaunchNotStarted as exc:
            result.update(status='not_started', reason=str(exc))
            _save(receipt_path, result)
            return result
        except OSError:
            result.update(status='not_started', reason='文档 CLI 未能启动；检查安装路径。')
            _save(receipt_path, result)
            return result
        try:
            receipt = json.loads((proc.stdout or proc.stderr).decode('utf-8-sig'))
        except (ValueError, UnicodeError):
            receipt = {'error': '文档 CLI 未返回可解析回执；先回读，不重写。'}
        receipt = _scrub(receipt)
        node = _node_from(receipt) or node
        if action == 'create' and node and node not in registry:
            registry.append(node)
            _save(registry_path, registry)
        result.update(node_id=node, receipt=receipt, exit_code=proc.returncode)
        if proc.returncode == 0 and _verified(receipt) and node:
            result.update(status='verified', verified=True, reason='DWS 回执确认写入并回读。')
        else:
            result.update(reason='保留原始状态与步骤；结果尚未核验完成，先读取 node_id，不能自动重新创建或追加。')
        _save(receipt_path, result)
        return result


def _endpoint(name, cfg):
    endpoints = cfg.get('read_api_endpoints', {})
    if not isinstance(endpoints, dict) or name not in endpoints:
        raise ValueError('未登记该只读 API；需要本人配置已核实无业务写入的固定端点')
    rule = endpoints[name]
    if not isinstance(rule, dict) or rule.get('method', 'GET') not in ('GET', 'HEAD'):
        raise ValueError('已登记 API 只允许 GET/HEAD')
    url = rule.get('url', '')
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ('https', 'http') or not parts.hostname or parts.username or parts.password or parts.query or parts.fragment:
        raise ValueError('API 配置必须是固定 HTTP(S) URL，不能内嵌凭证、查询串或锚点')
    if any(c in url for c in ('\r', '\n', '\x00', '\\')):
        raise ValueError('API URL 无效')
    if rule.get('header_env') and parts.scheme != 'https':
        raise ValueError('携带认证的只读 API 必须使用 HTTPS')
    if not isinstance(rule.get('header_env', {}), dict) or not isinstance(rule.get('query_keys', []), list):
        raise ValueError('API 认证变量或查询字段配置无效')
    return rule


def api_read(args, cfg):
    if not cfg.get('api_read_authorized'):
        raise ValueError('尚未授权已登记 API 查询')
    name = args.get('name')
    rule = _endpoint(name, cfg)
    query = args.get('query', {})
    if not isinstance(query, dict) or len(query) > 20:
        raise ValueError('query 必须是最多 20 个键的对象')
    allowed = rule.get('query_keys', [])
    for key, value in query.items():
        if not isinstance(key, str) or key not in allowed or SECRET_KEY.search(key):
            raise ValueError('API 查询字段未授权或涉及凭证')
        if not isinstance(value, (str, int, float, bool)) or len(str(value)) > 1000:
            raise ValueError('API 查询参数只能是有长度限制的标量')
        if _scrub(str(value)) != str(value):
            raise ValueError('API 查询参数不能包含凭证类内容')
    payload = {'rule': rule, 'query': query}
    try:
        proc = subprocess.run([sys.executable, '-X', 'utf8', str(Path(__file__).resolve()), '--api-worker'],
                              input=json.dumps(payload, ensure_ascii=False).encode('utf-8'), capture_output=True,
                              timeout=20, creationflags=0x08000000 if os.name == 'nt' else 0)
    except subprocess.TimeoutExpired:
        return {'name': name, 'status': 'timeout', 'complete': False, 'reason': '只读 API 超过 20 秒总时限'}
    if proc.returncode:
        return {'name': name, 'status': 'error', 'complete': False, 'reason': '只读 API 请求失败，未返回原始异常或凭证'}
    try:
        return {'name': name, **_scrub(json.loads(proc.stdout.decode('utf-8')))}
    except (ValueError, UnicodeError):
        return {'name': name, 'status': 'error', 'complete': False, 'reason': '只读 API 返回无效结果'}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _api_worker(payload):
    rule, query = payload['rule'], payload['query']
    headers = {'Accept': 'application/json, text/plain', 'Accept-Encoding': 'identity'}
    secrets = []
    for key, env_name in rule.get('header_env', {}).items():
        if not re.fullmatch(r'[A-Za-z][A-Za-z0-9-]*', key) or key.lower() in ('host', 'content-length', 'transfer-encoding', 'connection'):
            return {'status': 'configuration_error', 'complete': False}
        value = os.environ.get(env_name, '')
        if not value or any(c in value for c in ('\r', '\n')):
            return {'status': 'authentication_unavailable', 'complete': False}
        headers[key] = value
        secrets.extend([value, value.removeprefix('Bearer ')])
    url = rule['url'] + ('?' + urllib.parse.urlencode(query) if query else '')
    # No ambient proxy credentials/cookies and no redirects (including same
    # host redirects) to turn a registered read route into an arbitrary URL.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    request = urllib.request.Request(url, headers=headers, method=rule.get('method', 'GET'))
    try:
        with opener.open(request, timeout=8) as response:
            if rule.get('method', 'GET') == 'HEAD':
                return {'status': 'success', 'http_status': response.status, 'complete': True, 'body': ''}
            raw = response.read(MAX_API_BYTES + 1)
            media = response.headers.get_content_type()
            if not (media.startswith('text/') or media == 'application/json' or media.endswith('+json')):
                return {'status': 'unsupported_content', 'http_status': response.status, 'complete': False}
            truncated = len(raw) > MAX_API_BYTES
            text = raw[:MAX_API_BYTES].decode('utf-8', errors='replace')
            try:
                data = json.loads(text)
            except ValueError:
                data = text
            return {'status': 'success', 'http_status': response.status, 'complete': not truncated,
                    'truncated': truncated, 'body': _scrub(data, secrets),
                    'scope': '单次已登记只读 API 响应；不表示业务写入或部署完成。'}
    except urllib.error.HTTPError as error:
        return {'status': 'http_error', 'http_status': error.code, 'complete': False,
                'reason': '请求失败或重定向被拒绝；未自动换地址或重试。'}
    except (OSError, ValueError, urllib.error.URLError):
        return {'status': 'network_error', 'complete': False}


def catalogue(folder, cfg):
    import manual_edits
    nodes = cfg.get('document_write_node_ids', [])
    registry = _state(folder) / ('documents-' + hashlib.sha256(cfg.get('profile', '').encode()).hexdigest()[:16] + '.json')
    created = json.loads(registry.read_text(encoding='utf-8')) if registry.exists() else []
    endpoints = []
    for name in cfg.get('read_api_endpoints', {}):
        try:
            rule = _endpoint(name, cfg)
            endpoints.append({'name': name, 'description': rule.get('description', ''), 'method': rule.get('method', 'GET'),
                              'query_keys': rule.get('query_keys', []), 'configured': True})
        except ValueError:
            endpoints.append({'name': name, 'configured': False})
    policy=execution_policy.effective(cfg)
    owner=bool(cfg.get('_owner_request_authorized'))
    writable=owner or policy['mode']!='readonly'
    every=bool(cfg.get('_request_requires_approval')) or policy['mode']=='approve_writes'
    return {'execution_policy':policy,'document_write': {'authorized': bool(cfg.get('document_write_authorized')) and writable, 'allowed_node_ids': nodes,
                               'created_node_ids': created, 'actions': ['create', 'append', 'replace'], 'all_accessible_documents':owner,
                               'desktop_approval':'none_owner_request' if owner else 'every_write' if every else 'per_document' if cfg.get('desktop_edit_approval_required') else 'configured_scope',
                               'desktop_approved_node_ids':manual_edits.granted_documents(folder,cfg),
                               'scope': 'DWS 当前登录本人发起，文档新建、编辑和发送直接执行。' if owner else '每次具体写入都须数字分身桌面弹窗批准，旧文档授权不能代替本次批准。' if every else '按具体文档链接审批一次；新建先审批，后续编辑仅该文档沿用。启用时可在钉钉回复审批编号。' if cfg.get('desktop_edit_approval_required') else '新建到本人配置位置；修改仅限登记或本能力创建的文档。'},
            'markdown_write': {'authorized': bool(cfg.get('markdown_write_authorized')) and writable, 'roots': [str(p) for p in _roots(cfg)],'all_local_document_paths':owner,
                                'desktop_approval_required':not owner and (every or bool(cfg.get('desktop_edit_approval_required'))),
                               'scope': '仅普通 .md 文档；不含凭证、Agent 规则、私密目录和运行目录；更新需要 SHA-256。'},
            'api_read': {'authorized': bool(cfg.get('api_read_authorized')), 'endpoints': endpoints,
                         'available': bool(cfg.get('api_read_authorized') and any(e['configured'] for e in endpoints)),
                         'scope': '仅配置的固定 GET/HEAD 端点；未登记时不可调用任意 URL。'},
            'codex_tasks': {'authorized':bool(cfg.get('codex_tasks_authorized')),
                            'send_authorized':bool(cfg.get('codex_task_send_authorized')),
                            'create_authorized':bool(cfg.get('codex_task_create_authorized')),
                            'workspace_create_authorized':bool(cfg.get('codex_workspace_create_authorized')),
                            'workspace_roots':cfg.get('codex_workspace_roots',[]),
                            'workspace_registration':'desktop_manual_add_then_list_projects_readback',
                            'busy_default':'queue', 'completion_return':True,
                             'new_thread_permissions':'project_config_before_creation',
                             'new_thread_permission_mode':cfg.get('desktop_session_permission_mode','custom'),
                            'scope':'桌面在线时查询与发消息；忙时排队，明确要求时立即追加。仅本人私聊按明确要求新建任务，完成后回传；不归档其他任务。'},
            'attachments': {'authorized':bool(cfg.get('attachment_send_authorized')),'roots':cfg.get('attachment_roots',[]),'all_local_work_files':owner,'desktop_approval_required':not owner,'max_bytes':50*1024*1024},
            'remote_approval': {'enabled':bool(cfg.get('remote_approval_enabled')),'scope':'本人私聊的当前监听器命令/文件请求；桌面委派任务仍使用桌面自身审批'},
            'self_maintenance': {'authorized':bool(cfg.get('self_maintenance_authorized')) and writable,
                                 'code_authorized':bool(cfg.get('self_code_authorized')),
                                 'scope':'仅本人私聊；Skill、列出的业务配置和自身程序源文件，版本校验、隔离测试、备份、空闲重载。'},
            'search': '本地搜索使用 local_search/local_read；钉钉搜索使用 dws_read 的 doc/drive/aisearch/chat 只读入口。'}


def call(name, args, folder, cfg, launch_guard=None):
    if name == 'capability_catalog':
        return catalogue(folder, cfg)
    if name == 'write_local_markdown':
        return markdown_write(args, folder, cfg, launch_guard=launch_guard)
    if name == 'write_dingtalk_document':
        return document_write(args, folder, cfg, launch_guard=launch_guard)
    if name == 'read_registered_api':
        return api_read(args, cfg)
    raise ValueError('未注册的扩展能力')


TOOLS = [
    local_context.spec('capability_catalog', '查看已授权文档、Codex 任务、自我维护和只读 API 能力。没有配置不代表可用；不返回凭证。', {}, []),
    local_context.spec('write_local_markdown', '写授权项目目录内的普通 Markdown 文档，DWS 当前登录本人发起时直接执行，其他人发起时由数字分身桌面弹窗逐次批准。create 禁止覆盖；append/replace 必须先 local_read 核对并传 expected_sha256，冲突返回摘要但不会写入；保留恢复副本。不允许修改 Agent 规则或凭证。',
                       {'path': {'type': 'string'}, 'content': {'type': 'string'}, 'mode': {'type': 'string', 'enum': ['create', 'append', 'replace']}, 'expected_sha256': {'type': 'string'}}, ['path', 'content', 'mode']),
    local_context.spec('write_dingtalk_document', '创建或编辑钉钉文字文档。先 capability_catalog 查看权限；DWS 当前登录本人发起时直接执行，不再要求文档白名单、弹窗或钉钉审批编号；其他人每次操作均须数字分身桌面弹窗批准。replace 整篇替换先创建恢复点。request_id 是同一写入意图的稳定唯一编号；超时/未知/部分失败只回读原 node_id，不换编号重写。只有 verified=true 才表示已回读核验。禁止写无关个人信息。',
                       {'action': {'type': 'string', 'enum': ['create', 'append', 'replace']}, 'request_id': {'type': 'string'}, 'title': {'type': 'string'}, 'node_id': {'type': 'string'}, 'content': {'type': 'string'}}, ['action', 'request_id', 'content']),
    local_context.spec('read_registered_api', '调用 capability_catalog 中本人已登记的非写入 API。只支持固定 GET/HEAD，不能传 URL、Headers、认证、请求体或执行脚本；返回已脱敏且有时限/大小上限。',
                       {'name': {'type': 'string'}, 'query': {'type': 'object', 'additionalProperties': {'type': ['string', 'integer', 'number', 'boolean']}}}, ['name']),
]

for tool in TOOLS:
    tool['annotations'] = {'readOnlyHint': tool['name'] in ('capability_catalog', 'read_registered_api'),
                           'destructiveHint': tool['name'].startswith('write_'),
                           'openWorldHint': tool['name'] in ('read_registered_api', 'write_dingtalk_document')}

if __name__ == '__main__':
    if sys.argv[1:] != ['--api-worker']:
        raise SystemExit(2)
    try:
        output = _api_worker(json.loads(sys.stdin.buffer.read(32_000).decode('utf-8')))
    except Exception:
        output = {'status': 'error', 'complete': False}
    sys.stdout.buffer.write(json.dumps(output, ensure_ascii=False).encode('utf-8'))
