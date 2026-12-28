# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 gigabite20
"""Rule-based CNS bot for one agent: plays its role and the win condition of the match, or builds, without a model.

    python3 agents/rule_bot.py --port 7777 --id A1"""
import math, os, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from builder import AT_PLOT, AT_YARD                                                    # noqa: E402
from cns_client import CNSClient, WrongVersion                                          # noqa: E402
from cns_schema import CRIME, MATERIALS, VANS, cost, kind                               # noqa: E402

OUT = ('dead', 'escaped', 'arrested')


def dist(obs, spot):
    return math.hypot(spot[0] - obs['pos'][0], spot[-1] - obs['pos'][2])


def nearest(obs):
    """(suspect, distance): the nearest criminal of another team, or somebody else who is wanted"""
    found = [o for o in obs['others'] if o['state'] not in OUT and o['team'] != obs['team'] and (o['wanted'] or o['role'] in CRIME)]
    best = min(found, key=lambda o: dist(obs, o['pos']), default=None)
    return best, dist(obs, best['pos']) if best else 1e9


def travel(obs, spot, near=5, by_car=150):
    """on foot, or with a free car nearby when it is far; it waits when it is there"""
    far = dist(obs, spot)
    if far <= near:
        return ('exit_vehicle', {}) if obs['in_vehicle'] and near < 9 else ('wait', {})
    if obs['in_vehicle']:
        return 'drive_to', {'x': spot[0], 'z': spot[-1], 'speed': 14}
    cars = [v for v in obs['vehicles'] if not v['driver'] and dist(obs, v['pos']) < 40]
    if far > by_car and cars:
        return 'enter_vehicle', {'id': min(cars, key=lambda v: dist(obs, v['pos']))['id']}
    return 'go_to', {'x': spot[0], 'z': spot[-1], 'speed': 8}


def build(obs):
    """the next step for the building of the team, or None"""
    site = obs['construction']
    mine = [p for p in site['plots'] if p['team'] == obs['team']]
    job = next((p for p in mine if p['blueprint'] and not p['finished']), None)
    if not job:
        empty = [p for p in mine if not p['blueprint']]
        return ('build', {'plot': empty[0]['id'], 'blueprint': min(site['blueprints'], key=cost)}) if empty and site['blueprints'] else None
    crew = [o for o in obs['others'] if o['team'] == obs['team'] and o['state'] not in OUT]
    drives = obs['role'] == 'delivery_driver' or not any(o['role'] == 'delivery_driver' or o['role'] == 'worker' and o['id'] < obs['id'] for o in crew)
    left = {m: n - site['cargo'].get(m, 0) for m, n in job['needs'].items()}
    if obs['role'] == 'worker' and (not drives or not job['needs']):
        return 'assign_worker', {'plot': job['id']}
    if not drives or not job['needs']:
        return None
    if not (obs['in_vehicle'] and (site['cargo_room'] or site['cargo'])):
        if obs['in_vehicle']:
            return 'exit_vehicle', {}
        vans = [v for v in obs['vehicles'] if v['model'] in VANS and not v['driver']]
        if not vans:
            return None
        van = min(vans, key=lambda v: dist(obs, v['pos']))
        return ('enter_vehicle', {'id': van['id']}) if dist(obs, van['pos']) < 50 else ('go_to', {'x': van['pos'][0], 'z': van['pos'][1], 'speed': 8})
    if site.get('yard_dist', 1e9) <= AT_YARD and site['cargo_room']:
        for m, n in left.items():
            n = min(n, site['cargo_room'])
            if n > 0 and site['stock'].get(m):
                return ('load', {'material': m, 'count': min(n, site['stock'][m])}) if obs['vehicle_speed'] < 0.3 else ('wait', {})
            can = int(site['money'] // MATERIALS[m])
            if n > 0 and can:
                return 'buy_material', {'material': m, 'count': min(n, can)}
    if not any(site['cargo'].get(m) for m in job['needs']):
        return travel(obs, site['yard_pos'], AT_YARD) if 'yard_pos' in site else None
    if dist(obs, job['pos']) > AT_PLOT:
        return 'drive_to', {'x': job['pos'][0], 'z': job['pos'][1], 'speed': 14}
    return ('deliver', {'plot': job['id']}) if obs['vehicle_speed'] < 0.3 else ('wait', {})


def decide(obs, target=None):
    """(name of the action, its parameters). target: [x, z] where to go when the role has nothing to do"""
    if any(obs.get(s) for s in OUT):
        return 'wait', {}
    role, group, match = obs['role'], kind(obs['role']), obs.get('match') or {}
    goal = match.get('goal') if match.get('can_win') else None
    if 'construction' in obs and group == 'civil':
        step = build(obs)
        if step:
            return step
    enemy, far = nearest(obs)
    if group == 'law':
        if enemy and far <= 3.5:
            return 'arrest', {'target': enemy['id']}
        if goal:
            return travel(obs, goal)
        if enemy:
            return 'chase', {'target': enemy['id'], 'speed': 12 if obs['in_vehicle'] else 7}
        if obs['backups']:
            return travel(obs, obs['backups'][-1]['pos'])
    elif goal:
        return travel(obs, goal)
    elif group == 'crime':
        win, crimes = match.get('win', 'none'), match.get('crimes', True)
        if crimes and role != 'runner' and (win in ('cash', 'most_cash') or win in ('escape', 'none') and obs['cash'] <= 0):
            return ('rob', {}) if obs['robbing'] or obs['shop_dist'] < 8 else travel(obs, obs['shop'])
        if win == 'escape' and any(obs['escape']):
            return travel(obs, obs['escape'], near=0) if obs['in_vehicle'] or role == 'runner' else ('escape', {})
        rivals = [o for o in obs['others'] if o['team'] != obs['team'] and o['state'] not in OUT]
        if win == 'stop' and rivals and crimes:
            return 'attack', {'target': min(rivals, key=lambda o: dist(obs, o['pos']))['id']}
    elif enemy and role == 'shopkeeper':
        return ('hide', {}) if far < 6 else ('call_backup', {'target': enemy['id']}) if far < 25 else ('wait', {})
    elif enemy and far < 12:
        return 'flee_from', {'target': enemy['id'], 'speed': 8}
    elif enemy and role == 'witness' and far < 30:
        return 'call_backup', {'target': enemy['id']}
    return travel(obs, target) if target else ('wait', {})


def main():
    import argparse
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--host', default='127.0.0.1')
    ap.add_argument('--port', type=int, default=7777)
    ap.add_argument('--id', default='rule')
    ap.add_argument('--token', default=None)
    ap.add_argument('--target-x', type=float, default=None)
    ap.add_argument('--target-z', type=float, default=None)
    args = ap.parse_args()
    target = [args.target_x, args.target_z] if None not in (args.target_x, args.target_z) else None
    c = CNSClient(args.host, args.port, args.id, args.token)
    try:
        c.handshake()
        while True:
            action, params = decide(c.recv_obs(30), target)
            c.send_action(action, **params)
    except (WrongVersion, RuntimeError) as e:
        sys.exit(str(e))
    except (ConnectionError, OSError):
        pass
    finally:
        c.close()


if __name__ == '__main__':
    main()
