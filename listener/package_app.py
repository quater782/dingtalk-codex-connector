"""Build a portable source app from a committed tree; exclude all owner state."""
import argparse
import ast
import hashlib
import io
import json
from pathlib import Path
import subprocess
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parent
VERSION = '0.3.94'
EXTENSIONS = {'.py', '.cs', '.xaml', '.ps1', '.bat', '.ico'}
BUILDER_FILES = ('SKILL.md', 'assets/profile.example.json', 'assets/communication-principles.md',
    'references/discovery-and-profile.md', 'references/three-module-profile.md',
    'scripts/build_skill.py', 'scripts/discover.py', 'scripts/grounding.py', 'scripts/revise_profile.py')
DEPENDENCIES = {
    'required': {'windows': '64-bit Windows with Windows PowerShell and .NET WPF',
                 'webview2': 'Microsoft Edge WebView2 Runtime x64 for the workbench',
                 'python': 'Python >= 3.11; Codex bundled Python or PATH',
                 'codex': 'Installed native Codex CLI and the new user account login',
                 'dws': 'Official DWS 1.0.72 windows/amd64; own account login'},
    'installation': {'dws': 'Full Windows package includes DWS 1.0.72. Source installs fetch the verified upstream release if needed.'},
    'optional': {'dws_reader': 'Local pinned TwinDwsReader for DWS 1.0.72 windows/amd64, otherwise official CLI',
                 'codex_app_tools': 'Desktop task coordination only; installed Codex App Tools and Node',
                 'business_skills': 'Independent skills, accounts and authorization; excluded from this package',
                 'alternate_connectors': 'Claude Code / WorkBuddy need their own supported CLI and login'},
    'bundled': {'personal_profile_builder': 'Generic skill and all scripts/references are included',
                'dingtalk_read_guidance': 'Built-in schema-based fallback; no host-installed Skill required'},
    'python_packages': []}
START_TEXT = (
    '这是 Windows 数字分身应用包，包含独立工作台 EXE 和源码，不包含 Codex、Python 或登录凭证。\n'
    '工作台需要 Microsoft Edge WebView2 Runtime（x64）。\n'
    '先安装并登录自己的 Codex，准备 Python 3.11+（可复用 Codex 自带运行时）。\n'
    'Windows 正式包自带官方 DWS 1.0.72，首次向导会核验版本，请登录自己的钉钉。\n'
    '解压整个文件夹，双击根目录的「数字分身.exe」，按向导连接并完成初始化。\n'
    '可以为此 EXE 创建桌面快捷方式；不要只移动 EXE，运行文件需保留在同一文件夹。\n'
    '通用分身构建 Skill 已随包提供，无须从原开发者的 Codex 目录补文件。\n'
    '基础收发不依赖 Codex App Tools；桌面任务协作属于需另行连接的可选能力。\n'
    '每个账号使用独立解压目录；不要转发初始化后的目录。\n')


def sources(root=ROOT):
    root = Path(root)
    return sorted(p for p in root.iterdir() if p.is_file() and not p.is_symlink() and
        (p.suffix in EXTENSIONS and not p.name.startswith(('test_', 'verify_'))
         or p.name in {'test_onboarding.py', 'test_information_access.py'}
         or p.name in {'desktop-session-config.example.toml','workbench.html','answer.schema.json','decision.schema.json'}))


def fingerprint(root=ROOT):
    digest = hashlib.sha256()
    for path in sources(root):
        digest.update(path.name.encode('utf-8') + b'\0' + path.read_bytes() + b'\0')
    return {'version': VERSION, 'source_sha256': digest.hexdigest()}


def entries(root):
    root = Path(root)
    result = {'listener/' + p.name: p for p in sources(root)}
    for name in ("Microsoft.Web.WebView2.Core.dll","WebView2Loader.dll","LICENSE.txt"):
        result["listener/webview2/"+name] = root/"webview2"/name
    project = root.parent
    reader = root/'dws_reader'
    if reader.is_dir() and not reader.is_symlink():
        for path in reader.rglob('*'):
            if path.is_file() and not path.is_symlink() and (path.name in ('LICENSE','NOTICE','build.py') or path.suffix=='.go'):
                result[path.relative_to(project).as_posix()] = path
    for name in ('README.md', 'CHANGELOG.md', 'docs/架构与发布.md', 'docs/界面设计.md'):
        path = project / name
        if not path.is_file() or path.is_symlink():
            raise ValueError('发布包缺少维护文档：' + name)
        result[name] = path
    for name in BUILDER_FILES:
        relative = 'skills/digital-twin-skill-builder/' + name
        path = project / relative
        if not path.is_file() or path.is_symlink():
            raise ValueError('发布包缺少通用分身构建依赖：' + relative)
        result[relative] = path
    # A successful local import must not rely on an unpackaged repository module.
    all_modules = {p.stem for p in root.glob('*.py')}
    included = {p.stem for p in sources(root) if p.suffix == '.py'}
    for path in sources(root):
        if path.suffix != '.py':
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding='utf-8-sig'))):
            names = [n.name.split('.')[0] for n in node.names] if isinstance(node, ast.Import) else \
                    [(node.module or '').split('.')[0]] if isinstance(node, ast.ImportFrom) else []
            if any(name in all_modules - included for name in names):
                raise ValueError('发布包遗漏本地模块依赖：' + path.name)
    return result


