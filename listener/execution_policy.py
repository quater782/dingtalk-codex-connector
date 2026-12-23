"""Workbench execution modes; persisted owner settings and live mutation fences.

Absent settings preserve the existing fine-grained authorization model. An
explicit mode never grants a tool, path, account, document or business permission.
"""
from __future__ import annotations

from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import sys
import time
import uuid

MODES = {'readonly': '只读', 'approve_writes': '写入需批准', 'legacy': 'config.toml 自定义'}
READ_SCOPES = {'project', 'all_local'}
CONFIG = Path(__file__).with_name('config.json')


def owner_source(cfg, source, scope):
    ident = cfg.get('self_open_id')
    kind = source.get('type')
    channel = source.get('channel')
    cid = source.get('conversation_id')
    direct = (kind == 'user_im_message_receive_o2o' and channel in (None, 'direct')
              and scope == 'direct:' + str(ident)
              and (not cfg.get('self_test_conversation_id') or cid == cfg['self_test_conversation_id']))
    mention = (kind == 'user_im_message_receive_at' and channel in (None, 'mention')
               and scope == 'group:' + str(cid))
    return bool(ident and source.get('sender_open_dingtalk_id') == ident
                and cid and source.get('message_id') and (direct or mention)
                and not source.get('context_only')
                and source.get('messageAiSendFlag') != 'DWS'
                and source.get('message_ai_send_flag') != 'DWS')


def owner_request(session, *, pending=False):
    """Use the current inbox envelope, never quoted text, a name or tool args."""
    rows = getattr(session, 'batch', [])
    fed = getattr(session, 'fed', 0)
    rows = rows[:fed] if fed and not pending else rows
    if not rows:
        return False
    try:
        source = json.loads(rows[-1]['payload'])
        action = getattr(session, 'proactive_request', None)
        if action:
            # Only a persisted task return can carry a verified original @
            # anchor into another chat. Ordinary proactive messages never can.
            bound_return=action.get('task_return') and action.get('source_thread_id')
            if not bound_return and session.key != 'direct:' + str(session.cfg.get('self_open_id')):
                return False
            from proactive import validate_grant
            validate_grant(session.store, rows[-1], {'owner_action_id': action['id']})
    except (KeyError, ValueError, TypeError):
        return False
    return owner_source(session.cfg, source, session.key)


def for_session(session):
    owner = owner_request(session)
    cfg = {**session.cfg, '_owner_request_authorized': owner,
           '_request_requires_approval': not owner, '_native_owner_scope': owner}
    if owner:
        cfg.update(markdown_write_authorized=True, document_write_authorized=True,
                   attachment_send_authorized=True, desktop_session_permission_mode='full_access',
                   execution_policy={'mode':'legacy','local_read_scope':'all_local'})
        if cfg.get('owner_session_tasks_enabled', cfg.get('owner_skill_name')=='personal-twin'):
            cfg.update(codex_tasks_authorized=True, codex_task_create_authorized=True,
                       codex_task_send_authorized=True)
        cfg.pop('_execution_policy_config_path', None)
    return cfg


