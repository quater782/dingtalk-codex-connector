"""Exact desktop-approved commands; no shell interpolation, persistent grants or detached jobs."""
from __future__ import annotations
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import threading
import time

import execution_policy
from local_context import clean, spec

OUTPUT_CAP=64000


def validate(args):
    command=args.get('command')
    if (not isinstance(command,list) or not command or len(command)>100
            or any(not isinstance(value,str) or not value or '\x00' in value or len(value)>20000 for value in command)):
        raise ValueError('command 必须是非空 argv 字符串数组；不要提供 shell 拼接命令')
    if sum(len(value) for value in command)>30000:raise ValueError('命令过长，无法完整审阅；请缩小本次操作')
    if any(clean(value)!= '\n'.join(value.splitlines()) for value in command):
        raise ValueError('命令参数包含凭证类内容，请使用现有登录或已登记配置，不要把凭证放进审批记录')
    executable=shutil.which(command[0])
    if not executable or Path(executable).suffix.lower() in {'.cmd','.bat','.ps1'}:
        raise ValueError('需要真实可执行文件；脚本须明确列出解释器和脚本路径，不能由 shell 隐式展开')
    cwd=args.get('cwd')
    if not isinstance(cwd,str) or not Path(cwd).is_absolute() or not Path(cwd).is_dir() or cwd.startswith(('\\\\','//')):
        raise ValueError('cwd 须为存在的本机绝对目录')
    timeout=args.get('timeout_seconds',60)
    if isinstance(timeout,bool) or not isinstance(timeout,int) or not 1<=timeout<=180:
        raise ValueError('命令超时须为 1–180 秒整数')
    impact=args.get('impact')
    targets=args.get('targets')
    if not isinstance(impact,str) or not impact.strip() or len(impact)>4000:
        raise ValueError('请明确说明命令作用、可能改动和风险')
    if not isinstance(targets,list) or not targets or len(targets)>20 or any(not isinstance(v,str) or not v.strip() or len(v)>1000 for v in targets):
        raise ValueError('请列出明确的目标文件、系统或资源，供本人逐项批准')
    if clean(impact)!= '\n'.join(impact.splitlines()) or any(clean(v)!= '\n'.join(v.splitlines()) for v in targets):
        raise ValueError('影响说明或目标包含凭证类内容')
    return {'command':[str(Path(executable).resolve()),*command[1:]],'cwd':str(Path(cwd).resolve()),
            'timeout_seconds':timeout,'impact':impact,'targets':targets}


class WindowsJob:
    """Assign suspended process before resume; kill all descendants on job close."""
    def __init__(self):
        class Basic(ctypes.Structure):
            _fields_=[('process_time',ctypes.c_longlong),('job_time',ctypes.c_longlong),('flags',wintypes.DWORD),
                      ('min_working',ctypes.c_size_t),('max_working',ctypes.c_size_t),('active',wintypes.DWORD),
                      ('affinity',ctypes.c_size_t),('priority',wintypes.DWORD),('scheduling',wintypes.DWORD)]
        class IO(ctypes.Structure):
            _fields_=[(name,ctypes.c_ulonglong) for name in ('reads','writes','other','read_bytes','write_bytes','other_bytes')]
        class Extended(ctypes.Structure):
            _fields_=[('basic',Basic),('io',IO),('process_memory',ctypes.c_size_t),('job_memory',ctypes.c_size_t),
                      ('peak_process',ctypes.c_size_t),('peak_job',ctypes.c_size_t)]
        self.api=ctypes.WinDLL('kernel32',use_last_error=True)
        self.api.CreateJobObjectW.argtypes=[ctypes.c_void_p,ctypes.c_wchar_p];self.api.CreateJobObjectW.restype=wintypes.HANDLE
        self.api.SetInformationJobObject.argtypes=[wintypes.HANDLE,ctypes.c_int,ctypes.c_void_p,wintypes.DWORD]
        self.api.SetInformationJobObject.restype=wintypes.BOOL
        self.api.AssignProcessToJobObject.argtypes=[wintypes.HANDLE,wintypes.HANDLE];self.api.AssignProcessToJobObject.restype=wintypes.BOOL
        self.api.CloseHandle.argtypes=[wintypes.HANDLE];self.api.CloseHandle.restype=wintypes.BOOL
        self.handle=self.api.CreateJobObjectW(None,None)
        if not self.handle:raise ctypes.WinError(ctypes.get_last_error())
        info=Extended();info.basic.flags=0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not self.api.SetInformationJobObject(self.handle,9,ctypes.byref(info),ctypes.sizeof(info)):
            self.close();raise ctypes.WinError(ctypes.get_last_error())

    def start(self,process):
        if not self.api.AssignProcessToJobObject(self.handle,wintypes.HANDLE(int(process._handle))):
            process.kill();raise ctypes.WinError(ctypes.get_last_error())
        native=ctypes.WinDLL('ntdll');native.NtResumeProcess.argtypes=[wintypes.HANDLE];native.NtResumeProcess.restype=ctypes.c_long
        if native.NtResumeProcess(wintypes.HANDLE(int(process._handle)))!=0:
            self.close();raise ValueError('受控进程无法恢复，未执行命令')

    def close(self):
        if self.handle:self.api.CloseHandle(self.handle);self.handle=None


