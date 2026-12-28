#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 gigabite20
"""End-to-end tests of the dashboard: whole matches through the real server and the real game, with agents/mock_llm_server.py as models.

    python3 tests/test_matrix.py [--only expression] [--out folder]      every kind of match to its result, 5 to 10 minutes
    python3 tests/test_matrix.py --soak 60 [--out folder]                one server plays matches back to back for 60 minutes

Each recording is replayed afterwards and must come to the same result, with the same check values. All presets, roles, win
conditions, team sizes and modes must be covered: a new one without a match here is a failure. --out writes the tables.
All of it needs the game and is skipped when that is not there."""
import argparse, collections, concurrent.futures, json, os, re, shutil, statistics, subprocess, sys, threading, time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(os.path.dirname(HERE), 'dashboard')]
import setups                                                                           # noqa: E402
import test_dashboard as T                                                              # noqa: E402
from setups import STREET                                                               # noqa: E402
from test_dashboard import GAME, KEYS, ROOT, Dash, match_of, mock, wait                 # noqa: E402

WON = r'WINNER: TEAM [AB] · .+'
DRAW = r'TIME UP · NO WINNER'
NEAR = [-130, -110]                          # 140 m from STREET
SIGHT = [-268, -20]                          # 95 m from STREET, on the same footpath: the two soon see each other
TRIP = {'type': 'deliver', 'pickup': [-268, -140], 'drop': [-268, -190], 'count': 2, 'radius': 12, 'team': 'team_a'}
SITE = {'blueprints': ['garage'], 'money': 4000, 'workers': 2}


def own(setup, **models):
    """characters with a model of their own: A2='play'"""
    for a in setup['agents']:
        if a['id'] in models:
            a['model'] = {'provider': 'custom', 'base_url': mock(models[a['id']]), 'model': 'mock'}
    return setup


