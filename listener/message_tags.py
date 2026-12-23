"""Native DingTalk text reactions and readback by message, tag and account."""
from contextlib import contextmanager
import json
import threading


TAGS = ('收到啦~', '感谢~', '辛苦了', '稍等', '我们看看', '已更新', '已解决')
# A background documented by the DWS text-emotion interface.
BACKGROUND = 'im_bg_5'


def prepare(store, cfg, run_dws, tag, guard):
    """Create each template at most once per signed-in account."""
    key = ':'.join(('message-tag', cfg['profile'], cfg['self_open_id'], tag))
    with store.lock:
        lock = store.send_locks.setdefault(key, threading.RLock())
    with lock:
        with store.lock:
            row = store.db.execute('SELECT value FROM app_state WHERE key=?', (key,)).fetchone()
        if row:
            cached = json.loads(row[0])
            if cached.get('emotionId'):
                return cached
            raise ValueError('此文字标签的模板创建结果待核实。标签尚未贴到消息，也未重新创建模板。')

        @contextmanager
        def reserve():
            with guard():
                with store.lock, store.db:
                    store.db.execute('INSERT INTO app_state(key,value) VALUES(?,?)', (key, '{}'))
                yield

        command = ['chat', '+messages-create-text-emotion', '--emotion-name', tag,
                   '--text', tag, '--background-id', BACKGROUND, '--yes']
        if getattr(run_dws, 'supports_launch_guard', False) is True:
            data = run_dws(command, cfg, 30, launch_guard=reserve)
        else:
            with reserve():
                data = run_dws(command, cfg, 30)
        result = data.get('result', data)
        emotion = result.get('emotionId') if isinstance(result, dict) else result
        if not isinstance(emotion, str) or not emotion:
            raise ValueError('钉钉未返回可用的文字标签 ID，标签尚未贴到消息。')
        background = result.get('backgroundId') if isinstance(result, dict) else None
        template = {'emotionId': emotion, 'backgroundId': background or BACKGROUND}
        with store.lock, store.db:
            store.db.execute('UPDATE app_state SET value=? WHERE key=?', (json.dumps(template), key))
        return template


def add_command(source, tag, template):
    return ['chat', '+messages-add-text-emotion', '--conversation-id', source['conversation_id'],
            '--msg-id', source['message_id'], '--emotion-id', template['emotionId'],
            '--emotion-name', tag, '--text', tag, '--background-id', template['backgroundId'], '--yes']


def verified(run_dws, cfg, result, receipt=None):
    mid = result['reaction_message_id']
    data = run_dws(['chat', 'message', 'list-emotion-replies', '--msg-ids', mid], cfg, 12)
    if data.get('success') is not True:
        return False
    # DWS may return display names in replyUsers. A successful write by this
    # profile plus an exact tag readback is usable; a name alone is insufficient
    # when the write acknowledgement was lost.
    accepted = isinstance(receipt, dict) and receipt.get('success') is True
    owner_ids = {cfg.get('self_open_id'), cfg.get('self_user_id')} - {None, ''}
    for message in data.get('result', {}).get('messages', []):
        if message.get('openMessageId') == mid:
            return any(item.get('emotionId') == result['reaction_emotion_id']
                       and item.get('emoji') == result['reaction_tag']
                       and item.get('replyUsers')
                       and (accepted or owner_ids.intersection(item.get('replyUsers') or []))
                       for item in message.get('emotionReplyList') or [])
    return False
