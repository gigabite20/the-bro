# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 gigabite20
"""How a team builds: what it knows about its plots, and the steps of a unit that brings material or works.

Works     one for each team (agents/team.py), fed with the "construction" part of the observations"""
import math

from cns_schema import BLUEPRINTS, MATERIALS, NO_MATERIAL, RULES, STAGES, VANS, cost, pieces

AT_YARD = RULES['yard_reach'] - 2       # near enough to buy and load
AT_PLOT = RULES['zone_radius'] - 0.6    # near enough to unload
WINS = ('build_first', 'most_built')
JAM_S = 40              # a van that a driver of the team left in a jam is tried again after this time
RULES_TEXT = (
    'Building: build {plot,blueprint} (starts a building on an empty plot of yours) | deliver {plot} (whole trips: takes a cargo van, buys at the '
    'builder\'s yard what the plot still needs, loads, drives there and unloads, until it has everything) | assign_worker {plot} (a unit with the role '
    'worker goes there and builds) | hire_worker {plot} ($%d) | buy_material {material,count} | load {material,count}. '
    'Only cargo vans carry material, other cars are of no use for it. A stage starts when its material is on the plot, and only grows while workers are there; three at a plot are the most.' % RULES['worker_price'])


def flat(a, b):
    return math.hypot(a[0] - b[0], a[-1] - b[-1])


def count(rows):
    """wood 4, bricks 10"""
    return ', '.join('%s %d' % kv for kv in rows.items() if kv[1])


