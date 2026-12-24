import base64
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
import dws_portraits as portraits


def image_id(fmt=2):
    prefix = bytes([0x95, fmt, 1, 205, 2, 5, 205, 2, 5, 0xb0]) + b'a'*16
    return '@' + base64.urlsafe_b64encode(prefix).decode().rstrip('=')


class Portraits(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.runtime = Path(tmp.name)
        self.cfg = {'self_open_id': 'owner', 'allowlist': [{'open_id':'peer', 'user_id':'staff', 'name':'同名'}]}
        self.direct = {'key':'peer','channel':'direct','sender':'同名'}
        self.single = {'key':'group:cid', 'channel':'direct','sender':'同名'}
        self.match = dict(author='同名', openDingTalkId='peer', userId='staff', authorAvatar=image_id())
        self.other = dict(self.match, openDingTalkId='other')
        (self.runtime/'workbench.json').write_text(json.dumps({'contacts': [
            self.direct,self.single,dict(self.single, key='group:other', channel='group')]}))
        db = sqlite3.connect(self.runtime/'inbox.sqlite3')
        self.addCleanup(db.close)
        db.execute('CREATE TABLE inbox (conversation TEXT, sender TEXT)')
        db.execute("INSERT INTO inbox VALUES('cid','owner')")
        db.commit()
        self.db = db

    def test_media_only_on_vendor_cdn(self):
        self.assertTrue(portraits.media_url(image_id()).endswith('_517_517.png'))
        self.assertTrue(portraits.media_url(image_id(0)).endswith('_517_517.jpg'))
        legacy = '@' + base64.urlsafe_b64encode(bytes([0x94, 2, 207])+b'a'*8+bytes([100,100])).decode().rstrip('=')
        self.assertTrue(portraits.media_url(legacy).endswith('_100_100.png'))
        for invalid in ('https://example.org/media', '../image', '@xyz', image_id()+'?a'):
            with self.assertRaises(ValueError):
                portraits.media_url(invalid)

    def test_open_id_and_staff_id_required(self):
        for candidates in ([self.other], [dict(self.match,userId='another')], [self.match,self.match]):
            self.assertIsNone(portraits.resolve(self.direct,self.cfg,'peer',lambda *_:dict(result=candidates)))
        self.assertEqual(image_id(),portraits.resolve(self.direct,self.cfg,'peer',lambda *_:dict(result=[self.other,self.match])))

    def test_no_unrelated_or_group_lookup_and_cache_reuse(self):
        calls = []
        def search(*args):
            calls.append(args)
            return dict(result=[self.match])
        self.db.execute("INSERT INTO inbox VALUES('cid','peer')")
        self.db.commit()
        for key in ['group:other','unrelated','peer','group:cid','peer']:
            portraits.sync(self.runtime,self.cfg,[key],search,lambda url:b'fixture')
        self.assertEqual(len(calls),1)
        self.assertEqual(len(list(self.runtime.rglob('*.img'))),2)
        self.assertFalse(any('peer' in f.name for f in self.runtime.rglob('*.img')))

    def test_owner_mention_needs_exact_conversation(self):
        self.assertEqual(portraits.peer_id(self.single,self.cfg,self.runtime),'')
        for cid, single in [('wrong',True),('cid',False),('cid',True)]:
            def search(cmd,*_):
                if cmd[0]=='chat':
                    return dict(result=dict(conversationInfo=dict(singleChat=single,openConversationId=cid)))
                return dict(result=[self.match])
            actual = portraits.resolve(self.single,self.cfg,'',search)
            self.assertEqual(actual, image_id() if cid=='cid' and single else None)

    def test_ambiguous_direct_peer_is_skipped(self):
        self.db.executemany("INSERT INTO inbox VALUES('cid',?)",[('peer',),('other',)])
        self.db.commit()
        self.assertIsNone(portraits.peer_id(self.single,self.cfg,self.runtime))

    def test_failure_does_not_replace_previous_image(self):
        import os
        path = portraits.filename(self.runtime/'portraits'/'dws','peer')
        path.parent.mkdir(parents=True)
        path.write_bytes(b'old')
        os.utime(path,(1,1))
        def fail(url):
            raise TimeoutError()
        stats=portraits.sync(self.runtime,self.cfg,['peer'],lambda *_:dict(result=[self.match]),fail)
        self.assertEqual(stats['failed'],1)
        self.assertEqual(path.read_bytes(),b'old')
