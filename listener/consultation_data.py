"""Identity and result boundaries for a diagnostic Skill in a single external DM."""
import json
from pathlib import Path
import re

import audience_scope
import sender_identity
import shared_artifacts
import skill_runtime


def directory(session, command):
    from twin_listener import run_dws
    session.ensure_allowed()
    result=run_dws(command,session.cfg,15)
    if (result.get('success',True) is not True or not isinstance(result.get('result'),list)
            or result.get('complete') is False or any(result.get(k) for k in ('hasMore','failures','partial','truncated','error'))):
        raise ValueError('员工身份未核实')
    return result['result']


def reader_id(session,q):
    if q.get('channel')!='direct' or q.get('sender_identity')!=audience_scope.VERIFIED_SENDER:return
    sender=q['sender_open_dingtalk_id']
    cfg=audience_scope.current(session.cfg)
    people=[p for p in cfg['allowlist'] if p['open_id']==sender]
    if len(people)>1:return
    uid=people[0].get('user_id') if people else None
    if not uid:
        # The outer display name is only a search hint. The same Open ID
        # must map to exactly one employee, as at the intake boundary.
        display=q.get('sender')
        if not isinstance(display,str) or not re.fullmatch(r'[\w][\w .·()（）-]{0,63}',display):return
        entries=directory(session,['aisearch','person','--query',display,'--dimension','name'])
        _,uid=sender_identity._directory_candidate(sender,entries)
    if isinstance(uid,str) and re.fullmatch(r'[\w-]{1,128}',uid) and uid!=cfg.get('self_user_id'):return uid


def employee_number(session,sender):
    q=shared_artifacts.external_question(session)
    if not q or sender!=q['sender_open_dingtalk_id']:raise ValueError('发起人不符')
    uid=reader_id(session,q)
    if not uid:raise ValueError('缺少唯一员工身份')
    rows=directory(session,['contact','user','get','--ids',uid])
    if len(rows)!=1 or sender_identity._verified_employees(rows)!={uid}:raise ValueError('员工归属不明')
    return rows[0]['orgEmployeeModel']['jobNumber']
