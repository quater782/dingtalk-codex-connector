"""Prepare project defaults before desktop creation; never claim per-thread overrides."""
import hashlib
import json
import os
from pathlib import Path
import stat
import tomllib
import uuid

import codex_settings

TEMPLATE=Path(__file__).with_name('desktop-session-config.toml')
if not TEMPLATE.exists():TEMPLATE=Path(__file__).with_name('desktop-session-config.example.toml')
KEYS={'approval_policy','approvals_reviewer','sandbox_mode','sandbox_workspace_write','default_permissions','permissions'}


def selected(cfg,args):
    # The saved owner setting is authoritative; generated tool arguments must
    # not silently downgrade it. A person can still change the saved setting.
    mode='full_access' if cfg.get('desktop_session_permission_mode')=='full_access' else args.get('permission_mode',cfg.get('desktop_session_permission_mode','custom'))
    if mode not in ('custom','full_access'):raise ValueError('permission_mode 须为 custom 或 full_access')
    return mode


def values(mode,template=TEMPLATE):
    custom=tomllib.loads(Path(template).read_text(encoding='utf-8-sig'))
    if set(custom)-KEYS:raise ValueError('桌面会话模板只配置权限，不接受账号、插件或其他设置')
    if mode=='full_access':
        return {'sandbox_mode':'danger-full-access','approval_policy':'never','approvals_reviewer':'user'}
    if mode!='custom':raise ValueError('未知桌面会话权限模式')
    if custom.get('approval_policy') not in ('on-request','never') or custom.get('approvals_reviewer') not in ('user','auto_review'):
        raise ValueError('桌面会话模板的审批设置无效')
    if 'default_permissions' in custom:
        if 'sandbox_mode' in custom or 'sandbox_workspace_write' in custom:raise ValueError('命名权限配置不能同时配置旧沙箱字段')
        name=custom['default_permissions']
        if name not in (':workspace',':read-only',':danger-full-access') and name not in custom.get('permissions',{}):
            raise ValueError('模板缺少 default_permissions 对应的自定义权限定义')
    elif custom.get('sandbox_mode') not in ('read-only','workspace-write','danger-full-access'):
        raise ValueError('桌面会话模板的沙箱设置无效')
    return custom


def explicit_full_access(session,args):
    """Honor the owner's saved full-access choice without repeated wording gates."""
    import codex_workspaces
    codex_workspaces.owner(session)


def serialize(data):
    lines=[]
    def table(value,path=()):
        if path:lines.extend(['','['+'.'.join(json.dumps(part,ensure_ascii=False) for part in path)+']'])
        for key,item in value.items():
            if not isinstance(item,dict):lines.append(json.dumps(key,ensure_ascii=False)+' = '+codex_settings.toml_value(item))
        for key,item in value.items():
            if isinstance(item,dict):table(item,path+(key,))
    table(data)
    return '\n'.join(lines).lstrip()+'\n'


def prepare(project,mode,folder,guard,template=TEMPLATE):
    root=Path(project.get('path',''))
    if project.get('hostId')!='local' or not root.is_absolute() or not root.is_dir():
        raise ValueError('权限配置需要桌面已核实的本机项目目录')
    directory=root/'.codex';target=directory/'config.toml'
    for path in [target,directory,root,*root.parents]:
        if path.exists() or path.is_symlink():
            info=path.lstat()
            if path.is_symlink() or getattr(info,'st_file_attributes',0)&getattr(stat,'FILE_ATTRIBUTE_REPARSE_POINT',0x400):
                raise ValueError('权限配置路径不能经过符号链接或目录联接')
    if target.exists() and (not target.is_file() or target.stat().st_nlink!=1):raise ValueError('项目配置必须是普通文件')
    before=target.read_bytes() if target.exists() else None
    current=tomllib.loads(before.decode('utf-8-sig')) if before is not None else {}
    desired=values(mode,template)
    # Switching named/legacy modes must not leave conflicting sandbox settings.
    profiles={**current.get('permissions',{}),**desired.get('permissions',{})}
    for key in KEYS-{'permissions'}:current.pop(key,None)
    current.update(desired)
    if profiles:current['permissions']=profiles
    content=serialize(current).encode('utf-8')
    if before!=content:
        with guard():
            if (target.read_bytes() if target.exists() else None)!=before:raise ValueError('项目权限配置已变化，重新读取后再创建会话')
            if before is not None:
                backup=Path(folder)/'desktop-session-config-backups'/hashlib.sha256(before).hexdigest()
                backup.parent.mkdir(parents=True,exist_ok=True);backup.write_bytes(before)
            directory.mkdir(exist_ok=True)
            staging=target.with_suffix('.'+uuid.uuid4().hex+'.tmp')
            try:
                staging.write_bytes(content);os.replace(staging,target)
            finally:staging.unlink(missing_ok=True)
    return {'mode':mode,'path':str(target),'sha256':hashlib.sha256(content).hexdigest(),
            'scope':'project_defaults','status':'configured','desktop_effective_verified':False,
            'message':'已准备项目权限配置。桌面须使用“自定义权限（config.toml）”；配置影响此项目后续新会话，实际权限由桌面回读核实。'}
