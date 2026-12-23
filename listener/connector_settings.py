"""Local AI discovery and isolated model/tool checks. No business tools are exposed."""
from __future__ import annotations
import hashlib
import json
import os
from pathlib import Path
import queue
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
import threading
import uuid
from runtime_dependencies import codex_executable

LABELS = {'codex': 'Codex', 'workbuddy': 'WorkBuddy', 'claudecode': 'Claude Code'}
FAILURE_MESSAGES = {
    'login_required': 'CLI 可用，但未取得可用登录状态。请在所选软件中完成登录、确认 CLI 账号可用后重试。',
    'authentication_rejected': 'CLI 可用，但登录凭据被拒绝。请在所选软件中重新登录后重试。',
    'permission_denied': 'CLI 可用，但服务拒绝了模型访问权限。请确认该账号可使用所选模型。',
    'quota_or_rate_limit': 'CLI 可用，但模型额度或请求频率受限。请检查账号额度或稍后重试。',
    'model_unavailable': 'CLI 可用，但所选模型不可用。请在高级设置中调整模型，或留空使用软件默认。',
    'network_error': 'CLI 可用，但连接模型服务失败。请检查该软件的网络或代理设置后重试。',
    'provider_error': 'CLI 可用，但模型本轮未完成。请先在所选软件中确认模型能正常回答，再重试。'}
FLAGS = ('--print', '--tools', '--strict-mcp-config', '--mcp-config', '--input-format',
         '--output-format', '--no-session-persistence', '--system-prompt', '--allowedTools')


def isolated_cli_options(provider):
    settings = {'hooks': {}, 'enabledPlugins': {}}
    if provider == 'workbuddy':
        settings['memory'] = {'autoMemoryEnabled': False, 'teamMemory': {'enabled': False}}
        args = ['--setting-sources', 'none']
    elif provider == 'claudecode':
        settings.update(disableAllHooks=True, autoMemoryEnabled=False)
        args = ['--setting-sources', '', '--disable-slash-commands']
    else:
        raise ValueError('未知 CLI 隔离类型')
    args += ['--settings', json.dumps(settings, separators=(',', ':'))]
    env = {'CODEBUDDY_CODE_DISABLE_BACKGROUND_TASKS': '1', 'CODEBUDDY_DISABLE_PLUGIN_INSTALLS': '1',
           'CODEBUDDY_PLUGIN_DIRS': '', 'CODEBUDDY_MEMORY_ENABLED': 'false',
           'CODEBUDDY_TEAM_MEMORY_ENABLED': 'false', 'CODEBUDDY_CODE_DISABLE_AUTO_MEMORY': '1',
           'CODEBUDDY_DISABLE_AUTO_MEMORY': '1', 'CODEBUDDY_MEMORY_EXTRACTION_DISABLED': '1',
           'CLAUDE_CODE_DISABLE_AUTO_MEMORY': '1'}
    return args, env


def selected(cfg):
    value = cfg.get('message_connector', 'codex')
    if value not in LABELS:
        raise ValueError('未知消息处理连接器：' + str(value))
    return value


def discover(provider):
    """Inspect only PATH and known installations, never launch a GUI or shell shim."""
    if provider not in LABELS:
        raise ValueError('未知消息处理连接器')
    local = Path(os.environ.get('LOCALAPPDATA', str(Path.home() / 'AppData/Local')))
    roaming = Path(os.environ.get('APPDATA', str(Path.home() / 'AppData/Roaming')))
    node = shutil.which('node') or shutil.which('node.exe')
    candidates = []
    def add(command, origin):
        executable = shutil.which(command[0])
        if not executable or Path(executable).suffix.lower() in ('.cmd', '.bat', '.ps1'):
            return
        if len(command) > 1 and not Path(command[1]).is_file():
            return
        resolved = [executable, *command[1:]]
        if not any(c['command'] == resolved for c in candidates):
            candidates.append({'command': resolved, 'origin': origin, 'executable': executable})
    if provider == 'codex':
        try:
            add([codex_executable()], 'Codex 原生 CLI')
        except OSError as exc:
            return {'installed':False, 'candidates':[], 'command':[], 'message':str(exc)}
    elif provider == 'claudecode':
        add(['claude'], 'PATH')
        add([str(Path.home() / '.local/bin/claude.exe')], 'Claude 安装目录')
        add([str(local / 'Microsoft/WinGet/Links/claude.exe')], 'Windows 已安装应用')
        if node:
            add([node, str(roaming / 'npm/node_modules/@anthropic-ai/claude-code/cli.js')], 'Claude npm 安装')
    else:
        add(['workbuddy'], 'PATH')
        if node:
            versions = local / 'Programs/WorkBuddy/versions'
            def version_key(path):
                try: return tuple(int(v) for v in path.name.split('.'))
                except ValueError: return ()
            for version in sorted(versions.glob('*'), key=version_key, reverse=True):
                add([node, str(version / 'resources/app.asar.unpacked/cli/dist/codebuddy-lite-wb.mjs')],
                    'WorkBuddy ' + version.name + ' 内置 CLI')
            add([node, str(local / 'Programs/WorkBuddy/resources/app.asar.unpacked/cli/bin/codebuddy')],
                'WorkBuddy 内置 CLI')
    return {'installed': bool(candidates), 'candidates': candidates,
            'command': candidates[0]['command'] if candidates else [],
            'message': '已找到执行入口' if candidates else '未找到 CLI，请先安装或在高级设置中指定入口'}


