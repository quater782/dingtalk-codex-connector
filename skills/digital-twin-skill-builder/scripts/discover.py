"""Read-only capability discovery from office-agent catalogs and existing twin evidence.

No model calls, no credential/config loading, no claims that tools are personal
skills. The host AI reads the evidence pack and produces a grounded profile.
"""
from __future__ import annotations
import argparse
from collections import Counter
import datetime as dt
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import time

MAX_FILE=8_000_000
MAX_TOTAL=24_000_000
MAX_RECORDS=8000
DENIED={'auth.json','credentials.json','settings.json','config.toml','mcp.json','keyblob'}
SECRET=re.compile(r'(?i)(?:password|passwd|api[_ -]?key|access[_ -]?token|refresh[_ -]?token|client[_ -]?secret|authorization|cookie)\s*[=:]|bearer\s+\S+|BEGIN [A-Z ]*PRIVATE KEY|\bsk-[A-Za-z0-9_-]{16,}|\beyJ[A-Za-z0-9_-]{20,}\.')

def clean(value):
    lines=[]
    for line in str(value or '').splitlines():
        if SECRET.search(line):lines.append('[认证信息已排除]')
        else:lines.append(re.sub(r'(?<!\d)1[3-9]\d{9}(?!\d)','[手机号已排除]',line))
    return '\n'.join(lines)

def digest(value):return hashlib.sha256(value.encode('utf-8')).hexdigest()