# name: (preset or function that makes a setup, models of both teams, speed of the game, result, reason, options)
def cells():
    crime = ('main', 'criminal', 'robber', 'gang', 'runner')
    ends = {'escaped', 'arrested'}
    return {
        'robbery preset': dict(play='robbery', reasons=ends, video=True),
        'chase preset': dict(play='chase', speed=2, reasons=ends),
        'free roam preset': dict(play='free_roam', speed=8, result=DRAW, reasons={'time_limit'}),
        'build race preset': dict(play='build_race', speed=3, reasons={'build_first'}),
        'city builders preset': dict(play='city_builders', speed=8, result=WON + '|' + DRAW, reasons={'time_limit'}, seconds=900),
        'stop, 1v1': dict(play=lambda: match_of(['gang'], ['robber'], {'type': 'stop'}, STREET, SIGHT, traffic_safe=True), speed=2, reasons={'stopped'}),
        'survive, 1v8, own model': dict(play=lambda: own(match_of(['runner'], ['police'] * 5 + ['gang', 'worker', 'tourist'], {'type': 'survive', 'time': 25, 'team': 'team_a'},
                                                                 'PINEFORD', 'WESTHAVEN'), B8='valid'), result=r'WINNER: TEAM A · .+', reasons={'survive'}, models=('valid', 'play')),
        'deliver, 3v3': dict(play=lambda: match_of(['taxi_driver', 'delivery_driver', 'worker'], ['police', 'tourist', 'civilian'], TRIP, STREET, 'CITY HOSPITAL', traffic_safe=True),
                             result=r'WINNER: TEAM A · .+', reasons={'deliver'}),
        'most cash, 5v5, often refused': dict(play=lambda: match_of(crime, crime[::-1], {'type': 'most_cash'}, STREET, NEAR, time_limit=150, traffic_safe=True), speed=2,
                                              result=WON + '|' + DRAW, reasons={'time_limit', 'nobody_left'}, models=('play-busy', 'play-busy')),
        'cash, 2v2, one team': dict(play=lambda: match_of(['robber', 'main'], ['police', 'witness'], {'type': 'cash', 'amount': 200, 'team': 'team_a'}, STREET, 'CITY HOSPITAL',
                                                          time_limit=150, traffic_safe=True), speed=2, reasons={'cash', 'time_limit', 'nobody_left'}),
        'race, 2v2, video': dict(play=lambda: match_of(['taxi_driver', 'main'], ['delivery_driver', 'tourist'], {'type': 'race', 'points': [[-268, -140], [-268, -190], STREET]},
                                                       STREET, STREET, traffic_safe=True), speed=2, reasons={'race'}, video=True),
        'reach, 1v1, slow answers': dict(play=lambda: match_of(['tourist'], ['observer'], {'type': 'reach', 'point': 'SHOP 4'}, STREET, 'CITY HOSPITAL', traffic_safe=True),
                                         reasons={'reach'}, models=('play-slow', 'play-slow')),
        'robbery, step mode, slow answers': dict(play=lambda: match_of(['criminal', 'robber'], ['police', 'police'], {'type': 'escape'}, STREET, NEAR, time_limit=60, step=True,
                                                                       escape_point=[-316, 183], traffic_safe=True), result=WON + '|' + DRAW, reasons=ends | {'time_limit'},
                                                 models=('play-slow', 'play'), seconds=280),
        'escape, 3v3, few tokens': dict(play=lambda: match_of(['criminal', 'robber', 'gang'], ['police'] * 3, {'type': 'escape'}, STREET, NEAR, escape_point=[-316, 183], traffic_safe=True),
                                        reasons=ends | {'nobody_left'}, models=('play-limited', 'play-limited')),
        'all roles, 7v7': dict(play=lambda: match_of(list(setups.ROLES)[:7], list(setups.ROLES)[7:], {'type': 'none'}, STREET, NEAR, time_limit=60, traffic_safe=True), speed=2,
                               result=DRAW, reasons={'time_limit'}, options=('--max-players', '14')),
        'own models, 2v2': dict(play=lambda: own(match_of(['criminal', 'gang'], ['police', 'police'], {'type': 'stop'}, STREET, NEAR), A1='play', A2='play-busy', B1='play', B2='play-slow'),
                                reasons={'stopped'}, models=('valid', 'valid')),
        'police of the game': dict(play=lambda: match_of(['criminal', 'robber'], ['civilian', 'shopkeeper'], {'type': 'cash', 'amount': 5000, 'team': 'team_a'}, STREET, 'CITY HOSPITAL',
                                                         time_limit=120, game_police=True, traffic_safe=True), speed=2, reasons={'time_limit', 'stopped', 'cash'}, officers=True),
        'build, step mode': dict(play=lambda: match_of(['worker'], ['worker', 'worker'], {'type': 'build_first'}, None, None, time_limit=400, step=True, construction=SITE,
                                                       traffic_safe=True), reasons={'build_first', 'time_limit'}, seconds=280),
        'most built, 1v1': dict(play=lambda: match_of(['worker'], ['delivery_driver'], {'type': 'most_built'}, None, None, time_limit=120, construction=SITE, traffic_safe=True),
                                speed=3, result=WON + '|' + DRAW, reasons={'time_limit'}, models=('play-sloppy', 'play')),
        'saved, new server, loaded': dict(play=lambda: match_of(['runner'], ['civilian', 'tourist'], {'type': 'race', 'points': [[-268, -140], [-268, -190]]}, STREET, STREET, title='My own race',
                                                                tasks=['Win the race.', ''], traffic_safe=True), reasons={'race'}, save=True),
    }


def replay(path):
    """the recording again, without models: (states that agree, all states, its scenario_end)"""
    again = path + '.again'
    p = subprocess.run([GAME, '--headless', '--fast', '--size', '320x180', '--cns-replay', path, '--cns-log', again, '--save-inputs', os.devnull],
                       env=dict(os.environ, BRO_SAVE_DIR=os.path.dirname(path)), capture_output=True, text=True, timeout=900)      # that of a match of 15 minutes needs 5 on a busy computer
    said = re.search(r'replay: (\d+) of (\d+) states', p.stderr)
    assert p.returncode == 0 and (said or 'too short' in p.stderr), (p.returncode, p.stderr[-400:])
    with open(again, encoding='utf-8') as f:
        end = next((r for r in map(json.loads, f) if r['type'] == 'scenario_end'), None)
    return (*(map(int, said.groups()) if said else (0, 0)), end)


