#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 gigabite20
"""Tests of the CNS dashboard. Models are agents/mock_llm_server.py; no real key is needed.

    python3 tests/test_dashboard.py [--shots folder] [--no-game]

Tests that need the game are skipped when it is not there (dashboard/server.py says where it is looked for); the others use tests/fake_game.py then.
With the game it takes about 3 minutes and opens the game window once, for the capture of a window. With firefox installed the page itself is tested too."""
import argparse, atexit, base64, collections, concurrent.futures, glob, http.server, importlib.util, json, math, os, re, shutil, signal, socket, struct, subprocess, sys
import tempfile, threading, time, types, urllib.error, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SERVER = os.path.join(ROOT, 'dashboard', 'server.py')
sys.path[:0] = [os.path.join(ROOT, 'dashboard'), os.path.join(ROOT, 'agents')]
import server as dash                                                                   # noqa: E402
import setups                                                                           # noqa: E402
import team as brain                                                                    # noqa: E402

KEYS = {'A': 'sk' + '-ant-LEAKTEST-made-up-XYZ', 'B': 'zq7LEAKTESTplainkey42w',           # made up, with and without a known prefix
        'header': 'LEAKTESTheadervalue77', 'own': 'LEAKTESTownmodelkey9317'}
GAME = os.path.abspath(dash.GAME)
HAS_GAME = os.path.isfile(GAME) and os.access(GAME, os.X_OK)
FAKE = os.path.join(HERE, 'fake_game.py')
TMP = tempfile.mkdtemp(prefix='cns-dashboard-test-')
atexit.register(shutil.rmtree, TMP, ignore_errors=True)
MOCK = 0
OLD_MATCH = os.path.join(HERE, 'testdata', 'invented_match.jsonl')      # a setup and decisions in the form of a recording, made up for these tests


def free_port():
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


def wait(what, test, seconds, show=None):
    """until test() is true; show: what to print when it does not get true"""
    end = time.time() + seconds
    while time.time() < end:
        value = test()
        if value:
            return value
        time.sleep(0.1)
    raise AssertionError('not within %d s: %s%s' % (seconds, what, ' ' + repr(show()) if show else ''))


class Dash:
    """a running server.py with its own output folder"""

    def __init__(self, name, *options):
        self.folder = os.path.join(TMP, name)
        os.makedirs(self.folder + '/tmp')
        self.out = open(self.folder + '/server.txt', 'w+')
        self.proc = subprocess.Popen(
            [sys.executable, '-X', 'dev', SERVER, '--port', '0', '--binary', GAME if HAS_GAME else FAKE, '--map', TMP + '/world.json', '--recordings', self.folder + '/rec',
             '--scenarios', self.folder + '/scenarios', '--saves', self.folder + '/saves',
             '--think-interval', '0.7', *([] if os.environ.get('DISPLAY') else ['--display', ':99']), *options], stdout=self.out, stderr=subprocess.STDOUT,
            env=dict(os.environ, TMPDIR=self.folder + '/tmp'))
        self.url = wait('server start', lambda: re.search(r'http\S+', self.said()), 10).group()
        self.base, self.token = self.url.split('/?token=')
        self.rows, self.raw = [], []
        threading.Thread(target=self.listen, daemon=True).start()

    def said(self):
        """what the server has printed so far"""
        with open(self.folder + '/server.txt') as f:
            return f.read()

    def __enter__(self):
        return self

    def __exit__(self, kind, *_):
        self.proc.terminate()
        self.proc.wait(20)
        said = self.said()
        trouble = re.search(r'Traceback|\w*Warning|Fatal Python error', said)       # -X dev shows them all
        assert kind or not trouble, 'the server printed: ' + said[-1500:]

    def listen(self):
        kind = ''
        try:
            for line in urllib.request.urlopen(self.base + '/api/events?token=' + self.token):
                line = line.decode().rstrip('\n')
                self.raw.append(line)
                if line.startswith('event: '):
                    kind = line[7:]
                elif line.startswith('data: ') and kind == 'log':
                    self.rows.append(json.loads(line[6:]))
        except OSError:          # the server has ended
            pass

    def call(self, path, body=None, headers=None):
        """(status, text)"""
        r = urllib.request.Request(self.base + path, None if body is None else json.dumps(body).encode(),
                                   {'X-CNS-Token': self.token} if headers is None else headers)
        try:
            with urllib.request.urlopen(r, timeout=20) as a:
                return a.status, a.read().decode()
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode()

    def ok(self, path, body=None):
        status, text = self.call(path, body)
        assert status == 200, (path, status, text)
        return json.loads(text)

    def state(self):
        return self.ok('/api/state')

    def connect(self, team, url, provider=None, key=None, unit=''):
        self.ok('/api/connect', {'team': team, 'unit': unit, 'provider': provider or {'A': 'anthropic', 'B': 'openai'}[team],
                                 'model': 'mock', 'base_url': url, 'key': KEYS[team] if key is None else key})

    def settled(self, team):
        return wait('answer of the model of team ' + team,
                    lambda: (t := self.state()['teams'][team])['phase'] in ('online', 'error') and t, 15)


def mock(mode):
    return 'http://127.0.0.1:%d/%s/v1' % (MOCK, mode)


class Trap(http.server.BaseHTTPRequestHandler):
    """passes the connection test; in the match /hang never answers in time and /revoked rejects the key, repeating it"""

    def do_POST(self):
        prompt = self.rfile.read(int(self.headers['Content-Length'])).decode()
        status, body = 200, {'content': [{'type': 'text', 'text': '{"action":"wait"}'}],
                             'choices': [{'message': {'content': '{"action":"wait"}'}}]}
        if 'YOUR UNITS' in prompt:
            if self.path.startswith('/hang'):
                time.sleep(4)
            else:
                status = 401
                body = {'error': {'message': 'Incorrect API key provided: ' + self.headers['Authorization']}}
        data = json.dumps(body).encode()
        try:
            self.send_response(status)
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except OSError:
            pass

    def log_message(self, *a):
        pass


class Firefox:
    """headless Firefox with an empty profile, driven through its Marionette port"""

    def __init__(self):
        port, profile = free_port(), tempfile.mkdtemp(prefix='firefox', dir=TMP)
        with open(profile + '/user.js', 'w') as f:
            for k, v in {'marionette.port': port, 'browser.shell.checkDefaultBrowser': False, 'app.update.enabled': False,
                         'browser.startup.homepage_override.mstone': 'ignore', 'datareporting.policy.dataSubmissionEnabled': False,
                         'toolkit.telemetry.enabled': False, 'network.captive-portal-service.enabled': False,
                         'network.connectivity-service.enabled': False, 'extensions.update.enabled': False,
                         'browser.safebrowsing.update.enabled': False, 'services.settings.server': 'http://127.0.0.1:9/',
                         'network.dns.localDomains': 'fonts.googleapis.com,fonts.gstatic.com'}.items():       # the tests need no internet, and do not wait for it
                f.write('user_pref(%s, %s);\n' % (json.dumps(k), json.dumps(v)))
        self.proc = subprocess.Popen([shutil.which('firefox-esr') or 'firefox', '--headless', '--marionette', '--no-remote',
                                      '--profile', profile], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        def attach():
            try:
                return socket.create_connection(('127.0.0.1', port), 1)
            except OSError:
                return None
        self.sock = wait('firefox', attach, 60)
        self.sock.settimeout(60)
        self.file, self.count = self.sock.makefile('rb'), 0
        self.read()
        self.do('WebDriver:NewSession')
        self.do('WebDriver:SetWindowRect', width=1440, height=1300)

    def read(self):
        size = b''
        while (c := self.file.read(1)) != b':':
            size += c
        return json.loads(self.file.read(int(size)))

    def do(self, command, **params):
        self.count += 1
        data = json.dumps([0, self.count, command, params]).encode()
        self.sock.sendall(b'%d:%s' % (len(data), data))
        _, _, error, result = self.read()
        assert not error, (command, error)
        return result

    def js(self, script, *args):
        return self.do('WebDriver:ExecuteScript', script=script, args=list(args))['value']

    def run(self, script, *args):
        """like js, but inside the page, where the variables of its script are; $ and fire(element, event) are there"""
        return json.loads(self.js('''const s = document.createElement("script"), [code, args] = arguments;
            s.textContent = `document.body.dataset.result = JSON.stringify(((...arguments) => {
                const fire = (e, t) => e.dispatchEvent(new Event(t, { bubbles: true }));` + code + `})(...${args})) || "null"`;
            document.body.append(s); s.remove(); return document.body.dataset.result''', script, json.dumps(args)))

    def click(self, x, y):
        """a real mouse click at a point of the window"""
        self.do('WebDriver:PerformActions', actions=[{'type': 'pointer', 'id': 'mouse', 'parameters': {'pointerType': 'mouse'}, 'actions': [
            {'type': 'pointerMove', 'x': round(x), 'y': round(y), 'origin': 'viewport'}, {'type': 'pointerDown', 'button': 0},
            {'type': 'pointerUp', 'button': 0}]}])

    def shot(self, path):
        with open(path, 'wb') as f:
            f.write(base64.b64decode(self.do('WebDriver:TakeScreenshot', full=True)['value']))

    def close(self):
        self.proc.terminate()
        self.proc.wait(20)


# ---- tests without the game

def test_wrong_key():
    with Dash('wrong-key') as d:
        for team in 'AB':
            d.connect(team, mock('badkey'))
            t = d.settled(team)
            assert t['text'] == 'ERROR · KEY REJECTED (401)', t
            assert 'Incorrect API key' in t['detail'] and '[key removed]' in t['detail'], t
        status, text = d.call('/api/match/start', {'scenario': 'robbery'})
        assert status == 409 and 'KEY REJECTED' in text, text
        wait('both errors in the stream', lambda: len(d.rows) >= 2, 5)
        assert [r['kind'] for r in d.rows] == ['ERROR', 'ERROR'], d.rows
    return 'status bar: ' + t['text']


def test_model_timeout():
    with Dash('timeout', '--agent-timeout', '1') as d:
        d.connect('A', mock('timeout'))
        d.connect('B', 'http://127.0.0.1:%d/v1' % free_port())
        a, b = d.settled('A')['text'], d.settled('B')['text']
        assert a == 'ERROR · TIMEOUT AFTER 1 S' and b == 'ERROR · NOT REACHABLE', (a, b)
        detail = d.settled('A')['detail']
        assert detail.endswith('did not answer within 1 s. A faster model plays better, TEST shows the list; for this one start server.py with --agent-timeout 3'), detail
    # single calls get lost: the connection test is made again, and a model that is usually quick is not waited for so long
    asked = []

    class Sleepy(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers['Content-Length']))
            asked.append(time.time())
            if len(asked) == 1:
                time.sleep(4)
                return
            text = json.dumps({'choices': [{'message': {'content': '{"action":{"action":"wait"}}'}}]}).encode()
            self.send_response(200)
            self.send_header('Content-Length', str(len(text)))
            self.end_headers()
            self.wfile.write(text)

        def log_message(self, *a):
            pass
    with http.server.ThreadingHTTPServer(('127.0.0.1', 0), Sleepy) as srv, Dash('sleepy', '--agent-timeout', '3') as d:
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        d.connect('A', 'http://localhost:%d/v1' % srv.server_address[1], 'groq', KEYS['own'])
        wait('second try', lambda: d.state()['teams']['A']['text'] == 'CONNECTING · SECOND TRY' or len(asked) > 1, 3)
        assert d.settled('A')['phase'] == 'online' and len(asked) == 2 and 0.8 < asked[1] - asked[0] < 1.6, (d.settled('A'), asked)
        srv.shutdown()
    limits, app = [], types.SimpleNamespace(args=types.SimpleNamespace(agent_timeout=0), match=None, limit=lambda login: dash.Limit())
    m, real = dash.Model(app, 'A', 'groq'), dash.CALLS['openai']

    def call(*a, timeout, seen, **k):
        limits.append(timeout)
        if fails:
            raise TimeoutError
        seen.update(headers={}, tokens=0)
        return '{}'
    dash.CALLS['openai'] = call
    try:
        for fails, pace, first in ((1, 0, True), (1, 0, True), (0, 0, False), (0, 1, False), (1, 1, False), (1, 1, False), (0, 1, False), (0, 1, False), (0, 12, False)):
            m.pace = pace
            try:
                m.ask('?', first=first)
            except TimeoutError:
                assert fails
    finally:
        dash.CALLS['openai'] = real
    assert limits == [20, 60, 30, 10, 10, 20, 30, 10, 30], limits
    return 'status bar: %s; no server: %s' % (a, b)


def test_game_missing():
    with Dash('no-game', '--binary', '/nonexistent/THE-BRO-linux') as d:
        for team in 'AB':
            d.connect(team, mock('valid'))
            assert d.settled(team)['phase'] == 'online'
        status, text = d.call('/api/match/start', {'scenario': 'robbery'})
        assert status == 409 and 'GAME NOT FOUND: /nonexistent/THE-BRO-linux' in text, text
        assert not d.state()['match']['name']
    broken = os.path.join(TMP, 'broken-game.sh')
    with open(broken, 'w') as f:
        f.write('#!/bin/sh\necho no graphics driver >&2\nexit 3\n')
    os.chmod(broken, 0o755)
    with Dash('broken-game', '--binary', broken) as d:
        for team in 'AB':
            d.connect(team, mock('valid'))
            d.settled(team)
        d.ok('/api/match/start', {'scenario': 'robbery'})
        result = wait('end', lambda: (m := d.state()['match'])['phase'] == 'ended' and m['result'], 15)
        assert result == 'GAME CLOSED (exit code 3)', result
        assert any('no graphics driver' in r.get('text', '') for r in d.rows), d.rows
    return 'GAME NOT FOUND; a game that crashes: ' + result


def test_start_checks():
    """what is missing on this computer is said at the start, with the command that installs it"""
    with Dash('checks', '--ffmpeg', 'no-ffmpeg-here', '--xdotool', 'no-xdotool-here', '--binary', '/nonexistent/THE-BRO-linux', '--display', '') as d:
        said = open(d.folder + '/server.txt').read()
        for text in ('MISSING  game', 'THE_BRO_GAME', 'MISSING  no-ffmpeg-here', 'sudo apt install ffmpeg', 'MISSING  no-xdotool-here',
                     'sudo apt install xdotool', 'MISSING  display', 'http://127.0.0.1:'):
            assert text in said, (text, said)
    with Dash('checks-good') as d:
        said = open(d.folder + '/server.txt').read()
        assert 'OK       game' in said and 'OK       map' in said and 'OK       display' in said, said
    with Dash('checks-map', '--binary', '/bin/false', '--map', TMP + '/no-map.json') as d:
        said = open(d.folder + '/server.txt').read()
        assert 'MISSING  map' in said and 'an invented one is shown' in said and not os.path.exists(TMP + '/no-map.json'), said
    return 'game, ffmpeg, xdotool, display and port are checked'


def test_access():
    with Dash('access') as d:
        token = {'X-CNS-Token': d.token}
        for path in ('/', '/api/state', '/api/events', '/stream.mjpg', '/api/export'):
            assert d.call(path, headers={})[0] == 403, path
            assert d.call(path, headers={'X-CNS-Token': 'wrong'})[0] == 403, path
        assert d.call('/api/connect', {'team': 'A'}, headers={})[0] == 403
        assert d.call('/api/state', headers=dict(token, Host='evil.example'))[0] == 403     # DNS rebinding
        assert d.call('/')[0] == 200
        for path in ('/api/export?match=../../server', '/server.py', '/../server.py'):
            assert d.call(path)[0] == 404, path
        assert d.call('/api/camera', {'view': 'map'})[0] == 409
        assert d.call('/api/task', {'team': 'C', 'task': ''})[0] == 409
        assert d.call('/api/connect', [1])[0] == 400
        status, text = d.call('/api/connect', {'team': 'A', 'provider': 'openai', 'model': 'm', 'key': KEYS['A'],
                                               'base_url': 'http://models.example/v1'})
        assert status == 409 and 'unencrypted' in text, text
        port = int(d.base.rsplit(':', 1)[1])
        with open('/proc/net/tcp') as f:
            bound = [l.split()[1] for l in f if l.split()[1].endswith(':%04X' % port) and l.split()[3] == '0A']
        assert bound == ['0100007F:%04X' % port], bound
        for part in ('', 'GET /api/st'):          # a browser that drops its connection between two requests, or within one; Dash() finds what the server prints
            with socket.create_connection(('127.0.0.1', port), 5) as c:
                c.sendall(('GET /api/state HTTP/1.1\r\nHost: 127.0.0.1\r\nX-CNS-Token: %s\r\n\r\n' % d.token).encode())
                assert c.recv(4096).startswith(b'HTTP/1.1 200')
                c.sendall(part.encode())
                time.sleep(0.2)
                c.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack('ii', 1, 0))      # closing resets it
        time.sleep(0.5)
        assert d.call('/')[0] == 200
    return 'token, host name and file paths checked; listens on 127.0.0.1 only; a dropped connection is no error'


def test_adapters():
    """a model that refuses optional parameters, one that does not answer in JSON, and the three kinds of API"""
    with Dash('adapters') as d:
        d.connect('A', mock('strict'))
        assert d.settled('A')['phase'] == 'online'
        d.connect('B', mock('invalid'))
        assert d.settled('B')['phase'] == 'online'
        wait('hint', lambda: any('not in the JSON format' in r['text'] for r in d.rows), 5)
        d.connect('B', mock('valid'), 'ollama')
        assert d.settled('B')['provider'] == 'ollama'
        for mode, text in (('strict', 'ONLINE'), ('badkey', 'ERROR · KEY REJECTED (401)')):
            d.connect('A', mock(mode) + 'beta', 'gemini')
            assert d.settled('A')['text'].startswith(text), (mode, d.state()['teams']['A'])
    return 'strict, non-JSON, local, Gemini'