def build(destination, root=ROOT, provenance=None, native=False):
    root = Path(root); destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    files = entries(root)
    contents = {name: path.read_bytes() for name, path in files.items()}
    if native:
        subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-File',
                        str(root / 'build-workbench.ps1'), '-Force'], cwd=root,
                       stdin=subprocess.DEVNULL, capture_output=True, timeout=90, check=True,
                       creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        from runtime_dependencies import DWS_RELATIVE, dws_executable, sync_dws
        from dws_resident import VENDOR
        sync_dws()
        binary = Path(dws_executable()).read_bytes()
        if hashlib.sha256(binary).hexdigest() != VENDOR:
            raise ValueError('DWS 文件版本与预期不符，停止制包。')
        contents['listener/' + DWS_RELATIVE.as_posix()] = binary
        contents['数字分身.exe'] = (root.parent / '数字分身.exe').read_bytes()
        contents['listener/bin/TwinWorkbench.exe'] = (root / 'bin/TwinWorkbench.exe').read_bytes()
    contents['开始使用.txt'] = START_TEXT.encode('utf8')
    hashes = {name: hashlib.sha256(data).hexdigest() for name, data in contents.items()}
    manifest = {**fingerprint(root), 'source_only': not native, 'entry_point': '数字分身.exe' if native else 'listener/dashboard.bat', 'personal_data_included': False,
                'release': provenance is not None, 'source': provenance or {'scope': 'development_working_tree'},
                'dependencies': DEPENDENCIES, 'file_sha256': hashes,
                'files': [p.name for p in sources(root)]}
    contents['manifest.json'] = json.dumps(manifest, ensure_ascii=False, indent=2).encode('utf8')
    with zipfile.ZipFile(destination, 'x', zipfile.ZIP_DEFLATED) as archive:
        for name, data in sorted(contents.items()):
            info = zipfile.ZipInfo('digital-twin/' + name, (2020, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, data)
    verify(destination)
    return {'path': str(destination.resolve()), 'files': len(files), 'version': VERSION,
            'sha256': hashlib.sha256(destination.read_bytes()).hexdigest(), 'release': manifest['release']}


def verify(path):
    with zipfile.ZipFile(path) as archive:
        manifest = json.loads(archive.read('digital-twin/manifest.json'))
        declared = manifest['file_sha256']
        actual = set(archive.namelist()) - {'digital-twin/manifest.json'}
        if actual != {'digital-twin/' + name for name in declared}:
            raise ValueError('包内文件清单不一致')
        for name, expected in declared.items():
            if hashlib.sha256(archive.read('digital-twin/' + name)).hexdigest() != expected:
                raise ValueError('包内文件摘要不一致：' + name)
    return {'verified': True, 'version': manifest['version'], 'files': len(declared), 'source': manifest['source']}


def build_release(destination, ref='HEAD', project=None, native=True):
    project = Path(project or ROOT.parent)
    def git(*args):
        result = subprocess.run(['git', '-C', str(project), *args], capture_output=True,
                                stdin=subprocess.DEVNULL, timeout=30, check=True)
        return result.stdout
    commit = git('rev-parse', '--verify', ref + '^{commit}').decode().strip()
    tree = git('rev-parse', commit + '^{tree}').decode().strip()
    raw = git('archive', '--format=zip', commit, '--', 'listener', 'README.md', 'CHANGELOG.md',
              'docs/架构与发布.md', 'docs/界面设计.md', 'skills/digital-twin-skill-builder')
    with tempfile.TemporaryDirectory(prefix='digital-twin-release-') as directory:
        folder = Path(directory)
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            archive.extractall(folder)
        script = ast.parse((folder / 'listener/package_app.py').read_text(encoding='utf-8-sig'))
        source_version = next(ast.literal_eval(n.value) for n in script.body
            if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == 'VERSION' for t in n.targets))
        if source_version != VERSION:
            raise ValueError('所选提交版本与打包脚本版本不同，请使用目标提交的打包脚本。')
        result = build(destination, folder / 'listener', {'git_commit': commit, 'git_tree': tree,
                                                        'scope': 'committed_tree_only'}, native=native)
    path = Path(destination)
    path.with_suffix(path.suffix + '.sha256').write_text(result['sha256'] + '  ' + path.name + '\n', encoding='ascii')
    return {**result, 'git_commit': commit}


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, default=ROOT.parent / 'dist' / ('digital-twin-' + VERSION + '.zip'))
    parser.add_argument('--ref', default='HEAD', help='仅从此 Git 提交构建正式包，忽略未提交改动')
    parser.add_argument('--verify', type=Path, help='仅核对现有包的完整文件清单与摘要')
    args = parser.parse_args()
    print(json.dumps(verify(args.verify) if args.verify else build_release(args.output, args.ref), ensure_ascii=False))
