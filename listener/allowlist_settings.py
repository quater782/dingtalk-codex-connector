"""Read-only directory lookups and versioned allowlist saves with runtime reload."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import time
import uuid

from twin_listener import CONFIG, RUNTIME, run_dws, write_json
from audience_scope import mentions_only
from reply_control import ReplyControl


class Settings:
    def __init__(self, config=CONFIG, runtime=RUNTIME, query=run_dws):
        self.config, self.runtime, self.query = Path(config), Path(runtime), query

    def read(self):
        raw = self.config.read_bytes()
        return json.loads(raw.decode('utf-8-sig')), hashlib.sha256(raw).hexdigest()

    def snapshot(self):
        cfg, version = self.read()
        return {'version': version, 'people': cfg['allowlist'],
                'groups': cfg.get('group_allowlist', []),
                'global_dialogue_enabled':cfg.get('global_dialogue_enabled',False),
                'global_mentions_only':cfg.get('global_mentions_only',False),
                'information_approval':'non_allowlisted_before_query',
                'group_mode': 'selected' if 'group_allowlist' in cfg else 'legacy',
                'message': '私聊按人员名单；选定群里的成员 @你可触发回复。'}

    def receipt(self, kind, item, cfg):
        token = uuid.uuid4().hex
        write_json(self.runtime / 'allowlist-lookups' / (token + '.json'),
                   {'profile': cfg['profile'], 'verified_at': time.time(), 'kind': kind,
                    'person' if kind == 'person' else 'group': item})
        return {**item, 'token': token, 'kind': kind}

    def selected_candidate(self, token):
        cfg, _ = self.read()
        receipt = self.lookup_receipt(token, cfg)
        kind = receipt.get('kind', 'person')
        return {'kind': kind, kind: receipt[kind], 'token': token}

    def lookup_receipt(self, token, cfg):
        if not isinstance(token, str) or not re.fullmatch('[a-f0-9]{32}', token):
            raise ValueError('候选核验记录无效。')
        receipt = json.loads((self.runtime / 'allowlist-lookups' / (token + '.json')).read_text(encoding='utf-8'))
        if receipt['profile'] != cfg['profile'] or not 0 <= time.time() - receipt['verified_at'] <= 600:
            raise ValueError('候选已过期或账号已切换，请重新搜索。')
        return receipt

    def search(self, kind, query):
        query = str(query).strip()
        if not query or len(query) > 80 or any(ord(c) < 32 for c in query):
            raise ValueError('请输入姓名或群名，最多 80 字。')
        if kind not in ('person', 'group'):
            raise ValueError('请选择人员或群。')
        cfg, _ = self.read()
        candidates = []
        if kind == 'person':
            found = self.query(['aisearch', 'person', '--query', query, '--dimension', 'name'], cfg, timeout=25)
            rows = found.get('result')
            if found.get('success') is False or not isinstance(rows, list):
                raise ValueError('人员搜索未返回有效候选，请稍后重试。')
            source = {}
            for item in rows:
                uid, oid = item.get('userId'), item.get('openDingTalkId')
                if uid and oid:
                    if str(uid) in source and source[str(uid)].get('openDingTalkId') != oid:
                        raise ValueError('候选身份不一致，请重新搜索。')
                    source[str(uid)] = item
            # Candidate details are needed to distinguish same-name people. Never pick the first.
            if source:
                ids = list(source)[:20]
                details = self.query(['contact', 'user', 'get', '--ids', ','.join(ids)], cfg, timeout=25)
                if details.get('success') is False or not isinstance(details.get('result'), list):
                    raise ValueError('通讯录核验失败，未添加人员。')
                for entry in details['result']:
                    person = entry.get('orgEmployeeModel', {})
                    uid = str(person.get('orgUserId', ''))
                    if uid not in ids or not person.get('orgUserName'):
                        continue
                    raw = source[uid]; meta = raw.get('meta') or {}
                    if meta.get('jobNumber') and str(meta['jobNumber']) != str(person.get('jobNumber', '')):
                        raise ValueError('通讯录身份与工号不一致，未添加人员。')
                    item = {'name': person['orgUserName'], 'user_id': uid,
                            'open_id': str(raw['openDingTalkId']), 'job_number': str(person.get('jobNumber', '')),
                            'department': ' / '.join(d['deptName'] for d in person.get('depts', []) if d.get('deptName'))}
                    candidates.append(self.receipt('person', item, cfg))
            partial = bool(found.get('hasMore') or found.get('complete') is False or len(source) > 20)
        else:
            found = self.query(['chat', '+chat-search', '--query', query, '--limit', '20'], cfg, timeout=25)
            if found.get('success') is False or not isinstance(found.get('chats'), list):
                raise ValueError('群搜索未返回有效候选，请稍后重试。')
            seen = set()
            for item in found['chats']:
                cid, name = item.get('openConversationId'), item.get('name') or item.get('title')
                if not cid or not name or cid in seen:
                    continue
                seen.add(cid)
                candidates.append(self.receipt('group', {'name': name, 'conversation_id': cid,
                    'member_count': item.get('memberCount'), 'group_type': item.get('groupType', '')}, cfg))
            partial = bool(found.get('partial') or found.get('hasMore') or found.get('complete') is False)
        return {'kind': kind, 'candidates': candidates, 'partial': partial,
                'complete': found.get('complete'), 'hasMore': found.get('hasMore'),
                'failures': found.get('failures', []),
                'message': ('未找到候选。' if not candidates else '请选择要加入的具体对象。') +
                    (' 当前仅显示部分候选，可用更完整的名称搜索。' if partial else '')}

    def resolve(self, employee_id):
        employee_id = str(employee_id).strip()
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,32}', employee_id):
            raise ValueError('请输入有效工号，保留开头的 0。')
        cfg, _ = self.read()
        found = self.query(['aisearch', 'person', '--query', employee_id,
                            '--dimension', 'jobNumber'], cfg, timeout=20)
        if found.get('hasMore') or found.get('complete') is False:
            raise ValueError('人员搜索结果不完整，请稍后再试。')
        candidates = {}
        for item in found.get('result', []):
            meta = item.get('meta') or {}
            if str(meta.get('jobNumber', '')) == employee_id:
                uid, oid = item.get('userId'), item.get('openDingTalkId')
                if uid and oid:
                    candidates[(str(uid), str(oid))] = item
        if len(candidates) != 1:
            raise ValueError('未找到唯一的精确工号匹配，请核对工号或联系管理员。')
        (uid, oid), _ = next(iter(candidates.items()))
        details = self.query(['contact', 'user', 'get', '--ids', uid], cfg, timeout=20)
        rows = [x.get('orgEmployeeModel', {}) for x in details.get('result', [])]
        matches = [x for x in rows if str(x.get('orgUserId', '')) == uid
                   and str(x.get('jobNumber', '')) == employee_id]
        if len(matches) != 1 or not matches[0].get('orgUserName'):
            raise ValueError('通讯录身份与工号不一致，未添加人员。')
        person = {'name': matches[0]['orgUserName'], 'user_id': uid, 'open_id': oid,
                  'job_number': employee_id,
                  'department': ' / '.join(x['deptName'] for x in matches[0].get('depts', []) if x.get('deptName'))}
        token = uuid.uuid4().hex
        write_json(self.runtime / 'allowlist-lookups' / (token + '.json'),
                   {'profile': cfg['profile'], 'verified_at': time.time(), 'person': person})
        return {'person': person, 'token': token}

    def save(self, request):
        if request.get('confirmed') is not True:
            raise ValueError('请先核对名单并确认保存。')
        self.runtime.mkdir(parents=True, exist_ok=True)
        lock = self.runtime / 'allowlist-settings.lock'
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            raise ValueError('另一个窗口正在保存配置，请稍后重试。')
        try:
            os.close(fd)
            cfg, version = self.read()
            if request.get('version') != version:
                raise ValueError('配置已在其他位置更新，请关闭此窗口后重新打开。')
            retained = request.get('retain_user_ids', [])
            tokens = request.get('lookup_tokens', [])
            if not isinstance(retained, list) or not isinstance(tokens, list) or len(retained) + len(tokens) > 50:
                raise ValueError('一次最多配置 50 位成员。')
            existing = {p['user_id']: p for p in cfg['allowlist']}
            if any(uid not in existing for uid in retained):
                raise ValueError('不能保存未经核验的人员。')
            protected = [p for p in cfg['allowlist'] if p.get('self_test') or p['open_id'] == cfg['self_open_id']]
            people = [existing[uid] for uid in retained]
            for token in tokens:
                receipt = self.lookup_receipt(token, cfg)
                if receipt.get('kind', 'person') != 'person':
                    raise ValueError('人员和群的候选不能混用。')
                people.append(receipt['person'])
            # Keep the owner's self-test identity and metadata intact.
            people = [p for p in people if p['open_id'] != cfg['self_open_id']] + protected
            unique = {}
            open_ids = set()
            for person in people:
                uid, oid = person['user_id'], person['open_id']
                if uid in unique:
                    if unique[uid]['open_id'] != oid:
                        raise ValueError('同一账号出现不一致身份，请重新核验。')
                    continue
                if oid in open_ids:
                    raise ValueError('不同账号出现相同身份，请重新核验。')
                unique[uid] = person
                open_ids.add(oid)
            # Old clients omit both group fields, retaining their exact legacy semantics.
            change_groups = 'retain_group_ids' in request or 'group_lookup_tokens' in request
            groups = cfg.get('group_allowlist', [])
            if change_groups:
                retained_groups = request.get('retain_group_ids', [])
                group_tokens = request.get('group_lookup_tokens', [])
                if not isinstance(retained_groups, list) or not isinstance(group_tokens, list) or len(retained_groups) + len(group_tokens) > 100:
                    raise ValueError('一次最多配置 100 个群。')
                existing_groups = {g['conversation_id']: g for g in groups}
                if any(cid not in existing_groups for cid in retained_groups):
                    raise ValueError('不能保存未经核验的群。')
                selected_groups = [existing_groups[cid] for cid in retained_groups]
                for token in group_tokens:
                    receipt = self.lookup_receipt(token, cfg)
                    if receipt.get('kind') != 'group':
                        raise ValueError('人员和群的候选不能混用。')
                    selected_groups.append(receipt['group'])
                groups = list({g['conversation_id']: g for g in selected_groups}.values())
            global_mode=request.get('global_dialogue_enabled',cfg.get('global_dialogue_enabled',False))
            if type(global_mode) is not bool:raise ValueError('全局对话开关无效')
            only_mentions=request.get('global_mentions_only',cfg.get('global_mentions_only',False))
            if type(only_mentions) is not bool:raise ValueError('仅被 @ 时回复开关无效')
            if global_mode and not cfg.get('global_dialogue_enabled') and request.get('global_dialogue_warning_confirmed') is not True:
                raise ValueError('开启全局对话前须确认回复范围，名单外系统资料仍须本人批准')
            stamp = dt.datetime.now().astimezone().isoformat(timespec='seconds')
            backup = self.runtime / 'allowlist-config-backups' / (uuid.uuid4().hex + '.json')
            write_json(backup, cfg)
            was_mentions_only=mentions_only(cfg)
            cfg.update(global_dialogue_enabled=global_mode,global_mentions_only=only_mentions)
            cfg['allowlist'] = list(unique.values())
            if change_groups:
                cfg['group_allowlist'] = groups
            cfg['allowlist_authorization'] = {
                'source': 'local_workbench', 'confirmed_at': stamp,
                'scope': cfg.get('scope',['direct_from_allowlist','mentions_from_allowlist']), 'user_ids': list(unique),
                'group_ids': [g['conversation_id'] for g in groups],
                'note': '本人核对并保存；私聊按人员名单，配置群名单时仅所选群的 @本人可触发。'}
            # Recheck immediately before the atomic replace, preserving unrelated settings.
            with ReplyControl(self.runtime).barrier():
                if self.read()[1] != version:
                    raise ValueError('配置已更新，请重新打开窗口。')
                if mentions_only(cfg) and not was_mentions_only:
                    cfg['global_mentions_only_since']=time.time()
                write_json(self.config, cfg)
            saved, _ = self.read()
            if saved != cfg:
                raise ValueError('保存后读回不一致，请检查配置。')
            new_version = self.read()[1]
            write_json(self.runtime / 'allowlist-reload.request', {'version': new_version, 'requested_at': stamp})
            return {'version': new_version, 'people': saved['allowlist'], 'groups': groups,
                    'group_mode': 'selected' if 'group_allowlist' in saved else 'legacy',
                    'global_dialogue_enabled':global_mode,
                    'global_mentions_only':only_mentions,
                    'restart_required': False, 'hot_reload_requested': True, 'subscription_ready_verified': False,
                    'message': '已保存；运行中的工作台约 2 秒内更新订阅，新入口以连接状态为准。'}
        finally:
            lock.unlink(missing_ok=True)


def main():
    try:
        request = json.loads(sys.stdin.read(65536))
        settings = Settings()
        action = request.get('action')
        if action == 'snapshot':
            result = settings.snapshot()
        elif action == 'resolve':
            result = settings.resolve(request.get('employee_id', ''))
        elif action == 'search':
            result = settings.search(request.get('kind', 'person'), request.get('query', ''))
        elif action == 'select':
            result = settings.selected_candidate(request.get('token', ''))
        elif action == 'save':
            result = settings.save(request)
        else:
            raise ValueError('未知配置操作。')
        print(json.dumps({'ok': True, **result}, ensure_ascii=True))
    except Exception as exc:
        print(json.dumps({'ok': False, 'message': str(exc)[:1000]}, ensure_ascii=True))
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
