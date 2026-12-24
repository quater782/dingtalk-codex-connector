"""Resolve only the current workbench's direct peers. Never address by display name."""
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import time
import urllib.request
import uuid


def media_url(media):
    # DWS person.authorAvatar contains a DingTalk image media ID. Its
    # MessagePack prefix is [format, object, height, width, ...].
    if not isinstance(media, str) or not re.fullmatch(r'@[A-Za-z0-9_-]{16,128}', media):
        raise ValueError("invalid avatar")
    raw = base64.urlsafe_b64decode(media[1:] + '===')
    if raw[0] not in (0x94, 0x95):
        raise ValueError("unsupported image")
    pos = 1

    def number():
        nonlocal pos
        code = raw[pos]
        pos += 1
        if code < 128:
            return code
        size = {204: 1, 205: 2, 206: 4, 207: 8, 211: 8}[code]
        pos += size
        return int.from_bytes(raw[pos-size:pos], 'big')

    fmt = number()
    number()
    h, w = number(), number()
    if not (0 < w <= 4096 and 0 < h <= 4096 and w*h <= 12000000):
        raise ValueError("avatar dimensions")
    ext = {0: 'jpg', 1: 'jpg', 2: 'png'}[fmt]
    return f'https://static.dingtalk.com/media/{media[1:]}_{w}_{h}.{ext}'


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def download(url):
    limit = 3 * 1024 * 1024
    with urllib.request.build_opener(NoRedirect).open(url, timeout=8) as response:
        if response.headers.get_content_type() not in ('image/png', 'image/jpeg'):
            raise ValueError("not an image")
        image = response.read(limit+1)
    if len(image) > limit or not image.startswith((b'\x89PNG\r\n\x1a\n', b'\xff\xd8\xff')):
        raise ValueError("invalid image")
    return image


def peer_id(row, cfg, runtime):
    key = row['key']
    if row.get('channel') != 'direct':
        return None
    if not key.startswith('group:'):
        return key
    # An @ event can also represent a private conversation. Require the
    # original other sender, or verify the exact chat through DWS below.
    db = sqlite3.connect((runtime/'inbox.sqlite3').resolve().as_uri()+'?mode=ro', uri=True, timeout=2)
    try:
        senders = {r[0] for r in db.execute(
            'SELECT DISTINCT sender FROM inbox WHERE conversation=? AND sender<>? LIMIT 2',
            (key[6:], cfg['self_open_id']))}
    finally:
        db.close()
    if not senders:
        return ''
    return next(iter(senders)) if len(senders) == 1 else None


def resolve(row, cfg, peer, query):
    if peer is None:
        return None
    person = next((p for p in cfg.get('allowlist', []) if p.get('open_id') == peer), {})
    name = re.sub(r'\s*[（(]自己[）)]$', '', person.get('name') or row['sender']).strip()
    if not name or len(name) > 80 or name.startswith(('-', '群聊 · ')) or '\n' in name:
        return None
    results = query(['aisearch', 'person', '--query', name, '--dimension', 'name'], cfg, 18)
    candidates = [r for r in results.get('result') or [] if r.get('openDingTalkId') and
                  (r['openDingTalkId'] == peer if peer else r.get('author') == name)]
    if len(candidates) != 1:
        return None
    candidate = candidates[0]
    if person.get('user_id') and candidate.get('userId') != person['user_id']:
        return None
    if not peer:
        chat = query(['chat', '+conversation-info', '--open-dingtalk-id', candidate['openDingTalkId']], cfg, 15)
        info = (chat.get('result') or {}).get('conversationInfo') or {}
        if info.get('singleChat') is not True or info.get('openConversationId') != row['key'][6:]:
            return None
    return candidate.get('authorAvatar')


def filename(folder, key):
    return folder / (hashlib.sha256(key.encode()).hexdigest().upper()+'.img')


def sync(runtime, cfg, keys, query, fetch=download):
    runtime = runtime.resolve()
    rows = json.loads((runtime/'workbench.json').read_bytes())['contacts']
    allowed = {r['key']: r for r in rows if r.get('channel') == 'direct'}
    folder = runtime/'portraits'/'dws'
    folder.mkdir(parents=True, exist_ok=True)
    counts = dict(saved=0, cached=0, unavailable=0, failed=0)
    for key in list(dict.fromkeys(keys))[:3]:
        if key not in allowed:
            continue
        path = filename(folder, key)
        try:
            if path.exists() and time.time()-path.stat().st_mtime < 86400:
                counts['cached'] += 1
                continue
            row = allowed[key]
            peer = peer_id(row, cfg, runtime)
            other = filename(folder, peer) if peer else None
            if other and other != path and other.exists() and time.time()-other.stat().st_mtime < 86400:
                data = other.read_bytes()
            else:
                avatar = resolve(row, cfg, peer, query)
                if not avatar:
                    counts['unavailable'] += 1
                    continue
                data = fetch(media_url(avatar))
            temp = path.with_suffix('.'+uuid.uuid4().hex)
            try:
                temp.write_bytes(data)
                os.replace(temp, path)
            finally:
                temp.unlink(missing_ok=True)
            counts['saved'] += 1
        except Exception:
            counts['failed'] += 1
            break
    return counts


if __name__ == '__main__':
    from twin_listener import run_dws
    root = Path(__file__).resolve().parent
    config = json.loads((root/'config.json').read_bytes())
    stats = sync(root/'runtime', config, json.load(sys.stdin)['keys'], run_dws)
    print(json.dumps(dict(ok=True, **stats)))
