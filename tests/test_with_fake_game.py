#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 gigabite20
"""The agent kit and the dashboard in whole matches, with tests/fake_game.py in the place of the game and the mock models.

    python3 tests/test_with_fake_game.py [--only expression]"""
import argparse, concurrent.futures, contextlib, json, os, re, signal, socket, subprocess, sys, tempfile, time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import test_dashboard as T                                                              # noqa: E402  (finds the folders of the kit too)
from cns_client import CNSClient, WrongVersion                                          # noqa: E402
from cns_schema import S, VERSION, unknown_texts                                        # noqa: E402

ROOT, FAKE, ERRORS = T.ROOT, T.FAKE, S['errors']


@contextlib.contextmanager
def game(scenario, *options):
    """(port, file of the log, process) of a fake game that runs"""
    port, folder = T.free_port(), tempfile.mkdtemp(dir=T.TMP)
    path = scenario
    if isinstance(scenario, dict):
        path = folder + '/scenario.json'
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(scenario, f)
    p = subprocess.Popen([sys.executable, FAKE, '--cns', str(port), '--cns-scenario', path, '--cns-log', folder + '/log.jsonl', *options], stdout=subprocess.DEVNULL)
    try:
        T.wait('the port of the game', lambda: listens(port), 10)
        yield port, folder + '/log.jsonl', p
    finally:
        p.terminate()
        p.wait(10)


def listens(port):
    try:
        socket.create_connection(('127.0.0.1', port), 0.3).close()
        return True
    except OSError:
        return False


def preset(name):
    return os.path.join(ROOT, 'scenarios', name + '.json')


def test_client():
    """handshake, what is refused, the fields of an observation, and the answers to good and bad orders"""
    with game(preset('robbery'), '--cns-token', 'secret', '--timescale', '4') as (port, _, _):
        for more, error in (({'token': 'wrong'}, 'bad token'), ({'token': 'secret', 'agent_id': 'nobody'}, 'unknown agent')):
            c = CNSClient(port=port, **dict({'agent_id': 'A1'}, **more))
            try:
                c.handshake()
                raise AssertionError('let in: %s' % more)
            except RuntimeError as e:
                assert str(e) == error, e
            c.close()
        with socket.create_connection(('127.0.0.1', port), 5) as s:
            s.sendall(json.dumps({'hello': 'cns', 'agent_id': 'A1', 'token': 'secret', 'cns_version': VERSION + 1}).encode() + b'\n')
            assert json.loads(s.makefile().readline())['error'] == 'wrong cns version'
        a = CNSClient(port=port, agent_id='A1', token='secret')
        hello = a.handshake()
        assert set(hello) == set(S['messages']['welcome']['fields']) and hello['role'] == 'criminal', hello
        obs = a.recv_obs()
        assert set(obs) == set(S['observation']) - {'construction'} and not unknown_texts(obs), set(obs) ^ set(S['observation'])

        def answer(**act):
            a._send(act)
            return next(m for m in iter(a.recv_message, None) if 'ok' in m)
        assert answer(action='go_to', x=1, z=2) == {'ok': True, 'action': 'go_to'}
        refused = [answer(**act).get('error') for act in ({'action': 'dance'}, {}, {'action': 'go_to', 'x': 1}, {'action': 'go_to', 'x': 1e9, 'z': 0}, {'action': 'arrest', 'target': 'B1'}, {'action': 'rob'})]
        assert refused == ['unknown action', 'missing action', 'go_to needs x and z', 'point outside the world', 'only police can arrest', 'no shop nearby'] and set(refused) <= set(ERRORS), refused
        a.close()
    try:
        from cns_client import check_version
        check_version({'ok': True, 'cns_version': VERSION + 1})
        raise AssertionError('a newer game is let in')
    except WrongVersion as e:
        assert 'Update the agent kit' in str(e), e
    return '%d fields of an observation, %d refusals' % (len(obs), len(refused) + 3)


