"""Load one editable listener config; never alter the user's global config."""
import json
import re
import threading
import time
import tomllib
from pathlib import Path
import execution_policy

CONFIG = Path(__file__).with_name('codex-config.toml')
DEFAULT_MODEL = 'gpt-6.3-astra'
DEFAULT_EFFORT = 'medium'
STANDARD_TIER = 'default'
EFFORTS = ('minimal', 'low', 'medium', 'high', 'xhigh', 'max', 'ultra', 'persistent')


def model_policy(cfg):
    task = cfg.get('task_model') or DEFAULT_MODEL
    floor = cfg.get('task_reasoning_effort') or DEFAULT_EFFORT
    message = cfg.get('reasoning_effort') or DEFAULT_EFFORT
    if floor not in EFFORTS or message not in EFFORTS:
        raise ValueError('请选择有效的推理强度')
    models = cfg.get('task_models', [task])
    levels = cfg.get('task_efforts', [e for e in EFFORTS[EFFORTS.index(floor):] if e in (floor,'high','xhigh')])
    if (not isinstance(models,list) or task not in models or
            any(not isinstance(m,str) or not re.fullmatch(r'[a-zA-Z0-9._:/-]{1,100}',m) for m in models)):
        raise ValueError('可选模型须包含新 Session 默认模型，请检查模型名称')
    if not isinstance(levels,list) or floor not in levels or any(e not in EFFORTS[EFFORTS.index(floor):] for e in levels):
        raise ValueError('可选强度须包含默认强度，且不能低于默认强度')
    return dict(reasoning_effort=message, task_model=task, task_reasoning_effort=floor,
                task_models=list(dict.fromkeys(models)), task_efforts=[e for e in EFFORTS if e in levels])


def model_instructions(cfg):
    p = model_policy(cfg)
    return (f"消息处理使用 {configured_selection(cfg)} / {p['reasoning_effort']}。"
            f"新 Session 默认 {p['task_model']}，默认及最低强度 {p['task_reasoning_effort']}。"
            f"可选模型：{'、'.join(p['task_models'])}。可选强度：{'、'.join(p['task_efforts'])}。"
            "默认省略两个参数。仅在本人明确指定时选用其他模型，复杂任务可在范围内提高推理强度，超范围说明限制，不擅自替换或降级。")


def check_task_choice(cfg, model, effort):
    policy = model_policy(cfg)
    if model is not None and model not in policy['task_models']:
        raise ValueError('模型超出可选范围：' + '、'.join(policy['task_models']))
    if effort is not None and effort not in policy['task_efforts']:
        raise ValueError('推理强度超出可选范围：' + '、'.join(policy['task_efforts']))


_catalog_lock = threading.Lock()


def select_model(server, selection=None, effort=DEFAULT_EFFORT):
    """Resolve a family at a turn boundary. A concrete user selection is pinned."""
    selection = selection or DEFAULT_MODEL
    if selection not in ('latest-astra', 'latest-sol'):
        return selection
    with _catalog_lock:
        cache = vars(server).get('_family_catalog')
        if not cache or time.monotonic() >= cache[0]:
            models, cursor = [], None
            for page in range(20):
                params = {'limit': 100}
                if cursor:
                    params['cursor'] = cursor
                response = server.call('model/list', params, timeout=12)
                models.extend(response['data'])
                cursor = response.get('nextCursor')
                if not cursor:
                    break
            else:
                raise ValueError('模型目录分页未完成')
            server._family_catalog = cache = (time.monotonic() + 900, models)
    family = selection.split('-')[1]
    pattern = re.compile(r'gpt-(\d+(?:\.\d+)*)-' + family)
    candidates = {}
    for entry in cache[1]:
        model = entry.get('model', '')
        if pattern.fullmatch(model) and not entry.get('hidden'):
            candidates[model] = entry
    if not candidates:
        raise ValueError('原生目录没有可用的正式模型：' + family)
    model = max(candidates, key=lambda m: tuple(map(int, pattern.fullmatch(m)[1].split('.'))))
    upgrade = candidates[model].get('upgrade')
    if isinstance(upgrade, dict):
        upgrade = upgrade.get('model') or upgrade.get('id')
    if upgrade and pattern.fullmatch(upgrade) and upgrade not in candidates:
        raise ValueError('目录建议升级的模型尚不可用：' + upgrade)
    supported = candidates[model].get('supportedReasoningEfforts', [])
    if effort not in [v['reasoningEffort'] for v in supported]:
        raise ValueError(f'{model} 未提供推理强度 {effort}')
    return model


