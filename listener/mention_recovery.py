"""Bounded recovery on startup/reconnect only; never replaces event receiving."""
import datetime as dt
import hashlib
import audience_scope
import json
import time


def recover(store, cfg, run_dws, stopped=lambda: False):
    with store.lock:
        groups=[r[0] for r in store.db.execute("SELECT DISTINCT conversation FROM inbox WHERE json_extract(payload,'$.channel')='mention' LIMIT 10")]
    live=audience_scope.current(cfg)
    if 'group_allowlist' in live:
        kept=[]
        for cid in groups:
            try:audience_scope.require_scope(live,'group:'+cid,store);kept.append(cid)
            except ValueError:pass
        groups=kept
    count=0;review=0;partial=False;checked=0
    deadline=time.monotonic()+60
    allowed={p['open_id'] for p in cfg['allowlist']}
    cutoff=time.time()-86400
    for cid in groups:
        if stopped():break
        if time.monotonic()>=deadline:partial=True;break
        checked+=1
        # The server's @me predicate proves addressing; display names/text do
        # not. The history query independently supplies exact sender identity.
        mentions=run_dws(['chat','+at-me','--group',cid,'--days','1','--limit','50','--no-reactions'],cfg,20)
        if mentions.get('failures') or mentions.get('failedCount') or not isinstance(mentions.get('messages'),list):
            raise ValueError('断线群 @补查失败；没有根据普通群消息推测 @目标。')
        partial=partial or bool(mentions.get('hasMore') or mentions.get('partial') or mentions.get('complete') is False)
        ids={m.get('messageId') for m in mentions['messages'] if m.get('conversationId')==cid and m.get('messageId')}
        if not ids:continue
        if stopped():break
        history=run_dws(['chat','+chat-messages','--group',cid,'--limit','50','--no-reactions'],cfg,20)
        if history.get('failures') or history.get('failedCount') or not isinstance(history.get('messages'),list):
            raise ValueError('断线群 @消息身份核验失败；来信未自动回复。')
        matched=set()
        for message in reversed(history['messages']):
            if stopped():break
            mid=message.get('messageId')
            if mid not in ids or message.get('conversationId')!=cid:continue
            matched.add(mid)
            candidate={'type':'user_im_message_receive_at','channel':'mention','message_id':mid,'conversation_id':cid,
                       'sender_open_dingtalk_id':message.get('senderId'),'messageAiSendFlag':message.get('messageAiSendFlag')}
            if not audience_scope.event_allowed(cfg,candidate,intake=True):continue
            try:stamp=dt.datetime.fromisoformat(message['createTime']).timestamp()
            except (KeyError,ValueError,TypeError):raise ValueError('断线群消息时间无法核验。')
            if not cutoff<=stamp<=time.time()+300:continue
            from chat_context import cached_group
            info=cached_group(store,cid)
            event={**candidate,
                   'content':message.get('text',''),'create_time':message['createTime'],
                   'event_time':int(stamp*1000),'sender_open_dingtalk_id':message['senderId'],
                   'conversation_kind':'direct' if info.get('single_chat') else 'group','conversation_title':info.get('title'),
                   'quoted_message':message.get('quotedMessage'),'forward_messages':message.get('forwarded')}
            if info.get('single_chat') and live.get('global_dialogue_enabled') is True and message['senderId']!=live.get('self_open_id'):
                event['channel']='direct'
            old=time.time()-stamp>cfg.get('max_reply_age_seconds',3600)
            # Keep insertion and the stale-message decision in one lock so an
            # active model worker cannot grab an old message between the two.
            with store.lock,store.db:
                if not store.accept(event,cfg,'user_im_message_receive_at'):continue
                key=hashlib.sha256((cfg['profile']+'\0'+cid+'\0'+mid).encode()).hexdigest()
                store.db.execute('UPDATE inbox SET received=? WHERE key=?',(stamp,key))
                if old:
                    reason='断线补查找回的群 @消息（'+message['createTime']+'）；已超过自动回复时限，请本人决定是否补答。'
                    result={'decision':'needs_user','reason':reason,'reply_draft':''}
                    store.finish([{'key':key}],result);review+=1
                count+=1
        partial=partial or bool(mentions.get('hasMore') or mentions.get('partial') or (ids-matched))
    return {'recovered':count,'needs_owner':review,'partial':partial,'groups_checked':checked}
