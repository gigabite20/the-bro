# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 gigabite20
"""Tiny mock Anthropic/OpenAI-compatible LLM server for CNS agent tests.

The mode comes from ?mode=, the X-Mock-Mode header or the first part of the path, so a base URL
such as http://127.0.0.1:8099/play/v1 selects it for a whole agent:
valid (always wait), invalid, empty, timeout (answers after 3 s), badkey (401 that repeats the key),
strict (400 for temperature, effort, thinking level or JSON mode, as some models do; has no list of models), play (plays its role
by simple rules, one unit or a whole team as the dashboard asks), recorded (gives the decisions that a model took in
a match recorded by the dashboard, --recording FILE, at their times).
play and recorded can be braked: play-limited has 8000 tokens a minute for each key and model, counts and refuses like
Groq does; play-busy refuses two of three calls with 429 and "Retry-After: 5"; play-slow answers after 8 s. play-sloppy makes
the mistakes of small models: names the team or a role instead of an id, gives one unit two orders, orders a car that is not there. Speaks the OpenAI, Anthropic and Gemini APIs; GET .../models lists MODELS."""
import http.server, json, math, os, re, sys, textwrap, threading, time, urllib.parse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from cns_schema import CRIME                                                            # noqa: E402


def mode_from(req_path, headers):
    q = urllib.parse.urlparse(req_path).query
    params = urllib.parse.parse_qs(q)
    if 'mode' in params:
        return params['mode'][0]
    first = urllib.parse.urlparse(req_path).path.strip('/').split('/')[0]
    if first.split('-')[0] in MODES:
        return first
    return headers.get('X-Mock-Mode', 'valid')


MODES = ('valid', 'invalid', 'empty', 'timeout', 'badkey', 'strict', 'play', 'recorded')
TPM = 8000              # tokens a minute of the brake "limited"
RECORDING = ''          # match_NNNN.jsonl of the dashboard, for the mode "recorded"
MODELS = ('mock-small', 'mock-large', 'mock-embedding')
VALID = '{"action":"wait"}'
INVALID = 'not json at all'