def run(args,cfg,launch_guard):
    if execution_policy.effective(cfg)['mode']!='approve_writes':
        raise ValueError('通用本地命令仅在“写入需批准”方案下开放')
    execution_policy.require_approved(cfg,'run_local_command',args)
    value=validate(args)
    if value!=cfg.get('_approved_local_command'):
        raise ValueError('命令入口或参数与工作台展示的批准内容不一致，请重新申请')
    guarded=execution_policy.guard(cfg,'run_local_command',args,launch_guard)
    buffers={'stdout':bytearray(),'stderr':bytearray()};truncated={'stdout':False,'stderr':False}
    process=None;job=None;threads=[];status='not_started';reason='';started=time.monotonic()
    def collect(stream,name):
        try:
            while True:
                chunk=stream.read(4096)
                if not chunk:break
                remain=OUTPUT_CAP-len(buffers[name]);buffers[name].extend(chunk[:max(0,remain)])
                if len(chunk)>remain:truncated[name]=True
        finally:stream.close()
    try:
        if os.name=='nt':job=WindowsJob()
        with guarded():
            process=subprocess.Popen(value['command'],cwd=value['cwd'],stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,stderr=subprocess.PIPE,shell=False,
                creationflags=(0x08000000|0x4) if os.name=='nt' else 0,start_new_session=os.name!='nt')
            if job:job.start(process)
        for name in buffers:
            worker=threading.Thread(target=collect,args=(getattr(process,name),name),daemon=True)
            worker.start();threads.append(worker)
        status='completed'
        deadline=started+value['timeout_seconds']
        while process.poll() is None:
            if time.monotonic()>=deadline:status='timeout';reason='达到命令时间上限，已终止进程树';break
            try:
                with guarded():pass
            except Exception:
                status='cancelled';reason='执行方案、最新输入或暂停状态已变化，已终止进程树';break
            time.sleep(.1)
    finally:
        if job:job.close()
        elif process:
            try:os.killpg(process.pid,signal.SIGKILL)
            except ProcessLookupError:pass
        if process:
            try:process.wait(timeout=5)
            except subprocess.TimeoutExpired:process.kill();process.wait(timeout=2)
        for worker in threads:worker.join(timeout=3)
    return {'status':status,'exit_code':process.returncode,'reason':reason,'command':value['command'],'cwd':value['cwd'],
            'elapsed_seconds':round(time.monotonic()-started,3),'stdout':clean(buffers['stdout'].decode('utf-8',errors='replace')),
            'stderr':clean(buffers['stderr'].decode('utf-8',errors='replace')),'truncated':truncated,
            'scope':'仅本次本人明确批准的命令；退出码不等于业务完成或消息送达，需原系统回读。'}


TOOLS=[spec('run_local_command','仅“写入需批准”方案：提交明确 argv、cwd、目标和影响说明给工作台逐次审批后执行。超时最多180秒；暂停、输入更新或只读切换会终止进程树。禁止用它替代 send_reply/consult_expert/codex_task_send 等受控消息渠道。不得传凭证、自动重试或申请持久批准；业务成功仍需回读。',
    {'command':{'type':'array','items':{'type':'string'}},'cwd':{'type':'string'},
     'targets':{'type':'array','items':{'type':'string'}},'impact':{'type':'string'},
     'timeout_seconds':{'type':'integer','minimum':1,'maximum':180}},['command','cwd','targets','impact'])]
