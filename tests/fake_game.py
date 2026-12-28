#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 gigabite20
"""A stand-in for THE BRO that speaks the CNS protocol, so that the agent kit and the dashboard can be tested without the game.

It takes the start options of the game (--cns, --cns-token, --cns-scenario, --cns-log, --cns-mode, --cns-hz, --timescale, --cns-owner,
--cns-places; others are ignored), checks messages by protocol/cns_schema.json, and plays a very small world: everybody moves in a
straight line, shops can be robbed, police arrest within 4 m, and a match ends by escape, arrest, reaching a place, or the time limit.
No walls, traffic, shooting, construction or picture. It is written from protocol/CNS_PROTOCOL.md and has no code of the game."""
import argparse, json, math, os, socket, sys, threading, time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, 'agents'), os.path.join(ROOT, 'dashboard')]
import demo_map                                                                         # noqa: E402
from cns_schema import ACTIONS, ALIASES, S, VERSION, WINS, kind                         # noqa: E402

WORLD = demo_map.world()
PLACES = {p['name'].upper(): [p['x'], p['z']] for p in WORLD['places']}
SHOPS = [[p['x'], p['z']] for p in WORLD['places'] if p['kind'] == 'shop']
MOVES = {'go_to': 'go', 'drive_to': 'drive', 'escape': 'go', 'chase': 'chase', 'arrest': 'chase', 'follow': 'follow', 'flee_from': 'flee', 'enter_vehicle': 'enter'}


def spot(value):
    return list(PLACES[value.upper()]) if isinstance(value, str) else [float(value[0]), float(value[1])]


class Agent:
    def __init__(self, spec, team, pos):
        self.id, self.role, self.team, self.team_name, self.pos = spec['id'], ALIASES.get(spec['role'], spec['role']), team, spec['team'], pos
        self.kind = kind(self.role)
        self.order, self.intent, self.ended, self.action = {}, 'none', '', ''
        self.cash = self.heat = self.progress = 0
        self.wanted, self.out, self.car = False, '', None
        self.sock, self.answered = None, True

    def send(self, row):
        try:
            self.sock.sendall((json.dumps(row) + '\n').encode())
        except (OSError, AttributeError):
            self.sock = None

    def over(self, why):
        self.order, self.intent, self.ended = {}, 'none', why


