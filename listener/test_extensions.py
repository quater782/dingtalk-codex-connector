"""Offline extension contract checks using a temporary, synthetic skill."""
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import business_extensions as ext
import skill_runtime
from conversations import tool_specs


class ExtensionContract(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.skill = root / 'example'
        self.skill.mkdir()
        self.worker = self.skill / 'run.py'
        self.worker.write_text("def invoke(name,args,session):return args['value'].upper()", encoding='utf8')
        self.manifest = dict(category='demo', entry='run.py', authorization='example_authorized',
                             mutating=False, tools=[dict(name='demo_text',description='Demo',
                             inputSchema=dict(type='object',properties={'value':{'type':'string'}},required=['value']))])
        self.save()
        switch = patch.object(ext,'SKILLS_ROOT',root)
        switch.start()
        self.addCleanup(switch.stop)
        self.cfg = dict(owner_skill_name='personal-twin',authorized_tool_skills=['example'],example_authorized=True)
        self.session = SimpleNamespace(cfg=self.cfg,ensure_allowed=lambda:None,batch=[],fed=0,key='local',
            thread_id='fixture',turn_id='turn',job=root,store=SimpleNamespace(folder=root))

    def save(self):
        (self.skill/'tools.json').write_text(json.dumps(self.manifest),encoding='utf8')

    def call(self,item):
        return skill_runtime.invoke(item,'demo_text',{'value':'test'},self.session,None,timeout=8)

    def test_local_worker(self):
        tools = ext.catalog(self.cfg)
        self.assertEqual(ext.snapshot(self.cfg,tools)['demo_text']['category'],'demo')
        self.assertEqual(self.call(tools['demo_text']),'TEST')

    def test_default_public_and_revoked(self):
        self.assertFalse(ext.catalog({}))
        self.assertFalse(ext.catalog(dict(self.cfg,_public_information_context=True)))
        item = ext.catalog(self.cfg)['demo_text']
        self.cfg['authorized_tool_skills'] = []
        with self.assertRaises(ValueError):self.call(item)

    def test_changed_code(self):
        item = ext.catalog(self.cfg)['demo_text']
        self.worker.write_text('raise RuntimeError()',encoding='utf8')
        with self.assertRaises(ValueError):self.call(item)

    def test_builtin_collision(self):
        self.manifest['tools'][0]['name']='send_reply'
        self.save()
        with self.assertRaises(ValueError):tool_specs(cfg=self.cfg)

    def test_readonly(self):
        self.manifest['mutating']=True
        self.save()
        self.assertFalse(ext.catalog(dict(self.cfg,execution_policy={'mode':'readonly','local_read_scope':'project'})))