class Discovery:
    def __init__(self,seconds=25,max_records=MAX_RECORDS):
        self.deadline=time.monotonic()+seconds;self.max_records=max_records
        self.bytes=0;self.records={};self.coverage=[];self.seen_files=set()

    def budget(self):
        if time.monotonic()>self.deadline:raise TimeoutError('能力发现达到时间上限，保留已采集内容')

    def read(self,path):
        self.budget();path=Path(path)
        if path.name.lower() in DENIED or path.name.lower().startswith('.env'):raise ValueError('不读取凭证或认证配置')
        if any(p.is_symlink() for p in (path,*path.parents)):raise ValueError('不跟随符号链接')
        size=path.stat().st_size
        if size>MAX_FILE or self.bytes+size>MAX_TOTAL:raise ValueError('达到文件或总字节读取上限')
        raw=path.read_bytes();self.bytes+=len(raw)
        return raw.decode('utf-8-sig')

    def add(self,kind,source,text,**meta):
        self.budget()
        text=clean(text).strip()
        if not text:return None
        # Source and locator participate in identity; duplicate copies of one
        # source ID remain one item rather than multiple independent witnesses.
        locator=str(meta.pop('locator',''))
        identity=kind+'\0'+str(source)+'\0'+locator+'\0'+text
        ident='E-'+digest(identity)[:16]
        if ident not in self.records and len(self.records)>=self.max_records:raise ValueError('达到证据记录上限')
        self.records[ident]={'id':ident,'kind':kind,'source':str(source),'locator':locator,
            'text':text,'sha256':digest(text),**meta}
        return ident

    def collect(self,label,fn):
        before=len(self.records)
        try:
            result=fn() or {}
            self.coverage.append({'source':label,'state':'read','records':len(self.records)-before,**result})
        except FileNotFoundError:self.coverage.append({'source':label,'state':'missing','records':0})
        except Exception as exc:self.coverage.append({'source':label,'state':'partial','records':len(self.records)-before,'reason':str(exc)})

    def skill_folder(self,folder,provider):
        folder=Path(folder)
        if not folder.exists():raise FileNotFoundError(folder)
        found=0
        # One level of skill folders only; do not recursively walk arbitrary projects.
        for path in sorted(folder.glob('*/SKILL.md'))[:300]:
            key=str(path.resolve())
            if key in self.seen_files:continue
            self.seen_files.add(key)
            body=self.read(path);front=body.split('---',2)[1] if body.startswith('---') else ''
            desc=next((line.partition(':')[2].strip().strip('"\'') for line in front.splitlines() if line.startswith('description:')),'')
            self.add('installed_skill',path,desc or body[:1200],name=path.parent.name,provider=provider,
                     attribution='software_capability',availability='installed_not_execution_verified')
            found+=1
        return {'skill_files':found,'limit':300,'partial':len(list(folder.glob('*/SKILL.md')))>300}

    def workbuddy(self,home):
        home=Path(home)
        def skills():
            cache=json.loads(self.read(home/'.skill-list-cache.json'));rows=cache.get('results',[])
            for row in rows[:300]:
                path=Path(row.get('filePath',''))
                self.seen_files.add(str(path.resolve()))
                self.add('installed_skill',path,row.get('description') or row.get('name',''),name=row.get('name'),
                    provider='workbuddy',attribution='software_capability',disabled=row.get('disable'),
                    automatic_invocation_disabled=row.get('disableModelInvocation'),
                    availability='cached_catalog_not_execution_verified')
            return {'cached_skills':len(rows),'partial':len(rows)>300}
        self.collect('workbuddy.skill_cache',skills)
        self.collect('workbuddy.skill_files',lambda:self.skill_folder(home/'skills','workbuddy'))
        def tools():
            entries=json.loads(self.read(home/'mcp-tool-list.json')).get('entries',{})
            count=0
            for group,rows in entries.items():
                if not isinstance(rows,list):continue
                for row in rows[:200]:
                    if not isinstance(row,dict):continue
                    self.add('platform_tool',home/'mcp-tool-list.json',row.get('description') or row.get('name',''),
                        locator=group+':'+str(row.get('name')),name=row.get('name'),provider='workbuddy',
                        attribution='software_capability',availability='cached_catalog_not_execution_verified')
                    count+=1
            return {'cached_tools':count}
        self.collect('workbuddy.tool_cache',tools)
        def sessions():
            path=home/'workbuddy.db'
            if not path.exists():raise FileNotFoundError(path)
            db=sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True,timeout=2)
            db.set_progress_handler(lambda:1 if time.monotonic()>self.deadline else 0,1000)
            try:
                accounts=db.execute('SELECT DISTINCT user_id FROM sessions WHERE deleted_at IS NULL LIMIT 2').fetchall()
                if len(accounts)>1:raise ValueError('发现多个 WorkBuddy 账号的会话；需先明确本人账号范围，未混合读取')
                total=db.execute('SELECT count(*) FROM sessions WHERE deleted_at IS NULL').fetchone()[0]
                rows=db.execute('SELECT id,cwd,title,custom_title,status,updated_at FROM sessions WHERE deleted_at IS NULL ORDER BY updated_at DESC LIMIT 101').fetchall()
                roots=[]
                for ident,cwd,title,custom,status,updated in rows[:100]:
                    roots.append(Path(cwd))
                    self.add('task_index',path,custom or title or '[无标题会话]',locator=ident,provider='workbuddy',
                        workspace=str(cwd),observed_status=status,time=updated,attribution='task_title_not_personal_proof')
                # The GUI database is a locator, never proof that a task succeeded.
                for root in dict.fromkeys(roots):
                    self.collect('workbuddy.transcripts:'+str(root),lambda root=root:self.transcripts(root/'.workbuddy','workbuddy'))
                return {'sessions':total,'sampled':min(len(rows),100),'partial':total>100}
            finally:db.close()
        self.collect('workbuddy.sessions',sessions)
        self.collect('workbuddy.home_transcripts',lambda:self.transcripts(home,'workbuddy'))

    def transcripts(self,root,provider):
        root=Path(root)
        if not root.exists():raise FileNotFoundError(root)
        candidates=[]
        for directory in ('sessions','projects'):
            folder=root/directory
            if not folder.exists():continue
            # Bounded depth: session.jsonl or project/session.jsonl; no logs or auth files.
            candidates.extend(folder.glob('*.jsonl'));candidates.extend(folder.glob('*/*.jsonl'))
        candidates=sorted(set(candidates),key=lambda p:p.stat().st_mtime,reverse=True)
        for path in candidates[:100]:
            for line_no,line in enumerate(self.read(path).splitlines(),1):
                try:row=json.loads(line)
                except ValueError:continue
                message=row.get('message',{});role=message.get('role') if isinstance(message,dict) else None
                role=role or row.get('type')
                if role not in ('user','assistant'):continue
                content=message.get('content',row.get('content','')) if isinstance(message,dict) else ''
                if isinstance(content,list):
                    # Tool results, system prompts, attachments and thinking are not owner statements.
                    content='\n'.join(x.get('text','') for x in content if isinstance(x,dict) and x.get('type')=='text')
                if not isinstance(content,str) or not content.strip():continue
                self.add('work_message',path,content[:16000],locator=str(line_no),provider=provider,role=role,
                    time=row.get('timestamp'),session=path.stem,
                    attribution='owner_input_not_completion_proof' if role=='user' else 'ai_output_not_owner_ability',
                    truncated=len(content)>16000)
        return {'transcript_files':min(len(candidates),100),'partial':len(candidates)>100}

    def twin(self,root):
        root=Path(root);data=root/'skills/personal-twin/data'
        def sources():
            rows=json.loads(self.read(data/'sources.json'))
            for row in rows:
                self.add('document_index',row.get('source',''),row.get('title',''),locator=row.get('id',''),
                    title=row.get('title'),domain=row.get('domain'),time=row.get('source_modified'),
                    attribution=row.get('authorship','unverified'),observed_status=row.get('status'))
            return {'documents':len(rows)}
        self.collect('existing_twin.document_index',sources)
        def knowledge():
            count=0
            for line in self.read(data/'knowledge.jsonl').splitlines():
                row=json.loads(line);count+=1
                self.add('work_document',row.get('source',''),row.get('text',''),
                    locator=str(row.get('start_line'))+':'+str(row.get('end_line')),
                    title=row.get('title'),domain=row.get('domain'),source_id=row.get('source_id'),
                    attribution='document_author_unverified',completion='snapshot_not_execution_proof')
            return {'chunks':count}
        self.collect('existing_twin.document_content',knowledge)
        def voice():
            count=0
            for line in self.read(data/'voice-train.jsonl').splitlines():
                row=json.loads(line)
                if row.get('split')!='train':continue  # Never contaminate held-out evaluation.
                count+=1
                self.add('owner_message',row.get('source',''),row.get('text',''),locator=row.get('id',''),
                    time=row.get('time'),conversation=row.get('conversation_id'),
                    actor_name=row.get('sender_name'),actor_id=row.get('sender_id'),
                    attribution=row.get('authorship','self-sent; authorship unverified'),split='train')
            return {'owner_training_messages':count}
        self.collect('existing_twin.owner_messages',voice)
        def rules():
            for name in ('identity-and-decisions.md','voice.md','calibration.md'):
                path=root/'skills/personal-twin/references'/name
                self.add('prior_profile',path,self.read(path),attribution='previous_synthesis_not_independent_evidence')
            path=root/'evaluation/验证报告.md'
            if path.exists():self.add('evaluation',path,self.read(path),attribution='prior_validation_record')
        self.collect('existing_twin.profile_and_evaluation',rules)

    def result(self):
        records=list(self.records.values());kinds=Counter(r['kind'] for r in records)
        return {'schema_version':1,'generated_at':dt.datetime.now(dt.timezone.utc).isoformat(),
            'coverage':self.coverage,'records':records,'counts':dict(kinds),'bytes_read':self.bytes,
            'partial':any(x.get('state')=='partial' or x.get('partial') for x in self.coverage),
            'boundaries':['工具与已安装 Skill 不等于本人的能力；缓存不证明实时可执行。',
                '本人输入/本人发送不等于本人独立完成；AI 输出不能证明本人的能力。',
                '文档作者和当前生效状态需核实；未把留出评测、凭证或全局记忆装入材料。']}