def test_calls():
    """how a model is called: the tuning fields that it takes are found once, and an address that leads nowhere does not hold up the next one"""
    import llm_agent as llm
    asked = []

    class Picky(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            asked.append(body)
            level = body.get('generationConfig', {}).get('thinkingConfig', {}).get('thinkingLevel')
            no = ('API key not valid. Please pass a valid API key.' if 'wrong' in str(self.headers) else 'Unsupported value: temperature' if 'temperature' in body else
                  'Thinking level MINIMAL is not supported for this model.' if level == 'MINIMAL' else '')
            text = json.dumps({'error': {'message': no}} if no else {'choices': [{'message': {'content': 'ok'}}], 'candidates': [{'content': {'parts': [{'text': 'ok'}]}}]}).encode()
            self.send_response(400 if no else 200)
            self.send_header('Content-Length', str(len(text)))
            self.end_headers()
            self.wfile.write(text)

        def log_message(self, *a):
            pass
    with http.server.ThreadingHTTPServer(('127.0.0.1', 0), Picky) as srv:
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        port = srv.server_address[1]
        url, seen = 'http://127.0.0.1:%d' % port, {}
        for calls in (2, 3):            # refuses the temperature, but may still be told to think little; the second question is right at once
            assert llm.call_openai_compatible('q', url, 'gpt-5-mini', 'k', extra={'reasoning_effort': 'low'}, seen=seen) == 'ok' and len(asked) == calls, asked
            assert asked[-1]['reasoning_effort'] == 'low' and 'temperature' not in asked[-1], asked[-1]
        asked.clear()
        seen = {}
        for calls in (2, 3):
            assert llm.call_gemini('q', url, 'gemini-pro', 'k', seen=seen) == 'ok' and len(asked) == calls, asked
            assert asked[-1]['generationConfig'] == {'temperature': 0.2, 'thinkingConfig': {'thinkingLevel': 'LOW'}}, asked[-1]
        asked.clear()
        try:
            llm.call_gemini('q', url, 'gemini-pro', 'wrong')
            raise AssertionError('a wrong key was accepted')
        except urllib.error.HTTPError as e:
            assert e.code == 400 and 'API key not valid' in e.text and len(asked) == 1, (e.text, asked)
        # IPv6 that is announced and leads nowhere, eight times, as for Gemini
        dead, way = ('192.0.2.1', port), (socket.AF_INET, socket.SOCK_STREAM, 6, '')
        llm.socket = types.SimpleNamespace(**dict(vars(socket), getaddrinfo=lambda *a, **k: [(*way, dead)] * 8 + [(*way, ('127.0.0.1', port))]))     # only for this module: other tests run beside
        try:
            started = time.time()
            assert llm.call_gemini('q', 'http://provider.invalid:%d' % port, 'gemini-pro', 'k', seen=seen, timeout=20) == 'ok'
            took = time.time() - started
        finally:
            llm.socket = socket
            srv.shutdown()
        assert took < 4, took
    return 'little thinking where the model allows it; a wrong key is asked once; 8 dead addresses cost %.1f s' % took


def test_providers():
    """the list on the page, and what TEST answers"""
    want = {'anthropic', 'openai', 'gemini', 'openrouter', 'groq', 'deepseek', 'mistral', 'together', 'xai', 'ollama',
            'lmstudio', 'llamacpp', 'mock', 'custom'}
    with Dash('providers') as d:
        presets = d.ok('/api/providers')
        assert set(presets) == want, presets
        for name, p in presets.items():
            assert p['url'].startswith('http://127.0.0.1' if p['local'] else 'https://') or name == 'custom', p

        def models(url, provider='openai'):
            return d.ok('/api/models', {'team': 'A', 'provider': provider, 'base_url': url, 'key': KEYS['A']})
        for provider, url in (('openai', mock('valid')), ('anthropic', mock('valid')), ('gemini', mock('valid') + 'beta'),
                              ('openai', mock('valid') + '/chat/completions')):
            assert models(url, provider)['models'] == ['mock-large', 'mock-small'], provider       # no embedding model
        assert models(mock('valid'))['text'] == '2 MODELS · CHOOSE ONE, THEN RUN · A FAST ONE: mock-small'
        r = models(mock('strict'))
        assert r['models'] == [] and r['good'] and 'TYPE THE NAME' in r['text'], r
        r = models(mock('badkey'))
        assert r['text'] == 'KEY REJECTED (401)' and '[key removed]' in r['detail'] and not r['good'], r
        assert models('http://127.0.0.1:%d/v1' % free_port())['text'] == 'NOT REACHABLE'
        assert d.state()['teams']['A']['phase'] == 'offline' and not d.state()['teams']['A']['has_key'], 'TEST must not connect'
    return '%d providers; list, no list, wrong key, no server' % len(want)


class Echo(http.server.BaseHTTPRequestHandler):
    """a custom provider: notes the headers of every request and repeats them all in an error if asked to"""
    seen, complain = [], False

    def do_GET(self):
        Echo.seen.append({k.lower(): v for k, v in self.headers.items()})
        body = [{'id': 'm1'}, {'id': 'm2'}] if self.command == 'GET' else {'choices': [{'message': {'content': '{"action":"wait"}'}}]}
        status = 500 if Echo.complain else 200
        told = str(self.headers)
        if Echo.complain == 'long':            # a text that would be cut in the middle of the key
            told = 'x' * 290 + ' ' + self.headers['X-Gate'] + ' ' + told
        data = json.dumps({'error': {'message': told}} if Echo.complain else body).encode()
        self.rfile.read(int(self.headers.get('Content-Length') or 0))
        self.send_response(status)
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_POST = do_GET

    def log_message(self, *a):
        pass


def test_custom_login():
    """header name and format, extra headers, and that their secrets stay in the server"""
    echo = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Echo)
    threading.Thread(target=echo.serve_forever, daemon=True).start()
    url = 'http://127.0.0.1:%d/v1' % echo.server_port
    secret = KEYS['header']
    with Dash('custom') as d:
        def login(**kw):
            body = dict({'team': 'A', 'provider': 'custom', 'base_url': url, 'model': 'm1', 'key': KEYS['A']}, **kw)
            assert d.ok('/api/models', body)['models'] == ['m1', 'm2']
            listed = Echo.seen[-1]
            d.ok('/api/connect', body)
            assert d.settled('A')['phase'] == 'online', d.state()['teams']['A']
            asked = Echo.seen[-1]
            for name in ('authorization', 'x-api-key', 'x-login', 'x-gate'):
                assert listed.get(name) == asked.get(name), 'TEST and RUN log in differently'
            assert not asked['user-agent'].startswith('Python'), 'Groq refuses this name'
            return asked
        h = login(auth='bearer')
        assert h['authorization'] == 'Bearer ' + KEYS['A'] and 'x-api-key' not in h, h
        h = login(auth='x-api-key')
        assert h['x-api-key'] == KEYS['A'] and 'authorization' not in h, h
        h = login(auth='bearer', auth_name='X-Login')
        assert h['x-login'] == 'Bearer ' + KEYS['A'] and 'authorization' not in h, h
        h = login(auth='x-api-key', auth_name='X-Login', extra='X-Gate: %s\nX-Title: arena' % secret)
        assert (h['x-login'], h['x-gate'], h['x-title']) == (KEYS['A'], secret, 'arena'), h
        shown = d.state()['teams']['A']['extra']
        assert shown == 'X-Gate: \u2022\u2022\u2022\u2022\nX-Title: \u2022\u2022\u2022\u2022', shown
        h = login(auth='x-api-key', auth_name='X-Login', extra=shown, key='')         # what the page sends after a reload
        assert (h['x-login'], h['x-gate']) == (KEYS['A'], secret), h
        assert 'x-gate' not in login(auth='x-api-key', key=''), 'a deleted header is still sent'
        h = login(auth='none')
        assert not {'authorization', 'x-api-key', 'x-login'} & set(h) and not d.state()['teams']['A']['has_key'], h
        login(auth='bearer', extra='X-Gate: ' + secret)
        other = {'team': 'A', 'provider': 'custom', 'base_url': url + '/other', 'model': 'm1', 'extra': shown}
        for bad, why in ((other, 'again'), (dict(other, extra='X-Gate'), 'own line'), (dict(other, extra='Host: x'), 'own line'),
                         (dict(other, extra='', key='a b'), 'space'), (dict(other, extra='', auth_name='a b'), 'login header'),
                         (dict(other, extra='', base_url=''), 'enter the base URL'), (dict(other, extra='', base_url='ftp://x'), 'http://'),
                         (dict(other, extra='', base_url='https://u:p@x/v1'), 'login'),
                         (dict(other, extra='X-Gate: ' + secret, base_url='http://models.example/v1'), 'unencrypted')):
            status, text = d.call('/api/connect', bad)
            assert status == 409 and why in text, (status, text, why)
            assert not leaks(text), text
        d.connect('A', url + '/other', 'custom', key='')
        assert d.settled('A')['phase'] == 'online' and 'authorization' not in Echo.seen[-1], 'the key went to another address'
        login(auth='bearer', extra='X-Gate: ' + secret)
        Echo.complain = 'headers'
        body = {'team': 'A', 'provider': 'custom', 'base_url': url, 'model': 'm1', 'extra': 'X-Gate: ' + '\u2022' * 4}
        texts = [d.call('/api/models', body)[1]]
        d.ok('/api/connect', body)
        assert d.settled('A')['text'] == 'ERROR · PROVIDER ERROR (500)'
        wait('error in the stream', lambda: any('provider error' in r['text'] for r in d.rows), 5)
        texts += ['\n'.join(d.raw), d.call('/api/state')[1]]
        assert all('[key removed]' in t for t in texts), texts
        assert not leaks('\n'.join(texts)), 'secret in a text'
        Echo.complain = 'long'
        text = d.call('/api/models', body)[1]
        assert 'xxx' in text and secret[:6] not in text, 'part of a secret in a text: ' + text
    echo.shutdown()
    return 'Bearer, x-api-key, none, own header name, extra headers; secrets stay in the server'


class Gate(http.server.BaseHTTPRequestHandler):
    """a provider that accepts the keys in good, and notes the login of every request; None: a request without one"""
    good, seen = {}, []

    def do_POST(self):
        self.rfile.read(int(self.headers['Content-Length']))
        key = (self.headers.get('Authorization') or '').removeprefix('Bearer ') or self.headers.get('x-api-key')
        Gate.seen.append(key)
        ok = key in Gate.good
        data = json.dumps({'choices': [{'message': {'content': '{"action":"wait"}'}}]} if ok else {'error': {'message': 'Invalid API Key'}}).encode()
        self.send_response(200 if ok else 401)
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


def gate():
    """(server, base URL)"""
    s = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Gate)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return s, 'http://127.0.0.1:%d/v1' % s.server_port


NEW = {'bad': 'LEAKTESTrejectedkey0bad1', 'a': 'LEAKTESTfirstkey0000aaa2', 'b': 'LEAKTESTsecondkey000bbb3', 'unit': 'LEAKTESTcharacterkey0ccc4',
       'page': 'LEAKTESTpastedkey000ddd5', 'page2': 'LEAKTESTpastedtwice0eee6'}
KEYS.update(NEW)


def test_keys():
    """which key goes to the provider: always the one entered last in that card"""
    server, url = gate()
    Gate.good.update(dict.fromkeys(NEW[k] for k in ('a', 'b', 'unit')))
    with Dash('keys') as d:
        def run(key, team='A', unit='', provider='openai', base=url):
            """press RUN; (login that arrived, state of the card)"""
            before = len(Gate.seen)
            d.ok('/api/connect', {'team': team, 'unit': unit, 'provider': provider, 'base_url': base, 'model': 'm', 'key': key})

            def answered():
                t = d.state()['teams'][team]
                t = t['own'][unit] if unit else t
                return t['phase'] in ('online', 'error') and len(Gate.seen) > before and t
            t = wait('answer', answered, 10)
            assert len(Gate.seen) == before + 1, Gate.seen[before:]
            return Gate.seen[-1], t

        def refused(why, **body):
            before = len(Gate.seen)
            status, text = d.call('/api/connect', dict({'team': 'A', 'provider': 'openai', 'base_url': url, 'model': 'm', 'key': NEW['b']}, **body))
            assert status == 409 and why in text and not leaks(text) and len(Gate.seen) == before, (why, status, text)

        sent, t = run(NEW['a'])
        assert sent == NEW['a'] and t['phase'] == 'online' and t['key_end'] == 'aaa2', (sent, t)
        sent, t = run(NEW['b'])
        assert sent == NEW['b'] and t['key_end'] == 'bbb3', 'key B does not replace key A'
        assert run('')[0] == NEW['b'], 'an empty field keeps the key of the card'
        sent, t = run('  \u200b' + NEW['a'] + '\n')
        assert sent == NEW['a'], 'space around the key'
        for dots in ('\u2022' * 8, '*' * 8, '\u2026aaa2'):
            refused('key', key=dots)
        refused('two keys', key=NEW['a'] + NEW['b'])
        refused('two keys', key=NEW['b'] * 2)
        assert run('')[0] == NEW['a'], 'a refused entry changes the key'

        # a rejected key is not used again by itself, but can be entered again
        sent, t = run(NEW['bad'])
        assert t['text'] == 'ERROR \u00b7 KEY REJECTED (401)' and t['key_rejected'] and t['key_end'] == 'bad1' and 'OpenAI' in t['detail'], t
        refused('ending in bad1 was rejected', key='')
        assert run(NEW['bad'])[0] == NEW['bad']
        assert run(NEW['b'])[1]['key_rejected'] is False

        # another provider or address: never the old key, also not after switching back; and no key from the other team
        assert run('', provider='groq')[0] is None and run('', base=url + '/x')[0] is None and run('')[0] is None
        run(NEW['b'], 'B')
        assert run('')[0] is None, 'team A uses the key of team B'

        # characters: their own key, else visibly that of their team
        run(NEW['a'])
        assert run(NEW['unit'], unit='A2')[0] == NEW['unit'] and run('', unit='A2')[0] == NEW['unit']
        assert run('')[0] == NEW['a'], 'the key of a character goes to its team'
        assert run('', unit='A3')[0] == NEW['a'] and run(NEW['b'], unit='A3')[0] == NEW['b']
        assert run('', unit='A2')[0] == NEW['unit'], 'the key of another character'
        d.ok('/api/key/clear', {'team': 'A', 'unit': 'A2'})
        s = d.state()['teams']['A']
        assert not s['own']['A2']['has_key'] and s['own']['A2']['text'] == 'KEY CLEARED' and s['has_key'] and s['phase'] == 'online', s
        d.ok('/api/key/clear', {'team': 'A', 'unit': 'A9'})
        assert d.state()['teams']['A']['has_key'], 'a character without a model of its own clears the key of the team'
        d.ok('/api/key/clear', {'team': 'A'})
        s = d.state()['teams']['A']
        assert (s['has_key'], s['key_end'], s['phase'], s['text']) == (False, '', 'offline', 'KEY CLEARED'), s
        assert run('')[0] is None

        # a saved scenario has no key; its characters need one after a restart
        run(NEW['unit'], unit='A2')
        setup = match_of(['gang', 'gang'], ['police'], {'type': 'none'}, 'PINEFORD', 'WESTHAVEN')
        setup['agents'][1]['model'] = {'provider': 'openai', 'base_url': '  ' + url + '/ ', 'model': ' m '}
        d.ok('/api/setup/save', {'setup': setup, 'title': 'keys'})
        with open(d.folder + '/scenarios/keys.json') as f:
            text = f.read()
        assert not leaks(text) and 'key' not in json.loads(text)['agents'][1]['model'] and json.loads(text)['agents'][1]['model']['base_url'] == url, text

        # addresses
        for typed in ('  ' + url, url + '  ', '\u200b' + url + '\ufeff', '\t' + url + '/\n', url.replace('http', 'HTTP'), url + '/chat/completions'):
            assert run(NEW['a'], base=typed)[1]['base_url'] == url, repr(typed)
        refused('It starts with \u0131ttps://', base_url='\u0131ttps://api.groq.com/openai/v1')
        for bad in ('api.groq.com/openai/v1', 'ttps://api.groq.com', 'https:/api.groq.com', 'https://api groq.com', NEW['a']):
            refused('must start with http:// or https://', base_url=bad)
        assert not leaks('\n'.join(d.raw) + d.call('/api/state')[1])
        short = run('short77')[1]
        assert short['has_key'] and short['key_end'] == '', 'the end of a short key gives too much away'
    with Dash('keys-2', '--scenarios', TMP + '/keys/scenarios') as d:
        run(NEW['a'])
        run(NEW['b'], 'B')
        status, text = d.call('/api/match/start', {'scenario': 'keys'})
        assert status == 409 and 'A2 has a model of its own, which is not connected' in text, text
    server.shutdown()
    return 'the last key entered counts, for teams and characters; dots, double and rejected keys refused; addresses tidied'


def test_key_fields():
    """the same on the page, with real mouse and keyboard: paste, switch provider, START without RUN, CLEAR KEY, long addresses"""
    page = Firefox() if shutil.which('firefox-esr') or shutil.which('firefox') else None
    if not page:
        return 'NOT TESTED (no firefox)'
    server, url = gate()
    Gate.good.update(dict.fromkeys(NEW[k] for k in ('page', 'page2')))
    ctrl = '\ue009'
    try:
        with Dash('key-fields') as d:
            page.do('WebDriver:Navigate', url=d.url)
            wait('scenario list', lambda: page.js('return document.getElementById("arPlan").textContent'), 10)

            def keys(field, text):
                e = page.do('WebDriver:FindElement', using='css selector', value='#' + field)['value']
                page.do('WebDriver:ElementClick', id=list(e.values())[0])
                page.do('WebDriver:PerformActions', actions=[{'type': 'key', 'id': 'k', 'actions': [
                    {'type': t, 'value': c} for c, *mods in text for t, c in
                    [('keyDown', m) for m in mods] + [('keyDown', c), ('keyUp', c)] + [('keyUp', m) for m in mods]]}])

            def paste(text, field):
                page.js('const e = document.createElement("textarea"); e.id = "clip"; document.body.prepend(e); e.value = arguments[0];', text)
                keys('clip', [('a', ctrl), ('c', ctrl)])
                page.js('document.getElementById("clip").remove()')
                keys(field, [('v', ctrl)])

            def show(field):
                return page.js('const e = document.getElementById(arguments[0]); return e.value === undefined || e.tagName === "BUTTON" ? e.textContent : e.value', field)

            def choose(provider, card='A'):
                page.run('$("arProv" + arguments[1]).value = arguments[0]; fire($("arProv" + arguments[1]), "change")', provider, card)
            choose('openai')
            page.run('$("arUrlA").value = arguments[0]; fire($("arUrlA"), "input"); fire($("arUrlA"), "blur")', '  \u200b' + url + '  ')
            assert show('arUrlA') == url, show('arUrlA')
            paste(NEW['bad'], 'arKeyA')
            paste(NEW['page'] + ' ', 'arKeyA')
            assert show('arKeyA') == NEW['page'], 'the second key is added to the first one'
            assert show('arKeyEndA') == 'NEW KEY \u2026ddd5 \u00b7 PRESS RUN', show('arKeyEndA')
            page.run('$("arModelA").value = "m"; $("arConnA").click()')
            wait('online', lambda: 'ONLINE' in show('arStateA'), 10)
            assert Gate.seen[-1] == NEW['page'] and show('arKeyA') == '' and show('arKeyEndA') == 'KEY ENDS IN \u2026ddd5', show('arKeyEndA')

            # the server refuses the card: the key stays in the field, and the next one replaces it
            page.run('$("arUrlA").value = "ttps://x"; fire($("arUrlA"), "input")')
            paste(NEW['page2'], 'arKeyA')
            page.run('$("arConnA").click()')
            wait('refusal', lambda: 'must start with http' in show('arNote'), 5)
            assert show('arKeyA') == NEW['page2']
            page.run('$("arUrlA").value = arguments[0]; fire($("arUrlA"), "input")', url)
            paste(NEW['bad'], 'arKeyA')
            page.run('$("arConnA").click()')
            wait('rejected', lambda: 'KEY REJECTED' in show('arStateA'), 10)
            assert Gate.seen[-1] == NEW['bad'] and show('arKeyEndA') == 'KEY \u2026bad1 REJECTED', show('arKeyEndA')

            # another provider: no old error, no old key, and START says what is missing
            paste(NEW['page2'], 'arKeyA')
            choose('gemini')
            assert show('arKeyA') == '' and 'Paste the key of Google Gemini' in show('arHintA'), show('arHintA')
            wait('status of the changed card', lambda: show('arStateA') == 'CHANGED \u00b7 PRESS RUN', 5)
            assert show('arKeyEndA') == 'KEY OF OpenAI IS NOT USED HERE', show('arKeyEndA')
            before = len(Gate.seen)
            page.run('$("arStart").click()')
            wait('hint of START', lambda: 'the card shows Google Gemini, but OpenAI is still connected. Press RUN' in show('arNote'), 5)
            assert len(Gate.seen) == before and d.state()['match']['phase'] == 'none'
            page.run('$("arClearA").click()')
            wait('cleared', lambda: not d.state()['teams']['A']['has_key'] and show('arKeyEndA') == 'NO KEY', 5)
            assert page.js('return document.getElementById("arClearA").hidden')

            # a character: its own key; the team's one is not copied into its card
            choose('openai')
            page.run('$("arUrlA").value = arguments[0]; fire($("arUrlA"), "input"); $("arModelA").value = "m"', url)
            paste(NEW['page'], 'arKeyA')
            page.run('$("arConnA").click()')
            wait('online', lambda: 'ONLINE' in show('arStateA'), 10)
            paste(NEW['page'], 'arKeyA')
            page.run('$("arSetup").click(); const s = $("suManA2").querySelectorAll("select")[1]; s.value = "1"; fire(s, "change")')
            assert show('arKeyA2') == '' and show('arKeyEndA2') == 'USES THE TEAM\u2019S KEY, ENDS IN \u2026ddd5', show('arKeyEndA2')
            paste(NEW['page2'], 'arKeyA2')
            page.run('$("arConnA2").click()')
            wait('own model', lambda: 'ONLINE' in show('arStateA2'), 10)
            assert Gate.seen[-1] == NEW['page2'] and show('arKeyEndA2') == 'KEY ENDS IN \u2026eee6', show('arKeyEndA2')
            page.run('$("suDone").click(); $("arClearA").click()')

            # an address that is longer than its field is shown from its beginning after the field is left
            for provider in ('groq', 'gemini'):
                choose(provider)
                keys('arUrlA', [('\ue010',)])           # End
                keys('arModelA', [('\ue010',)])
                at = page.js('const e = document.getElementById("arUrlA"); return [e.scrollLeft, e.scrollWidth - e.clientWidth, e.title]')
                assert at[0] == 0 and at[2].startswith('https://') and (provider != 'groq' or at[1] <= 0), (provider, at)
            texts = page.js('return [document.documentElement.outerHTML, document.body.innerText, JSON.stringify(sessionStorage), JSON.stringify(localStorage), '
                            '[...document.querySelectorAll("input,textarea")].map(e => e.value).join()]')
            assert not any(leaks(t) for t in texts + ['\n'.join(d.raw), d.call('/api/state')[1]]), 'key on the page'
    finally:
        page.close()
        server.shutdown()
    return 'paste replaces; switching clears key and old error; START needs RUN; CLEAR KEY; addresses shown from the start'


