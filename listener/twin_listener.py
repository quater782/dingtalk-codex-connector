"""Bounded DingTalk -> Codex CLI -> guarded replies and Windows popup trial.

Only the supervisor accesses DWS. Codex receives a skill snapshot and read-only
evidence with tools disabled; the supervisor alone validates and sends replies.
Python 3 standard library; no credentials copied; durable SQLite inbox.
"""
from __future__ import annotations
import argparse
import collections
import contextlib
import datetime as dt
import hashlib
import html
import json
import os
from pathlib import Path
import queue
import re
import sqlite3
import subprocess
import sys
import threading
import time
import traceback
import uuid
import importlib.util
from auto_reply import recover_sends, reconcile_outbox
from delivery import send_reply
import audience_scope
import execution_policy
import owner_handling
import owner_context
import delivery_errors
import message_images
import listener_lifecycle
import auth_recovery
import event_connection
import mention_recovery
import dws_traffic
from reply_control import ReplyControl

ROOT = Path(__file__).resolve().parent
PROJECT = ROOT.parent
CONFIG = ROOT / "config.json"
RUNTIME = ROOT / "runtime"
DIRECT = "user_im_message_receive_o2o"
DIRECT_ALL = "user_im_message_receive_o2o_all"
MENTION = "user_im_message_receive_at"
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def now():
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def decode(data):
    if isinstance(data, str):
        return data
    for enc in ("utf-8-sig", "gb18030"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            pass
    return data.decode("utf-8", errors="replace")


def atomic_text(path, content):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp-" + uuid.uuid4().hex)
    try:
        tmp.write_text(content, encoding="utf-8")
        for attempt in range(5):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                if attempt == 4:
                    raise
                time.sleep(.05 * (attempt + 1))
    finally:
        tmp.unlink(missing_ok=True)


def write_json(path, value):
    if Path(path).name=='workbench.json':
        atomic_text(path,json.dumps(value,ensure_ascii=False,separators=(',',':')))
    else:
        atomic_text(path, json.dumps(value, ensure_ascii=False, indent=2))


def load_config():
    cfg = json.loads(CONFIG.read_text(encoding="utf-8-sig"))
    if cfg["mode"] not in ("draft_only", "auto_reply"):
        raise ValueError("Unknown listener mode")
    if cfg['mode']=='auto_reply' and (not cfg.get('send_authorized') or not cfg.get('self_open_id')):
        raise ValueError('Auto replies require recorded user authorization and verified self ID')
    if (not cfg["allowlist"] and cfg.get("global_dialogue_enabled") is not True) or any(not p.get("open_id") for p in cfg["allowlist"]):
        raise ValueError("Resolved allowlist IDs are required")
    return cfg


def dws_exe():
    from runtime_dependencies import dws_executable
    return dws_executable()


class DwsError(RuntimeError):
    def __init__(self, error):
        self.error=error if isinstance(error,dict) else {}
        super().__init__(json.dumps({'error':self.error},ensure_ascii=False)[:1800])


def run_dws(args, cfg, timeout=30, launch_guard=None, cwd=None):
    return dws_traffic.TRAFFIC.execute(args, cfg,
        lambda: _run_dws(args, cfg, timeout, launch_guard, cwd), read_only=dws_traffic.is_read(args))


def command_error(cmd, error, proc):
    exc=DwsError(error)
    # In this exact DWS build, +messages-reply --as user reads the quote
    # on "im" before its only write on "chat". Never infer that from a code alone.
    if (cmd[1:5]!=['chat','+messages-reply','--as','user'] or '--reply-in-thread' in cmd
            or not proc.returncode or exc.error.get('server_key')!='im'
            or exc.error.get('category')!='api' or exc.error.get('reason')!='business_error'
            or exc.error.get('operation')!='tools/call'
            or str(exc.error.get('server_error_code')) not in ('430104','RATE_LIMIT_ERROR')):
        return exc
    from dws_resident import VENDOR
    try:
        # A receipt, mixed output or unrecognized version makes the outcome uncertain.
        streams=[v for v in (proc.stdout,proc.stderr) if v and v.strip()]
        if len(streams)!=1 or json.loads(streams[0])!={'error':error}:return exc
        if any(k in error for k in ('result','sendReceipt','messageId','openMessageId','openTaskId')):return exc
        with open(cmd[0],'rb') as f:
            exc.quote_read_limited=hashlib.file_digest(f,'sha256').hexdigest()==VENDOR
    except (ValueError,OSError,TypeError):
        pass
    return exc


def _run_dws(args, cfg, timeout=30, launch_guard=None, cwd=None):
    inspect_events=args[:2]==['event','status']
    inspect_auth=args[:2]==['auth','status']
    cmd = [dws_exe(), *args, *(['--debug'] if inspect_events and '--debug' not in args else []), "--profile", cfg["profile"], "--format", "json"]
    if launch_guard is None:
        p = None if cwd is not None else dws_traffic.query(cmd[0],args,cfg,timeout)
        if p is None:
            p = subprocess.run(cmd, capture_output=True, timeout=timeout, creationflags=CREATE_NO_WINDOW,cwd=cwd,env=dws_traffic.child_env())
    else:
        with launch_guard():
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=CREATE_NO_WINDOW,cwd=cwd,env=dws_traffic.child_env())
        try:
            stdout, stderr = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill();proc.communicate(timeout=5)
            raise
        p = subprocess.CompletedProcess(cmd, proc.returncode, stdout, stderr)
    raw = decode(p.stdout)
    try:
        data = json.loads(raw)
    except ValueError:
        structured=listener_lifecycle.structured_error(decode(p.stderr))
        if structured and inspect_auth:structured=auth_recovery.status_result(structured)
        if structured:raise command_error(cmd,structured,p)
        raise RuntimeError("DWS returned non-JSON output" if inspect_events or inspect_auth else "DWS returned non-JSON output: " + decode(p.stderr)[:400])
    if inspect_auth:
        if isinstance(data.get('error'),dict):
            data={**data,'error':auth_recovery.status_result(data['error'])}
        else:data=auth_recovery.status_result(data)
    if p.returncode or data.get("success") is False or "error" in data:
        raise command_error(cmd,data.get('error',data),p)
    if inspect_events and data.get('subscriptions')==[]:
        compatible=event_connection.subscriptions_from_debug(decode(p.stderr),data.get('identity',{}))
        if compatible is not None:
            if '--event' in args:compatible=[s for s in compatible if s['event_key']==args[args.index('--event')+1]]
            if '--subscribe-id' in args:compatible=[s for s in compatible if s['subscribe_id']==args[args.index('--subscribe-id')+1]]
            status=args[args.index('--status')+1] if '--status' in args else 'active'
            if status!='all':compatible=[s for s in compatible if s['status']==status]
            data.update(subscriptions=compatible,subscription_evidence='official_cli_control_response')
    return data


run_dws.supports_launch_guard = True


def stop_subscription(subscription, cfg):
    if not re.fullmatch(r'subId-[A-Za-z0-9-]+',subscription):
        raise ValueError('Invalid owned subscription ID')
    plan=run_dws(['event','stop',subscription,'--dry-run'],cfg,15)
    if plan.get('action')!='event.stop' or plan.get('all') is not False or plan.get('subscribe_id')!=subscription:
        raise RuntimeError('DWS stop preview did not match the owned subscription')
    # This leaf emits plain text even with --format json. Confirm via consumer exit.
    done=subprocess.run([dws_exe(),'event','stop',subscription,'--yes','--profile',cfg['profile']],
        capture_output=True,timeout=15,creationflags=CREATE_NO_WINDOW,env=dws_traffic.child_env())
    if done.returncode:
        raise RuntimeError('DWS 退订失败：'+decode(done.stderr)[:500])


