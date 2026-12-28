#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 gigabite20
"""Contract test: the document, the agent kit, the dashboard and all scenario files against protocol/cns_schema.json, and the game when it is there.

    python3 tests/test_contract.py [--static] [--binary FILE]

--static: only what can be read from the files. Without it, and with the game, a short match is played and every message of the game is compared."""
import argparse, ast, glob, json, os, re, shutil, socket, subprocess, sys, tempfile, time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
for folder in ('agents', 'dashboard'):
    sys.path.insert(0, os.path.join(ROOT, folder))
import cns_client, llm_agent, mock_llm_server, rule_bot, server, setups, team           # noqa: E401, E402
from cns_schema import S, unknown_texts, wait_reason                                    # noqa: E402

ACTIONS, ERRORS, EVENTS = S['actions'], S['errors'], S['events']
found = []


def text(path):
    with open(os.path.join(ROOT, path), encoding='utf-8') as f:
        return f.read()


def check(good, *what):
    if not good:
        found.append(' '.join(str(w) for w in what))


def same(name, have, want):
    have, want = set(have), set(want)
    check(have == want, name + ':', 'not in the schema: %s;' % sorted(have - want) if have - want else '', 'missing: %s' % sorted(want - have) if want - have else '')


# ---- from the files

def test_made_files():
    r = subprocess.run([sys.executable, os.path.join(ROOT, 'protocol', 'update_tables.py'), '--check'], capture_output=True, text=True)
    check(r.returncode == 0, 'run protocol/update_tables.py:', r.stdout.strip(), r.stderr.strip())


def test_agent_kit():
    for path in glob.glob(os.path.join(ROOT, '*', '*.py')) + glob.glob(os.path.join(ROOT, 'agents', 'examples', '*.py')):
        name = os.path.relpath(path, ROOT)
        if name.endswith('test_contract.py'):
            continue
        tree = ast.parse(text(name))
        for node in ast.walk(tree):
            if isinstance(node, ast.Dict):
                row = {k.value: v for k, v in zip(node.keys, node.values) if isinstance(k, ast.Constant)}
                act = row.get('action')
                if isinstance(act, ast.Constant) and isinstance(act.value, str) and act.value in ACTIONS:
                    extra = set(row) - {'action', 'auto', 'avoid'} - set(ACTIONS[act.value]['params'])
                    check(not extra or 'test' in name, '%s:%d: %s has no parameter %s' % (name, node.lineno, act.value, sorted(extra)))
                elif isinstance(act, ast.Constant) and isinstance(act.value, str) and 'test' not in name:
                    check(False, '%s:%d: unknown action %s' % (name, node.lineno, act.value))
    for prompt, group in ((llm_agent.PROMPT, ''), (llm_agent.PROMPT_CONSTRUCTION, 'construction')):
        for a, v in ACTIONS.items():
            if v.get('group', '') == group and a not in llm_agent._NOT_ASKED:
                check(re.search(r'\b%s\b' % a, prompt), 'the prompt of llm_agent.py does not name the action', a)
    rules = team.RULES + team.builder.RULES_TEXT
    named = set(re.findall(r'\b([a-z]+(?:_[a-z]+)*) \{', rules))
    check(named <= set(ACTIONS), 'the prompt of the teams names unknown actions:', sorted(named - set(ACTIONS)))
    check(set(team.ORDERS) <= set(ACTIONS), 'orders that are no actions:', sorted(set(team.ORDERS) - set(ACTIONS)))
    for order in set(team.ORDERS) - set(team.UNASKED):
        check(re.search(r'\b%s\b' % order, rules), 'the prompt of the teams does not name the order', order)
    check(set(team.ADVICE) <= set(ERRORS), 'advice for unknown errors')
    check(mock_llm_server.CRIME == team.CRIME == rule_bot.CRIME, 'different lists of criminal roles')


def sample(kind, param):
    """a value that is allowed for a parameter"""
    return {'number': param.get('min', 1), 'id': 'B1', 'text': 'hello', 'weapon': S['weapons'][1], 'place': 'PINEFORD', 'material': list(S['materials'])[0],
            'blueprint': list(S['blueprints'])[0], 'bool': True}[kind]


