#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 gigabite20
"""llm_agent.py against agents/mock_llm_server.py: good and bad answers in both formats."""
import os, sys, time, subprocess, socket, json, urllib.request
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'agents'))
import llm_agent                                                                        # noqa: E402

KEY = 'made-up-key'

def wait_port(port, limit=10):
    end=time.time()+limit
    while time.time()<end:
        try:
            s=socket.create_connection(('127.0.0.1',port),timeout=0.2); s.close(); return True
        except OSError:
            time.sleep(0.1)
    return False

def main():
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        port = s.getsockname()[1]
    proc=subprocess.Popen([sys.executable, os.path.join(ROOT, 'agents', 'mock_llm_server.py'),
                           '--host','127.0.0.1','--port',str(port)],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if not wait_port(port):
        proc.kill(); raise SystemExit('mock server did not start')
    try:
        # OpenAI valid
        os.environ['OPENAI_API_KEY']=KEY
        r=llm_agent.call_openai_compatible('hi','http://127.0.0.1:%d'%port,'m',KEY)
        assert llm_agent.parse_action(r)['action']=='wait', r
        # OpenAI invalid
        req=urllib.request.Request('http://127.0.0.1:%d/chat/completions?mode=invalid'%port,data=json.dumps({'model':'m','messages':[{'role':'user','content':'hi'}]}).encode(),headers={'Authorization':'Bearer ' + KEY,'Content-Type':'application/json'})
        with urllib.request.urlopen(req,timeout=5) as r: j=json.loads(r.read())
        r2=j['choices'][0]['message']['content']
        assert llm_agent.parse_action(r2) is None, r2
        # Anthropic valid
        os.environ['ANTHROPIC_API_KEY']=KEY
        r3=llm_agent.call_anthropic('hi','http://127.0.0.1:%d/v1'%port,'m',KEY)
        assert llm_agent.parse_action(r3)['action']=='wait', r3
        # Anthropic invalid
        req=urllib.request.Request('http://127.0.0.1:%d/v1/messages?mode=invalid'%port,data=json.dumps({'model':'m','max_tokens':8,'messages':[{'role':'user','content':'hi'}]}).encode(),headers={'x-api-key':KEY,'anthropic-version':'2023-06-01','Content-Type':'application/json'})
        with urllib.request.urlopen(req,timeout=5) as r: j=json.loads(r.read())
        r4=''
        for pp in j.get('content',[]):
            if pp.get('type')=='text': r4=pp.get('text','')
        assert llm_agent.parse_action(r4) is None, r4
        print('PASS llm_mock {openai_valid:true, openai_invalid_fallback:true, anthropic_valid:true, anthropic_invalid_fallback:true}')
    finally:
        proc.terminate(); proc.wait(timeout=5)

if __name__=='__main__':
    main()