def team(side, *roles, **more):
    return [dict({'id': '%s%d' % (side, i), 'role': r, 'team': {'A': 'team_a', 'B': 'team_b'}[side]}, **more) for i, r in enumerate(roles, 1)]


def match_of(a, b, win, start_a, start_b, **more):
    """a setup as the page sends it"""
    return dict({'title': 'TEST', 'time_limit': 240, 'agents': team('A', *a) + team('B', *b), 'win': win,
                 'teams': [{'name': 'team_a', 'start': start_a}, {'name': 'team_b', 'start': start_b}]}, **more)


def test_setups():
    """what can be played and what is refused; a saved scenario comes back identical; no key gets into a file"""
    good = match_of(('main', 'taxi_driver', 'gang'), ('police', 'police', 'tourist'), {'type': 'race', 'points': ['PINEFORD', [-4700, -4500.5]], 'radius': 12},
                    'WESTHAVEN', [-3300, -2500], cars={'A': 2, 'B': 1}, sides=['WOLVES', ''], tasks=['Take the car.', 'Stop \u00abthem\u00bb.'], seed=7)
    good['agents'][1]['task'] = 'Drive the others.'
    good['agents'][2]['model'] = {'provider': 'custom', 'base_url': mock('play'), 'model': 'mock-large'}
    good['agents'].append({'id': 'w1', 'role': 'witness', 'team': 'civilian', 'spawn': 'SHOP 1'})
    with Dash('setups') as d:
        presets = d.ok('/api/scenarios')
        assert [k for k, v in presets.items() if v['preset']] == ['robbery', 'chase', 'free_roam', 'build_race', 'city_builders'], list(presets)
        for name, v in presets.items():
            again = d.ok('/api/setup/check', {'setup': v['setup']})['setup']
            assert again == v['setup'], (name, 'changes when it is read again')
            with open(os.path.join(setups.PRESETS, name + '.json')) as f:
                file = json.load(f)
            for key in ('name', 'seed', 'time_limit', 'agents', 'escape_point', 'tasks', 'sides'):
                assert v['setup'].get(key) == file.get(key), (name, key, v['setup'].get(key), file.get(key))
        roam = setups.for_game(presets['free_roam']['setup'])
        assert [(c['id'], c['team']) for c in roam['vehicles']] == [('acar1', 'team_a'), ('bcar1', 'team_b')], 'free roam: one car for each, and the game knows whose'
        assert not {'tasks', 'sides', 'title'} & set(roam) and not any('model' in a or 'task' in a for a in roam['agents']), roam
        first = d.ok('/api/setup/check', {'setup': good})['setup']
        assert [c['model'] for c in first['vehicles']] == ['taxi', 'compact', 'cop'], first['vehicles']
        assert first['sides'] == ['WOLVES', 'MIXED'] and len(first['agents']) == 7, first
        name = d.ok('/api/setup/save', {'setup': good, 'title': 'My Race #1'})['name']
        path = d.folder + '/scenarios/my_race_1.json'
        assert name == 'my_race_1' and os.path.isfile(path), name
        saved = d.ok('/api/scenarios')[name]
        assert saved['title'] == 'MY RACE #1' and not saved['preset'], saved
        want = dict(first, name=name, title='MY RACE #1')
        assert saved['setup'] == want, (saved['setup'], want)
        with open(path) as f:
            before = f.read()
        for body, why in (({'setup': good, 'title': 'My Race #1'}, 'EXISTS'), ({'setup': good, 'title': 'Robbery'}, 'preset'),
                          ({'setup': good, 'title': '../../x'}, None), ({'setup': good, 'title': ' - '}, 'name'),
                          ({'setup': dict(good, tasks=['use ' + KEYS['A'], '']), 'title': 'k'}, 'API key')):
            status, text = d.call('/api/setup/save', body)
            assert (status, why or '') == (409 if why else 200, why or '') and (why or '"x"') in text, (body['title'], status, text)
        assert open(path).read() == before, 'saving again without asking replaced the file'
        d.ok('/api/setup/save', {'setup': saved['setup'], 'title': 'My Race #1', 'replace': True})
        assert open(path).read() == before, 'load and save changes the file'
        with open(d.folder + '/scenarios/foreign.json', 'w') as f:
            json.dump({'name': 'foreign', 'agents': [{'id': 'bot'}]}, f)
        assert d.call('/api/setup/save', {'setup': good, 'title': 'foreign', 'replace': True})[0] == 409
        assert sorted(os.listdir(d.folder + '/scenarios')) == ['foreign.json', 'my_race_1.json', 'x.json'] and 'foreign' not in d.ok('/api/scenarios')
    with Dash('setups-2', '--scenarios', TMP + '/setups/scenarios') as d:
        assert d.ok('/api/scenarios')[name]['setup'] == want, 'different after a restart of the server'

        def refused(why, **change):
            status, text = d.call('/api/setup/check', {'setup': dict(good, **change)})
            assert status == 409 and why in text, (why, status, text)
        refused('10 characters, not 11', agents=team('A', *['gang'] * 5) + team('B', *['police'] * 6))
        refused('--max-players 11', agents=team('A', *['gang'] * 5) + team('B', *['police'] * 6))
        refused('TEAM B needs', agents=team('A', 'gang'))
        refused('unknown role', agents=team('A', 'wizard') + team('B', 'police'))
        refused('no place called', teams=[{'name': 'team_a', 'start': 'ATLANTIS'}])
        refused('Start of TEAM A must be a number', teams=[{'name': 'team_a', 'start': [9e9, 0]}])
        refused('needs criminals in one team and police', win={'type': 'escape'}, escape_point='PINEFORD', agents=team('A', 'gang') + team('B', 'tourist'))
        refused('Unknown win condition', win={'type': 'dance'})
        refused('starts at the place to reach', win={'type': 'reach', 'point': 'WESTHAVEN'})
        refused('The place to reach', win={'type': 'reach'})
        refused('1 to 16 points', win={'type': 'race', 'points': []})
        refused('too close together', win={'type': 'deliver', 'pickup': [0, 0], 'drop': [3, 0]})
        refused('time to survive', win={'type': 'survive', 'time': 999})
        refused('time limit in seconds', time_limit=None)
        r = d.ok('/api/setup/check', {'setup': dict(good, win={'type': 'stop'}, agents=team('A', 'gang', 'tourist') + team('B', 'police'))})
        assert 'may arrest A2 of TEAM A only after a crime' in r['notes'][0], r['notes']
        for side in 'AB':
            d.connect(side, mock('valid'))
            d.settled(side)
        status, text = d.call('/api/match/start', {'setup': good})
        assert status == 409 and 'A3 has a model of its own, which is not connected' in text, text
        d.connect('A', mock('badkey'), 'custom', KEYS['own'], 'A3')
        wait('its own answer', lambda: d.state()['teams']['A']['own']['A3']['phase'] == 'error', 10)
        assert d.state()['teams']['A']['phase'] == 'online', 'the model of one character changes that of the team'
        assert d.call('/api/connect', {'team': 'A', 'unit': 'B1', 'provider': 'ollama'})[0] == 409
        assert not leaks('\n'.join(d.raw) + d.call('/api/state')[1])
    return '5 presets; save, restart, load: identical; 14 bad setups refused; own model is separate'


# ---- tests with the game

def leaks(text):
    return [k for k in KEYS.values() if k in text] or dash.KEY_LIKE.findall(text)


def children_know_no_key(d):
    n = 0
    for pid in subprocess.run(['pgrep', '-P', str(d.proc.pid)], capture_output=True, text=True).stdout.split():
        for f in ('cmdline', 'environ'):
            try:
                with open('/proc/%s/%s' % (pid, f), 'rb') as h:
                    text = h.read().decode(errors='replace')
            except OSError:
                continue
            n += 1
            assert not any(k in text for k in KEYS.values()), 'key in %s of process %s' % (f, pid)
    assert n >= 2
    return n


def windows(d):
    """visible windows of the game that this dashboard runs: asks the window manager for its list, because a search through all windows takes very long while several games draw"""
    def ask(*what):
        return subprocess.run(['xprop', *what], capture_output=True, text=True).stdout
    found = []
    for window in re.findall(r'0x[0-9a-f]+', ask('-root', '_NET_CLIENT_LIST')):
        pid = re.search(r'= (\d+)', ask('-id', window, '_NET_WM_PID'))
        if pid and int(pid.group(1)) in games(d):
            found.append(str(int(window, 16)))
    return found


def window_state(d):
    """why the game window cannot be seen: closed, minimised, on another workspace, or xdotool failed"""
    def ask(*command):
        r = subprocess.run(command, capture_output=True, text=True)
        return (r.stdout + r.stderr).strip()
    state = ['view %s' % d.state()['view'], 'workspace ' + ask('xdotool', 'get_desktop')]
    for pid in ask('pgrep', '-P', str(d.proc.pid)).split():
        found = ask('xdotool', 'search', '--all', '--pid', pid, '--name', 'THE BRO')
        state.append('process %s: %s' % (pid, found[:200] or 'no window'))
        for w in found.split():
            if w.isdigit():
                state += re.findall('Map State: .*', ask('xwininfo', '-id', w)) + [ask('xprop', '-id', w, 'WM_STATE', '_NET_WM_STATE', '_NET_WM_DESKTOP')]
    return ' | '.join(state)


def picture(d):
    """the newest picture, small and grey, as numbers"""
    r = urllib.request.Request(d.base + '/api/frame', None, {'X-CNS-Token': d.token})
    with urllib.request.urlopen(r, timeout=20) as a:
        data = a.read()
    small = subprocess.run(['ffmpeg', '-v', 'error', '-f', 'mjpeg', '-i', 'pipe:0', '-vf', 'scale=64:36', '-pix_fmt', 'gray', '-f',
                            'rawvideo', 'pipe:1'], input=data, capture_output=True).stdout
    assert len(small) == 64 * 36, 'no picture: %d bytes' % len(data)
    return small


def difference(a, b):
    return sum(abs(x - y) for x, y in zip(a, b)) / len(a)


def test_match(shots=None):
    """robbery with a model on both sides and a hidden game window, from the first click to the winner"""
    page = Firefox() if shutil.which('firefox-esr') or shutil.which('firefox') else None
    try:
        with Dash('match') as d:
            if page:
                page.do('WebDriver:Navigate', url=d.url)
                wait('scenario list', lambda: page.js('return document.getElementById("arPlan").textContent'), 10)
                assert page.js('return document.getElementById("arProvA").options.length') == 14
                for team, provider in (('A', 'custom'), ('B', 'openai')):
                    page.js('''const [t, p, url, key] = arguments, $ = id => document.getElementById(id + t);
                        $('arProv').value = p; $('arProv').dispatchEvent(new Event('change'));
                        $('arUrl').value = url; $('arKey').value = key; $('arModel').value = '';
                        if (p === 'custom') $('arExtra').value = 'X-Gate: ' + arguments[4];
                        $('arTest').click();''', team, provider, mock('play'), KEYS[team], KEYS['header'])
                    wait('model list on the page', lambda: page.js('return document.getElementById("arPick" + arguments[0]).options.length', team) == 3, 10)
                    page.js('''const $ = id => document.getElementById(id + arguments[0]);
                        $('arPick').value = 'mock-large'; $('arPick').dispatchEvent(new Event('change')); $('arConn').click();''', team)
            else:
                for team in 'AB':
                    d.connect(team, mock('play'))
            for team in 'AB':
                t = d.settled(team)
                assert t['phase'] == 'online' and t['text'].startswith('ONLINE'), t
            d.ok('/api/match/start', {'scenario': 'robbery', 'video': True})
            assert d.call('/api/match/start', {'scenario': 'robbery'})[0] == 409
            if page:
                wait('message while the game starts', lambda: 'STARTING THE GAME' in page.js('return document.getElementById("arNote").textContent'), 5)
            wait('match', lambda: d.state()['match']['phase'] == 'running', 60)
            wait('live view', lambda: d.state()['view']['live'], 20)
            assert d.state()['view']['source'] == 'stream' and not windows(d), 'the game window is not hidden'
            seen = {}
            for view in ('A1', 'B2', 'free', 'map'):       # with the buttons of the page, if there is one
                if page:
                    page.js('document.querySelector("[data-cam=" + arguments[0] + "]").click()', view[0] if view[1:].isdigit() else view)
                else:
                    d.ok('/api/camera', {'view': view})
                wait('camera ' + view, lambda: d.state()['match']['camera'] == view, 5, lambda: (
                    d.state()['match'], page and page.run('return [state.match.camera, state.match.phase, state.match.units, $("arNote").textContent, refusal]')))
                if view == 'free':
                    d.ok('/api/camera', {'view': view, 'up': 30, 'yaw': 1.5, 'pitch': -0.5})
                time.sleep(1.5)
                seen[view] = picture(d)
            for a, b in (('A1', 'B2'), ('A1', 'free'), ('A1', 'map'), ('B2', 'free'), ('B2', 'map'), ('free', 'map')):
                assert difference(seen[a], seen[b]) > 8, 'the views %s and %s look the same' % (a, b)
            d.ok('/api/camera', {'view': 'A1'})
            assert d.call('/api/camera', {'view': 'X9'})[0] == 409
            children_know_no_key(d)
            wait('robbery', lambda: d.state()['teams']['A']['cash'] > 0, 60)
            time.sleep(2)
            if page:
                seen = page.js('return [document.documentElement.outerHTML, document.body.innerText, '
                               '[...document.querySelectorAll("input,textarea,select")].map(e => e.value).join("\\n")]')
                assert not any(leaks(s) for s in seen), 'key on the page'
                assert 'ROBBERY' in seen[1] and re.search(r'TEAM A THINK\n', seen[1]) and re.search(r'B\d ACT\n', seen[1]), seen[1][-800:]
                live = page.js('return ["arLive", "arNote"].map(i => document.getElementById(i).textContent).join(" | ")')
                assert re.match(r'LIVE [1-9]\d* FPS', live), 'no live view on the page: ' + live
                colours = page.js('''const v = document.getElementById("arView"), seen = new Set();
                    const d = v.getContext("2d").getImageData(0, 0, v.width, v.height).data;
                    for (let i = 0; i < d.length; i += 4000) seen.add(d[i] << 16 | d[i + 1] << 8 | d[i + 2]);
                    return v.hidden ? 0 : seen.size''')
                assert colours > 50, 'no picture on the page: %d colours' % colours
                if shots:
                    page.shot(os.path.join(shots, 'match-live.png'))
            m = wait('winner', lambda: (m := d.state()['match'])['phase'] == 'ended' and m, 300)
            assert re.fullmatch(r'WINNER: TEAM (A · CREW|B · POLICE)', m['result']), m
            assert all(u['out'] in ('arrested', 'escaped', 'dead') for u in m['roster'] if u['side'] == 'A'), m['roster']
            if page:
                wait('winner on the page', lambda: m['result'] in page.js('return document.getElementById("arMatch").textContent'), 5)
                wait('winner in the game panel', lambda: page.js('return document.getElementById("arNote").textContent') == m['result'], 5)
                assert not page.js('return document.getElementById("arView").hidden'), 'the last picture is missing in the game panel'
                if shots:
                    page.shot(os.path.join(shots, 'match-winner.png'))
            kinds = {}
            for r in d.rows:
                kinds.setdefault(r.get('unit'), set()).add(r.get('kind'))
            assert all('THINK' in kinds[t] for t in 'AB'), kinds
            assert all({'SEE'} <= kinds[u] and kinds[u] & {'ACT', 'AUTO'} for u in ('A1', 'A2', 'B1', 'B2', 'B3')), kinds
            assert d.rows[-1]['text'] == m['result'], d.rows[-1]
            with open(d.folder + '/rec/match_0001.jsonl', encoding='utf-8') as f:
                text = f.read()
            assert d.call('/api/export')[1] == text
            rows = [json.loads(l) for l in text.splitlines()]
            assert rows[-1]['type'] == 'match_end' and rows[-1]['winner'] == m['winner'], rows[-1]
            assert {'spawn', 'robbery', 'scenario_end', 'action', 'agent'} <= {r['type'] for r in rows}
            shown = [r for r in d.rows if r['type'] == 'agent']
            assert [r for r in rows if r['type'] == 'agent'] == shown, 'recording and event stream differ'
            size = subprocess.run(['ffprobe', '-v', 'error', '-show_entries', 'stream=width,height', '-of', 'csv=p=0',
                                   d.folder + '/rec/match_0001.mp4'], capture_output=True, text=True).stdout.strip()
            assert size == '%d,%d' % dash.SIZE, size
            assert not leaks('\n'.join(d.raw) + d.call('/api/state')[1])
            assert not os.listdir(d.folder + '/tmp'), 'temporary files left'
    finally:
        if page:
            page.close()
    return '%s at %s, %d entries, page %s' % (m['result'], m['clock'], len(shown), 'tested' if page else 'NOT TESTED (no firefox)')


def played(d, seconds):
    """wait for the end of the match: (state of the match, rows of the recording)"""
    m = wait('end of the match', lambda: (m := d.state()['match'])['phase'] == 'ended' and m, seconds)
    with open(d.folder + '/rec/match_0001.jsonl', encoding='utf-8') as f:
        text = f.read()
    assert not leaks(text + '\n'.join(d.raw) + d.call('/api/state')[1])
    rows = [json.loads(l) for l in text.splitlines()]
    roles = {a['id']: (a['team'], a['role']) for a in rows[0]['scenario']['agents']}
    robbers = set()
    for r in rows:          # the rule for police, checked on everything that happened
        if r['type'] == 'crime':
            robbers.add(r['id'])
        if r['type'] == 'arrest':
            (mine, role), (other, victim) = roles.get(r['id'], ('', 'police')), roles[r['target']]       # cop1, ...: the game's own
            assert role == 'police' and mine != other and (setups.kind(victim) == 'crime' or r['target'] in robbers), r
    return m, rows


