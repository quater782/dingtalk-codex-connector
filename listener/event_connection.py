"""Read-only DWS control-response compatibility and owned connection checks."""
import ctypes
import json
import os
import re
import socket


def subscriptions_from_debug(stderr, identity):
    # DWS 1.0.62 reads result.items while the live server returns result.list.
    # Only consume the official CLI's redacted /event/sublist response; never
    # retain its debug stream, credentials, or unrelated request payloads.
    pages = []
    for line in stderr.splitlines():
        if 'path=/event/sublist' not in line or 'http_status=200' not in line:
            continue
        match = re.search(r'\bresponse=("(?:\\.|[^"\\])*"|\S+)', line)
        if not match:
            continue
        raw = match.group(1)
        try:
            response = json.loads(json.loads(raw) if raw.startswith('"') else raw)
        except (ValueError, TypeError):
            continue
        result = response.get('result')
        if response.get('success') is not True or not isinstance(result, dict):
            continue
        items = result.get('list')
        if not isinstance(items, list):
            continue
        # The old CLI stops after its empty first page. Fail closed rather than
        # infer the missing subscriptions when the response requires paging.
        if result.get('total') != len(items) or result.get('pageNo', 1) != 1:
            raise ValueError('钉钉订阅查询返回不完整分页，不能核验全部连接。')
        normalized = []
        for item in items:
            if not isinstance(item, dict) or not re.fullmatch(r'subId-[A-Za-z0-9-]+', str(item.get('subId', ''))):
                raise ValueError('钉钉订阅返回结构无法核验。')
            if item.get('clientId') != identity.get('client_id') or item.get('sourceId') != identity.get('source_id'):
                raise ValueError('钉钉订阅应用身份不一致。')
            normalized.append({'subscribe_id': item['subId'], 'event_key': item.get('eventKey'),
                               'status': 'active' if item.get('status') in (1, '1', 'active') else str(item.get('status')),
                               'source_id': item.get('sourceId')})
        pages.append(normalized)
    if len(pages) > 1:
        raise ValueError('钉钉订阅响应不唯一，未进行连接恢复。')
    return pages[0] if pages else None


def tcp_connected(pid):
    """Windows owned-PID TCP evidence, not proof of websocket/event delivery."""
    if os.name != 'nt' or not isinstance(pid, int) or pid <= 0:
        return None
    try:
        api = ctypes.WinDLL('iphlpapi').GetExtendedTcpTable
        api.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32), ctypes.c_int,
                        ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
        api.restype = ctypes.c_uint32
        found = False
        for family, stride, state_offset, pid_offset in ((socket.AF_INET, 24, 0, 20), (socket.AF_INET6, 56, 48, 52)):
            size = ctypes.c_uint32()
            code = api(None, ctypes.byref(size), False, family, 5, 0)
            if code not in (0, 122):
                return None
            buffer = ctypes.create_string_buffer(size.value)
            if api(buffer, ctypes.byref(size), False, family, 5, 0):
                return None
            raw = buffer.raw
            count = int.from_bytes(raw[:4], 'little')
            if 4 + count * stride > len(raw):
                return None
            for index in range(count):
                row = raw[4 + index * stride:4 + (index + 1) * stride]
                if int.from_bytes(row[pid_offset:pid_offset + 4], 'little') == pid and int.from_bytes(row[state_offset:state_offset + 4], 'little') == 5:
                    found = True
        return found
    except (OSError, ValueError, AttributeError):
        return None


def exclusive_scope(report, listeners):
    """No shared consumer or unowned remote subscription may be interrupted."""
    live = report.get('bus', {}).get('live', {})
    consumers, remote = live.get('consumers'), report.get('subscriptions')
    if not isinstance(consumers, list) or not isinstance(remote, list) or not remote:
        return False
    owned = {(x.get('subscribe_id'), x.get('pid')) for x in listeners.values()}
    if not owned or any(not sid or not pid for sid, pid in owned):
        return False
    if len(consumers) != len(owned) or {(x.get('subscribe_id'), x.get('pid')) for x in consumers} != owned:
        return False
    ids = {sid for sid, _ in owned}
    return len(remote) == len(ids) and {x.get('subscribe_id') for x in remote} == ids and all(x.get('status') == 'active' for x in remote)


def transport(live, network):
    """DWS 1.0.72 personal.go calls OnConnected after WebSocket dial.
    state.go can then infer degraded until the next event, even for hours.
    Never infer delivery, or treat an authoritative degraded source as idle.
    """
    source = live.get('source_state') or {}
    state = source.get('state')
    stamp = source.get('last_reconnect_at_ms', 0)
    last = source.get('last_event_at_ms', 0)
    count = source.get('reconnect_count', 0)
    pid = (live.get('bus') or {}).get('pid')
    marker = (pid, count, stamp)
    quiet = (state == 'degraded' and source.get('source') == 'inferred'
             and source.get('observed') is True and network is True
             and all(type(n) is int and n > 0 for n in (pid, count, stamp, last))
             and stamp > last)
    if state in ('reconnecting', 'connecting'):
        return marker, 'retrying'
    if network is False:
        return marker, 'offline'
    if quiet:
        return marker, 'waiting'
    if state in ('connected', 'idle') and network is True:
        return marker, 'online'
    return marker, 'unknown'
