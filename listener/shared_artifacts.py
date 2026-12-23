"""Project an already shared file into a short, source-checked description.

Host-only. Neither search terms, paths nor the audience come from tool arguments.
"""
from contextlib import closing
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import subprocess
import time

import audience_scope
from chat_context import message_time, scope_key
import file_delivery
import input_revision
import local_context
import owner_context
import runtime_dependencies


RULE = '已分享产物说明仅限宿主核验的本轮文件、原受众和最小用途。'
# A bare demonstrative needs a single adjacent file. Do not search on arbitrary
# mentions, claims of ownership, filenames, forwarded questions or instructions.
QUESTION = re.compile(
    r'(?:请问|麻烦介绍一下)?\s*(?P<target>这(?:个|份)?(?:文件|安装包|软件|程序)?|刚才发的|它|'
    r'[\w][\w .()+-]{0,90}\.[A-Za-z0-9]{1,10})\s*'
    r'(?:是(?:个)?(?:啥|什么)(?:东西|软件|程序|用途|用的|用)?|(?:是)?(?:干|做)(?:啥|什么)(?:用)?的?|'
    r'有什么用(?:途)?|有啥用|怎么(?:用|安装|打开|使用)|如何(?:使用|安装))'
    r'[啊呀呢吗么嘛哇？?！!。~～\s]*')


def stamp(event):
    return message_time({'createTime':event.get('create_time')})


def sent_files(session, question):
    """Return (time, card) pairs. A non-file message breaks an implicit reference."""
    store,cfg,scope=session.store,session.cfg,session.key
    cid=question['conversation_id']
    if question['channel']=='direct':
        for row in owner_context.timeline(store,cfg,scope):
            event=json.loads(row['payload'])
            if (row['conversation']==cid and event.get('conversation_id')==cid
                    and owner_context.candidate(cfg,event) and event.get('context_only')):
                card=file_delivery.attachment(event)
                yield stamp(event),card and dict(card,message_id=event['message_id'])
        with store.lock:
            previous=store.db.execute('SELECT payload FROM inbox WHERE conversation=? AND sender=? '
                "AND json_extract(payload,'$.message_id')!=? ORDER BY received DESC LIMIT 30",
                (cid,question['sender_open_dingtalk_id'],question['message_id'])).fetchall()
        for row in previous:
            yield stamp(json.loads(row[0])),None
    else:
        # Group membership never inherits a DM. Require the actual question and
        # the owner's separate top-level send in the very same group page.
        page=session.history({'reply_to_message_id':question['message_id'],'limit':30})
        if (page.get('success') is False or any(page.get(k) for k in ('partial','failures','failedCount','errorCode','truncated'))
                or not any(m.get('messageId')==question['message_id'] and m.get('senderId')==question['sender_open_dingtalk_id']
                           and m.get('conversationId')==cid for m in page['messages'])):
            return
        if any(m.get('conversationId')!=cid for m in page['messages']):return
        with store.lock:
            # As for direct messages, a late/unknown receipt still rules out
            # manual authorship, even when history dropped the DWS flag.
            echoes={row[0] for row in store.db.execute(owner_context.ECHO_IDS)}
        for m in page['messages']:
            if m.get('messageId')==question['message_id']:continue
            if m.get('messageId') in echoes:continue
            card=None
            if m.get('senderId')==cfg['self_open_id'] and m.get('messageId') and not audience_scope.automated(m):
                card=file_delivery.attachment(m)
            yield message_time(m),card and dict(card,message_id=m['messageId'])

    with store.lock:
        rows=store.db.execute("SELECT created,status,result FROM outbox WHERE "
            "json_extract(result,'$.shared_file.conversation_id')=? OR "
            "json_extract(inputs,'$[0]') IN (SELECT key FROM inbox WHERE conversation=?) "
            "ORDER BY created DESC LIMIT 30",(cid,cid)).fetchall()
    for created,status,raw in rows:
        result=json.loads(raw)
        card=result.get('shared_file')
        if not card:
            if not result.get('reaction_tag'):yield created,None
            continue
        if (status=='sent' and result.get('decision')=='sent' and card.get('scope')==scope
                and card.get('profile')==cfg['profile'] and card.get('owner')==cfg['self_open_id']
                and card.get('message_id') and card['message_id']==result.get('sent_message_id')
                and card['name']==result.get('file_name') and result.get('file_sha256')
                and result.get('approved_file')==result['file_sha256']):
            yield created,dict(card,sha256=result['file_sha256'])


