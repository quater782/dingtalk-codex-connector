"""Snapshot explicitly requested work attachments; never change process cwd."""
import hashlib
import re
from pathlib import Path
import shutil

MAX_BYTES=50*1024*1024
DENIED={'.codex','.dws','.aws','.ssh','.git','.azure','node_modules'}

def validate(value,cfg):
    if not isinstance(value,str) or not value.strip():raise ValueError('需要明确的附件文件路径')
    raw=Path(value)
    if not raw.is_absolute():raise ValueError('附件须为绝对路径')
    if str(raw).startswith(('\\\\','//')) or any(':' in part for part in raw.parts[1:]):raise ValueError('附件不支持网络共享、设备或备用数据流')
    path=raw.resolve(strict=True)
    roots=[Path(p).resolve() for p in cfg.get('attachment_roots',[str(Path(__file__).resolve().parent.parent)])]
    if not cfg.get('_owner_request_authorized') and not any(path.is_relative_to(root) for root in roots):raise ValueError('附件超出本人配置的工作文件范围')
    if any(p.lower() in DENIED for p in path.parts) or path.name.lower().startswith('.env') or path.name.lower() in {'auth.json','credentials','credentials.json'} or path.suffix.lower() in {'.pem','.key','.pfx','.p12'}:
        raise ValueError('凭证、密钥或运行环境目录不能作为附件')
    if not path.is_file() or not 0<path.stat().st_size<=MAX_BYTES:raise ValueError('附件须为非空文件，且不超过 50 MiB')
    return path

def snapshot(value,cfg,folder):
    source=validate(value,cfg)
    folder=Path(folder);folder.mkdir(parents=True,exist_ok=True)
    target=folder/source.name
    # Revalidate the open file's contents against a bounded copy; subsequent
    # source edits cannot change what an already journaled send uploads.
    digest=hashlib.sha256();size=0
    with source.open('rb') as src,target.open('xb') as dst:
        while chunk:=src.read(1024*1024):
            size+=len(chunk)
            if size>MAX_BYTES:raise ValueError('附件复制期间超过大小限制')
            digest.update(chunk);dst.write(chunk)
    if not size:raise ValueError('附件为空')
    return {'file_name':source.name,'file_bytes':size,'file_sha256':digest.hexdigest(),'file_snapshot':str(target.resolve())}

def attachment(message):
    """Only a top-level DWS file card, never a filename in a quote or prose."""
    if any(message.get(k) for k in ('quoted_message','quotedMessage','forwarded','forward_messages','forwardMessages')):
        return None
    refs=[r for r in message.get('resourceRefs') or [] if isinstance(r,dict) and r.get('contentType')=='file']
    text=message.get('text') or message.get('content') or ''
    card=re.fullmatch(r'\[(?:文件|file)\] ([^\r\n]+?)(?: fileId:\s*([A-Za-z0-9_+/=-]+)'
                      r'(?: 注意：如需下载使用dws drive download命令下载)?)?',text) if isinstance(text,str) else None
    if not card and len(refs)!=1:return None
    names=[v for v in [card and card[1],message.get('fileName'),*(r.get('fileName') or r.get('name') for r in refs)] if v]
    ids=[v for v in [card and card[2],message.get('fileId'),*(r.get('fileId') for r in refs)] if v]
    if any(not isinstance(v,str) for v in names+ids):return None
    if len(set(names))!=1 or len(set(ids))>1 or len(refs)>1:return None
    name=names[0]
    if not re.fullmatch(r'[\w][\w .()+-]{0,90}\.[A-Za-z0-9]{1,10}',name):return None
    return {'name':name,'file_id':ids[0] if ids else None}


def verified(history,mid,source,result,cfg):
    if history.get('partial') or history.get('failures') or history.get('failedCount'):return False
    for m in history.get('messages',[]):
        if (m.get('messageId')!=mid or m.get('conversationId')!=source['conversation_id']
                or m.get('senderId')!=cfg['self_open_id']):continue
        # Require actual file evidence in the exact returned message, not just
        # any text message with the same sender. DWS file text includes the name.
        text=m.get('text') or ''
        refs=m.get('resourceRefs') or []
        is_file=text.startswith(('[文件]','[file]')) or any(r.get('contentType')=='file' for r in refs)
        names=[m.get('fileName')]+[r.get('fileName') or r.get('name') for r in refs]
        if is_file and (result['file_name'] in names or text.startswith('[文件] '+result['file_name']+' fileId:')):
            # Save only the approved file actually read back, including late recovery.
            if result.get('approved_file') and result['approved_file']==result.get('file_sha256'):
                card=attachment(m)
                if card and card['name']==result['file_name']:
                    from chat_context import scope_key
                    result['shared_file']={**card,'message_id':mid,'conversation_id':m['conversationId'],
                        'profile':cfg['profile'],'owner':m['senderId'],'scope':scope_key(source)}
            return True
    return False
