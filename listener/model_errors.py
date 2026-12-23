"""Model failure evidence and its historical presentation; never retry a turn."""
import datetime as dt
import json


def details(result):
    error = result.get('model_error')
    if isinstance(error, dict):
        return error
    # Read old results without migrating or rewriting business records.
    reason = result.get('reason', '')
    if not isinstance(reason, str) or not reason.startswith('CLI 未完成：'):
        return {}
    try:
        error = json.loads(reason.removeprefix('CLI 未完成：'))
    except (ValueError, TypeError):
        return {}
    return evidence(error)


def evidence(error):
    if not isinstance(error, dict):
        return {}
    code = error.get('codexErrorInfo') or error.get('codex_error_info')
    if isinstance(code, dict):
        code = next(iter(code), '')
    return {'code': str(code or 'turn_failed'),
            'message': str(error.get('message') or '模型轮次未完成')[:1000],
            'phase': 'model_turn'}


def description(error):
    if error.get('code') in ('usageLimitExceeded', 'usage_limit_exceeded'):
        if 'spend cap' in error.get('message', '').lower():
            return '当次 Codex 调用被工作区消费额度控制拒绝。此记录不能证明当前仍受限，也不代表个人现金实扣。'
        return '当次 Codex 调用达到用量限制；具体额度类型以当次服务端信息为准。'
    return '模型轮次未完成：' + error.get('message', '未提供错误信息')


def timestamp(row):
    try:
        return dt.datetime.fromisoformat(row.get('finished') or '').timestamp()
    except (ValueError, TypeError):
        return row.get('received') or 0


def stamp(value):
    return dt.datetime.fromtimestamp(value, dt.timezone(dt.timedelta(hours=8))).strftime('%m-%d %H:%M')


def recovered_after(row, rows):
    failed_at = timestamp(row)
    successes = []
    for candidate in rows:
        result = json.loads(candidate.get('result') or '{}')
        # An unrelated draft, pause, cancellation or an unknown send is no proof
        # of model recovery. Old completed results have no model_outcome field.
        completed = result.get('model_outcome') == 'completed' or (
            not result.get('model_outcome') and result.get('thread_id')
            and candidate['status'] in ('sent', 'ignore') and not details(result))
        when = result.get('model_completed_at')
        if not isinstance(when, (int, float)) or isinstance(when, bool):
            # Receipt updates can happen long after the model finished. Legacy
            # results prove recovery only if their input arrived after failure.
            when = timestamp(candidate) if candidate.get('received', 0) > failed_at else 0
        if completed and when > failed_at:
            successes.append(when)
    return min(successes) if successes else None


def explanation(row, recovered_at=None, *, delivered=False):
    result = json.loads(row.get('result') or '{}')
    error = details(result)
    if not error:
        return ''
    text = '发生于 ' + stamp(timestamp(row)) + '。' + description(error)
    if delivered:
        text += '\n关联回复已按原消息回执核验送达；模型轮次的失败保留为历史记录。'
    if recovered_at:
        text += '\n本会话后续于 ' + stamp(recovered_at) + ' 完成过模型处理。'
        if not delivered:text += '这不等于本条来信已补答。'
    else:
        text += '\n尚无本会话后续成功处理的记录；当前账号状态需另行核对。'
    return text + '\n原来信与记录已保留，未自动重试。错误码：' + error['code']


def group_key(row, rows):
    result = json.loads(row.get('result') or '{}')
    error = details(result)
    if (not error or result.get('owner_notices') or result.get('proposed_updates')
            or result.get('delivery_ids') or result.get('idempotency_key')):
        return result.get('batch_id', row['key'])
    # Collapse the same technical incident only. Every source key remains in
    # the owner's acknowledgement snapshot; business decisions stay separate.
    identity = (error['code'], error.get('message')) if error['code']=='turn_failed' else error['code']
    return ('model_failure', identity, recovered_after(row, rows))