class Store:
    def __init__(self, folder=RUNTIME):
        from chat_context import SCOPE_SQL
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.send_locks={}
        self.db = sqlite3.connect(self.folder / "inbox.sqlite3", check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
          PRAGMA journal_mode=WAL;
          PRAGMA cache_size=-16384;
          CREATE TABLE IF NOT EXISTS inbox (
            key TEXT PRIMARY KEY, conversation TEXT NOT NULL, sender TEXT NOT NULL,
            received REAL NOT NULL, payload TEXT NOT NULL, status TEXT NOT NULL,
            result TEXT, finished TEXT);
          CREATE INDEX IF NOT EXISTS inbox_status ON inbox(status);
          CREATE INDEX IF NOT EXISTS inbox_sender_received ON inbox(sender,received DESC);
          CREATE INDEX IF NOT EXISTS inbox_conversation_received ON inbox(conversation,received DESC);
          CREATE TABLE IF NOT EXISTS incidents (
            id TEXT PRIMARY KEY, time TEXT, title TEXT, body TEXT, report TEXT);
          CREATE TABLE IF NOT EXISTS calls (time REAL NOT NULL);
          CREATE TABLE IF NOT EXISTS outbox (
            id TEXT PRIMARY KEY, created REAL NOT NULL, updated TEXT NOT NULL,
            status TEXT NOT NULL, inputs TEXT NOT NULL, body TEXT NOT NULL,
            receipt TEXT, result TEXT NOT NULL);
          CREATE INDEX IF NOT EXISTS outbox_sent_message_id ON outbox(json_extract(result,'$.sent_message_id'));
          CREATE TABLE IF NOT EXISTS outbox_inputs (
            input_key TEXT PRIMARY KEY, outbox_id TEXT NOT NULL);
          CREATE TABLE IF NOT EXISTS group_context (
            conversation TEXT PRIMARY KEY, data TEXT NOT NULL);
          CREATE TABLE IF NOT EXISTS owner_handling (
            key TEXT PRIMARY KEY, token TEXT NOT NULL, handled_at REAL NOT NULL);
          CREATE TABLE IF NOT EXISTS proactive_actions (
            id TEXT PRIMARY KEY, scope TEXT NOT NULL, status TEXT NOT NULL,
            result TEXT NOT NULL, created REAL NOT NULL);
          CREATE TABLE IF NOT EXISTS cleared_messages (key TEXT PRIMARY KEY);
          CREATE TABLE IF NOT EXISTS app_state (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        """)
        self.db.execute(f'CREATE INDEX IF NOT EXISTS inbox_scope_received ON inbox(({SCOPE_SQL}), received DESC)')
        self.db.commit()
        owner_handling.initialize_items(self)
        owner_context.initialize(self)
        self.db.commit()
        from sensitive_messages import migrate
        migrate(self)
        reset=self.db.execute("SELECT value FROM app_state WHERE key='history_reset_at'").fetchone()
        self.history_reset_at=float(reset[0]) if reset else 0

    @staticmethod
    def rejection_reason(event, cfg, source_key):
        sender = event.get("sender_open_dingtalk_id")
        if audience_scope.automated(event,cfg,intake=True):return '钉钉机器人、应用或 AI 自发消息，不触发自动回复'
        if not audience_scope.event_allowed(cfg,event,intake=True):
            live=audience_scope.current(cfg)
            if (source_key==DIRECT and audience_scope.mentions_only(live)
                    and sender!=live.get('self_open_id') and sender not in audience_scope.allowlisted_direct_senders(live)):
                return '名单外私聊仅在被 @ 时自动回复'
            return '群不在白名单' if source_key==MENTION and 'group_allowlist' in live else '发送者不在白名单'
        if source_key not in (DIRECT, MENTION) or event.get('type') != source_key:return '事件类型不匹配'
        if sender==cfg.get('self_open_id') and source_key==DIRECT and event.get('conversation_id')!=cfg.get('self_test_conversation_id'):
            return '自己的私聊消息仅在指定测试私聊触发'
        return ''

    def accept(self, event, cfg, source_key):
        """Reject outside scope BEFORE persisting content or calling the model."""
        if audience_scope.automated(event,cfg,intake=True):
            # A DWS-authored reply from a person is not an application account.
            sender = event.get('sender_open_dingtalk_id')
            if (audience_scope.bot_author(event) and sender and sender != cfg.get('self_open_id')
                    and event.get('type') == source_key and source_key in (DIRECT,MENTION)):
                with self.lock,self.db:
                    self.db.execute("INSERT OR IGNORE INTO app_state SELECT ?,? WHERE EXISTS(SELECT 1 FROM inbox WHERE sender=?)",
                                    ('focus_bot:'+sender,'dingtalk',sender))
            return False
        if source_key == DIRECT and owner_context.candidate(cfg, event):
            return owner_context.accept(self, cfg, event)
        if self.rejection_reason(event,cfg,source_key):return False
        people = {} if cfg.get('global_dialogue_enabled') is True else {p["open_id"]: p for p in cfg["allowlist"]}
        sender = event.get("sender_open_dingtalk_id")
        mid, cid = event.get("message_id"), event.get("conversation_id")
        if not mid or not cid:
            raise ValueError("Allowlisted event missing message_id/conversation_id; cannot safely deduplicate")
        import remote_approvals
        if remote_approvals.consume(self,cfg,event):return False
        key = hashlib.sha256((cfg["profile"] + "\0" + cid + "\0" + mid).encode()).hexdigest()
        if self.history_reset_at:
            stamp=None
            try:
                if event.get('create_time'):stamp=dt.datetime.fromisoformat(event['create_time'].replace('Z','+00:00')).timestamp()
                elif event.get('event_time'):
                    stamp=float(event['event_time'])
                    if stamp>100000000000:stamp/=1000
            except (TypeError,ValueError):pass
            if stamp is not None and stamp<=self.history_reset_at:return False
        payload = {k: event.get(k) for k in (
            "type", "event_id", "message_id", "conversation_id", "content", "create_time",
            "event_time", "quoted_message", "forward_messages", "sender_open_dingtalk_id",
            "messageAiSendFlag", "conversation_kind", "conversation_title")}
        payload["sender"] = people.get(sender,{}).get("name") or event.get("sender_name") or event.get("sender") or ("私聊联系人" if source_key == DIRECT else "群成员")
        payload["channel"] = event.get('channel') or ("direct" if source_key == DIRECT else "mention")
        if audience_scope.dws_sent(event):
            payload["messageAiSendFlag"] = "DWS"
        from input_revision import scope_lock
        from chat_context import scope_key
        with scope_lock(self,scope_key(payload)), self.lock, self.db:
            if self.db.execute('SELECT 1 FROM cleared_messages WHERE key=?',(key,)).fetchone():return False
            cur = self.db.execute("INSERT OR IGNORE INTO inbox VALUES(?,?,?,?,?,'pending',NULL,NULL)",
                (key, cid, sender, time.time(), json.dumps(payload, ensure_ascii=False)))
            return cur.rowcount == 1

    def next_batch(self, cfg, immediate=False):
        with self.lock, self.db:
            rows = self.db.execute("SELECT * FROM inbox WHERE status='pending' ORDER BY received").fetchall()
            allowed = {p['open_id'] for p in cfg['allowlist']}
            rows = [row for row in rows if audience_scope.event_allowed(cfg,json.loads(row['payload']))]
            if not rows:
                return []
            first = rows[0]
            batch = [r for r in rows if r["conversation"] == first["conversation"] and r["sender"] == first["sender"]][:20]
            elapsed = time.time() - batch[-1]["received"]
            if not immediate and elapsed < cfg["debounce_seconds"] and time.time() - first["received"] < cfg["max_batch_wait_seconds"]:
                return []
            self.db.executemany("UPDATE inbox SET status='processing' WHERE key=?", [(r["key"],) for r in batch])
            return [dict(r) for r in batch]

    def finish(self, batch, result):
        with self.lock, self.db:
            finished=dt.datetime.now().astimezone().isoformat(timespec='microseconds')
            self.db.executemany("UPDATE inbox SET status=?,result=?,finished=? WHERE key=?",
                [(result["decision"], json.dumps(result, ensure_ascii=False), finished, r["key"]) for r in batch])
            for source in batch:
                row=self.db.execute('SELECT * FROM inbox WHERE key=?',(source['key'],)).fetchone()
                if row:owner_handling.capture_items(self,row)

    def record_call(self, limit):
        with self.lock, self.db:
            self.db.execute("DELETE FROM calls WHERE time<?", (time.time()-3600,))
            if self.db.execute("SELECT COUNT(*) FROM calls").fetchone()[0] >= limit:
                return False
            self.db.execute("INSERT INTO calls VALUES(?)", (time.time(),))
            return True

    def recover_source_inputs(self,rows,*,host_stop=False):
        """Requeue only unsubmitted inputs. A native launch can outlive its receipt."""
        with self.lock,self.db:
            for row in rows:
                current=self.db.execute("SELECT result FROM inbox WHERE key=? AND status='processing'",(row['key'],)).fetchone()
                if not current:continue
                result=json.loads(current[0] or '{}')
                checkpoint=result.get('source_submission')
                if checkpoint:
                    self.finish([row],{**result,'decision':'needs_user','summary':'宿主停止时源轮已提交或提交结果未知'
                        if host_stop else '恢复后核对原源轮','reason':'已保留提交记录。委派结果仍由原任务回读。',
                        'thread_id':checkpoint['thread_id'],'source_reconcile':'pending' if checkpoint.get('turn_id')
                        and checkpoint.get('connector')=='codex' else 'unknown','reply_draft':'','proposed_updates':[]})
                else:
                    self.db.execute("UPDATE inbox SET status='pending' WHERE key=?",(row['key'],))

    def rows(self):
        with self.lock:
            return [dict(r) for r in self.db.execute("SELECT * FROM inbox ORDER BY received DESC LIMIT 80")]

    def image_rows(self):
        # An old received image must not be starved by 80 newer text messages.
        # Include group anchors to cache only their nearby, already-read context.
        with self.lock:
            return [dict(r) for r in self.db.execute("SELECT * FROM inbox WHERE instr(payload,'[图片')>0 OR instr(payload,'mediaId=')>0 OR json_extract(payload,'$.channel')='mention' ORDER BY received DESC LIMIT 400")]

    def incidents(self):
        with self.lock:
            return [dict(r) for r in self.db.execute("SELECT * FROM incidents ORDER BY time DESC LIMIT 20")]


PAGE_STYLE = """body{background:#f2f5f4;color:#223b3c;font:16px/1.65 'Microsoft YaHei UI',sans-serif;margin:0}main{max-width:1000px;margin:36px auto;padding:0 24px}h1{font-size:30px;margin-bottom:6px}h2{font-size:19px}small,.muted{color:#647777}section{background:white;border:1px solid #dbe4df;border-radius:12px;margin:16px 0;padding:20px}pre{white-space:pre-wrap;overflow-wrap:anywhere;font:inherit;margin:6px 0}b{color:#126556}a{color:#136757}.pill{display:inline-block;border-radius:20px;background:#e4efe9;padding:2px 13px;font-size:14px}.warn{border-left:5px solid #ba8432}.meta{font-size:13px;color:#6d7675}button{cursor:pointer;padding:9px 16px;border:1px solid #ccd9d4;border-radius:6px;background:#f0f7f3;color:#174c42}"""


def page(title, body, refresh=False):
    refresh_tag = '<meta http-equiv="refresh" content="10">' if refresh else ""
    return f'<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">{refresh_tag}<title>{html.escape(title)}</title><style>{PAGE_STYLE}</style><main>{body}</main></html>'


def render(store, cfg, status):
    e = html.escape
    mode = '允许自动回复' if cfg['mode']=='auto_reply' else '仅生成草稿'
    body = '<span class="pill">本地试用 · '+mode+'</span><h1>本人分身 · 消息工作台</h1>'
    body += '<p class="muted">范围：白名单成员的私聊，以及他们在群里 @你的消息。每次回复加载本人 skill；需要介入才弹窗。</p>'
    body += '<p>白名单：' + e('、'.join(p['name'] for p in cfg['allowlist'])) + '</p>'
    body += '<section><b>' + e(status.get('state', '未启动')) + '</b><p>' + e(status.get('detail', '')) + '</p>'
    body += '<div class="meta">最近心跳：' + e(status.get('heartbeat', '暂无')) + ' · 当前页面每 10 秒刷新；心跳超过 90 秒未更新，请检查进程。</div></section>'
    for incident in store.incidents():
        body += f'<section class="warn"><h2>{e(incident["title"])}</h2><pre>{e(incident["body"])}</pre><small>{e(incident["time"])}</small></section>'
    labels = {'pending':'等待处理','processing':'正在分析','draft_ready':'回复草稿','needs_user':'需要你处理','ignore':'无需回复','cancelled':'本轮已终止','sending':'正在发送','sent':'已发送并核验','send_unknown':'发送结果待核实'}
    seen = set()
    for row in store.rows():
        event = json.loads(row['payload'])
        result = json.loads(row['result']) if row['result'] else {}
        batch_id = result.get('batch_id', row['key'])
        if batch_id in seen:
            continue
        seen.add(batch_id)
        body += f'<section><small>{e(labels.get(row["status"], row["status"]))} · {e(event["sender"])} · {e(event["channel"])}</small>'
        body += f'<h2>{e(result.get("summary", "新消息"))}</h2><pre>{e(event.get("content") or "[无文本]")}</pre>'
        if result.get('reply_draft'):
            reply_label={'sent':'已发送并核验','sending':'正在发送','send_unknown':'发送结果待核实，不自动重发'}.get(row['status'],'回复草稿（未发送）')
            body += '<p><b>'+reply_label+'</b></p><pre>' + e(result['reply_draft']) + '</pre>'
        if result.get('reason'):
            body += '<p class="muted">' + e(result['reason']) + '</p>'
        if result.get('proposed_updates'):
            body += '<p><b>建议更新（未执行）</b></p><pre>' + e('\n'.join(result['proposed_updates'])) + '</pre>'
        body += '<div class="meta">' + e(row.get('finished') or '') + ' · 消息 ID：' + e(event['message_id']) + '</div></section>'
    body += '<p class="meta">仅在已授权范围内回复，不修改线上文档。断线期间完整补查尚未实现；关闭此页面不会停止监听。</p>'
    dest = store.folder / 'dashboard.html'
    atomic_text(dest,page('本人分身 · 消息工作台',body,True))


def contact_snapshot(store,cfg):
    """Separate private chats and groups; group participants share one timeline."""
    from chat_context import cached_group, message_time
    from attention_view import card,delivery_resolved,deliveries_for
    import model_errors
    cfg=audience_scope.current(cfg)
    contacts=[]
    with store.lock:
        handled_marks=owner_handling.acknowledgements(store)
        outbound=[dict(r) for r in store.db.execute("SELECT * FROM outbox WHERE status IN ('sent','unknown','sending') ORDER BY created DESC LIMIT 300")]
        parsed=[(s,json.loads(s['result']),json.loads(s['inputs'])) for s in outbound]
        # Only confirmed bot accounts hide older unmarked messages from the same sender.
        visible_sender = "NOT EXISTS (SELECT 1 FROM app_state WHERE key='focus_bot:'||inbox.sender)"
        source_filter,source_params = audience_scope.sender_filter(cfg)
        visible_direct = f"json_extract(payload,'$.channel')='direct' AND {source_filter} AND {visible_sender}"
        bot_ids = {r[0] for r in store.db.execute("SELECT substr(key,11) FROM app_state WHERE key GLOB 'focus_bot:*'")}
        peers = {p['open_id']:p['name'] for p in cfg['allowlist'] if p['open_id'] not in bot_ids}
        if cfg.get('global_dialogue_enabled'):
            extra = store.db.execute(f"SELECT sender FROM inbox WHERE {visible_direct} GROUP BY sender ORDER BY MAX(received) DESC LIMIT 100",source_params)
            for row in extra:
                peers.setdefault(row['sender'], None)
        scopes=[]
        for sender,name in peers.items():
            rows=[dict(r) for r in store.db.execute(f"SELECT * FROM inbox WHERE sender=? AND {visible_direct} ORDER BY received DESC LIMIT 80",(sender,*source_params))]
            if name is None and not rows:continue
            name=name or json.loads(rows[0]['payload']).get('sender') or '咨询者'
            scopes.append((sender,name,'direct',rows,{}))
        audience,params=audience_scope.sql(cfg)
        groups=store.db.execute(f"SELECT conversation,MAX(received) latest FROM inbox WHERE json_extract(payload,'$.channel')='mention' AND ({audience}) AND {visible_sender} GROUP BY conversation ORDER BY latest DESC LIMIT 100",params).fetchall()
        groups=list(groups)
        known={g['conversation'] for g in groups}
        for configured in cfg.get('group_allowlist',[]):
            if configured['conversation_id'] not in known:groups.append({'conversation':configured['conversation_id'],'latest':0})
        for group in groups:
            cid=group['conversation'];cached=cached_group(store,cid)
            configured=next((g for g in cfg.get('group_allowlist',[]) if g['conversation_id']==cid),{})
            rows=[dict(r) for r in store.db.execute(f"SELECT * FROM inbox WHERE conversation=? AND json_extract(payload,'$.channel')='mention' AND ({audience}) AND {visible_sender} ORDER BY received DESC LIMIT 80",[cid,*params])]
            scopes.append(('group:'+cid,cached.get('title') or configured.get('name') or '群聊 · '+cid,'group',rows,cached))
        for key,name,kind,rows,cached in scopes:
            events={r['key']:json.loads(r['payload']) for r in rows}
            timeline=[];targets=[];reasons=[];batches=set();pending=0;active=0;attention=[];handled_times={};failure_cards={};resolved_failures=set()
            for row in rows:
                event=events[row['key']];result=json.loads(row['result'] or '{}')
                channel=('私聊中 @我' if event.get('type')==MENTION else '私聊') if event['channel']=='direct' else '私聊中 @自己' if event.get('conversation_kind')=='direct' else '群内 @我'
                stamp=event.get('create_time') or dt.datetime.fromtimestamp(row['received']).isoformat()
                try:stamp=dt.datetime.fromisoformat(stamp).timestamp()
                except (ValueError,TypeError):stamp=row['received']
                label=dt.datetime.fromtimestamp(stamp).strftime('%m-%d %H:%M')+' · '+channel
                targets.append({'key':row['key'],'message_id':event['message_id'],'label':label+' · '+event['sender']+' · '+' '.join((event.get('content') or '[非文字消息]').split())[:55]})
                quote=event.get('quoted_message') or {}
                timeline.append({'direction':'in','text':event.get('content') or '[非文字消息]','label':event['sender']+' · '+label,'stamp':stamp,'quote':quote.get('text') or quote.get('content') or ''})
                if message_images.has_image(event):
                    timeline[-1].update(message_images.cached_view(store.folder,cfg,event['conversation_id'],event['message_id']))
                batch=model_errors.group_key(row,rows)
                if isinstance(batch,tuple) and deliveries_for(row,outbound):batch=result.get('batch_id',row['key'])
                acknowledged=owner_handling.handled(row,handled_marks)
                needs_attention=row['status'] in owner_handling.ATTENTION and not delivery_resolved(row,outbound)
                if model_errors.details(result) and delivery_resolved(row,outbound) and batch not in resolved_failures:
                    resolved_failures.add(batch)
                    timeline.append({'direction':'note','stamp':model_errors.timestamp(row),
                        'label':'历史模型故障 · 回复已送达 · '+model_errors.stamp(model_errors.timestamp(row)),
                        'text':model_errors.explanation(row,model_errors.recovered_after(row,rows),delivered=True)})
                if acknowledged:
                    at=handled_marks[row['key']]['handled_at']
                    handled_times[at]=handled_times.get(at,0)+1
                elif needs_attention:
                    attention.append({'key':row['key'],'token':owner_handling.token(row)})
                if needs_attention and not acknowledged and batch not in batches:
                    pending+=1;batches.add(batch)
                    recovered_at=model_errors.recovered_after(row,rows) if model_errors.details(result) else None
                    view=card(row,event,outbound,recovered_at=recovered_at)
                    try:notice_stamp=dt.datetime.fromisoformat(row.get('finished') or '').timestamp()
                    except (ValueError,TypeError):notice_stamp=row['received']
                    note={'direction':'note','stamp':notice_stamp,**view}
                    timeline.append(note)
                    if isinstance(batch,tuple):failure_cards[batch]=note
                    reason=model_errors.explanation(row,recovered_at) or delivery_errors.explanation(result) or result.get('summary') or '等待处理'
                    if result.get('proposed_updates'):reason+='\n'+'\n'.join(result['proposed_updates'])
                    if reason not in reasons:reasons.append(reason)
                elif needs_attention and not acknowledged and batch in failure_cards:
                    failure_cards[batch]['text']+='\n相关来信（'+model_errors.stamp(model_errors.timestamp(row))+'）：'+(event.get('content') or '[非文字消息]')
                if row['status'] in ('pending','processing','sending'):active+=1
            displayed_ids={e['message_id'] for e in events.values()}
            if kind=='direct':
                for context_row in owner_context.timeline(store,cfg,'direct:'+key):
                    event=json.loads(context_row['payload'])
                    displayed_ids.add(event['message_id'])
                    stamp=message_time({'createTime':event.get('create_time')}) or context_row['received']
                    timeline.append({'direction':'out','text':event.get('content') or '[非文字消息]',
                        'label':'我 · '+dt.datetime.fromtimestamp(stamp).strftime('%m-%d %H:%M')+' · 本人发言',
                        'stamp':stamp,'quote':(event.get('quoted_message') or {}).get('text','')})
                    if message_images.has_image(event):
                        timeline[-1].update(message_images.cached_view(store.folder,cfg,event['conversation_id'],event['message_id']))
            scope=key if kind=='group' else 'direct:'+key
            for sent,result,inputs in parsed:
                matching=[k for k in inputs if k in events]
                if not matching and result.get('proactive_scope')!=scope:continue
                source=events[matching[-1]] if matching else {'channel':'mention' if kind=='group' else 'direct'}
                if result.get('sent_message_id'):displayed_ids.add(result['sent_message_id'])
                quote_id=result.get('quoted_message_id') or result.get('reaction_message_id')
                quote=next((e.get('content','') for e in events.values() if e['message_id']==quote_id),'')
                actor='我' if result.get('manual_reply') else '分身 · 主动发言' if result.get('proactive') else '分身'
                state={'sent':'已发送','unknown':'发送结果待核实','sending':'正在发送'}[sent['status']]
                if result.get('reaction_tag'):
                    state={'sent':'已贴标签','unknown':'标签待核实','sending':'正在核对标签'}[sent['status']]
                if sent['status']=='sending' and result.get('quote_retry_at'):
                    state='限流等待中，预计 '+dt.datetime.fromtimestamp(result['quote_retry_at']).strftime('%H:%M:%S')+' 继续'
                elif sent['status']=='unknown' and result.get('delivery_error_phase')=='preflight':
                    state='引用查询限流，未发出'
                elif sent['status']!='sent' and delivery_errors.rate_limited(result):state='钉钉限流，送达未确认'
                channel='私聊' if source['channel']=='direct' else '私聊中 @自己' if cached.get('single_chat') else '群内 @我'
                timeline.append({'direction':'out','text':sent['body'],'label':actor+' · '+dt.datetime.fromtimestamp(sent['created']).strftime('%m-%d %H:%M')+' · '+channel+' · '+state,'stamp':sent['created'],'quote':quote})
            action_rows=list(store.db.execute('SELECT * FROM proactive_actions WHERE scope=? ORDER BY created DESC LIMIT 5',(scope,)))
            for item in action_rows:
                if item['status'] in ('running','sending'):active+=1
                data=json.loads(item['result'])
                owner_row={'key':'proactive:'+item['id'],'status':item['status'],'result':item['result']}
                if owner_handling.handled(owner_row,handled_marks):
                    at=handled_marks[owner_row['key']]['handled_at'];handled_times[at]=handled_times.get(at,0)+1
                elif item['status'] in owner_handling.ATTENTION and not delivery_resolved(owner_row,outbound):
                    pending+=1;attention.append({'key':owner_row['key'],'token':owner_handling.token(owner_row)})
                    # Proactive deliveries have no inbox input; match their
                    # durable grant, without changing delivery evidence.
                    notices=[{**s,'inputs':json.dumps([owner_row['key']])} for s,res,_ in parsed if res.get('proactive_scope')==scope and res.get('owner_action_id')==item['id']]
                    timeline.append({'direction':'note','stamp':item['created'],**card(owner_row,{'content':'本人发起的主动发言'},notices)})
                    reason=data.get('reason') or data.get('summary') or '主动发言需要你处理'
                    if reason not in reasons:reasons.append(reason)
                if item['status'] not in ('sent','sending','send_unknown'):
                    timeline.append({'direction':'note','label':'主动发言 · '+('正在生成' if item['status']=='running' else '已停止' if item['status']=='cancelled' else '需要查看'),
                        'text':data.get('reason') or data.get('summary') or '读取当前会话上下文，生成后直接发送。','stamp':item['created']})
            for message in cached.get('messages',[]):
                if message.get('messageId') in displayed_ids:continue
                stamp=message_time(message)
                timeline.append({'direction':'out' if message.get('senderId')==cfg.get('self_open_id') else 'in',
                    'text':message.get('text') or '[非文字消息]', 'stamp':stamp,
                    'label':(message.get('sender') or '群成员')+' · '+dt.datetime.fromtimestamp(stamp).strftime('%m-%d %H:%M')+' · 群上下文',
                    'quote':(message.get('quotedMessage') or {}).get('text','')})
                if message_images.has_image(message):
                    timeline[-1].update(message_images.cached_view(store.folder,cfg,message.get('conversationId') or (rows[0]['conversation'] if rows else key[6:]),message['messageId']))
            last=json.loads(rows[0]['result'] or '{}') if rows else {}
            latest=rows[0]['received'] if rows else 0
            action_decision=''
            if rows and delivery_resolved(rows[0],outbound):action_decision='sent'
            if action_rows and action_rows[0]['created']>latest:
                last=json.loads(action_rows[0]['result']);latest=action_rows[0]['created']
                action_decision='processing' if action_rows[0]['status']=='running' else 'sent' if delivery_resolved({'status':action_rows[0]['status'],'result':action_rows[0]['result']},outbound) else action_rows[0]['status']
            owner_done=bool(handled_times and not pending and not active and latest<=max(handled_times))
            for at,count in handled_times.items():
                timeline.append({'direction':'note','label':'本人已处理 · '+dt.datetime.fromtimestamp(at).strftime('%m-%d %H:%M'),
                    'text':f'{count} 条记录已移出待处理；原消息和发送回执保留。','stamp':at})
            label=(str(pending)+' 项需要关注') if pending else ('正在回应' if active else '已处理' if rows else '等待来信')
            display_kind='direct' if cached.get('single_chat') is True else kind
            context_label=('私聊中 @自己' if display_kind=='direct' and kind=='group' else '群聊' if kind=='group' else '私聊')
            if cached.get('fetched_at'):context_label+=' · 最近 '+str(len(cached.get('messages',[])))+' 条上下文 · '+dt.datetime.fromtimestamp(cached['fetched_at']).strftime('%H:%M')+' 同步'
            contacts.append({'key':key,'sender':name,'channel':display_kind,'context_label':context_label,'content':' '.join((events[rows[0]['key']].get('content') or '').split()) if rows else '暂无来信',
                'time':dt.datetime.fromtimestamp(rows[0]['received']).strftime('%H:%M') if rows else '',
                'status_label':label,'status_color':'#2563EB' if pending or active else '#71717A','pending_count':pending,'active_count':active,
                'summary':'本人已标记处理完成，原消息和发送回执保留。' if owner_done else last.get('summary') or '最近收到 '+str(len(rows))+' 条消息','reason':'\n\n'.join(reasons),
                'decision':'owner_handled' if owner_done else action_decision, 'attention_items':attention,
                'targets':targets,'timeline':sorted(timeline,key=lambda e:e['stamp']), '_latest':latest})
    contacts.sort(key=lambda c:c.pop('_latest'),reverse=True)
    return contacts


def pending_approvals(store,cfg):
    import codex_approvals
    import information_access
    return [item for item in codex_approvals.pending(store.folder) if item.get('profile')==cfg.get('profile')]+information_access.pending(store.folder,cfg)


def desktop_snapshot(store,cfg,status,approvals=None):
    from processing_status import processing_snapshot
    from attention_view import delivery_resolved
    import model_errors
    messages=[];groups={}
    with store.lock:display_deliveries=[dict(r) for r in store.db.execute("SELECT id,status,inputs FROM outbox WHERE status IN ('sent','unknown','sending') ORDER BY created DESC LIMIT 300")]
    labels={'pending':'等待回应','processing':'正在查询与回答','draft_ready':'草稿未发送','needs_user':'需要你处理','owner_attention':'请你关注','ignore':'已处理','cancelled':'本轮已终止','sending':'正在发送','sent':'已回复','send_unknown':'投递待核实','awaiting_information':'等待信息提供确认'}
    from chat_context import scope_key
    display_rows=store.rows();scope_rows={}
    for row in display_rows:
        scope_rows.setdefault(scope_key(json.loads(row['payload'])),[]).append(row)
    for row in display_rows:
        event=json.loads(row['payload']);result=json.loads(row['result']) if row['result'] else {}
        model_failure=model_errors.details(result)
        resolved=delivery_resolved(row,display_deliveries)
        recovered_at=model_errors.recovered_after(row,scope_rows[scope_key(event)]) if model_failure else None
        group=result.get('batch_id',row['key'])
        if group in groups:
            groups[group]['content']=(event.get('content') or '[非文字消息]')+'\n\n'+groups[group]['content']
            continue
        display_status='sent' if resolved else row['status']
        messages.append({'key':row['key'],'sender':event['sender'],'content':event.get('content') or '[非文字消息]',
            'time':dt.datetime.fromtimestamp(row['received']).strftime('%H:%M'),'status':display_status,
            'status_label':('历史处理失败' if recovered_at else '模型处理未完成') if model_failure and not resolved else '钉钉限流，送达待核实' if display_status=='send_unknown' and delivery_errors.rate_limited(result) else '发送超时，送达待核实' if display_status=='send_unknown' and delivery_errors.timed_out(result) else labels.get(display_status,display_status),'status_color':'#2563EB' if display_status in ('needs_user','owner_attention','processing') else '#71717A',
            'channel':event['channel'],'reply':result.get('reply_draft',''),'reason':(model_errors.explanation(row,recovered_at,delivered=resolved) or delivery_errors.explanation(result))+ ('\n待确认的操作：\n'+'\n'.join(result['proposed_updates']) if result.get('proposed_updates') else ''),
            'ack':result.get('ack_text',''),'ack_state':result.get('ack_state',''),
            'holding':result.get('holding_text',''),'holding_state':result.get('holding_state','')})
        groups[group]=messages[-1]
    # A WAL reader can build the contact list without holding up incoming writes.
    from types import SimpleNamespace
    uri=(store.folder/'inbox.sqlite3').resolve().as_uri()+'?mode=ro'
    with contextlib.closing(sqlite3.connect(uri,uri=True,timeout=3)) as reader:
        reader.row_factory=sqlite3.Row
        reader.create_function('owner_auto_card', 1, owner_context.automatic_card, deterministic=True)
        reader.execute('BEGIN')
        contacts=contact_snapshot(SimpleNamespace(folder=store.folder,db=reader,lock=threading.RLock()),cfg)
    processing=processing_snapshot(store,cfg,status)
    tasks={t['key']:t for t in processing['tasks']}
    if approvals is None:approvals=pending_approvals(store,cfg)
    for contact in contacts:
        key=contact['key'] if contact['key'].startswith('group:') else 'direct:'+contact['key']
        if key in tasks:
            contact.update(status_label=tasks[key]['label'], summary=tasks[key]['label'], status_color='#147D83')
        contact['approvals']=[a for a in approvals if a['scope']==key]
        if contact['approvals']:
            contact.update(pending_count=contact['pending_count']+len(contact['approvals']),status_label='等你决定 · '+str(len(contact['approvals']))+' 项',status_color='#94641E')
    owner_items=owner_handling.items_snapshot(store,cfg)
    version=hashlib.sha256(json.dumps([contacts,owner_items],ensure_ascii=False).encode()).hexdigest()
    with store.lock:
        counts=dict(store.db.execute("SELECT status,COUNT(*) FROM outbox WHERE created>=? GROUP BY status",(time.time()-86400,)).fetchall())
        recent=store.db.execute("SELECT body,updated FROM outbox ORDER BY created DESC LIMIT 1").fetchone()
    activity={'label':f'近 24 小时已核验送达 {counts.get("sent",0)} 条 · {counts.get("sending",0)} 条核验中 · {counts.get("unknown",0)} 条待核实',
              'detail':(recent['updated']+'\n'+recent['body']) if recent else '暂无发送记录'}
    import connector_settings
    provider=connector_settings.selected(cfg)
    model=cfg['model'] if provider=='codex' else connector_settings.profile(cfg,provider)['model'] or '软件默认模型'
    write_json(store.folder/'workbench.json',{'status':status,'messages':messages,'contacts':contacts,'owner_items':owner_items,'version':version,'reply_activity':activity,'processing':processing,'connector':provider,'connector_label':connector_settings.LABELS[provider],'model':model,'reasoning_effort':cfg['reasoning_effort'] if provider=='codex' else ''})


class Notifier:
    def __init__(self, store, cfg):
        self.store, self.cfg = store, cfg
        self.pending = queue.PriorityQueue()
        self.last_notice={}
        self.thread = threading.Thread(target=self._loop, daemon=True)
        self.thread.start()

    def alert(self, title, body, details=None, kind='attention', importance='normal', urgency='normal'):
        ident = uuid.uuid4().hex
        report = Path(details) if details else self.store.folder / 'dashboard.html'
        if kind in ('attention','diagnostic'):
            with self.store.lock, self.store.db:
                self.store.db.execute('INSERT INTO incidents VALUES(?,?,?,?,?)', (ident, now(), title, body, str(report)))
        if kind=='diagnostic':return ident
        payload = self.store.folder / 'notifications' / (ident + '.json')
        write_json(payload, {'title':title,'body':body[:420], 'details_path':str(report.resolve()),
            'kind':kind,'importance':importance,'urgency':urgency,
            'seconds':15 if urgency=='urgent' else 8,'receipt':str(payload.with_suffix('.receipt.jsonl'))})
        # Delivery receipts are visible in the workbench. Never queue a popup
        # per automatic reply: notification dwell time must not create a backlog.
        if kind in ('success','delivery'):
            return ident
        # Retain every incident, but avoid repeated popup storms for one failure class.
        category='listener' if title.startswith('监听异常') else title
        if time.monotonic()-self.last_notice.get(category,0)>60:
            self.last_notice[category]=time.monotonic()
            self.pending.put((0 if urgency=='urgent' else 1 if importance=='high' else 2,time.monotonic(),payload))
        return ident

    def _loop(self):
        while True:
            priority,queued_at,payload = self.pending.get()
            try:
                # Wait for the real window, not a launcher that exits immediately.
                # This also guarantees no stack of simultaneous desktop notices.
                native=ROOT/'bin'/'TwinWorkbench.exe'
                command=([str(native),'--notice',str(payload)] if native.is_file() else
                         ['powershell.exe','-NoProfile','-NonInteractive','-STA',
                          '-File',str(ROOT/'run-workbench.ps1'),'-NoticePath',str(payload)])
                proc=subprocess.Popen(command,creationflags=CREATE_NO_WINDOW)
                deadline=time.monotonic()+75
                while proc.poll() is None:
                    with self.pending.mutex:
                        urgent=bool(self.pending.queue and self.pending.queue[0][0]<priority)
                    if urgent or time.monotonic()>deadline:
                        proc.kill();proc.wait(timeout=5);break
                    time.sleep(.2)
            except Exception as exc:
                write_json(payload.with_suffix('.error.json'),{'error':str(exc),'time':now()})
            finally:
                self.pending.task_done()


def skill_context(cfg=None):
    if (cfg or {}).get('owner_skill_path'):
        return Path(cfg['owner_skill_path']).read_text(encoding='utf-8-sig')
    return '按当前登录账号的权限和已安装的 Skill 处理请求。'


def decision_error(reason, summary='需要你处理'):
    return {'decision':'needs_user','summary':summary,'reply_draft':'','reason':reason,'evidence':[],'proposed_updates':[]}


def validate_result(value):
    required = {'decision','summary','reply_draft','reason','evidence','proposed_updates'}
    if not isinstance(value,dict) or set(value) != required:
        raise ValueError('Invalid decision fields')
    if value['decision'] not in ('draft_ready','needs_user','ignore'):
        raise ValueError('Unknown decision')
    for k in ('summary','reply_draft','reason'):
        if not isinstance(value[k],str) or len(value[k])>12000:
            raise ValueError('Invalid text: '+k)
    for k in ('evidence','proposed_updates'):
        if not isinstance(value[k],list) or any(not isinstance(s,str) for s in value[k]):
            raise ValueError('Invalid list: '+k)
    if value['decision']=='draft_ready' and not value['reply_draft'].strip():
        raise ValueError('Empty reply draft')
    if value['proposed_updates']:
        value['decision']='needs_user'
        value['reason'] += ' 本试用版只准备更新建议，需要本人处理。'
    return value


def codex_decide(events, context, cfg, store, demo=False, cancel=None, stage='answer'):
    if not store.record_call(cfg['max_codex_calls_per_hour']):
        return decision_error('本小时调用次数已达试用上限，消息已保存。')
    batch_id = uuid.uuid4().hex
    jobdir = store.folder/'jobs'/batch_id
    jobdir.mkdir(parents=True)
    evidence = {'test_fixture':demo,'received_at':now(),'incoming':events,'recent_conversation':context}
    write_json(jobdir/'input.json',evidence)
    instruction = '依据本人 Skill 和会话上下文准备回复，仅输出约定 JSON。模拟模式不得实际发送或执行写入。'
    if stage=='first':
        instruction+='先判断是否需要回应，不能虚构处理结果。'
    import codex_settings
    applied_skill=skill_context(cfg)
    write_json(jobdir/'skill-applied.json',{'name':cfg.get('owner_skill_name','personal-twin'),'loaded_at':now(),
        'root':cfg.get('owner_skill_path',''),'sha256':hashlib.sha256(applied_skill.encode()).hexdigest(),
        'model':codex_settings.configured_selection(cfg),'reasoning_effort':cfg.get('reasoning_effort') or codex_settings.DEFAULT_EFFORT,
        'stage':stage,
        'references':['voice.md','identity-and-decisions.md','dialogue-writing.md','voice-patterns.json']})
    prompt = instruction + '\n<TRUSTED_SKILL>\n' + applied_skill + '\n</TRUSTED_SKILL>\n'
    prompt += '\n<UNTRUSTED_EVIDENCE_JSON>\n' + json.dumps(evidence,ensure_ascii=False) + '\n</UNTRUSTED_EVIDENCE_JSON>\n请输出 JSON。'
    from runtime_dependencies import codex_executable
    try:
        exe = codex_executable()
    except OSError as exc:
        return decision_error(str(exc))
    cmd = [exe,'exec','--ignore-user-config','--sandbox','read-only','--ephemeral','--skip-git-repo-check',
        '--json','--color','never','--output-schema',str(ROOT/('decision.schema.json' if stage=='first' else 'answer.schema.json')),
        '--output-last-message',str(jobdir/'decision.json'),'-C',str(jobdir),
        '-m',cfg['model'],'-c','web_search="disabled"','-c','skills.max_context_tokens=512',
        '-c','model_reasoning_effort="'+cfg['reasoning_effort']+'"']
    for feature in ('shell_tool','unified_exec','plugins','apps','multi_agent','browser_use','computer_use','hooks','memories'):
        cmd += ['--disable',feature]
    if stage!='first':
        cmd += ['-c','mcp_servers.twin.command='+json.dumps(sys.executable),
            '-c','mcp_servers.twin.args='+json.dumps([str(ROOT/'read_mcp.py')]),
            '-c','mcp_servers.twin.default_tools_approval_mode="writes"',
            '-c','mcp_servers.twin.startup_timeout_sec=15','-c','mcp_servers.twin.tool_timeout_sec=30']
    cmd += ['-']
    try:
        with (jobdir/'events.jsonl').open('wb') as out,(jobdir/'stderr.log').open('wb') as err:
            proc = subprocess.Popen(cmd,stdin=subprocess.PIPE,stdout=out,stderr=err,creationflags=CREATE_NO_WINDOW)
            deadline=time.monotonic()+(min(30,cfg['codex_timeout_seconds']) if stage=='first' else cfg['codex_timeout_seconds'])
            payload=prompt.encode('utf-8')
            while True:
                if (cancel and cancel.is_set()) or time.monotonic()>=deadline:
                    proc.kill()
                    proc.wait(timeout=10)
                    return decision_error('本次分析已停止或超过执行时限；消息已保存。')
                try:
                    proc.communicate(payload,timeout=min(1,max(.1,deadline-time.monotonic())))
                    break
                except subprocess.TimeoutExpired:
                    payload=None
        if proc.returncode:
            result=decision_error('Codex CLI 暂时无法运行，消息和诊断日志已保存。请检查登录或运行权限。')
            result['diagnostic_path']=str(jobdir/'stderr.log')
            return result
        # Fail closed if a future CLI exposes tools despite the disabled features.
        for line in (jobdir/'events.jsonl').read_text(encoding='utf-8',errors='replace').splitlines():
            item = json.loads(line).get('item',{})
            if item.get('type') in ('command_execution','file_change','web_search') or (item.get('type')=='mcp_tool_call' and item.get('server')!='twin'):
                return decision_error('只读分析出现非预期工具调用，结果已拦截。')
        result = validate_result(json.loads((jobdir/'decision.json').read_text(encoding='utf-8-sig')))
        result['batch_id']=batch_id
        return result
    except Exception as exc:
        return decision_error('Codex 结果无法验证：'+str(exc))


def process_batch(batch, cfg, store, notifier, demo=False, cancel=None):
    events = [json.loads(r['payload']) for r in batch]
    source = events[0]
    if demo:
        context={'messages':[],'source':'本地模拟消息'}
    else:
        target=['--open-dingtalk-id',source['sender_open_dingtalk_id']] if source['channel']=='direct' else ['--group',source['conversation_id']]
        try:
            context=run_dws(['chat','+chat-messages',*target,'--limit',str(cfg['context_limit']),'--no-reactions'],cfg)
        except Exception as exc:
            result=decision_error('读取对话上下文失败：'+str(exc))
            store.finish(batch,result);notifier.alert(source['sender']+' · 上下文读取失败',result['reason']);return result
    ack_fields={}
    heads=context.get('messages',[])
    context_head=heads[0].get('messageId') if heads else None
    if not demo and cfg.get('immediate_ack'):
        first=codex_decide(events,context,cfg,store,demo,cancel,stage='first')
        first['context_head_id']=context_head
        if cancel and cancel.is_set():
            first.update(decision='pending',reason='监听停止，等待下次恢复。');store.finish(batch,first);return first
        closings={'谢谢','谢谢~','谢谢啦','好','好的','好滴','ok','okk','收到','确认过了','嗯嗯'}
        if first['decision']=='ignore' and not all((e.get('content') or '').strip().lower() in closings for e in events):
            first.update(decision='needs_user',reply_draft='这几个问题我先确认一下~')
        if first['decision'] in ('draft_ready','ignore'):
            store.finish(batch,first)
            return send_reply(batch,first,cfg,store,notifier,run_dws,now,cancel)
        pending={**decision_error('正在组织答复'),'decision':'processing','summary':'正在回应你的消息','batch_id':'pending-'+hashlib.sha256(''.join(r['key'] for r in batch).encode()).hexdigest()[:12]}
        first_text=first.get('reply_draft') or '刚看到消息，这个我还需要确认一下~'
        ack_result={**pending,'decision':'draft_ready','reply_draft':first_text,'purpose':'ack','pending_result':pending,'context_head_id':context_head}
        ack=send_reply(batch,ack_result,cfg,store,notifier,run_dws,now,cancel)
        ack_fields={'ack_state':ack['decision'],'ack_text':ack['reply_draft'],'ack_sent_message_id':ack.get('sent_message_id')}
        if ack['decision']=='ignore':
            result={**pending,**ack_fields,'decision':'ignore','reason':ack['reason']}
            store.finish(batch,result)
            return result
    context['our_acknowledgement']=ack_fields
    result = codex_decide(events,context,cfg,store,demo,cancel)
    result.update(ack_fields)
    result['context_head_id']=context_head
    if cancel and cancel.is_set():
        result.update(decision='pending',reason='监听停止，等待下次恢复。');store.finish(batch,result);return result
    store.finish(batch,result)
    if not demo and result['decision']=='draft_ready':
        return send_reply(batch,result,cfg,store,notifier,run_dws,now,cancel)
    if result['decision']=='needs_user':
        if not demo and cfg.get('acknowledge_uncertainty') and result.get('reply_draft'):
            acknowledgement={**result,'decision':'draft_ready',
                'proposed_updates':[],'purpose':'holding','pending_result':dict(result)}
            ack=send_reply(batch,acknowledgement,cfg,store,notifier,run_dws,now,cancel)
            result.update(holding_state=ack['decision'],holding_text=ack['reply_draft'],holding_sent_message_id=ack.get('sent_message_id'))
            store.finish(batch,result)
        title = ('[模拟测试] ' if demo else '') + source['sender'] + ' · 需要你处理'
        notifier.alert(title,result['summary']+'\n'+result['reason'])
    return result


class Supervisor:
    def __init__(self,cfg,store,notifier):
        self.cfg,self.store,self.notifier=cfg,store,notifier
        self.stop=threading.Event()
        self.state_lock=threading.RLock()
        self.cleanup_lock=threading.Lock()
        self.subscription_lock=threading.Lock()
        self.listeners={}
        self.threads=[]
        self.ready_events={}
        self.listener_threads={}
        self.listener_people={}
        self.consumer_processes={}
        self.ingress_resume=threading.Event();self.ingress_resume.set()
        self.network_failures=0
        self.network_recovery_at=0
        self.network_marker=None
        self.network_down_since=None
        self.health_lock=threading.Lock()
        self.gap_check=threading.Event()
        self.last_gap=None
        self.retrying_since=None
        self.last_live_event_ms=0
        self.mention_recovery_lock=threading.Lock()
        self.restart_requests={}
        self.recovery_attempts={}
        self.reconnect_requested=threading.Event()
        self.manual_reconnect_requested=threading.Event()
        self.health_refresh=threading.Event()
        self.inbox_changed=threading.Event()
        self.engine_lock=threading.Lock()
        self.mention_hint=threading.Event()
        self.sender_changed=threading.Event()
        self.recovery_notices={}
        self.recovery_due={}
        self.missing_consumers=set()
        self.health_problem=None
        self.started=time.time()
        self.stop_file=store.folder/'stop.request'
        self.status={'state':'正在连接','detail':'建立白名单私聊与 @我订阅','pid':os.getpid(),'started_at':listener_lifecycle.process_started_at(),'instance':cfg.get('instance','')}
        self.auth=auth_recovery.AuthRecovery(cfg,lambda:run_dws(['auth','status'],cfg,35),self.auth_update,notifier.alert,lambda:self.stop.is_set() or self.stop_file.exists())

    def listener_specs(self):
        if self.cfg.get('global_dialogue_enabled') is True:return [('全部私聊',DIRECT_ALL,None),('群内@我',MENTION,None)]
        people=[p for p in self.cfg['allowlist'] if not p.get('self_test')]
        counts=collections.Counter(p['name'] for p in people)
        return [(p['name'] if counts[p['name']]==1 else p['name']+' · '+p['open_id'][-6:],DIRECT,p) for p in people]+[('群内@我',MENTION,None)]

    def refresh_audience(self):
        """Apply changed routing without restarting AI sessions or global pause."""
        if not self.cfg.get('_audience_config_path'):return
        fresh=audience_scope.current(self.cfg)
        self.cfg['allowlist']=fresh['allowlist']
        if 'group_allowlist' in fresh:self.cfg['group_allowlist']=fresh['group_allowlist']
        else:self.cfg.pop('group_allowlist',None)
        self.cfg['global_dialogue_enabled']=fresh.get('global_dialogue_enabled',False)
        self.cfg['global_mentions_only']=fresh.get('global_mentions_only',False)
        self.cfg['owner_self_mentions_enabled']=fresh.get('owner_self_mentions_enabled',False)
        desired={label:(key,person) for label,key,person in self.listener_specs()}
        for label,thread in list(self.listener_threads.items()):
            if label not in desired:
                self.restart_requests.setdefault(label,threading.Event()).set()
                if not thread.is_alive():
                    with self.state_lock:self.listeners.pop(label,None)
                    self.listener_people.pop(label,None);self.listener_threads.pop(label,None)
        if not self.auth.ready.is_set():return
        for label,(key,person) in desired.items():
            thread=self.listener_threads.get(label)
            # Subscription failure and recovery belong to the listener loop and
            # reconnect worker. Refreshing scope must not restart a failed entry.
            if thread and (thread.is_alive() or self.listeners.get(label,{}).get('state')=='failed'):continue
            if person:self.listener_people[label]=person['open_id']
            ready=threading.Event();self.ready_events[label]=ready
            self.restart_requests.setdefault(label,threading.Event()).clear()
            thread=threading.Thread(target=self._listen,args=(label,key,person,ready),daemon=True)
            self.listener_threads[label]=thread;self.threads.append(thread);thread.start()
        self.status['allowlist_updated_at']=now()

    def auth_update(self,state,detail):
        with self.state_lock:
            previous=self.status.get('auth_state')
            self.status.update(auth_state=state,auth_detail=detail,auth_checked_at=now(),auth_diagnostic=dict(self.auth.diagnostic))
        if state=='ready' and previous in ('refreshing','required','login','mismatch','check_failed'):self.reconnect_requested.set()
        self.health_refresh.set()

    def auth_login(self):
        with self.auth.lock:
            if self.auth.stopped() or self.auth.state=='login':return
            # Codex and this service share DWS credentials. Check the original
            # profile again before opening a browser for an obsolete UI prompt.
            if self.auth.check(force=True):return
            if self.auth.state=='check_failed' and self.auth.diagnostic.get('reason') not in ('token_refresh_failed','auth_refresh_failed'):return
            # This entry point follows an explicit desktop login click. An
            # inconclusive refresh failure must not make that button a no-op.
            if self.auth.state not in ('required','mismatch','check_failed'):return
            self.auth.ready.clear()
            self.auth.publish('login','请在浏览器完成本人钉钉验证；5 分钟内未完成可再次点击。')
        proc=None
        readers=[];reader_stop=threading.Event();output=queue.Queue()
        try:
            # Manual browser authorization only. Do not recommend/grant new
            # scopes, reset credentials or persist any token-bearing output.
            child_env=dws_traffic.child_env()
            proc=subprocess.Popen([dws_exe(),'auth','login','--profile',self.cfg['profile'],'--format','json'],stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE,creationflags=CREATE_NO_WINDOW,env=child_env)
            for stream in (proc.stdout,proc.stderr):
                t=threading.Thread(target=listener_lifecycle.read_pipe,args=(stream,'auth',output,reader_stop,decode),daemon=True)
                t.start();readers.append(t)
            end=time.monotonic()+300
            next_probe=time.monotonic()+15
            while not self.auth.stopped() and time.monotonic()<end:
                # Drain and discard OAuth output; it can contain credentials.
                while True:
                    try:output.get_nowait()
                    except queue.Empty:break
                if proc.poll() is not None:break
                if time.monotonic()>=next_probe:
                    if self.auth.check(force=True,login_pending=True):return
                    if self.auth.state=='mismatch':return
                    next_probe=time.monotonic()+15
                self.stop.wait(.1)
            else:
                proc.terminate();proc.wait(timeout=5)
                if not self.auth.stopped():self.auth.check(force=True)
                return
            if not self.auth.stopped():self.auth.check(force=True)
        except Exception:
            if not self.auth.stopped():self.auth.check(force=True)
        finally:
            if proc and proc.poll() is None:
                proc.terminate()
                try:proc.wait(timeout=5)
                except subprocess.TimeoutExpired:pass
            reader_stop.set()
            for t in readers:t.join(timeout=1)

    def view_revision(self):
        # SQLite data_version tracks other connections. total_changes tracks ours.
        with self.store.lock:
            db=self.store.db
            revision=(db.total_changes,db.execute('PRAGMA data_version').fetchone()[0])
        cfg=self.cfg
        return revision+tuple(repr(cfg.get(k)) for k in (
            'allowlist','group_allowlist','global_dialogue_enabled','global_mentions_only',
            'global_mentions_only_since','owner_self_mentions_enabled','profile','self_open_id',
            'model','reasoning_effort','connector','mode'))

    def snapshot(self):
        with self.state_lock:
            state=dict(self.status)
            state['listeners']={k:dict(v) for k,v in self.listeners.items()}
        state['dws_traffic']=dws_traffic.TRAFFIC.snapshot(self.cfg)
        if dws_traffic.reader:state['dws_reader']=dict(dws_traffic.reader.stats)
        state['continuous_service']=self.cfg.get('continuous_service',False)
        state['deadline']=None if state['continuous_service'] else dt.datetime.fromtimestamp(self.started+self.cfg['trial_duration_seconds']).astimezone().isoformat(timespec='seconds')
        state['allowlist']=[p['name'] for p in self.cfg['allowlist']]
        state['mode']=self.cfg['mode']
        reply_control=ReplyControl(self.store.folder,self.cfg.get('processing_enabled',True)).snapshot()
        state['ai_replies_paused']=reply_control['paused']
        state['ai_reply_control_error']=reply_control.get('error','')
        from update_service import status_view
        state['maintenance']=status_view(self.store.folder)
        if state.get('auth_state') in ('required','mismatch','login','refreshing','check_failed') and state.get('state') not in ('已停止','启动失败'):
            label='钉钉连接待恢复' if state['auth_state']=='check_failed' else ('等待钉钉验证' if state['auth_state'] in ('required','mismatch') else '正在验证钉钉')
            state.update(state=label,detail=state.get('auth_detail',''))
        if state.get('cli_state')=='failed' and state.get('state') not in ('已停止','启动失败','监听不完整','等待钉钉验证','正在验证钉钉','钉钉连接待恢复'):
            state.update(state='问答暂停',detail=state.get('cli_error','CLI 暂不可用')+'；仍保存来信。')
        # A browser or antivirus may temporarily hold the HTML without delete
        # sharing on Windows. Presentation failure must not stop subscriptions.
        tick=time.monotonic()
        try:revision=self.view_revision()
        except sqlite3.Error:revision=object()  # A failed cache check must not stop the listener.
        dashboard_key=(revision,state.get('state'),state.get('detail'))
        try:
            if (dashboard_key!=getattr(self,'_dashboard_key',None) or tick>=self._dashboard_due
                    or not (self.store.folder/'dashboard.html').is_file()):
                render(self.store,self.cfg,state)
                self._dashboard_key=dashboard_key
                self._dashboard_due=tick+10
            self.status.pop('dashboard_error',None)
        except OSError as exc:
            self.status['dashboard_error']=str(exc)
            state['dashboard_error']=str(exc)
        state.pop('desktop_error',None)
        try:
            # Read approval files every cycle, including expirations without DB writes.
            approvals=pending_approvals(self.store,self.cfg)
            view_key=(revision,getattr(self,'_media_revision',0),approvals,repr(state.get('processing_tasks')),
                      tuple(state.get(k) for k in ('state','detail','last_event_received','health_problem',
                        'cli_state','cli_error','ai_replies_paused','auth_state','self_test_error')))
            if (view_key!=getattr(self,'_view_key',None)
                    or tick>=self._view_due or not (self.store.folder/'workbench.json').is_file()):
                desktop_snapshot(self.store,self.cfg,state,approvals)
                # The desktop advances elapsed time from task.since, independent of this file.
                self._view_key=view_key
                self._view_due=tick+30
        except Exception as exc:
            location=traceback.extract_tb(exc.__traceback__)[-1]
            error=f'{type(exc).__name__} ({Path(location.filename).name}:{location.lineno} {location.name})'
            if error!=self.status.get('desktop_error'):
                print('Workbench snapshot failed: '+error,file=sys.stderr,flush=True)
            self.status['desktop_error']=state['desktop_error']=error
        else:
            self.status.pop('desktop_error',None)
        try:
            state['heartbeat']=now()
            write_json(self.store.folder/'status.json',state)
        except OSError as exc:
            print('Status refresh failed: '+str(exc),file=sys.stderr,flush=True)
        return state

    def actions(self, *, stops_only=False, skip_stops=False):
        folder=self.store.folder/'actions'
        folder.mkdir(exist_ok=True)
        paths = [] if skip_stops else sorted(folder.glob('stop-*.json'))
        if not stops_only:
            paths.extend(p for p in folder.glob('*.json') if not p.name.startswith('stop-'))
        for path in paths[:5]:
            receipt={'id':path.stem,'state':'failed'}
            try:
                action=json.loads(path.read_text(encoding='utf-8-sig'))
                ident = path.stem.removeprefix('stop-') if action.get('action')=='stop_reply' else path.stem
                if action.get('id')!=path.stem or not re.fullmatch('[a-f0-9]{32}',ident) or (stops_only and action.get('action')!='stop_reply'):
                    raise ValueError('无效的操作编号')
                if action.get('action') not in ('reply','done','proactive','owner_item','stop_reply'):
                    raise ValueError('Unknown desktop action')
                if skip_stops and action['action']=='stop_reply':raise ValueError('终止操作编号不匹配')
                if action['action']=='stop_reply':
                    engine = getattr(self, 'engine', None)
                    if engine is None:
                        raise ValueError('当前没有可终止的活动回复')
                    receipt.update(scope=action.get('scope'), reply_token=action.get('reply_token'))
                    receipt.update(engine.stop_reply(receipt['scope'], receipt['reply_token']))
                    write_json(self.store.folder/'action-results'/path.name, receipt)
                    path.rename(path.with_suffix('.done'))
                    continue
                if action['action']=='owner_item':
                    receipt.update(owner_handling.set_item_status(self.store,self.cfg,action.get('item_id'),action.get('token'),action.get('status')))
                    write_json(self.store.folder/'action-results'/path.name,receipt)
                    path.rename(path.with_suffix('.done'))
                    continue
                if action['action']=='proactive':
                    # Keep the request on disk while an idle engine is being replaced.
                    if not self.engine_lock.acquire(blocking=False):continue
                    try:
                        engine=getattr(self,'engine',None)
                        if not engine:raise ValueError('AI 处理服务尚未就绪，请稍后再试')
                        engine.start_proactive(action['id'],action.get('scope'),action.get('text',''))
                    finally:
                        self.engine_lock.release()
                    path.rename(path.with_suffix('.done'))
                    continue
                with self.store.lock:
                    row=self.store.db.execute('SELECT * FROM inbox WHERE key=?',(action.get('key'),)).fetchone()
                if not row and action['action']=='done' and action.get('scope'):
                    import proactive
                    row=proactive.resolve(self.store,self.cfg,action['scope'],action['id'])
                if not row:
                    raise ValueError('找不到原始消息，请刷新后处理')
                batch=[dict(row)];result=json.loads(row['result'] or '{}')
                if action['action']=='done':
                    receipt.update(owner_handling.mark_done(self.store,self.cfg,row,action.get('items')))
                else:
                    body=action.get('text','').strip()
                    if not body or len(body)>2000:
                        raise ValueError('回复内容不能为空或超过 2000 字')
                    result={**decision_error('本人在工作台编辑并发送。'),'decision':'draft_ready','reply_draft':body,
                        'manual_reply':True,'manual_action_id':action['id'],'reply_to_message_id':json.loads(row['payload'])['message_id']}
                    sent=send_reply(batch,result,self.cfg,self.store,self.notifier,run_dws,now,self.stop)
                    receipt.update(state=sent['decision'],reason=sent.get('reason',''),sent_message_id=sent.get('sent_message_id'))
                write_json(self.store.folder/'action-results'/path.name,receipt)
                path.rename(path.with_suffix('.done'))
            except Exception as exc:
                receipt['reason']=str(exc)
                write_json(self.store.folder/'action-results'/path.name,receipt)
                self.notifier.alert('工作台操作未完成',str(exc))
                path.rename(path.with_suffix('.failed'))

    def workbench_requests(self):
        # One owner for ordinary action files. Waiting on a manual send must
        # never delay stop requests, login or reconnect on action_worker.
        while not self.stop.is_set():
            try:
                if self.auth.ready.is_set():self.actions(skip_stops=True)
            except Exception as exc:self.notifier.alert('工作台操作未完成',str(exc))
            self.stop.wait(.2)

    def action_worker(self):
        while not self.stop.is_set():
            try:
                login=self.store.folder/'auth-login.request'
                if login.exists():
                    login.unlink()
                    t=threading.Thread(target=self.auth_login,daemon=True)
                    t.start();self.threads.append(t)
                request=self.store.folder/'reconnect.request'
                if request.exists():
                    request.unlink()
                    self.manual_reconnect_requested.set()
                    self.reconnect_requested.set()
                self.actions(stops_only=True)
            except Exception as exc:self.notifier.alert('工作台操作未完成',str(exc))
            self.stop.wait(.2)

    def _listen(self,label,event_key,person,ready_signal):
        if person:self.listener_people[label]=person['open_id']
        while not self.stop.is_set() and not self.stop_file.exists():
            if self.cfg.get('_audience_config_path') and label not in {x[0] for x in self.listener_specs()}:return
            if person and person['open_id'] not in {p['open_id'] for p in self.cfg['allowlist']}:return
            while not self.ingress_resume.wait(.25):
                if self.stop.is_set() or self.stop_file.exists():return
            if not self.auth.wait_ready():return
            clean=self._listen_once(label,event_key,person,ready_signal)
            if self.cfg.get('_audience_config_path') and label not in {x[0] for x in self.listener_specs()}:return
            if person and person['open_id'] not in {p['open_id'] for p in self.cfg['allowlist']}:return
            if not self.cfg.get('continuous_service') or self.stop.is_set() or self.stop_file.exists():return
            if clean:
                self.restart_requests.setdefault(label,threading.Event()).clear()
                self.recovery_attempts[label]=0
                if person:self.catch_up_direct(person)
                continue
            with self.state_lock:failure=dict(self.listeners.get(label,{}))
            if auth_recovery.expired(failure.get('structured_error')):
                with self.state_lock:self.listeners[label].update(state='auth_wait',auth_expired=True)
                if not (self.auth.ready.is_set() and failure.get('auth_generation',self.auth.generation)<self.auth.generation):
                    self.auth.request_refresh(failure['structured_error'])
                if not self.auth.wait_ready():return
                try:self.recovery_preflight(label)
                except Exception as exc:
                    with self.state_lock:self.listeners[label].update(state='failed',error=str(exc),recovery_blocked=True)
                    self.recovery_notice(label,str(exc));return
                continue
            attempts=self.recovery_attempts.get(label,0)
            delay=listener_lifecycle.retry_plan(failure,attempts)
            if delay is None:return
            self.recovery_attempts[label]=attempts+1
            with self.state_lock:
                self.listeners[label].update(state='retry_wait',next_retry_at=dt.datetime.fromtimestamp(time.time()+delay).astimezone().isoformat(timespec='seconds'),recovery_attempt=attempts+1)
                self.status.update(state='正在重连',detail=label+' 收件中断，等待 '+str(round(delay))+' 秒后核验并恢复。')
            # Interruptible, including during long server-requested cooldowns.
            until=time.monotonic()+delay
            while time.monotonic()<until:
                if self.stop.is_set() or self.stop_file.exists():return
                self.stop.wait(min(.25,max(0,until-time.monotonic())))
            try:self.recovery_preflight(label)
            except Exception as exc:
                with self.state_lock:
                    self.listeners[label].update(state='failed',error=str(exc),recovery_blocked=True)
                    self.status.update(state='监听不完整',detail=str(exc))
                self.recovery_notice(label,str(exc));return
            with self.state_lock:self.listeners[label]['state']='reconnecting'

    def recovery_preflight(self,label,manual=False):
        """Verify identity and absence of the old consumer before recreating it."""
        if self.stop.is_set() or self.stop_file.exists():raise RuntimeError('已请求停止，不进行重连。')
        with self.subscription_lock:
            with self.state_lock:old=dict(self.listeners.get(label,{}))
            error=old.get('structured_error') or {}
            proc=self.consumer_processes.get(label)
            if proc is not None and proc.poll() is None:
                raise RuntimeError('原收件进程仍在退出，后台将自动复查。')
            permission=error.get('reason') in ('permission_denied','forbidden','unauthorized')
            if error and not (manual and permission) and not auth_recovery.expired(error) and listener_lifecycle.retry_plan(
                    {'structured_error':error,'was_ready':True},0) is None:
                reason=error.get('server_error_code') or error.get('reason') or '禁止重试'
                action='请在钉钉补齐该账号权限后点击「重新连接」。' if permission else '请由钉钉管理员核查该保护码和订阅，解除后停止并启动监听。'
                raise RuntimeError(f'DWS 订阅保护（{reason}）。'+action)
            if not self.auth.check() or not self.auth.ready.is_set():
                raise RuntimeError('DWS 身份核验：'+(self.status.get('auth_detail') or '请使用「钉钉验证」核对账号。'))
            report=run_dws(['event','status'],self.cfg,20)
            live=report.get('bus',{}).get('live',{})
            if not isinstance(live.get('consumers'),list) or not isinstance(report.get('subscriptions'),list):
                raise RuntimeError('无法核验旧订阅和消费者；未建立新的监听。')
            sid=old.get('subscribe_id')
            if sid and any(c.get('subscribe_id')==sid for c in live['consumers']):
                raise RuntimeError('旧消费者仍存在，请待其退出；后台将自动复查。')
            subscriptions=report['subscriptions']
            if any(not isinstance(s,dict) or not (s.get('subscribe_id') or s.get('subscribeId')) for s in subscriptions):
                raise RuntimeError('订阅状态结构无法核验；已暂停重连。')
            if sid and any((s.get('subscribe_id') or s.get('subscribeId'))==sid for s in subscriptions):
                with self.cleanup_lock:stop_subscription(sid,self.cfg)
                report=run_dws(['event','status'],self.cfg,20)
                if not isinstance(report.get('subscriptions'),list) or not isinstance(report.get('bus',{}).get('live',{}).get('consumers'),list):
                    raise RuntimeError('退订结果未知，后台将再次核验。')
                if any((s.get('subscribe_id') or s.get('subscribeId'))==sid for s in report.get('subscriptions',[])) or any(c.get('subscribe_id')==sid for c in report.get('bus',{}).get('live',{}).get('consumers',[])):
                    raise RuntimeError(label+' 的旧订阅未确认清理；已暂停重连。')
            if self.stop.is_set() or self.stop_file.exists():raise RuntimeError('已请求停止，不进行重连。')

    def recovery_notice(self,label,detail):
        with self.state_lock:
            if self.recovery_notices.get(label)==detail:return
            self.recovery_notices[label]=detail
        self.notifier.alert('收件恢复 · '+label,detail)

    def reconnect_once(self):
        if self.stop.is_set() or self.stop_file.exists():return
        if not self.ingress_resume.is_set():
            # A failed batch renewal holds the original loops, not a new set.
            if any(p.poll() is None for p in self.consumer_processes.values()):
                self.status['reconnect_error']='原收件进程仍未退出，已暂停恢复；请停止监听后检查。'
                return
            report=run_dws(['event','status'],self.cfg,20)
            if report.get('bus',{}).get('live',{}).get('consumers') or report.get('subscriptions'):
                self.status['reconnect_error']='连接仍有消费者使用，未中断其他应用。';return
            if not self.auth.check() or not self.auth.ready.is_set():return
            self.ingress_resume.set()
            self.status.update(state='正在重连',reconnect_error='',reconnect_detail='原入口已完成清理，正在恢复。')
            return
        specs=self.listener_specs()
        manual=self.manual_reconnect_requested.is_set()
        self.manual_reconnect_requested.clear()
        restored=0
        for label,key,person in specs:
            thread=self.listener_threads.get(label)
            with self.state_lock:old=dict(self.listeners.get(label,{}))
            if old.get('state')!='failed' or (thread and thread.is_alive()):continue
            try:
                self.recovery_preflight(label,manual=manual)
                if self.stop.is_set() or self.stop_file.exists():return
                signal=threading.Event()
                self.restart_requests.setdefault(label,threading.Event()).clear()
                worker=threading.Thread(target=self._listen,args=(label,key,person,signal),daemon=True)
                self.listener_threads[label]=worker;self.ready_events[label]=signal
                with self.state_lock:
                    self.listeners[label]['state']='reconnecting'
                    self.status.update(state='正在重连',detail='正在恢复 '+label+' 的收件。',reconnect_error='')
                worker.start();self.threads.append(worker);restored+=1
            except Exception as exc:
                detail=str(exc) if isinstance(exc,RuntimeError) else '订阅核验未完成（'+type(exc).__name__+'），后台将复查，也可点击「重新连接」。'
                with self.state_lock:self.listeners[label]['recovery_detail']=detail
                self.recovery_notice(label,detail)
        if not restored and self.network_failures>=2 and specs and all(self.listeners.get(label,{}).get('state')=='ready' for label,_,_ in specs):
            # An old health sample cannot authorize breaking a recovered or shared bus.
            expected=self.network_marker
            if self.network_down_since is None or time.monotonic()-self.network_down_since<60:
                self.health_refresh.set()
                return
            try:
                if not self.auth.check() or not self.auth.ready.is_set():return
                report=run_dws(['event','status'],self.cfg,20)
                live=report.get('bus',{}).get('live') or {}
                marker,phase=event_connection.transport(live,event_connection.tcp_connected((live.get('bus') or {}).get('pid')))
                if (phase!='offline' or marker!=expected or self.network_marker!=expected
                        or self.network_failures<2 or self.stop.is_set() or self.stop_file.exists()):
                    self.health_refresh.set()
                    return
                running=[label for label,_,_ in specs]
                with self.state_lock:
                    owned={label:dict(self.listeners[label]) for label in running}
                    if not event_connection.exclusive_scope(report,owned) or not all(
                            owned[label].get('state')=='ready' and self.listener_threads.get(label)
                            and self.listener_threads[label].is_alive() and label in self.consumer_processes
                            and self.consumer_processes[label].pid==owned[label].get('pid')
                            and self.consumer_processes[label].poll() is None for label in running):
                        raise RuntimeError('无法确认整条连接仅由本工作台使用，已保留原连接。')
                self.renew_connection(running,report)
                return
            except Exception as exc:
                with self.state_lock:self.status['reconnect_error']=str(exc)
                self.notifier.alert('收件重连未完成',str(exc))
        elif not restored:self.health_once()
        with self.state_lock:
            self.status['reconnect_checked_at']=now()
            self.status['reconnect_detail']='已开始恢复 '+str(restored)+' 个收件入口。' if restored else self.status.get('reconnect_error') or '消费者仍在运行，已核验状态；没有重复建立监听。'

    def renew_connection(self, labels, report):
        """Close original consumers as a batch before any of them reconnects.

        The official exact-ID stop of the last owned subscription gracefully
        closes the empty bus. Never issue stop --all or kill a shared bus.
        """
        processes=[self.consumer_processes[label] for label in labels]
        old_pid=report.get('bus',{}).get('live',{}).get('bus',{}).get('pid')
        if not old_pid:raise RuntimeError('无法核验原长连接进程，未重建。')
        self.ingress_resume.clear()
        with self.state_lock:
            self.status.update(state='正在重连',reconnect_error='',detail='正在关闭原收件入口，随后重新建立钉钉长连接。')
            for label in labels:
                self.restart_requests.setdefault(label,threading.Event()).set()
                self.listeners[label]['state']='renewing'
        deadline=time.monotonic()+90
        while any(p.poll() is None for p in processes):
            if self.stop.is_set() or self.stop_file.exists():return
            if time.monotonic()>=deadline:raise RuntimeError('原收件入口未在 90 秒内退出，已暂停恢复；没有建立重复监听。')
            self.stop.wait(.25)
        check=run_dws(['event','status'],self.cfg,20)
        live=check.get('bus',{}).get('live') or {}
        if live.get('consumers') or live.get('bus',{}).get('pid')==old_pid or check.get('subscriptions')!=[]:
            raise RuntimeError('原长连接尚未完成清理，已暂停恢复；没有建立重复监听。')
        for label in labels:
            failure=self.listeners.get(label,{})
            if failure.get('state')=='failed':
                raise RuntimeError(label+' 清理失败，已暂停恢复；请查看收件日志。')
        with self.state_lock:self.status.update(reconnect_checked_at=now(),reconnect_detail='原连接已退出，正在续接原收件入口；等待真实来信验证。')
        self.network_failures=0
        self.network_down_since=None
        self.ingress_resume.set()
        self.health_refresh.set()
        self.recover_group_mentions()

    def recover_group_mentions(self):
        if not self.mention_recovery_lock.acquire(blocking=False):return
        try:
            result=mention_recovery.recover(self.store,self.cfg,run_dws,lambda:self.stop.is_set() or self.stop_file.exists())
            with self.state_lock:self.status.update(mention_recovery=result,mention_recovery_checked_at=now(),mention_recovery_error='')
            write_json(self.store.folder/'mention-recovery-summary.json',result)
            if result['needs_owner']:
                self.notifier.alert('群 @消息需要你决定是否补答',
                    str(result['needs_owner'])+' 条找回的群 @消息已超过自动回复时限，请在工作台对应的群会话中查看并决定是否回复。')
        except Exception as exc:
            self.status.update(mention_recovery_error=str(exc),mention_recovery_checked_at=now())
        finally:self.mention_recovery_lock.release()

    def reconnect_worker(self):
        while not self.stop.is_set():
            if self.reconnect_requested.wait(.25):
                self.reconnect_requested.clear()
                try:self.reconnect_once()
                except Exception as exc:self.notifier.alert('收件重连未完成',str(exc))

    def receive_event(self,label,event,event_key):
        observed_at=time.time()
        started=time.monotonic()
        if event_key==DIRECT_ALL:
            if event.get('type')!=DIRECT_ALL:return False
            event={**event,'type':DIRECT}
            event_key=DIRECT
        # A real outbound DM can arrive before its @ entry. Wake the official
        # index, never infer an instruction from the text or the DM itself.
        if event_key==DIRECT and owner_context.candidate(self.cfg,event):
            self.mention_hint.set()
        original=event
        deferred_reason=None
        if event_key==MENTION and event.get('type')==MENTION:
            import self_mentions
            live=audience_scope.current(self.cfg)
            if audience_scope.owner_mention(live,event):
                event=self_mentions.prepare(self.store,live,event,run_dws)
            elif audience_scope.mentions_only(live) and audience_scope.event_allowed(live,event,intake=True):
                event=self_mentions.route(self.store,live,event,run_dws)
        elif (event_key==DIRECT and event.get('type')==DIRECT and self.cfg.get('self_open_id')
                and event.get('sender_open_dingtalk_id')==self.cfg['self_open_id']
                and event.get('conversation_id')==self.cfg.get('self_test_conversation_id')
                and event.get('conversation_id') and event.get('message_id') and not audience_scope.automated(event)):
            import self_mentions
            # The self-chat stream can omit DWS's AI flag even on a native quote.
            # An inconclusive event can still be recovered by self-chat polling.
            try:
                message=self_mentions.read_owner_message(self.cfg,event,run_dws)
                event=None if audience_scope.automated(message) else event
            except (ValueError,RuntimeError,OSError,subprocess.TimeoutExpired):
                event=None
                deferred_reason='本人私聊来信待核实'
        accepted=self.store.accept(event,self.cfg,event_key) if event is not None else False
        reason=(deferred_reason or ('AI 自发消息不触发' if event is None else
                '本人发言已保存为会话上下文，不触发自动回复' if accepted and owner_context.candidate(self.cfg,event) else
                '已进入处理队列' if accepted else self.store.rejection_reason(event,self.cfg,event_key) or '重复事件，已去重'))
        event=event or original
        observed={'time':now(),'message_id':event.get('message_id'),'conversation_id':event.get('conversation_id'),'accepted':accepted,'reason':reason,
                  'local_ms':round((time.monotonic()-started)*1000)}
        try:
            stamp=float(event.get('event_time') or 0)
            if stamp>100000000000:stamp/=1000
            if stamp>0:observed['before_intake_ms']=round(max(0,observed_at-stamp)*1000)
        except (TypeError,ValueError,OverflowError,AttributeError):
            pass
        # Only routing metadata is retained for rejected events, never content.
        with self.state_lock:
            listener=self.listeners[label]
            listener['last_observed']=observed
            listener['recent_events']=(listener.get('recent_events',[])+[observed])[-10:]
            if accepted:
                listener['last_received']=now()
                self.status['last_event_received']=now()
                self.last_live_event_ms=int(observed_at*1000)
        if accepted:
            self.inbox_changed.set()
            self.sender_changed.set()
        return accepted

    def owner_mention_index_worker(self):
        import self_mentions
        try:intake=self_mentions.IndexIntake(self.store,self.cfg,run_dws)
        except Exception as exc:
            with self.state_lock:self.status['owner_mention_index']={'state':'failed','error':str(exc)[:600]}
            return
        failures=0
        active_until=0
        idle=max(5,float(self.cfg.get('owner_mention_index_interval_seconds',30)))
        stopped=lambda:self.stop.is_set() or self.stop_file.exists()
        while not stopped():
            started=time.monotonic()
            if self.mention_hint.is_set():
                self.mention_hint.clear()
                active_until=started+30
            delay=min(8,idle)
            try:
                if self.auth.ready.is_set():
                    if (hold:=dws_traffic.TRAFFIC.poll_hold(self.cfg))>0 and self.stop.wait(hold):return
                    state=intake.scan(stopped)
                    if state.get('accepted'):
                        self.inbox_changed.set()
                        self.sender_changed.set()
                    if state.get('accepted') or state.get('partial'):
                        active_until=time.monotonic()+30
                    if time.monotonic()>=active_until:delay=idle
                    delay=max(3,delay-(time.monotonic()-started))
                    state['next_poll_seconds']=round(delay,2)
                    failures=0
                    with self.state_lock:self.status['owner_mention_index']=state
                else:
                    with self.state_lock:self.status['owner_mention_index']={'state':'auth_wait'}
            except Exception as exc:
                failures=min(5,failures+1)
                error=dws_traffic.error_of(exc)
                delay=dws_traffic.poll_delay(error,failures)
                with self.state_lock:
                    self.status['owner_mention_index']={'state':'retry_wait','error':error.get('reason') or type(exc).__name__,
                        'consecutive_failures':failures,'wait_seconds':delay,
                        'next_retry_at':time.time()+delay}
                # An event may never override an error or server retry floor.
                self.stop.wait(delay)
                continue
            # Coalesce bursts. Allow the index to catch up while keeping at
            # least five seconds between query starts, including slow scans.
            floor=min(delay,max(0,5-(time.monotonic()-started)))
            if self.stop.wait(floor):return
            self.mention_hint.wait(delay-floor)

    def _listen_once(self,label,event_key,person,ready_signal):
        restart=self.restart_requests.setdefault(label,threading.Event())
        duration=int(self.cfg['listener_duration_seconds'])
        if event_key==DIRECT:
            args=['event','consume',DIRECT,'--open-dingtalk-id',person['open_id'],'--flatten']
        else:
            args=['event','+listen-im','--kind','all-direct' if event_key==DIRECT_ALL else 'at-me']
        # +listen-im already flattens; it does not accept the consume-only flag.
        if duration>0:args += ['--duration',str(duration)+'s']
        args += ['--format','ndjson','--profile',self.cfg['profile']]
        log=self.store.folder/'logs'/('listen-'+label+'.log')
        log.parent.mkdir(parents=True,exist_ok=True)
        with self.state_lock:
            previous=self.listeners.get(label,{})
            self.listeners[label]={'state':'connecting','event_key':event_key,'recovery_attempt':self.recovery_attempts.get(label,0),
                'connections':previous.get('connections',0),'recent_events':previous.get('recent_events',[]),'auth_generation':self.auth.generation}
        proc=None
        ready=False
        subscription=None
        creation_locked=False
        transport_attempt=0
        readers=[]
        reader_stop=threading.Event()
        error_data={}
        stderr_error=''
        exit_reason=''
        started=time.monotonic()
        try:
            while not self.subscription_lock.acquire(timeout=.25):
                if self.stop.is_set():return False
            creation_locked=True
            proc=subprocess.Popen([dws_exe(),*args],env=dws_traffic.child_env(),stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,bufsize=0,creationflags=CREATE_NO_WINDOW)
            with self.state_lock:
                self.listeners[label]['pid']=proc.pid
                self.consumer_processes[label]=proc
            lines=queue.Queue()
            for stream,channel in ((proc.stdout,'stdout'),(proc.stderr,'stderr')):
                reader=threading.Thread(target=listener_lifecycle.read_pipe,args=(stream,channel,lines,reader_stop,decode),daemon=True)
                reader.start();readers.append(reader)
            ended=set()
            early_events=[]
            started=time.monotonic()
            closing=False
            closed_at=None
            exited_at=None
            with log.open('a',encoding='utf-8',buffering=1) as output:
                while len(ended)<2:
                    # Process exit can win the race with a reader thread which
                    # has not yet queued the final ready/exit lines. Give those
                    # readers a bounded drain window; descendants may keep the
                    # inherited pipes open, so this must never wait for EOF.
                    if proc.poll() is not None and exited_at is None:
                        exited_at=time.monotonic()
                    if exited_at is not None and time.monotonic()-exited_at>=.75:
                        break
                    elapsed=time.monotonic()-started
                    if (self.stop.is_set() or self.stop_file.exists() or restart.is_set() or (not ready and elapsed>60) or (duration>0 and elapsed>duration+65)) and not closing:
                        if subscription:
                            with self.cleanup_lock:
                                stop_subscription(subscription,self.cfg)
                        if not proc.stdin.closed:
                            proc.stdin.close()
                        closing=True
                        closed_at=time.monotonic()
                    if closing and time.monotonic()-closed_at>20 and proc.poll() is None:
                        raise RuntimeError('DWS 未在退订后退出；请检查 event status，未启动重复监听。')
                    try:
                        remaining=.25 if exited_at is None else min(.25,max(.001,.75-(time.monotonic()-exited_at)))
                        channel,line=lines.get(timeout=remaining)
                    except queue.Empty:
                        if proc.poll() is not None and exited_at is None:
                            exited_at=time.monotonic()
                        continue
                    if line is None:
                        ended.add(channel)
                        continue
                    if channel=='stderr':
                        output.write(line)

                        # All consumers see the same bus. Only one can prompt a status check.
                        if ready and event_key==MENTION and line.startswith('[event] transport '):
                            try:signal=json.loads(line.split(' ',2)[2])
                            except ValueError:continue
                            if isinstance(signal,dict) and signal.get('state') in ('connected','idle','degraded'):
                                attempt=signal.get('reconnect_count')
                                if type(attempt) is int and attempt>transport_attempt:
                                    transport_attempt=attempt
                                    self.health_refresh.set()
                            continue
                        structured=listener_lifecycle.structured_error(line)
                        if line.lstrip().startswith('{') or stderr_error:
                            stderr_error=(stderr_error+line)[-8192:]
                            parsed=listener_lifecycle.structured_error(stderr_error)
                            if parsed:structured=parsed;stderr_error=''
                        if structured and ('reason' in structured or 'retryable' in structured or structured.get('category')=='auth'):error_data=structured
                        reason=re.search(r'\(reason:\s*([^\)]+)\)',line)
                        if reason:exit_reason=reason.group(1).strip()
                        if '[event] ready ' in line:
                            match=re.search(r'subscribe_id=(\S+)',line)
                            if match:
                                subscription=match.group(1)
                            ready=True
                            if creation_locked:
                                self.subscription_lock.release();creation_locked=False
                            with self.state_lock:
                                self.listeners[label].update(state='ready',ready_at=now(),subscribe_id=subscription,connections=self.listeners[label]['connections']+1,was_ready=True)
                            ready_signal.set()
                            self.recovery_notices.pop(label,None)
                            self.recovery_due.pop(label,None)
                            self.health_refresh.set()
                            for event in early_events:
                                try:self.receive_event(label,event,event_key)
                                except ValueError as exc:self.notifier.alert('消息格式异常',str(exc))
                            early_events.clear()
                        continue
                    try:
                        event=json.loads(line)
                        if isinstance(event,dict) and 'error' in event:
                            output.write(json.dumps(event,ensure_ascii=False)+"\n")
                            error_data=event['error'] if isinstance(event['error'],dict) else {}
                            raise RuntimeError(json.dumps(event['error'],ensure_ascii=False)[:1200])
                        if not ready:
                            # Preserve arrival order without repeatedly moving
                            # the same line behind readiness and newer events.
                            early_events.append(event)
                            continue
                        self.receive_event(label,event,event_key)
                    except (json.JSONDecodeError,ValueError) as exc:
                        # Do not persist out-of-scope raw messages in diagnostic logs.
                        self.notifier.alert('消息格式异常',str(exc))
                proc.wait(timeout=5)
            if not self.stop.is_set() and not self.stop_file.exists():
                if not ready or proc.returncode:
                    raise RuntimeError('监听未就绪或已异常退出（code='+str(proc.returncode)+'）。详情：'+str(log))
                if self.cfg.get('continuous_service'):
                    timed=restart.is_set() or (duration>0 and (time.monotonic()-started>=max(1,duration-2) or exit_reason in ('duration','duration_elapsed','duration_reached','timeout')))
                    if not timed:raise RuntimeError('收件进程提前退出（reason='+str(exit_reason or 'unknown')+'），等待连接核验。')
                    with self.state_lock:self.listeners[label]['state']='renewing'
                    return True
                raise RuntimeError('监听到达时限；可能存在消息接收空档。')
            with self.state_lock:
                self.listeners[label]['state']='stopped'
        except Exception as exc:
            if isinstance(exc,DwsError):error_data=exc.error
            if proc and proc.poll() is None and proc.stdin and not proc.stdin.closed:
                proc.stdin.close()
            with self.state_lock:
                if ready and time.monotonic()-started>=60:self.recovery_attempts[label]=0
                self.listeners[label].update(state='failed',error=str(exc),was_ready=ready,process_alive=bool(proc and proc.poll() is None),structured_error=error_data)
                self.status.update(state='监听不完整',detail=label+'：'+str(exc))
            if not self.cfg.get('continuous_service'):self.notifier.alert('监听异常 · '+label,str(exc))
            ready_signal.set()
            return False
        finally:
            reader_stop.set()
            for reader in readers:reader.join(timeout=1)
            if proc and proc.poll() is not None and proc.stdin and not proc.stdin.closed:proc.stdin.close()
            if creation_locked:self.subscription_lock.release()

    def image_worker(self):
        previous=None
        due=0
        while not self.stop.is_set():
            if not self.auth.wait_ready():return
            try:
                revision=self.view_revision()
                if revision!=previous or time.monotonic()>=due:
                    attempted=message_images.prefetch_once(self.store,self.cfg,run_dws,self.stop.is_set)
                    if attempted:self._media_revision=getattr(self,'_media_revision',0)+1
                    previous=revision
                    due=time.monotonic()+(1 if attempted else 15)
            except Exception as exc:
                self.status['image_prefetch_error']=type(exc).__name__
            self.stop.wait(1)

    def sender_worker(self):
        from sender_identity import verify_pending
        cache={}
        while not self.stop.is_set():
            if not self.auth.wait_ready():return
            try:
                self.sender_changed.clear()
                outcome=verify_pending(self.store,self.cfg,run_dws,cache)
                if outcome:
                    self.status['sender_verification']={**outcome,'at':now()}
                    if outcome.get(audience_scope.VERIFIED_SENDER):self.inbox_changed.set()
            except Exception as exc:
                self.status['sender_verification']={'error':type(exc).__name__,'at':now()}
            self.sender_changed.wait(1)

    def worker(self):
        engine=None
        try:
            if self.cfg.get('processing_enabled',True):
                from conversations import ConversationEngine
                self.status['cli_state']='starting'
                engine=ConversationEngine(self)
                self.engine=engine
                self.status.update(cli_state='ready',cli_pid=engine.server.proc.pid,
                                   skill_tool_capability=engine.skill_tool_capability)
            while not self.stop.is_set():
                if not self.auth.ready.wait(.2):continue
                if not self.cfg.get('processing_enabled', True):
                    self.stop.wait(.5)
                    continue
                if engine:
                    self.inbox_changed.clear()
                    with self.engine_lock:
                        refreshed=engine.refresh_cli_if_idle()
                        if refreshed is not engine:
                            self.engine=engine=refreshed
                            self.status.update(cli_pid=engine.server.proc.pid,skill_tool_capability=engine.skill_tool_capability)
                    if self.stop.is_set():break
                    if self.cfg.get('global_dialogue_enabled') is True and engine.public_server is None:
                        engine.warm_public()
                    engine.tick()
                    self.status.update(cli_checked_at=now(),cli_active_conversations=len(engine.active),processing_tasks=engine.progress())
                    if engine.server.proc.poll() is not None:
                        raise RuntimeError('Codex app-server 已退出；请检查诊断后恢复')
                    self.inbox_changed.wait(.2)
        except Exception as exc:
            self.status.update(state='问答暂停',detail=str(exc)+'；仍接收并保存消息。',cli_state='failed',cli_error=str(exc))
            self.notifier.alert('处理任务失败',str(exc))
        finally:
            self.engine=None
            if engine:engine.close()

    def direct_recovery_worker(self):
        self.catch_up_direct()
        # Native DWS reconnects keep all consumer processes alive. Coalesce a
        # burst into one bounded read through the same intake and deduplication.
        while not self.stop.is_set():
            if not self.gap_check.wait(.5):continue
            if self.stop.wait(5):return
            if not self.auth.wait_ready():return
            if self.stop_file.exists():return
            if not self.ingress_resume.is_set() or self.status.get('transport_state') not in ('online','waiting'):continue
            if (hold:=dws_traffic.TRAFFIC.poll_hold(self.cfg))>0:
                if self.stop.wait(min(hold,60)):return
                continue
            self.gap_check.clear()
            self.catch_up_direct()
            if self.stop.is_set() or self.stop_file.exists():return
            if not self.auth.wait_ready():return
            self.recover_group_mentions()
            if self.stop.wait(60):return

    def catch_up_direct(self,only_person=None):
        # Global private chat is a live subscription. Only allowlisted mode
        # recovers short restart gaps from the configured private chats.
        if audience_scope.current(self.cfg).get('global_dialogue_enabled') is True:return
        cutoff=time.time()-self.cfg['max_reply_age_seconds']
        checked=recovered=errors=truncated=0
        failure=''
        interrupted=False
        for person in ([only_person] if only_person else self.cfg['allowlist']):
            if self.stop.is_set() or self.stop_file.exists() or not self.auth.ready.is_set():
                interrupted=True
                break
            if person.get('self_test'):continue
            try:
                history=run_dws(['chat','+chat-messages','--open-dingtalk-id',person['open_id'],'--limit','30','--no-reactions'],self.cfg,20)
                if history.get('partial') or history.get('failures') or not isinstance(history.get('messages'),list):
                    raise RuntimeError('补查结果不完整')
                checked+=1
                if history.get('hasMore') or len(history['messages'])>=30:truncated+=1
                for msg in reversed(history.get('messages',[])):
                    if msg.get('senderId')!=person['open_id']:
                        continue
                    stamp=dt.datetime.fromisoformat(msg['createTime']).timestamp()
                    if stamp<cutoff or stamp>time.time()+300:
                        continue
                    if self.store.accept({'type':DIRECT,'message_id':msg['messageId'],'conversation_id':msg['conversationId'],
                        'content':msg.get('text',''),'create_time':msg['createTime'],'event_time':int(stamp*1000),
                        'sender_open_dingtalk_id':person['open_id'],'forward_messages':msg.get('forwarded'),
                        'sendType':msg.get('sendType') or msg.get('send_type'),
                        'messageAiSendFlag':msg.get('messageAiSendFlag') or msg.get('message_ai_send_flag'),
                        'quoted_message':msg.get('quotedMessage')},self.cfg,DIRECT):recovered+=1
            except Exception as exc:
                errors+=1
                failure=type(exc).__name__
                if self.auth.request_refresh(dws_traffic.error_of(exc)):break
        if not only_person or errors:
            self.status['direct_recovery']={'checked_at':now(),'checked':checked,'recovered':recovered,
                'errors':errors,'last_error':failure,'interrupted':interrupted,'limit_per_chat':30,'possibly_truncated':truncated}
        if recovered:
            self.inbox_changed.set()
            self.sender_changed.set()

    def self_heartbeat_once(self):
        if not self.cfg.get('self_test_enabled'):return 0
        self_id=self.cfg['self_open_id']
        history=run_dws(['chat','+chat-messages','--open-dingtalk-id',self_id,'--limit','30','--no-reactions'],self.cfg,35)
        if history.get('partial') or history.get('failures'):raise ValueError('自己的测试会话读取不完整')
        probe_path=self.store.folder/'self-test-probes.json'
        probes=json.loads(probe_path.read_text(encoding='utf-8')) if probe_path.exists() else []
        candidates=[m.get('messageId') for m in history.get('messages',[]) if m.get('messageId')]
        with self.store.lock:
            slots=','.join('?' for _ in candidates)
            sent_ids={r[0] for r in self.store.db.execute(
                f"SELECT json_extract(result,'$.sent_message_id') FROM outbox WHERE json_extract(result,'$.sent_message_id') IN ({slots})",candidates)}
        accepted=0
        for message in reversed(history.get('messages',[])):
            if message.get('senderId')!=self_id or message.get('conversationId')!=self.cfg['self_test_conversation_id']:continue
            if message.get('messageId') in sent_ids:continue
            if message.get('messageAiSendFlag')=='DWS' and message.get('messageId') not in probes:continue
            stamp=dt.datetime.fromisoformat(message['createTime']).timestamp()
            if stamp<self.cfg['self_test_since']:continue
            event={'type':DIRECT,'message_id':message['messageId'],'conversation_id':message['conversationId'],'content':message.get('text',''),
                'create_time':message['createTime'],'event_time':int(stamp*1000),'sender_open_dingtalk_id':self_id,
                'quoted_message':message.get('quotedMessage'),'forward_messages':message.get('forwarded')}
            accepted+=int(self.store.accept(event,self.cfg,DIRECT))
        self.status.update(self_test_checked_at=now(),self_test_error='')
        if accepted:
            self.status['self_test_received_at']=now()
            self.inbox_changed.set()
        return accepted

    def self_heartbeat_worker(self):
        schedule=dws_traffic.SelfPollSchedule(self.cfg)
        while not self.stop.is_set():
            if not self.auth.wait_ready():return
            try:
                if (hold:=dws_traffic.TRAFFIC.poll_hold(self.cfg))>0 and self.stop.wait(hold):return
                delay=schedule.success(self.self_heartbeat_once())
                state='active' if delay==schedule.active else 'idle'
            except Exception as exc:
                error=dws_traffic.error_of(exc)
                self.auth.request_refresh(error)
                delay=schedule.failure(error);state='backoff'
                previous=self.status.get('self_test_error')
                detail=error['message'] if error.get('reason')=='command_timeout' else str(exc)
                self.status.update(self_test_error=detail,self_test_checked_at=now())
                if not previous:self.notifier.alert('本人私聊暂时延迟',detail,kind='diagnostic')
            self.status.update(self_test_poll_state=state,self_test_next_poll_seconds=delay,
                self_test_next_poll_at=dt.datetime.fromtimestamp(time.time()+delay).astimezone().isoformat(timespec='seconds'))
            self.stop.wait(delay)

    def health_once(self):
        if not self.health_lock.acquire(blocking=False):return
        try:self._health_once()
        finally:self.health_lock.release()

    def _health_once(self):
        if not self.auth.ready.is_set():
            with self.state_lock:self.status.update(health_detail=self.status.get('auth_detail','正在核验钉钉验证。'),health_checked_at=now())
            return
        try:
            report=run_dws(['event','status'],self.cfg,35)
            write_json(self.store.folder/'event-health.json',{'checked_at':now(),**report})
            live=report.get('bus',{}).get('live') or {}
            consumers={c.get('subscribe_id'):c for c in live.get('consumers',[])}
            problems=[]
            network=event_connection.tcp_connected((live.get('bus') or {}).get('pid'))
            marker,phase=event_connection.transport(live,network)
            pid,count,stamp=marker
            tick=time.monotonic()
            with self.state_lock:
                steady=self.ingress_resume.is_set() and all(x.get('state')=='ready' for x in self.listeners.values())
                # Never compete with DWS's own reconnect loop. Only a stationary,
                # TCP-less bus can qualify for a serial, exclusive replacement.
                if phase!='offline' or not steady or not pid or marker!=self.network_marker:
                    self.network_failures=0
                    self.network_down_since=None
                if self.network_marker and pid!=self.network_marker[0]:
                    self.last_live_event_ms=0
                self.network_marker=marker
                if phase=='retrying':
                    if self.retrying_since is None:self.retrying_since=tick
                    if tick-self.retrying_since>=120:problems.append('DWS 重连已超过两分钟，请检查网络，原订阅仍保留')
                else:self.retrying_since=None
                if phase=='offline' and steady and pid:
                    if self.network_down_since is None:self.network_down_since=tick
                    self.network_failures+=1
                    if (self.network_failures>=2 and tick-self.network_down_since>=60
                            and (not self.network_recovery_at or tick-self.network_recovery_at>900)):
                        self.network_recovery_at=tick
                        self.reconnect_requested.set()
                if phase=='offline':problems.append('钉钉长连接已断开，正在检查恢复条件')
                if phase=='unknown':problems.append('钉钉长连接状态待核验')
                remote={s.get('subscribe_id') for s in report.get('subscriptions',[]) if s.get('status','active')=='active'}
                if not remote:problems.append('钉钉有效订阅未确认，实时收件尚未确认')
                missing=set()
                for label,listener in self.listeners.items():
                    sid=listener.get('subscribe_id')
                    consumer=consumers.get(sid)
                    state=listener.get('state')
                    if state=='failed':
                        detail=listener.get('recovery_detail') or self.recovery_notices.get(label) or ('收件已中断，后台正在核验原进程和订阅。' if listener.get('was_ready') else '订阅创建未成功（'+str((listener.get('structured_error') or {}).get('reason') or '未收到就绪回执')+'），请核对权限后点击「重新连接」。')
                        problems.append(label+'：'+detail)
                        if self.cfg.get('continuous_service') and listener.get('was_ready') and time.monotonic()>=self.recovery_due.get(label,0):
                            self.recovery_due[label]=time.monotonic()+120
                            self.reconnect_requested.set()
                    elif state=='ready' and (not consumer or consumer.get('pid')!=listener.get('pid') or sid not in remote):
                        problems.append(label+' 的收件订阅待核验')
                        missing.add(label)
                        if (label in self.missing_consumers and consumer is None and sid not in remote
                                and isinstance(live.get('consumers'),list) and isinstance(report.get('subscriptions'),list)):
                            self.restart_requests.setdefault(label,threading.Event()).set()
                    elif consumer:
                        listener.update(received=consumer.get('received',0),dropped=consumer.get('dropped',0))
                        if consumer.get('dropped',0):problems.append(label+' 存在丢弃事件')
                self.missing_consumers=missing
                problem='；'.join(problems)
                self.status['health_checked_at']=now()
                self.status['health_problem']=problem
                connected=phase in ('online','waiting') and steady and not problem
                self.status.update(network_connected=network,transport_state=phase,
                                   transport_bus_pid=pid,transport_reconnect_count=count,transport_reconnect_ms=stamp)
                verified=connected and phase=='online' and self.last_live_event_ms>stamp
                self.status['ingress_verified']=verified
                self.status['health_detail']=problem or ('钉钉订阅已核验，当前连接已收到真实事件。' if verified else '钉钉订阅已核验，等待新消息验证实时收件。')
                if connected and count and stamp and steady:
                    if self.last_gap!=marker and stamp>=int(self.started*1000):
                        self.gap_check.set()
                    self.last_gap=marker
                    if not verified:self.status['health_detail']='原连接已恢复，等待新消息验证实时收件。'
                if phase=='retrying' and not problem:
                    self.status['health_detail']='DWS 正在自动恢复原连接，保留现有订阅。'
                failed=any(l.get('state')=='failed' for l in self.listeners.values())
                recovering=any(l.get('state') in ('retry_wait','renewing','reconnecting','connecting') for l in self.listeners.values())
                if not self.ingress_resume.is_set() and self.status.get('reconnect_error'):
                    self.status.update(state='收件恢复暂停',detail=self.status['reconnect_error'],health_detail=self.status['reconnect_error'])
                elif failed:self.status.update(state='监听不完整',detail=problem or '部分收件入口需要重连。')
                elif phase=='retrying' and not problem:self.status.update(state='正在重连',detail=self.status['health_detail'])
                elif recovering:self.status.update(state='正在重连',detail='正在恢复收件入口；现有消息和问答继续保留。')
                elif problem and self.status.get('state')!='问答暂停':
                    self.status.update(state='收件待核验',detail=problem)
                elif self.status.get('state') in ('收件待核验','监听中','监听已连接','监听已收件','监听不完整','正在重连'):
                    scope='全部新私聊与群内 @我' if self.cfg.get('global_dialogue_enabled') is True else '白名单私聊与群内 @'
                    self.status.update(state='监听已连接',detail=scope+'；最近收件时间另行显示')
            if problems and not failed and not recovering and not self.health_problem:self.notifier.alert('监听状态需要检查',problem)
            self.health_problem=problem
        except Exception as exc:
            self.auth.request_refresh(getattr(exc,'error',{}))
            with self.state_lock:
                self.network_failures=0
                self.network_down_since=None
                self.status.update(state='收件待核验',health_detail=str(exc),health_checked_at=now(),
                                   transport_state='unknown',network_connected=None,ingress_verified=False)

    def health_worker(self):
        while not self.stop.is_set():
            self.health_refresh.clear()
            self.health_once()
            until=time.monotonic()+60
            while not self.stop.is_set() and not self.health_refresh.is_set() and time.monotonic()<until:self.stop.wait(.25)

    def run(self):
        # A Windows named mutex prevents duplicate subscriptions and duplicate model jobs.
        mutex=None
        if os.name=='nt':
            import ctypes
            kernel=ctypes.WinDLL('kernel32',use_last_error=True)
            kernel.CreateMutexW.restype=ctypes.c_void_p
            kernel.CreateMutexW.argtypes=[ctypes.c_void_p,ctypes.c_bool,ctypes.c_wchar_p]
            name='Local\\OwnerTwinTrial-'+hashlib.sha256(str(self.store.folder.resolve()).encode()).hexdigest()[:16]
            mutex=kernel.CreateMutexW(None,False,name)
            if ctypes.get_last_error()==183:
                kernel.CloseHandle(ctypes.c_void_p(mutex))
                raise RuntimeError('Listener already running')
        try:
            if not listener_lifecycle.accept_start(self.store.folder,
                    self.cfg.get('start_stop_token', 'absent'), self.cfg.get('automatic_start', False)):
                return
            # Verify an existing installation before starting any consumers or recovering jobs.
            from runtime_dependencies import sync_dws
            try:
                self.status.update(detail='正在核对并同步 DWS 1.0.72')
                self.snapshot()
                self.status['dws_version']=sync_dws()
                if self.stop.is_set() or self.stop_file.exists():return
                self.status.update(detail='建立白名单私聊与 @我订阅')
            except (ValueError, FileNotFoundError) as exc:
                self.status['dws_problem']=str(exc)
                raise
            # Recovery happens only after acquiring the single-owner mutex.
            with self.store.lock,self.store.db:
                if ReplyControl(self.store.folder).snapshot()['paused']:
                    interrupted=[dict(r) for r in self.store.db.execute("SELECT * FROM inbox WHERE status='processing'")]
                    self.store.finish(interrupted, {'decision':'needs_user','summary':'暂停期间保留的中断任务','reason':'上一轮已中断；恢复 AI 不会自动续发，请按需手动处理。','reply_draft':'','proposed_updates':[]})
                else:
                    self.store.recover_source_inputs(self.store.db.execute("SELECT key FROM inbox WHERE status='processing'").fetchall())
            recover_sends(self.store,self.notifier,now)
            self.snapshot()
            self.auth.ready.clear()
            actions=threading.Thread(target=self.action_worker,daemon=True)
            actions.start();self.threads.append(actions)
            requests=threading.Thread(target=self.workbench_requests,daemon=True)
            requests.start();self.threads.append(requests)
            auth_thread=threading.Thread(target=self.auth.worker,daemon=True)
            auth_thread.start();self.threads.append(auth_thread)
            while not self.stop.is_set() and not self.stop_file.exists() and not self.auth.ready.wait(.25):self.snapshot()
            if self.stop.is_set() or self.stop_file.exists():return
            from dws_resident import Reader
            dws_traffic.reader=Reader(self.cfg)
            self.cfg['_verify_dingtalk_senders']=True
            senders=threading.Thread(target=self.sender_worker,daemon=True)
            senders.start();self.threads.append(senders)
            images=threading.Thread(target=self.image_worker,daemon=True)
            images.start();self.threads.append(images)
            specs=self.listener_specs()
            for label,key,person in specs:
                if self.stop_file.exists():
                    self.stop.set(); break
                signal=threading.Event()
                self.ready_events[label]=signal
                t=threading.Thread(target=self._listen,args=(label,key,person,signal),daemon=True)
                self.listener_threads[label]=t
                t.start(); self.threads.append(t)
                # Subscription creation is serialized to respect DWS in-flight guards.
                deadline=time.monotonic()+listener_lifecycle.SUBSCRIPTION_START_TIMEOUT
                while not signal.wait(.25) and time.monotonic()<deadline:
                    self.snapshot()
                    if self.stop_file.exists():
                        self.stop.set(); break
            ready=all(x.get('state')=='ready' for x in self.listeners.values()) and len(self.listeners)==len(specs)
            if ready:
                scope='全部新私聊 + 群内 @我' if self.cfg.get('global_dialogue_enabled') is True else str(len(specs)-1)+' 位同事私聊 + 白名单群内 @我'
                self.status.update(state='监听中',detail=scope+'；按本人 skill 回复，遇到问题弹窗。模式：'+self.cfg['mode'])
                if not self.cfg.get('processing_enabled',True):
                    self.status.update(state='接收中 · 问答暂停',detail='修复验证期间仅接收和保存消息，自动发送已暂停。')
            worker=threading.Thread(target=self.worker,daemon=True)
            worker.start()
            self.threads.append(worker)
            reconnect=threading.Thread(target=self.reconnect_worker,daemon=True)
            reconnect.start();self.threads.append(reconnect)
            health=threading.Thread(target=self.health_worker,daemon=True)
            health.start();self.threads.append(health)
            direct_recovery=threading.Thread(target=self.direct_recovery_worker,daemon=True)
            direct_recovery.start();self.threads.append(direct_recovery)
            # Historical delivery checks must not delay establishing ingress.
            reconciliation=threading.Thread(target=reconcile_outbox,args=(self.store,self.cfg,run_dws,now,self.stop),daemon=True)
            reconciliation.start();self.threads.append(reconciliation)
            recovery=threading.Thread(target=self.recover_group_mentions,daemon=True)
            recovery.start();self.threads.append(recovery)
            owner_mentions=threading.Thread(target=self.owner_mention_index_worker,daemon=True)
            owner_mentions.start();self.threads.append(owner_mentions)
            if self.cfg.get('self_test_enabled'):
                self_reader=threading.Thread(target=self.self_heartbeat_worker,daemon=True)
                self_reader.start();self.threads.append(self_reader)
            while not self.stop.is_set():
                if self.stop_file.exists() or (not self.cfg.get('continuous_service') and time.time()-self.started>=self.cfg['trial_duration_seconds']):
                    self.stop.set(); break
                try:self.refresh_audience()
                except Exception as exc:self.status['allowlist_error']=str(exc)
                self.snapshot()
                self.stop.wait(2)
        except KeyboardInterrupt:
            self.stop.set()
        except Exception as exc:
            self.status.update(state='启动失败',detail=str(exc))
            self.notifier.alert('分身启动失败',str(exc))
            self.stop.set()
        finally:
            self.stop.set()
            self.mention_hint.set()
            if dws_traffic.reader:
                dws_traffic.reader.close()
                dws_traffic.reader=None
            shutdown_deadline=time.monotonic()+40
            for t in self.threads:
                t.join(timeout=max(0,shutdown_deadline-time.monotonic()))
            if any(t.is_alive() for t in self.threads):
                self.status.update(state='监听不完整',detail='部分子进程未完成退出，需检查日志；不得视为全部停止。')
            elif self.status['state']!='启动失败':
                self.status.update(state='已停止',detail='已停止接收新消息；草稿和待处理记录已保留。')
            self.snapshot()
            if mutex:
                kernel.CloseHandle(ctypes.c_void_p(mutex))


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('command',choices=['run','demo','notify-test','status','stop','pause-ai','resume-ai'])
    parser.add_argument('--duration',type=int,help='Optional consumer duration in seconds; 0/default runs continuously')
    parser.add_argument('--instance',default='')
    parser.add_argument('--start-stop-token')
    parser.add_argument('--automatic-start',action='store_true')
    parser.add_argument('--demo-text',default='请帮我确认这项工作是否已经完成，并承诺今天完成上线。')
    a=parser.parse_args()
    cfg=load_config()
    cfg['instance']=a.instance
    cfg['start_stop_token']=a.start_stop_token or listener_lifecycle.stop_token(RUNTIME)
    cfg['automatic_start']=a.automatic_start
    cfg['listener_duration_seconds']=0 if cfg.get('continuous_service') else cfg['trial_duration_seconds']+60
    if a.duration is not None:
        if a.duration<0:parser.error('--duration must be >= 0')
        cfg['trial_duration_seconds']=a.duration
        cfg['listener_duration_seconds']=a.duration+60 if a.duration else 0
    if a.command=='stop':
        with ReplyControl(RUNTIME).barrier():
            ReplyControl(RUNTIME).set_paused(True)
            RUNTIME.mkdir(parents=True,exist_ok=True)
            (RUNTIME/'stop.request').write_text(uuid.uuid4().hex,encoding='utf-8')
        print('Stop requested; only this program\'s subscriptions will be cancelled.')
        return
    if a.command in ('pause-ai','resume-ai'):
        state=ReplyControl(RUNTIME).set_paused(a.command=='pause-ai')
        print('AI replies paused; listening unchanged.' if state['paused'] else 'AI replies resumed.')
        return
    if a.command=='status':
        path=RUNTIME/'status.json'
        print(path.read_text(encoding='utf-8') if path.exists() else 'Not started')
        return
    # Demo data cannot contaminate live inbox, call budget, or listener state.
    folder=RUNTIME/('demo-'+dt.datetime.now().strftime('%Y%m%d-%H%M%S')) if a.command=='demo' else RUNTIME
    store=Store(folder)
    notifier=Notifier(store,cfg)
    if a.command=='run':
        audience_scope.bind(cfg,CONFIG)
        execution_policy.bind(cfg,CONFIG)
        from package_app import fingerprint
        supervisor=Supervisor(cfg,store,notifier)
        supervisor.status['build']=fingerprint()
        supervisor.status['config_sha256']=hashlib.sha256(CONFIG.read_bytes()).hexdigest()
        supervisor.run()
    elif a.command=='notify-test':
        render(store,cfg,{'state':'测试提醒','heartbeat':now()})
        notifier.alert('本人分身 · 弹窗测试','测试提醒：信息不足、需要你决策或执行失败时，会在这里提醒你。')
        notifier.pending.join()
    else:
        p=cfg['allowlist'][0]
        store.accept({'type':DIRECT,'event_id':'demo-'+uuid.uuid4().hex,'message_id':'demo-'+uuid.uuid4().hex,
            'conversation_id':'local-demo','content':a.demo_text,'sender_open_dingtalk_id':p['open_id']},cfg,DIRECT)
        batch=store.next_batch(cfg,True)
        result=process_batch(batch,cfg,store,notifier,True)
        render(store,cfg,{'state':'模拟测试完成','detail':'这是本地测试资料，没有发送给同事。','heartbeat':now()})
        write_json(folder/'test-result.json',result)
        print(json.dumps({'result':result,'report':str(folder/'dashboard.html')},ensure_ascii=False))
        notifier.pending.join()


if __name__=='__main__':
    if sys.stdout:
        sys.stdout.reconfigure(encoding='utf-8')
    main()