def profile(cfg, provider=None):
    provider = provider or selected(cfg)
    from codex_settings import configured_selection
    detected = discover(provider)
    defaults = {'command': ['codex'] if provider == 'codex' else detected['command'],
                'model': configured_selection(cfg) if provider == 'codex' else '', 'timeout_seconds': 600}
    return {**defaults, **cfg.get('message_connectors', {}).get(provider, {})}


def validate(provider, value):
    if provider not in LABELS:
        raise ValueError('未知消息处理连接器')
    command = value.get('command') or profile({}, provider)['command']
    if not isinstance(command, list) or not command or any(not isinstance(s, str) or not s.strip() or '\x00' in s for s in command):
        raise ValueError('未找到执行入口，请重新扫描或展开高级设置。')
    if provider == 'codex' and command != ['codex']:
        raise ValueError('Codex 沿用现有 app-server 入口，请保留 ["codex"]。')
    seconds = value.get('timeout_seconds', 600)
    if isinstance(seconds, bool) or not isinstance(seconds, int) or not 10 <= seconds <= 1800:
        raise ValueError('处理超时须为 10–1800 秒的整数')
    model = value.get('model', '')
    if not isinstance(model, str) or len(model) > 200:
        raise ValueError('模型名称无效')
    return {'command': command, 'model': model.strip(), 'timeout_seconds': seconds}


def probe(provider, value):
    """Keep the old startup check free of model calls."""
    value = validate(provider, value)
    command = value['command']; executable = codex_executable() if provider == 'codex' else shutil.which(command[0])
    if not executable:
        raise ValueError('找不到执行入口：' + command[0])
    if Path(executable).suffix.lower() in ('.cmd', '.bat', '.ps1'):
        raise ValueError('请选择原生 exe 或 node 与 CLI 脚本；不执行 shell 启动脚本。')
    result = subprocess.run([executable, *command[1:], '--help'], capture_output=True,
        text=True, encoding='utf-8', errors='replace', timeout=30,
        creationflags=0x08000000 if os.name == 'nt' else 0)
    if result.returncode:
        raise ValueError('CLI 启动失败，请检查安装。')
    if provider != 'codex':
        required = (*FLAGS, '--settings', '--setting-sources')
        if provider == 'claudecode': required += ('--disable-slash-commands',)
        missing = [f for f in required if f not in result.stdout]
        if missing:
            raise ValueError('CLI 不支持所需消息接口：' + ', '.join(missing))
    return {'executable': executable, 'cli_available': True, 'model_available': None,
            'isolation_supported': provider != 'codex',
            'status': 'cli_ready', 'message': 'CLI 可用；尚未验证模型响应。'}


