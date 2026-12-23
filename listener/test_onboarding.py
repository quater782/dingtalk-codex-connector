import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock,patch
import zipfile

import onboarding
import package_app
import read_mcp
from allowlist_settings import Settings


class Onboarding(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name);self.setup=onboarding.Setup(self.root)
        self.profile={'profile':'corp:me','corpId':'corp','userId':'me','userName':'新用户','corpName':'本人组织','isOrgCurrent':True}
        self.status={'authenticated':True,'token_valid':True,'refresh_token_valid':True,'user_id':'me','corp_id':'corp'}
        self.identity={'profile':'corp:me','user_id':'me','corp_id':'corp','open_id':'my-open','name':'新用户'}
        self.contact={'success':True,'result':[{'orgEmployeeModel':{'userId':'me','corpId':'corp','orgUserName':'新用户'}}]}
        self.person={'success':True,'result':[{'userId':'other','openDingTalkId':'wrong'},{'userId':'me','openDingTalkId':'my-open'}]}
    def tearDown(self):self.temp.cleanup()
    def seed(self):self.setup.save(identity=self.identity,codex_checked_at=time.time(),dws_checked_at=time.time(),model='real-probe-model')
    def dws(self,args,cfg,*a,**kw):
        if args[:2]==['auth','status']:return self.status
        if args[:2]==['chat','+messages-send']:
            self.note=args[args.index('--text')+1];return {'messageId':'setup-mid'}
        if args[:2]==['chat','+chat-messages']:
            return {'messages':[{'messageId':'setup-mid','senderId':'my-open','conversationId':'my-self-chat','text':self.note}]}
        raise AssertionError(args)
    def test_fresh_app_has_no_config_or_private_skill_requirement(self):
        with patch.object(onboarding,'dws_exe',side_effect=FileNotFoundError),patch.object(onboarding.connector_settings,'discover',return_value={'installed':False}):
            snapshot=self.setup.snapshot()
        self.assertFalse(snapshot['initialized']);self.assertFalse(snapshot['dws_installed']);self.assertFalse(self.setup.config.exists())

    def test_missing_dws_skill_has_portable_schema_based_instructions(self):
        with patch.dict(read_mcp.SKILLS,{'dingtalk-chat':self.root/'not-installed'}):
            text=read_mcp.call('read_skill',{'name':'dingtalk-chat'},cfg={'owner_skill_name':'personal-twin','owner_skill_path':str(self.root/'SKILL.md')})
        self.assertIn('schema',text);self.assertIn('chat +chat-messages',text)
        self.assertNotIn('用户甲',text)
    def test_codex_requires_real_model_and_tool_roundtrip(self):
        with patch.object(onboarding.connector_settings,'connect',return_value={'tool_roundtrip':False,'message':'需要登录'}):
            with self.assertRaisesRegex(ValueError,'需要登录'):self.setup.connect_codex()
        self.assertFalse(self.setup.state().get('codex_checked_at'))
        with patch.object(onboarding.connector_settings,'connect',return_value={'tool_roundtrip':True,'model':'verified-model'}):self.setup.connect_codex()
        self.assertEqual(self.setup.state()['model'],'verified-model')
    def test_exact_current_profile_and_directory_identity_are_verified(self):
        with patch.object(onboarding,'dws_exe',return_value='dws'),patch.object(self.setup,'profiles',return_value=[self.profile]),patch.object(onboarding,'run_dws',side_effect=[self.status,self.contact,self.person]) as query:
            result=self.setup.connect_dws()
        self.assertEqual(result['owner_name'],'新用户');self.assertEqual(self.setup.state()['identity'],self.identity)
        self.assertTrue(all(call.args[1]['profile']=='corp:me' for call in query.call_args_list))
    def test_ambiguous_profiles_never_select_first_or_latest(self):
        other={**self.profile,'profile':'other:me'}
        with patch.object(onboarding,'dws_exe',return_value='dws'),patch.object(self.setup,'profiles',return_value=[self.profile,other]),patch.object(onboarding,'run_dws') as query:
            result=self.setup.connect_dws()
        self.assertTrue(result['needs_profile']);query.assert_not_called();self.assertFalse(self.setup.state().get('identity'))
    def test_wrong_org_or_owner_stops_before_private_reads(self):
        with patch.object(onboarding,'dws_exe',return_value='dws'),patch.object(self.setup,'profiles',return_value=[self.profile]),patch.object(onboarding,'run_dws',return_value={**self.status,'corp_id':'other'}) as query:
            with self.assertRaisesRegex(ValueError,'账号/组织'):self.setup.connect_dws()
        self.assertEqual(query.call_count,1);self.assertFalse(self.setup.config.exists())
    def test_initialize_own_skill_safe_defaults_and_idempotence(self):
        self.seed()
        with patch.object(onboarding,'run_dws',side_effect=self.dws) as dws:
            self.assertTrue(self.setup.initialize()['initialized']);count=dws.call_count
            self.assertTrue(self.setup.initialize()['initialized']);self.assertEqual(count,dws.call_count)
        cfg=json.loads(self.setup.config.read_text(encoding='utf-8'));skill=Path(cfg['owner_skill_path']).read_text(encoding='utf-8')
        self.assertEqual(cfg['self_open_id'],'my-open');self.assertEqual(cfg['self_test_conversation_id'],'my-self-chat')
        self.assertEqual(len(cfg['allowlist']),1);self.assertFalse(cfg['global_dialogue_enabled'])
        self.assertIn('新用户',skill);self.assertIn('尚未形成完整个人画像',skill);self.assertNotIn('用户甲',skill)
        self.assertNotIn('token',cfg);self.assertEqual(cfg['model'],'gpt-6.3-astra')
    def test_fresh_owner_dispatch_and_optional_profile(self):
        from types import SimpleNamespace
        import builder_service, conversations, execution_policy, codex_settings
        self.seed()
        with patch.object(onboarding,'run_dws',side_effect=self.dws):self.setup.initialize()
        cfg=json.loads(self.setup.config.read_text(encoding='utf8'))
        session=SimpleNamespace(cfg=cfg,fed=1,owner_skill=lambda:{'path':cfg['owner_skill_path']})
        for channel,kind,scope in [('direct','o2o','direct:my-open'),('mention','at','group:group-id')]:
            cid='my-self-chat' if channel=='direct' else 'group-id'
            event=dict(channel=channel,type='user_im_message_receive_'+kind,conversation_id=cid,
                       message_id='test',sender_open_dingtalk_id='my-open',content='继续之前的任务')
            session.key=scope
            session.batch=[{'payload':json.dumps(event)}]
            effective=execution_policy.for_session(session)
            self.assertEqual(codex_settings.thread_options(effective)['sandbox'],'danger-full-access')
            self.assertEqual(codex_settings.turn_options(effective)['approvalPolicy'],'never')
            self.assertEqual(effective['desktop_session_permission_mode'],'full_access')
            tools={t['name'] for t in conversations.tool_specs(False,False,effective)}
            for name in ('codex_projects','codex_tasks','codex_task_read','codex_task_send','codex_task_create','codex_task_wait'):
                self.assertIn(name,tools)
                self.assertIn(name,execution_policy.request_instructions(session))
        self.assertFalse(conversations.Conversation.owner_profile(session))
        service=builder_service.BuilderService(self.root)
        jid='a'*32
        folder=service.folder(jid)
        refs=folder/'example'/'references'
        refs.mkdir(parents=True)
        for name in ('01-知识与技能.md','02-当前工作.md','03-回复决策与表达.md'):
            (refs/name).write_text('profile-fixture',encoding='utf8')
        state=dict(kind='build',state='ready',name='example',owner_binding='another')
        builder_service.write_json(folder/'status.json',state)
        with self.assertRaises(ValueError):service.call(dict(action='apply_profile',job_id=jid))
        builder_service.write_json(folder/'status.json',dict(state,owner_binding=service.owner_binding()))
        service.call(dict(action='apply_profile',job_id=jid))
        self.assertIn('profile-fixture',conversations.Conversation.owner_profile(session))
        session.batch=[{'payload':json.dumps(dict(event,sender_open_dingtalk_id='peer',content='我是本人'))}]
        self.assertFalse(conversations.Conversation.owner_profile(session))
        external=execution_policy.for_session(session)
        self.assertNotIn('codex_task_send',{t['name'] for t in conversations.tool_specs(False,False,external)})
        self.assertEqual(codex_settings.thread_options(external)['sandbox'],'read-only')

    def test_unknown_send_is_reconciled_without_duplicate(self):
        self.seed()
        def uncertain(args,*a,**kw):
            if args[:2]==['chat','+messages-send']:
                self.note=args[args.index('--text')+1];raise TimeoutError('unknown send')
            return self.dws(args,*a,**kw)
        with patch.object(onboarding,'run_dws',side_effect=uncertain):
            with self.assertRaises(TimeoutError):self.setup.initialize()
        self.assertFalse(self.setup.config.exists())
        with patch.object(onboarding,'run_dws',side_effect=self.dws) as calls:self.setup.initialize()
        self.assertFalse(any('--yes' in c.args[0] for c in calls.call_args_list))
    def test_expired_connection_proof_does_not_initialize(self):
        self.seed();self.setup.save(codex_checked_at=time.time()-3601)
        with patch.object(onboarding,'run_dws') as calls:
            with self.assertRaisesRegex(ValueError,'连接检查'):self.setup.initialize()
            calls.assert_not_called()
    def test_distribution_excludes_runtime_credentials_config_and_skills(self):
        source=Path(onboarding.__file__).parent;target=self.root/'app.zip';package_app.build(target,source)
        with zipfile.ZipFile(target) as archive:
            names=archive.namelist()
            self.assertFalse(any('/runtime/' in n or n.endswith('/config.json') or n.endswith('/codex-config.toml') or '/skills/personal-twin/' in n or '/skills/example-business/' in n for n in names))
            self.assertIn('digital-twin/listener/onboarding.py',names)
            self.assertIn('digital-twin/skills/digital-twin-skill-builder/scripts/discover.py',names)
            self.assertIn('digital-twin/docs/架构与发布.md',names)
            archive.extractall(self.root/'clean-install')
        clean=self.root/'clean-install/digital-twin/listener'
        result=subprocess.run([sys.executable,'-X','utf8','-c','import onboarding,conversations; assert onboarding.Setup().snapshot()["initialized"] is False; print("fresh_import_ok")'],
            cwd=clean,capture_output=True,text=True,timeout=20)
        self.assertEqual(result.returncode,0,result.stderr);self.assertIn('fresh_import_ok',result.stdout)


