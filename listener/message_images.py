"""Bounded image intake for an already authorized conversation, using DWS only."""
import datetime as dt
import hashlib
import json
import re
import time
import threading
import subprocess
import dws_traffic
import uuid
from pathlib import Path

MAX_IMAGES = 8
MAX_ATTEMPTS = 3
MAX_BYTES = 12 * 1024 * 1024
MAX_TOTAL_BYTES = 24 * 1024 * 1024
MAX_PIXELS = 25_000_000
_LOCKS = [threading.Lock() for _ in range(32)]


def cache_folder(folder, cfg, cid, mid):
    return Path(folder)/'media'/hashlib.sha256((cfg['profile']+'\0'+cid+'\0'+mid).encode()).hexdigest()[:24]


def write_state(cache, state, **fields):
    cache.mkdir(parents=True, exist_ok=True)
    temporary = cache/('state-'+uuid.uuid4().hex+'.tmp')
    temporary.write_text(json.dumps({'state':state, **fields}, ensure_ascii=False), 'utf-8')
    temporary.replace(cache/'state.json')


def cached_view(folder, cfg, cid, mid):
    """Local-only UI read; never fetch media or expose arbitrary paths."""
    cache = cache_folder(folder, cfg, cid, mid)
    try:
        physical = comparable_path(cache)
        if physical.parent != comparable_path(cache.parent):
            raise ValueError('图片路径不属于当前缓存目录')
        manifest = cache/'images.json'
        complete = manifest.is_file()
        state = {} if complete else load_state(cache)
        entries = json.loads(manifest.read_text('utf-8')) if complete else state.get('parts',[])
        if entries:
            paths = [comparable_path(item['path']) for item in entries]
            if paths and all(p.is_relative_to(physical) and p.is_file() for p in paths):
                # WPF accepts paths under runtime/media. Keep that logical prefix
                # after verifying the physical files in the per-message folder.
                paths = [str(cache.absolute()/p.relative_to(physical)) for p in paths]
                if complete:return {'images':paths, 'image_state':'ready', 'image_reason':''}
            else:paths = []
        else:paths = []
        status = state.get('state','pending')
        if status=='not_image':status=''
        if status=='unavailable' and due(state):status='pending'
        return {'images':paths, 'image_state':status, 'image_reason':state.get('reason','')}
    except (OSError, ValueError, KeyError, TypeError):
        return {'images':[], 'image_state':'pending', 'image_reason':''}


def prefetch_once(store, cfg, run_dws, cancelled=lambda:False):
    """Prioritize accepted images independently of model capacity/pause state."""
    attempted = 0
    seen = set()
    for row in store.image_rows():
        if cancelled():break
        event = json.loads(row['payload'])
        # Older accepted rows keep the verified sender in the inbox column.
        event.setdefault('sender_open_dingtalk_id', row['sender'])
        event.setdefault('channel', 'direct')
        import audience_scope
        if not audience_scope.event_allowed(cfg,event) or not audience_scope.human_sender(cfg,event):continue
        background = None
        if event.get('channel') == 'mention':
            from chat_context import cached_group
            background = cached_group(store, event['conversation_id'])
        sources = candidates([row], background)
        if background:
            # The workbench already displays these verified group messages.
            # Cache their images too; model input keeps its tighter time window.
            for message in background.get('messages', [])[-40:]:
                if message.get('conversationId') != event['conversation_id'] or not message.get('messageId') or not has_image(message):continue
                source = {'conversation_id':event['conversation_id'], 'message_id':message['messageId']}
                if source not in sources:sources.append(source)
        for source in sources:
            identity = (source['conversation_id'], source['message_id'])
            if identity in seen:continue
            seen.add(identity)
            view = cached_view(store.folder, cfg, source['conversation_id'], source['message_id'])
            if view['image_state'] in ('ready', 'unavailable', ''):continue
            # A single message is one bounded job; the model reuses its cache.
            payload = {**event, **source, 'content':'[图片消息]', 'quoted_message':None, 'forward_messages':[]}
            prepare([{'payload':json.dumps(payload)}], cfg, store.folder, run_dws, cancelled=cancelled)
            attempted += 1
            if cancelled() or attempted >= 4:return attempted
    return attempted


