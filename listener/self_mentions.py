"""Verify owner-authored messages and recover exact @ routes from DingTalk."""
import json
import time
import datetime as dt
import hashlib
import audience_scope


def read_owner_message(cfg,event,run_dws,verified_message=None):
    cid,mid=event['conversation_id'],event['message_id']
    data=({'messages':[verified_message]} if verified_message is not None else
          run_dws(['chat','+messages-mget','--msg-ids',mid,'--no-reactions','--no-threads'],cfg,35))
    messages=data.get('messages')
    if (not isinstance(messages,list) or data.get('partial') or data.get('failures')
            or data.get('failedCount') or data.get('success') is False):
        raise ValueError('本人消息读取不完整，未触发自动回复')
    matches=[m for m in messages if isinstance(m,dict) and m.get('messageId')==mid and m.get('conversationId')==cid
             and m.get('senderId')==cfg['self_open_id']]
    if len(matches)!=1:raise ValueError('本人消息的会话或发送人无法核实，未触发自动回复')
    return matches[0]


def prepare(store,cfg,event,run_dws,verified_message=None):
    if not audience_scope.owner_mention(audience_scope.current(cfg),event):return event
    message=read_owner_message(cfg,event,run_dws,verified_message)
    if audience_scope.automated(message):return None
    return route(store,cfg,{**event,'messageAiSendFlag':message.get('messageAiSendFlag')},run_dws)


def route(store,cfg,event,run_dws):
    cid=event['conversation_id']
    # --group is the CLI's conversation-ID selector. Its user transport uses
    # openConversationId directly, including verified singleChat conversations.
    with store.lock:
        row=store.db.execute('SELECT data FROM group_context WHERE conversation=?',(cid,)).fetchone()
    cached=json.loads(row[0]) if row else {}
    if (cached.get('info_profile')==cfg['profile'] and cached.get('conversation_id')==cid
            and type(cached.get('single_chat')) is bool and 0<=time.time()-cached.get('info_at',0)<3600):
        single,title=cached['single_chat'],cached['title']
    else:
        data=run_dws(['chat','+conversation-info','--group',cid],cfg,35)
        info=(data.get('result') or {}).get('conversationInfo') or {}
        if data.get('success') is not True or info.get('openConversationId')!=cid or type(info.get('singleChat')) is not bool:
            raise ValueError('无法核实 @ 所在会话的类型，未触发自动回复')
        single=info['singleChat']
        title=info.get('title') or ('私聊' if single else '群聊')+' · '+cid
        with store.lock,store.db:
            row=store.db.execute('SELECT data FROM group_context WHERE conversation=?',(cid,)).fetchone()
            cached=json.loads(row[0]) if row else {}
            cached.update(conversation_id=cid,title=title,single_chat=single,info_at=time.time(),info_profile=cfg['profile'])
            store.db.execute('INSERT INTO group_context VALUES(?,?) ON CONFLICT(conversation) DO UPDATE SET data=excluded.data',
                             (cid,json.dumps(cached,ensure_ascii=False)))
    peer_direct=single and event['sender_open_dingtalk_id']!=cfg['self_open_id']
    return {**event,'channel':'direct' if peer_direct else 'mention',
            'conversation_kind':'direct' if single else 'group','conversation_title':title}