def request_instructions(session):
    from codex_settings import model_instructions
    if owner_request(session,pending=True):
        owner_access = ('本人私窗和真实 @自己均为管理员＋穿透模式，已保存完全访问权限，后续新 Session 默认复用，无须重复权限关键词或确认。'
                        '不要把本人要求最高权限或不再审批解释成暂停、取消或重建原任务；工具参数错误先自行修正并继续。'
                        + model_instructions(session.cfg) +
                        '先判断发言是同步、简单问答还是可执行任务。仅同步或安排同事时不派单，群内仅同步时静默。'
                        '独立任务先看原派发记录，主动用 codex_projects、codex_tasks 查找匹配项目与已有 Session，'
                        '用 codex_task_read 核对目标和近期进展。本人指定或同一任务优先 codex_task_send 续办原主 Session；'
                        '不同任务或明确要求新建时用 codex_task_create。不能只凭标题相似派发；正在执行或结果未知先核对，禁止重复提交。'
                        '用 codex_task_wait 或 codex_task_read 跟进并在原聊天回传可核实结果。'
                        '源聊天负责定位项目、派发和回传。属于项目的工作必须先通过 codex_task_create 或在已有项目主 Session 续办。'
                        '项目列表缺本机项目时，以已知目标绝对路径和同一 request_id 登记等待；目标仍不明确时回复具体阻塞。'
                        '桌面项目、标题、权限及状态未核实前，禁止在源聊天或子 Agent 运行项目命令、修改文件或用 projectless 代做。'
                        '有派发记录时沿用原 ID。等待超时只回读原轮，有持久回传安排即可结束此次等待。')
        return ('\n本轮真实发送人是 DWS 当前登录本人。' + owner_access + '本人提出的文档新建、编辑、更新和附件发送已获授权，'
                '直接调用工具执行；不要重复索要许可、弹窗、钉钉审批编号或改走文本附件审批。'
                '此规则优先于旧 Skill 中的逐次文档审批说明。写完回读并交付；冲突或发送结果未知时先核对。\n')
    return ('\n本轮由其他人发起。文档新建、编辑和附件发送须经数字分身桌面弹窗逐次批准；'
            '历史文档授权和钉钉文字/编号回复不能代替此次弹窗。\n')


def validate(value):
    if not isinstance(value, dict) or value.get('mode') not in MODES:
        raise ValueError('执行方案须为 readonly、approve_writes 或 legacy（config.toml 自定义）')
    scope = value.get('local_read_scope', 'all_local')
    if scope not in READ_SCOPES:
        raise ValueError('本地读取范围无效')
    return {'mode': value['mode'], 'local_read_scope': scope}


def bind(cfg, path):
    """Bind only a host-supplied path; never accept this path from model args."""
    cfg['_execution_policy_config_path'] = str(Path(path).resolve())
    return cfg


def effective(cfg=None):
    cfg = cfg or {}
    path = cfg.get('_execution_policy_config_path')
    if path:
        try:
            source = json.loads(Path(path).read_text(encoding='utf-8-sig'))
        except (OSError, ValueError) as exc:
            raise ValueError('无法核对最新执行方案，暂停写入；请检查工作台配置。') from exc
    else:
        source = cfg
    value = source.get('execution_policy')
    if value is None:
        return {'mode': 'legacy', 'local_read_scope': 'project'}
    return validate(value)


def all_local(cfg=None):
    return effective(cfg)['local_read_scope'] == 'all_local'


def instructions(cfg=None):
    mode=effective(cfg)['mode']
    if mode=='legacy':
        return ('\n当前使用 listener/codex-config.toml 自定义执行配置。原生本机操作以宿主实际沙箱和审批设置为准，'
                '不要把历史“固定只读、必须桌面批准”的说明当成当前设置。受控业务写入仍按工具审批；'
                '已启用钉钉审批时，系统会向本人指定私聊发送操作预览和一次性编号，只有该编号的有效回复可批准。'
                '正常聊天中的泛泛同意不等于批准任意待执行操作。\n')
    writes=('当前为只读：禁止修改文件、文档、数据库或其他业务系统。'
            if mode=='readonly' else '当前为写入需批准：文件、文档、程序维护和通用命令每次都须工作台对具体操作批准，不能复用旧批准。')
    return ('\n当前执行方案优先于上述旧权限说明。'+writes+
            '原生 shell、插件、外部 MCP 和原生子 Agent 已隔离，文件补丁受沙箱和审批门禁约束；技能方法通过 local_skills 发现/读取，'
            '依赖已有受控查询工具才能执行查询，任意脚本通过 run_local_command 逐次批准。'
            '其他任务仅可查询，codex_task_send 带外委派未启用。普通会话回复和已授权咨询仍使用工作台绑定工具。\n')


ISOLATION_FLAGS = ('verified', 'native_shell_disabled', 'settings_isolated',
                   'hooks_disabled', 'plugins_disabled', 'external_mcp_disabled')