def test_dashboard():
    page, code = text('dashboard/index.html'), text('dashboard/server.py')
    same('icons of the page', re.findall(r"^  (\w+): 'M", page, re.M), S['roles'])
    same('roles of the setup', setups.ROLES, S['roles'])
    same('win conditions of the setup', setups.WINS, S['win'])
    for name, a in ACTIONS.items():
        shown = server.show_action(dict({p: sample(v['type'], v) for p, v in a['params'].items() if v['type'] != 'bool'}, action=name))
        for p, v in a['params'].items():
            check(v['type'] == 'bool' or p == 'speed' or ('%.0f' % sample(v['type'], v) if v['type'] == 'number' else str(sample(v['type'], v))) in shown,
                  'show_action leaves out', p, 'of', name)
    logged = set(re.findall(r"(?:\blog\(|\.log\([^)\n]*?|: lambda: \()'([A-Z]{3,8})'", code)) - {'SERVER', 'MATCH'} | set(re.findall(r"'SERVER', '([A-Z]+)'", code))
    same('kinds of entries in the thought stream', logged | {'END', 'TASK'}, S['stream'])
    for kind in S['construction_fields']:
        check('l.%s.' % kind in page or 'c.%s = ' % kind in page or "'%s'" % kind in page or 'limits.%s' % kind in page, 'the page has no control for', kind, 'of the construction')
    for win, v in S['win'].items():
        for field in v['fields']:
            check(re.search(r"\b%s\b" % field, page), 'the page cannot set', field, 'of the win condition', win)
    for fields, name in ((('cars', 'step', 'pace', 'sides', 'tasks'), 'dashboard'), (('game_police', 'traffic_safe', 'crimes', 'time_limit', 'construction'), 'game')):
        for f in fields:
            check(S['scenario'][f]['by'] == name and re.search(r'\b%s\b' % f, page), 'the page does not set', f)


def scenario_problems(raw):
    """what is wrong with a scenario file, by the schema alone"""
    out, by_type = [], {'number': (int, float), 'text': str, 'bool': bool, 'list': list, 'object': dict, 'spot': (list, str)}
    for k, v in raw.items():
        rule = S['scenario'].get(k)
        if not rule:
            out.append('unknown field ' + k)
            continue
        if not isinstance(v, by_type[rule['type']]) or rule['type'] == 'number' and (isinstance(v, bool) or not rule.get('min', v) <= v <= rule.get('max', v)):
            out.append('%s has a wrong value: %s' % (k, str(v)[:40]))
        elif 'fields' in rule:
            for row in v if isinstance(v, list) else [v]:
                extra = set(row) - set(rule['fields']) - set(rule.get('dashboard_fields', ()))
                if extra:
                    out.append('%s: unknown fields %s' % (k, sorted(extra)))
    roles = set(S['roles']) | set(S['role_aliases'])
    out += ['unknown role %s' % a.get('role') for a in raw['agents'] if a.get('role') not in roles]
    out += ['unknown model %s' % v.get('model') for v in raw.get('vehicles', ()) if v.get('model', 'sedan') not in S['vehicle_models']]
    out += ['unknown building %s' % b for b in raw.get('construction', {}).get('blueprints', ()) if b not in S['blueprints']]
    win = raw.get('win')
    if win:
        rule = S['win'].get(win.get('type'))
        out += ['unknown win condition'] if not rule else ['win: unknown fields'] if set(win) - {'type', 'team'} - set(rule['fields']) else []
    return out


def test_scenarios():
    files = glob.glob(os.path.join(ROOT, 'scenarios', '*.json')) + [os.path.join(ROOT, 'agents', 'examples', 'house.json')]
    check(len(files) >= 6, 'scenario files are missing')
    for path in files:
        with open(path, encoding='utf-8') as f:
            raw = json.load(f)
        for problem in scenario_problems(raw):
            check(False, os.path.relpath(path, ROOT) + ':', problem)
        if os.path.dirname(path) == setups.PRESETS:
            for problem in scenario_problems(setups.read(raw)):
                check(False, 'as the dashboard sends it,', os.path.basename(path) + ':', problem)
    check(scenario_problems({'agents': [{'id': 'a', 'role': 'wizard', 'hat': 1}], 'win': {'type': 'dance'}, 'x': 1}).__len__() == 4, 'the check of scenario files does not work')


def test_document():
    doc = text('protocol/CNS_PROTOCOL.md')
    plain = re.sub(r'<!-- schema:.*?<!-- /schema -->', '', doc, flags=re.S)
    for block in re.findall(r'`(\{"action":.*?\})`|^(\{"action":.*\})$', plain, re.M):
        try:
            row = json.loads(block[0] or block[1])
        except ValueError:
            continue
        check(row['action'] in ACTIONS and set(row) - {'action'} <= set(ACTIONS[row['action']]['params']), 'CNS_PROTOCOL.md, example:', row)
    for block in re.findall(r'```json\n(.*?)```', plain, re.S):
        try:
            row = json.loads(block)
        except ValueError:
            continue
        if row.get('hello'):
            check(set(row) <= set(S['messages']['hello']['fields']) and row.get('cns_version') == S['cns_version'], 'CNS_PROTOCOL.md, handshake:', row)
        elif 'agents' in row:
            check(not scenario_problems(row), 'CNS_PROTOCOL.md, scenario:', scenario_problems(row))
    for option in set(re.findall(r"'(--cns[\w-]*)'", text('dashboard/server.py') + text('dashboard/setups.py') + text('agents/run_match.py'))):
        check('`%s' % option in doc, 'CNS_PROTOCOL.md does not name the option', option)