def model_catalog(provider, value, server_factory=None):
    """Metadata only: never submit a user prompt or a model turn."""
    value = validate(provider, value)
    probe(provider, value)
    with tempfile.TemporaryDirectory(prefix='twin-models-') as folder:
        if provider == 'codex':
            from codex_server import CodexServer
            server = (server_factory(folder, None) if server_factory else
                      CodexServer(folder, None, {'execution_policy': {'mode': 'readonly'}}))
            try:
                rows, cursor = [], None
                for _ in range(20):
                    data = server.call('model/list', {'limit': 100, **({'cursor': cursor} if cursor else {})}, timeout=12)
                    rows.extend({'id': m['model'], 'name': m.get('displayName') or m['model'],
                        'efforts': [v['reasoningEffort'] for v in m.get('supportedReasoningEfforts', [])]}
                        for m in data['data'] if not m.get('hidden'))
                    cursor = data.get('nextCursor')
                    if not cursor: break
                else: raise ValueError('模型目录分页未完成')
            finally: server.close()
        else:
            rows = cli_model_catalog(provider, value, folder)
    if not rows: raise ValueError('CLI 未返回可用模型，请检查登录或升级 CLI；未发送测试问题。')
    return {'models': rows, 'source': 'CLI 模型目录', 'inference_called': False,
            'message': '已读取模型目录；未调用模型生成内容。'}


def cli_model_catalog(provider, value, folder):
    from cli_message_processor import ProcessJob
    extra, overrides = isolated_cli_options(provider)
    command = [*value['command'], '--print', '--input-format', 'stream-json',
        '--output-format', 'stream-json', '--verbose', '--tools', '', '--strict-mcp-config',
        '--mcp-config', '{"mcpServers":{}}', '--no-session-persistence', *extra]
    proc = subprocess.Popen(command, cwd=folder, env={**os.environ, **overrides},
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        text=True, encoding='utf-8', errors='replace',
        creationflags=0x08000000 if os.name == 'nt' else 0)
    job = None
    try:
        job = ProcessJob(proc)
        inbox = queue.Queue()
        def read():
            for line in proc.stdout:
                if len(line) < 2_000_000:
                    try: inbox.put(json.loads(line))
                    except ValueError: pass
            inbox.put(None)
        reader = threading.Thread(target=read, daemon=True); reader.start()
        ident = uuid.uuid4().hex
        proc.stdin.write(json.dumps({'type': 'control_request', 'request_id': ident,
            'request': {'subtype': 'initialize'}}) + '\n'); proc.stdin.flush()
        deadline = time.monotonic() + 35
        while time.monotonic() < deadline:
            event = inbox.get(timeout=max(.1, deadline-time.monotonic()))
            if event is None: raise ValueError('CLI 在返回模型目录前退出；未发起推理。')
            response = event.get('response', {})
            if event.get('type') != 'control_response' or response.get('request_id') != ident: continue
            if response.get('subtype') != 'success': raise ValueError('CLI 模型目录读取失败，请核对登录及版本。')
            # Initialize may include account tokens. Only return allowlisted model fields.
            return [{'id': m.get('id') or m.get('value'), 'name': m.get('name') or m.get('displayName') or m.get('id') or m.get('value')}
                for m in response.get('response', {}).get('models', []) if m.get('id') or m.get('value')]
        raise TimeoutError('CLI 模型目录读取超时')
    finally:
        if job: job.close()
        if proc.poll() is None: proc.kill()
        proc.wait(timeout=5)
        for stream in (proc.stdin, proc.stdout):
            if stream: stream.close()


