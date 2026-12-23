"""Validate model-written capability claims against a collected evidence pack."""
import json
from pathlib import Path

PERSONAL={'owner_message','work_message','work_document','owner_feedback'}

def validate_profile(profile,pack):
    evidence={x['id']:x for x in pack['records']}
    findings=[]
    def refs(claim,label,personal=True):
        ids=claim.get('evidence_ids')
        if not isinstance(ids,list) or not ids or any(not isinstance(x,str) or x not in evidence for x in ids):
            raise ValueError(label+' 必须引用盘点中真实存在的 evidence_ids')
        rows=[evidence[x] for x in dict.fromkeys(ids)]
        supports=[r for r in rows if r['kind'] in PERSONAL and
                  (r['kind']!='work_message' or r.get('role')=='user')]
        if any(r.get('actor_name') and r['actor_name']!=profile.get('owner') for r in supports):
            raise ValueError(label+' 引用了其他人的发言，不能当作当前分身本人的能力依据')
        if personal and not supports:raise ValueError(label+' 只有工具/旧画像/AI 输出，不能据此认定个人能力')
        return rows,supports
    for capability in profile.get('capabilities',[]):
        label='能力 '+str(capability.get('name',''))
        rows,supports=refs(capability,label)
        if capability.get('review_state')!='pending_owner_review':
            raise ValueError(label+' 自动发现必须标记 pending_owner_review，不得由模型自行宣称本人确认')
        if capability.get('execution_status') not in ('not_tested','tool_missing','draft_only'):
            raise ValueError(label+' 没有实时执行回执，不能宣称已可代办')
        gaps=capability.get('uncertainties')
        if not isinstance(gaps,list) or not gaps:raise ValueError(label+' 须列明作者、结果或当前适用性等待核实点')
        reuse=capability.get('reuse_skill_ids',[])
        if not isinstance(reuse,list) or any(x not in evidence or evidence[x]['kind']!='installed_skill' for x in reuse):
            raise ValueError(label+' reuse_skill_ids 须引用已有 Skill 目录证据')
        findings.append({'name':capability['name'],'review_state':'pending_owner_review',
            'personal_sources':len({r['source'] for r in supports}),
            'warning':'有材料支撑候选能力，不代表本人独立完成、当前熟练度或执行授权已确认。'})
    for i,rule in enumerate(profile.get('voice_evidence',[])):
        rows,_=refs(rule,'表达规则 '+str(i))
        if not any(r['kind']=='owner_message' or (r['kind']=='work_message' and r.get('role')=='user') for r in rows):
            raise ValueError('表达规则需要本人原始发言，不能从 AI 文案或业务文档推断')
    for case in profile.get('decision_cases',[]):
        refs(case,'判断案例 '+str(case.get('situation','')))
        if not case.get('reasoning') or not case.get('unknowns'):raise ValueError('判断案例需保留依据和未知条件，不能把办事步骤冒充判断方式')
        if case.get('outcome') not in ('not_verified','historical_self_report'):
            raise ValueError('本轮离线发现不能把历史自述当作已验证结果')
    if not profile.get('capabilities'):raise ValueError('没有候选能力；冷启动应访谈，不生成空人设')
    return {'validated':True,'meaning':'引用、归属和状态边界检查；不是本人风格或业务验收', 'claims':findings}

def render_profile(profile,pack):
    check=validate_profile(profile,pack);evidence={r['id']:r for r in pack['records']}
    lines=['# 个人分身画像待核对稿','',
        '已自动整理候选项；本人只需指出不准确、遗漏或过时之处，无须编写 Skill。所有能力仍待本人核对，实时可代办范围另看实际工具和授权。','']
    for c in profile['capabilities']:
        lines += ['## '+c['name'],'','适用：'+c['trigger'],'','处理方式：']
        lines += ['- '+x for x in c['steps']]
        lines += ['','判断及验收依据：'+c['evidence'],'','待核实：']+['- '+x for x in c['uncertainties']]
        lines += ['','来源：']
        for ident in c['evidence_ids']:
            r=evidence[ident]
            lines.append('- '+ident+' · '+r['source']+' · '+r.get('locator','')+' · '+r.get('attribution',''))
        lines += ['','当前执行状态：'+c['execution_status']+'；本人核对：待核对','']
    lines+=['## 判断案例','']
    for case in profile.get('decision_cases',[]):
        lines += ['### '+case['situation'],'','判断：'+case['reasoning'],'','不能推断：'+case['unknowns'],
                  '','来源：'+', '.join(case['evidence_ids']),'']
    lines += ['## 表达习惯','']
    for rule in profile.get('voice_evidence',[]):lines.append('- '+rule['rule']+'（'+', '.join(rule['evidence_ids'])+'）')
    return '\n'.join(lines)+'\n',check
