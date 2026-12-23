"""Preserve provider evidence while explaining uncertain delivery accurately."""
import json
import re
import subprocess


def structured_error(value):
    if isinstance(value,(TimeoutError,subprocess.TimeoutExpired)):
        error={'category':'timeout','code':'DWS_TIMEOUT'}
        if isinstance(value,subprocess.TimeoutExpired):error['timeout_seconds']=value.timeout
        return error
    error=getattr(value,'error',None)
    if not isinstance(error,dict):
        if isinstance(value,dict):
            error=value.get('delivery_error')
            if not isinstance(error,dict):value=value.get('reason','')
        if not isinstance(error,dict):
            try:error=json.loads(str(value))
            except (ValueError,TypeError):
                # Legacy subprocess exceptions embedded the entire send command,
                # including the reply body, in the user-facing reason.
                match=re.fullmatch(r"Command .+ timed out after ([0-9.]+) seconds",str(value),re.DOTALL)
                return {'category':'timeout','code':'DWS_TIMEOUT','timeout_seconds':float(match[1])} if match else {}
    if not isinstance(error,dict):return {}
    if isinstance(error.get('error'),dict):error=error['error']
    cause=str(error.get('cause') or '').lower()
    if any(term in cause for term in ('i/o timeout','context deadline exceeded','connection timed out')):
        error={**error,'timeout_source':'network'}
    return {k:error[k] for k in ('category','code','reason','message','operation','retryable',
        'server_error_code','server_key','trace_id','retry_after_seconds','next_retry_at','timeout_seconds','timeout_source') if k in error}


def rate_limited(result):
    if result.get('delivery_decision',result.get('decision'))=='sent':return False
    return str(structured_error(result).get('server_error_code')) in ('RATE_LIMIT_ERROR','430104')


def timed_out(result):
    return (result.get('delivery_decision',result.get('decision'))!='sent'
            and (structured_error(result).get('code')=='DWS_TIMEOUT'
                 or structured_error(result).get('reason')=='request_timeout'
                 or structured_error(result).get('timeout_source')=='network'))


def explanation(result):
    if result.get('summary')=='AI 回复已暂停' and result.get('decision')=='needs_user':
        return '当时的回复已取消，不会自动重发。当前开关见工作台。'
    error=structured_error(result)
    if timed_out(result):
        phase=result.get('delivery_error_phase')
        text=('钉钉送达核验超时。' if phase=='verification' else '钉钉发送命令超时，未取得可确认的发送结果。')
        if error.get('timeout_source')=='network':text+='服务端诊断为网络连接超时。'
        if error.get('timeout_seconds') is not None:text+='等待上限 '+str(error['timeout_seconds']).removesuffix('.0')+' 秒。'
        return text+'\n原回复已保留，未自动重发。人工补发或对方确认收到，不能证明这次自动发送成功。\n错误码：'+str(error.get('server_error_code') or error.get('code') or 'DWS_NETWORK_TIMEOUT')
    if not rate_limited(result):
        if result.get('delivery_decision',result.get('decision'))=='sent':return result.get('reason','')
        delivery_failure=(result.get('delivery_error') or result.get('delivery_error_phase')
            or result.get('delivery_decision',result.get('decision')) in ('sending','send_unknown'))
        if error and delivery_failure:
            code=error.get('server_error_code') or error.get('code') or error.get('reason') or '未提供'
            return '钉钉接口调用未完成，发送结果仍待核实；原回复已保留，未自动重发。\n错误分类：'+str(error.get('category') or '未提供')[:80]+'；错误码：'+str(code)[:80]
        return result.get('reason','')
    if result.get('delivery_error_phase')=='preflight':
        return ('钉钉限制了引用前的原消息查询，未提交发送。已停止自动等待，原回复已保留。'
                +'\n错误码 '+str(error.get('server_error_code','')))
    if result.get('delivery_error_phase')=='verification':
        text='钉钉回执查询被限流，已提交的消息尚未完成送达核验。'
    elif result.get('delivery_error_phase')=='submission':
        text='钉钉发送接口限流，未取得成功受理回执，当前无法确认是否送达。'
    else:
        text='钉钉聊天接口限流，当前未确认送达。'
    text+='原回复已保留；先核对原会话，避免重复发送。'
    if error.get('retry_after_seconds') is not None:
        text+='接口建议等待 '+str(error['retry_after_seconds'])+' 秒后再查询。'
    elif error.get('next_retry_at'):
        text+='接口给出的下次重试时间：'+str(error['next_retry_at'])+'。'
    else:
        text+='接口未提供恢复时间。'
    text+='\n错误码：'+str(error['server_error_code'])
    if error.get('trace_id'):text+='\n排查编号：'+str(error['trace_id'])
    return text


def unknown_result(result,exc,phase):
    updated={**result,'decision':'send_unknown','reason':str(exc),'delivery_error_phase':phase}
    error=structured_error(exc)
    if error:
        updated['delivery_error']=error
        updated['reason']=explanation(updated)
    return updated
