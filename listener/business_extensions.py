"""Local extension declarations and optional user guidance. No business implementations."""
import hashlib,json,re
from pathlib import Path
import execution_policy

SKILLS_ROOT = Path.home() / '.codex' / 'skills'


def digest(base):
    result=hashlib.sha256()
    for path in sorted(Path(base).rglob('*')):
        if path.is_file() and path.suffix in {'.py','.json','.md'} and not any(p in {'data','runtime','__pycache__'} for p in path.relative_to(base).parts):
            result.update(str(path.relative_to(base)).encode()+b'\0'+path.read_bytes())
    return result.hexdigest()


def catalog(cfg=None):
    cfg = cfg or {}
    if cfg.get('_public_information_context'):return {}
    result = {}
    allowed = cfg.get('authorized_tool_skills', [])
    if not isinstance(allowed,list) or not allowed:return {}
    root = SKILLS_ROOT.resolve()
    for key in sorted(set(k for k in allowed if isinstance(k,str))):
        if not re.fullmatch(r'[a-zA-Z0-9_-]+',key):continue
        path = root/key/'tools.json'
        if not path.is_file() or path.resolve()!=path:continue
        data = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(data,dict) or not {'entry','tools'} <= data.keys():continue
        flag=data.get('authorization')
        if not isinstance(flag,str) or not flag.endswith('_authorized') or cfg.get(flag) is not True:continue
        base = path.parent.resolve()
        entry = (base / data['entry']).resolve()
        if not entry.is_relative_to(base) or not entry.is_file():raise ValueError('技能工具入口无效')
        if data.get('mutating') and execution_policy.effective(cfg)['mode'] == 'readonly':continue
        category = data.get('category','general')
        if not isinstance(category,str) or not category.strip():raise ValueError('扩展类别无效')
        fingerprint = digest(base)
        for spec in data['tools']:
            name = spec['name']
            if name in result:raise ValueError('技能工具名重复')
            result[name] = {'spec':spec, 'entry':str(entry), 'skill':path.parent.name,
                'mutating':bool(data.get('mutating')), 'child_allowed':bool(data.get('child_allowed')),
                'authorization':data.get('authorization'),'enabled_by_default':data.get('enabled_by_default',False),
                'base':str(base),'sha256':fingerprint,'category':category}
    return result


def specs(cfg=None):
    return [item['spec'] for item in catalog(cfg).values()]


def snapshot(cfg, items=None):
    return {name:{k:item[k] for k in ('skill','category','sha256','mutating')} for name,item in (catalog(cfg) if items is None else items).items()}



def guidance_cards(owner_path):
    path=Path(owner_path).parent/'references/consultation.json'
    if not path.is_file():return []
    return json.loads(path.read_text(encoding='utf-8-sig'))
