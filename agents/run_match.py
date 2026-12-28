# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 gigabite20
"""A match without window or model: starts the game with a scenario and one rule bot for each agent, and prints the result.

    python3 agents/run_match.py scenarios/robbery.json --timescale 4"""
import json, os, socket, subprocess, sys, tempfile, time

from cns_client import run

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
GAME = os.environ.get('THE_BRO_GAME') or os.path.join(ROOT, 'game', 'THE-BRO-linux')


def main():
    import argparse
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('scenario')
    ap.add_argument('--binary', default=GAME, help='the game; THE_BRO_GAME in the environment does the same')
    ap.add_argument('--port', type=int, default=7777)
    ap.add_argument('--log', default=None)
    ap.add_argument('--token', default=None)
    ap.add_argument('--mode', default='realtime', choices=['realtime', 'step'])
    ap.add_argument('--timescale', default='1')
    ap.add_argument('--map', default='', help='where the map of the game is kept, else dashboard/world.json')
    args = ap.parse_args()
    if not os.path.isfile(args.binary):
        sys.exit('The game is not at %s. Say where it is with --binary, or with THE_BRO_GAME in the environment.' % args.binary)
    try:
        with open(args.scenario, encoding='utf-8') as f:
            scen = json.load(f)
        if not isinstance(scen, dict):
            raise ValueError('it is no JSON object')
    except (OSError, ValueError) as e:
        sys.exit('%s cannot be used as a scenario: %s' % (args.scenario, getattr(e, 'strerror', None) or e))
    folder = tempfile.TemporaryDirectory(prefix='cns-match-')
    if 'cars' in scen:                      # cars at the start of a team are a field of the dashboard: here they get their places
        sys.path.insert(0, os.path.join(ROOT, 'dashboard'))
        import setups
        setups.load_map(args.binary, args.map)
        scen = setups.for_game(setups.read(scen))
        args.scenario = os.path.join(folder.name, 'scenario.json')
        with open(args.scenario, 'w', encoding='utf-8') as f:
            json.dump(scen, f)
    agents = []
    for a in scen.get('agents', []):
        agents.append(a['id'])
    limit = int(scen.get('time_limit', 60)) + 5
    log = args.log or os.path.join(ROOT, 'logs', scen.get('name', 'match') + '.jsonl')
    cmd = [args.binary, '--seed', str(scen.get('seed', 1)), '--headless',
           '--cns', str(args.port), '--cns-scenario', args.scenario,
           '--seconds', str(limit), '--timescale', args.timescale,
           '--cns-log', log, '--cns-owner', str(os.getpid()), '--size', '640x480', '--fast']
    if args.mode == 'step':
        cmd += ['--cns-mode', 'step']
    if args.token:
        cmd += ['--cns-token', args.token]
    os.makedirs(os.path.dirname(os.path.abspath(log)), exist_ok=True)
    with socket.socket() as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(('127.0.0.1', args.port))
        except OSError as e:
            sys.exit('Port %d is not free (%s). Choose another one with --port.' % (args.port, e.strerror))
    if not agents:
        sys.exit('There are no agents in ' + args.scenario)
    said = tempfile.TemporaryFile('w+', errors='replace')
    game = subprocess.Popen(cmd, stdout=said, stderr=said, env=dict(os.environ, BRO_SAVE_DIR=folder.name))        # not in the player's saves
    procs = []
    try:
        for _ in range(300):
            if game.poll() is not None:     # no such scenario, port in use: an older log must not pass for the result
                said.seek(0)
                sys.exit('The game did not start: ' + (said.read().strip().split('\n')[-1] or 'exit code %d' % game.returncode))
            try:
                s = socket.create_connection(('127.0.0.1', args.port), timeout=0.2)
                s.close()
                break
            except OSError:
                time.sleep(0.1)
        for aid in agents:
            bot = [sys.executable, os.path.join(HERE, 'rule_bot.py'), '--host', '127.0.0.1',
                   '--port', str(args.port), '--id', aid]
            if args.token:
                bot += ['--token', args.token]
            procs.append(subprocess.Popen(bot, start_new_session=True))         # Ctrl-C reaches this program only, and it stops them
        game.wait(timeout=limit + 20)
    except subprocess.TimeoutExpired:
        print('The game did not end by itself and was closed.')
    finally:
        for p in [game] + procs:
            p.terminate()
            p.wait()
    end = None
    if os.path.exists(log):
        with open(log, encoding='utf-8') as f:
            end = next((r for r in map(json.loads, f) if r['type'] == 'scenario_end'), None)
    if not end:                             # it crashed or was closed: not a success for whoever called this program
        sys.exit('The match has no result (exit code of the game: %s); log: %s' % (game.returncode, log))
    print('Match finished: %s (%s); log: %s' % ('winner ' + end['winner'] if end['winner'] not in ('', 'none') else 'no winner', end['reason'], log))


if __name__ == '__main__':
    run(main)