def isolation_verified(status):
    return isinstance(status, dict) and all(status.get(key) is True for key in ISOLATION_FLAGS)


def mark_engine_started(cfg, runtime, isolation=None):
    mode=effective(cfg)['mode']
    if not isinstance(isolation,dict):isolation={}
    if mode!='legacy' and not isolation_verified(isolation):
        raise ValueError('当前连接器尚未确认原生命令、插件、Hook 和外部 MCP 隔离，不能启用执行方案。')
    cfg['_execution_engine_mode']=mode
    cfg['_execution_engine_isolation_verified']=mode!='legacy' and isolation_verified(isolation)
    path=Path(runtime)/'execution-engine-policy.json'
    path.parent.mkdir(parents=True,exist_ok=True)
    temp=path.with_suffix('.'+uuid.uuid4().hex+'.tmp')
    try:
        temp.write_text(json.dumps({'mode':mode,'isolation_verified':cfg['_execution_engine_isolation_verified'],
            'native_shell_disabled':bool((isolation or {}).get('native_shell_disabled')),
            'isolation':isolation or {},'activated_at':time.time()}),encoding='utf-8')
        os.replace(temp,path)
    finally:temp.unlink(missing_ok=True)


def ensure_runtime_ready(cfg):
    if cfg.get('_execution_engine_mode')=='legacy' and effective(cfg)['mode']!='legacy':
        from reply_control import RepliesPaused
        raise RepliesPaused('新执行方案已保存；旧原生命令入口仍需关闭，请停止监听并重新启动后恢复 AI。')


def ensure_mutation_allowed(cfg, action='修改'):
    if effective(cfg)['mode'] == 'readonly' and not cfg.get('_owner_request_authorized'):
        raise ValueError('当前执行方案为只读，未执行：' + action)


def _fingerprint(action, args):
    return hashlib.sha256(json.dumps([action, args], sort_keys=True, ensure_ascii=False).encode()).hexdigest()


@dataclass(frozen=True)
class _Approval:
    action: str
    fingerprint: str
    expires: float


def approved_config(cfg, action, args):
    """Called only after an exact desktop approval; never exposed as a tool."""
    ensure_mutation_allowed(cfg, action)
    return {**cfg, '_execution_approval': _Approval(action, _fingerprint(action, args), time.monotonic() + 300)}


def require_approved(cfg, action, args):
    ensure_mutation_allowed(cfg, action)
    if cfg.get('_owner_request_authorized'):
        return
    if not cfg.get('_request_requires_approval') and effective(cfg)['mode'] != 'approve_writes':
        return
    approval = cfg.get('_execution_approval')
    if (not isinstance(approval, _Approval) or approval.action != action
            or approval.fingerprint != _fingerprint(action, args) or approval.expires < time.monotonic()):
        raise ValueError('此操作需要工作台对具体内容的一次批准，不能沿用其他操作或文档的批准。')


def guard(cfg, action, args, existing=None):
    """Compose the live policy fence with existing input/pause/ownership gates."""
    @contextmanager
    def guarded():
        with existing() if existing else nullcontext():
            require_approved(cfg, action, args)
            yield
    return guarded


def approval_priority(params, changes=None):
    """Explain impact separately from urgency; do not infer a deadline from risk."""
    method = params.get('requestMethod', '')
    changed = (changes or {}).get('changes', [])
    paths = ' '.join(str(item.get('path', '')) for item in changed).lower()
    command = str(params.get('command') or '').lower()
    destructive = any(term in command for term in ('remove-item', 'delete ', 'drop ', 'truncate ', 'rm ', 'rmdir', 'format ', 'git reset', 'git clean'))
    external = 'https://' in paths or 'http://' in paths
    if destructive:
        importance, reason = 'high', '命令包含删除、清空或重置动作，需核对影响范围与恢复方式。'
    elif params.get('operation')=='run_local_command':
        importance, reason = 'high', '通用命令可能修改文件或外部系统；须核对完整参数、目标和影响说明。'
    elif method == 'item/permissions/requestApproval':
        importance, reason = 'high', '请求扩展执行权限，可能影响当前操作以外的资源。'
    elif external:
        importance, reason = 'high', '修改钉钉等外部共享内容，会影响其他协作成员。'
    elif len(changed) > 3 or any(part in paths for part in ('listener', 'skill.md', 'config.')):
        importance, reason = 'high', '涉及多个文件或分身程序、技能及配置，影响后续行为。'
    elif method == 'item/tool/requestUserInput':
        importance, reason = 'normal', '需要本人补充信息；当前没有已证明的高影响动作。'
    else:
        importance, reason = 'normal', '范围为本次具体操作，尚无证据表明影响扩大。'
    return {'importance': importance, 'importance_reason': reason,
            'urgency': 'normal', 'urgency_reason': '没有经核实的截止时间；按普通紧急程度处理。'}