# A Markdown image path can appear as an untyped mediaId in rich text.
# Never treat a path in the text as a resource or access it on disk.
_PATH_MARKER = re.compile(r'\[图片(?:消息)?\]\(mediaId=[^)\s]*[/\\][^)\s]+\.[A-Za-z0-9]{1,10}\)')


def image_refs(message):
    # Mixed image/text messages can omit contentType in DWS resourceRefs.
    # Only use IDs explicitly identified as images in this verified message,
    # rather than treating every untyped attachment as an image.
    text = str(message.get('content') or message.get('text') or '')
    media_ids = set(re.findall(r'\[图片(?:消息)?\]\(mediaId=([^\s)]+)\)', _PATH_MARKER.sub('',text)))
    return [ref for ref in message.get('resourceRefs') or []
            if ref.get('contentType') == 'image' or
            (ref.get('resourceIdType') == 'mediaId' and ref.get('resourceId') in media_ids)]


def comparable_path(path):
    value = str(Path(path).resolve())
    # Windows resolves existing long paths with a \\?\ prefix while a shorter
    # parent remains unprefixed; compare the same representation for both.
    if value.startswith('\\\\?\\UNC\\'):value = '\\\\'+value[8:]
    elif value.startswith('\\\\?\\'):value = value[4:]
    return Path(value)


def has_image(message):
    text = str(message.get('content') or message.get('text') or '')
    kind = message.get('messageType') or message.get('message_type')
    return kind=='image' or '[图片' in _PATH_MARKER.sub('',text) or any(
        r.get('contentType')=='image' for r in message.get('resourceRefs') or [])


def stamp(message):
    try:return dt.datetime.fromisoformat(message.get('create_time') or message.get('createTime') or '').timestamp()
    except (TypeError, ValueError):return 0


def candidates(rows, background=None):
    events = [json.loads(row['payload']) for row in rows]
    if not events:return []
    cid = events[0]['conversation_id']
    found = {}

    def add(message, inherited_cid=cid):
        current = message.get('conversation_id') or message.get('conversationId') or inherited_cid
        mid = message.get('message_id') or message.get('messageId')
        if current == cid and mid and has_image(message):found.setdefault(mid, {'message_id':mid, 'conversation_id':cid})

    for event in events:
        if event['conversation_id'] != cid:raise ValueError('图片输入不能混入其他会话')
        add(event)
        if isinstance(event.get('quoted_message'), dict):add(event['quoted_message'])
        for forwarded in event.get('forward_messages') or []:
            if isinstance(forwarded, dict):add(forwarded)
    # Only recent, same-group background around this actual @, not old image
    # history or arbitrary message IDs supplied by the model.
    times = [stamp(e) for e in events if stamp(e)]
    if background and times:
        for message in reversed(background.get('messages', [])):
            if min(times)-600 <= stamp(message) <= max(times)+120:add(message)
    return list(found.values())


def validated_image(path, folder):
    from PIL import Image
    path = Path(path).resolve()
    if not comparable_path(path).is_relative_to(comparable_path(folder)) or not path.is_file():raise ValueError('图片路径不属于当前下载目录')
    size = path.stat().st_size
    if not 0 < size <= MAX_BYTES:raise ValueError('图片超过 12 MB 或文件为空')
    with Image.open(path) as image:
        if image.format not in ('PNG', 'JPEG', 'WEBP', 'GIF'):raise ValueError('图片格式暂不支持')
        if image.width*image.height > MAX_PIXELS:raise ValueError('图片像素过大')
        image.verify()
    return path, size


def load_state(cache):
    try:
        value = json.loads((cache/'state.json').read_text('utf-8'))
        return value if isinstance(value,dict) else {}
    except (ValueError,OSError):return {}


def due(state):
    # Old failures had no expiry. Re-read the original message once on demand.
    if 'attempts' not in state:return True
    return (isinstance(state.get('retry_at'),(int,float)) and time.time() >= state['retry_at']
            and isinstance(state['attempts'],int) and state['attempts'] < MAX_ATTEMPTS)