def test_3v3(shots=None):
    """made on the setup screen with mouse and lists: roles, starts, own task, own model, deliver; saved, loaded, played"""
    page = Firefox() if shutil.which('firefox-esr') or shutil.which('firefox') else None
    if not page:
        return 'NOT TESTED (no firefox)'
    try:
        with Dash('3v3') as d:
            for side in 'AB':
                d.connect(side, mock('play'))
                d.settled(side)
            page.do('WebDriver:Navigate', url=d.url)

            def ready():
                return page.js('return document.getElementById("arPlan").textContent')
            wait('scenario list', ready, 10)
            page.run('''$('arSetup').click();
                for (const t of 'AB') { $('suCount' + t).value = 3; fire($('suCount' + t), 'change'); }
                const set = (e, v) => { e.value = v; fire(e, 'change'); };
                ['main', 'taxi_driver', 'delivery_driver'].forEach((r, i) => set($('suManA' + (i + 1)).querySelector('select'), r));
                set($('suStartB'), 'CITY HOSPITAL');
                set($('suWin'), 'deliver');
                const own = $('suManA2').querySelector('.man > input'); own.value = 'Bring the second item.'; fire(own, 'input');
                const name = $('suNameA'); name.value = 'movers'; fire(name, 'input');
                set($('suManA3').querySelectorAll('select')[1], '1');
                set($('arProvA3'), 'custom'); $('arUrlA3').value = arguments[0] + '/chat/completions'; fire($('arUrlA3'), 'input');
                $('arModelA3').value = 'mock-small'; fire($('arModelA3'), 'input');
                $('arKeyA3').value = arguments[1]; fire($('arKeyA3'), 'input'); $('arConnA3').click();''', mock('play'), KEYS['own'])
            wait('own model', lambda: 'ONLINE' in page.js('return document.getElementById("arStateA3").textContent'), 10)
            assert page.run("return $('arKeyA3').value") == ''
            before = page.run('return $("suMap").getBoundingClientRect().top + scrollY')
            for tool, x, z in (('START A', -268, -114), ('PICKUP', -268, -140), ('DELIVERY', -268, -190)):
                at = page.run('''[...$('suTools').children].find(b => b.textContent === arguments[0]).click();
                    $('suMap').scrollIntoView({ block: 'center' }); goTo([-268, -150], 500); drawMap();
                    const r = $('suMap').getBoundingClientRect();
                    return [r.left + sx(arguments[1]) * r.width / 900, r.top + sz(arguments[2]) * r.height / 900]''', tool, x, z)
                page.click(*at)
            page.run('''const f = [...document.querySelectorAll('#suGoal .stack')], by = t => f.find(e => e.textContent.startsWith(t)).lastChild;
                by('ITEMS').value = 2; fire(by('ITEMS'), 'input'); by('RADIUS').value = 12; fire(by('RADIUS'), 'input');
                by('WHO').value = 'A'; fire(by('WHO'), 'change');
                $('suTaskA').value = 'Deliver both items.'; fire($('suTaskA'), 'input');
                $('suCops').click(); $('suStep').click();''')
            text = wait('goal in words', lambda: 'deliver 2 items' in (t := page.js('return document.getElementById("suText").textContent')) and t, 5)
            assert page.run('return plan().step === true && plan().game_police === true')
            page.run("$('suStep').click()")
            made = page.run('return plan()')
            assert made['step'] is False and made['game_police'] is True and made['time_limit'] == 600, made
            assert abs(page.run('return $("suMap").getBoundingClientRect().top + scrollY') - before) < 1, 'a message moves the map'
            assert math.dist(made['teams'][0]['start'], (-268, -114)) < 3 and math.dist(made['win']['drop'], (-268, -190)) < 3, made
            assert made['tasks'] == ['Deliver both items.', ''] and made['win']['team'] == made['teams'][0]['name'], made
            if shots:
                page.run('$("suAll").click(); goTo([-268, -150], 1500); drawMap(); scrollTo(0, 0)')
                page.shot(os.path.join(shots, 'setup.png'))
            page.run('$("suTitle").value = "Movers 3v3"; $("suSave").click()')
            wait('saved', lambda: 'Saved as scenarios/saved/movers_3v3.json' in page.js('return document.getElementById("suSay").textContent'), 10)
            loaded = page.run('return plan()')
            page.do('WebDriver:Navigate', url=d.url)
            wait('scenario list', ready, 10)
            page.run("$('arSetup').click(); $('suScen').value = 'movers_3v3'; fire($('suScen'), 'change')")
            wait('own model after a reload', lambda: 'ONLINE' in (page.run("return $('arStateA3') && $('arStateA3').textContent") or ''), 5)
            again = page.run('return plan()')
            assert again == loaded, ('different after loading', again, loaded)
            for k in ('teams', 'win', 'tasks', 'time_limit', 'step', 'game_police'):
                assert again[k] == made[k], (k, again[k], made[k])
            cast = [sorted((a['id'], a['role'], a.get('task'), str(a.get('model'))) for a in p['agents']) for p in (made, again)]
            assert cast[0] == cast[1], cast
            assert not any(leaks(t) for t in page.js('return [document.documentElement.outerHTML, JSON.stringify(sessionStorage), '
                                                     '[...document.querySelectorAll("input,textarea")].map(e => e.value).join()]')), 'key on the page'
            page.run("$('suGo').click()")
            wait('match', lambda: d.state()['match']['phase'] == 'running', 60)
            assert page.js('return document.getElementById("suPage").hidden && !document.getElementById("arGame").parentElement.parentElement.hidden')
            wait('live view', lambda: d.state()['view']['live'], 20)
            page.run("$('arCrewA').children[1].click()")
            wait('camera on a character', lambda: d.state()['match']['camera'] == 'A2', 5)
            chips = page.js('return [...document.querySelectorAll("#arCrewA button, #arCrewB button")].map(b => b.title)')
            assert [c.split(' ·')[0] for c in chips] == ['Main character', 'Taxi driver', 'Delivery driver'] + ['Police'] * 3, chips
            time.sleep(4)
            if shots:
                page.shot(os.path.join(shots, 'match-3v3.png'))
            m, rows = played(d, 240)
            assert m['result'] == 'WINNER: TEAM A · MOVERS' and rows[-1]['winner'] == 'A', m
            assert sum(r['type'] == 'delivery' for r in rows) == 2, 'two items'
            assert next(r for r in rows if r['type'] == 'scenario_end')['reason'] == 'deliver'
            assert {'A1', 'A2', 'A3', 'B1', 'B2', 'B3'} <= {r.get('unit') for r in rows}
    finally:
        page.close()
    return '%s at %s; %s' % (m['result'], m['clock'], text)


def test_5v5():
    """five kinds of criminals against police, all of one team must be stopped; two bystanders"""
    setup = match_of(('main', 'criminal', 'gang', 'robber', 'runner'), ['police'] * 5, {'type': 'stop'}, [-268, -114], [-130, -110])
    setup['agents'] += [{'id': 'shop1', 'role': 'shopkeeper', 'team': 'civilian', 'spawn': 'SHOP 4'},
                        {'id': 'w1', 'role': 'witness', 'team': 'civilian', 'spawn': [-240, -114]}]
    with Dash('5v5', '--view', 'off') as d:
        for side in 'AB':
            d.connect(side, mock('play'))
            d.settled(side)
        d.ok('/api/match/start', {'setup': setup})
        m, rows = played(d, 270)
        end = next(r for r in rows if r['type'] == 'scenario_end')
        assert end['reason'] == 'stopped' and m['winner'] in 'AB' and m['winner'], (m, end)
        lost = {'A': 'B', 'B': 'A'}[m['winner']]
        out = {r['target'] for r in rows if r['type'] == 'arrest'} | {r['id'] for r in rows if r['type'] == 'death'}
        assert {lost + str(i) for i in range(1, 6)} <= out, (lost, out)
        assert not {'w1', 'shop1'} & {r['target'] for r in rows if r['type'] == 'arrest'}
    return '%s at %s, %d arrests' % (m['result'], m['clock'], sum(r['type'] == 'arrest' for r in rows))


def test_building(shots=None):
    """construction from the first click to the finished building: setup, plots on the map, panel, plot camera, entries, small map"""
    page = Firefox() if shutil.which('firefox-esr') or shutil.which('firefox') else None
    if not page:
        return 'NOT TESTED (no firefox)'
    chosen = lambda: page.run('return setup.construction.teams.every(t => t.plots.length)')            # noqa: E731
    try:
        with Dash('building') as d:
            for side in 'AB':
                d.connect(side, mock('play'))
                d.settled(side)
            page.do('WebDriver:Navigate', url=d.url)
            wait('scenario list', lambda: page.js('return document.getElementById("arPlan").textContent'), 10)
            page.run("$('arSetup').click(); $('suBuild').click()")
            wait('plots chosen by the server', chosen, 5)
            assert page.run('return [setup.win.type, setup.escape_point || null, $("suWorks").hidden, armed]') == ['build_first', None, False, 'plotsA']
            page.run("$('suBuild').click()")
            assert page.run('return [setup.win.type, setup.construction || null, $("suWorks").hidden]') == ['none', None, True]
            page.run('''$('suBuild').click();
                const set = (e, v, t) => { e.value = v; fire(e, t || 'change'); }, chips = () => [...$('suWorks').querySelectorAll('.chips button')];
                for (const t of 'AB') set($('suCount' + t), 2);
                for (const t of 'AB') ['delivery_driver', 'worker'].forEach((r, i) => set($('suMan' + t + (i + 1)).querySelector('select'), r));
                set($('suWorks_money'), 1500, 'input'); set($('suWorks_workers'), 2, 'input');
                for (const name of ['HOUSE', 'SHOP', 'WAREHOUSE', 'SMALL TOWER']) chips().find(b => b.textContent.startsWith(name + ' $')).click();''')
            wait('plots chosen by the server', chosen, 5)
            page.run("[...$('suWorks').querySelectorAll('.chips button')].find(b => b.textContent.startsWith('GARAGE')).click()")
            assert page.run('return [setup.construction.blueprints, bad]') == [['garage'], True], 'the last building can be taken away'
            for tool, number in (('PLOTS A', 1), ('PLOTS B', 2)):
                if not page.run('return plotsFor(arguments[0]).includes(arguments[1])', tool[-1], number):
                    at = page.run('''[...$('suTools').children].find(b => b.textContent === arguments[0]).click();
                        $('suMap').scrollIntoView({ block: 'center' }); const p = plotOf(arguments[1]); goTo([p.x, p.z], 500); drawMap();
                        const r = $('suMap').getBoundingClientRect(); return [r.left + sx(p.x) * r.width / 900, r.top + sz(p.z) * r.height / 900]''', tool, number)
                    page.click(*at)
                    assert page.run('return plotsFor(arguments[0]).includes(arguments[1])', tool[-1], number), (tool, page.run('return [setup.construction, said]'))
            page.run('''for (const [t, keep] of [['A', 1], ['B', 2]]) for (const id of [...plotsFor(t)]) if (id !== keep) togglePlot(t, id);
                for (const t of 'AB') { setup.teams[idx(t)].start = [99 + (t === 'A' ? -8 : 8), -219]; for (const a of men(t)) delete a.spawn; } drawPlaces(); changed();''')
            made = page.run('return plan()')
            assert made['construction'] == {'money': 1500, 'workers': 2, 'blueprints': ['garage'], 'teams': [
                {'team': made['teams'][0]['name'], 'plots': [1]}, {'team': made['teams'][1]['name'], 'plots': [2]}]} and made['traffic_safe'] is True, made
            wait('the message about the last building is gone', lambda: page.run('return !bad'), 5)
            if shots:
                page.run('goTo([0, 20], 700); drawMap(); scrollTo(0, 0)')
                page.shot(os.path.join(shots, 'setup-construction.png'))
            page.run('$("suTitle").value = "Garages"; $("suSave").click()')
            wait('saved', lambda: 'Saved as' in page.js('return document.getElementById("suSay").textContent'), 10)
            assert page.run('return plan().construction') == made['construction'], 'different after saving'
            page.run("$('suGo').click()")
            wait('match', lambda: d.state()['match']['phase'] == 'running', 60)
            wait('live view', lambda: d.state()['view']['live'], 20)
            wait('panel', lambda: page.run('return !$("arBuild").hidden && /PLOT 1 \\S GARAGE/.test($("arSiteA").textContent)'), 40)
            views = []
            for want in ('plot 1', 'plot 2'):
                page.js('document.querySelector("[data-cam=plot]").click()')
                wait('camera on ' + want, lambda: d.state()['match']['camera'] == want, 5)
                time.sleep(1.5)
                views.append(picture(d))
                assert page.js('return document.querySelector("[data-cam=plot]").textContent') == 'CAM: ' + want.upper()
            assert difference(*views) > 5, 'both plots look the same'
            wait('work on a plot', lambda: any(p['progress'] > 0.3 for s in d.state()['match']['building'].values() for p in s['plots']), 200)
            text = page.js('return document.getElementById("arBuild").innerText')
            assert re.search(r'PLOT [12] \S GARAGE \S \w+ \S \d+%', text) and 'PIECES DELIVERED' in text, text
            colours = page.run('''const c = $('arSmall'), p = c.getContext('2d').getImageData(0, 0, c.width, c.height).data, seen = {};
                for (let i = 0; i < p.length; i += 4) { const k = [p[i], p[i + 1], p[i + 2]].join(); seen[k] = (seen[k] || 0) + 1; } return seen''')
            assert colours.get('250,204,21', 0) > 20 and colours.get('107,107,107', 0) > 20, 'small map without yard or roads'
            assert colours.get('255,122,26', 0) > 20 or colours.get('47,125,255', 0) > 20, 'small map without progress'
            if shots:
                page.shot(os.path.join(shots, 'match-building.png'))
            m, rows = played(d, 200)
            assert m['winner'] and m['result'].startswith('WINNER'), m
            end = next(r for r in rows if r['type'] == 'scenario_end')
            assert end['reason'] == 'build_first', end
            entries = {r['kind'] for r in d.rows if r['type'] == 'agent'}
            assert {'BUY', 'DELIVER', 'BUILD'} <= entries, entries
            assert any('THE GARAGE IS FINISHED' in r['text'] for r in d.rows if r.get('kind') == 'BUILD')
            wait('finished on the page', lambda: 'FINISHED' in page.js('return document.getElementById("arBuild").innerText'), 5)
            stream = page.js('return document.getElementById("arLog").innerText')
            assert all(re.search(r'TEAM [AB] %s\n' % k, stream) for k in ('BUILD', 'BUY', 'DELIVER')), stream[-600:]
    finally:
        page.close()
    return '%s at %s; plots chosen on the map, panel, plot camera, small map' % (m['result'], m['clock'])


