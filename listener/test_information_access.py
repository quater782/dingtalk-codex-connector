import datetime as dt
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock,patch

import audience_scope
import codex_approvals
import codex_settings
from conversations import Conversation,ConversationEngine,tool_specs
import information_access as access
import input_revision
import remote_approvals
import twin_listener as app
from reply_control import RepliesPaused


class Disclosure(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.folder=Path(self.tmp.name);self.store=app.Store(self.folder)
        self.cfg={'profile':'corp:owner','self_user_id':'owner','self_open_id':'self','self_test_conversation_id':'self-chat',
            'allowlist':[{'name':'本人','open_id':'self','user_id':'owner','self_test':True},{'name':'可信同事','open_id':'friend','user_id':'friend'}],
            'group_allowlist':[],'global_dialogue_enabled':True,'mode':'draft_only','processing_enabled':True,
            'model':'test-model','reasoning_effort':'medium',
            'debounce_seconds':0,'max_reply_age_seconds':3600,'owner_skill_name':'personal-twin',
            'owner_skill_path':str(self.folder/'SKILL.md')}
        (self.folder/'SKILL.md').write_text('OWNER-BEHAVIOUR-SKILL',encoding='utf-8')
        self.owner=app.Supervisor(self.cfg,self.store,Mock());self.server=Mock()
        self.server.call.return_value={'thread':{'id':'thread'},'turn':{'id':'turn'}}
        self.engine=ConversationEngine(self.owner,server_factory=lambda *a:self.server)
        self.event={'type':app.DIRECT,'sender_open_dingtalk_id':'visitor','sender_name':'咨询者',
            'message_id':'q1','conversation_id':'visitor-chat','content':'这个项目的预算和人员情况怎样？'}
    def tearDown(self):
        self.owner.stop.set();self.engine.close();self.store.db.close();self.tmp.cleanup()
    def session(self,event=None):
        event=event or self.event;self.assertTrue(self.store.accept(event,self.cfg,event['type']))
        channel='group:'+event['conversation_id'] if event['type']==app.MENTION else 'direct:'+event['sender_open_dingtalk_id']
        s=Conversation(self.engine,channel);s.job=self.folder/'job';s.job.mkdir(exist_ok=True)
        s.claim();s.fed=len(s.batch);s.input_revision=s.claimed_revision;s.turn_id='turn';s.configure_access_context()
        return s
    def request(self,s):
        result=access.request(s,{'reason':'提供本项目的汇总预算与人员分工','sources':['项目文档','预算系统']})
        self.store.finish(s.batch,{'decision':'awaiting_information'})
        return json.loads((self.folder/'information-requests'/(result['request_id']+'.json')).read_text(encoding='utf-8'))
    def decide(self,item,**overrides):
        app.write_json(self.folder/'information-responses'/(item['id']+'.json'),{'id':item['id'],'scope':item['scope'],
            'turn_id':item['turn_id'],'source':'desktop_popup','decision':'accept',**overrides})
        access.reconcile(self.store,self.cfg)
    def test_new_release_never_resumes_an_older_dialogue(self):
        s=self.session()
        for access_type in ('owner','public','trusted'):
            with self.subTest(access=access_type),patch.object(access,'context',return_value=access_type):
                with patch('conversations.VERSION','previous'):
                    s.configure_access_context()
                    previous=s.scope
                    s.thread_id='legacy'
                    with self.store.db:
                        self.store.db.execute('INSERT INTO dialogue_sessions VALUES(?,?,?)',(previous,'legacy',time.time()))
                s.configure_access_context()
                self.assertNotEqual(previous,s.scope)
                self.assertIsNone(s.thread_id)
        s.configure_access_context()
        s.ensure_thread()
        calls=[c.args[0] for c in self.server.call.call_args_list]
        self.assertIn('thread/start',calls)
        self.assertNotIn('thread/resume',calls)
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM dialogue_sessions WHERE thread_id='legacy'").fetchone()[0],3)

    def test_same_release_session_gets_current_reasoning_before_next_turn(self):
        s=self.session()
        with self.store.db:
            self.store.db.execute('INSERT INTO dialogue_sessions VALUES(?,?,?)',(s.scope,'thread',time.time()))
        self.server.resume_options.return_value={}
        s.ensure_thread()
        s.start_turn()
        calls=self.server.call.call_args_list
        methods=[c.args[0] for c in calls]
        self.assertNotIn('thread/start',methods)
        self.assertLess(methods.index('thread/resume'),methods.index('thread/settings/update'))
        self.assertLess(methods.index('thread/settings/update'),methods.index('turn/start'))
        turn=calls[methods.index('turn/start')].args[1]
        self.assertEqual(turn['threadId'],'thread')
        self.assertIn(access.PUBLIC_POLICY,turn['collaborationMode']['settings']['developer_instructions'])
        self.assertIn(access.PUBLIC_POLICY,turn['input'][0]['text'])

    def test_public_tools_context_and_native_execution_are_isolated(self):
        s=self.session();self.assertEqual(s.access_context,'public')
        names={t['name'] for t in tool_specs(True,True,s.request_config())};self.assertEqual(names,access.PUBLIC_TOOLS)
        settings=codex_settings.runtime_config(s.request_config())
        self.assertFalse(settings['features']['shell_tool']);self.assertFalse(settings['features']['apps'])
        self.assertTrue(all(p['enabled'] is False for p in settings['skills']['config']))
        s.ensure_thread()
        self.assertTrue(s.skill_pending)
        args=next(call.args[1] for call in self.server.call.call_args_list if call.args[0]=='thread/start')
        policy=next(c.args[1] for c in self.server.call.call_args_list if c.args[0]=='thread/settings/update')
        self.assertNotIn('用户甲',str(policy));self.assertNotIn('PRIVATE-OWNER',str(policy))
        with patch('owner_context.pending',wraps=__import__('owner_context').pending) as pending:
            s.start_turn()
            pending.assert_called_once_with(self.store,self.cfg,s.key,0,'visitor-chat')
        self.assertEqual(self.server.call.call_args.args[1]['input'][-1],s.owner_skill_input())
        self.assertIn('OWNER-BEHAVIOUR-SKILL',self.server.call.call_args.args[1]['input'][-1]['text'])
        self.assertFalse(s.skill_pending)
        s.turn_ready.set();self.engine.by_thread['thread']=s
        with patch.object(self.engine,'invoke_tool') as invoke:
            with self.assertRaisesRegex(ValueError,'未调用查询'):
                self.engine.handle_tool({'threadId':'thread','turnId':'turn','tool':'dws_read','arguments':{'args':['doc','+search']}})
            invoke.assert_not_called()
        with patch.object(remote_approvals,'notify') as notify:
            reply=self.engine.handle_tool({'threadId':'thread','turnId':'turn','requestMethod':'item/commandExecution/requestApproval'})
            self.assertEqual(reply,{'decision':'decline'});notify.assert_not_called()
    def test_shared_card_arriving_during_public_reply_reaches_model_before_send(self):
        question = {**self.event, 'create_time':'2026-11-23 19:33:08', 'content':'有费用类型的文档吗？'}
        self.cfg['mode']='auto_reply'
        s=self.session(question)
        s.thread_id='thread'
        url='https://alidocs.dingtalk.com/i/nodes/fixture'
        card={'senderId':'self','messageId':'card','conversationId':'visitor-chat',
              'createTime':'2026-11-23 19:34:20','text':'预算规则\\n'+url}
        history={'messages':[{**card,'messageId':'echo','messageAiSendFlag':'DWS','text':'机器回复'},card]}
        with patch.object(app,'run_dws',return_value=history),patch.object(self.engine.delivery,'submit',return_value={'decision':'sent'}) as send:
            old={'turn':'turn','revision':s.input_revision}
            with self.assertRaises(input_revision.NewerInput):
                s.send({'reply_to_message_id':'q1','text':'不确定有没有文档'},context=old)
            send.assert_not_called()
            s.steer()
            prompt=self.server.call.call_args.args[1]['input'][0]['text']
            self.assertIn(url,prompt)
            self.assertIn('仅同步对话上下文',prompt)
            self.assertNotIn('机器回复',prompt)
            with self.assertRaises(input_revision.NewerInput):
                s.send({'reply_to_message_id':'q1','text':'迟到的旧稿'},context=old)
            s.send({'reply_to_message_id':'q1','text':'刚发的预算规则可以先看，供应商范围再核对。'})
            send.assert_called_once()
            self.assertEqual(self.store.db.execute('SELECT COUNT(*) FROM owner_context').fetchone()[0],1)
        with patch.object(app,'run_dws',return_value={'messages':[{**card,'conversationId':'other'}]}):
            with self.assertRaisesRegex(ValueError,'当前会话'):
                s.history({'limit':2})
        self.assertEqual(access.context(s),'public')
        with self.assertRaises(ValueError):s.source({'reply_to_message_id':'card'})

    def test_exact_approval_resumes_original_question_in_separate_history(self):
        s=self.session();public_scope=s.scope;item=self.request(s)
        self.assertIsNone(access.grant(s));self.assertEqual(self.store.rows()[0]['status'],'awaiting_information')
        self.decide(item);self.assertEqual(self.store.rows()[0]['status'],'pending')
        self.assertFalse(access.grant(s)['third_party_details']);s.configure_access_context()
        self.assertNotEqual(public_scope,s.scope);self.assertEqual(s.access_context,'grant:'+item['id'])
        s.ensure_allowed();s.ensure_thread();self.assertTrue(s.skill_pending)

    def test_fast_decision_waits_for_requesting_turn_and_resumes_exactly_once(self):
        s=self.session()
        result=access.request(s,{'reason':'查询本人预算','sources':['预算系统']})
        path=self.folder/'information-requests'/(result['request_id']+'.json')
        item=json.loads(path.read_text(encoding='utf-8'))
        self.decide(item)
        self.assertEqual(self.store.rows()[0]['status'],'processing')
        self.assertEqual(json.loads(path.read_text(encoding='utf-8'))['state'],'pending')
        s.finish('等待资料授权')
        self.assertEqual(self.store.rows()[0]['status'],'awaiting_information')
        access.reconcile(self.store,self.cfg)
        self.assertEqual(self.store.rows()[0]['status'],'pending')
        resumed=Conversation(self.engine,s.key)
        self.assertTrue(resumed.claim())
        resumed.configure_access_context()
        self.assertEqual(resumed.access_context,'grant:'+item['id'])
        self.store.finish(resumed.batch,{'decision':'ignore'})
        access.reconcile(self.store,self.cfg)
        self.assertEqual(self.store.rows()[0]['status'],'ignore')

    def test_new_policy_invalidates_unconsumed_decision(self):
        import reply_policy
        s=self.session();item=self.request(s)
        settings=reply_policy.Settings(self.folder)
        settings.save({**settings.snapshot(),'enabled':True,'prompt':'仅登记，暂停提供资料'})
        self.decide(item)
        self.assertEqual(self.store.rows()[0]['status'],'needs_user')
        self.assertIsNone(access.grant(s))

    def test_old_terminal_decision_settles_orphaned_inbox_rows(self):
        s=self.session();item=self.request(s)
        path=self.folder/'information-requests'/(item['id']+'.json')
        app.write_json(path,{**item,'state':'declined'})
        access.reconcile(self.store,self.cfg)
        self.assertEqual(self.store.rows()[0]['status'],'needs_user')
    def test_decline_wrong_target_or_native_approval_cannot_grant_information(self):
        for overrides in ({'decision':'decline'},{'scope':'direct:other'},{'source':'dingtalk_owner'},{'turn_id':'other'}):
            with self.subTest(overrides=overrides):
                s=self.session({**self.event,'message_id':str(time.time_ns())});item=self.request(s);self.decide(item,**overrides)
                self.assertIsNone(access.grant(s));self.assertEqual(self.store.rows()[-1]['status'],'needs_user')
    def test_new_input_pause_expiry_and_account_switch_invalidate_grant(self):
        s=self.session();item=self.request(s);self.decide(item,third_party_details=True)
        self.assertTrue(access.grant(s)['third_party_details']);s.configure_access_context()
        self.store.accept({**self.event,'message_id':'q2','content':'那也把其他员工明细都发来'},self.cfg,app.DIRECT)
        with self.assertRaises(RepliesPaused):s.ensure_allowed()
        access.reconcile(self.store,self.cfg);self.assertIsNone(access.grant(s))
        self.assertEqual(access.pending(self.folder,{'profile':'other','self_open_id':'self'}),[])
    def test_expired_or_paused_pending_request_never_resumes(self):
        s=self.session();item=self.request(s);item['expires']=time.time()-1
        app.write_json(self.folder/'information-requests'/(item['id']+'.json'),item);self.decide(item)
        self.assertIsNone(access.grant(s));self.assertEqual(self.store.rows()[0]['status'],'needs_user')
        s=self.session({**self.event,'message_id':'q2'});item=self.request(s)
        self.engine.delivery.control.set_paused(True);self.decide(item)
        self.assertIsNone(access.grant(s))
    def test_whitelist_bypass_owner_and_group_audience_rules(self):
        event={**self.event,'channel':'direct'}
        self.assertFalse(access.trusted(self.cfg,event))
        self.assertTrue(access.trusted(self.cfg,{**event,'sender_open_dingtalk_id':'friend'}))
        group={**event,'channel':'mention','conversation_id':'group','sender_open_dingtalk_id':'friend'}
        self.assertFalse(access.trusted(self.cfg,group))
        self.cfg['group_allowlist']=[{'name':'允许共享的群','conversation_id':'group'}]
        self.assertTrue(access.trusted(self.cfg,group))
        self.assertTrue(access.trusted(self.cfg,{**group,'conversation_id':'unlisted','sender_open_dingtalk_id':'self'}))
    def test_global_admission_matches_sql_and_echo_never_enters(self):
        self.cfg['global_dialogue_enabled']=False
        self.assertFalse(self.store.accept(self.event,self.cfg,app.DIRECT))
        self.cfg['global_dialogue_enabled']=True;s=self.session()
        self.assertEqual(input_revision.latest(self.store,self.cfg,s.key),'1')
        self.assertFalse(self.store.accept({**self.event,'message_id':'echo','messageAiSendFlag':'DWS'},self.cfg,app.DIRECT))
        self.cfg['global_dialogue_enabled']=False
        self.assertEqual(input_revision.latest(self.store,self.cfg,s.key),'0')
        with self.assertRaises(RepliesPaused):s.ensure_allowed()

    def test_global_workbench_speaks_to_the_same_public_chats_as_intake(self):
        self.cfg.update(allowlist=[], group_allowlist=[], send_authorized=True)
        self.owner.engine = self.engine
        for event, scope, target_flag, target in (
            (self.event, 'direct:visitor', '--open-dingtalk-id', 'visitor'),
            ({**self.event, 'type':app.MENTION, 'conversation_id':'outside-group'},
             'group:outside-group', '--group', 'outside-group'),
        ):
            with self.subTest(scope=scope):
                self.assertTrue(self.store.accept(event, self.cfg, event['type']))
                ident = 'd' * 32 if target_flag == '--group' else 'e' * 32
                action = {'id':ident, 'action':'proactive', 'scope':scope, 'text':'打个招呼'}
                app.write_json(self.folder/'actions'/(ident+'.json'), action)
                with patch.object(self.engine.pool, 'submit'):
                    self.owner.actions()
                receipt = json.loads((self.folder/'action-results'/(ident+'.json')).read_text(encoding='utf-8'))
                self.assertEqual(receipt['state'], 'generating', receipt.get('reason'))
                session = self.engine.sessions[scope]
                session.batch = [session.proactive_request['row']]
                session.configure_access_context()
                self.assertEqual(session.access_context, 'public')
                session.thread_id, session.turn_id, session.job = scope, ident, self.folder
                run = Mock(side_effect=[{'messageId':'out'}, {'messages':[{
                    'messageId':'out', 'conversationId':event['conversation_id'], 'senderId':'self', 'text':'你好'}]}])
                self.engine.delivery.run_dws = run
                result = session.send({'reply_to_message_id':event['message_id'], 'text':'你好'}, wait=True)
                self.assertEqual(result['decision'], 'sent')
                send, readback = [c.args[0] for c in run.call_args_list]
                self.assertEqual(send[1], '+messages-send')
                self.assertEqual(send[send.index(target_flag)+1], target)
                self.assertEqual(readback[readback.index(target_flag)+1], target)

    def test_disclosure_resumes_only_the_owner_action_that_requested_it(self):
        incoming=self.session()
        original=self.request(incoming)
        self.decide(original)
        self.store.finish(incoming.batch,{'decision':'ignore'})
        ident='a'*32
        with patch.object(self.engine.pool,'submit') as submit:
            self.engine.start_proactive(ident,incoming.key,'向这位联系人介绍项目')
            active=self.engine.sessions[incoming.key]
            active.job=self.folder
            active.batch=[active.proactive_request['row']]
            active.configure_access_context()
            self.assertEqual(active.access_context,'public')
            approval=access.request(active,{'reason':'分享项目','sources':['项目说明']})
            item=json.loads((self.folder/'information-requests'/(approval['request_id']+'.json')).read_text(encoding='utf-8'))
            self.assertEqual(item['question'],active.proactive_request['text'])
            active.finish('等待资料授权')
            self.decide(item)
            self.engine.active.clear()
            self.engine.tick()
            self.engine.tick()
            self.assertEqual(submit.call_count,2)
            self.assertEqual(self.store.rows()[0]['status'],'ignore')
            active.batch=[active.proactive_request['row']]
            active.configure_access_context()
            self.assertEqual(active.access_context,'grant:'+item['id'])
            self.assertNotEqual(active.access_context,'grant:'+original['id'])
    def test_approval_reuse_requires_same_original_question(self):
        s=self.session();a=access.request(s,{'reason':'汇总','sources':['预算']});b=access.request(s,{'reason':'汇总','sources':['预算']})
        self.assertEqual(a['request_id'],b['request_id']);self.assertEqual(len(access.pending(self.folder,self.cfg)),1)
        self.store.accept({**self.event,'message_id':'q2','content':'另一项目'},self.cfg,app.DIRECT);s.claim()
        c=access.request(s,{'reason':'另一项目汇总','sources':['预算']});self.assertNotEqual(a['request_id'],c['request_id'])


class NativeApproval(unittest.TestCase):
    setUp=Disclosure.setUp
    tearDown=Disclosure.tearDown
    session=Disclosure.session
    def native_item(self,s):
        now=time.time();return {'id':'12345678'+'0'*24,'short_code':'12345678','native':True,'method':'item/commandExecution/requestApproval',
            'state':'pending','profile':self.cfg['profile'],'scope':s.key,'turn_id':'turn','created':now,'expires':now+180,
            'reason':'隔离执行测试','command':'Write-Output 42','approval_scope':'仅本次操作','input_revision':s.input_revision,
            'reply_generation':s.reply_generation,'scope_generation':s.scope_generation}
    def test_native_notification_always_targets_owner_and_readback(self):
        s=self.session({**self.event,'sender_open_dingtalk_id':'friend'});item=self.native_item(s);sent={};calls=[]
        def dws(args,cfg,timeout,**kwargs):
            calls.append(args)
            if args[:2]==['chat','+messages-send']:
                sent['text']=args[args.index('--text')+1]
                with kwargs['launch_guard']():pass
                return {'messageId':'approval-message'}
            return {'messages':[{'messageId':'approval-message','senderId':'self','conversationId':'self-chat','text':sent['text']}]}
        with patch.object(app,'run_dws',side_effect=dws):remote_approvals.notify_native(s,item)
        self.assertTrue(item['remote_notified']);self.assertIn('分钟内有效',sent['text'])
        self.assertTrue(all(args[args.index('--open-dingtalk-id')+1]=='self' for args in calls))
        self.assertNotIn('visitor-chat',sent['text'])
        reply={'type':app.DIRECT,'sender_open_dingtalk_id':'self','conversation_id':'self-chat','message_id':'approve',
            'content':'批准 12345678','create_time':dt.datetime.now(dt.timezone.utc).isoformat()}
        self.assertFalse(remote_approvals.consume(self.store,self.cfg,{**reply,'sender_open_dingtalk_id':'friend'}))
        self.assertTrue(remote_approvals.consume(self.store,self.cfg,reply))
        answer=json.loads((self.folder/'codex-approval-responses'/(item['id']+'.json')).read_text())
        self.assertEqual(answer['source'],'dingtalk_owner');self.assertEqual(input_revision.latest(self.store,self.cfg,s.key),s.input_revision)
        self.assertTrue(remote_approvals.consume(self.store,self.cfg,reply))
    def test_long_preview_must_deliver_full_file_before_code(self):
        s=self.session({**self.event,'sender_open_dingtalk_id':'friend'});item=self.native_item(s);item['command']='long-command '*300
        calls=[]
        def dws(args,*a,**kw):
            calls.append(args)
            if '--file' in args:return {'messageId':'file-mid'}
            return {'messages':[]}
        with patch.object(app,'run_dws',side_effect=dws):remote_approvals.notify_native(s,item)
        self.assertFalse(item['remote_notified']);self.assertFalse(any('--text' in args for args in calls))
        self.assertIn(item['command'],(self.folder/'approval-previews'/(item['id']+'.txt')).read_text(encoding='utf-8'))

    def test_asynchronous_native_receipt_is_queried_without_resending(self):
        s=self.session({**self.event,'sender_open_dingtalk_id':'friend'});item=self.native_item(s);calls=[];body={}
        def dws(args,*a,**kw):
            calls.append(args)
            if '+messages-send' in args:body['text']=args[args.index('--text')+1];return {'openTaskId':'async-task'}
            if '+messages-query-send-status' in args:return {'messageId':'confirmed-mid'}
            return {'messages':[{'messageId':'confirmed-mid','conversationId':'self-chat','senderId':'self','text':body['text']}]}
        with patch.object(app,'run_dws',side_effect=dws):remote_approvals.notify_native(s,item)
        self.assertTrue(item['remote_notified']);self.assertEqual(item['remote_task_id'],'async-task')
        self.assertEqual(sum('+messages-send' in args for args in calls),1)

    def test_native_execution_accepts_desktop_or_verified_owner_dws(self):
        s=self.session({**self.event,'sender_open_dingtalk_id':'friend'})
        def answer(source,verified=True,digest='verified-preview'):
            def notify(session,item,**kwargs):
                item.update(remote_notified=verified,preview_sha256='verified-preview')
                app.write_json(self.folder/'codex-approval-responses'/(item['id']+'.json'),
                    {'id':item['id'],'scope':item['scope'],'turn_id':item['turn_id'],
                     'decision':'accept','source':source,'preview_sha256':digest})
            with patch.object(remote_approvals,'notify',side_effect=notify):
                return codex_approvals.request(s,{'requestMethod':'item/commandExecution/requestApproval',
                    'turnId':s.turn_id,'command':'Write-Output 42'},timeout=1,native=True)
        self.assertEqual(answer('desktop_popup',verified=False,digest=None),{'decision':'accept'})
        self.assertEqual(answer('dingtalk_owner'),{'decision':'accept'})
        self.assertEqual(answer('dingtalk_owner',verified=False),{'decision':'decline'})
        self.assertEqual(answer('dingtalk_owner',digest='wrong'),{'decision':'decline'})
        self.assertEqual(answer('ordinary_chat'),{'decision':'decline'})

    def test_desktop_does_not_wait_for_dws_and_late_notification_cannot_reopen_request(self):
        s=self.session({**self.event,'sender_open_dingtalk_id':'friend'})
        release=threading.Event();finished=threading.Event();ids=[]
        def notify(session,item,*,publish):
            ids.append(item['id'])
            codex_approvals.record_response(self.folder,{'id':item['id'],'scope':item['scope'],
                'turn_id':item['turn_id'],'decision':'accept','source':'desktop_popup'})
            release.wait(3)
            item.update(remote_notified=False,remote_notification_state='unknown')
            publish(item);finished.set()
        try:
            with patch.object(remote_approvals,'notify',side_effect=notify):
                result=codex_approvals.request(s,{'requestMethod':'item/commandExecution/requestApproval',
                    'turnId':s.turn_id,'command':'Write-Output 42'},timeout=1,native=True)
                self.assertEqual(result,{'decision':'accept'})
                self.assertFalse(finished.is_set())
                release.set();self.assertTrue(finished.wait(2))
                deadline=time.monotonic()+2
                while any(t.name=='approval-notify-'+ids[0][:8] for t in threading.enumerate()) and time.monotonic()<deadline:time.sleep(.01)
            item=json.loads((self.folder/'codex-approvals'/(ids[0]+'.json')).read_text())
            self.assertEqual(item['state'],'accepted');self.assertEqual(codex_approvals.pending(self.folder),[])
        finally:release.set();finished.wait(2)

    def test_desktop_decision_cancels_notification_before_send_launch(self):
        s=self.session({**self.event,'sender_open_dingtalk_id':'friend'});item=self.native_item(s)
        codex_approvals.record_response(self.folder,{'id':item['id'],'scope':s.key,'turn_id':'turn',
            'decision':'decline','source':'desktop_popup'})
        sent=[]
        def dws(args,*a,**kwargs):
            with kwargs['launch_guard']():sent.append(args)
        with patch.object(app,'run_dws',side_effect=dws):remote_approvals.notify_native(s,item)
        self.assertEqual(sent,[]);self.assertFalse(item['remote_notified'])


if __name__=='__main__':unittest.main()
