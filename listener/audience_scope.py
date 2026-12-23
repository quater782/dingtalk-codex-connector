"""One audience policy for intake, queued work, readback and send launch."""
import json
from pathlib import Path
from reply_control import RepliesPaused

VERIFIED_SENDER = 'employee'
DIRECT = 'user_im_message_receive_o2o'
MENTION = 'user_im_message_receive_at'


BOT_SEND_TYPES = ('robot', 'bot', 'app', 'system', 'webhook')


def bot_author(event):
    return str(event.get('sendType') or event.get('send_type') or '').casefold() in BOT_SEND_TYPES


def dws_sent(event):
    return 'DWS' in (event.get('messageAiSendFlag'), event.get('message_ai_send_flag'))


def automated(event, cfg=None, *, intake=False):
    if bot_author(event) or event.get('sender_identity') == 'automated':
        return True
    if not dws_sent(event):
        return False
    # Without an external sender bound to this account, a DWS message may be our own echo.
    owner = (cfg or {}).get('self_open_id')
    sender = event.get('sender_open_dingtalk_id') or event.get('senderOpenDingTalkId')
    if not owner or not sender or sender == owner:
        return True
    return not (event.get('sender_identity') == VERIFIED_SENDER or
                (intake and cfg.get('_verify_dingtalk_senders')))


def sender_filter(cfg, *, intake=False):
    # The verifier alone may claim an external DWS event before the employee check.
    external = "sender!='' AND sender!=?"
    if not (intake and cfg.get('_verify_dingtalk_senders')):
        external += " AND json_extract(payload,'$.sender_identity')='employee'"
    expression = f"""COALESCE(json_extract(payload,'$.sender_identity'),'')!='automated'
        AND lower(COALESCE(json_extract(payload,'$.sendType'),json_extract(payload,'$.send_type'),'')) NOT IN {BOT_SEND_TYPES}
        AND ('DWS' NOT IN (COALESCE(json_extract(payload,'$.messageAiSendFlag'),''),
                           COALESCE(json_extract(payload,'$.message_ai_send_flag'),''))
             OR ({external}))"""
    return expression, [cfg.get('self_open_id') or None]


def human_sender(cfg,event):
    return bool(not automated(event,cfg) and (not cfg.get('_verify_dingtalk_senders')
                or event.get('sender_identity')==VERIFIED_SENDER
                or (cfg.get('self_open_id') and event.get('sender_open_dingtalk_id')==cfg['self_open_id'])))


def bind(cfg, path):
    cfg['_audience_config_path'] = str(Path(path).resolve())
    return cfg


def current(cfg):
    path = cfg.get('_audience_config_path')
    if not path:
        return cfg
    try:
        latest = json.loads(Path(path).read_text(encoding='utf-8-sig'))
        if latest.get('profile') != cfg.get('profile') or latest.get('self_open_id') != cfg.get('self_open_id'):
            raise ValueError('账号已变更，请重新启动监听')
        result = {**cfg, 'allowlist': latest['allowlist']}
        result['owner_self_mentions_enabled']=latest.get('owner_self_mentions_enabled',False)
        result['global_dialogue_enabled']=latest.get('global_dialogue_enabled',False)
        result['global_mentions_only']=latest.get('global_mentions_only',False)
        result['global_mentions_only_since']=latest.get('global_mentions_only_since',0)
        if 'group_allowlist' in latest:
            result['group_allowlist'] = latest['group_allowlist']
        else:
            result.pop('group_allowlist', None)
        return result
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise RepliesPaused('无法核对最新白名单，已暂停接收和发送') from exc


def owner_mention(cfg,event):
    return bool((cfg.get('owner_self_mentions_enabled') or cfg.get('global_dialogue_enabled')) and cfg.get('self_open_id')
        and event.get('type')==MENTION
        and event.get('sender_open_dingtalk_id')==cfg['self_open_id']
        and event.get('conversation_id') and event.get('message_id')
        and not automated(event))


def mentions_only(cfg):
    return cfg.get('global_dialogue_enabled') is True and cfg.get('global_mentions_only') is True


def owner_direct(cfg, event):
    return bool(cfg.get('self_open_id') and cfg.get('self_test_conversation_id')
                and event.get('sender_open_dingtalk_id') == cfg['self_open_id']
                and event.get('conversation_id') == cfg['self_test_conversation_id'])


def allowlisted_direct_senders(cfg):
    return [p['open_id'] for p in cfg['allowlist'] if p['open_id'] != cfg.get('self_open_id')]