def test_save_construction():
    """SAVE CONSTRUCTION: a match is stopped in the middle of its buildings, the next one with its name goes on with them, also in its replay; START ANEW forgets
    them. On the page the setting is a tick box, off at first"""
    site = {'blueprints': ['garage'], 'money': 4000, 'workers': 2, 'save': True}
    setup = match_of(['worker', 'delivery_driver'], ['worker', 'delivery_driver'], {'type': 'build_first'}, None, None, title='Kept', construction=site, traffic_safe=True, time_limit=500)
    setup['teams'] = [{'name': t['name']} for t in setup['teams']]
    page = Firefox() if shutil.which('firefox-esr') or shutil.which('firefox') else None
    try:
        with Dash('save-construction', '--timescale', '3', '--view', 'off') as d:
            file = d.folder + '/saves/construction-kept.json'

            def check(**change):
                return d.ok('/api/setup/check', {'setup': dict(setup, **change)})

            def far():
                """{plot: progress}"""
                return {p['id']: p['progress'] for s in (d.state()['match'].get('building') or {}).values() for p in s['plots'] if p['blueprint']}

            def records(n):
                with open(d.folder + '/rec/match_%04d.jsonl' % n, encoding='utf-8') as f:
                    return [json.loads(l) for l in f]
            for side in 'AB':
                d.connect(side, mock('play'))
                d.settled(side)
            new, off = check(), check(construction=dict(site, save=False))
            assert new['setup']['construction']['save'] is True and not new['kept'] and 'save' not in off['setup']['construction'], (new, off)
            d.ok('/api/match/start', {'setup': setup})
            wait('a building that has begun', lambda: len(far()) == 2 and 0.2 < max(far().values()) < 1, 200)
            status, text = d.call('/api/setup/forget', {'setup': setup})
            assert status != 200 and 'running' in text and os.path.isfile(file), (status, text)
            d.ok('/api/match/stop', {})
            wait('stopped', lambda: d.state()['match']['phase'] == 'ended', 30)
            was = far()
            assert not any(r['type'] == 'construction_restored' for r in records(1)), 'the first match has nothing to go on with'
            note = check()
            assert note['kept'] and note['notes'][0].startswith('This match goes on with its saved buildings. TEAM A: ') and 'garage on plot' in note['notes'][0], note
            assert not check(title='Other')['kept'] and not check(construction=dict(site, save=False))['kept'], 'another match has these buildings'
            d.ok('/api/match/start', {'setup': setup})
            wait('the second match', lambda: d.state()['match']['phase'] == 'running' and len(far()) == 2, 60)
            now = far()
            assert all(was[p] - 0.03 <= now[p] <= was[p] + 0.15 for p in was), 'begins at %s, not at %s' % (now, was)        # also saved at the end: only the last moment may be missing
            m = wait('end of the match', lambda: (m := d.state()['match'])['phase'] == 'ended' and m, 200)
            rows = records(2)
            end = next(r for r in rows if r['type'] == 'scenario_end')
            assert m['result'].startswith('WINNER') and end['reason'] == 'build_first' and sum(r['type'] == 'construction_restored' for r in rows) == 1, (m, end)
            assert sum('goes on with garage on plot' in r.get('text', '') for r in d.rows) >= 1, [r for r in d.rows if r.get('kind') == 'BUILD'][:4]
            assert 'finished' in check()['notes'][0], check()['notes']
            again = d.folder + '/again.jsonl'
            r = subprocess.run([GAME, '--headless', '--fast', '--size', '320x180', '--cns-replay', d.folder + '/rec/match_0002.jsonl', '--cns-log', again, '--save-inputs', os.devnull],
                               env=dict(os.environ, BRO_SAVE_DIR=d.folder + '/tmp'), capture_output=True, text=True, timeout=200)
            same = re.search(r'replay: (\d+) of (\d+) states', r.stderr)
            assert r.returncode == 0 and same and same.group(1) == same.group(2), (r.returncode, r.stderr[-400:])
            with open(again, encoding='utf-8') as f:
                assert next(e for e in map(json.loads, f) if e['type'] == 'scenario_end') == end, 'the replay ends in another way'
            with open(file, encoding='utf-8') as f:
                whole = f.read()
            with open(file, 'w', encoding='utf-8') as f:
                f.write(whole[:len(whole) // 2])
            assert 'cannot be read' in check()['notes'][0], check()['notes']
            with open(file, 'w', encoding='utf-8') as f:
                f.write(whole)
            if page:
                page.do('WebDriver:Navigate', url=d.url)
                wait('scenario list', lambda: page.js('return document.getElementById("arPlan").textContent'), 10, lambda: page.js('return [location.href.split("?")[0], document.readyState, document.body.innerText.slice(0, 700)]'))
                page.run("$('arSetup').click(); $('suBuild').click()")
                assert page.run("return [$('suWorks_save').checked, plan().construction.save || null, $('suAnew').hidden]") == [False, None, True], 'on without being asked'
                page.run("$('suWorks_save').click()")
                assert page.run("return [$('suWorks_save').checked, plan().construction.save, $('suAnew').hidden]") == [True, True, True]
                page.run("$('suTitle').value = 'Kept'; $('suSave').click()")                      # a match gets its name when it is saved
                wait('saved', lambda: 'Saved as' in page.js('return document.getElementById("suSay").textContent'), 10)
                assert page.run("return [$('suWorks_save').checked, plan().construction.save, plan().name]") == [True, True, 'kept'], 'the setting is lost by saving'
                wait('START ANEW', lambda: page.run("return !$('suAnew').hidden && said.includes('This match goes on with its saved buildings.')"), 10, lambda: page.run("return [kept, said, bad, setup.name, setup.construction, $('suAnew').hidden]"))
                page.run("$('suAnew').click()")
                wait('forgotten', lambda: not os.path.exists(file) and page.run("return $('suAnew').hidden"), 10)
                page.run("$('suWorks_save').click()")
                assert page.run("return plan().construction.save || null") is None
            else:
                d.ok('/api/setup/forget', {'setup': setup})
            assert not os.path.exists(file) and not check()['kept'], 'START ANEW has left the file'
    finally:
        if page:
            page.close()
    return 'stopped at %s, went on at %s, %s; replay: %s of %s states equal%s' % (*(' and '.join('%.0f%%' % (100 * v) for v in row.values()) for row in (was, now)), m['result'], *same.groups(), '' if page else '; page NOT TESTED (no firefox)')


def test_1v8():
    """one runner against a mixed team of eight; survive 25 s; B8 has a model of its own that only waits.
    The runner waits, too: on the road they could be run over."""
    setup = match_of(['runner'], ['police'] * 5 + ['gang', 'worker', 'tourist'], {'type': 'survive', 'time': 25, 'team': 'team_a'}, 'PINEFORD',
                     'WESTHAVEN', sides=['LONE WOLF', ''], tasks=['Stay free.', ''])
    setup['agents'][8]['model'] = {'provider': 'custom', 'base_url': mock('valid'), 'model': 'mock'}
    with Dash('1v8', '--view', 'off') as d:
        for side in 'AB':
            d.connect(side, mock('valid' if side == 'A' else 'play'))
            d.settled(side)
        d.connect('B', mock('valid'), 'custom', KEYS['own'], 'B8')
        wait('own model', lambda: d.state()['teams']['B']['own']['B8']['phase'] == 'online', 10)
        d.ok('/api/match/start', {'setup': setup})
        m, rows = played(d, 150)
        assert m['result'] == 'WINNER: TEAM A · LONE WOLF', m
        assert next(r for r in rows if r['type'] == 'scenario_end')['reason'] == 'survive'
        does = {}
        for r in rows:
            if r['type'] == 'agent' and r['kind'] == 'ACT':
                does.setdefault(r['unit'], set()).add(r['text'].split()[0].split('(')[0])
        assert does['B8'] == {'wait'} and does['B7'] != {'wait'}, does
        assert not any(r['type'] == 'arrest' and r['target'] != 'A1' for r in rows)
    return '%s at %s; 9 characters, B8 played by its own model' % (m['result'], m['clock'])


def seen(unit, side, role, pos, t, **more):
    """an observation as the game sends it"""
    return dict({'id': unit, 'team': side, 'role': role, 'pos': [pos[0], 0, pos[1]], 'health': 100, 'ammo': 12, 'robbing': False, 'rob_progress': 0,
                 'arrested': False, 'escaped': False, 'dead': False, 'wanted': False, 'cash': 0, 'time': t, 'target': [0, 0], 'escape': [-316, 183],
                 'shop': [-316, -180], 'shop_dist': 80, 'in_vehicle': False, 'vehicle': -1, 'intent': 'none', 'intent_target': '', 'ended': '',
                 'blocked': 0, 'match': {'win': 'escape', 'can_win': True, 'scores': [0, 0]}, 'others': [], 'vehicles': [], 'says': [],
                 'backups': []}, **more)


def test_team_mind():
    """what a team remembers, what its units do without orders, what the model is told; no game and no model"""
    info = setups.read(json.loads(open(OLD_MATCH, encoding='utf-8').readline())['scenario'])
    crew, law = brain.Team(info, 'A', 'CREW', 'win'), brain.Team(info, 'B', 'POLICE', 'win')
    crew.task = info['tasks'][0]
    a1, a2 = (brain.Pilot(crew, u, 'criminal', i) for i, u in enumerate(('A1', 'A2')))
    b1, b2 = (brain.Pilot(law, u, 'police', i) for i, u in enumerate(('B1', 'B2')))

    def tell(team, pilot, obs):
        team.look(obs)
        return pilot.step(obs)
    # a robbery: done once, remembered by all, then the next phase
    assert tell(crew, a1, seen('A1', 0, 'criminal', (-268, -114), 1))['action'] == 'go_to' and a1.order['action'] == 'rob'
    assert tell(crew, a2, seen('A2', 0, 'criminal', (-316, -176), 1, shop_dist=4)) == {'action': 'rob'}
    assert 'PHASE: rob a shop (0 of 1 done)' in crew.prompt(['A1', 'A2'], [])
    # places come with coordinates: from a distance alone, a real model made up a point 6 km away
    assert re.search(r'escape point -316,183, \d+ m, nearest shop with money -316,-180, \d+ m', crew.prompt(['A1', 'A2'], [])), crew.prompt(['A1', 'A2'], [])
    a2.give({'action': 'rob'})
    act = tell(crew, a2, seen('A2', 0, 'criminal', (-316, -176), 6, shop_dist=300, cash=346, wanted=True))
    assert a2.order == {'action': 'escape'} and act['action'] == 'go_to' and (act['x'], act['z']) == (-316, 183), (a2.order, act)
    text = crew.prompt(['A1', 'A2'], [])
    assert 'robbery done -> escape now to -316,183' in text and 'Shops already robbed (empty for 5 minutes): -316,-180 by A2' in text and 'rob: got $346' in text, text
    assert tell(crew, a1, seen('A1', 0, 'criminal', (-268, -120), 6.5))['x'] == -316 and a1.order == {'action': 'escape'}, a1.order
    # one shop asked for: one unit robs it, who is nearest; the others watch near it and are not wanted; all escape together
    gang = brain.Team(info, 'A', 'CREW', 'win')
    gang.task = 'Rob the shop, then escape.'
    four = [brain.Pilot(gang, 'A%d' % i, 'criminal', i) for i in range(1, 5)]
    for p, d in zip(four, (90, 60, 120, 75)):
        gang.look(dict(seen(p.id, 0, 'criminal', (-316, -180 + d), 1, shop_dist=d)))
        p.obs = seen(p.id, 0, 'criminal', (-316, -180 + d), 1, shop_dist=d)
    for p in four:
        tell(gang, p, dict(p.obs, time=2))
    assert [p.order['action'] for p in four] == ['go_to', 'rob', 'go_to', 'go_to'] and four[0].order['x'] == -316, [p.order for p in four]
    a4 = lambda d, t: tell(gang, four[3], seen('A4', 0, 'criminal', (-316, -180 + d), t, shop_dist=d))      # noqa: E731
    a4(50, 3)                                           # a little nearer: no change of plan
    assert four[3].order['action'] == 'go_to' and brain.flat((four[3].order['x'], four[3].order['z']), (-316, -180)) < 36, four[3].order
    a4(8, 4)                                            # it stands at the shop
    tell(gang, four[1], dict(four[1].obs, time=4))
    assert four[3].order['action'] == 'rob' and four[1].order['action'] == 'go_to', (four[3].order, four[1].order)
    four[1].give({'action': 'rob'})                     # but the model decides
    a4(8, 4.5)
    assert four[3].order['action'] == 'go_to', four[3].order
    four[1].out = 'arrested'
    a4(8, 5)
    assert four[3].order['action'] == 'rob', 'nobody took over'
    gang.task = 'Rob two shops, then escape.'
    for p in four:
        tell(gang, p, dict(p.obs, time=6))
    assert sorted(p.order['action'] for p in four if not p.out) == ['go_to', 'rob', 'rob']
    # two suspects at nearly the same distance: an officer goes for one of them
    hunt = brain.Pilot(brain.Team(info, 'B', 'POLICE', 'win'), 'B1', 'police')
    chased = set()
    for t in range(1, 9):
        two = [{'id': i, 'team': 0, 'role': 'criminal', 'wanted': True, 'pos': [x, 0], 'state': 'active', 'vehicle': -1} for i, x in (('A1', -30), ('A2', 31))]
        tell(hunt.team, hunt, seen('B1', 1, 'police', (3 * (-1) ** t, 0), t, others=two))
        chased.add(hunt.order['target'])
    assert len(chased) == 1, chased
    # a second command to get in, sent before the unit saw that it sits in the car, is no error; another car is one
    a2.sent = {'action': 'enter_vehicle', 'id': 7}
    assert a2.refused(a2.sent, 'already in vehicle') == '' and a2.sent is None
    a2.obs.update(in_vehicle=True, vehicle=7)
    a2.team.cars[9] = dict(id=9, name='', model='sedan', pos=[5, 0], driver='', occupancy=0, speed=0, damage=0, t=0)
    a2.give({'action': 'enter_vehicle', 'id': 9})
    assert 'already in vehicle -> use drive_to' in a2.refused({'action': 'enter_vehicle', 'id': 9}, 'already in vehicle')
    a2.obs.update(in_vehicle=False, vehicle=-1)
    # an error says what to do instead
    a2.give({'action': 'rob'})
    assert a2.refused({'action': 'rob'}, 'shop recently robbed').endswith('-> the robbery is done: escape')
    # orders last: nothing is sent twice, the unit is not idle, and only the last five actions are told
    a1.give({'action': 'go_to', 'x': 50, 'z': 60})
    assert tell(crew, a1, seen('A1', 0, 'criminal', (0, 0), 7)) == {'action': 'go_to', 'x': 50, 'z': 60, 'speed': 10}
    assert tell(crew, a1, seen('A1', 0, 'criminal', (5, 5), 7.5, intent='go', target=[50, 60])) is None and a1.state().startswith('doing go_to(50,60)')
    tell(crew, a1, seen('A1', 0, 'criminal', (5, 5), 12, intent='go', target=[50, 60], blocked=4))
    assert 'BLOCKED for 4 s' in a1.state()
    tell(crew, a1, seen('A1', 0, 'criminal', (49, 58), 20, ended='arrived'))
    assert a1.by != 'model' and a1.state() == 'no order, by itself: escape', a1.state()
    assert brain.Pilot(crew, 'A9', 'criminal').state() == 'not here yet'
    for i in range(8):
        a1.note('note%d' % i)
    assert 'note3' in a1.line() and 'note2' not in a1.line()
    # police: a suspect in sight is chased without an order, in reach arrested, and what one sees all know
    robber = {'id': 'A2', 'team': 0, 'role': 'criminal', 'wanted': True, 'pos': [-300, -100], 'state': 'active', 'vehicle': -1}
    law.look(seen('B2', 1, 'police', (-280, -100), 7))
    b1.give({'action': 'go_to', 'x': 0, 'z': 0})
    act = tell(law, b1, seen('B1', 1, 'police', (-280, -100), 7, others=[robber]))
    assert act['action'] == 'chase' and act['target'] == 'A2' and b1.by == 'auto', act
    assert tell(law, b1, seen('B1', 1, 'police', (-298, -100), 9, others=[robber])) == {'action': 'arrest', 'target': 'A2'}
    act = tell(law, b2, seen('B2', 1, 'police', (-130, -110), 9))
    assert act['action'] == 'chase' and 'chase and arrest A2 now' in law.prompt(['B1', 'B2'], []), act
    assert law.look(seen('B2', 1, 'police', (-130, -110), 10, others=[dict(robber, pos=[-310, -100])])) == [], 'the same news again'
    # nobody known: the units share out the places to search
    lost = brain.Team(dict(info, win={'type': 'stop'}), 'B', 'POLICE', 'win')
    lost.places = [[0, 0], [300, 0], [600, 0]]
    pair = [brain.Pilot(lost, u, 'police', i) for i, u in enumerate(('B1', 'B2'))]
    for i, p in enumerate(pair):
        tell(lost, p, seen(p.id, 1, 'police', (100 + i, 0), 1, match={'win': 'stop', 'can_win': True, 'scores': [0, 0]}))
    assert [p.order['x'] for p in pair] == [0, 300] and 'Not searched lately: 0,0 | 300,0 | 600,0' in lost.prompt(['B1', 'B2'], [])
    tell(lost, pair[0], seen('B1', 1, 'police', (10, 0), 20, match={'win': 'stop', 'can_win': True, 'scores': [0, 0]}))
    assert pair[0].order['x'] == 600, pair[0].order
    # the prompt is short, and has a limit
    usual = len(crew.prompt(['A1', 'A2'], ['B1 in view']))
    assert usual < 2600, usual
    crowd = brain.Team(info, 'B', 'X', 'w' * 900)
    crowd.task = 't' * 2000
    for i in range(1, 16):
        p = brain.Pilot(crowd, 'B%d' % i, 'police', i)
        tell(crowd, p, seen(p.id, 1, 'police', (i, i), 1))
        for _ in range(5):
            p.note('x' * 200)
    assert len(crowd.prompt(list(crowd.pilots), ['n' * 300] * 12)) <= brain.PROMPT_MAX
    # answers in every form that models give
    for text, want in (('{"plan":"go","orders":{"A1":{"action":"rob"},"A2":{"action":"go_to","pos":[1,2]}}}', {'A1': {'action': 'rob'}, 'A2': {'action': 'go_to', 'x': 1, 'z': 2}}),
                       ('<think>{no}</think>```json\n{"orders":[{"unit":"A1","action":"chase","target":"B1"}]}\n```', {'A1': {'action': 'chase', 'target': 'B1'}}),
                       ('{"thinking":"","action":{"action":"wait"}}', {'A1': {'action': 'wait'}, 'A2': {'action': 'wait'}}),
                       ('{"plan":"all go on","orders":{}}', {}), ('I would rob it.', None), ('{"plan":"x","orders":{"A1":{"action":"dance"}}}', None)):
        assert brain.parse_orders(text, ['A1', 'A2'])[1] == want, text
    return 'prompt for two units: %d characters; never more than %d' % (usual, brain.PROMPT_MAX)


# ---- what went wrong in the matches 0008 (free roam) and 0009 (city builders) of the owner, one test for each finding

def walk(mind, pilot, pos, t, steps, speed=5, **more):
    """a game of one unit: it goes where it is told, two observations a second. Returns (position, time, [commands])"""
    sent, to, done = [], None, ''
    for _ in range(steps):
        t += 0.5
        obs = seen(pilot.id, mind.side == 'B', pilot.role, pos, t, match={'win': mind.win, 'can_win': False, 'crimes': mind.crimes, 'scores': [0, 0]},
                   ended=done, intent='go' if to else 'none', target=to or [0, 0], **more)
        mind.look(obs)
        act, done = pilot.step(obs), ''
        if act:
            sent.append(act)
            to = [act['x'], act['z']] if 'x' in act else [mind.seen[act['target']]['pos'][0], mind.seen[act['target']]['pos'][-1]] if act.get('target') in mind.seen else None
        if to:
            far = math.dist(pos, to)
            pos = tuple(to) if far <= speed * 2 else tuple(p + (q - p) * speed * 2 / far for p, q in zip(pos, to))
            if far <= speed * 2:
                to, done = None, 'arrived'
    return pos, t, sent


def test_standing_orders():
    """item 1: follow and chase last until there is another order, and the autopilot goes on with the task instead of walking back to a fixed point"""
    info = setups.read(dict(match_of(['observer'], ['observer'], {'type': 'none'}, [20, 20], [24, 20]), tasks=['Look around.', 'Find the other agent and follow them.']))
    minds = {s: brain.Team(info, s, 'AGENT', 'none') for s in 'AB'}
    for m, task in zip(minds.values(), info['tasks']):
        m.task, m.sights = task, dict(setups.SIGHTS)
    a1, b1 = brain.Pilot(minds['A'], 'A1', 'observer'), brain.Pilot(minds['B'], 'B1', 'observer')
    other = lambda x: [{'id': 'A1', 'team': 0, 'role': 'observer', 'wanted': False, 'pos': [x, 0], 'state': 'active', 'vehicle': -1}]        # noqa: E731
    # A1 explores: new places one after the other, never back to the start and never the same point again and again
    pos, t, sent = walk(minds['A'], a1, (20, 20), 0, 1200)
    goals = [(round(s['x']), round(s['z'])) for s in sent if s['action'] == 'go_to']
    assert len(goals) >= 8 and len(set(goals)) >= 0.8 * len(goals), goals
    assert len(minds['A'].visited) >= 8, minds['A'].visited
    # an order of the model, and when it is done the next new place from there: not the point from before (it was (-176,-41) in match 0008)
    before = goals[-1]
    a1.give({'action': 'go_to', 'x': 600, 'z': 600})
    pos, t, sent = walk(minds['A'], a1, pos, t, 1200)
    first = next(i for i, s in enumerate(sent) if (s.get('x'), s.get('z')) == (600, 600))
    after = [(round(s['x']), round(s['z'])) for s in sent[first + 1:] if 'x' in s]
    assert after and before not in after[:1] and (20, 20) not in after, (before, after)
    # B1 was told to follow: it keeps at it through everything that is done in between, without a new order
    pos, t, sent = walk(minds['B'], b1, (24, 20), 0, 4, others=other(60))
    assert sent[0] == {'action': 'follow', 'target': 'A1', 'speed': brain.FOLLOW_V} and b1.by != 'model', ('the task alone is enough', sent)
    minds['B'].task = 'Look around.'
    b1.give({'action': 'follow', 'target': 'A1'})
    for act in ({'action': 'say', 'text': 'I am behind you.'}, {'action': 'wait'}, {'action': 'hide'}, {'action': 'exit_vehicle'}):
        b1.give(act)
        pos, t, sent = walk(minds['B'], b1, pos, t, 90, others=other(60))
        assert b1.order == {'action': 'follow', 'target': 'A1'} and b1.by == 'model', (act, b1.order, b1.by, sent)
        assert not any('x' in s for s in sent), sent
    # they drive away: it takes a car too, gets out again when they walk, and does not sit in a jam
    by = lambda x, car: [dict(other(x)[0], vehicle=car)]                    # noqa: E731
    near = dict(vehicles=[van(5, '', (6, 0), model='minivan')])
    tell_ = lambda at_, t, **more: (minds['B'].look(o := seen('B1', 1, 'observer', at_, t, match={'win': 'none', 'can_win': False, 'crimes': False, 'scores': [0, 0]}, **more)), b1.step(o))[1]   # noqa: E731
    assert tell_((0, 0), t + 1, others=by(6, 3), **near) == {'action': 'enter_vehicle', 'id': 5}, 'at once, not when they are far away'
    inside = dict(in_vehicle=True, vehicle=5, vehicle_speed=9)
    assert tell_((10, 0), t + 2, others=by(100, 3), **inside) == {'action': 'follow', 'target': 'A1'}
    out = [tell_((60, 0), t + 4 + i, others=other(100), **inside) for i in range(5)]
    assert {'action': 'exit_vehicle'} not in out[:3] and {'action': 'exit_vehicle'} in out[3:], ('they are on foot, and do not only change the car', out)
    b1.sent, b1.moved = None, None
    slow = dict(inside, vehicle_speed=1)
    jam = [tell_((60, 0), t + 10 + i, others=by(200, 3), **slow) for i in range(30)]
    assert {'action': 'exit_vehicle'} not in jam[:20] and {'action': 'exit_vehicle'} in jam[20:], ('turning round takes some seconds, a jam lasts', jam)
    pos, t = (60, 0), t + 41
    b1.events.clear()
    b1.give({'action': 'go_to', 'x': 300, 'z': 0})          # another way to go: that is the end of following
    assert b1.standing is None
    pos, t, sent = walk(minds['B'], b1, pos, t, 200)
    assert b1.order['action'] != 'follow', b1.order
    b1.give({'action': 'chase', 'target': 'A1'})
    gone = [dict(other(60)[0], state='escaped')]
    pos, t, sent = walk(minds['B'], b1, pos, t, 30, others=gone)
    assert b1.standing is None and b1.order['action'] != 'chase', 'nobody is left to chase'
    return '%d places explored without a model, none twice in a row; follow outlasts say, wait, hide and leaving a car' % len(minds['A'].visited)


def test_replies():
    """item 2: names of teams and roles instead of ids, and the same name twice; the JSON mode of each kind of provider"""
    info = setups.read(setups.load_all()['city_builders']['setup'])
    mind = brain.Team(info, 'A', 'NORTH WORKS', '')
    for i, a in enumerate(setups.members(info, 'A')):
        p = brain.Pilot(mind, a['id'], a['role'], i)
        p.obs = seen(a['id'], 0, a['role'], (0, 0), 1)
    units = ['A1', 'A2', 'A3']                              # worker, delivery driver, worker
    read = lambda text: brain.parse_orders(text, units, mind.names(units))                             # noqa: E731
    follow, wait_ = {'action': 'follow', 'target': 'B1'}, {'action': 'wait'}
    # as in match 0008 at 1 s and match 0009 at 14 s
    for word in ('AGENT', 'NORTH WORKS', 'north_works', 'Team A', 'A', 'all', 'team'):
        _, orders, wrong, _ = brain.parse_orders('{"plan":"p","orders":{"%s":{"action":"follow","target":"B1"}}}' % word, units, dict(mind.names(units), agent=units))
        assert orders == dict.fromkeys(units, follow) and not wrong, (word, orders, wrong)
    _, orders, wrong, jobs = read('{"plan":"p","orders":{"A1":{"action":"deliver","plot":1},"A2":{"action":"wait"},"team_hire":{"action":"hire_worker","plot":1}}}')
    assert not wrong and [o['action'] for row in jobs.values() for o in row] == ['hire_worker'] and orders['A1']['action'] == 'deliver', (orders, wrong, jobs)
    assert read('{"orders":{"delivery driver":{"action":"wait"}}}')[1] == {'A2': wait_} and read('{"orders":{"Worker 2":{"action":"wait"}}}')[1] == {'A3': wait_}
    assert read('{"orders":{"workers":{"action":"assign_worker","plot":1}}}')[1].keys() == {'A1', 'A3'}
    # the same name twice: Python would take the last one and say nothing. Match 0009 at 59 s had "van2" with two orders
    two = '{"orders":{"%s":{"action":"drive_to","x":1,"z":2},"%s":{"action":"exit_vehicle"},"A3":{"action":"wait"}}}'
    _, orders, wrong, _ = read(two % ('A2', 'A2'))
    assert orders == {'A3': wait_} and len(wrong) == 1 and 'A2 is there 2 times with different orders' in wrong[0] and 'one order for each unit' in wrong[0], (orders, wrong)
    assert read('{"orders":{"A2":{"action":"wait"},"a2":{"action":"wait"}}}')[1:3] == ({'A2': wait_}, []), 'twice the same is no question'
    _, orders, _, jobs = read('{"orders":{"A2":{"action":"wait"},"A2":{"action":"say","text":"hi"}}}')
    assert orders == {'A2': wait_} and jobs == {'A2': [{'action': 'say', 'text': 'hi'}]}, 'words go beside an order'
    _, orders, _, _ = read('{"orders":{"worker":{"action":"assign_worker","plot":1},"worker":{"action":"assign_worker","plot":3}}}')
    assert (orders['A1']['plot'], orders['A3']['plot']) == (1, 3), 'two orders for two workers'
    _, orders, wrong, _ = read('{"orders":{"B7":{"action":"wait"}}}')
    assert orders is None and 'use the ids A1, A2, A3' in wrong[0], wrong
    # the list form of a schema
    assert read('{"plan":"p","orders":[{"unit":"A1","action":"go_to","params":[{"name":"x","value":"12"},{"name":"z","value":"-40"}]}]}')[1] == {'A1': {'action': 'go_to', 'x': 12, 'z': -40}}

    # JSON mode: asked for, left out where it is refused, and then never asked for again
    asked, refuse = [], set()

    class Api(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            asked.append(body)
            mode = 'response_format' in body or 'format' in body.get('output_config', {}) or 'responseMimeType' in body.get('generationConfig', {})
            status, out = 200, {'choices': [{'message': {'content': '{"orders":{}}'}}], 'candidates': [{'content': {'parts': [{'text': '{"orders":{}}'}]}}],
                                'content': [{'type': 'text', 'text': '{"orders":[]}'}], 'stop_reason': 'end_turn'}
            if 'mode' in refuse and mode:
                status, out = 400, {'error': {'message': "'response_format.type' must be 'json_schema' or 'text'"}}
            elif 'groq' in refuse:
                status, out = 400, {'error': {'message': "Failed to generate JSON. Please adjust your prompt. See 'failed_generation' for more details.", 'code': 'json_validate_failed',
                                              'failed_generation': '{"orders":{"A1":{"action":"wait"},}}'}}
            elif 'stop' in refuse:
                out['stop_reason'] = 'schema_enforcement_failed'
            text = json.dumps(out).encode()
            self.send_response(status)
            self.send_header('Content-Length', str(len(text)))
            self.end_headers()
            self.wfile.write(text)

        def log_message(self, *a):
            pass
    spec = importlib.util.spec_from_file_location('llm_agent_copy', os.path.join(ROOT, 'agents', 'llm_agent.py'))      # test_calls changes the other one while it runs
    llm = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(llm)
    with http.server.ThreadingHTTPServer(('127.0.0.1', 0), Api) as srv:
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        url, prompt = 'http://127.0.0.1:%d' % srv.server_address[1], brain.RULES
        for call, sign in ((llm.call_openai_compatible, lambda b: b.get('response_format') == {'type': 'json_object'}),
                           (llm.call_gemini, lambda b: b['generationConfig'].get('responseMimeType') == 'application/json'),
                           (llm.call_anthropic, lambda b: b['output_config'].get('format', {}).get('type') == 'json_schema' and b['output_config']['effort'] == 'low')):
            refuse.clear(), asked.clear()
            call(prompt, url, 'm', 'k', seen={}, json_mode=True)
            assert len(asked) == 1 and sign(asked[0]), (call.__name__, asked)
            asked.clear()
            call(prompt, url, 'm', 'k', seen={})
            assert not sign(asked[0]), 'not asked for'
            refuse.add('mode'), asked.clear()
            known = {}
            for calls in (2, 3):
                assert '"orders"' in call(prompt, url, 'm', 'k', seen=known, json_mode=True) and len(asked) == calls, (call.__name__, len(asked))
                assert not sign(asked[-1]), call.__name__
        assert asked[-1]['output_config'] == {'effort': 'low'} and 'is a list' not in asked[-1]['messages'][0]['content'], 'the other fields stay, the text about the list goes'
        refuse.clear(), refuse.add('groq')
        text = llm.call_openai_compatible(prompt, url, 'm', 'k', json_mode=True)
        assert read(text)[1] == {'A1': wait_}, 'what the model wrote is used when it can be repaired'
        refuse.clear(), refuse.add('stop')
        assert llm.call_anthropic(prompt, url, 'm', 'k', json_mode=True) == '', 'an answer that broke off is none'
        srv.shutdown()
    return 'side, role and vehicle names; duplicates repaired or refused; JSON mode of OpenAI, Gemini and Anthropic, and without it'


def around(area, street, *places):
    return {'area': area, 'street': street, 'places': [{'name': n, 'kind': k, 'pos': [x, z], 'dist': d} for n, k, x, z, d in places]}


def test_places():
    """item 3: the model reads where its units are, by name, and what is new; nobody says the same again and again"""
    info = setups.read(setups.load_all()['free_roam']['setup'])
    mind = brain.Team(info, 'A', 'AGENT', 'Nobody wins this match.')
    mind.task, mind.sights = info['tasks'][0], {'CITY HOSPITAL': setups.SIGHTS['CITY HOSPITAL']}
    a1 = brain.Pilot(mind, 'A1', 'observer')
    here = around('EASTPORT, Marina Esplanade', 'crossing', ('SHOP 4', 'shop', 20, 24, 4), ('PLOT 7', 'plot', 90, 20, 70), ('EASTPORT FERRY', 'station', 20, 130, 110))
    here['match'] = {'win': 'none', 'can_win': False, 'crimes': False, 'scores': [0, 0]}
    mind.look(seen('A1', 0, 'observer', (20, 20), 1, **here))
    a1.step(seen('A1', 0, 'observer', (20, 20), 1, **here))
    text = mind.prompt(['A1'], [])
    assert 'A1 is in EASTPORT, Marina Esplanade, crossing, near SHOP 4 4 m, PLOT 7 70 m, EASTPORT FERRY 110 m' in text, text
    assert 'Not seen yet: ' in text and 'EASTPORT FERRY' in mind.sights and 'SHOP 4' in mind.visited, text
    assert re.search(r'PHASE: explore, \d+ places? seen', text), text
    # match 0008: the same line up to nine times
    say = lambda what: a1.give({'action': 'say', 'text': what})                                        # noqa: E731
    assert say('I see SHOP 4 at the crossing, all is quiet.') == ''
    assert 'your team has just said the same' in say('I see SHOP 4 at the crossing, all is quiet.')
    assert say('All is quiet at the crossing, I see SHOP 4!') != '', 'the same words in another order'
    assert say('I see PLOT 7 at the crossing, all is quiet.') == '', 'another place is news'
    assert [a['text'][:12] for a in a1.asked] == ['I see SHOP 4', 'I see PLOT 7'], a1.asked
    assert 'Said already, do not repeat: ' in mind.prompt(['A1'], [])
    mind.now += brain.SAID_S + 1
    assert say('I see SHOP 4 at the crossing, all is quiet.') == '', 'later it may be said again'
    # what the game sends, checked against the schema by test_contract.py
    build = brain.Team(setups.read(setups.load_all()['robbery']['setup']), 'A', 'CREW', '')
    p = brain.Pilot(build, 'A1', 'criminal')
    p.step(seen('A1', 0, 'criminal', (20, 20), 1, **here))
    build.task = 'Rob the shop, then escape.'
    assert 'AROUND THEM' not in build.prompt(['A1'], []), 'a robbery needs no guide'
    return 'area, street, places and what is new are in the prompt; a repeated line is left out for %d s' % brain.SAID_S


def test_no_crimes():
    """item 4: without crimes the planner is not offered a robbery, an order for one is not carried out, and no autopilot commits one"""
    for win, on in (('none', False), ('reach', False), ('race', False), ('deliver', False), ('build_first', False), ('most_built', False),
                    ('escape', True), ('cash', True), ('most_cash', True), ('stop', True), ('survive', True)):
        assert setups.WIN_RULES[win]['crimes'] is on, win
    raw = setups.load_all()['city_builders']['setup']
    info = setups.read({k: v for k, v in raw.items() if k != 'crimes'})
    assert info['crimes'] is False and setups.read(dict(raw, crimes=True))['crimes'] is True
    rich = match_of(['criminal'], ['criminal'], {'type': 'most_cash'}, [-268, -114], [-130, -110], crimes=False)
    assert setups.read(rich)['crimes'] is True, 'without robberies nobody could have money'
    note = [n for n in setups.notes(setups.read(dict(raw, tasks=['Rob the shops for money.', 'Build.']))) if 'crimes are off' in n]
    assert len(note) == 1 and 'TEAM A' in note[0] and 'CRIMES ALLOWED' in note[0], note
    shop = dict(shop_dist=4, shop=[2, 2])
    sent = []
    for role in setups.ROLES:
        for task in ('Build as much as you can.', 'Earn money: rob three shops!'):
            for win in ('none', 'most_built', 'race'):
                setup = match_of([role], ['police'], {'type': win, **({'points': [[900, 900]]} if win == 'race' else {})}, [0, 0], [50, 0], tasks=[task, ''])
                mind = brain.Team(setups.read(setup), 'A', 'X', '')
                mind.task = task
                p = brain.Pilot(mind, 'A1', role)
                assert not mind.crimes and mind.phase()[0] != 'rob', (role, win, mind.phase())
                foe = [{'id': 'B1', 'team': 1, 'role': 'police', 'wanted': False, 'pos': [5, 0], 'state': 'active', 'vehicle': -1}]
                car = [{'id': 9, 'name': '', 'model': 'sedan', 'pos': [3, 0], 'speed': 0, 'driver': 'npc', 'occupancy': 1, 'damage': 0, 'seats': 4}]
                sent += [a['action'] for a in walk(mind, p, (0, 0), 0, 60, others=foe, vehicles=car, wanted=True, **shop)[2]]
                head = mind.prompt(['A1'], []).split('Your team:')[0]
                assert 'rob (' not in head and 'attack {' not in head and 'There are no crimes in this match' in head, head
                if setups.kind(role) != 'law':
                    for act in ({'action': 'rob'}, {'action': 'attack', 'target': 'B1'}, {'action': 'fire', 'target': 'B1'}):
                        assert 'no crimes in this match' in p.give(act) and (p.order or {}).get('action') != act['action'], (role, act)
    assert sent and not set(sent) & {'rob', 'attack', 'fire', 'enter_vehicle'}, collections.Counter(sent)
    assert 'rob (' in brain.rules() and 'no crimes' not in brain.rules()
    return '%d roles, 3 goals, 2 tasks: %d commands of the autopilot, no crime' % (len(setups.ROLES), len(sent))


class Provider(http.server.BaseHTTPRequestHandler):
    """one of two providers; notes who called it, and refuses with its own name when told to"""
    calls, full = [], set()

    def do_POST(self):
        prompt = json.loads(self.rfile.read(int(self.headers['Content-Length'])))['messages'][-1]['content']
        port, key = self.server.server_port, (self.headers.get('Authorization') or '').removeprefix('Bearer ')
        side = (re.findall(r'^(A|B)1 ', prompt.split('\nYOUR UNITS\n')[1], re.M) or [''])[0] if '\nYOUR UNITS\n' in prompt else ''
        Provider.calls.append((port, key, side))
        full = port in Provider.full and side
        data = json.dumps({'error': {'message': 'Quota exceeded at the server %d. Please retry in 2s.' % port}} if full else
                          {'choices': [{'message': {'content': '{"plan":"go on","orders":{}}'}}]}).encode()
        self.send_response(429 if full else 200)
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


def test_own_provider():
    """item 5: each team calls only its own provider with its own key, also when one is changed in a running match; the stream says so, and errors name their provider"""
    servers = [http.server.ThreadingHTTPServer(('127.0.0.1', 0), Provider) for _ in range(3)]
    for s in servers:
        threading.Thread(target=s.serve_forever, daemon=True).start()
    ports = [s.server_port for s in servers]
    keys = ['LEAKTESTprovider1aaaa', 'LEAKTESTprovider2bbbb', 'LEAKTESTprovider3cccc']
    KEYS.update(zip(('prov1', 'prov2', 'prov3'), keys))
    url = 'http://127.0.0.1:%d/v1'
    with Dash('providers-apart', '--view', 'off') as d:
        d.connect('A', url % ports[0], 'groq', keys[0])
        d.connect('B', url % ports[1], 'groq', keys[1])
        assert [d.settled(s)['phase'] for s in 'AB'] == ['online', 'online']
        d.ok('/api/match/start', {'scenario': 'free_roam'})
        count = lambda port: sum(p == port and side != '' for p, _, side in Provider.calls)            # noqa: E731
        wait('decisions of both', lambda: count(ports[0]) > 1 and count(ports[1]) > 1, 90)
        # as in match 0009: B gets another provider in the middle, and that one is out of quota
        Provider.full.add(ports[2])
        d.connect('B', url % ports[2], 'mistral', keys[2])
        wait('the new provider is asked', lambda: count(ports[2]) > 0, 40)
        moved = len(Provider.calls)
        error = wait('its error', lambda: next((r['text'] for r in d.rows if r.get('kind') == 'ERROR' and str(ports[2]) in r['text']), ''), 20)
        assert 'Mistral mock: Quota exceeded' in error, error
        time.sleep(3)
        d.ok('/api/match/stop', {})
        wait('stop', lambda: d.state()['match']['phase'] == 'ended', 20)
        note = [r for r in d.rows if r.get('kind') == 'NOTE' and r['team'] == 'B']
        assert [r['text'] for r in note] == ['TEAM B now has Mistral mock, before it had Groq mock.'], note
        with open(d.folder + '/rec/match_0001.jsonl', encoding='utf-8') as f:
            text = f.read()
        change = [json.loads(l) for l in text.splitlines() if '"type":"model"' in l]
        assert len(change) == 1 and (change[0]['team'], change[0]['provider'], change[0]['before']['provider']) == ('B', 'mistral', 'groq'), change
        assert not leaks(text) and not leaks('\n'.join(d.raw))
    for s in servers:
        s.shutdown()
    pairs = {(ports.index(p), keys.index(k), side) for p, k, side in Provider.calls if side}
    assert pairs == {(0, 0, 'A'), (1, 1, 'B'), (2, 2, 'B')}, pairs
    assert all(ports.index(p) == keys.index(k) for p, k, _ in Provider.calls), 'a key went to another server'
    late = [ports.index(p) for p, _, side in Provider.calls[moved:] if side == 'B']
    assert set(late) <= {2}, ('the old provider is still asked', late)
    return '%d calls: A only to its own server, B to its first one and after the change to the second; %s' % (len(Provider.calls), note[0]['text'])


def van(number, name='acar1', pos=(0, 0), cargo=None, driver='', model='minivan', **more):
    cargo = cargo or {}
    return dict({'id': number, 'name': name, 'model': model, 'pos': list(pos), 'speed': 0, 'driver': driver, 'occupancy': int(bool(driver)), 'seats': 4, 'damage': 0,
                 'cargo': cargo, 'cargo_room': {'minivan': 20, 'pickup': 16, 'truck': 40}[model] - sum(cargo.values())}, **more)


def site_of(plots, money=2000, stock=None, cargo=None, room=0, yard=(100, 0), workers=4):
    """the construction part of an observation"""
    return {'money': money, 'stock': stock or {}, 'yard_pos': list(yard), 'yard_dist': 0, 'yard_open': True, 'cargo': cargo or {}, 'cargo_room': room, 'workers': workers, 'plots': plots, 'blueprints': ['house']}


def plot_of(number, needs, pos=(200, 0), blueprint='house', **more):
    return dict({'id': number, 'pos': list(pos), 'dist': 100, 'team': 0, 'blueprint': blueprint, 'stage': 0, 'stage_name': 'foundation', 'progress': 0.1, 'finished': False,
                 'needs': needs, 'site': {}, 'workers': 0, 'waits_for': 'material'}, **more)


def builders(*roles):
    setup = match_of(roles, ['worker'], {'type': 'most_built'}, [0, 0], [50, 0], construction={'money': 4000, 'workers': 0, 'teams': [
        {'team': 'team_a', 'plots': [11, 12]}, {'team': 'team_b', 'plots': [13]}]})
    mind = brain.Team(setups.read(setup), 'A', 'NORTH WORKS', '')
    return mind, [brain.Pilot(mind, 'A%d' % i, r, i - 1) for i, r in enumerate(roles, 1)]


def tell(mind, pilot, pos, t, site, cars=(), **more):
    obs = seen(pilot.id, 0, pilot.role, pos, t, vehicles=list(cars), construction=site, match={'win': 'most_built', 'can_win': True, 'crimes': False, 'scores': [0, 0]}, **more)
    mind.look(obs)
    return pilot.step(obs)


def test_vehicles():
    """item 6: the model knows the cars of its team, and an order that failed twice is not sent a third time: the unit takes the nearest free car instead"""
    mind, (a1, a2) = builders('worker', 'worker')
    plots = [plot_of(11, {'wood': 4})]
    cars = [van(7, 'acar1', (30, 0)), van(8, 'acar2', (0, 200), {'bricks': 12}, 'A2'), van(9, 'bcar1', (3, 0))]
    tell(mind, a1, (0, 0), 1, site_of(plots), cars)
    tell(mind, a2, (0, 190), 1, site_of(plots), cars, in_vehicle=True, vehicle=8)
    text = mind.prompt(['A1', 'A2'], [])
    block = text.split('YOUR VEHICLES\n')[1]
    assert re.search(r'^7 minivan at 30,0: free, 30 m from A1, .*loaded 0 of 20, room for 20$', block, re.M), text
    assert re.search(r'^8 minivan at 0,200: A2 drives it, loaded 12 of 20 \(.*12.*\), room for 8$', block, re.M), text
    assert not re.search(r'^9 ', block, re.M), 'a car of the other team'
    # match 0009: 29 times "vehicle not found", "occupied" and "too far" for the same orders
    for wrong in (99, 8, 9, None):
        a1.asked.clear()
        a1.give({'action': 'enter_vehicle', **({'id': wrong} if wrong else {})})
        assert a1.order == {'action': 'enter_vehicle', 'id': 7}, (wrong, a1.order)
        a1.order = a1.sent = None
    a1.tries.clear()
    first = tell(mind, a1, (0, 0), 2, site_of(plots), cars)
    a1.give({'action': 'enter_vehicle', 'id': 7})
    far = [van(7, 'acar1', (300, 0))]
    act = tell(mind, a1, (0, 0), 3, site_of(plots), far)
    assert act['action'] in ('go_to', 'drive_to') and act['x'] > 100, ('it walks there first', first, act)
    mind.cars.clear()                       # and with no car at all, an order for one that nobody sees does not leave, however often it comes
    tell(mind, a1, (0, 0), 3, site_of(plots), [])
    assert all('sees no car 199' in a1.give({'action': 'enter_vehicle', 'id': 199}) for _ in range(5)) and (a1.order or {}).get('id') != 199, a1.order
    # the same order fails twice; the third time it does not leave
    a1.tries.clear()
    sent, refused = 0, ''
    for i in range(6):
        order = {'action': 'arrest', 'target': 'B1'}
        refused = a1.give(order)
        if refused:
            break
        act = tell(mind, a1, (0, 0), 4 + i, site_of(plots), far)
        sent += act == order
        a1.refused(order, 'target out of reach')
    assert sent <= 2 and 'failed 2 times' in refused, (sent, refused)
    assert 'failed 2 times, not tried again' in a1.line(), a1.line()
    a1.obs['time'] += brain.TRIES_S + 1
    assert a1.give({'action': 'arrest', 'target': 'B1'}) == '', 'after a minute it may work'
    return 'id, place, distance, driver, load and room in the prompt; wrong, taken and foreign cars become the nearest free one; two tries for one order'


def test_van_load():
    """item 7: what is in the vans, what fits and what each plot still needs; a full van delivers, an empty one buys"""
    mind, (a1,) = builders('delivery_driver')
    full = {'bricks': 20}
    plots = [plot_of(11, {'wood': 8}), plot_of(12, {'bricks': 30}, (260, 0))]
    inside = dict(in_vehicle=True, vehicle=7, vehicle_speed=0)
    cars = [van(7, 'acar1', (100, 0), full, 'A1')]
    tell(mind, a1, (100, 0), 1, site_of(plots, cargo=full, room=0), cars, **inside)
    text = mind.prompt(['A1'], [])
    assert 'loaded 20 of 20' in text and 'FULL' in text, text
    lines = {n: next(l for l in text.split('\n') if l.startswith('plot %d ' % n)) for n in (11, 12)}
    assert re.search(r'still needs [^,(]*8', lines[11]) and re.search(r'still needs [^,(]*10[^,(]* \(on its way: [^)]*20', lines[12]), lines
    # "van is full" came again and again: now the unit is told, and the game is not even asked
    a1.give({'action': 'load', 'material': 'wood', 'count': 5})
    act = tell(mind, a1, (100, 0), 2, site_of(plots, cargo=full, room=0), cars, **inside)
    assert not act or act['action'] != 'load', act
    assert 'the van is full' in a1.line() and 'deliver to plot 12' in a1.line(), a1.line()
    # by itself, and with an order for the wrong plot, it goes where its load is needed
    a1.give({'action': 'deliver', 'plot': 11})
    act = tell(mind, a1, (100, 0), 3, site_of(plots, cargo=full, room=0), cars, **inside)
    assert act['action'] == 'drive_to' and abs(act['x'] - 260) < 20 and a1.order['plot'] == 12, (act, a1.order)
    # two plots that both need these bricks, and other vans that bring them already: the load goes nowhere, and not to and fro between the two for ever
    mind, crew = builders('delivery_driver', 'delivery_driver', 'delivery_driver')
    both = [plot_of(11, {'bricks': 20, 'wood': 4}), plot_of(12, {'bricks': 20, 'wood': 4}, (260, 0))]
    for i, (p, plot) in enumerate(zip(crew[1:], (11, 12)), 8):
        tell(mind, p, (180, 0), 1, site_of(both, cargo=full, room=0), [van(i, 'acar%d' % i, (180, 0), full, p.id)], in_vehicle=True, vehicle=i, vehicle_speed=0)
        p.give({'action': 'deliver', 'plot': plot})
    tell(mind, crew[0], (100, 0), 2, site_of(both, cargo=full, room=0), cars, **inside)
    crew[0].give({'action': 'deliver', 'plot': 11})
    act = tell(mind, crew[0], (100, 0), 3, site_of(both, cargo=full, room=0), cars, **inside)
    assert mind.works.use_for(crew[0]) is None and act == {'action': 'exit_vehicle'}, act
    # a van that was left in a jam with what the plot needs: it is used before the same is bought again
    mind, (a1,) = builders('delivery_driver')
    need, left = [plot_of(11, {'bricks': 20})], van(8, 'acar2', (120, 0), full)
    empty = [van(7, 'acar1', (100, 0), {}, 'A1'), left]
    a1.give({'action': 'deliver', 'plot': 11})
    assert tell(mind, a1, (100, 0), 1, site_of(need, room=20), empty, **inside) == {'action': 'exit_vehicle'}
    assert tell(mind, a1, (100, 0), 2, site_of(need), [van(7, 'acar1', (100, 0)), left]) == {'action': 'enter_vehicle', 'id': 8}
    mind.works.jams[8] = 2, 1               # only just left, it is still stuck there: a moment of patience, and meanwhile what it has not got
    assert tell(mind, a1, (100, 0), 3, site_of(need, room=20), empty, **inside) == {'action': 'wait'}
    more = [plot_of(11, {'bricks': 20, 'wood': 6})]
    act = tell(mind, a1, (100, 0), 4, site_of(more, room=20), empty, **inside)
    assert act['action'] == 'buy_material' and act['material'] == 'wood', act
    mind.works.jams[8] = 2, 3               # it will not get out: bought again after all
    act = tell(mind, a1, (100, 0), 5, site_of(need, room=20), empty, **inside)
    assert act['action'] == 'buy_material' and act['material'] == 'bricks', act
    # "nothing to load": what is not at the yard is bought first, never more than fits
    mind, (a1,) = builders('delivery_driver')
    some = {'wood': 15}
    cars = [van(7, 'acar1', (100, 0), some, 'A1')]
    a1.give({'action': 'load', 'material': 'bricks', 'count': 20})
    act = tell(mind, a1, (100, 0), 1, site_of(plots, cargo=some, room=5), cars, **inside)
    assert act == {'action': 'buy_material', 'material': 'bricks', 'count': 5}, act
    act = tell(mind, a1, (100, 0), 4, site_of(plots, cargo=some, room=5, stock={'bricks': 5}), cars, **inside)
    assert act['action'] == 'load' and act.get('count', 5) <= 5, act
    return 'load, free space, needs and what is on its way are in the prompt; full: %s' % 'delivers where it is needed'


def test_near_yard():
    """item 8: in the presets the plots are near the yard; the owner is told about far ones, and chosen plots are the nearest"""
    out = []
    for name, most in (('build_race', 100), ('city_builders', 160)):
        setup = setups.load_all()[name]['setup']
        for side, t in zip('AB', setup['construction']['teams']):
            ways = [math.dist((setups.PLOTS[p]['x'], setups.PLOTS[p]['z']), (setups.YARDS[setups.PLOTS[p]['region']]['x'], setups.YARDS[setups.PLOTS[p]['region']]['z'])) for p in t['plots']]
            assert max(ways) <= most, (name, side, ways)
            out.append('%.0f-%.0f' % (min(ways), max(ways)))
        assert not any("builder's yard" in n for n in setups.notes(setup)), setups.notes(setup)
        a, b = ([math.dist((setups.PLOTS[t['plots'][0]]['x'], setups.PLOTS[t['plots'][0]]['z']), (setups.YARDS[setups.PLOTS[t['plots'][0]]['region']]['x'], setups.YARDS[setups.PLOTS[t['plots'][0]]['region']]['z']))]
                for t in setup['construction']['teams'])
        assert abs(a[0] - b[0]) < 30, 'one team would have the longer way'
    far = setups.read(match_of(['worker'], ['worker'], {'type': 'build_first'}, [0, 0], [0, 0], construction={'teams': [{'team': 'team_a', 'plots': [1]}, {'team': 'team_b', 'plots': [2]}]}))
    assert sum("m from the builder's yard" in n for n in setups.notes(far)) == 2, setups.notes(far)
    free = setups.read(match_of(['worker'], ['worker'], {'type': 'build_first'}, 'WESTHAVEN', 'WESTHAVEN'))
    yard = setups.YARDS['WESTHAVEN']
    near = sorted((p for p in setups.PLOTS.values() if p['region'] == 'WESTHAVEN'), key=lambda p: math.dist((p['x'], p['z']), (yard['x'], yard['z'])))[:2]
    assert [t['plots'][0] for t in free['construction']['teams']] == [p['id'] for p in near], free['construction']
    return 'metres from the yard to the plots of the presets: ' + ', '.join(out)


class Daily(http.server.BaseHTTPRequestHandler):
    """a provider like Groq with few requests left today"""
    left = 40

    def do_POST(self):
        prompt = json.loads(self.rfile.read(int(self.headers['Content-Length'])))['messages'][-1]['content']
        Daily.left -= 1
        data = json.dumps({'choices': [{'message': {'content': dash.mock_llm_server.play(prompt)}}]}).encode()
        self.send_response(200)
        for k, v in (('Content-Length', len(data)), ('x-ratelimit-limit-requests', 1000), ('x-ratelimit-remaining-requests', Daily.left),
                     ('x-ratelimit-reset-requests', '%.1fs' % ((1000 - Daily.left) * 86.4))):
            self.send_header(k, str(v))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


def test_request_offers():
    """item 9: a key with fewer requests than the match needs: before START the owner can choose fewer decisions, the mock or a model on this computer"""
    limit = dash.Limit()
    limit.learn({'x-ratelimit-limit-requests': '1000', 'x-ratelimit-remaining-requests': '40', 'x-ratelimit-reset-requests': '23h2m24s'})
    assert limit.requests == 40 and 46 <= limit.requests_for(600) <= 47, ('one comes back every 86 s', limit.requests_for(600))
    limit.refused(type('E', (), {'headers': {}, 'code': 429})(), 'Rate limit reached on requests per day (RPD): Limit 100, Used 100, Requested 1. Please try again in 14m24s.')
    assert limit.requests == 0 and limit.requests_for(864) == 1 and limit.day_over
    limit.good()
    assert limit.requests is None, 'the next day'
    s = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Daily)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    with Dash('offers', '--view', 'off') as d:
        setup = d.ok('/api/scenarios')['free_roam']['setup']
        check = lambda setup: d.ok('/api/setup/check', {'setup': setup})                                # noqa: E731
        assert check(setup)['offers'] == [], 'nothing is connected yet'
        d.connect('A', 'http://127.0.0.1:%d/v1' % s.server_port, 'groq', KEYS['own'])
        d.connect('B', '', 'mock', '')
        assert [d.settled(t)['phase'] for t in 'AB'] == ['online', 'online'], d.state()['teams']
        r = check(setup)
        assert len(r['offers']) == 1 and r['offers'][0]['sides'] == ['A'] and r['offers'][0]['text'] in r['notes'], r['offers']
        offer = r['offers'][0]
        assert re.search(r'The key of TEAM A has about 4\d requests for this match, which may need 75', offer['text']), offer
        pace = next(c for c in offer['choices'] if c['do'] == 'pace')
        assert pace == {'do': 'pace', 'sides': ['A'], 'pace': 15, 'text': 'ONE DECISION EVERY 15 S'} or pace['pace'] in (15, 20), pace
        assert any(c['do'] == 'connect' and c['provider'] == 'mock' for c in offer['choices']), offer
        assert check(dict(setup, pace=[pace['pace'], 0]))['offers'] == [], 'fewer decisions are enough'
        assert setups.read(dict(setup, pace=[20, 0]))['pace'] == [20, 0] and 'pace' not in setups.read(dict(setup, pace=[0, 0]))
        d.connect('A', '', 'mock', '')
        assert d.settled('A')['phase'] == 'online' and check(setup)['offers'] == []
    # the pace is kept, also when something urgent happens
    app = types.SimpleNamespace(args=types.SimpleNamespace(think_interval=2))
    lead = types.SimpleNamespace(side='A', running=True, own={}, phase='online')
    unit = types.SimpleNamespace(id='A1', team=lead, obs={'x': 1}, out='')
    match = types.SimpleNamespace(step=False, app=app, units=[unit], minds={'A': None}, info={'pace': [20, 0]}, time=0)
    planner = dash.Planner(match, lead)
    assert planner.due(), 'the first decision comes at once'
    planner.last, planner.urgent = time.monotonic() - 10, True
    assert not planner.due(), 'asked too early'
    planner.last = time.monotonic() - 21
    assert planner.due()
    match.info = {}
    planner.last = time.monotonic() - 3
    assert planner.due(), 'without a pace news is answered soon'
    page = Firefox() if shutil.which('firefox-esr') or shutil.which('firefox') else None
    if page:
        Daily.left = 40
        try:
            with Dash('offers-page', '--view', 'off') as d:
                d.connect('A', 'http://127.0.0.1:%d/v1' % s.server_port, 'groq', KEYS['own'])
                d.connect('B', '', 'mock', '')
                [d.settled(t) for t in 'AB']
                page.do('WebDriver:Navigate', url=d.url)
                wait('scenario list', lambda: page.js('return document.getElementById("arPlan").textContent'), 20)
                page.js('const e = document.getElementById("arScen"); e.value = "free_roam"; e.dispatchEvent(new Event("change", { bubbles: true }))')
                wait('free roam', lambda: 'OPEN END' in page.js('return document.getElementById("arPlan").textContent') or 'ROAM' in page.js('return document.getElementById("arScen").selectedOptions[0].textContent'), 10)
                page.js('document.getElementById("arStart").click()')
                box = wait('offer on the page', lambda: page.js('const e = document.getElementById("arOffer"); return e.hidden ? "" : e.innerText'), 10)
                assert 'which may need 75' in box and 'START ANYWAY' in box and 'MOCK, SIMPLE RULES' in box and d.state()['match']['phase'] == 'none', box
                page.js('[...document.querySelectorAll("#arOffer button")].find(b => b.textContent.startsWith("ONE DECISION")).click()')
                wait('offer accepted', lambda: page.js('return document.getElementById("arOffer").hidden'), 10)
                assert int(page.js('return document.getElementById("suPaceA").value')) in (15, 20)
        finally:
            page.close()
    s.shutdown()
    return offer['text'] + ' Offered: ' + ' | '.join(c['text'] for c in offer['choices'])


def test_limiter():
    """one limit for each key: waits as long as the provider says, shares the tokens between two teams"""
    said = lambda text='', **h: type('E', (), {'headers': h, 'code': 429})()       # noqa: E731
    for text, seconds in (('Please try again in 8.49s. Need more?', 8.49), ('try again in 1m26.4s', 86.4), ('retryDelay": "33s"', 33), ('no number', 0)):
        assert abs(dash.retry_after(said(), text) - seconds) < 0.01, text
    assert dash.retry_after(said(**{'Retry-After': '12'})) == 12
    now = [1000.0]                              # a clock that stands still: a busy computer must not change the result
    Limit = type('Limit', (dash.Limit,), {'clock': staticmethod(lambda: now[0])})
    one = Limit()
    assert one.turn('A', 700) == 0
    one.refused(said(**{'Retry-After': '9'}), 'Rate limit')
    assert one.turn('B', 700) == 9.25, 'as long as the provider says, and a little more'
    now[0] += 9
    assert one.turn('B', 700) == 0.25
    now[0] += 1
    one.refused(said(**{'Retry-After': '0'}), 'Rate limit reached on requests per minute (RPM): Limit 10, Used 10, Requested 1. Please try again in 0.01s.')
    one.quiet = 0
    assert one.turn('B', 0) == 0 and one.turn('A', 0) == 6, 'ten requests a minute are one every six seconds'       # B has waited longer
    two = Limit()
    two.learn({'x-ratelimit-limit-tokens': '8000', 'x-ratelimit-remaining-tokens': '1500'})
    assert two.turn('A', 1000) == 0
    assert two.turn('B', 1000) == two.turn('A', 1000) == 3.75, 'tokens spent twice'
    now[0] += 3
    assert two.turn('B', 1000) == 0.75, 'tokens come back with the time'
    now[0] -= 3
    two.learn({'x-ratelimit-limit-tokens': '8000', 'x-ratelimit-remaining-tokens': '1500'})
    assert two.turn('B', 1000) == 3.75, 'the call of A is on its way and not in this number'
    two.landed('A')
    two.learn({'x-ratelimit-limit-tokens': '8000', 'x-ratelimit-remaining-tokens': '1500'})
    assert two.turn('A', 1000) > 0 and two.turn('B', 1000) == 0, 'the team that has waited longer goes first'
    app = dash.App(type('Args', (), {'recordings': TMP + '/none', 'view': 'off'})())
    logins = [dash.Login('groq', 'http://x/v1', model, key, 'openai', 'bearer') for key, model in (('k1', 'm1'), ('k1', 'm2'), ('k2', 'm1'))]
    lanes = [app.limit(l) for l in logins]
    assert app.limit(logins[0]) is lanes[0] and len(set(map(id, lanes))) == 3 and 'k1' not in repr(app.limits)
    assert app.limits_of(logins[0], 'limit reached for model `m1`') == [lanes[0]] and app.limits_of(logins[0], 'too many') == lanes[:2]
    return 'Retry-After and times in the text; two teams share the tokens; a key is not kept with its limit'


def test_limit_warning():
    """a key with few tokens a minute: the setup page says how often the teams can decide"""
    with Dash('warning') as d:
        setup = d.ok('/api/scenarios')['robbery']['setup']
        assert setup['time_limit'] == 600 and setup['step'] is False and setup['game_police'] is False, setup
        assert not d.ok('/api/setup/check', {'setup': setup})['notes']
        for side in 'AB':
            d.connect(side, mock('play-limited'), 'groq', KEYS['own'])
            assert '8,000 TOKENS/MIN' in d.settled(side)['text']
        many = match_of(['criminal'] * 5, ['police'] * 5, {'type': 'stop'}, [-268, -114], [-130, -110])
        note = ' '.join(d.ok('/api/setup/check', {'setup': many})['notes'])
        assert re.search(r'The key of TEAM A and TEAM B allows 8,000 tokens a minute. That is one decision about every \d+ seconds for each', note), note
        # a model that is slow already in the connection test
        d.connect('A', mock('play-slow'), 'custom', '')
        assert d.settled('A')['phase'] == 'online'
        slow = [n for n in d.ok('/api/setup/check', {'setup': setup})['notes'] if n.startswith('TEAM A: mock needed 8 s for its last answer.')]
        assert len(slow) == 1 and 'WAIT FOR THE MODELS' in slow[0], slow
        assert not any('last answer' in n for n in d.ok('/api/setup/check', {'setup': dict(setup, step=True)})['notes']), 'in step mode the game waits'
    return note[:130]


def follow(d, seconds):
    """watch a match to its end: (state, rows, {unit: longest time in seconds that it stood still}, texts of the status bars)"""
    still, since, texts = {}, {}, set()
    end = time.time() + seconds
    while time.time() < end:
        s = d.state()
        texts |= {t['text'] for t in s['teams'].values()}
        now = sum(int(n) * f for n, f in zip(s['match']['clock'].split(':'), (60, 1)))
        for u in s['match']['roster']:
            at, t = since.setdefault(u['id'], (u['pos'], now))
            if u['out'] or math.dist(at, u['pos']) > 1.5:
                since[u['id']] = u['pos'], now
            elif u['side']:
                still[u['id']] = max(still.get(u['id'], 0), now - t)
        if s['match']['phase'] == 'ended':
            break
        time.sleep(0.4)
    return *played(d, 5), still, texts


def check_calls(rows):
    """calls for backup: only about somebody who is wanted, and again only after a new crime or from far away"""
    wanted, last, crimes = {}, {}, {}
    for r in rows:
        if r['type'] in ('crime', 'robbery'):
            wanted[r['id']] = True
            if r['t'] - crimes.get(r['id'], -99) > 12:          # begin and end of a robbery are one crime
                crimes[r['id']] = r['t']
        if r['type'] == 'backup' and r['id'] in ('w1', 'shop1'):
            assert r['target'] in wanted, ('call before any crime', r)
            t, x, z = last.get(r['target'], (-99, 0, 0))
            assert crimes[r['target']] > t - 1 or r['t'] - t > 14 and math.dist((x, z), (r['x'], r['z'])) > 70, ('call repeated', r, t)
            last[r['target']] = r['t'], r['x'], r['z']
    return sum(r['type'] == 'backup' for r in rows)


def test_busy_model():
    """two of three calls are refused with 429: the units go on, there is a chase and a winner; game police on"""
    with Dash('busy', '--view', 'off') as d:
        for side in 'AB':
            d.connect(side, mock('play-busy'), 'groq', KEYS['own'])
            d.settled(side)
        setup = d.ok('/api/scenarios')['robbery']['setup']
        d.ok('/api/match/start', {'setup': dict(setup, game_police=True, time_limit=300)})
        m, rows, still, texts = follow(d, 380)
        told = [r for r in rows if r['type'] == 'agent']
        assert m['winner'] in ('A', 'B') and m['winner'], m
        assert any(re.fullmatch(r'RATE LIMITED \u00b7 NEXT DECISION IN \d+ S', t) for t in texts), texts
        assert any(r['kind'] in ('AUTO', 'ACT') and r['text'].startswith('chase') for r in told), 'nobody was chased'
        assert max(still.values()) < 20, still
        asked = sum(r['kind'] == 'THINK' for r in told)
        assert 1 <= sum('rate limit' in r['text'] for r in told) <= 2 * (m_minutes(m) + 1), 'the stream is full of the same error'
    return '%s at %s with %d decisions; longest halt %d s; %d calls' % (m['result'], m['clock'], asked, max(still.values()), check_calls(rows))


def m_minutes(m):
    return int(m['clock'].split(':')[0])


def test_recorded_decisions():
    """decisions in the form of a recording, given out with a limit of 8000 tokens a minute"""
    with open(OLD_MATCH, encoding='utf-8') as f:
        setup = json.loads(f.readline())['scenario']
    with Dash('recorded', '--view', 'off') as d:
        for side in 'AB':
            d.connect(side, mock('recorded-limited'), 'groq', KEYS['own'])
            d.settled(side)
        d.ok('/api/match/start', {'setup': setup})
        m, rows, still, _ = follow(d, 380)
        assert m['winner'] in ('A', 'B') and m['winner'], m
        assert any(r['type'] == 'agent' and r['text'].startswith('chase') for r in rows), 'nobody was chased'
        assert max(still.values()) < 20, still
        assert not any(r['type'] == 'agent' and 'rate limit' in r['text'] for r in rows), 'more calls than the key allows'
    return '%s at %s; longest halt %d s; %d calls' % (m['result'], m['clock'], max(still.values()), check_calls(rows))


def test_step_mode():
    """WAIT FOR THE MODELS: the game stands still while they think"""
    setup = match_of(['criminal'], ['police'] * 2, {'type': 'survive', 'time': 14, 'team': 'team_a'}, [-268, -114], 'CITY HOSPITAL', step=True)
    with Dash('step', '--view', 'off') as d:
        for side in 'AB':
            d.connect(side, mock('timeout'))         # answers after 3 s: wait
            d.settled(side)
        started = time.time()
        d.ok('/api/match/start', {'setup': setup})
        wait('match', lambda: d.state()['match']['phase'] == 'running', 60)
        started = time.time()
        m, rows = played(d, 120)
        took = time.time() - started
        times = [r['t'] for r in rows if r['type'] == 'agent' and r['kind'] == 'ACT' and r['unit'] == 'A1']
        assert m['winner'] and took > 14 + 2 * 3 - 0.5, (m, took)       # the clock of this test starts when it first sees that the match runs, a little late
        assert times and times[0] < 1, times              # thinking took 3 s, but no time in the match
    return '%s of the match in %d s, first order after %.1f s' % (m['clock'], took, times[0])


def test_faults_in_match():
    """no ffmpeg, a model that hangs, a key that stops working; recording off and on; STOP; Ctrl-C in a second match"""
    trap = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Trap)
    threading.Thread(target=trap.serve_forever, daemon=True).start()
    url = 'http://127.0.0.1:%d/' % trap.server_port
    with Dash('faults', '--ffmpeg', 'no-ffmpeg-here', '--agent-timeout', '1') as d:
        d.connect('A', url + 'hang')
        d.connect('B', url + 'revoked')
        assert [d.settled(t)['phase'] for t in 'AB'] == ['online', 'online']
        d.ok('/api/match/start', {'scenario': 'chase', 'video': True})
        problem = wait('ffmpeg message', lambda: next((r['text'] for r in d.rows if 'no video' in r.get('text', '')), ''), 30)
        assert 'no-ffmpeg-here not found' in problem and 'sudo apt install' in problem, problem
        wait('live view without ffmpeg', lambda: d.state()['view']['live'], 60)
        wait('timeout in the status bar', lambda: d.state()['teams']['A']['text'] == 'ERROR · TIMEOUT AFTER 1 S', 60)
        wait('key error', lambda: d.state()['teams']['B']['text'] == 'ERROR · KEY REJECTED (401)', 20)
        wait('second try after a timeout', lambda: sum('timeout' in r.get('text', '') for r in d.rows) >= 3, 20)
        d.ok('/api/recording', {'on': False})
        assert not d.state()['recording']['on']
        before = len(d.rows)
        wait('events while not recording', lambda: len(d.rows) > before + 1, 20)
        d.ok('/api/recording', {'on': True})
        d.ok('/api/match/stop', {})
        m = wait('stop', lambda: (m := d.state()['match'])['phase'] == 'ended' and m, 15)
        assert m['result'] == 'STOPPED', m
        with open(d.folder + '/rec/match_0001.jsonl', encoding='utf-8') as f:
            text = f.read()
        assert '[key removed]' in text and not leaks(text), 'key in the recording'
        switches = [r['on'] for r in map(json.loads, text.splitlines()) if r['type'] == 'recording']
        assert switches == [False, True], switches
        assert text.count('"type":"agent"') < sum(r['type'] == 'agent' for r in d.rows), 'recorded while off'
        assert not leaks('\n'.join(d.raw))
        d.connect('B', mock('valid'))
        d.connect('A', mock('valid'))
        assert [d.settled(t)['phase'] for t in 'AB'] == ['online', 'online']
        d.ok('/api/match/start', {'scenario': 'free_roam'})
        wait('second match', lambda: d.state()['match']['phase'] == 'running', 60)
        assert d.state()['match']['name'] == 'match_0002'
        game = subprocess.run(['pgrep', '-P', str(d.proc.pid)], capture_output=True, text=True).stdout.split()
        d.proc.send_signal(signal.SIGINT)
        assert d.proc.wait(20) == 0
        assert game and not any(os.path.exists('/proc/' + p) for p in game), 'game still running after Ctrl-C'
        assert not os.listdir(d.folder + '/tmp'), 'temporary files left'
    trap.shutdown()
    return 'live view without ffmpeg; timeout and rejected key shown, match went on; recording off and on; Ctrl-C closes the game'


def games(d):
    return [int(p) for p in subprocess.run(['pgrep', '-P', str(d.proc.pid), '-f', 'cns-scenario'], capture_output=True, text=True).stdout.split()]


def sounds(d):
    """does the game of this server have a sound output? None: this computer does not tell"""
    if not shutil.which('pactl'):
        return None
    said = subprocess.run(['pactl', 'list', 'sink-inputs'], capture_output=True, text=True, env=dict(os.environ, LC_ALL='C'))
    return None if said.returncode else any('application.process.id = "%d"' % p in said.stdout for p in games(d))


def test_other_views():
    """a game without the stream: hidden window, no ffmpeg, capture of the window; and the live view switched off"""
    game = os.path.join(TMP, 'game-without-stream.sh')
    with open(game, 'w') as f:
        f.write('#!/bin/bash\nargs=()\nfor a; do [ "$a" = --cns-stream ] || args+=("$a"); done\nexec "%s" "${args[@]}"\n' %
                GAME)
    os.chmod(game, 0o755)

    def start(name, *options, hidden):
        d = Dash(name, *options)
        for team in 'AB':
            d.connect(team, mock('valid'))
            d.settled(team)
        d.ok('/api/match/start', {'scenario': 'free_roam', 'hidden': hidden})
        return d

    def hidden_game():
        with start('no-stream-hidden', '--binary', game, hidden=True) as d:
            text = wait('message', lambda: d.state()['view']['problem'], 60)
            assert text.startswith('NO PICTURE: The game answered "stream off"') and 'Untick HIDE GAME WINDOW' in text, text
            wait('match without a picture', lambda: d.state()['match']['phase'] == 'running', 60)
            assert not d.state()['view']['live'], 'a picture without a stream'
            assert not windows(d), 'the hidden window can be seen'
            assert not sounds(d), 'the hidden game can be heard'

    def no_tools():
        with start('no-tools', '--view', 'window', '--ffmpeg', 'no-ffmpeg-here', '--xdotool', 'no-xdotool-here', hidden=False) as d:
            text = wait('message', lambda: d.state()['view']['problem'], 30)
            assert text.startswith('NO PICTURE: NO-FFMPEG-HERE AND NO-XDOTOOL-HERE NOT FOUND') and 'sudo apt install' in text, text

    def off():
        with start('view-off', '--view', 'off', hidden=True) as d:
            wait('match', lambda: d.state()['match']['phase'] == 'running', 60)
            view = d.state()['view']
            assert view['mode'] == 'off' and not view['live'] and not view['problem'], view

    def window():
        with start('no-stream-window', '--binary', game, hidden=False) as d:
            wait('capture of the window', lambda: d.state()['view']['live'], 60)
            assert d.state()['view']['source'] == 'window', d.state()['view']
            assert windows(d), 'no visible game window; ' + window_state(d)
            assert sounds(d) is not False, 'the game in its window is silent'
            assert any('captured instead' in r.get('text', '') for r in d.rows), d.rows
            for view in ('map', 'A1'):
                d.ok('/api/camera', {'view': view})
                time.sleep(1.5)
                shown = picture(d)
                if view == 'map':
                    above = shown
            assert difference(above, shown) > 8, 'the camera does not change the captured picture'
    with concurrent.futures.ThreadPoolExecutor(2) as pool:
        for job in [pool.submit(f) for f in (hidden_game, window, no_tools, off)]:
            job.result()
    return 'no stream: message when hidden, x11grab when shown; tools missing; view off'


CLOSE_WINDOW = '''
import ctypes, sys
x = ctypes.CDLL('libX11.so.6')
x.XOpenDisplay.restype = ctypes.c_void_p
x.XInternAtom.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
x.XInternAtom.restype = ctypes.c_ulong
class Message(ctypes.Structure):
    _fields_ = [('type', ctypes.c_int), ('serial', ctypes.c_ulong), ('sent', ctypes.c_int), ('display', ctypes.c_void_p),
                ('window', ctypes.c_ulong), ('kind', ctypes.c_ulong), ('format', ctypes.c_int), ('data', ctypes.c_long * 5), ('rest', ctypes.c_long * 24)]
d, w = x.XOpenDisplay(None), int(sys.argv[1])
m = Message(type=33, display=d, window=w, kind=x.XInternAtom(d, b'WM_PROTOCOLS', 0), format=32)
m.data[0] = x.XInternAtom(d, b'WM_DELETE_WINDOW', 0)
x.XSendEvent.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int, ctypes.c_long, ctypes.c_void_p]
x.XSendEvent(d, w, 0, 0, ctypes.byref(m))
x.XCloseDisplay.argtypes = [ctypes.c_void_p]
x.XCloseDisplay(d)
'''             # what a click on the X of the window sends


def test_game_ends():
    """the game crashes, is killed, is closed by hand, hangs: each has its own message, and the next match starts"""
    said = []
    with Dash('game-ends') as d:
        for team in 'AB':
            d.connect(team, mock('valid'))
            d.settled(team)

        def play(hidden=True):
            d.ok('/api/match/start', {'scenario': 'free_roam', 'hidden': hidden})
            wait('match', lambda: d.state()['match']['phase'] == 'running' and d.state()['match']['step'] > 0, 60)
            return games(d)[0]

        def ended(text):
            m = wait('end', lambda: (m := d.state()['match'])['phase'] == 'ended' and m, 20)
            assert m['result'] == text, m
            def last():                         # of this match; the stream comes a moment after the state
                begin = max(i for i, r in enumerate(d.rows) if r['type'] == 'match')
                return any('START MATCH opens it again' in r['text'] for r in d.rows[begin + 1:] if r.get('unit') == 'SERVER')
            wait('message why it ended', last, 5)
            said.append(text)
        os.kill(play(), signal.SIGSEGV)
        ended('GAME CRASHED (SIGSEGV)')
        os.kill(play(), signal.SIGKILL)
        ended('GAME CLOSED FROM OUTSIDE (SIGKILL)')
        if shutil.which('xdotool'):
            play(hidden=False)
            window = wait('window', lambda: windows(d), 30)[0]
            subprocess.run([sys.executable, '-c', CLOSE_WINDOW, window], check=True)
            ended('GAME CLOSED BEFORE THE END')
        pid = play()
        os.kill(pid, signal.SIGSTOP)
        wait('message that the game hangs', lambda: any('has not answered for' in r.get('text', '') for r in d.rows), 25)
        os.kill(pid, signal.SIGCONT)
        wait('message that it goes on', lambda: any('answers again' in r.get('text', '') for r in d.rows), 10)
        os.kill(pid, signal.SIGSTOP)
        d.ok('/api/match/stop', {})
        m = wait('stop of a game that hangs', lambda: (m := d.state()['match'])['phase'] == 'ended' and m, 15)
        assert m['result'] == 'STOPPED' and not os.path.exists('/proc/%d' % pid), m
        assert not os.listdir(d.folder + '/tmp'), 'temporary files left'
    return ', '.join(said) + '; a game that hangs is reported and can be stopped'


def test_page_states():
    """no model, one model, the page loaded again and open twice in a match; the server killed and started again"""
    if not (shutil.which('firefox-esr') or shutil.which('firefox')):
        return 'NOT TESTED (no firefox)'
    page = Firefox()
    note = lambda: page.js('return document.getElementById("arNote").textContent')                                       # noqa: E731
    bar = lambda t: page.js('return document.getElementById("arState" + arguments[0]).textContent', t)                   # noqa: E731
    entries = lambda: page.js('return document.querySelectorAll("#arLog li").length')                                    # noqa: E731

    def connect(team):
        page.js('''const [t, url, key] = arguments, $ = id => document.getElementById(id + t);
            $('arProv').value = 'custom'; $('arProv').dispatchEvent(new Event('change'));
            $('arUrl').value = url; $('arKey').value = key; $('arModel').value = 'mock'; $('arConn').click();''', team, mock('valid'), KEYS[team])
        wait('model of team ' + team, lambda: bar(team).startswith('ONLINE'), 10)
    try:
        with Dash('page-states') as d:
            page.do('WebDriver:Navigate', url=d.url)
            wait('page', lambda: page.js('return document.getElementById("arPlan").textContent'), 15)
            start = 'document.getElementById("arStart").click()'
            assert bar('A') == bar('B') == 'OFFLINE', bar('A')
            page.js(start)
            wait('TEAM A has no model', lambda: 'TEAM A has no working model' in note(), 5)
            connect('A')
            page.js(start)
            wait('TEAM B has no model', lambda: 'TEAM B has no working model' in note(), 5)
            connect('B')
            d.ok('/api/match/start', {'scenario': 'free_roam'})
            wait('match', lambda: d.state()['match']['phase'] == 'running', 60)
            wait('entries', lambda: entries() > 5, 30)
            before = entries()
            page.do('WebDriver:Refresh')
            wait('entries after a reload', lambda: entries() >= before, 15)
            wait('picture after a reload', lambda: not page.js('return document.getElementById("arView").hidden'), 15)
            assert bar('A').startswith(('ONLINE', 'THINKING')), bar('A')
            first = page.do('WebDriver:GetWindowHandle')['value']
            second = page.do('WebDriver:NewWindow', type='tab')['handle']
            page.do('WebDriver:SwitchToWindow', handle=second)
            page.do('WebDriver:Navigate', url=d.url)
            wait('entries in the second tab', lambda: entries() >= before, 15)
            wait('picture in the second tab', lambda: not page.js('return document.getElementById("arView").hidden'), 15)
            page.js('document.querySelector("[data-cam=map]").click()')
            page.do('WebDriver:SwitchToWindow', handle=first)
            wait('camera button in the first tab', lambda: page.js('return document.querySelector("[data-cam=map]").getAttribute("aria-pressed")') == 'true', 5)
            game = games(d)[0]
            d.proc.kill()
            d.proc.wait()
            wait('the game closes with the server', lambda: not os.path.exists('/proc/%d' % game), 10)
            wait('message that the server is gone', lambda: 'The connection to server.py is lost' in note(), 15)
            port, old = d.base.rsplit(':', 1)[1], d.url
        with Dash('page-states-2', '--port', port, '--recordings', d.folder + '/rec') as d:
            time.sleep(6)          # the page tries again
            assert 'open its new address' in note(), note()
            assert page.js('return document.getElementById("arStart").textContent') == 'START MATCH' and bar('A') == 'NO CONNECTION', bar('A')
            page.js(start)
            wait('answer to START without a server', lambda: 'server' in note() and note(), 5)
            page.do('WebDriver:Navigate', url=old)
            assert 'Open the address that server.py printed' in page.js('return document.body.innerText'), 'old address'
            page.do('WebDriver:Navigate', url=d.url)
            wait('page of the new server', lambda: bar('A') == 'OFFLINE', 15)
            for team in 'AB':
                d.connect(team, mock('valid'))
                d.settled(team)
            d.ok('/api/match/start', {'scenario': 'free_roam'})
            wait('match', lambda: d.state()['match']['phase'] == 'running', 60)
            assert d.state()['match']['name'] == 'match_0002', d.state()['match']
            d.ok('/api/match/stop', {})
            busy = subprocess.run([sys.executable, SERVER, '--port', port, '--map', TMP + '/world.json'], capture_output=True, text=True, timeout=20)
            assert busy.returncode and 'Port %s' % port in busy.stderr and '--port 0' in busy.stderr, busy.stderr
    finally:
        page.close()
    return 'messages for no model and one model; reload and two tabs in a match; server killed: the game closes, the page says so, the next one goes on'


def test_no_keys_in_files():
    """every file the other tests wrote, and the recordings and logs of the project"""
    n = size = 0
    for folder in (TMP, os.path.join(ROOT, 'recordings'), os.path.join(ROOT, 'logs')):
        for path in glob.glob(folder + '/**', recursive=True):
            if os.path.isfile(path) and '/firefox' not in path:
                with open(path, 'rb') as f:
                    data = f.read()
                n, size = n + 1, size + len(data)
                assert not any(k.encode() in data for k in KEYS.values()), 'key in ' + path
                if not path.endswith('.mp4'):
                    assert not dash.KEY_LIKE.search(data.decode(errors='replace')), 'key-like text in ' + path
    assert leaks('x ' + KEYS['A']) and leaks(KEYS['B']) and leaks('"sk' + '-proj-abcdefgh12345678"'), 'the scan itself does not work'
    return '%d files, %d kB' % (n, size // 1000)


def main():
    global MOCK
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--shots', help='folder for pictures of the page: during the match and with the winner')
    ap.add_argument('--no-game', action='store_true', help='only the tests that do not open the game')
    ap.add_argument('--only', help='only the tests whose name matches this expression')
    ap.add_argument('--keep', action='store_true', help='keep the output folder')
    args = ap.parse_args()
    MOCK = free_port()
    problem = setups.load_map(GAME if HAS_GAME else FAKE, TMP + '/world.json')
    assert not problem, problem
    models = subprocess.Popen([sys.executable, os.path.join(ROOT, 'agents', 'mock_llm_server.py'), '--port', str(MOCK),
                               '--recording', OLD_MATCH],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    failed = 0

    def run(test, *a):
        started = time.time()
        try:
            return test.__name__, True, test(*a), time.time() - started
        except Exception as e:
            return test.__name__, False, '%s: %s' % (type(e).__name__, e), time.time() - started
    try:
        time.sleep(0.5)
        jobs = [(test_start_checks,), (test_access,), (test_wrong_key,), (test_model_timeout,), (test_game_missing,), (test_adapters,), (test_calls,),
                (test_providers,), (test_custom_login,), (test_setups,), (test_keys,), (test_key_fields,),
                (test_team_mind,), (test_limiter,), (test_limit_warning,),
                (test_standing_orders,), (test_replies,), (test_places,), (test_no_crimes,), (test_vehicles,), (test_van_load,), (test_near_yard,), (test_request_offers,)]
        games = []
        if args.no_game or not HAS_GAME:
            print('SKIP the matches with the game%s' % ('' if args.no_game else ': it is not at %s' % os.path.relpath(GAME, ROOT)))
        else:
            games = [(test_match, args.shots), (test_own_provider,), (test_faults_in_match,), (test_other_views,), (test_3v3, args.shots), (test_5v5,), (test_1v8,), (test_building, args.shots), (test_save_construction,),
                     (test_game_ends,), (test_page_states,), (test_busy_model,), (test_recorded_decisions,), (test_step_mode,)]
        jobs, games = ([j for j in some if re.search(args.only or '', j[0].__name__)] for some in (jobs, games))
        if not jobs + games:
            sys.exit('No test has a name like "%s".' % args.only)
        with concurrent.futures.ThreadPoolExecutor(10) as pool, concurrent.futures.ThreadPoolExecutor(3) as three:     # four games fill the graphics chip: then the time limits fail, not the game
            for done in concurrent.futures.as_completed([three.submit(run, *j) for j in games] + [pool.submit(run, *j) for j in jobs]):
                failed += report(*done.result())
        failed += report(*run(test_no_keys_in_files))
    finally:
        models.terminate()
        if args.keep:
            atexit.unregister(shutil.rmtree)
            print('output kept in', TMP)
    print('DASHBOARD %s' % ('FAIL: %d' % failed if failed else 'PASS'))
    return bool(failed)


def report(name, good, text, seconds):
    print('%s %s (%.0f s) %s' % ('PASS' if good else 'FAIL', name, seconds, text), flush=True)
    return not good


if __name__ == '__main__':
    sys.exit(main())
