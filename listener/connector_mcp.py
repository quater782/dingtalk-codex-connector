"""Stdio MCP proxy for one private processor invocation; secrets only in env."""
import json
import os
import sys
import urllib.request

def main():
    url=os.environ['TWIN_TOOL_URL']; token=os.environ['TWIN_TOOL_TOKEN']
    if not url.startswith('http://127.0.0.1:'): raise ValueError('仅允许本机工具桥')
    opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for line in sys.stdin:
        request=json.loads(line)
        if 'id' not in request: continue
        try:
            body=json.dumps(request).encode()
            req=urllib.request.Request(url,body,{'Authorization':'Bearer '+token,'Content-Type':'application/json'})
            with opener.open(req,timeout=180) as response: value=json.load(response)
        except Exception as exc:
            value={'jsonrpc':'2.0','id':request['id'],'error':{'code':-32603,'message':str(exc)}}
        print(json.dumps(value,ensure_ascii=False),flush=True)

if __name__=='__main__': main()