def test_rule_bots():
    """run_match.py: a rule bot for every agent of a preset, to the end; and a preset whose cars come from the dashboard"""
    out = []
    for name in ('robbery', 'free_roam'):
        log = os.path.join(tempfile.mkdtemp(dir=T.TMP), 'log.jsonl')
        path = preset(name)
        if name == 'free_roam':                 # ends at its time limit: a short one
            with open(path, encoding='utf-8') as f:
                raw = dict(json.load(f), time_limit=20)
            path = os.path.join(os.path.dirname(log), 'short.json')
            with open(path, 'w', encoding='utf-8') as f:
                json.dump(raw, f)
        r = subprocess.run([sys.executable, os.path.join(ROOT, 'agents', 'run_match.py'), path, '--binary', FAKE, '--port', str(T.free_port()), '--timescale', '10', '--log', log, '--map', T.TMP + '/bots-world.json'],
                           capture_output=True, text=True, timeout=100)
        said = re.search(r'Match finished: (winner \w+|no winner) \((\w+)\)', r.stdout)
        assert r.returncode == 0 and said and said.group(2) in S['end_reasons'], (r.stdout, r.stderr)
        out.append('%s: %s' % (name, said.group(2)))
    r = subprocess.run([sys.executable, os.path.join(ROOT, 'agents', 'run_match.py'), preset('robbery'), '--binary', '/nonexistent/game'], capture_output=True, text=True, timeout=20)
    assert r.returncode and 'THE_BRO_GAME' in r.stderr, r.stderr
    return ', '.join(out)


