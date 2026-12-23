"""Noninteractive Windows DPAPI storage. No password-entry UI or shell worker."""
import base64
import ctypes
from ctypes import wintypes
import hashlib
import json
import os
from pathlib import Path


class _Blob(ctypes.Structure):
    _fields_ = [('size', wintypes.DWORD), ('data', ctypes.c_void_p)]


def _crypt(raw, encrypt):
    if os.name != 'nt':raise ValueError('本机密码保护需要 Windows')
    buffer = ctypes.create_string_buffer(raw)
    incoming, outgoing = _Blob(len(raw), ctypes.cast(buffer, ctypes.c_void_p)), _Blob()
    library = ctypes.WinDLL('crypt32', use_last_error=True)
    function = library.CryptProtectData if encrypt else library.CryptUnprotectData
    function.argtypes = [ctypes.POINTER(_Blob), ctypes.c_void_p, ctypes.c_void_p,
                         ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_Blob)]
    function.restype = wintypes.BOOL
    if not function(ctypes.byref(incoming), None, None, None, None, 1, ctypes.byref(outgoing)):
        raise ValueError('本机密码保护不可用')
    release = ctypes.WinDLL('kernel32', use_last_error=True).LocalFree
    release.argtypes, release.restype = [ctypes.c_void_p], ctypes.c_void_p
    try:return ctypes.string_at(outgoing.data, outgoing.size)
    finally:
        ctypes.memset(outgoing.data, 0, outgoing.size)
        release(outgoing.data)


def protect(value):
    return base64.b64encode(_crypt(value.encode('utf-8'), True)).decode('ascii')


def reveal(value):
    try:return _crypt(base64.b64decode(value, validate=True), False).decode('utf-8')
    except Exception:raise ValueError('无法读取本机加密密码') from None