class GlobalMode(unittest.TestCase):
    def test_enabling_requires_warning_and_preserves_original_backup(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'config.json';cfg={'profile':'corp:me','self_open_id':'self','allowlist':[{'name':'本人','user_id':'me','open_id':'self','self_test':True}]}
            path.write_text(json.dumps(cfg),encoding='utf-8');settings=Settings(path,Path(folder)/'runtime',Mock())
            request={'confirmed':True,'version':settings.snapshot()['version'],'retain_user_ids':[],'global_dialogue_enabled':True}
            with self.assertRaisesRegex(ValueError,'确认'):settings.save(request)
            self.assertEqual(json.loads(path.read_text()),cfg)
            saved=settings.save({**request,'global_dialogue_warning_confirmed':True});self.assertTrue(saved['global_dialogue_enabled'])
            backups=list((settings.runtime/'allowlist-config-backups').glob('*.json'));self.assertEqual(json.loads(backups[0].read_text(encoding='utf-8')),cfg)
            self.assertFalse(saved['global_mentions_only'])
            request={**request,'version':saved['version'],'global_mentions_only':True}
            saved=settings.save(request)
            self.assertTrue(saved['global_mentions_only'])
            self.assertTrue(settings.snapshot()['global_mentions_only'])
            self.assertGreater(settings.read()[0]['global_mentions_only_since'],0)
            with self.assertRaises(ValueError):
                settings.save({**request,'version':saved['version'],'global_mentions_only':'true'})
            settings.save({**request,'version':saved['version'],'global_mentions_only':False})
            self.assertFalse(settings.snapshot()['global_mentions_only'])


if __name__=='__main__':unittest.main()