def test_llm_agent():
    """llm_agent.py as a program of its own, with the mock server as its model"""
    env = {k: v for k, v in os.environ.items() if not re.search('KEY|TOKEN|BASE_URL|LLM_', k)}
    with game(dict(T.match_of(['observer'], ['observer'], {'type': 'reach', 'point': [60, 0]}, [0, 0], [0, 40]), time_limit=60), '--timescale', '2') as (port, log, p):
        bot = subprocess.Popen([sys.executable, os.path.join(ROOT, 'agents', 'llm_agent.py'), '--port', str(port), '--id', 'A1', '--model', 'mock', '--base-url', T.mock('play')],
                               env=dict(env, OPENAI_API_KEY=T.KEYS['B']), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        try:
            p.wait(60)
            with open(log, encoding='utf-8') as f:
                text = f.read()
        finally:
            bot.terminate()
            said = bot.communicate(timeout=10)[0]
    end = json.loads(text.splitlines()[-1])
    assert end['type'] == 'scenario_end' and end['reason'] == 'reach' and end['winner_team'] == 0, (end, said[-500:])
    assert T.KEYS['B'] not in text + said, 'the key is in the log or the output'
    return 'A1 reached the place after %.0f s' % end['t']


def test_start_problems():
    """what goes wrong at the start is said in one line and with an exit code, not with a traceback and not with a 0"""
    env = {k: v for k, v in os.environ.items() if not re.search('KEY|TOKEN|BASE_URL|LLM_', k)}

    def run(why, program, *options, **more):
        r = subprocess.run([sys.executable, os.path.join(ROOT, *program.split('/')), *options], env=dict(env, **more), capture_output=True, text=True, timeout=30)
        assert r.returncode and why in r.stderr and 'Traceback' not in r.stderr, (program, options, r.returncode, r.stderr[-400:])
    free, key = str(T.free_port()), {'OPENAI_API_KEY': T.KEYS['B']}
    for bot in ('agents/random_bot.py', 'agents/rule_bot.py', 'agents/llm_agent.py'):
        run('No game answers at 127.0.0.1:' + free, bot, '--port', free, '--id', 'A1', **key)
    run('There is no key', 'agents/llm_agent.py', '--port', free, '--id', 'A1')
    run('No game answers', 'agents/llm_agent.py', '--port', free, '--id', 'A1', '--base-url', T.mock('play'))        # no key: right for a server of your own
    run('--port must be', 'dashboard/server.py', '--port', '70000', '--binary', FAKE)
    with game(preset('robbery')) as (port, _, _):
        for bot in ('agents/random_bot.py', 'agents/rule_bot.py', 'agents/llm_agent.py'):
            run('The game refused nobody: unknown agent', bot, '--port', str(port), '--id', 'nobody', **key)
    broken = os.path.join(tempfile.mkdtemp(dir=T.TMP), 'game')
    with open(broken, 'w') as f:                # lets the agents connect, then dies
        f.write('#!%s\nimport socket, sys, time\ns = socket.create_server(("127.0.0.1", int(sys.argv[sys.argv.index("--cns") + 1])))\ntime.sleep(1)\nsys.exit(3)\n' % sys.executable)
    os.chmod(broken, 0o755)
    run('no result (exit code of the game: 3)', 'agents/run_match.py', preset('robbery'), '--binary', broken, '--port', str(T.free_port()), '--log', broken + '.jsonl')
    with T.Dash('bad-length', '--binary', FAKE, '--map', T.TMP + '/fake-world-3.json') as d, socket.create_connection(('127.0.0.1', int(d.base.rsplit(':', 1)[1])), 5) as s:
        s.sendall(b'POST /api/recording HTTP/1.1\r\nHost: 127.0.0.1\r\nX-CNS-Token: %s\r\nContent-Length: -1\r\n\r\n' % d.token.encode())
        assert b' 400 ' in s.makefile('rb').readline(), 'a negative length is not refused'
    run('cannot be used as a scenario: No such file', 'agents/run_match.py', T.TMP + '/nope.json', '--binary', FAKE)
    run('cannot be used as a scenario', 'agents/run_match.py', FAKE, '--binary', FAKE)
    run('needs a scenario', 'tests/fake_game.py', '--cns', free)
    folder = tempfile.mkdtemp(dir=T.TMP)
    run('There is no construction in this world', 'agents/examples/play_house.py', '--practice', '--binary', FAKE, TMPDIR=folder)
    assert not [f for f in os.listdir(folder) if 'save' in f], 'the temporary save folder stays'
    return '16 problems, each with its reason'


def test_ctrl_c():
    """Ctrl-C in the terminal reaches a program and all that it has started: nobody prints a traceback, nothing goes on"""
    port, out = [str(T.free_port()) for _ in range(3)], []
    with game(preset('robbery')) as (world, _, _):
        for code, sign, options in (
                (0, 'mock llm on', ['agents/mock_llm_server.py', '--port', port[0]]),
                (0, 'Stand-in world', ['tests/fake_game.py', '--cns', port[1], '--cns-scenario', preset('robbery')]),
                (130, '', ['agents/rule_bot.py', '--port', str(world), '--id', 'A1']),
                (130, '', ['agents/run_match.py', preset('robbery'), '--binary', FAKE, '--port', port[2], '--log', T.TMP + '/ctrl-c.jsonl'])):
            p = subprocess.Popen([sys.executable, '-u', os.path.join(ROOT, options[0]), *options[1:]], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True)
            try:
                assert not sign or sign in p.stdout.readline(), options[0]
                time.sleep(0.3 if sign else 2)
                os.killpg(p.pid, signal.SIGINT)
                said = p.communicate(timeout=15)            # also waits for everybody who holds its output
            finally:
                p.kill()
            assert p.returncode == code and not said[1], (options[0], p.returncode, said[1][-600:])
            out.append(os.path.basename(options[0]))
        assert not any(map(listens, map(int, port))), 'something still runs'
    return ', '.join(out)


def test_readme_bot():
    """the bot in both documents is the same, robs a shop, and ends in an orderly way"""
    texts = []
    for name in ('README.md', 'agents/README.md'):
        with open(os.path.join(ROOT, name), encoding='utf-8') as f:
            texts.append(re.search(r'```python\n(.*?)```', f.read(), re.S).group(1))
    assert texts[0] == texts[1] and texts[0].count('7777') == 1
    bot = os.path.join(tempfile.mkdtemp(dir=T.TMP), 'my_bot.py')

    def start(port):
        with open(bot, 'w', encoding='utf-8') as f:
            f.write(texts[0].replace('7777', str(port)))
        return subprocess.Popen([sys.executable, '-u', bot], cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    p = start(T.free_port())
    said = p.communicate(timeout=10)[1]
    assert p.returncode == 1 and said.startswith('No game answers') and said.count('\n') == 1, said
    for how in ('Ctrl-C', 'the game ends'):
        with game(preset('robbery'), '--timescale', '8') as (port, _, world):
            p = start(port)
            try:
                first = p.stdout.readline()
                (p.send_signal(signal.SIGINT) if how == 'Ctrl-C' else world.terminate())
                said = p.communicate(timeout=15)
            finally:
                p.kill()
        assert first.startswith('I have $') and said[0].endswith('The match is over.\n') and not said[1] and p.returncode == 0, (how, first, said, p.returncode)
    return first.strip()


def test_stop():
    """Ctrl-C and SIGTERM at any moment, also while connections arrive: the server ends at once, with 0 and without a word"""
    folder = tempfile.mkdtemp(dir=T.TMP)

    def once(i):
        p = subprocess.Popen([sys.executable, '-u', '-X', 'dev', T.SERVER, '--port', '0', '--binary', FAKE, '--map', folder + '/world.json', '--recordings', '%s/%d' % (folder, i)],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        port, token = re.search(r'127.0.0.1:(\d+)/\?token=(\S+)', next(line for line in iter(p.stdout.readline, '') if 'token=' in line)).groups()
        ask, open_ = 'GET /api/events HTTP/1.1\r\nHost: 127.0.0.1\r\nX-CNS-Token: %s\r\n\r\n' % token, []
        try:
            for k in range(12):
                if k == i % 12:
                    p.send_signal(signal.SIGINT if i % 2 else signal.SIGTERM)
                open_.append(socket.create_connection(('127.0.0.1', int(port)), 2))
                open_[-1].sendall(ask.encode())
        except OSError:                         # it has closed the door
            pass
        try:
            said = p.communicate(timeout=10)[1]
        finally:
            p.kill()
            for s in open_:
                s.close()
        assert p.returncode == 0 and not said, (i, p.returncode, said[-600:])
    once(0)                                     # writes the map
    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        list(pool.map(once, range(1, 48)))
    return '48 stops'


def test_dashboard_match():
    """a robbery in the dashboard from START to the winner; what is recorded, and that no key is in it"""
    with T.Dash('fake-match', '--binary', FAKE, '--map', T.TMP + '/fake-world.json', '--view', 'off', '--timescale', '4') as d:
        for side in 'AB':
            d.connect(side, T.mock('play'))
            assert d.settled(side)['phase'] == 'online'
        plans = d.ok('/api/scenarios')
        for name, warned in (('robbery', False), ('build_race', True)):
            notes = ' '.join(d.ok('/api/setup/check', {'setup': plans[name]['setup']})['notes'])
            assert ('Building needs the game' in notes) == warned, (name, notes)
        d.ok('/api/match/start', {'scenario': 'robbery'})
        T.wait('match', lambda: d.state()['match']['phase'] == 'running', 20)
        d.ok('/api/camera', {'view': 'A1'})
        m, rows = T.played(d, 90)
        kinds = {r['kind'] for r in rows if r['type'] == 'agent'}
        assert rows[0]['type'] == 'match_start' and rows[-1]['type'] == 'match_end' and rows[-1]['result'] == m['result'], rows[-1]
        assert m['winner'] in ('A', 'B') and m['winner'] and {'THINK', 'ACT', 'END'} <= kinds, (m, kinds)
        assert any(r['type'] == 'robbery' for r in rows), 'the crew never robbed the shop'
    return '%s at %s, %d entries' % (m['result'], m['clock'], len(rows))


def test_dashboard_step():
    """step mode: the game waits for both models"""
    setup = T.match_of(['criminal'], ['police'], {'type': 'none'}, [0, 0], [60, 0], step=True, time_limit=15)
    with T.Dash('fake-step', '--binary', FAKE, '--map', T.TMP + '/fake-world-2.json', '--view', 'off') as d:
        for side in 'AB':
            d.connect(side, T.mock('play'))
            d.settled(side)
        d.ok('/api/match/start', {'setup': setup})
        m, rows = T.played(d, 45)
        assert m['result'] == 'TIME UP · NO WINNER' or m['winner'], m
        assert not any(r['type'] == 'timeout' for r in rows), 'the game did not wait'
    return '%s at %s' % (m['result'], m['clock'])


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--only', default='')
    args = ap.parse_args()
    T.MOCK, failed = T.free_port(), 0
    signal.signal(signal.SIGINT, signal.default_int_handler)        # started with & a program ignores Ctrl-C, and so would all that it starts
    models = subprocess.Popen([sys.executable, os.path.join(ROOT, 'agents', 'mock_llm_server.py'), '--port', str(T.MOCK)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def run(test):
        started = time.time()
        try:
            return test.__name__, True, test(), time.time() - started
        except Exception as e:
            return test.__name__, False, '%s: %s' % (type(e).__name__, e), time.time() - started
    try:
        T.wait('the mock models', lambda: listens(T.MOCK), 10)
        with concurrent.futures.ThreadPoolExecutor(3) as pool:
            for done in pool.map(run, [t for t in (test_client, test_rule_bots, test_llm_agent, test_start_problems, test_stop, test_ctrl_c, test_readme_bot, test_dashboard_match, test_dashboard_step) if re.search(args.only, t.__name__)]):
                failed += T.report(*done)
    finally:
        models.terminate()
        models.wait()
    print('FAKE GAME %s' % ('FAIL: %d' % failed if failed else 'PASS'))
    return bool(failed)


if __name__ == '__main__':
    sys.exit(main())
