"""Generic stdio worker for Codex skill tools. Business code lives in the skill."""
from contextlib import contextmanager
import importlib.util
import json
from pathlib import Path
import sys
import time
from types import SimpleNamespace


class BridgeFailure(ValueError):
    def __init__(self,method):
        self.stage=method
        super().__init__('受控调用未完成')


def rpc(method, **params):
    print(json.dumps({'method':method,'params':params},ensure_ascii=False),flush=True)
    reply=json.loads(sys.stdin.readline())
    if 'error' in reply:raise BridgeFailure(method)
    return reply['result']


class Session:
    def __init__(self, data):
        self.__dict__.update(data)
        self.store=SimpleNamespace(folder=Path(data['folder']))
        self.job=Path(data['job']);self.fed=len(self.batch)
    def source(self,args):return rpc('source',message_id=args.get('reply_to_message_id'))
    def lookup_employee(self,sender):return rpc('directory',sender=sender)
    def approve(self,request,scope):return rpc('approve',request=request,scope=scope)
    def send(self,args,call_id,**kwargs):return rpc('send',args=args,call_id=call_id)
    def ask_owner(self,args):return rpc('ask_owner',**args)
    @contextmanager
    def guard(self):
        rpc('begin')
        try:yield
        finally:rpc('end')


def main():
    path=Path(sys.argv[1]).resolve();sys.path.insert(0,str(path.parent))
    spec=importlib.util.spec_from_file_location('codex_skill_entry',path)
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    request=json.loads(sys.stdin.readline())
    session=Session(request['context'])
    try:
        value=module.invoke(request['tool'],request['arguments'],session)
        print(json.dumps({'result':value},ensure_ascii=False),flush=True)
    except Exception as exc:
        # Emit only fixed stages, never arbitrary exception text or adapter data.
        stage=getattr(exc,'stage',getattr(session,'stage','input'))
        allowed={'input','source','secret','directory','approve','begin','end','send','ask_owner','prepare','submit','readback'}
        if stage not in allowed:stage='input'
        detail={'code':stage.upper()+'_FAILED','stage':stage,'error_type':type(exc).__name__,
                'message':'技能执行未完成；按失败阶段核对记录，不能据此判断为旧版本或声明业务成功。'}
        if stage in {'input','source','secret'} and isinstance(exc,ValueError):detail['message']=str(exc)[:1000]
        session.job.mkdir(parents=True,exist_ok=True)
        with (session.job/'skill-errors.jsonl').open('a',encoding='utf-8') as log:
            log.write(json.dumps({**detail,'at':time.time()},ensure_ascii=False)+'\n')
        print(json.dumps({'error':detail},ensure_ascii=False),flush=True)


if __name__=='__main__':main()