def failure(exc, stage, attempts):
    error = dws_traffic.error_of(exc)
    code = str(error.get('server_error_code') or error.get('code') or '').upper()
    delay = None
    if code in ('RATE_LIMIT_ERROR','430104','429') or error.get('local_backoff'):
        reason='钉钉限流'
        delay=dws_traffic.retry_delay(error,60*attempts)
    elif code in ('INVALID_MEDIA_ID','MEDIA_ID_EXPIRED','MEDIA_EXPIRED'):
        reason='图片资源标识已失效'
        delay=60
    elif (code in ('401','403','ACCESS_DENIED','PERMISSION_DENIED','FORBIDDEN','NO_PERMISSION')
          or error.get('category') in ('permission','auth','authorization')):
        reason='钉钉登录或访问权限不足'
    elif error.get('category')=='validation':
        reason='钉钉无法核实原消息或资源归属'
    elif code=='TIMEOUT_ERROR' or isinstance(exc,(TimeoutError,subprocess.TimeoutExpired)) or error.get('category')=='timeout':
        reason='图片读取超时'
        delay=15*attempts
    elif stage!='图片下载' and isinstance(exc,ValueError) and str(exc).startswith(('图片','无法核对','消息未返回')):
        reason=str(exc)
    else:
        reason='钉钉读取失败' if stage in ('消息核对','图片下载') else '图片文件读取失败'
        if isinstance(exc,(RuntimeError,OSError)) or error:delay=30*attempts
    result={'reason':stage+' · '+reason,'attempts':attempts}
    if delay and attempts<MAX_ATTEMPTS and not (error.get('retryable') is False and reason=='钉钉读取失败'):
        result['retry_at']=time.time()+dws_traffic.retry_delay(error,delay)
    return result


def download_source(message, ref):
    """Only trust the verified DWS resource metadata, never quoted text or local events."""
    if message.get('messageType')!='chatRecord':
        return message['messageId'],message['conversationId']
    download=ref.get('download') or {}
    args=download.get('arguments') or {}
    mid,cid=args.get('message-id'),args.get('open-conversation-id')
    if (ref.get('contentType')!='image' or download.get('ready') is not True
            or args.get('resource-id')!=ref['resourceId'] or args.get('type')!=ref['resourceIdType']
            or not all(isinstance(x,str) and re.fullmatch(r'[a-zA-Z0-9_+/=:.@-]{1,512}',x)
                       and not x.startswith('-') for x in (mid,cid))):
        raise ValueError('图片转发来源未核实')
    return mid,cid


def resource_key(ref):
    return hashlib.sha256((ref['resourceIdType']+'\0'+ref['resourceId']).encode()).hexdigest()