def connect(provider, value, timeout=45, server_factory=None, effort=None):
    """Only an in-memory echo tool; no DWS or business write capability."""
    result = {'provider': provider, 'cli_available': False, 'model_available': False,
              'tool_roundtrip': False, 'business_tools_exposed': False, 'status': 'unavailable'}
    server = None; stage = 'cli_probe'
    isolated_cfg = {'execution_policy': {'mode': 'readonly', 'local_read_scope': 'project'}}
    try:
        value = validate(provider, value)
        result.update(probe(provider, value)); result['model_available'] = False
        marker = secrets.token_hex(12); calls = []
        def echo(params):
            if params.get('requestMethod') or params.get('tool') != 'connector_probe':
                raise ValueError('连接测试仅允许隔离回声工具')
            calls.append(1)
            return {'marker': marker}
        with tempfile.TemporaryDirectory(prefix='twin-connection-') as folder:
            try:
                stage = 'host_start'
                if server_factory:
                    server = server_factory(folder, echo)
                elif provider == 'codex':
                    from codex_server import CodexServer
                    server = CodexServer(folder, echo, isolated_cfg)
                else:
                    from cli_message_processor import CliMessageProcessor
                    server = CliMessageProcessor(folder, echo, provider,
                        {**value, 'timeout_seconds': max(10, min(timeout, 60))}, check=False)
                options = {'cwd': folder, 'ephemeral': True,
                    'developerInstructions': '仅做隔离连接检查。调用一次 connector_probe，再原样输出 marker。不要做其他操作。',
                    'dynamicTools': [{'name': 'connector_probe', 'description': '无副作用的内存回声工具。',
                        'inputSchema': {'type': 'object', 'properties': {}, 'additionalProperties': False}}]}
                if provider == 'codex':
                    from codex_settings import thread_options
                    options.update(thread_options(isolated_cfg))
                    result['isolation_supported'] = getattr(server, 'isolation_status', {}).get('verified') is True
                    import codex_settings
                    stage = 'model_catalog'
                    effort = effort or codex_settings.DEFAULT_EFFORT
                    options['model'] = codex_settings.select_model(server,value['model'],effort)
                    options['config']['model_reasoning_effort'] = effort
                    result['model_selection'] = value['model'] or codex_settings.DEFAULT_MODEL
                stage = 'thread_start'
                started = server.call('thread/start', options, timeout=20)
                tid = started['thread']['id']
                result['model']=started.get('model') or options.get('model') or value.get('model') or ''
                inbox = server.subscribe(tid)
                stage = 'model_response'
                turn = {'threadId': tid, 'input': [{'type': 'text',
                    'text': '请调用 connector_probe 一次，随后仅输出返回的 marker。'}]}
                if provider == 'codex':
                    from codex_settings import turn_options
                    turn.update(turn_options(isolated_cfg),model=options['model'],effort=effort)
                server.call('turn/start', turn, timeout=20)
                deadline = time.monotonic() + max(10, min(timeout, 60))
                text, completed = [], False
                while time.monotonic() < deadline:
                    event = inbox.get(timeout=max(.1, deadline - time.monotonic()))
                    params = event.get('params', {}); item = params.get('item', {})
                    if item.get('type') == 'agentMessage' and isinstance(item.get('text'), str):
                        text.append(item['text'])
                    if event.get('method') == 'turn/completed':
                        completed = params.get('turn', {}).get('status') == 'completed'
                        error = params.get('turn', {}).get('error') or {}
                        if error.get('diagnostics'): result['diagnostics'] = error['diagnostics']
                        message = str(error.get('message', '')).lower()
                        if 'model' in message and any(term in message for term in ('not supported', 'unsupported', 'does not exist', 'invalid model')):
                            result['diagnostics'] = {'error_category': 'model_unavailable'}
                        break
                    if event.get('method') == 'connection/closed': break
                result['model_available'] = bool(text or calls)
                result['tool_roundtrip'] = bool(completed and calls and marker in '\n'.join(text))
                result['status'] = 'connected' if result['tool_roundtrip'] else 'model_unverified'
                result['message'] = ('模型已响应，工具连接正常。' if result['tool_roundtrip'] else
                    'CLI 可用，但模型或工具验证未完成。请检查该软件的登录、模型和网络后重试。')
                category = result.get('diagnostics', {}).get('error_category')
                if not result['tool_roundtrip'] and category:
                    result.update(failure_category=category, message=FAILURE_MESSAGES.get(category, FAILURE_MESSAGES['provider_error']))
            finally:
                prior_stage = stage
                stage = 'host_close'
                if server: server.close()
                stage = prior_stage
            stage = 'temporary_cleanup'
    except (queue.Empty, TimeoutError, subprocess.TimeoutExpired):
        result.update(status='timeout', message='连接检查超时。请检查软件登录和网络后重试。', failed_stage=stage)
    except Exception as exc:
        result.update(status='failed', message=('CLI 已找到，模型连接未通过。请检查登录、模型和网络。'
            if result.get('cli_available') else str(exc)[:300]), error_type=type(exc).__name__,
            failed_stage=stage, error_code=getattr(exc, 'winerror', None) or getattr(exc, 'errno', None))
    result['checked_at'] = time.time()
    return result