class Works:
    def __init__(self, team):
        self.team, self.number = team, -1       # number of the team in the game
        self.site, self.t = {}, -1              # the newest construction part of an observation; when that was
        self.jams = {}                          # van -> (when a driver of this team last had to leave it, how often)
        self.planned = -9                       # when a building was started or a worker hired

    def look(self, obs):
        if 'construction' not in obs:
            return
        self.number = obs['team']
        if obs['time'] >= self.t:
            self.site, self.t = obs['construction'], obs['time']

    # -- what there is

    @property
    def vans(self):
        """{id: row} of the cargo vans that this team can use: its own, wherever they stand, and strange ones that somebody sees now"""
        return {i: v for i, v in self.team.cars.items() if v['model'] in VANS and (self.team.owns(v) or self.team.now - v['t'] < 3)}

    def plot(self, number):
        return next((p for p in self.site.get('plots', ()) if p['id'] == number), None)

    def mine(self):
        return [p for p in self.site.get('plots', ()) if p['team'] in (self.number, -1)]

    def open(self):
        """buildings of this team that are not finished"""
        return [p for p in self.mine() if p['blueprint'] and not p['finished']]

    def missing(self, plot, but=None):
        """{material: pieces} that nobody brings yet; but: the pilot who asks, whose own van does not count"""
        left = dict(plot['needs'])
        for p in self.team.pilots.values():
            order = p.order or {}
            if p is but or p.out or not p.obs or order.get('action') != 'deliver' or order.get('plot') != plot['id']:
                continue
            for m, n in p.obs.get('construction', {}).get('cargo', {}).items():
                left[m] = left.get(m, 0) - n
        return {m: n for m, n in left.items() if n > 0}

    def trip(self, pilot, plot):
        """{material: pieces} for one trip with the van of this unit, what the next stage needs first"""
        own = pilot.obs['construction']
        left, out = self.missing(plot, pilot), {}
        for _, v in self.idle(pilot):                       # somebody will bring that
            left = {m: n - v['cargo'].get(m, 0) for m, n in left.items() if n > v['cargo'].get(m, 0)}
        room = own['cargo_room'] + sum(min(n, left.get(m, 0)) for m, n in own['cargo'].items())        # what the plot does not need stays in the van and takes room
        for row in BLUEPRINTS[plot['blueprint']]['materials'][plot['stage']:]:
            for m, n in zip(MATERIALS, row):
                n = min(n, left.get(m, 0) - out.get(m, 0), room - sum(out.values()))
                if n > 0:
                    out[m] = out.get(m, 0) + n
        return out

    def coming(self, plot):
        """{material: pieces} that are in vans on their way to this plot"""
        left = self.missing(plot)
        return {m: n - left.get(m, 0) for m, n in plot['needs'].items() if n > left.get(m, 0)}

    def use_for(self, pilot, but=None):
        """the open plot that needs most of the load of this unit, or None. What other vans bring does not count, as in deliver: or two plots send it to each other for ever"""
        cargo, fits = pilot.obs['construction']['cargo'], {}
        for p in self.open():
            left = self.missing(p, pilot)
            fits[p['id']] = sum(min(n, left.get(m, 0)) for m, n in cargo.items())
        return max((p for p in self.open() if p['id'] != but and fits[p['id']]), key=lambda p: fits[p['id']], default=None)

    # -- decisions without a model

    def start(self):
        """the order that starts the next building, or None"""
        if not self.site or any(self.missing(p) for p in self.open()) or self.open() and self.team.win == 'build_first':
            return None
        free = [p for p in self.mine() if not p['blueprint']]
        if not free or not self.site['blueprints']:
            return None
        money = self.site['money'] + sum(n * MATERIALS[m] for m, n in self.site['stock'].items())
        can = [b for b in self.site['blueprints'] if cost(b) <= money]
        if not can:
            if self.open() or any(p['finished'] for p in self.mine()):
                return None
            can = [min(self.site['blueprints'], key=cost)]             # a part of a building also counts
        name = min(can, key=lambda b: BLUEPRINTS[b]['work']) if self.team.win == 'build_first' else max(can, key=cost)
        return {'action': 'build', 'plot': min(free, key=lambda p: p['dist'])['id'], 'blueprint': name}

    def hire(self):
        """the order that hires one more worker, when money is left after the material, or None"""
        jobs = self.open()
        if not jobs or self.site['workers'] >= RULES['team_workers']:
            return None
        bill = sum(max(0, n - self.site['stock'].get(m, 0)) * MATERIALS[m] for p in jobs for m, n in p['needs'].items())
        agents = sum(p.role == 'worker' and not p.out for p in self.team.pilots.values())
        if self.site['money'] - bill < RULES['worker_price'] or self.site['workers'] + max(0, agents - 1) >= RULES['plot_workers'] * len(jobs):
            return None
        return {'action': 'hire_worker', 'plot': min(jobs, key=lambda p: p['workers'])['id']} if min(p['workers'] for p in jobs) < RULES['plot_workers'] else None

    def duty(self, pilot):
        """what a unit does for the building when nobody has told it anything: an order, or None"""
        o, now = pilot.obs, self.team.now
        if 'construction' not in o or not self.site:
            return None
        if now - self.planned > 1.5 and not pilot.asked:
            plan = self.start() or self.hire()
            if plan and pilot.avoid.get((plan['action'], plan['plot']), 0) < o['time']:
                self.planned = now
                pilot.asked.append(plan)
                pilot.events.append(('auto', '%s(%s)' % (plan['action'], ', '.join(str(v) for k, v in plan.items() if k != 'action'))))
        ok = lambda what, p: pilot.avoid.get((what, p['id']), 0) < o['time']                    # noqa: E731
        order, jobs = pilot.order or {}, self.open()
        hauls = [p for p in jobs if self.missing(p, pilot) and ok('deliver', p)]
        if order.get('action') == 'deliver' and any(p['id'] == order.get('plot') for p in hauls) and o['construction']['cargo']:
            return order                                    # not with a full van to something else
        others = sum((p.order or {}).get('action') == 'deliver' for p in self.team.pilots.values() if p is not pilot and not p.out)
        if pilot.role == 'worker' and (others or not hauls):
            here = order.get('plot') if order.get('action') == 'assign_worker' else None
            hands = [p for p in jobs if ok('assign_worker', p) and (p['id'] == here or p['waits_for'] not in NO_MATERIAL and p['workers'] < RULES['plot_workers'])]
            if hands:
                return {'action': 'assign_worker', 'plot': here if any(p['id'] == here for p in hands) else min(hands, key=lambda p: (p['workers'], p['dist']))['id']}
        if hauls:
            load = self.use_for(pilot)
            here = [p for p in hauls if p is load] or [p for p in hauls if p['id'] == order.get('plot')] or hauls
            return {'action': 'deliver', 'plot': here[0]['id']}
        return None

    def complete(self, order):
        """small models leave out what is clear: which plot, which building"""
        name, jobs = order['action'], self.open()
        if name not in ('deliver', 'assign_worker', 'hire_worker', 'build') or not self.site or self.plot(order.get('plot')) and (name != 'build' or 'blueprint' in order):
            return order
        if name == 'build':
            pick = [p for p in self.mine() if not p['blueprint'] and p['id'] == order.get('plot', p['id'])]
        elif name == 'deliver':
            pick = [p for p in jobs if self.missing(p)] or jobs
        else:
            pick = sorted(jobs, key=lambda p: p['workers'])
        if 'plot' in order and len(self.mine()) > 1 and not self.plot(order['plot']) or not pick:
            return order                                    # a number that is wrong is told, unless there is only one plot
        plan = dict(order, plot=pick[0]['id'])
        if name == 'build' and 'blueprint' not in plan and self.start():
            plan['blueprint'] = self.start()['blueprint']
        return plan

    # -- the steps of an order. They return the next command, or end the order

    def van(self, pilot):
        """(command that gets the unit a cargo van, or None when it sits in one, is there a van at all)"""
        o, own = pilot.obs, pilot.obs['construction']
        if o['in_vehicle']:
            return (None, True) if own['cargo_room'] or own['cargo'] else ({'action': 'exit_vehicle'}, True)
        if pilot.ended() in ('the vehicle is gone', 'the vehicle is taken') and pilot.sent['action'] == 'enter_vehicle':
            pilot.avoid['enter_vehicle', pilot.sent['id']] = o['time'] + 30
        if pilot.sent and pilot.sent['action'] == 'enter_vehicle' and o['intent'] == 'enter':
            return pilot.sent, True
        taken = {p.sent['id'] for p in self.team.pilots.values() if p is not pilot and not p.out and p.sent and p.sent['action'] == 'enter_vehicle'}
        free = [v for v in self.vans.values() if self.team.free(v, pilot) and v['id'] not in taken]
        own_side = [v for v in free if self.team.owns(v)]
        if not own_side and not free:
            return None, False
        left = self.waiting(pilot)
        v = left if left and left['id'] not in taken else min(own_side or free, key=lambda v: flat(v['pos'], o['pos']))
        if flat(v['pos'], o['pos']) > 50:
            return pilot.go(v['pos']), True
        return {'action': 'enter_vehicle', 'id': v['id']}, True

    def idle(self, pilot):
        """[(metres, van)] of the vans of this team that stand somewhere without a driver, with a load that an open plot still needs. Mostly they were left in a
        jam; to buy the same again costs the money for the roof. One that was left three times will not get out and does not count"""
        o, need = pilot.obs, [self.missing(p, pilot) for p in self.open()]
        rows = [(flat(v['pos'], o['pos']), v) for i, v in self.vans.items() if (self.team.owns(v) or i in self.jams) and i != o['vehicle'] and self.jams.get(i, (0, 0))[1] < 3
                and not (v['driver'] or v['occupancy'] or v['speed'] >= 3 or v['damage'] >= 700)
                and any(sum(min(n, left.get(m, 0)) for m, n in (v.get('cargo') or {}).items()) >= 4 for left in need)]
        return sorted((r for r in rows if r[0] < 300), key=lambda r: r[0])

    def waiting(self, pilot):
        """the nearest of them that can be tried now, or None"""
        return next((v for _, v in self.idle(pilot) if self.team.now - self.jams.get(v['id'], (-99, 0))[0] > JAM_S and self.team.free(v, pilot)), None)

    def at_yard(self, pilot):
        """command that brings the unit to the yard and lets its van stop there, None when it is there"""
        o, own = pilot.obs, pilot.obs['construction']
        if own.get('yard_dist', 1e9) > AT_YARD:
            return pilot.travel(own['yard_pos'], car=False) if 'yard_pos' in own else None
        return {'action': 'wait'} if o['in_vehicle'] and o['vehicle_speed'] > 0.3 else None

    def fetch(self, pilot, plot):
        """what to buy or load next for this trip, None when the van has all it can get"""
        own = pilot.obs['construction']
        for m, n in self.trip(pilot, plot).items():
            n = min(n - own['cargo'].get(m, 0), own['cargo_room'])          # a van that is full of later stages takes nothing more
            waits, can = own['stock'].get(m, 0), int((own['money'] + pilot.obs['cash']) // MATERIALS[m])
            if n > 0 and waits:
                return {'action': 'load', 'material': m, 'count': min(n, waits)}
            if n > 0 and can:
                return {'action': 'buy_material', 'material': m, 'count': min(n, can)}
        return None

    def deliver(self, pilot, number):
        o, own, plot = pilot.obs, pilot.obs['construction'], self.plot(number)
        if not plot:
            return pilot.finish('there is no plot %s in this match' % number, False)
        if plot['finished']:
            return pilot.finish('the building is finished')
        if not plot['blueprint']:
            return pilot.finish('nothing is being built there: build first', False)
        left = self.missing(plot, pilot)
        if not left:
            return pilot.finish('the plot has all its material' if not plot['needs'] else 'the rest is on its way')
        sent = pilot.sent or {}
        if not o['in_vehicle'] and sent.get('action') == 'drive_to' and pilot.ended() == 'arrived' and flat(plot['pos'], (sent['x'], sent['z'])) < 1:
            return {'action': 'deliver', 'plot': number}    # the road ended before the plot: the van stands there, the driver has walked the rest
        get, found = self.van(pilot)
        if not found:
            return pilot.finish('no free cargo van here (%s)' % ', '.join(VANS), False)
        if get:
            return get
        useful = any(left.get(m) for m in own['cargo'])
        if not useful and o['vehicle_speed'] < 3 and self.waiting(pilot):
            return {'action': 'exit_vehicle'}               # and then into the one that is loaded, see van
        if own['cargo'] and not useful:                     # this load is for somewhere else, or for nothing
            other = self.use_for(pilot, number)
            if other:
                pilot.note('%s goes to plot %d, plot %d needs none of it' % (count(own['cargo']), other['id'], number))
                pilot.order['plot'] = other['id']
                return self.deliver(pilot, other['id'])
            if not own['cargo_room']:                       # it helps nobody: another van
                pilot.avoid['enter_vehicle', o['vehicle']] = o['time'] + 120
                return {'action': 'exit_vehicle'}
        if own.get('yard_dist', 1e9) <= AT_YARD or not useful:
            more = self.fetch(pilot, plot)
            if more:
                return self.at_yard(pilot) or more
            if not useful and self.idle(pilot):
                return {'action': 'wait'}                   # until the one that is stuck can be tried again
            if not useful:
                return pilot.finish('no money left for material', False)
        if flat(plot['pos'], o['pos']) > AT_PLOT or o['intent'] == 'drive':
            return pilot.travel(plot['pos'], car=False)
        if o['vehicle_speed'] > 0.3:
            return {'action': 'wait'}
        return {'action': 'deliver', 'plot': number}

    def supply(self, pilot, act):
        """buy_material and load as a model orders them, but only as much as there is money, stock and room for: (command, None), or (None, why it is over)"""
        own, what, m = pilot.obs['construction'], act['action'], act.get('material')
        if m not in MATERIALS and (what == 'buy_material' or m):
            return act, None                                # the game says what is wrong
        money = own['money'] + pilot.obs['cash']
        if what == 'buy_material':
            can = int(money // MATERIALS[m])
            return (dict(act, count=max(1, min(int(act.get('count', 1)), can))), None) if can else (None, 'no money left for ' + m)
        if own['cargo_room'] <= 0:
            to = self.use_for(pilot)
            return None, 'the van is full (%s)%s' % (count(own['cargo']), ': deliver to plot %d' % to['id'] if to else '')
        want = min(int(act.get('count') or own['cargo_room']), own['cargo_room'])
        waits = own['stock'].get(m, 0) if m else sum(own['stock'].values())
        if waits:
            return (dict(act, count=min(want, waits)) if m else act), None
        if not m:
            job = next((p for p in self.open() if self.missing(p, pilot)), None)
            more = self.fetch(pilot, job) if job else None
            return more, None if more else 'nothing is waiting at the yard'
        can = min(want, int(money // MATERIALS[m]))
        return ({'action': 'buy_material', 'material': m, 'count': can}, None) if can else (None, 'nothing to load and no money left for ' + m)

    # -- for the model

    def phase(self):
        """what the team has to do now, in words"""
        jobs = self.open()
        if not jobs:
            done = sum(p['finished'] for p in self.mine())
            return ('%d finished: ' % done if done else '') + 'start the next building'
        p = jobs[0]
        what = 'bring %s' % count(self.missing(p)) if self.missing(p) else 'finish the work, more hands make it faster'
        return 'plot %d, %s, %d of 4 stages: %s' % (p['id'], p['blueprint'], p['stage'], what)

    def lines(self):
        """the block BUILDING of the prompt"""
        c = self.site
        out = ['BUILDING: money $%d, builder\'s yard at %s%s, hired workers %d of %d' % (
            c['money'], '%.0f,%.0f' % tuple(c['yard_pos']) if 'yard_pos' in c else 'none near', ', bought and waiting there: ' + count(c['stock']) if c['stock'] else '',
            c['workers'], RULES['team_workers'])]
        for p in c['plots']:
            who = 'yours' if p['team'] == self.number else 'free' if p['team'] < 0 else 'other team'
            text = 'plot %d at %.0f,%.0f (%s): ' % (p['id'], *p['pos'], who)
            if not p['blueprint']:
                text += 'empty'
            elif p['finished']:
                text += p['blueprint'] + ' FINISHED'
            else:
                text += '%s, %s, %d%%' % (p['blueprint'], '%d of 4 stages (%s)' % (p['stage'], STAGES[p['stage']]) if p['stage'] else 'no stage yet', p['progress'] * 100)
                if who != 'other team':
                    coming = count(self.coming(p))
                    text += ', still needs %s%s, %d worker%s there%s%s' % (
                        count(self.missing(p)) or 'nothing', ' (on its way: %s)' % coming if coming else '', p['workers'], '' if p['workers'] == 1 else 's', ' (no room for more)' if p['workers'] >= RULES['plot_workers'] else '',
                        ', WAITS FOR ' + p['waits_for'].upper() if p['waits_for'] else '')
            out.append(text)
        out.append('You may build: ' + ' | '.join('%s ($%d: %s)' % (b, cost(b), count(pieces(b))) for b in c['blueprints']))
        return out