def event_allowed(cfg, event, *, allow_configured_contact=False, intake=False, manual=False):
    cfg = current(cfg)
    sender = event.get('sender_open_dingtalk_id')
    if not sender:
        return False
    kind = event.get('type')
    derived = {DIRECT:'direct', MENTION:'mention'}.get(kind)
    if kind == MENTION and event.get('conversation_kind') == 'direct' and sender != cfg.get('self_open_id'):
        derived = 'direct' if event.get('channel') == 'direct' else 'mention'
    channel = event.get('channel') or derived
    # Live ingress supplies an event type; it must agree with any channel field.
    # Historical normalized records may contain only the channel.
    if 'type' in event and (derived is None or channel != derived):
        return False
    if automated(event,cfg,intake=intake):return False
    if (channel=='mention' and event.get('conversation_kind')=='direct'
            and sender==cfg.get('self_open_id') and not (cfg.get('owner_self_mentions_enabled') or cfg.get('global_dialogue_enabled'))):
        return False
    if owner_mention(cfg,event):return True
    if cfg.get('global_dialogue_enabled') is True:
        if event.get('message_id') and event.get('conversation_id'):
            return channel in ('direct','mention') and (
                not mentions_only(cfg) or manual or kind == MENTION or
                (kind == DIRECT and (sender in allowlisted_direct_senders(cfg) or owner_direct(cfg,event))))
        # A workbench target may be a saved contact with no inbound message.
        if not (allow_configured_contact and channel=='direct' and not event.get('message_id')):
            return False
    if channel=='direct' and sender==cfg.get('self_open_id') and event.get('conversation_id')!=cfg.get('self_test_conversation_id'):
        return False
    if channel == 'mention' and 'group_allowlist' in cfg:
        return bool(event.get('conversation_id')) and event['conversation_id'] in {g['conversation_id'] for g in cfg['group_allowlist']}
    return channel in ('direct', 'mention') and sender in {p['open_id'] for p in cfg['allowlist']}


def require_event(cfg, event, *, allow_configured_contact=False, manual=False):
    if not event_allowed(cfg, event, allow_configured_contact=allow_configured_contact, manual=manual):
        raise RepliesPaused('收件人或会话超出当前授权范围；未提交操作')


def require_scope(cfg, scope, store=None):
    cfg = current(cfg)
    if cfg.get('global_dialogue_enabled') is True and scope.startswith(('direct:','group:')):return
    if scope.startswith('direct:') and scope[7:] not in {p['open_id'] for p in cfg['allowlist']}:
        raise RepliesPaused('此人员已移出白名单')
    if scope.startswith('group:') and 'group_allowlist' in cfg and scope[6:] not in {g['conversation_id'] for g in cfg['group_allowlist']}:
        # An owner mention authorizes this source-bound conversation, never
        # permanent membership in the ordinary group allowlist.
        if store is not None and cfg.get('owner_self_mentions_enabled'):
            with store.lock:
                rows=store.db.execute("SELECT payload FROM inbox WHERE conversation=? AND sender=? AND json_extract(payload,'$.type')='user_im_message_receive_at' ORDER BY received DESC LIMIT 1",(scope[6:],cfg.get('self_open_id'))).fetchall()
            if any(owner_mention(cfg,json.loads(r[0])) for r in rows):return
        raise RepliesPaused('此群已移出白名单')


def sql(cfg, *, verified_only=True, manual=False):
    cfg = current(cfg)
    source_filter,identity_params=sender_filter(cfg,intake=not verified_only)
    if verified_only and cfg.get('_verify_dingtalk_senders'):
        source_filter+=" AND (json_extract(payload,'$.sender_identity')=? OR sender=?)"
        identity_params.extend((VERIFIED_SENDER,cfg.get('self_open_id','')))
    if cfg.get('global_dialogue_enabled') is True:
        if mentions_only(cfg) and not manual:
            people = allowlisted_direct_senders(cfg)
            listed = 'sender IN (' + ','.join('?' for _ in people) + ')' if people else '0'
            source_filter += (" AND (json_extract(payload,'$.type')=? OR "
                              "(json_extract(payload,'$.type')=? AND json_extract(payload,'$.channel')='direct' "
                              "AND (" + listed + " OR (sender=? AND conversation=?))))")
            identity_params.extend((MENTION,DIRECT,*people,cfg.get('self_open_id') or None,cfg.get('self_test_conversation_id') or None))
        return ("json_extract(payload,'$.channel') IN ('direct','mention') AND sender!='' "
                "AND COALESCE(json_extract(payload,'$.message_id'),'')!='' AND conversation!='' "
                "AND "+source_filter), identity_params
    people = [p['open_id'] for p in cfg['allowlist']]
    people_expr = 'sender IN (' + ','.join('?' for _ in people) + ')' if people else '0'
    if 'group_allowlist' not in cfg:
        expression,params=people_expr,people
    else:
        groups = [g['conversation_id'] for g in cfg['group_allowlist']]
        group_expr = 'conversation IN (' + ','.join('?' for _ in groups) + ')' if groups else '0'
        expression="((json_extract(payload,'$.channel')='direct' AND " + people_expr + ") OR (json_extract(payload,'$.channel')='mention' AND " + group_expr + '))'
        params=people+groups
    if cfg.get('owner_self_mentions_enabled') and cfg.get('self_open_id'):
        expression='('+expression+" OR (json_extract(payload,'$.channel')='mention' AND json_extract(payload,'$.type')='user_im_message_receive_at' AND sender=? AND COALESCE(json_extract(payload,'$.message_id'),'')!='' AND conversation!=''))"
        params=params+[cfg['self_open_id']]
    if not cfg.get('owner_self_mentions_enabled'):
        expression="("+expression+") AND NOT (json_extract(payload,'$.channel')='mention' AND COALESCE(json_extract(payload,'$.conversation_kind'),'')='direct' AND sender=?)"
        params=params+[cfg.get('self_open_id','')]
    return "("+expression+") AND "+source_filter,params+identity_params