def play(name, cell):
    """one match: a row of the table"""
    folder, models = re.sub(r'\W+', '-', name), cell.get('models', ('play', 'play'))
    options = ['--timescale', str(cell.get('speed', 1)), *cell.get('options', ()), *(() if cell.get('video') else ('--view', 'off'))]
    if '--max-players' in options:
        setups.MAX_PLAYERS = 14
    setup = cell['play'] if isinstance(cell['play'], str) else {k: v for k, v in cell['play']().items() if v is not None}
    what = {'scenario': setup}
    if cell.get('save'):
        with Dash(folder + '-first', *options) as d:
            what = {'scenario': d.ok('/api/setup/save', {'setup': setup, 'title': setup['title']})['name']}
            options += ['--scenarios', d.folder + '/scenarios']
    elif not isinstance(setup, str):
        what = {'setup': dict(setup, teams=[{k: v for k, v in t.items() if v is not None} for t in setup['teams']])}
    with Dash(folder, *options) as d:
        if cell.get('save'):
            found = d.ok('/api/scenarios')[what['scenario']]['setup']
            assert found['title'] == setup['title'].upper() and found['tasks'] == setup['tasks'], found
        for side, mode in zip('AB', models):
            d.connect(side, mock(mode))
        for a in setup['agents'] if isinstance(setup, dict) else ():
            if 'model' in a:
                d.connect(a['id'][0], a['model']['base_url'], 'custom', KEYS['own'], a['id'])
        for side in 'AB':
            assert d.settled(side)['phase'] == 'online', d.state()['teams'][side]
            wait('own models', lambda: all(m['phase'] == 'online' for m in d.state()['teams'][side]['own'].values()), 20)
        d.ok('/api/match/start', dict(what, video=bool(cell.get('video'))))
        wait('match', lambda: d.state()['match']['phase'] in ('running', 'ended'), 60)
        started = time.time()
        m, rows = T.played(d, cell.get('seconds', 200))
        took = time.time() - started
        assert not os.listdir(d.folder + '/tmp'), 'temporary files left'
        path = d.folder + '/rec/match_0001.jsonl'
        assert not cell.get('video') or os.path.getsize(path[:-5] + 'mp4') > 50000, 'no video'
    end = next(r for r in rows if r['type'] == 'scenario_end')
    assert re.fullmatch(cell.get('result', WON), m['result']) and end['reason'] in cell['reasons'], (m['result'], end)
    assert rows[-1]['type'] == 'match_end' and rows[-1]['result'] == m['result'], rows[-1]
    players = [a for a in rows[0]['scenario']['agents'] if setups.side_of(a['id'])]
    did = {r.get('unit') for r in rows if r['type'] == 'agent' and r['kind'] in ('ACT', 'AUTO')}
    assert {a['id'] for a in players} <= did, 'did nothing: %s' % sorted({a['id'] for a in players} - did)
    assert not cell.get('officers') or any(r['type'] == 'arrest' and r['id'].startswith('cop') for r in rows), 'the police of the game arrested nobody'
    started = time.time()
    same, states, again = replay(path)
    again_took = time.time() - started
    assert same == states and (states or end['t'] < 5) and again and {k: again[k] for k in ('winner', 'reason', 'scores')} == {k: end[k] for k in ('winner', 'reason', 'scores')}, (same, states, again, end)
    count = [sum(setups.side_of(a['id']) == s for a in players) for s in 'AB']
    return {'name': name, 'size': '%dv%d' % tuple(count), 'win': rows[0]['scenario']['win']['type'], 'roles': sorted({a['role'] for a in rows[0]['scenario']['agents']}),
            'mode': 'step' if rows[0]['scenario']['step'] else 'realtime', 'models': ' v '.join(models) + (' + own' if any('model' in a for a in players) else ''),
            'preset': setup if isinstance(setup, str) else '', 'result': m['result'], 'reason': end['reason'], 'clock': m['clock'], 'took': round(took), 'states': '%d/%d in %d s' % (same, states, again_took)}


