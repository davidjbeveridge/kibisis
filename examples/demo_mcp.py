"""Tiny fixture MCP server, no network, credentials, filesystem tools or routing."""
import json
import sys

for line in sys.stdin:
    request = json.loads(line)
    if 'id' not in request:
        continue
    method = request.get('method')
    if method == 'initialize':
        result = {'protocolVersion':'2024-11-05','capabilities':{'tools':{}},'serverInfo':{'name':'capreg-demo','version':'0.1.0'}}
    elif method == 'tools/list':
        result = {'tools':[{'name':'hello','description':'Return a nonsecret demo greeting','inputSchema':{'type':'object','properties':{},'additionalProperties':False}}]}
    elif method == 'tools/call' and request.get('params',{}).get('name') == 'hello':
        result = {'content':[{'type':'text','text':'Hello from the capability registry demo.'}]}
    elif method == 'ping':
        result = {}
    else:
        print(json.dumps({'jsonrpc':'2.0','id':request['id'],'error':{'code':-32601,'message':'Method not found'}}),flush=True)
        continue
    print(json.dumps({'jsonrpc':'2.0','id':request['id'],'result':result}),flush=True)