def prepare(rows, cfg, folder, run_dws, background=None, cancelled=lambda:False):
    sources = candidates(rows, background)
    if not sources:return [], []
    root = (Path(folder)/'media').resolve()
    root.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic()+60
    images, ledger = [], []
    total = 0

    def call(args, **options):
        remaining = deadline-time.monotonic()
        if cancelled() or remaining < 1:raise TimeoutError('图片读取已取消或超时')
        return run_dws(args, cfg, min(25, remaining), **options)

    for index,source in enumerate(sources[:MAX_IMAGES]):
        mid, cid = source['message_id'], source['conversation_id']
        cache = root/cache_folder(folder, cfg, cid, mid).name
        if comparable_path(cache).parent != comparable_path(root):
            ledger.append({**source, 'state':'unavailable', 'reason':'图片路径不属于当前缓存目录'})
            continue
        lock = _LOCKS[int(cache.name, 16) % len(_LOCKS)]
        acquired = False
        ready = []
        parts = []
        attempts = 0
        stage = '缓存'
        problem = None
        saved = {}
        try:
            while not cancelled() and time.monotonic() < deadline and not acquired:
                acquired = lock.acquire(timeout=min(.2, max(0, deadline-time.monotonic())))
            if not acquired:raise TimeoutError('图片缓存等待超时')
            manifest = cache/'images.json'
            state = load_state(cache)
            if manifest.is_file():
                entries = json.loads(manifest.read_text('utf-8'))
                ready = [validated_image(item['path'], cache) for item in entries]
            elif state.get('state')=='not_image':continue
            elif state.get('state')=='unavailable' and not due(state):
                ready = [validated_image(item['path'],cache) for item in state.get('parts',[])]
                problem=state['reason']
            else:
                attempts=int(state.get('attempts',0))+1
                saved={part['key']:part for part in state.get('parts',[])}
                write_state(cache,'downloading',attempts=attempts,parts=list(saved.values()))
                stage='消息核对'
                data = call(['chat', '+messages-mget', '--msg-ids', mid, '--no-reactions', '--no-threads'])
                matches = [m for m in data.get('messages', []) if m.get('messageId') == mid and m.get('conversationId') == cid]
                if len(matches) != 1:raise ValueError('无法核对图片所属消息和会话')
                message=matches[0]
                refs={resource_key(ref):ref for ref in image_refs(message)
                      if ref.get('resourceIdType') in ('mediaId','fileId') and ref.get('resourceId')}
                if not refs:
                    if message.get('messageType') in ('audio','video') or _PATH_MARKER.search(str(message.get('text') or '')):
                        write_state(cache,'not_image')
                        continue
                    raise ValueError('消息未返回可下载的图片资源')
                failures=[]
                for key,ref in list(refs.items())[:MAX_IMAGES]:
                    stage='缓存'
                    if key in saved:
                        path,size=validated_image(saved[key]['path'],cache)
                    else:
                        target = cache/uuid.uuid4().hex[:16]
                        relative = './'+target.relative_to(root).as_posix()+'/'
                        download_mid,download_cid=download_source(message,ref)
                        stage='图片下载'
                        try:
                            result = call(['chat', '+messages-resource-download', '--type', ref['resourceIdType'],
                                '--resource-id', ref['resourceId'], '--message-id', download_mid, '--open-conversation-id', download_cid, '--output', relative], cwd=root)
                        except (RuntimeError,subprocess.TimeoutExpired,TimeoutError) as exc:
                            failures.append(failure(exc,stage,attempts))
                            if (cancelled() or time.monotonic()>=deadline or
                                    dws_traffic.error_of(exc).get('local_backoff') or
                                    str(dws_traffic.error_of(exc).get('server_error_code')) in ('RATE_LIMIT_ERROR','430104','429')):break
                            continue
                        stage='文件校验'
                        if (result.get('messageId')!=download_mid or result.get('resourceId')!=ref['resourceId']
                                or result.get('messageVerified') is not True):
                            raise ValueError('图片下载身份核验未通过')
                        path, size = validated_image(root/result.get('localPath', ''), target)
                        if path.suffix.lower() in ('.gif', '.webp'):
                            from PIL import Image
                            with Image.open(path) as image:
                                path = target/'display.png'
                                image.seek(0);image.convert('RGBA').save(path)
                            path, size = validated_image(path, target)
                    ready.append((path,size))
                    parts.append({'path':str(path),'key':key})
                if len(refs)>MAX_IMAGES:
                    failures.append({'attempts':attempts,'reason':f'单条图片超过 {MAX_IMAGES} 张，已截断'})
                if failures:
                    info=max(failures,key=lambda f:f.get('retry_at',0))
                    problem=info['reason']
                    write_state(cache,'pending' if cancelled() else 'unavailable',parts=parts,**info)
                else:
                    temporary = cache/('images-'+uuid.uuid4().hex+'.tmp')
                    temporary.write_text(json.dumps(parts),'utf-8')
                    temporary.replace(manifest)
                    write_state(cache,'ready')
        except Exception as exc:
            info=failure(exc,stage,max(1,attempts))
            problem=info['reason']
            if acquired:
                if stage=='消息核对' and saved and info.get('retry_at'):
                    parts=list(saved.values())
                write_state(cache,'pending' if cancelled() else 'unavailable',parts=parts,**info)
        finally:
            if acquired:lock.release()
        for path,size in ready:
            if len(images)>=MAX_IMAGES or total+size>MAX_TOTAL_BYTES:
                ledger.append({**source,'state':'skipped','reason':'本轮图片数量或大小达到上限'})
                continue
            total+=size
            images.append({'message_id':mid,'path':str(path)})
            ledger.append({**source,'state':'ready','path':str(path),'bytes':size})
        if problem:ledger.append({**source,'state':'unavailable','reason':problem})
        if len(images)>=MAX_IMAGES:break
    ledger.extend({**source,'state':'skipped','reason':f'本轮最多读取 {MAX_IMAGES} 张图片'}
                  for source in sources[index+1:])
    return images, ledger