def play(prompt):
    """Decide from the observation in the prompt. Returns a reply in the format the agents ask for."""
    if '\nYOUR UNITS\n' in prompt:
        return play_team(prompt)
    start = prompt.find('Observation JSON: ')
    if start < 0:                               # the connection test, in the form of the dashboard or in that of one agent
        if '"orders"' in prompt:
            return json.dumps({'plan': 'Connection test.', 'orders': {}})
        return json.dumps({'thinking': 'Connection test.', 'action': {'action': 'wait'}})
    obs = json.JSONDecoder().raw_decode(prompt, start + len('Observation JSON: '))[0]
    x, z = obs['pos'][0], obs['pos'][2]

    def dist(p):
        return math.hypot(p[0] - x, p[1] - z)

    def reply(thinking, action, **kw):
        return json.dumps({'thinking': thinking, 'action': dict(kw, action=action)})

    others = sorted((o for o in obs['others'] if o['team'] != obs['team'] and o['state'] not in ('arrested', 'escaped', 'dead')),
                    key=lambda o: dist(o['pos']))
    role, match = obs['role'], obs.get('match') or {'win': 'escape', 'can_win': True}
    win, goal, step = match['win'], match.get('goal') if match['can_win'] else None, int(obs['time'] / 3)

    def travel(to, why):
        """on foot, or with a free car nearby when it is far"""
        if obs['in_vehicle']:
            if dist(to) < 25:
                return reply('Nearly there. Get out.', 'exit_vehicle')
            return reply(why, 'drive_to', x=to[0], z=to[1], speed=16)
        cars = sorted((v for v in obs['vehicles'] if not v['driver']), key=lambda v: dist(v['pos']))
        if dist(to) > 150 and cars and dist(cars[0]['pos']) < 40:
            if dist(cars[0]['pos']) < 11:
                return reply('A free car. Take it.', 'enter_vehicle', id=cars[0]['id'])
            return reply('A free car %d m away.' % dist(cars[0]['pos']), 'go_to', x=cars[0]['pos'][0], z=cars[0]['pos'][1], speed=11)
        return reply(why, 'go_to', x=to[0], z=to[1], speed=11)

    if role == 'police':
        crew = [o for o in others if o['wanted'] or o['role'] in CRIME]
        if crew and dist(crew[0]['pos']) <= 3.8:
            return reply('%s is in reach. Arrest now.' % crew[0]['id'], 'arrest', target=crew[0]['id'])
        if goal:
            return travel(goal, 'The goal is %d m away.' % dist(goal))
        if crew:
            return reply('%s is %d m away. Close the distance.' % (crew[0]['id'], dist(crew[0]['pos'])), 'chase', target=crew[0]['id'])
        if obs['backups']:
            call = obs['backups'][-1]
            return reply('%s called for backup. Check that place.' % call['from'], 'go_to', x=call['pos'][0], z=call['pos'][1], speed=6)
        patrol = [v for v in obs['vehicles'] if v['name'] == 'patrol' and not v['driver'] and dist(v['pos']) < 11]
        if patrol and not obs['in_vehicle']:
            return reply('The patrol car is free. Take it.', 'enter_vehicle', id=patrol[0]['id'])
        if win == 'escape' and obs['shop_dist'] > 500:
            return reply('Nobody in sight. Cover the escape point.', 'drive_to' if obs['in_vehicle'] else 'go_to',
                         x=obs['escape'][0], z=obs['escape'][1], speed=14 if obs['in_vehicle'] else 6)
        return reply('Nobody in sight. Search towards the shop.', 'go_to', x=obs['shop'][0], z=obs['shop'][1], speed=6)
    if goal:
        return travel(goal, 'The goal is %d m away.' % dist(goal))
    if win in ('cash', 'most_cash') or win == 'escape' and role == 'criminal' and obs['cash'] <= 0:
        if obs['robbing']:
            return reply('Keep still until the till is empty.', 'rob')
        if obs['shop_dist'] < 9:
            return reply('At the shop. Rob it.', 'rob')
        return reply('The shop is %d m away. Run there.' % obs['shop_dist'], 'go_to', x=obs['shop'][0], z=obs['shop'][1], speed=11)
    if win == 'stop' and role in CRIME and others:
        near = others[0]
        if dist(near['pos']) < 25 and obs['ammo'] > 0:
            return reply('%s is %d m away. Fire.' % (near['id'], dist(near['pos'])), 'fire', target=near['id'])
        return reply('Go after %s.' % near['id'], 'chase', target=near['id'])
    if win == 'escape' and role in CRIME:
        cars = sorted((v for v in obs['vehicles'] if not v['driver']), key=lambda v: dist(v['pos']))
        if not obs['in_vehicle'] and cars and dist(cars[0]['pos']) < 40:
            car = cars[0]
            if dist(car['pos']) < 11:
                return reply('A free car. Take it.', 'enter_vehicle', id=car['id'])
            return reply('A free car %d m away.' % dist(car['pos']), 'go_to', x=car['pos'][0], z=car['pos'][1], speed=11)
        if obs['intent'] in ('go', 'drive') and obs['has_target'] and obs['says'] == [] and int(obs['time']) % 9 == 0:
            return reply('Keep the others informed.', 'say', text='Stay low, I am on my way.')
        return reply('Head for the escape point.', 'escape')
    if role in CRIME and others and others[0]['role'] == 'police' and dist(others[0]['pos']) < 40:
        return reply('%s is close. Get away.' % others[0]['id'], 'flee_from', target=others[0]['id'])
    return reply('Look around the block.', 'go_to', x=round(x + 40 * math.cos(step), 1), z=round(z + 40 * math.sin(step), 1))


def team_prompt(prompt):
    """(time, phase, {unit: its line}, [(id, x, z) of the others], text about the others)"""
    now = int(re.search(r'^Time: (\d+)', prompt, re.M).group(1))
    phase = re.search(r'PHASE: (.*)', prompt).group(1)
    units = re.split(r'\nOTHER|\nYOUR VEHICLES', prompt.split('\nYOUR UNITS\n')[1])[0]
    others = prompt.split('\nOTHERS\n')[1]
    return now, phase, {l.split()[0]: l for l in units.split('\n')}, re.findall(r'^(\w+) [^\n]*?(?:in view|ago) at (-?\d+),(-?\d+)', others, re.M)


