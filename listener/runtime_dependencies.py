"""Resolve installed native CLI entrypoints without launching desktop apps."""
import os
from pathlib import Path
import shutil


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


def dws_executable():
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
