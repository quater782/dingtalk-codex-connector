"""Bounded JSON-RPC client for the installed Codex app-server (stdio only)."""
from __future__ import annotations
import concurrent.futures
import json
import queue
import os
import subprocess
import threading
import tomllib
import codex_settings
import execution_policy
from runtime_dependencies import codex_executable
from package_app import VERSION
from pathlib import Path


class RpcError(RuntimeError):
    def active_writer(self, thread_id):
        # Only this native denial identifies the intended thread and confirms
        # that resume did not acquire it. Other lock and path errors propagate.
        return ('thread '+thread_id+' already has an active writer') in str(self)

    def writer_busy(self):
        message=str(self).lower()
        return ('cannot resume running thread' in message and 'stale path' in message) or any(x in message for x in ('writer busy', 'another writer', 'writer lock',
            'already has an active writer', 'locked by another', 'already in use by another'))


class SessionReplacementRequired(RpcError):
    """The stored tool contract cannot serve this new, unsubmitted input."""


class ModelTurnFailed(RpcError):
    def __init__(self, error):
        from model_errors import evidence, description
        self.model_error = evidence(error) or evidence({})
        super().__init__(description(self.model_error))


class CodexServer:
    def __init__(self, folder, handler=None, cfg=None, _disabled_mcp_names=None):
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        self.handler = handler
        self.cfg = cfg or {}
        self.explicit_policy = execution_policy.effective(self.cfg)['mode']!='legacy'
        self.isolation_status = {'provider':'codex','verified':False,'model_roundtrip_verified':False}
        self.request_context = None
        self.event_observer = None
        self.tool_contexts = {}
        self.lock = threading.RLock()
        self.pending = {}
        self.subscriptions = {}
        self.counter = 0
        self.closed = False
        self.workers = concurrent.futures.ThreadPoolExecutor(max_workers=8, thread_name_prefix='twin-tools')
        self.err = (self.folder/'app-server.stderr.log').open('ab')
        command = [codex_executable(), 'app-server', '--listen', 'stdio://']
        config_path = Path(os.environ.get('CODEX_HOME') or Path.home()/'.codex')/'config.toml'
        config = tomllib.loads(config_path.read_text(encoding='utf-8-sig')) if config_path.exists() else {}
        custom=codex_settings.runtime_config(cfg)
        self.disabled_mcp_names=set(_disabled_mcp_names or ())
        for name in config.get('mcp_servers', {}):
            if name in custom.get('mcp_servers',{}):continue
            self.disabled_mcp_names.add(name)
        command += codex_settings.command_overrides(custom)
        if self.disabled_mcp_names:
            # CLI dotted paths do not parse quoted segments. One inline table
            # safely preserves names containing dots without changing auth.
            command += ['-c', 'mcp_servers='+codex_settings.toml_value(
                {name:{'enabled':False} for name in sorted(self.disabled_mcp_names)})]
        self.proc = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=self.err, text=True, encoding='utf-8', bufsize=1, creationflags=0x08000000,
            cwd=self.folder.resolve() if self.explicit_policy else None)
        self.reader = threading.Thread(target=self._read, daemon=True, name='twin-rpc')
        self.items = {}
        self.reader.start()
        try:
            self.call('initialize', {'clientInfo': {'name':'digital_twin_listener', 'title':'数字分身', 'version':VERSION},
                'capabilities': {'experimentalApi': True}}, timeout=20)
            self.send({'method':'initialized','params':{}})
            if self.explicit_policy:
                state=self._isolation_state(str(self.folder.resolve()))
                enabled=state.pop('_enabled_mcp_names')
                if enabled and _disabled_mcp_names is None:
                    # config/read does not start a model or MCP connection. Read
                    # effective project/managed names, then restart with exact
                    # CLI overrides before any conversation can be created.
                    self.close()
                    self.__init__(folder,handler,cfg,self.disabled_mcp_names|set(enabled))
                    return
                self.isolation_status=state
                if not execution_policy.isolation_verified(state):
                    raise RpcError('Codex 未通过原生命令、Hook、插件和外部 MCP 隔离检查，已停止启动。')
        except Exception:
            self.close()
            raise

    def send(self, message):
        with self.lock:
            if self.closed or self.proc.poll() is not None:
                raise RpcError('Codex app-server 已退出')
            self.proc.stdin.write(json.dumps(message, ensure_ascii=False)+'\n')
            self.proc.stdin.flush()

    def call(self, method, params, timeout=20):
        if method in {'thread/start','thread/resume','thread/fork','turn/start'}:
            params={**params,'serviceTier':codex_settings.STANDARD_TIER}
            params.pop('serviceTierForTurn',None)
        if self.explicit_policy and method in {'thread/start','thread/resume','thread/fork','turn/start','turn/steer'}:
            cwd=str(params.get('cwd') or self.folder.resolve())
            state=self._isolation_state(cwd)
            state.pop('_enabled_mcp_names')
            if not execution_policy.isolation_verified(state):
                raise RpcError('Codex 的宿主配置已改变，隔离检查未通过；请停止监听并重新启动。')
        with self.lock:
            self.counter += 1
            ident = self.counter
            future = concurrent.futures.Future()
            self.pending[ident] = future
        try:
            self.send({'id':ident,'method':method,'params':params})
            return future.result(timeout=timeout)
        finally:
            with self.lock:
                self.pending.pop(ident, None)

    def _isolation_state(self,cwd):
        """Inspect only safe derived flags; never log credential-bearing config."""
        config=self.call('config/read',{'includeLayers':False,'cwd':cwd},timeout=10).get('config',{})
        features=config.get('features',{})
        enabled=[name for name,value in config.get('mcp_servers',{}).items() if value.get('enabled',True)]
        native_off=all(features.get(name) is False for name in
            ('shell_tool','unified_exec','apply_patch_freeform','js_repl','browser_use','computer_use','multi_agent'))
        settings_ok=config.get('sandbox_mode')=='read-only' and config.get('notify')==[]
        status={'provider':'codex','native_shell_disabled':native_off,'settings_isolated':settings_ok,
            'hooks_disabled':features.get('hooks') is False,'plugins_disabled':features.get('plugins') is False,
            'external_mcp_disabled':not enabled and features.get('apps') is False,
            'basis':'effective_runtime_config_before_each_thread_and_turn','model_roundtrip_verified':False,
            'external_mcp_enabled_count':len(enabled),'_enabled_mcp_names':enabled}
        status['verified']=all(status[key] is True for key in execution_policy.ISOLATION_FLAGS if key!='verified')
        return status

    def subscribe(self, thread_id):
        with self.lock:
            return self.subscriptions.setdefault(thread_id, queue.Queue())

    def _request(self, message):
        try:
            if self.handler is None:
                self.send({'id':message['id'],'error':{'code':-32601,'message':'Only registered twin tools are available'}})
                return
            if message['method'] != 'item/tool/call':
                value=self.handler({**message.get('params',{}),'requestMethod':message['method']})
                self.send({'id':message['id'],'result':value})
                return
            try:
                value = self.handler(message['params'])
                result = {'success':True,'contentItems':[{'type':'inputText','text':json.dumps(value,ensure_ascii=False)}]}
            except Exception as exc:
                result = {'success':False,'contentItems':[{'type':'inputText','text':str(exc)}]}
            self.send({'id':message['id'],'result':result})
        except (OSError, RpcError):pass
        except Exception as exc:
            try:self.send({'id':message['id'],'error':{'code':-32603,'message':str(exc)}})
            except (OSError,RpcError):pass

    def _read(self):
        try:
            for line in self.proc.stdout:
                message = json.loads(line)
                if 'id' in message and 'method' in message:
                    if message['method']=='item/tool/call' and self.request_context:
                        params=message.get('params',{})
                        key=(params.get('threadId'),params.get('callId'))
                        # Bind before dispatching to a worker. A queued old call
                        # must not acquire the version of a subsequent steer.
                        context=self.tool_contexts.pop(key,None)
                        params['_send_context']=context if context is not None else self.request_context(params)
                    self.workers.submit(self._request, message)
                elif 'id' in message:
                    with self.lock:
                        future = self.pending.get(message['id'])
                    if future is not None and not future.done():
                        if 'error' in message:
                            future.set_exception(RpcError(json.dumps(message['error'],ensure_ascii=False)))
                        else:
                            future.set_result(message.get('result', {}))
                else:
                    # Record native child lineage before any following tool
                    # callback is queued. Observers must not perform RPC/IO.
                    if getattr(self, 'event_observer', None) is not None:
                        self.event_observer(message)
                    params = message.get('params', {})
                    tid = params.get('threadId') or params.get('thread', {}).get('id')
                    item=params.get('item',{})
                    if self.request_context and message.get('method')=='item/started' and item.get('type')=='dynamicToolCall':
                        self.tool_contexts[(tid,item.get('id'))]=self.request_context(params)
                        if len(self.tool_contexts)>256:self.tool_contexts.pop(next(iter(self.tool_contexts)))
                    with self.lock:
                        item=params.get('item',{})
                        if tid and item.get('id') and item.get('type')=='fileChange' and message.get('method') in ('item/started','item/completed'):
                            self.items.setdefault(tid,{})[item['id']]=item
                            if len(self.items[tid])>10:
                                self.items[tid].pop(next(iter(self.items[tid])))
                        target = self.subscriptions.get(tid)
                    if target is not None:
                        target.put(message)

        finally:
            with self.lock:
                for future in self.pending.values():
                    if not future.done():
                        future.set_exception(RpcError('Codex app-server 连接已断开'))
                for target in self.subscriptions.values():
                    target.put({'method':'connection/closed','params':{}})

    def item(self, thread_id, item_id):
        with self.lock:return self.items.get(thread_id,{}).get(item_id,{})

    def native_instructions(self, model):
        model=codex_settings.select_model(self,model)
        cached=getattr(self,'_native_instructions',{})
        if model in cached:return cached[model]
        # An older standalone CLI can replace the shared models_cache.json.
        # Refresh with this server's runtime before restoring a different model.
        self.call('model/list',{'includeHidden':True},timeout=20)
        home=Path(os.environ.get('CODEX_HOME') or Path.home()/'.codex')
        cache=json.loads((home/'models_cache.json').read_text(encoding='utf-8'))
        selected=next((m for m in cache['models'] if m['slug']==model),None)
        if selected is None:raise RpcError('当前 Codex 运行时未提供所选模型的原生指令：'+model+'；未降级或启动模型轮次')
        messages=selected['model_messages']
        # Current native instructions contain literal plugin://{{plugin_id}}
        # examples. Braces alone are not an unresolved template variable.
        if messages.get('instructions_variables'):
            raise RpcError('无法从当前模型配置恢复原生 Codex 指令')
        cached[model]={'text':messages['instructions_template']}
        self._native_instructions=cached
        return cached[model]

    def resume_options(self, thread_id, tools, model=codex_settings.DEFAULT_MODEL, request=None):
        """Keep canonical history for instruction updates; replace stale tool contracts."""
        thread=self.call('thread/read',{'threadId':thread_id,'includeTurns':False},timeout=20)['thread']
        if thread.get('id')!=thread_id:raise RpcError('Codex 会话回读身份不符')
        source=Path(thread['path'])
        base=None
        if source.suffix=='.zst' or (not source.exists() and Path(str(source)+'.zst').is_file()):
            if request is None:raise RpcError('SESSION_HISTORY_COMPRESSED：恢复压缩历史需要当前会话的显式执行权限')
            # Only the native runtime decompresses its history. Supply current
            # base instructions on this first load, not a later loaded resume.
            base=self.native_instructions(model)
            restored=self.call('thread/resume',{**request,'baseInstructions':base['text'],
                'threadId':thread_id,'excludeTurns':True},timeout=25)['thread']
            if restored.get('id')!=thread_id:raise RpcError('Codex 压缩历史恢复身份不符')
            source=Path(restored['path'])
        if not source.is_file():raise RpcError('SESSION_HISTORY_UNAVAILABLE：原会话历史不可读取，未新建会话或提交模型轮次')
        with source.open(encoding='utf-8') as handle:
            meta=json.loads(handle.readline())['payload']
        if meta.get('id')!=thread_id:raise RpcError('Codex 会话记录身份不符')
        def contracts(items):
            result={}
            for item in items:
                name=item['name']
                if name in result:raise RpcError('Codex 工具清单存在重复名称')
                result[name]={k:v for k,v in item.items() if k!='description'}
                result[name].setdefault('type','function')
                # Native history serializes an unspecified output schema as null.
                if result[name].get('outputSchema') is None:result[name].pop('outputSchema',None)
                if result[name].get('deferLoading') is False:result[name].pop('deferLoading')
            return result
        previous=meta.get('dynamic_tools') or []
        # Existing dynamic tools are immutable on resume. Old owner sessions can
        # keep their narrower dispatcher schema; current defaults apply in the
        # handler and new sessions expose the optional selection fields.
        current=contracts(tools)
        prior=contracts(previous)
        for name in ('codex_task_create','codex_task_send'):
            if name in current and name in prior:
                import copy
                current[name]=copy.deepcopy(current[name])
                props=current[name].get('inputSchema',{}).get('properties',{})
                old_props=prior[name].get('inputSchema',{}).get('properties',{})
                for key in ('model','reasoning_effort'):
                    if key not in old_props:props.pop(key,None)
        if prior!=current:
            if thread.get('status',{}).get('type') in ('active','inProgress','running','waitingForApproval','waitingForInput'):
                raise RpcError('原会话仍在执行，尚未替换 Session 或提交新轮次')
            raise SessionReplacementRequired('旧 Session 工具接口与当前版本不一致，需要新 Session 承接本次尚未提交的请求')
        base=base or self.native_instructions(model)
        options={'baseInstructions':base['text']}
        old={t['name']:t.get('description','') for t in previous}
        changed=[{'name':t['name'],'description':t.get('description','')} for t in tools
                 if old[t['name']]!=t.get('description','')]
        if changed:
            options['developerInstructions']='\n当前工具使用说明（替代同名工具的历史说明；身份、权限与回复限制仍按本轮规则执行）：\n'+json.dumps(changed,ensure_ascii=False)
        return options

    def close(self):
        with self.lock:
            if self.closed:
                return
            self.closed = True
            try:
                self.proc.stdin.close()
            except OSError:
                pass
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.proc.terminate()
            self.proc.wait(timeout=5)
        self.reader.join(timeout=2)
        self.workers.shutdown(wait=False, cancel_futures=True)
        self.err.close()
