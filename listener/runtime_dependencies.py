"""Resolve installed native CLI entrypoints without launching desktop apps."""
import os
from pathlib import Path
import shutil
import subprocess
import re
import hashlib
import tempfile


def registered_codex():
    # Query the current Windows user's registered package, not cached binaries
    # or the version inherited by a long-lived parent process.
    if os.name != 'nt':
        return None
    import ctypes as c
    api = c.WinDLL('kernel32')
    family = 'OpenAI.Codex_2p2nqsd0c76g0'
    count, size = c.c_uint32(), c.c_uint32()
    status = api.GetPackagesByPackageFamily(family, c.byref(count), None, c.byref(size), None)
    if status == 0 and not count.value:
        return None
    if status != 122:  # ERROR_INSUFFICIENT_BUFFER
        raise c.WinError(status)
    names = (c.c_wchar_p * count.value)()
    buffer = c.create_unicode_buffer(size.value)
    status = api.GetPackagesByPackageFamily(family, c.byref(count), names, c.byref(size), buffer)
    if status:
        raise c.WinError(status)
    packages = [name for name in names if name and '__' in name]
    if not packages:
        raise OSError('未找到已登记的 Codex 主程序包')
    newest = max(packages, key=lambda name: tuple(map(int, name.split('_')[1].split('.'))))
    folder = c.create_unicode_buffer(32768)
    length = c.c_uint32(len(folder))
    status = api.GetPackagePathByFullName(newest, c.byref(length), folder)
    if status:
        raise c.WinError(status)
    return Path(folder.value) / 'app/resources/codex.exe'


def codex_executable():
    current = registered_codex()
    if current is not None:
        if not current.is_file():
            raise FileNotFoundError('当前 Codex 安装缺少内置 CLI，请修复安装：' + str(current))
        return str(current.resolve())
    local = Path(os.environ.get('LOCALAPPDATA', str(Path.home() / 'AppData/Local')))
    desktop = local / 'OpenAI/Codex/bin'
    for value in (os.environ.get('CODEX_APP_RUNTIME_CLI_PATH'),
                  desktop / 'codex.exe',
                  shutil.which('codex'), local / 'Programs/OpenAI/Codex/bin/codex.exe'):
        if value:
            path = Path(value)
            if path.is_file() and path.suffix.lower() not in {'.cmd', '.bat', '.ps1'}:
                return str(path.resolve())
    raise FileNotFoundError('未找到 Codex 原生 CLI，请安装 Codex 并完成登录。')


DWS_VERSION = '1.0.72'
DWS_RELATIVE = Path('bin') / ('dws-' + DWS_VERSION) / 'dws.exe'


def dws_executable():
    bundled = Path(__file__).resolve().parent / DWS_RELATIVE
    if bundled.is_file():
        return str(bundled)
    cached = cached_dws()
    if cached.is_file():
        return str(cached)
    roaming = Path(os.environ.get('APPDATA', str(Path.home() / 'AppData/Roaming')))
    candidates = [shutil.which('dws.exe'),
                  roaming / 'npm/node_modules/dingtalk-workspace-cli/vendor/dws.exe']
    # A custom npm prefix exposes a shim beside its node_modules directory.
    for command in ('dws.cmd', 'dws'):
        shim = shutil.which(command)
        if shim:
            candidates.append(Path(shim).parent / 'node_modules/dingtalk-workspace-cli/vendor/dws.exe')
    for value in candidates:
        if value:
            path = Path(value)
            if path.is_file() and path.suffix.lower() == '.exe':
                return str(path.resolve())
    raise FileNotFoundError('未找到 DWS 原生 CLI，请在初始化向导安装或连接本人的钉钉。')


def cached_dws():
    return Path(os.environ.get('LOCALAPPDATA', Path.home() / 'AppData/Local')) / 'DigitalTwin' / DWS_RELATIVE


def verified_dws(path):
    from dws_resident import VENDOR
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest() == VENDOR


def check_dws_version(executable):
    """Probe the same native CLI used for receiving, readback and delivery."""
    from dws_traffic import child_env
    try:
        result = subprocess.run([executable, '--version'], stdin=subprocess.DEVNULL,
            capture_output=True, env=child_env(), timeout=8, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    except (OSError, subprocess.TimeoutExpired):
        raise ValueError('DWS 版本检查失败，请检查安装后重试。') from None
    for stream in (result.stdout, result.stderr):
        match = re.search(rb'(?im)^\s*(?:dws\s+(?:version\s+)?)?v?(\d+\.\d+\.\d+)(?=\s|$)', stream)
        if match:
            break
    if result.returncode or not match:
        raise ValueError('无法识别 DWS 版本，请运行 dws --version 并检查安装。')
    version = match[1].decode('ascii')
    if version != DWS_VERSION:
        raise ValueError(f'当前 DWS {version}，连接钉钉时将自动同步到 {DWS_VERSION}。')
    return version


def sync_dws():
    """Native releases carry the pinned binary. Source installs use a private cache."""
    bundled = Path(__file__).resolve().parent / DWS_RELATIVE
    try:
        if bundled.is_file():
            if not verified_dws(bundled):
                raise ValueError(f'DWS {DWS_VERSION} 文件校验失败，请重新解压完整安装包。')
            return check_dws_version(bundled)
        try:
            current = Path(dws_executable())
            if verified_dws(current):
                return check_dws_version(current)
        except FileNotFoundError:
            pass
        target = cached_dws()
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=target.parent) as folder:
            candidate = extract_dws(Path(folder))
            if not verified_dws(candidate):
                raise ValueError(f'DWS {DWS_VERSION} 文件校验失败，未启用。请重新安装数字分身。')
            # DWS creates runtime files beside the executable. Launch only after the move.
            candidate.replace(target)
        return check_dws_version(dws_executable())
    except (OSError, subprocess.SubprocessError):
        raise ValueError(f'DWS {DWS_VERSION} 同步失败，请检查网络、磁盘权限或使用完整安装包。') from None


def extract_dws(folder):
    # Fixed upstream asset, bounded transfer. Only the pinned executable is accepted.
    import urllib.request
    import zipfile
    import time
    url = ('https://github.com/DingTalk-Real-AI/dingtalk-workspace-cli/releases/download/'
           f'v{DWS_VERSION}/dws-windows-amd64.zip')
    archive_path = folder / 'dws.zip'
    deadline = time.monotonic() + 90
    try:
        with urllib.request.urlopen(url, timeout=15) as response, archive_path.open('xb') as output:
            while chunk := response.read(256 * 1024):
                if time.monotonic() > deadline or output.tell() + len(chunk) > 40_000_000:
                    raise OSError('DWS download exceeded limit')
                output.write(chunk)
        with zipfile.ZipFile(archive_path) as archive:
            entry, = [x for x in archive.infolist() if Path(x.filename).name == 'dws.exe' and x.file_size < 100_000_000]
            target = folder / 'dws.exe'
            target.write_bytes(archive.read(entry))
            return target
    except (zipfile.BadZipFile, KeyError, ValueError, EOFError):
        raise ValueError(f'DWS {DWS_VERSION} 安装文件不完整，请重新安装数字分身。') from None