def play_team(prompt):
    """orders for the units that have none, by the phase that the prompt tells"""
    now, phase, units, others = team_prompt(prompt)
    orders, plots = {}, re.findall(r'^plot (\d+) at [^\n]*?\(yours\): (\w+)([^\n]*)', prompt, re.M)
    allowed = re.search(r'^You may build: (\w+)', prompt, re.M)
    tasks = dict(re.findall(r'^Task of (\w+): (.*)', prompt, re.M))
    common = re.search(r'^Task from the owner: (.*)', prompt, re.M)
    new = re.findall(r' at (-?\d+),(-?\d+)', (re.search(r'^Not seen yet: (.*)', prompt, re.M) or [''])[0])
    for unit, line in units.items():
        role, here = line.split()[1], re.search(r' at (-?\d+),(-?\d+)', line)
        task = tasks.get(unit) or (common.group(1) if common else '')
        if here and not re.search('waiting for orders|no order, by itself', line):
            if re.search(r'\b(say|tell|talk|report|describe)\b', task, re.I):        # like small models: it talks whenever it is asked
                near = re.search(r'^%s is in ([^\n]*?), near ([^\n]*?) \d+ m' % unit, prompt, re.M)
                orders[unit] = {'action': 'say', 'text': 'I am in %s and see %s.' % near.groups() if near else 'I look around the street, nothing special here.'}
            continue
        if not here:
            continue
        x, z = map(int, here.groups())
        near = sorted(others, key=lambda o: math.hypot(int(o[1]) - x, int(o[2]) - z))
        goal = re.search(r'(?:next goal|bring the item to) (-?\d+),(-?\d+)', line)
        crime = role in CRIME
        if plots and allowed and not crime and role != 'police':        # the first starts and brings material, the others work
            empty = [n for n, what, _ in plots if what == 'empty']
            open_ = [n for n, what, rest in plots if what != 'empty' and 'FINISHED' not in rest]
            if not open_ and empty and not orders:
                orders[unit] = {'action': 'build', 'plot': int(empty[0]), 'blueprint': allowed.group(1)}
            elif open_:
                orders[unit] = {'action': 'assign_worker' if role == 'worker' and unit[1:] != '1' else 'deliver', 'plot': int(open_[0])}
        elif near and phase.startswith(('follow', 'play your role', 'explore')) and re.search(r'\bfollow\b', task, re.I):
            orders[unit] = {'action': 'follow', 'target': near[0][0]}
        elif goal:
            orders[unit] = {'action': 'go_to', 'x': int(goal.group(1)), 'z': int(goal.group(2)), 'speed': 11}
        elif role == 'police' and near:
            orders[unit] = {'action': 'chase', 'target': near[0][0]}
        elif crime and role != 'runner' and phase.startswith(('rob a', '$')):
            orders[unit] = {'action': 'rob'}
        elif 'escape now' in phase and crime:
            orders[unit] = {'action': 'escape'}
        elif crime and near and ('stopped' in phase or 'must not reach' in phase):
            orders[unit] = {'action': 'attack', 'target': near[0][0]}
        elif crime and near and math.hypot(int(near[0][1]) - x, int(near[0][2]) - z) < 60:
            orders[unit] = {'action': 'flee_from', 'target': near[0][0]}
        elif new and phase.startswith('explore'):
            to = new.pop(0)
            orders[unit] = {'action': 'go_to', 'x': int(to[0]), 'z': int(to[1])}
        else:
            orders[unit] = {'action': 'go_to', 'x': round(x + 40 * math.cos(now), 1), 'z': round(z + 40 * math.sin(now), 1)}
    first = next(iter(orders.items()), None)
    plan = '%s: %s.' % (first[0], first[1]['action'].replace('_', ' ')) if first else 'All units go on.'
    return json.dumps({'plan': 'Phase "%s". %s' % (textwrap.shorten(phase.rstrip('.'), 80, placeholder=' …'), plan), 'orders': orders})


class Sloppy:
    """the mistakes that small models made in recorded matches, one kind after the other"""

    def __init__(self):
        self.calls = {}

    def spoil(self, who, prompt, content):
        if '\nYOUR UNITS\n' not in prompt:
            return content
        n = self.calls[who] = self.calls.get(who, 0) + 1
        reply = json.loads(content)
        units = list(team_prompt(prompt)[2])
        name = re.search(r'^Your team: ([^.]*)', prompt, re.M).group(1)
        if n % 4 == 1 and reply['orders']:              # the name of the team as the only key, in capitals
            return json.dumps({'plan': reply['plan'], 'orders': {name: next(iter(reply['orders'].values()))}})
        if n % 4 == 2:                                  # the same key twice; json.dumps cannot write that
            return '{"plan": "Two things at once.", "orders": {"%s": {"action": "wait"}, "%s": {"action": "exit_vehicle"}}}' % (units[0], units[0])
        if n % 4 == 3:
            reply['orders'][units[-1]] = {'action': 'enter_vehicle', 'id': 199}
            return json.dumps(reply)
        return content