def configured_selection(cfg):
    return cfg.get('model') or DEFAULT_MODEL


def load(path=CONFIG):
    target=Path(path)
    data=tomllib.loads(target.read_text(encoding='utf-8-sig')) if target.exists() else {'approval_policy':'on-request','approvals_reviewer':'user','sandbox_mode':'workspace-write','sandbox_workspace_write':{'network_access':True},'features':{'apps':False,'plugins':False,'hooks':False},'notify':[]}
    if data.get('approvals_reviewer') not in ('user','auto_review'):
        raise ValueError('approvals_reviewer 须为 user 或 auto_review')
    if data.get('approval_policy') not in ('on-request','untrusted','never','on-failure'):
        raise ValueError('不支持的 approval_policy')
    if data.get('sandbox_mode') not in ('read-only','workspace-write','danger-full-access'):
        raise ValueError('不支持的 sandbox_mode')
    return data

def flatten(data,prefix=''):
    for name,value in data.items():
        key=prefix+name
        if isinstance(value,dict):yield from flatten(value,key+'.')
        else:yield key,value

def toml_value(value):
    if isinstance(value,dict):return '{'+', '.join(json.dumps(k)+' = '+toml_value(v) for k,v in value.items())+'}'
    if isinstance(value,list):return '['+', '.join(toml_value(v) for v in value)+']'
    return json.dumps(value,ensure_ascii=False)

def command_overrides(config):
    return [arg for key,value in flatten(config) for arg in ('-c',key+'='+toml_value(value))]

def thread_options(cfg=None):
    settings=runtime_config(cfg)
    return {'sandbox':settings['sandbox_mode'],'approvalPolicy':settings['approval_policy'],
            'approvalsReviewer':settings['approvals_reviewer'],'config':dict(flatten(settings))}


def runtime_config(cfg=None):
    settings=load()
    settings['service_tier']=STANDARD_TIER
    settings.setdefault('features',{}).update(fast_mode=False,ultrafast_mode=False)
    mode=execution_policy.effective(cfg)['mode']
    if (cfg or {}).get('_native_owner_scope') is True:
        mode='legacy'
        settings.update(sandbox_mode='danger-full-access',approval_policy='never',approvals_reviewer='user')
    if (cfg or {}).get('_native_owner_scope') is False:
        settings.update(sandbox_mode='read-only',approval_policy='on-request',approvals_reviewer='user')
    if mode!='legacy' or (cfg or {}).get('_public_information_context'):
        settings.update(sandbox_mode='read-only',approval_policy='on-request',approvals_reviewer='user')
        settings.setdefault('features',{}).update(shell_tool=False,unified_exec=False,
            apply_patch_freeform=False,apps=False,plugins=False,hooks=False,
            browser_use=False,computer_use=False,js_repl=False,multi_agent=False)
        settings['notify']=[]
    if (cfg or {}).get('_public_information_context'):
        roots=[Path.home()/'.codex/skills',Path.home()/'.agents/skills',Path(__file__).resolve().parent.parent/'skills']
        paths={p.resolve() for root in roots if root.is_dir() for p in root.glob('*/SKILL.md')}
        if (cfg or {}).get('owner_skill_path'):paths.add(Path(cfg['owner_skill_path']).resolve())
        settings['skills']={'config':[{'path':str(p),'enabled':False} for p in sorted(paths)]}
    if mode=='readonly':settings['approval_policy']='never'
    elif (cfg or {}).get('native_approval_via_dws',True):settings['approvals_reviewer']='user'
    return settings


def turn_options(cfg=None):
    """Turn and thread must use the same owner-selected configuration."""
    settings=runtime_config(cfg)
    mode=settings['sandbox_mode']
    policy={'type':'readOnly','networkAccess':False}
    if mode=='danger-full-access':policy={'type':'dangerFullAccess'}
    elif mode=='workspace-write':
        opts=settings.get('sandbox_workspace_write',{})
        policy={'type':'workspaceWrite','writableRoots':opts.get('writable_roots',[]),
                'networkAccess':opts.get('network_access',False),
                'excludeTmpdirEnvVar':opts.get('exclude_tmpdir_env_var',False),
                'excludeSlashTmp':opts.get('exclude_slash_tmp',False)}
    return {'sandboxPolicy':policy,'approvalPolicy':settings['approval_policy']}
