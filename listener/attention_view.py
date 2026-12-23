"""Visible owner concerns; delivery is a separate fact, never an approval gate."""
import json
import model_errors
from delivery_errors import explanation, rate_limited, timed_out

def deliveries_for(row,outbound):
    result=json.loads(row.get('result') or '{}')
    ids=set(result.get('delivery_ids') or [result.get('idempotency_key')])-{None}
    return [s for s in outbound if s['id'] in ids or row['key'] in json.loads(s.get('inputs') or '[]')]

def delivery_resolved(row,outbound):
    if row['status'] not in ('needs_user','send_unknown'):return False
    result=json.loads(row.get('result') or '{}')
    if row['status']=='needs_user' and model_errors.details(result):
        if result.get('owner_notices') or result.get('proposed_updates'):return False
        # Only the failed turn's explicit delivery set can settle it. Matching
        # one historical reply is not proof that every attempted reply arrived.
        ids=set(result.get('delivery_ids') or [result.get('idempotency_key')])-{None}
        known={s['id']:s['status'] for s in outbound}
        return bool(ids and all(known.get(ident)=='sent' for ident in ids))
    if row['status']!='send_unknown':return False
    ids=set(result.get('delivery_ids') or [result.get('idempotency_key')])-{None}
    known={s['id']:s['status'] for s in outbound}
    return bool(ids and all(known.get(ident)=='sent' for ident in ids))

def card(row,event,outbound,*,recovered_at=None):
    result=json.loads(row.get('result') or '{}')
    deliveries=deliveries_for(row,outbound)
    title={'owner_attention':'请你关注','needs_user':'需要你处理','draft_ready':'回复草稿','send_unknown':'投递待核实'}.get(row['status'],'请你关注')
    parts=[]
    for notice in result.get('owner_notices',[]):
        parts.append(notice.get('question','')+('\n背景：'+notice['context'] if notice.get('context') else ''))
    model_failure=model_errors.details(result)
    if not parts:parts.append(model_errors.explanation(row,recovered_at) or explanation(result) or result.get('summary') or '这条来信需要你查看，具体内容如下。')
    if model_failure:
        title=('历史处理失败' if recovered_at else '模型处理未完成')+' · '+model_errors.stamp(model_errors.timestamp(row))
    if result.get('proposed_updates'):parts.append('尚未执行的业务操作：\n'+'\n'.join(result['proposed_updates']))
    parts.append('相关来信：'+(event.get('content') or '[非文字消息]'))
    if deliveries:
        if row['status']=='needs_user':title='请你关注'
        states={'sent':'已发送并核验','sending':'已提交，正在核验','unknown':'已提交，投递待核实；不自动重发'}
        limited=any(s['status']!='sent' and rate_limited(json.loads(s.get('result') or '{}')) for s in deliveries)
        timeout=any(s['status']!='sent' and timed_out(json.loads(s.get('result') or '{}')) for s in deliveries)
        for delivery in reversed(deliveries):
            evidence=json.loads(delivery.get('result') or '{}')
            state=states[delivery['status']]
            if delivery['status']=='unknown' and evidence.get('delivery_error_phase')=='preflight':
                state='引用查询限流，未发出'
            elif delivery['status']=='sending' and evidence.get('quote_retry_at'):
                state='限流等待中'
            elif delivery['status']!='sent' and rate_limited(evidence):
                state='钉钉限流，送达未确认'
            parts.append('回复 · '+state+'：\n'+delivery['body'])
        if limited and all(d['status']=='sent' or json.loads(d.get('result') or '{}').get('delivery_error_phase')=='preflight' for d in deliveries):
            title='引用查询限流，未发出'
        elif limited:
            title=('请你关注 · ' if row['status']=='owner_attention' else '')+'钉钉限流 · 送达待核实'
        elif timeout:
            title=('请你关注 · ' if row['status']=='owner_attention' else '')+'发送超时 · 送达待核实'
        else:title+=' · '+('已发送' if all(s['status']=='sent' for s in deliveries) else '已提交发送')
    else:
        state=result.get('delivery_decision') or result.get('decision')
        if result.get('sent_message_id') or state=='sent':label='已发送并核验'
        elif rate_limited(result):title='钉钉限流 · 送达待核实';label='限流，送达未确认'
        elif timed_out(result):title='发送超时 · 送达待核实';label='超时，送达未确认'
        elif state in ('sending','send_unknown'):label='已提交，投递待核实'
        else:label='未记录发送'
        if result.get('reply_draft'):parts.append('回复 · '+label+'：\n'+result['reply_draft'])
        elif model_failure:parts.append('本条来信尚无发送记录；是否仍需回复，请结合后续对话判断。')
        else:parts.append('消息发送：'+label+'。关注事项本身不阻塞普通回复。')
    return {'label':title,'text':'\n\n'.join(p for p in parts if p),'attention':True}
