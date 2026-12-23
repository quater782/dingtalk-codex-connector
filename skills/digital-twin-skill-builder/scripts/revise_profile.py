"""Apply an explicit owner correction to a versioned draft, preserving its source.

This is a local draft editor, not an identity/authentication or business approval
tool. The invoking host must have received the correction from the owner.
"""
import argparse
import copy
import hashlib
import json
from pathlib import Path
from grounding import validate_profile,render_profile

FIELDS={'name','trigger','inputs','scope','evidence','steps','tools','uncertainties','execution_status','reuse_skill_ids'}

def apply(profile,pack,correction,expected_sha256,output):
    canonical=json.dumps(profile,ensure_ascii=False,sort_keys=True).encode('utf-8')
    if hashlib.sha256(canonical).hexdigest()!=expected_sha256:raise ValueError('画像已变化，先读取最新版本，不能覆盖并发纠正')
    if not isinstance(correction.get('quote'),str) or not correction['quote'].strip():raise ValueError('需要本人本次纠正的原话')
    if not isinstance(correction.get('source'),str) or not correction['source'].strip():raise ValueError('需要本次本人消息的来源标识')
    target=correction.get('capability_id')
    matches=[c for c in profile['capabilities'] if c.get('id')==target]
    if len(matches)!=1:raise ValueError('需要唯一的能力 ID，不能把一次纠正扩展到所有业务')
    changes=correction.get('changes',{})
    if not isinstance(changes,dict) or not changes or set(changes)-FIELDS:raise ValueError('只修改明确指定的画像字段，不修改权限、凭证或应用配置')
    updated=copy.deepcopy(profile);evidence=copy.deepcopy(pack)
    record_text=correction['quote'];ref='E-'+hashlib.sha256((correction['source']+'\0'+record_text).encode('utf-8')).hexdigest()[:16]
    evidence['records'].append({'id':ref,'kind':'owner_feedback','source':correction['source'],
        'locator':target,'text':record_text,'attribution':'explicit_owner_correction_supplied_by_host',
        'sha256':hashlib.sha256(record_text.encode('utf-8')).hexdigest()})
    item=next(c for c in updated['capabilities'] if c.get('id')==target)
    before={k:item.get(k) for k in changes};item.update(changes)
    item['evidence_ids']=list(dict.fromkeys([ref,*item['evidence_ids']]))
    item['review_state']='pending_owner_review'  # A text correction does not certify execution readiness.
    updated.setdefault('revision_events',[]).append({'capability_id':target,'source':correction['source'],
        'quote':record_text,'before':before,'changes':changes,'evidence_id':ref,'previous_sha256':expected_sha256})
    text,validation=render_profile(updated,evidence)
    folder=Path(output);folder.mkdir()  # New immutable snapshot; never overwrite the active twin.
    (folder/'profile.json').write_text(json.dumps(updated,ensure_ascii=False,indent=2),encoding='utf-8')
    (folder/'discovery.json').write_text(json.dumps(evidence,ensure_ascii=False,indent=2),encoding='utf-8')
    (folder/'画像待核对.md').write_text(text,encoding='utf-8')
    return validation

def main():
    p=argparse.ArgumentParser();p.add_argument('--profile',type=Path,required=True);p.add_argument('--discovery',type=Path,required=True)
    p.add_argument('--correction',type=Path,required=True);p.add_argument('--expected-sha256',required=True);p.add_argument('--output',type=Path,required=True)
    a=p.parse_args();load=lambda path:json.loads(path.read_text(encoding='utf-8-sig'))
    print(json.dumps(apply(load(a.profile),load(a.discovery),load(a.correction),a.expected_sha256,a.output),ensure_ascii=False,indent=2))

if __name__=='__main__':main()