class Game:
    def __init__(self, args):
        with open(args.cns_scenario, encoding='utf-8') as f:
            raw = json.load(f)
        self.args, self.lock, self.time, self.done = args, threading.RLock(), 0, False
        self.heard = threading.Condition(self.lock)
        self.log = open(args.cns_log or os.devnull, 'w', encoding='utf-8')
        self.win = raw.get('win') or {'type': 'escape'}
        self.limit = raw.get('time_limit', 600)
        self.crimes = raw.get('crimes', WINS[self.win['type']]['crimes'])
        self.exit = spot(raw['escape_point']) if raw.get('escape_point') else None
        self.robbed, self.says, self.backups, self.agents, names = {}, [], [], {}, []
        starts = {t['name']: spot(t['start']) for t in raw.get('teams', ()) if t.get('start')}
        for n, a in enumerate(raw['agents']):
            if a['team'] not in names:
                names.append(a['team'])
            starts.setdefault(a['team'], spot(a.get('spawn', [0, 0])))
            pos = spot(a['spawn']) if 'spawn' in a else [starts[a['team']][0] + 2 * n, starts[a['team']][1]]
            self.agents[a['id']] = Agent(a, names.index(a['team']), pos)
        self.names = (names + ['', ''])[:2]
        self.cars = [{'id': n, 'model': v.get('model', 'sedan'), 'pos': spot(v['spawn']), 'name': v.get('id', ''), 'team': v.get('team', ''), 'driver': ''} for n, v in enumerate(raw.get('vehicles', ()), 1)]
        self.write('server_start', protocol='cns', cns_version=VERSION, crimes=self.crimes)
        for a in self.agents.values():
            self.write('spawn', a.id, role=a.role, team=a.team_name, team_id=a.team, ped=0)

    def write(self, what, who='', **more):
        self.log.write(json.dumps(dict({'t': round(self.time, 2), 'type': what, 'id': who}, **more)) + '\n')
        self.log.flush()

    # ---- connections

    def client(self, sock):
        lines = sock.makefile(encoding='utf-8', errors='replace')
        try:
            hello = json.loads(lines.readline() or 'null')
            if not isinstance(hello, dict) or hello.get('hello') != 'cns':
                answer = {'ok': False, 'error': 'bad handshake'}
            elif self.args.cns_token and hello.get('token') != self.args.cns_token:
                answer = {'ok': False, 'error': 'bad token'}
            elif hello.get('cns_version', VERSION) != VERSION:
                answer = {'ok': False, 'error': 'wrong cns version', 'cns_version': VERSION}
            elif hello.get('spectator'):
                answer = {'ok': True, 'spectator': True, 'cns_version': VERSION}
            elif hello.get('agent_id') not in self.agents:
                answer = {'ok': False, 'error': 'unknown agent'}
            else:
                a = self.agents[hello['agent_id']]
                answer = {'ok': True, 'agent': a.id, 'role': a.role, 'team': a.team_name, 'cns_version': VERSION}
            sock.sendall((json.dumps(answer) + '\n').encode())
            if not answer['ok']:
                return
            if answer.get('spectator'):
                for line in lines:
                    sock.sendall((json.dumps({'ok': True, 'camera': json.loads(line).get('camera')}) + '\n').encode())
                return
            with self.lock:
                a.sock = sock
                self.write('connect', a.id, tick=round(self.time * 60))
                if self.args.cns_mode == 'step':            # the others may be waited for already: this one must not wait for the next step
                    a.answered = False
                    a.send({'obs': self.observation(a)})
            for line in lines:
                with self.lock:
                    self.message(a, line)
        except (OSError, ValueError):
            pass
        finally:
            sock.close()

    def message(self, a, line):
        try:
            act = json.loads(line)
        except ValueError:
            act = None
        error = self.problem(a, act)
        a.answered = True
        self.heard.notify_all()
        if error:
            self.write('error', a.id, error=error)
            return a.send({'ok': False, 'error': error})
        name = act['action']
        if name == 'continue':
            return None
        self.write('action_ok', a.id, action=name)
        a.action = name
        a.send({'ok': True, 'action': name})
        if name == 'say':
            self.says.append({'id': a.id, 'text': act['text'], 't': round(self.time, 2)})
        elif name == 'call_backup':
            self.backups.append({'from': a.id, 'target': act.get('target', ''), 'pos': a.pos[:], 't': round(self.time, 2)})
        elif name in ('wait', 'stop', 'exit_vehicle'):
            if name == 'exit_vehicle' and a.car:
                a.car['driver'], a.car = '', None
            a.over('')
        elif name in MOVES or name == 'rob':
            a.order, a.intent, a.ended = act, MOVES.get(name, 'none'), ''
        return None

    def problem(self, a, act):
        """why an order is refused, by the rules of the schema; '' when it is fine"""
        if not isinstance(act, dict):
            return 'not a json object'
        if not act.get('action'):
            return 'missing action'
        rule = ACTIONS.get(act['action']) if isinstance(act['action'], str) else None
        if not rule:
            return 'unknown action'
        if act['action'] == 'continue':
            return ''
        if a.out:
            return 'agent is not active'
        if rule['roles'] != 'all' and a.role not in rule['roles']:
            return rule['role_error']
        for name, p in rule['params'].items():
            value = act.get(name)
            if value is None:
                if p.get('required'):
                    return rule.get('needs') or p.get('error', 'bad parameter')
            elif p['type'] == 'number':
                if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                    return p.get('error', 'bad parameter')
                if not p.get('clamp') and not p.get('min', value) <= value <= p.get('max', value):
                    return p.get('error', 'bad parameter')
            elif p['type'] in ('id', 'text') and not isinstance(value, str):
                return p.get('error', 'bad parameter')
        if act.get('target') and act['target'] not in self.agents:
            return 'unknown target'
        if act['action'] == 'rob' and not self.crimes:
            return 'crimes are off in this match'
        if act['action'] == 'rob' and not 0 <= self.shop(a.pos)[1] <= 8:
            return 'no shop nearby'
        if act['action'] == 'escape' and not self.exit:
            return 'no escape point'
        return ''

    # ---- the little world

    def shop(self, pos):
        """(place, distance) of the nearest shop with money"""
        left = [s for s in SHOPS if self.time - self.robbed.get(tuple(s), -999) > S['limits']['shop_closed_s']]
        return min(((s, math.dist(s, pos)) for s in left), key=lambda x: x[1], default=([0, 0], -1))

    def step(self, a, seconds):
        order, name = a.order, a.order.get('action')
        if name == 'rob':
            place, far = self.shop(a.pos)
            if far < 0 or far > 8:
                return a.over('')
            a.progress += seconds / 5
            if a.progress >= 1:
                a.cash, a.progress, self.robbed[tuple(place)] = a.cash + 300, 0, self.time
                a.wanted, a.heat = True, min(5, a.heat + 1)
                self.write('crime', a.id, crime='robbery')
                self.write('robbery', a.id, shop=SHOPS.index(place), cash=300)
                a.over('')
            return None
        a.progress = 0
        if not order:
            return None
        other = self.agents.get(order.get('target', ''))
        if name in ('chase', 'arrest') and not other:
            other = min((o for o in self.agents.values() if self.suspect(a, o)), key=lambda o: math.dist(o.pos, a.pos), default=None)
        if name == 'enter_vehicle':
            car = next((c for c in self.cars if c['id'] == order.get('id') and not c['driver']), None)
            goal = car and car['pos']
        elif name in ('go_to', 'drive_to'):
            goal = PLACES.get(str(order.get('location')).upper()) or ([order['x'], order['z']] if 'x' in order and 'z' in order else other and other.pos)
        else:
            goal = self.exit if name == 'escape' else other and other.pos
        if not goal or name in ('chase', 'arrest', 'follow') and other.out:
            return a.over('target is out' if other else '')
        far, way = math.dist(goal, a.pos), min(max(order.get('speed', 6), 1), 16 if a.car else 7) * seconds
        if name == 'flee_from':
            a.pos = [p + (p - g) / max(far, 1) * way for p, g in zip(a.pos, goal)]
        elif name == 'follow' and far < 10:
            pass
        elif far <= way:
            a.pos = list(goal)
        else:
            a.pos = [p + (g - p) / far * way for p, g in zip(a.pos, goal)]
        if a.car:
            a.car['pos'] = a.pos[:]
        if name in ('chase', 'arrest') and self.suspect(a, other) and math.dist(a.pos, other.pos) <= 4:
            other.out = other.action = 'arrested'
            other.over('arrested')
            self.write('arrest', a.id, target=other.id)
            a.over('arrested the target')
        elif name == 'enter_vehicle' and math.dist(a.pos, goal) < 3:
            car['driver'], a.car = a.id, car
            a.over('')
        elif name in ('go_to', 'drive_to') and a.pos == list(goal):
            a.over('arrived')
        return None

    @staticmethod
    def suspect(a, o):
        return a.kind == 'law' and o.team != a.team and not o.out and (o.kind == 'crime' or o.wanted)

    def end(self):
        """(reason, number of the winner) when the match is over, else None"""
        teams = [[a for a in self.agents.values() if a.team == t] for t in (0, 1)]
        if self.win['type'] == 'escape':
            for a in self.agents.values():
                if a.kind == 'crime' and not a.out and self.exit and math.dist(a.pos, self.exit) < 5:
                    a.out = a.action = 'escaped'
                    self.write('escape', a.id)
            for t in (0, 1):
                crew = [a for a in teams[t] if a.kind == 'crime']
                if crew and all(a.out for a in crew):
                    return ('escaped', t) if any(a.out == 'escaped' for a in crew) else ('arrested', 1 - t)
        if self.win['type'] == 'reach':
            for t in (0, 1):
                if any(math.dist(a.pos, spot(self.win['point'])) <= self.win.get('radius', 8) for a in teams[t]):
                    return 'reach', t
        return ('time_limit', -1) if self.time >= self.limit else None

    # ---- what an agent is told

    def observation(self, a):
        place, far = self.shop(a.pos)
        flat = lambda p: [round(p[0], 1), round(p[1], 1)]                               # noqa: E731
        near = sorted((math.dist((p['x'], p['z']), a.pos), p['name'], p) for p in WORLD['places'] if p['kind'] not in ('city', 'town'))
        region = min((p for p in WORLD['places'] if p['kind'] in ('city', 'town')), key=lambda p: math.dist((p['x'], p['z']), a.pos))
        match = {'win': self.win['type'], 'can_win': True, 'crimes': self.crimes, 'scores': [0, 0], 'time_left': round(self.limit - self.time)}
        if self.win['type'] == 'reach':
            goal = spot(self.win['point'])
            match.update(goal=flat(goal), goal_dist=round(math.dist(goal, a.pos)))
        return {
            'id': a.id, 'team': a.team, 'team_name': a.team_name, 'role': a.role, 'pos': [round(a.pos[0], 1), 0, round(a.pos[1], 1)], 'health': 100, 'weapon': 0, 'ammo': 0,
            'action': a.action, 'robbing': a.order.get('action') == 'rob', 'rob_progress': round(a.progress, 2), 'arrested': a.out == 'arrested', 'escaped': a.out == 'escaped', 'dead': False,
            'wanted': a.wanted, 'cash': a.cash, 'heat': a.heat, 'tick': round(self.time * 60), 'time': round(self.time, 2), 'target': [0, 0], 'has_target': bool(a.order),
            'escape': flat(self.exit or [0, 0]), 'step': self.args.cns_mode == 'step', 'shop': flat(place), 'shop_dist': round(far, 1), 'in_vehicle': bool(a.car),
            'vehicle': a.car['id'] if a.car else -1, 'vehicle_speed': 0, 'vehicle_damage': 0, 'intent': a.intent, 'intent_target': a.order.get('target', ''), 'ended': a.ended,
            'blocked': 0, 'hiding': False, 'riding': False, 'area': region['name'], 'street': '',
            'places': [{'name': n, 'kind': p['kind'], 'pos': [p['x'], p['z']], 'dist': round(d)} for d, n, p in near[:8] if d < 300], 'match': match,
            'others': [{'id': o.id, 'team': o.team, 'role': o.role, 'wanted': o.wanted, 'pos': flat(o.pos), 'state': o.out or 'active', 'vehicle': o.car['id'] if o.car else -1}
                       for o in self.agents.values() if o is not a and math.dist(o.pos, a.pos) < 150],
            'vehicles': [{'id': c['id'], 'model': c['model'], 'pos': flat(c['pos']), 'speed': 0, 'damage': 0, 'occupancy': int(bool(c['driver'])), 'seats': 4, 'driver': c['driver'], 'name': c['name'],
                          'cargo_room': S['cargo_vans'].get(c['model'], 0), 'cargo': {}} for c in self.cars if c['team'] == a.team_name or math.dist(c['pos'], a.pos) < 100][:8],
            'says': [s for s in self.says if s['id'] != a.id and self.time - s['t'] < 6], 'backups': [b for b in self.backups if b['from'] != a.id and self.time - b['t'] < 15],
            'nearby_stops': [], 'next_departures': [], 'locations': []}

    def play(self):
        seconds = 1 / self.args.cns_hz
        while not self.done:
            began = time.monotonic()
            with self.lock:
                self.time += seconds
                for a in self.agents.values():
                    if not a.out:
                        self.step(a, seconds)
                self.done = self.end()
                for a in self.agents.values():
                    if a.sock:
                        a.answered = False
                        a.send({'obs': self.observation(a)})
                if self.args.cns_mode == 'step':
                    late = time.monotonic() + self.args.cns_step_timeout
                    while any(a.sock and not a.answered for a in self.agents.values()) and time.monotonic() < late:
                        self.heard.wait(0.1)
            if self.args.cns_owner:
                os.kill(self.args.cns_owner, 0)             # an OSError when the dashboard is gone: then this ends too
            time.sleep(max(0.001, seconds / self.args.timescale - (time.monotonic() - began)) if self.args.cns_mode != 'step' else 0.001)
        reason, winner = self.done
        self.write('scenario_end', winner=self.names[winner] if winner >= 0 else '', winner_team=winner, scores=[0, 0], reason=reason)
        time.sleep(0.3)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter, allow_abbrev=False)
    ap.add_argument('--cns', type=int, default=7777)
    for name in ('--cns-token', '--cns-scenario', '--cns-log', '--cns-places'):
        ap.add_argument(name, default='')
    ap.add_argument('--cns-mode', default='realtime')
    ap.add_argument('--cns-hz', type=float, default=2)
    ap.add_argument('--cns-step-timeout', type=float, default=2)
    ap.add_argument('--cns-owner', type=int, default=0)
    ap.add_argument('--timescale', type=float, default=1)
    args = ap.parse_known_args()[0]
    if args.cns_places:
        with open(args.cns_places, 'w', encoding='utf-8') as f:
            json.dump(WORLD, f)
        return
    if not os.path.isfile(args.cns_scenario):
        sys.exit('The stand-in world needs a scenario, for example: --cns-scenario scenarios/robbery.json')
    game = Game(args)
    server = socket.create_server(('127.0.0.1', args.cns))

    def accept():
        while True:
            threading.Thread(target=game.client, args=(server.accept()[0],), daemon=True).start()
    threading.Thread(target=accept, daemon=True).start()
    try:
        print('Stand-in world on 127.0.0.1:%d. Stop it with Ctrl-C.' % args.cns, flush=True)
        game.play()
    except (OSError, KeyboardInterrupt):        # Ctrl-C ends the match like a closed window
        pass


if __name__ == '__main__':
    main()