def validate_catalog(rows, message_model, policy):
    from codex_settings import select_model
    from types import SimpleNamespace
    data = [dict(model=r['id'], supportedReasoningEfforts=[{'reasoningEffort':e} for e in r['efforts']]) for r in rows]
    catalog = SimpleNamespace(call=lambda *args,**kwargs: {'data':data})
    supported = {r['id']:r['efforts'] for r in rows}
    def check(model, effort):
        actual = select_model(catalog, model, effort)
        if effort not in supported.get(actual, []):
            raise ValueError(f'模型目录中没有 {model} / {effort}，请重新选择')
    check(message_model, policy['reasoning_effort'])
    for model in policy['task_models']:
        for effort in policy['task_efforts']:
            check(model, effort)


class Settings:
    def __init__(self, config=None, runtime=None):
        self.config = Path(config or Path(__file__).with_name('config.json'))
        self.runtime = Path(runtime or self.config.parent / 'runtime')
    def read(self):
        raw = self.config.read_bytes()
        return json.loads(raw.decode('utf-8-sig')), hashlib.sha256(raw).hexdigest()
    def snapshot(self):
        from codex_settings import model_policy, EFFORTS
        cfg, version = self.read()
        return {'version': version, 'selected': selected(cfg),
                **model_policy(cfg), 'effort_choices': EFFORTS,
                'profiles': {p: profile(cfg, p) for p in LABELS},
                'discovery': {p: discover(p) for p in LABELS}}
    def save(self, request):
        provider = request['selected']; value = validate(provider, request['profile'])
        catalog = None
        if provider == 'codex' and 'task_models' in request:
            if request.get('version') != self.read()[1]:
                raise ValueError('配置已更新，请重新打开连接设置。')
            catalog = model_catalog(provider,value)['models']
        self.runtime.mkdir(parents=True, exist_ok=True)
        lock = self.runtime / 'allowlist-settings.lock'
        try: fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError: raise ValueError('另一个窗口正在保存，请稍后重试。')
        try:
            os.close(fd); cfg, version = self.read()
            if request.get('version') != version: raise ValueError('配置已更新，请重新打开连接设置。')
            backup = self.runtime / 'connector-config-backups' / str(uuid.uuid4())
            backup.parent.mkdir(parents=True, exist_ok=True); backup.write_bytes(self.config.read_bytes())
            if provider=='codex':
                from codex_settings import DEFAULT_MODEL
                cfg['model']=value['model'] or DEFAULT_MODEL
                if 'task_model' in request:
                    task = request['task_model']
                    if not isinstance(task, str) or len(task)>200 or not task.strip():
                        raise ValueError('请选择独立任务初始模型')
                    cfg['task_model']=task.strip()
                from codex_settings import model_policy
                for key in ('reasoning_effort','task_reasoning_effort','task_models','task_efforts'):
                    if key in request:
                        cfg[key] = request[key]
                policy = model_policy(cfg)
                if catalog is not None:
                    validate_catalog(catalog,cfg['model'],policy)
                    cfg.update(policy)
                value['model'] = cfg['model']
            cfg['message_connector'] = provider
            cfg.setdefault('message_connectors', {})[provider] = value
            temporary = self.config.with_suffix('.' + uuid.uuid4().hex + '.tmp')
            try:
                temporary.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
                if self.read()[1] != version: raise ValueError('配置已更新，请重新打开连接设置。')
                os.replace(temporary, self.config)
            finally: temporary.unlink(missing_ok=True)
        finally: lock.unlink(missing_ok=True)
        return {**self.snapshot(), 'restart_required': True, 'message': '已保存；重新启动监听后使用此连接。'}


def main():
    try:
        request = json.loads(sys.stdin.read(65536)); settings = Settings()
        action = request.get('action', 'snapshot')
        if action == 'snapshot': result = settings.snapshot()
        elif action == 'models': result = model_catalog(request['selected'], request['profile'])
        elif action == 'probe': result = probe(request['selected'], request['profile'])
        elif action == 'connect': result = connect(request['selected'], request['profile'], effort=request.get('reasoning_effort'))
        elif action == 'save': result = settings.save(request)
        else: raise ValueError('未知设置操作')
        print(json.dumps({'ok': True, **result}, ensure_ascii=True))
        return 0
    except Exception as exc:
        print(json.dumps({'ok': False, 'message': str(exc)[:500]}, ensure_ascii=True))
        return 1


if __name__ == '__main__': raise SystemExit(main())