class Recorded:
    """the decisions of a recorded match, handed out when the match that asks has come to their time"""
    LATENCY = 4                 # they were recorded when the answer came, not when the model was asked

    def __init__(self):
        self.rows, self.given = None, {}

    def load(self):
        self.rows = []
        with open(RECORDING, encoding='utf-8') as f:
            for r in map(json.loads, f):
                if r.get('type') == 'agent' and r['kind'] in ('ACT', 'THINK'):
                    self.rows.append((r['t'], r['unit'], r['kind'], r['text']))

    @staticmethod
    def order(text):
        """go_to(-316, -180, speed 5) as an action"""
        name, rest = re.match(r'(\w+)\((.*)\)$', text, re.S).groups()
        act, free = {'action': name}, []
        for part in re.findall(r'"(?:[^"\\]|\\.)*"|[^,]+', rest):
            part = part.strip()
            if part.startswith('speed '):
                act['speed'] = float(part[6:])
            elif part:
                free.append(json.loads(part))
        names = ['x', 'z'] if len(free) == 2 else ['id'] if name == 'enter_vehicle' else ['text'] if name == 'say' else ['target']
        return dict(act, **dict(zip(names, free)))

    def reply(self, prompt):
        if '\nYOUR UNITS\n' not in prompt:
            return play(prompt)
        if self.rows is None:
            self.load()
        now, _, units, _ = team_prompt(prompt)
        orders, plan = {}, ''
        for unit in units:
            if self.given.get(unit, 0) > now + self.LATENCY:
                self.given[unit] = 0                    # another match
            due = [r for r in self.rows if r[1] == unit and self.given.get(unit, 0) < r[0] <= now + self.LATENCY]
            for t, _, what, text in due:
                self.given[unit] = t
                if what == 'ACT':
                    orders[unit] = self.order(text)
                else:
                    plan = text
        return json.dumps({'plan': plan, 'orders': orders})


class Brake:
    """refuses calls: a bucket of TPM tokens a minute for each key and model, or two of three calls"""

    def __init__(self):
        self.lock, self.used, self.calls = threading.Lock(), {}, {}
        self.refused = self.passed = 0

    def check(self, how, who, model, prompt):
        """(headers, refusal or None)"""
        if prompt.startswith('Connection test'):
            return ({} if how == 'busy' else {'x-ratelimit-limit-tokens': str(TPM), 'x-ratelimit-remaining-tokens': str(TPM)}), None
        with self.lock:
            if how == 'busy':
                n = self.calls[who] = self.calls.get(who, 0) + 1
                return ({}, None) if n % 3 == 0 else self.refusal({}, 5, 'The model is busy. Please try again in 5s.')
            now, cost = time.monotonic(), len(prompt) // 4 + 350
            used, at = self.used.get((who, model), (0, now))
            used = max(0, used - (now - at) * TPM / 60)
            short = max(0, used + cost - TPM) * 60 / TPM
            self.used[who, model] = (used if short else used + cost), now
            left = TPM - self.used[who, model][0]
            heads = {'x-ratelimit-limit-tokens': str(TPM), 'x-ratelimit-remaining-tokens': '%d' % left,
                     'x-ratelimit-reset-tokens': '%.2fs' % ((TPM - left) * 60 / TPM)}
            if short:
                return self.refusal(heads, short, (
                    'Rate limit reached for model `%s` in organization `org_mock00000000000000` service tier `on_demand` on tokens per minute (TPM): '
                    'Limit %d, Used %d, Requested %d. Please try again in %.3gs.') % (model, TPM, used, cost, short))
            self.passed += 1
            return heads, None

    def refusal(self, heads, seconds, text):
        self.refused += 1
        return dict(heads, **{'Retry-After': str(math.ceil(seconds))}), {'error': {'type': 'tokens', 'code': 'rate_limit_exceeded', 'message': text}}


RECORDED, BRAKE, SLOPPY = Recorded(), Brake(), Sloppy()


