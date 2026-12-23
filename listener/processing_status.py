"""User-facing processing telemetry; never exposes model reasoning or query arguments."""
import datetime as dt
import time
import audience_scope


def tool_label(name, args):
    if name.startswith('codex_task'): return '查询或协调其他 Codex 任务'
    if name == 'codex_projects': return '读取 Codex 项目目录'
    if name.startswith('self_update'): return '维护分身规则与程序'
    if name == 'send_reply': return '提交回复到钉钉'
    if name == 'ask_owner': return '记录给你的关注事项'
    if name == 'solution_history_search': return '查找历史问题和最新解法'
    if name == 'consult_expert': return '向负责同事确认疑难问题'
    if name == 'consultation_status': return '查看同事答复与咨询进展'
    if name == 'wait_consultation': return '记录等待答复和下次复核时间'
    if name == 'write_local_markdown': return '保存本地工作文档'
    if name == 'write_dingtalk_document': return '写入并核验钉钉文档'
    if name == 'read_registered_api': return '查询已登记的只读接口'
    if name == 'capability_catalog': return '查看当前可用能力'
    if name == 'conversation_history': return '读取当前会话历史'
    if name == 'read_skill': return '读取技能说明'
    if name == 'run_sql_query': return '执行自定义 SQL 查询'
    if name == 'skill_catalog': return '查找可用诊断技能'
    if name.startswith(('code_', 'local_', 'project_')): return '检索本机项目资料'
    return '查询资料 · ' + name


def clock_label(value):
    try: return dt.datetime.fromisoformat(value).astimezone().strftime('%m-%d %H:%M:%S')
    except (ValueError, TypeError): return '尚未收到'


def processing_snapshot(store, cfg, status):
    audience,allowed=audience_scope.sql(cfg)
    marks = ','.join('?' for _ in allowed)
    with store.lock:
        counts = dict(store.db.execute(f'SELECT status,COUNT(*) FROM inbox WHERE ({audience}) GROUP BY status', allowed))
        sending = store.db.execute("SELECT COUNT(*) FROM outbox WHERE status='sending'").fetchone()[0]
    tasks = status.get('processing_tasks', [])
    queued, active = counts.get('pending', 0), counts.get('processing', 0)
    busy = bool(tasks or active or sending)
    last = clock_label(status.get('last_event_received'))
    receive = '最近收件 ' + last
    detail = '尚无消息进入处理队列；消息成功收录后才会开始查询和回答。'
    severity = 'normal'
    title = '等待新消息'
    if queued: title, detail = '消息等待处理', '已保存来信，等待处理线程接手。'
    if tasks:
        title = f'正在处理 {len(tasks)} 个会话'
        lines = []
        for task in tasks[:3]:
            elapsed = max(0, int(time.time() - task.get('since', time.time())))
            lines.append(f"{task['name']} · {task['label']} · {elapsed} 秒")
        if len(tasks) > 3: lines.append(f'另有 {len(tasks)-3} 个会话正在处理')
        detail = '\n'.join(lines)
    elif active: title, detail = '正在处理来信', '处理线程尚未上报具体步骤，请查看连接状态。'
    elif sending: title, detail = '正在核验发送结果', '回复请求已提交，正在等待钉钉回执；不会重复发送。'
    if status.get('cli_state') == 'failed':
        title, detail, severity = '处理已暂停', status.get('cli_error') or status.get('detail', ''), 'warning'
        busy = False
    elif status.get('health_problem') or status.get('state') in ('收件待核验', '监听不完整'):
        severity = 'warning'
        if not busy: title, detail = '收件连接待核验', (status.get('health_detail') or status.get('detail', '')) + '\n当前没有来信在处理中。'
    if status.get('state') in ('已停止', '启动失败'):
        title, detail, busy = '处理已停止', '启动监听后继续；已保存的消息和处理结果仍可查看。', False
    if status.get('ai_replies_paused'):
        title, detail, busy, severity = 'AI 回复已暂停', '继续保存来信，仍可手动回复；恢复后处理排队的新来信，已取消轮次不会重发。', False, 'warning'
        if sending:detail += ' 已提交的消息仍在核验送达。'
    return {'title': title, 'detail': detail, 'busy': busy, 'severity': severity, 'receive': receive,
            'counts': f'排队 {queued} 条 · 处理中 {active} 条 · 发送核验 {sending} 条', 'tasks': tasks}