class Settings:
    def __init__(self, config=None, runtime=None):
        self.config = Path(config or CONFIG)
        self.runtime = Path(runtime or self.config.parent/'runtime')

    def read(self):
        raw = self.config.read_bytes()
        return json.loads(raw.decode('utf-8-sig')), hashlib.sha256(raw).hexdigest()

    def snapshot(self):
        cfg, version = self.read()
        current = effective(cfg)
        return {'version': version, **current, 'configured': current['mode'] != 'legacy',
                'choices': [{'mode': mode, 'label': label} for mode, label in MODES.items()],
                'fine_grained_permissions_preserved': True,
                'message': '执行方案约束文件和业务系统操作；普通回复和已授权咨询仍由原有会话及暂停规则控制；其他任务仅可读取。'}

    def save(self, request):
        policy = validate(request)
        self.runtime.mkdir(parents=True, exist_ok=True)
        lock = self.runtime/'allowlist-settings.lock'
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError as exc:
            raise ValueError('另一个窗口正在保存配置，请稍后重试。') from exc
        try:
            os.close(fd)
            cfg, version = self.read()
            if request.get('version') != version:
                raise ValueError('配置已更新，请重新打开执行方案设置。')
            try:
                active=json.loads((self.runtime/'execution-engine-policy.json').read_text(encoding='utf-8'))
            except (OSError,ValueError):active={}
            needs_pause=not (active.get('isolation_verified') is True and isolation_verified(active.get('isolation')))
            if needs_pause:
                from reply_control import ReplyControl
                ReplyControl(self.runtime).set_paused(True)
            backup = self.runtime/'execution-policy-backups'/(uuid.uuid4().hex+'.json')
            backup.parent.mkdir(parents=True, exist_ok=True)
            backup.write_bytes(self.config.read_bytes())
            cfg['execution_policy'] = policy
            temp = self.config.with_suffix('.'+uuid.uuid4().hex+'.tmp')
            try:
                temp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2)+'\n', encoding='utf-8')
                if self.read()[1] != version:
                    raise ValueError('配置已更新，请重新打开执行方案设置。')
                os.replace(temp, self.config)
            finally:
                temp.unlink(missing_ok=True)
        finally:
            lock.unlink(missing_ok=True)
        return {**self.snapshot(), 'restart_required': True, 'live_write_gate': True,
                'live_write_gate_scope':'registered_tools_and_approval_requests','native_capabilities_require_restart':True,
                'paused_for_restart':needs_pause,
                'message': '已保存，并已暂停旧执行器。请停止监听并再次启动，再恢复 AI；已经开始的操作不能撤销。' if needs_pause else '已保存。只读限制实时阻止后续受控写入；工具增减在停止监听并再次启动后同步。'}


def main():
    try:
        request = json.loads(sys.stdin.read(65536))
        settings = Settings()
        action = request.get('action', 'snapshot')
        result = settings.snapshot() if action == 'snapshot' else settings.save(request) if action == 'save' else None
        if result is None:
            raise ValueError('未知执行方案操作')
        print(json.dumps({'ok': True, **result}, ensure_ascii=False))
    except Exception as exc:
        print(json.dumps({'ok': False, 'message': str(exc)}, ensure_ascii=False))
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