# ---- from a running game

def test_live(binary):
    with tempfile.TemporaryDirectory() as folder:
        problem = setups.load_map(binary, os.path.join(folder, 'world.json'))
    check(not problem, 'the map:', problem)
    tmp = tempfile.mkdtemp(prefix='cns-contract-')
    try:
        return live(binary, tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def event_texts(r):
    """the texts of an event of the log that are not in the schema letter for letter"""
    rule = EVENTS.get(r['type'], {})
    known = {'kind': rule.get('kinds'), 'reason': rule.get('reasons', S['end_reasons']), 'crime': rule.get('crimes'), 'error': ERRORS, 'material': S['materials'],
             'blueprint': S['blueprints'], 'name': S['stages'] if r.get('kind') == 'stage' else None, 'role': [*S['roles'], *S['role_aliases']] if r['type'] == 'spawn' else None,
             'action': ACTIONS if r['type'] in ('action_ok', 'timeout') else None}
    return ['%s "%s"' % (k, r[k]) for k, texts in known.items() if texts is not None and k in r and r[k] not in texts]


def live(binary, tmp):
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        port = s.getsockname()[1]
    plots = [p for p in setups.WORLD['plots']][:2]
    yard = setups.YARDS[plots[0]['region']]
    at = [yard['x'], yard['z']]
    roles = list(S['roles'])
    raw = {'name': 'contract', 'seed': 1, 'time_limit': 300, 'win': {'type': 'most_built'},
           'agents': [{'id': 'A1', 'role': 'worker', 'team': 'one', 'spawn': at}, {'id': 'B1', 'role': 'police', 'team': 'two', 'spawn': [at[0] + 3, at[1]]},
                      *({'id': 'r%d' % i, 'role': r, 'team': 'civilian', 'spawn': [at[0] + i, at[1] + 5]} for i, r in enumerate(roles))],
           'vehicles': [{'id': 'van', 'model': 'minivan', 'spawn': at}],
           'construction': {'money': 5000, 'workers': 1, 'teams': [{'team': 'one', 'plots': [plots[0]['id']]}, {'team': 'two', 'plots': [plots[1]['id']]}]}}
    path, log = tmp + '/s.json', tmp + '/log.jsonl'
    with open(path, 'w') as f:
        json.dump(raw, f)
    check(not scenario_problems(raw), 'the scenario of this test')
    with open(tmp + '/err', 'w') as err:
        game = subprocess.Popen([binary, '--headless', '--fast', '--size', '320x180', '--cns', str(port), '--cns-mode', 'step', '--cns-hz', '4', '--cns-spectator',
                                 '--cns-step-timeout', '20', '--cns-scenario', path, '--cns-log', log, '--save-inputs', os.devnull],
                                env=dict(os.environ, BRO_SAVE_DIR=tmp), stdout=subprocess.DEVNULL, stderr=err)
    try:
        end = time.time() + 40
        while True:
            try:
                a = cns_client.CNSClient(port=port, agent_id='A1')
                break
            except OSError:
                if time.time() > end or game.poll() is not None:
                    return check(False, 'the game did not start')
                time.sleep(0.1)
        same('answer to the handshake', a.recv_message(30), S['messages']['welcome']['fields'])

        def hello(**row):
            with socket.create_connection(('127.0.0.1', port), 5) as s:
                s.settimeout(10)
                s.sendall(json.dumps(row).encode() + b'\n')
                return json.loads(s.makefile().readline())
        for row, error in (({'hello': 'cns', 'agent_id': 'B1', 'cns_version': 1}, 'wrong cns version'),
                           ({'hello': 'cns', 'agent_id': 'nobody', 'cns_version': S['cns_version']}, 'unknown agent'), ({'hi': 1}, 'bad handshake')):
            check(hello(**row).get('error') == error, 'handshake', row, 'must be refused with', error)
        for answer in ({'ok': False, 'error': 'wrong cns version', 'cns_version': 9}, {'ok': True}):
            try:
                cns_client.check_version(answer)
                check(False, 'the client takes a game that answers', answer)
            except cns_client.WrongVersion:
                pass
        bots = [cns_client.CNSClient(port=port, agent_id=x['id']) for x in raw['agents'][1:]]
        for b in bots:
            b.handshake()
        everybody = [a] + bots
        seen, parts = {}, {k: set() for k in S['observation_parts']}
        refused, accepted = set(), set()
        heard = {'ended': set(), 'waits': set()}

        def turn(acts):
            for c in everybody:
                while 'obs' not in (m := c.recv_message(30)):
                    check('ok' in m and set(m) <= set(S['messages']['answer']['fields']), 'answer', m)
                    (accepted.add(m['action']) if m['ok'] else refused.add(m['error']))
                seen[c.agent_id] = m['obs']
                check(not unknown_texts(m['obs']), 'texts of an observation:', unknown_texts(m['obs']))
                heard['ended'].add(m['obs']['ended'])
                for p in m['obs']['places']:                    # the map of the dashboard names the same things at the same points; a plot has its middle and, some metres off, the place where a van stops
                    mine = setups.SIGHTS.get(p['name'])
                    check(mine and mine[0] == p['kind'] and abs(mine[1][0] - p['pos'][0]) + abs(mine[1][1] - p['pos'][1]) < (25 if p['kind'] == 'plot' else 3) or p['kind'] in ('station', 'stop'), 'place that the dashboard does not know:', p)
                heard['waits'] |= {wait_reason(p['waits_for']) for p in m['obs'].get('construction', {}).get('plots', ())}
                for part, rows in (('match', m['obs']['match']), *((k, m['obs'].get(k, ())) for k in ('others', 'vehicles', 'says', 'backups', 'locations', 'places')),
                                   ('construction', m['obs'].get('construction', ())), ('plots', m['obs'].get('construction', {}).get('plots', ()))):
                    for row in [rows] if isinstance(rows, dict) else rows:
                        parts[part] |= set(row)
                        check(set(row) <= set(S['observation_parts'][part]), 'observation, %s: not in the schema:' % part, sorted(set(row) - set(S['observation_parts'][part])))
                c._send(acts.get(c.agent_id, {'action': 'continue'}))
        turn({})
        same('observation', seen['A1'], S['observation'])
        same('observation without construction', set(seen['r0']) | {'construction'}, S['observation'])
        jobs = []
        for name, act in ACTIONS.items():
            params = {p: sample(v['type'], v) for p, v in act['params'].items()}
            if 'plot' in params:
                params['plot'] = plots[0]['id']
            jobs += [dict(params, action=name), {'action': name}]
            for p, v in act['params'].items():
                jobs.append(dict(params, action=name, **{p: {'bool': 'no', 'number': 'many'}.get(v['type'], [1])}))
        jobs.insert(0, {'action': 'build', 'plot': plots[0]['id'], 'blueprint': 'garage'})
        jobs += [{'action': 'dance'}, {'action': 7}, {}]
        for job in jobs:                       # all roles try everything
            turn({c.agent_id: job for c in everybody if job.get('action') != 'enter_vehicle' or c is a})
        turn({})
        check(refused <= set(ERRORS), 'errors that are not in the schema:', sorted(refused - set(ERRORS)))
        check(accepted <= set(ACTIONS), 'accepted actions that are not in the schema:', sorted(accepted - set(ACTIONS)))
        check(len(refused) > 20 and len(accepted) > 15, 'the match tried too little: %d errors, %d actions' % (len(refused), len(accepted)))
        cam = cns_client.CNSClient(port=port, agent_id='cam', spectator=True)
        check(cam.recv_message(10).get('spectator') is True, 'camera client refused')
        for msg in ({'camera': 'agent', 'target': 'A1'}, {'camera': 'plot', 'plot': plots[0]['id']}, {'camera': 'free', 'yaw': 0.1}, {'camera': 'map'}):
            cam._send(msg)
        for c in everybody:
            c.close()
        cam.close()
    finally:
        game.terminate()
        game.wait(20)
    with open(log, encoding='utf-8') as f:
        rows = [json.loads(line) for line in f]
    for r in rows:
        rule = EVENTS.get(r['type'])
        check(rule and set(rule['fields']) <= set(r), 'event', str(r)[:160])
        for problem in event_texts(r):
            check(False, 'text of an event that is not in the schema:', problem, 'in', r)
    return '%d kinds of answers, %d accepted actions, %d kinds of events' % (len(refused), len(accepted), len({r['type'] for r in rows}))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--binary', default=server.GAME)
    ap.add_argument('--static', action='store_true')
    args = ap.parse_args()
    failed = 0
    for test in (test_made_files, test_agent_kit, test_dashboard, test_scenarios, test_document, test_live):
        found.clear()
        if test is test_live and (args.static or not os.path.isfile(args.binary)):
            print('SKIP test_live (needs the game: --binary FILE or THE_BRO_GAME)')
            continue
        note = test(os.path.abspath(args.binary)) if test is test_live else test()
        rows = list(dict.fromkeys(found))
        failed += bool(rows)
        print('%s %s%s' % ('FAIL' if rows else 'PASS', test.__name__, ' (%s)' % note if note else ''))
        for r in rows[:12]:
            print('   ', r)
    print('CNS CONTRACT %s' % ('FAIL: %d' % failed if failed else 'PASS'))
    return bool(failed)


if __name__ == '__main__':
    sys.exit(main())