def missing(done):
    """what no match has covered"""
    have = lambda k: {r[k] for r in done}                                       # noqa: E731
    gaps = [('preset', {f[:-5] for f in os.listdir(setups.PRESETS)} - have('preset')), ('win condition', set(setups.WINS) - have('win')),
            ('role', set(setups.ROLES) - {x for r in done for x in r['roles']}), ('size', {'1v1', '3v3', '5v5', '1v8'} - have('size')),
            ('mode', {'step', 'realtime'} - have('mode')), ('models', {'play', 'play-busy', 'play-slow', 'play-limited', 'play-sloppy'} - {m for r in done for m in re.split(' v | [+] ', r['models'])}),
            ('models', {'own'} - {m for r in done for m in re.split(' v | [+] ', r['models'])})]
    return ['no match with the %s %s' % (what, ', '.join(sorted(gap))) for what, gap in gaps if gap]


def matrix(only, out):
    jobs = {n: c for n, c in cells().items() if re.search(only or '', n)}
    if not jobs:
        sys.exit('No match has a name like "%s". There are: %s' % (only, ', '.join(cells())))
    done, lines = [], ['| Match | Teams | Win condition | Mode | Models | Result | In the match | Played in | Replay: equal states | |', '|' + ' --- |' * 10]

    def one(name):
        try:
            return name, play(name, jobs[name]), ''
        except Exception as e:
            return name, None, '%s: %s' % (type(e).__name__, str(e)[:700])
    # long ones first, so that nothing is left alone at the end; four games at the same time
    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        for f in concurrent.futures.as_completed([pool.submit(one, n) for n in sorted(jobs, key=lambda n: -jobs[n].get('seconds', 200) + ('builders' in n) * -99)]):
            name, r, error = f.result()
            if r:
                done.append(r)
                print('PASS %-34s %-4s %-28s %s, played in %d s, replay %s' % (name, r['size'], r['result'], r['clock'], r['took'], r['states']), flush=True)
                lines.append('| %s | %s | %s | %s | %s | %s (%s) | %s | %d s | %s | PASS |' % (
                    name, r['size'], r['win'], r['mode'], r['models'], r['result'], r['reason'], r['clock'], r['took'], r['states']))
            else:
                print('FAIL %-34s %s' % (name, error), flush=True)
                lines.append('| %s | | | | | %s | | | | FAIL |' % (name, error.replace('|', '/').replace('\n', ' ')[:200]))
    gaps = [] if only else missing(done)
    for g in gaps:
        print('FAIL', g)
    failed = len(jobs) - len(done) + len(gaps)
    print('MATRIX %s: %d of %d matches' % ('FAIL' if failed else 'PASS', len(done), len(jobs)))
    if out:
        os.makedirs(out, exist_ok=True)
        with open(os.path.join(out, 'matrix.md'), 'w', encoding='utf-8') as f:
            f.write('# Test matrix, %s\n\n%d of %d matches pass. Each was played by the mock models through the server and the game, and its recording was replayed.\n\n%s\n' % (
                time.strftime('%Y-%m-%d'), len(done), len(jobs), '\n'.join(lines + ['', *gaps])))
    return bool(failed)


# ---- the soak

def measure(pid):
    """(MB of memory, threads, open files) of a process"""
    try:
        with open('/proc/%d/status' % pid) as f:
            s = dict(re.findall(r'^(VmRSS|Threads):\s+(\d+)', f.read(), re.M))
        return int(s['VmRSS']) / 1024, int(s['Threads']), len(os.listdir('/proc/%d/fd' % pid))
    except (OSError, KeyError):
        return None


