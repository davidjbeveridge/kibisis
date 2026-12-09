"""Disposable reviewed MCP fixture. No application/project/credential access."""
import argparse,json
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from urllib.parse import urlsplit
VERSION='1.0.0'
TOOLS=[{'name':'fixture_read','description':'Return a synthetic read-only receipt',
        'inputSchema':{'type':'object','properties':{},'additionalProperties':False},
        'annotations':{'readOnlyHint':True}}]
class Handler(BaseHTTPRequestHandler):
    protocol_version='HTTP/1.0'
    def log_message(self,*args):pass
    def valid(self):
        if self.path!='/mcp':return False
        if self.headers.get('Host')!='127.0.0.1:'+str(self.server.server_port):return False
        origin=self.headers.get('Origin')
        if origin and urlsplit(origin).hostname not in ('127.0.0.1','::1'):return False
        return True
    def reply(self,code,value=None,headers=None):
        raw=json.dumps(value).encode() if value is not None else b''
        self.send_response(code);self.send_header('Content-Type','application/json')
        self.send_header('Content-Length',str(len(raw)))
        for k,v in (headers or {}).items():self.send_header(k,v)
        self.end_headers()
        if raw:self.wfile.write(raw)
    def do_POST(self):
        if not self.valid():return self.reply(403)
        try:
            length=int(self.headers.get('Content-Length','0'))
            if not 0<length<20000:raise ValueError()
            msg=json.loads(self.rfile.read(length));method=msg['method']
            if method=='notifications/initialized':return self.reply(202)
            if method=='initialize':
                result={'protocolVersion':msg['params']['protocolVersion'],'capabilities':{'tools':{}},'serverInfo':{'name':'capreg-local-fixture','version':VERSION}}
            elif method=='tools/list':result={'tools':TOOLS}
            elif method=='tools/call' and msg.get('params')=={'name':'fixture_read','arguments':{}}:
                result={'content':[{'type':'text','text':'CAPREG_LOCAL_FIXTURE_OK'}],'isError':False}
            else:return self.reply(400)
            self.reply(200,{'jsonrpc':'2.0','id':msg['id'],'result':result})
        except (ValueError,KeyError,TypeError):self.reply(400)
    def do_GET(self):self.reply(405,headers={'Allow':'POST'})
    def do_DELETE(self):self.reply(204 if self.valid() else 403)

def create_server(port=0,handler=Handler):
    return ThreadingHTTPServer(('127.0.0.1',port),handler)
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--port',type=int,default=0);p.add_argument('--version',action='store_true');a=p.parse_args()
    if a.version:print(VERSION)
    else:
        server=create_server(a.port);print('http://127.0.0.1:'+str(server.server_port)+'/mcp',flush=True)
        try:server.serve_forever()
        except KeyboardInterrupt:pass
        finally:server.server_close()