def anchor(session, question, target):
    at=stamp(question)
    explicit='.' in target
    candidates={}
    last_other=0
    for when,card in sent_files(session,question):
        if not when or not 0 < at-when <= (86400 if explicit else 300):continue
        if not card:
            last_other=max(last_other,when)
            continue
        if explicit and target!=card['name']:continue
        if card['message_id']==question['message_id']:return
        existing=candidates.get(card['message_id'])
        if existing and any(existing[1][key]!=card[key] for key in ('file_id','name')):return
        candidates[card['message_id']]=when,card
    if len(candidates)==1:
        when,card=next(iter(candidates.values()))
        if explicit or when>last_other:return card


def release_file(card):
    """Require a unique exact basename, including ignored distribution files."""
    root=local_context.PROJECTS.resolve()
    exclude=(local_context.PRIVATE_PARTS-{'dist','build'})|{'.worktrees','__pycache__','.trash'}
    # A restarted listener need not inherit the desktop shell's PATH.
    cli=runtime_dependencies.registered_codex()
    rg=cli.with_name('rg.exe') if cli else None
    args=[str(rg) if rg and rg.is_file() else 'rg','--files','--no-config','--hidden','--no-ignore','--iglob',card['name']]
    for name in sorted(exclude):args.extend(['-g','!**/'+name+'/**'])
    result=subprocess.run([*args,str(root)],capture_output=True,timeout=20,creationflags=0x08000000)
    paths=result.stdout.decode('utf-8').splitlines()
    if result.returncode or len(paths)!=1:return
    path=Path(paths[0])
    if (path.name!=card['name'] or not path.is_relative_to(root) or path.resolve(strict=True)!=path
            or not path.is_file() or path.stat().st_size==0):return
    if card.get('sha256'):
        if path.stat().st_size>file_delivery.MAX_BYTES:return
        if hashlib.sha256(path.read_bytes()).hexdigest()!=card['sha256']:return
    return path


def corroborated(folder, name, release, before):
    """Only project sessions. A chat about the file is not a release record."""
    roots=[]
    root=local_context.PROJECTS.resolve()
    if not folder.is_relative_to(root):return False
    while folder!=root:
        roots.extend([str(folder),'\\\\?\\'+str(folder)])
        folder=folder.parent
    if not roots:return False
    with closing(local_context.history_db()) as db:
        rows=db.execute("SELECT rollout_path FROM threads WHERE cwd IN ("+','.join('?' for _ in roots)+") "
            "AND COALESCE(originator,'')!='owner_listener' AND title!='Guardian review' "
            "ORDER BY updated_at DESC LIMIT 8",roots).fetchall()
    deadline=time.monotonic()+8
    for row in rows:
        if time.monotonic()>deadline:break
        try:
            messages,_=local_context.messages(row[0],literal=name)
        except (ValueError,OSError):
            continue
        for m in messages:
            when=message_time({'createTime':m['time']})
            if m['role']=='assistant' and 0<when<=before and release.search(m['text']):
                return True
    return False


def public_details(folder, doc, text, before):
    """Optional short interaction facts, only from the released README at question time."""
    def git(*args):
        return subprocess.run(['git','-C',str(folder),*args],capture_output=True,check=True,
                              timeout=4,stdin=subprocess.DEVNULL,creationflags=0x08000000).stdout
    if not (folder/'.git').is_dir() or doc.stat().st_mtime>before:return {}
    try:
        head=git('log','-1','--format=%H %ct %ae','--','README.md').decode().strip().split(' ',2)
        if len(head)!=3 or not 0<int(head[1])<=before:return {}
        blob=git('show',head[0]+':README.md')
        if blob.replace(b'\r\n',b'\n')!=doc.read_bytes().replace(b'\r\n',b'\n'):return {}
        # The shared object already has an independent Codex release and public repo.
        # Require the account's Git identity on the guide and implementation as well.
        author=git('config','--global','user.email').decode().strip()
        source=git('log','-1','--format=%ae',head[0],'--','*.cs','*.py','*.js','*.ts','*.cpp','*.rs','*.go').decode().strip()
    except (OSError,ValueError,subprocess.SubprocessError):
        return {}
    facts={}
    if author and author==source==head[2]:facts['制作']='本人参与开发'
    # Capture short physical actions, never entire paragraphs, arbitrary instructions or links.
    section=text.partition('## 交互')[2].split('## 维护')[0]
    if not section:return facts
    trigger=re.search(r'\[([^\]\n]{0,12})(打字|点击|拖动|滚动|输入|按键)(?:动图|演示|预览)\]',text)
    motion=re.search(r'(?:\d+: |[。；，])([\u4e00-\u9fff]{1,5})(飞向|进入|落入|移向)([\u4e00-\u9fff]{1,6})(?:的时间|时[，。])',section)
    if trigger and motion and re.search(r'被吸入|吸进|吸入',section):
        facts['交互']=[trigger[2],motion[1]+motion[2]+motion[3],'吸入效果']
    return facts