def report(pack):
    lines=['# 能力发现材料','', '这是一份证据盘点，尚未完成个人画像或风格验收。','',
        '## 采集范围','']
    for x in pack['coverage']:lines.append('- '+x['source']+'：'+x['state']+'；'+json.dumps({k:v for k,v in x.items() if k not in ('source','state')},ensure_ascii=False))
    lines+=['','## 证据类别','']+[f'- {k}：{v}' for k,v in pack['counts'].items()]
    lines+=['','## 文档业务域（不能据此推断本人职责）','']
    domains=Counter(x.get('domain','未分类') for x in pack['records'] if x['kind']=='document_index')
    lines += [f'- {k}：{v} 份来源' for k,v in domains.items()]
    lines+=['','## 下一步：由当前 AI 提炼，再由本人核对','',
        '读取 discovery.json 的证据，或使用 --query 按问题查证。复用已安装技能；从原始工作消息和文档提炼候选能力、判断案例及表达规则。每项引用 E- 证据 ID，标明作者/结果不明之处。不要让用户先填写技能 JSON。',
        '没有历史材料时，用一个真实工作问题开始访谈；不要生成空洞人设。','']
    return '\n'.join(lines)

def query(pack,text,limit=8):
    terms=[x for x in re.split(r'\s+',text.lower()) if x]
    scored=[]
    for row in pack['records']:
        body=(str(row.get('title',''))+' '+str(row.get('domain',''))+' '+row['text']).lower()
        score=sum(body.count(term) for term in terms)
        if score:scored.append((score,row))
    scored.sort(key=lambda x:-x[0]);out=[];per_source=Counter()
    for _,row in scored:
        source=(row['kind'],row['source'])
        if per_source[source]>=2:continue
        per_source[source]+=1;out.append(row)
        if len(out)>=limit:break
    return {'query':text,'hits':out,'matched':len(scored),'has_more':len(scored)>len(out),
            'warning':'词法检索只是证据定位，不能自动认定个人能力或独立见证数量。'}