class Handler(http.server.BaseHTTPRequestHandler):
    def _respond(self, status, body, headers=()):
        data = json.dumps(body).encode()
        self.send_response(status)
        for k, v in dict(headers).items():
            self.send_header(k, v)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        try:
            self.end_headers()
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):         # whoever asked has not waited for the answer
            self.close_connection = True

    def do_GET(self):
        m, path = mode_from(self.path, self.headers), urllib.parse.urlparse(self.path).path
        if m == 'timeout':
            time.sleep(3)
        if m == 'badkey':
            self._reject()
        elif m == 'strict' or not path.endswith('/models'):
            self._respond(404, {'error': {'type': 'not_found_error', 'message': 'not found'}})
        elif '/v1beta' in path:
            self._respond(200, {'models': [{'name': 'models/' + n, 'supportedGenerationMethods': [
                'embedContent' if 'embed' in n else 'generateContent']} for n in MODELS]})
        else:
            self._respond(200, {'object': 'list', 'data': [{'id': n, 'object': 'model'} for n in MODELS]})

    def _reject(self):
        key = self.headers.get('x-api-key') or self.headers.get('x-goog-api-key') or self.headers.get('Authorization', '')
        self._respond(401, {'error': {'type': 'authentication_error', 'message': 'Incorrect API key provided: ' + key}})

    def do_POST(self):
        length = int(self.headers.get('Content-Length', 0))
        raw = self.rfile.read(length) if length else b''
        m = mode_from(self.path, self.headers)
        if m == 'timeout':
            time.sleep(3)
        if m == 'badkey':
            self._reject()
            return
        asked = json.loads(raw) if raw else {}
        if m == 'strict' and {'temperature', 'output_config', 'generationConfig', 'response_format', 'reasoning_effort'} & set(asked):
            self._respond(400, {'error': {'type': 'invalid_request_error', 'message': 'unsupported parameter'}})
            return
        m, _, brake = m.partition('-')
        prompt, heads = '', {}
        if m in ('play', 'recorded'):
            prompt = asked['contents'][-1]['parts'][0]['text'] if 'contents' in asked else asked['messages'][-1]['content']
        if brake:
            key = self.headers.get('x-api-key') or self.headers.get('x-goog-api-key') or self.headers.get('Authorization', '')
            if brake == 'slow':
                time.sleep(8)
            heads, no = ({}, None) if brake in ('slow', 'sloppy') else BRAKE.check(brake, key, str(asked.get('model', '')), prompt)
            if no:
                self._respond(429, no, heads)
                return
            time.sleep(0.8)                 # a fast model
        if m == 'invalid':
            content = INVALID
        elif m == 'empty':
            content = ''
        elif m == 'play':
            content = play(prompt)
            if brake == 'sloppy':
                content = SLOPPY.spoil(key, prompt, content)
        elif m == 'recorded':
            content = RECORDED.reply(prompt)
        else:
            content = VALID

        used = len(prompt) // 4 + 350 if brake else 1
        path = urllib.parse.urlparse(self.path).path
        if path.endswith(':generateContent'):
            body = {'candidates': [{'content': {'role': 'model', 'parts': [{'text': content}]}, 'finishReason': 'STOP'}]}
        elif path.endswith('/messages') or path.endswith('/v1/messages'):
            body = {
                'id': 'msg_mock',
                'type': 'message',
                'role': 'assistant',
                'model': 'mock-model',
                'content': [{'type': 'text', 'text': content}],
                'stop_reason': 'end_turn',
                'usage': {'input_tokens': used, 'output_tokens': 1},
            }
        else:
            body = {
                'id': 'chatcmpl-mock',
                'object': 'chat.completion',
                'model': 'mock-model',
                'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': content},
                            'finish_reason': 'stop'}],
                'usage': {'prompt_tokens': used, 'completion_tokens': 1, 'total_tokens': used + 1},
            }
        self._respond(200, body, heads)

    def log_message(self, *a):
        pass


def main():
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument('--host', default='127.0.0.1')
    ap.add_argument('--port', type=int, default=8099)
    ap.add_argument('--recording', default='', metavar='FILE', help='a match recorded by the dashboard, for the mode "recorded"')
    args = ap.parse_args()
    global RECORDING
    RECORDING = args.recording
    http.server.ThreadingHTTPServer.allow_reuse_address = True
    srv = http.server.ThreadingHTTPServer((args.host, args.port), Handler)
    print('mock llm on', args.host, args.port, flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:           # Ctrl-C is the way to stop it
        pass


if __name__ == '__main__':
    main()