def monitor():
    """what the monitor does: On, Standby, Suspend or Off; '' where that cannot be asked"""
    if not shutil.which('xset'):
        return ''
    said = re.search(r'Monitor is (?:in )?(\w+)', subprocess.run(['xset', 'q'], capture_output=True, text=True).stdout)
    return said.group(1) if said else ''


def soak(minutes, out):
    """matches back to back in one server, as the owner plays them: normal speed, live view, video"""
    crime = ['criminal', 'robber', 'gang', 'main', 'runner']
    plays = [{'scenario': 'robbery'}, {'setup': match_of(crime, ['police'] * 5, {'type': 'stop'}, STREET, NEAR, traffic_safe=True)}, {'scenario': 'chase'}, {'scenario': 'build_race'},
             {'setup': match_of(['robber', 'criminal'], ['gang', 'main'], {'type': 'most_cash'}, STREET, NEAR, time_limit=90, traffic_safe=True, game_police=True)},
             {'setup': match_of(['criminal', 'gang'], ['police', 'police'], {'type': 'escape'}, STREET, NEAR, time_limit=60, step=True, escape_point=[-316, 183], traffic_safe=True)}]
    modes = [('play', 'play'), ('play-busy', 'play'), ('play-limited', 'play-limited'), ('play', 'play-slow')]
    matches, server, game, slow, stop, problems = [], [], [], [], threading.Event(), []
    clocks = collections.defaultdict(list)          # number of the match -> (real time, its clock, monitor) every 5 s
    with Dash('soak') as d:
        begin = time.time()

        def watch():
            while not stop.wait(5):
                at = time.time() - begin
                try:
                    asked = time.time()
                    m = d.state()['match']
                    slow.append(time.time() - asked)
                    if m['phase'] == 'running':
                        clocks[len(matches)].append((asked, 60 * int(m['clock'][:-3]) + int(m['clock'][-2:]), monitor()))
                    if slow[-1] > 3:
                        problems.append('the server took %.1f s to answer at %d min' % (slow[-1], at / 60))
                except Exception as e:
                    problems.append('no answer of the server at %d min: %s' % (at / 60, e))
                server.append((at, measure(d.proc.pid)))
                for pid in T.games(d):
                    game.append((at, len(matches), measure(pid)))
        threading.Thread(target=watch, daemon=True).start()
        while time.time() - begin < minutes * 60:
            n = len(matches)
            for side, mode in zip('AB', modes[n // 3 % len(modes)]):
                d.connect(side, mock(mode))
                assert d.settled(side)['phase'] == 'online'
            started = time.time()
            d.ok('/api/match/start', dict(plays[n % len(plays)], video=True))
            name = d.state()['match']['name']
            m = wait('end of match %d' % (n + 1), lambda: (m := d.state()['match'])['phase'] == 'ended' and m, 700)
            path = '%s/rec/%s' % (d.folder, name)
            with open(path + '.jsonl', encoding='utf-8') as f:
                rows = [json.loads(line) for line in f]
            row = {'match': name, 'title': m['title'], 'result': m['result'], 'clock': m['clock'], 'took': round(time.time() - started), 'lines': len(rows),
                   'video_kB': os.path.getsize(path + '.mp4') // 1024 if os.path.exists(path + '.mp4') else 0}
            if rows[-1]['type'] != 'match_end' or 'GAME' in m['result'] or 'FAILED' in m['result'] or row['video_kB'] < 50:
                problems.append('%s: %s' % (name, row))
            seen = clocks[n]
            row['speed'] = (seen[-1][1] - seen[0][1]) / (seen[-1][0] - seen[0][0]) if len(seen) > 3 else 0
            row['dark'] = sum(s not in ('On', '') for _, _, s in seen) / max(1, len(seen))
            waits = plays[n % len(plays)].get('setup', {}).get('step')
            if len(seen) > 6 and not waits and row['speed'] < 0.85:
                problems.append('%s: %.2f of real time, monitor off for %d %% of the match' % (name, row['speed'], 100 * row['dark']))
            matches.append(row)
            print('%5.1f min  %s  %-10s %-30s %s  %d lines, video %d kB, server %.0f MB, speed %.2f, monitor off %d %%' % (
                (time.time() - begin) / 60, name, m['title'], m['result'], m['clock'], len(rows), row['video_kB'], (measure(d.proc.pid) or [0])[0], row['speed'], 100 * row['dark']), flush=True)
            os.path.exists(path + '.mp4') and os.remove(path + '.mp4')         # an hour of video has no place in /tmp
            if n % 5 == 4:
                same, states, _ = replay(path + '.jsonl')
                if same != states:
                    problems.append('%s: only %d of %d states of the replay are equal' % (name, same, states))
        stop.set()
        left = os.listdir(d.folder + '/tmp')
        if left:
            problems.append('temporary files left: %s' % left)
    rows = [(t, x) for t, x in server if x]
    part = max(1, len(rows) // 6)
    first, last = ([statistics.median(x[i] for _, x in some) for i in range(3)] for some in (rows[part:2 * part], rows[-part:]))      # after the warm-up, and at the end
    if last[0] - first[0] > max(15, first[0] * 0.15) or last[1] > first[1] + 3 or last[2] > first[2] + 5:
        problems.append('the server grows: %.0f MB, %d threads, %d files at first; %.0f MB, %d, %d at the end' % (*first, *last))
    peaks = collections.defaultdict(float)
    for _, n, x in game:
        if x:
            peaks[n] = max(peaks[n], x[0])
    text = ['# Soak test, %s' % time.strftime('%Y-%m-%d'), '', '%d matches in %.0f minutes with one server, normal speed, live view and video on. %s' % (
        len(matches), (time.time() - begin) / 60, 'No problems.' if not problems else '%d PROBLEMS.' % len(problems)), '',
        '| | after the warm-up | at the end |', '| --- | --- | --- |', '| memory of the server | %.1f MB | %.1f MB |' % (first[0], last[0]), '| threads | %d | %d |' % (first[1], last[1]),
        '| open files | %d | %d |' % (first[2], last[2]), '', 'Longest answer of the server: %.2f s. Memory of the game: %.0f to %.0f MB at most in each match.' % (
            max(slow), min(peaks.values()), max(peaks.values())), '', *('- ' + p for p in problems), '',
        '| Match | Scenario | Result | In the match | Took | Lines | Video | Speed | Monitor off |', '| --- | --- | --- | --- | --- | --- | --- | --- | --- |',
        *('| %s | %s | %s | %s | %d s | %d | %d kB | %s | %d %% |' % (*(r[k] for k in ('match', 'title', 'result', 'clock', 'took', 'lines', 'video_kB')),
                                                                     '%.2f' % r['speed'] if r['speed'] else 'short', 100 * r['dark']) for r in matches),
        '', 'Speed: game time in real time; less than 1 in step mode, where the game waits for the models.']
    print('\n'.join(text[2:12 + len(problems)]))
    print('SOAK %s' % ('FAIL' if problems else 'PASS'))
    if out:
        os.makedirs(out, exist_ok=True)
        with open(os.path.join(out, 'soak.md'), 'w', encoding='utf-8') as f:
            f.write('\n'.join(text) + '\n')
    return bool(problems)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--only', help='only the matches whose name fits this expression')
    ap.add_argument('--soak', type=float, metavar='MINUTES')
    ap.add_argument('--out', help='folder for matrix.md or soak.md')
    args = ap.parse_args()
    if not T.HAS_GAME:
        print('SKIP the whole test: it needs the game, which is not at %s' % os.path.relpath(GAME, ROOT))
        return 0
    problem = setups.load_map(GAME, T.TMP + '/world.json')
    assert not problem, problem
    T.MOCK = T.free_port()
    models = subprocess.Popen([sys.executable, os.path.join(ROOT, 'agents', 'mock_llm_server.py'), '--port', str(T.MOCK)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        time.sleep(0.5)
        return soak(args.soak, args.out) if args.soak else matrix(args.only, args.out)
    finally:
        models.terminate()
        models.wait()


if __name__ == '__main__':
    sys.exit(main())