def main():
    p=argparse.ArgumentParser();p.add_argument('--output',type=Path);p.add_argument('--home',type=Path,default=Path.home())
    p.add_argument('--provider',choices=['auto','workbuddy','codex','claudecode'],default='auto')
    p.add_argument('--twin-root',type=Path);p.add_argument('--pack',type=Path);p.add_argument('--query');p.add_argument('--limit',type=int,default=8)
    a=p.parse_args()
    if a.query:
        if not a.pack:p.error('--query 需要 --pack')
        print(json.dumps(query(json.loads(a.pack.read_text(encoding='utf-8')),a.query,max(1,min(20,a.limit))),ensure_ascii=False,indent=2));return
    if not a.output:p.error('需要 --output；输出到新目录，不覆盖已有材料')
    if a.output.exists():raise ValueError('输出目录已存在，请使用新目录保存新一轮发现')
    d=Discovery()
    if a.provider in ('auto','workbuddy'):d.workbuddy(a.home/'.workbuddy')
    for name,folder in [('codex',a.home/'.codex/skills'),('claudecode',a.home/'.claude/skills')]:
        if a.provider in ('auto',name):d.collect(name+'.skill_files',lambda name=name,folder=folder:d.skill_folder(folder,name))
    if a.provider in ('auto','codex'):
        d.collect('shared_agents.skill_files',lambda:d.skill_folder(a.home/'.agents/skills','shared_agents'))
    if a.provider=='claudecode':d.collect('claudecode.transcripts',lambda:d.transcripts(a.home/'.claude','claudecode'))
    root=a.twin_root
    if root is None:
        for candidate in (Path.cwd(),Path(__file__).resolve().parents[3]):
            if (candidate/'skills/personal-twin/data/sources.json').exists():root=candidate;break
    if root:d.twin(root)
    pack=d.result();a.output.mkdir(parents=True)
    (a.output/'discovery.json').write_text(json.dumps(pack,ensure_ascii=False,indent=2),encoding='utf-8')
    (a.output/'发现报告.md').write_text(report(pack),encoding='utf-8')
    print(json.dumps({'output':str(a.output.resolve()),'counts':pack['counts'],'partial':pack['partial'],'coverage':pack['coverage']},ensure_ascii=False,indent=2))

if __name__=='__main__':main()