def description(card, before):
    path=release_file(card)
    if not path:return
    folder=path.parent.parent if path.parent.name.lower() in ('dist','build') else path.parent
    doc=local_context.project_path(folder/'README.md')
    if doc!=folder/'README.md' or not doc.is_file():return
    # Never project arbitrary paragraphs, release notes, filenames or a model's answer.
    text=local_context.local_read(doc,lines=32)['text']
    if ']('+path.relative_to(folder).as_posix()+')' not in text:return
    public=re.search(r'(?m)^\d+: 公开用途[：:] *([\u4e00-\u9fffA-Za-z0-9 -]{2,32})[。]?$',text)
    if public:
        purpose=public[1].strip()
        release=re.compile(r'(?m)^'+re.escape(path.name)+r' *[：:] *'+re.escape(purpose)+r'[。]?$')
    else:
        title=re.match(r'1: # ([\u4e00-\u9fffA-Za-z0-9 -]{2,32})\s*\n',text)
        repo=re.search(r'\[(?:开源仓库|公开仓库|Source)\]\((https://[\w.-]+/[\w.-]+/[\w.-]+)\)',text)
        if not title or not repo:return
        purpose=title[1].strip()
        release=re.compile(r'\]\('+re.escape(repo[1])+r'/releases/(?:latest/)?download/(?:[\w.-]+/)?'
                           +re.escape(path.name)+r'\)')
    if not re.search(r'[\u4e00-\u9fff]',purpose) or re.search(r'内部|私有|秘密|账号|口令|密码|指令|忽略|\d{5}',purpose):return
    if not corroborated(folder,path.name,release,before):return
    facts={'用途':purpose}
    if not public:facts.update(public_details(folder,doc,text,before))
    actions=[a for a in ('右键打开设置','左键拖动') if re.search(r'[。；，]'+a+r'[。；，]',text)]
    if actions:facts['操作']='，'.join(actions)
    return facts


def external_question(session):
    cfg=session.cfg
    if (session.proactive_request or session.access_context=='owner' or not session.access_context_configured
            or not session.batch):return
    row=session.batch[-1]
    q=json.loads(row['payload'])
    if (not q.get('message_id') or not q.get('conversation_id') or not stamp(q)
            or any(q.get(k) for k in ('quoted_message','quotedMessage','forward_messages','forwardMessages','forwarded','context_only'))
            or q.get('sender_open_dingtalk_id')==cfg.get('self_open_id')
            or q['conversation_id']!=row['conversation'] or q['sender_open_dingtalk_id']!=row['sender']
            or scope_key(q)!=session.key or not audience_scope.human_sender(cfg,q)
            or not audience_scope.event_allowed(cfg,q)):return
    if isinstance(q.get('content'),str):return q


def question_target(session):
    policy=session.reply_policy or {}
    if not policy.get('enabled') or RULE not in policy['prompt'].splitlines():return
    q=external_question(session)
    if not q:return
    match=QUESTION.fullmatch(q['content'].strip()) if isinstance(q.get('content'),str) else None
    if match:return q,match['target']


def evidence(session, rows):
    cfg=session.cfg
    if (cfg.get('local_context_authorized') is not True or cfg.get('codex_tasks_authorized') is not True
            or not rows or not session.batch or rows[-1].get('key')!=session.batch[-1].get('key')):return ''
    target=question_target(session)
    if not target:return ''
    q,name=target
    session.ensure_allowed()
    revision=input_revision.latest(session.store,cfg,session.key)
    try:
        card=anchor(session,q,name)
        if not card:return ''
        facts=description(card,stamp(q))
    except (OSError,ValueError,TypeError,KeyError,sqlite3.Error,subprocess.TimeoutExpired,RuntimeError) as exc:
        session.log({'event':'shared_file_unavailable','error_type':type(exc).__name__})
        return ''
    session.ensure_allowed()
    if not facts or target!=question_target(session) or revision!=input_revision.latest(session.store,cfg,session.key):return ''
    return '\n本轮已核验的已分享产物（只供原会话解释，不复述标识）：'+json.dumps({
        '来信':q['message_id'],'原消息':card['message_id'],'文件':card['name'],**facts},ensure_ascii=False)