class IndexIntake:
    """Supplement missing private @ events with the server's @ index.

    No ordinary chat history is read. First use starts at activation, subsequent
    scans retain a bounded overlap and persist only message keys for deduplication.
    Actual identity/content always comes from an exact message-ID readback.
    """
    STATE_KEY='owner_self_mention_index_v1'

    def __init__(self,store,cfg,run_dws,clock=time.time):
        self.store,self.cfg,self.run_dws,self.clock=store,cfg,run_dws,clock
        with store.lock:
            row=store.db.execute('SELECT value FROM app_state WHERE key=?',(self.STATE_KEY,)).fetchone()
        state=json.loads(row[0]) if row else {}
        if state.get('profile')!=cfg['profile'] or state.get('owner')!=cfg['self_open_id']:
            state={'profile':cfg['profile'],'owner':cfg['self_open_id'],'since':clock(),'seen':{}}
        self.state=state
        self.save()

    def save(self):
        with self.store.lock,self.store.db:
            self.store.db.execute('INSERT INTO app_state VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value WHERE app_state.value<>excluded.value',
                (self.STATE_KEY,json.dumps(self.state,ensure_ascii=False)))

    def scan(self,stopped=lambda:False):
        cfg=audience_scope.current(self.cfg); now=self.clock()
        result={'state':'ready','checked_at':now,'accepted':0,'checked':0,'partial':False}
        peer_enabled=audience_scope.mentions_only(cfg)
        if not cfg.get('owner_self_mentions_enabled') and not peer_enabled:
            self.state.update(since=now,seen={});self.save()
            return {**result,'state':'disabled'}
        cutoff=max(float(self.state['since']),now-float(cfg.get('max_reply_age_seconds',3600)))
        self.state['seen']={key:stamp for key,stamp in self.state.get('seen',{}).items() if stamp>=cutoff}
        deadline=time.monotonic()+90
        cursor=None;candidates={}
        # The server does not promise global time ordering, so inspect all pages
        # within this bounded scan instead of stopping at the first old message.
        for page in range(3):
            if stopped() or time.monotonic()>=deadline:return {**result,'partial':True}
            args=['chat','+at-me','--days','1','--limit','100','--no-reactions']
            if cursor:args+=['--cursor',cursor]
            data=self.run_dws(args,cfg,min(35,max(1,deadline-time.monotonic())))
            if data.get('failures') or data.get('failedCount') or data.get('success') is False or not isinstance(data.get('messages'),list):
                raise ValueError('本人 @索引读取失败，未从普通聊天推测 @')
            result['partial']|=bool(data.get('partial') or data.get('complete') is False)
            for message in data['messages']:
                cid,mid=message.get('conversationId'),message.get('messageId')
                try:stamp=dt.datetime.fromisoformat(message['time'].replace('Z','+00:00')).timestamp()
                except (KeyError,ValueError,TypeError):result['partial']=True;continue
                if not cid or not mid or not cutoff<=stamp<=now+5:continue
                key=hashlib.sha256((cfg['profile']+'\0'+cid+'\0'+mid).encode()).hexdigest()
                if key not in self.state['seen']:candidates[key]=(stamp,cid,mid)
            if not data.get('hasMore'):break
            next_cursor=data.get('nextCursor')
            if not next_cursor or next_cursor==cursor:result['partial']=True;break
            cursor=next_cursor
        else:result['partial']=True
        for key,(stamp,cid,mid) in sorted(candidates.items(),key=lambda item:item[1][0]):
            if stopped() or time.monotonic()>=deadline or result['checked']>=12:
                result['partial']=True;break
            with self.store.lock:
                known=self.store.db.execute('SELECT 1 FROM inbox WHERE key=? UNION SELECT 1 FROM cleared_messages WHERE key=?',(key,key)).fetchone()
            if known:self.state['seen'][key]=stamp;continue
            result['checked']+=1
            data=self.run_dws(['chat','+messages-mget','--msg-ids',mid,'--no-reactions','--no-threads'],cfg,min(35,max(1,deadline-time.monotonic())))
            if data.get('partial') or data.get('complete') is False or data.get('failures') or data.get('failedCount') or data.get('success') is False:
                raise ValueError('本人 @索引消息回读不完整，下次重新核验')
            matches=[m for m in data.get('messages',[]) if m.get('messageId')==mid and m.get('conversationId')==cid]
            if len(matches)!=1:result['partial']=True;continue
            message=matches[0]
            if not message.get('senderId'):result['partial']=True;continue
            try:created=dt.datetime.fromisoformat(message['createTime'].replace('Z','+00:00')).timestamp()
            except (KeyError,ValueError,TypeError):result['partial']=True;continue
            if not cutoff<=created<=now+5:self.state['seen'][key]=stamp;continue
            is_owner=message['senderId']==cfg['self_open_id']
            live=audience_scope.current(cfg)
            allowed=(live.get('owner_self_mentions_enabled') if is_owner else
                     peer_enabled and audience_scope.mentions_only(live) and
                     created>=live.get('global_mentions_only_since',0))
            if not allowed or (is_owner and audience_scope.automated(message)):
                self.state['seen'][key]=stamp;continue
            event={'type':'user_im_message_receive_at','message_id':mid,'conversation_id':cid,
                   'sender_open_dingtalk_id':message['senderId'],'content':message.get('text',''),
                   'sender':message.get('sender'),'sendType':message.get('sendType'),
                   'messageAiSendFlag':message.get('messageAiSendFlag'),
                   'create_time':message['createTime'],'event_time':int(created*1000),
                   'quoted_message':message.get('quotedMessage'),'forward_messages':message.get('forwarded')}
            if audience_scope.automated(event,cfg,intake=True):
                self.state['seen'][key]=stamp;continue
            event=(prepare(self.store,live,event,self.run_dws,verified_message=message) if is_owner
                   else route(self.store,live,event,self.run_dws))
            if stopped():result['partial']=True;break
            live=audience_scope.current(cfg)
            if is_owner and not live.get('owner_self_mentions_enabled'):
                return {**result,'state':'disabled'}
            if not is_owner and (not audience_scope.mentions_only(live) or
                                 created<live.get('global_mentions_only_since',0) or
                                 event['channel']!='direct'):
                self.state['seen'][key]=stamp;continue
            if event is not None and self.store.accept(event,cfg,'user_im_message_receive_at'):
                result['accepted']+=1
                result['last_message_id']=mid
                result['last_conversation_id']=cid
            self.state['seen'][key]=stamp
        self.save()
        return result
