# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 gigabite20
"""A team of CNS agents that is led by one model. Nothing in here talks to a network.

Team      what the team knows together: whom it saw where, shops robbed, how far it is, and the prompt for its planner
Pilot     one unit: carries out its order step by step, and does the work of its role when it has none, so that a team
          goes on while its model thinks or is not allowed to answer
"""
import collections, json, math, random, re, threading

import builder
from cns_schema import ACTIONS, ADVICE, ALIASES, BLUEPRINTS, CONSTRUCTION, CRIME, MATERIALS, VANS, WINS, kind

ORDERS = tuple(a for a in ACTIONS if a != 'continue')
UNASKED = ('stop', 'fire', 'equip', 'aim', 'board_transport', 'ride_to', 'alight')      # understood, but not offered: attack and wait do it, or it is rarely of use
RIDES = ('board_transport', 'ride_to', 'alight')     # by train, bus or ferry: possible, but not offered to a model
SIDE_JOBS = ('say', 'call_backup', 'equip', 'build', 'hire_worker')      # done at once, beside what the unit is doing
LASTING = ('follow', 'chase')                       # a model's order that a unit comes back to after everything else, until it gets another way to go
BESIDE = ('enter_vehicle', 'exit_vehicle', 'wait', 'stop', 'hide', 'aim', 'fire', 'arrest')      # done in between: afterwards it goes on with that
ONE_DOES = ('build', 'say', 'call_backup', 'hire_worker', 'buy_material', 'load', 'enter_vehicle', 'equip')    # given to a whole team, one unit does it
CRIMES = ('rob', 'attack', 'fire')                  # police may shoot
OUT = ('arrested', 'escaped', 'dead')
OVER = OUT + ('out of play',)                       # somebody else: the game only said that the target is not active
HOLD_S = {'wait': 15, 'stop': 15, 'hide': 40, 'aim': 10}      # how long a unit keeps still for an order of its model
KNOWN_S = 20            # a place where somebody was seen is good for this long, older ones are only searched
SEARCH_S = 100         # a place that was searched is left alone for this long
FOLLOW_V = 11           # m/s on foot when following: faster than the 10 of somebody who explores; near them the game stops by itself
CAR_WALK = 50           # a free car this near is worth the way when the goal is far
STICK = 0.6             # what a unit goes for counts as this much nearer, or it would turn back and forth between two
TRIES, TRIES_S = 2, 60  # an order that failed so often in this time is not carried out again
SAID_S = 150            # a line that was said is not said again for this long
SEEN_M = 40             # so near a place counts as seen
PROMPT_MAX = 6000       # characters; about 1500 tokens. Usual are 2500 to 3500

_OFFERS = (             # what a planner may order, in this order
    'go_to {x,z}', 'rob (goes to the nearest shop with money and robs it)', 'escape (goes to the escape point and leaves)',
    'chase {target} (police arrest as soon as they are in reach)', 'arrest {target}', 'follow {target}', 'flee_from {target}', 'attack {target}',
    'enter_vehicle {id} (walks to it)', 'drive_to {x,z}', 'exit_vehicle', 'hide', 'wait', 'call_backup {target}', 'say {text}')


def rules(crimes=True):
    """what every prompt begins with; in a match without crimes the model does not even hear of them"""
    return (
        'You lead a team in a city game. Your units carry out orders by themselves: they walk, drive, %s until it is done or you '
        'give another order, so order only what should change. Reply with one JSON object and nothing else: '
        '{"plan":"<one short sentence for the spectators: what the team does now and why>","orders":{"<unit id, each once>":{"action":"<name>", ...}, ...}}\n'
        'Actions: %s. Optional "speed" in m/s: on foot up to 12, usual 10; in a car up to 35. x is east, z is south, in metres.\n'
        'Leave out units that should go on: follow and chase last until that unit gets another order. Police act only against criminals and wanted people of other teams.%s') % (
            'chase and rob' if crimes else 'chase and follow', ' | '.join(o for o in _OFFERS if crimes or o.split()[0] not in CRIMES),
            '' if crimes else ' There are no crimes in this match: no robbery, no shots, no car with somebody in it.')


RULES = rules()
HOW = {         # small models steer by coordinates when nobody tells them that one order does it all
    'rob': 'The order rob does all of it: the way to the shop, by car when it is far, and the robbery. Do not drive there with coordinates. '
           'A shop pays once and makes the robber wanted: one unit for each shop.',
    'escape': 'The order escape does all of it, by car when one is near.',
    'pursue': 'The order chase follows them, also by car, and arrests as soon as they are in reach.',
    'build': 'The order deliver does whole trips, assign_worker the building. Do not drive there with coordinates.',
    'follow': 'The order follow keeps at them, also by car, until you give another one.',
    'explore': 'Send units to places that nobody has seen. With say a unit tells once what is new there, by its name; other lines are left out.',
}
NUMBERS = {'one': 1, 'two': 2, 'three': 3, 'four': 4, 'five': 5, 'all': 10}


def flat(a, b):
    """distance of two points on the ground; a position [x, y, z] counts as [x, z]"""
    return math.hypot(a[0] - b[0], a[-1] - b[-1])


def at(p):
    return '%.0f,%.0f' % (p[0], p[-1])


def show(act):
    """go_to(-316,-180) or chase(A2)"""
    inner = act.get('place') or act.get('target', act.get('id', at((act['x'], act['z'])) if 'x' in act and 'z' in act else act.get('plot', act.get('material', ''))))
    return '%s(%s)' % (act['action'], inner) if inner != '' else act['action']


def plain(word):
    """a name as people type it: Team_Hire and "team hire" are the same"""
    return re.sub(r'[\s_\-.#:]+', ' ', str(word)).strip().lower().removeprefix('the ')


def wanted_of(task):
    """follow or chase, when that is what the owner's task is about, else ''"""
    text = re.sub(r"\b(not|never|n't)\s+\w+", '', (task or '').lower())
    return 'follow' if re.search(r'\b(follow|tail|shadow|escort|accompany|stay (close|near|with|behind))', text) else \
        'chase' if re.search(r'\b(chas(e|ing)|hunt|catch|pursue|track (them )?down)', text) else ''


def shops_asked(task):
    """how many shops the owner's task wants robbed before anything else, 0 when it says nothing of the kind"""
    text = (task or '').lower()
    m = re.search(r'\b(\d+|%s)\s+(?:\w+\s+)?(?:shops?|stores?)\b' % '|'.join(NUMBERS), text)
    if not re.search(r'\b(rob|robbing|steal|loot|heist|shops?|stores?|cash|money)\b', text):
        return 0
    return max(1, int(m.group(1)) if m and m.group(1).isdigit() else NUMBERS.get(m.group(1), 1) if m else 1)


# ---- what the team knows

class Team:
    def __init__(self, info, side, name='', win=''):
        self.info, self.side, self.name, self.win_text = info, side, name, win
        self.win = info['win']['type']
        self.task, self.own_tasks = '', {}
        self.now, self.limit = 0, info.get('time_limit') or 0
        self.seen = {}           # id -> dict(t, pos, by, role, wanted, state, vehicle) of those who are not on this side
        self.robbed = []         # (time, unit, [x, z], cash)
        self.pilots = {}
        self.places, self.searched = [], {}         # points to look for somebody; number of a point -> when somebody was there
        self.crimes = info.get('crimes', WINS[self.win]['crimes'])
        self.cars = {}           # id -> row of an observation and "t": the cars of this team wherever they are, others while somebody sees them
        self.sights = {}         # name -> (kind, [x, z]): places to explore, from the map of the client and from observations
        self.visited = {}        # name -> (when, who) was there last
        self.said = []           # (time, unit, text) of what this team said
        self.lock = threading.RLock()       # units and planner work at the same time
        self.works = builder.Works(self)
        self.builds = self.win in builder.WINS or self.win == 'none' and bool(info.get('construction'))      # building is what it is about

    # -- from observations

    def look(self, obs):
        """take in one observation; returns the ids of suspects or enemies that were not known, or not there"""
        self.now, new = max(self.now, obs['time']), []
        self.look_around(obs)
        self.works.look(obs)
        for o in obs['others']:
            if o['team'] == obs['team']:
                continue
            old = self.seen.get(o['id'])
            row = {'t': obs['time'], 'pos': o['pos'], 'by': obs['id'], 'role': o['role'], 'wanted': o['wanted'], 'state': o['state'],
                   'vehicle': o.get('vehicle', -1), 'team': o['team']}
            if o['state'] in OVER and old and old['state'] not in OVER or self.hostile(row) and self.fresh_news(old, row):
                new.append(o['id'])
            row['told'] = row['pos'] if new[-1:] == [o['id']] else (old or row).get('told', row['pos'])
            self.seen[o['id']] = row
        for b in obs['backups']:
            old = self.seen.get(b['target'])
            if not b['target'] or b['target'] in self.pilots or old and (old['t'] >= b['t'] or old['state'] in OVER):
                continue
            row = dict(old or {'role': 'suspect', 'state': 'active', 'vehicle': -1, 'team': -1}, wanted=True, t=b['t'], pos=b['pos'], by=b['from'])
            if self.fresh_news(old, row):
                new.append(b['target'])
                row['told'] = row['pos']
            self.seen[b['target']] = row
        return new

    def look_around(self, obs):
        """cars and named places of an observation"""
        here = obs['pos']
        rows = {v['id']: dict(v, t=obs['time']) for v in obs['vehicles']}
        for i, v in list(self.cars.items()):            # not where it was: somebody has taken it, and a team would walk to it over and over
            if i not in rows and (obs['time'] - v['t'] > 20 and (not v['name'] or self.theirs(v)) or flat(v['pos'], here) < 12 and obs['time'] - v['t'] > 1 and len(rows) < 8):
                del self.cars[i]
        self.cars.update(rows)
        for p in obs.get('places', ()):
            self.sights.setdefault(p['name'], (p['kind'], p['pos']))
        for name, (_, pos) in self.sights.items():
            if flat(pos, here) < SEEN_M:
                self.visited[name] = (obs['time'], obs['id'])

    def owns(self, car):
        """is it one of the cars that the match gave this team?"""
        return car['name'].startswith(self.side.lower() + 'car')

    def theirs(self, car):
        """one of the other team: not for this one, unless its model insists"""
        return car['name'].startswith('ba'[self.side == 'B'] + 'car')

    def free(self, car, pilot):
        """may this unit take it now, as far as the team knows?"""
        return not (car['driver'] or car['occupancy'] or car['speed'] >= 3 or car['damage'] >= 700 or self.theirs(car)) and \
            pilot.avoid.get(('enter_vehicle', car['id']), 0) < pilot.obs.get('time', 0)

    def car_for(self, pilot, act):
        """enter_vehicle as it can work: with the car that was asked for, or the nearest free one of the team when that one is taken, unknown or has failed"""
        want, here = self.cars.get(act.get('id')), pilot.obs['pos']
        if pilot.obs['in_vehicle'] or want and not pilot.tired(act) and (self.free(want, pilot) or self.crimes and pilot.kind == 'crime' and not want['driver']):
            return act
        taken = {(p.order or {}).get('id') for p in self.pilots.values() if p is not pilot and not p.out and (p.order or {}).get('action') == 'enter_vehicle'}
        near = [(flat(v['pos'], here), i) for i, v in self.cars.items() if i != act.get('id') and self.owns(v) and self.free(v, pilot) and i not in taken]
        car = min(near)[1] if near else pilot.free_car(60)
        if car is None or car == act.get('id'):
            return act
        if act.get('id') is not None:
            pilot.note('car %s is not free: %d instead' % (act['id'], car))
        return dict(act, id=car)

    def repeated(self, text):
        """has this team just said the same? Numbers do not count, but another name of a place is news"""
        def words(line):
            low = line.lower()
            return {w for w in re.findall(r'[a-z]{3,}', low)}, {n for n in self.sights if n.lower() in low}
        new, places = words(text)
        for t, _, old in self.said:
            same, there = words(old)
            if self.now - t < SAID_S and places <= there and (text == old or len(new & same) >= 0.6 * len(new | same)):
                return True
        return False

    def wish(self, unit):
        """(follow or chase, id) when the task of the owner is about somebody; the id is '' while nobody is known"""
        task = self.own_tasks.get(unit) or (self.task if self.win == 'none' else '')
        what = wanted_of(task)
        if not what:
            return None
        known = {**{a['id'].upper(): a['id'] for a in self.info.get('agents', ())}, **{i.upper(): i for i in (*self.pilots, *self.seen)}}
        named = [known[w.upper()] for w in re.findall(r'\b\w+\b', task) if w.upper() in known and known[w.upper()] != unit]
        if named:
            row = self.seen.get(named[0])
            return None if row and row['state'] in OVER else (what, named[0])
        here = self.pilots[unit].obs.get('pos', [0, 0]) if unit in self.pilots else [0, 0]
        rows = [(flat(r['pos'], here), i) for i, r in self.seen.items() if r['team'] in (0, 1) and r['state'] not in OVER]
        return what, min(rows)[1] if rows else ''

    def names(self, units):
        """{plain word: [units]}: what models write instead of an id"""
        out = {}

        def add(word, *some):
            row = out.setdefault(plain(word), [])
            row += [u for u in some if u not in row]
        for u in units:
            p = self.pilots[u]
            for word in {p.role, *p.role.split('_'), *(a for a, r in ALIASES.items() if r == p.role)}:
                add(word, u)
                add(word + 's', u)
            if p.role == 'delivery_driver' or p.obs.get('in_vehicle') and (p.obs.get('construction') or {}).get('cargo_room'):
                add('van', u)
                add('vans', u)
            if p.obs.get('in_vehicle'):
                for word in ('%d', 'van %d', 'car %d', 'vehicle %d'):
                    out[word % p.obs['vehicle']] = [u]
        for word in (self.name, 'team ' + self.name, self.side, 'team ' + self.side, 'team', 'all', 'everyone', 'everybody', 'units', 'all units', 'your units', 'agents'):
            if plain(word):
                out[plain(word)] = list(units)
        return out

    @staticmethod
    def fresh_news(old, row):
        return row['state'] not in OVER and (not old or row['t'] - old['t'] > KNOWN_S or flat(old.get('told', old['pos']), row['pos']) > 120
                                            or row['wanted'] and not old['wanted'])

    def hostile(self, row):
        """somebody this team acts against: for police suspects, for others the players of the other team and police"""
        if any(p.kind == 'law' for p in self.pilots.values()):
            return row['wanted'] or row['role'] == 'suspect' or kind(row['role']) == 'crime'
        return row['team'] in (0, 1) or row['role'] == 'police'

    def targets(self, since=1e9):
        """{id: row} of those still in play that this team acts against"""
        return {i: r for i, r in self.seen.items() if r['state'] not in OVER and self.hostile(r) and self.now - r['t'] <= since}

    # -- how far the team is

    def cash(self):
        return sum(p.obs.get('cash', 0) for p in self.pilots.values())

    def shops_left(self):
        """(shops still to rob before anything else, all that the owner asked for)"""
        crew = self.crimes and any(p.kind == 'crime' and p.role != 'runner' for p in self.pilots.values())
        asked = shops_asked(' '.join([self.task, *self.own_tasks.values()])) if crew else 0
        return max(0, asked - len(self.robbed)), asked

    def robbers(self):
        """the units that rob: one for each shop that is left, first who is at it or was sent by the model, then who is nearest"""
        def turn(p):
            on_the_way = p.order and p.order['action'] == 'rob'
            return not p.obs['robbing'], not (on_the_way and p.by == 'model'), p.obs['shop_dist'] * (STICK if on_the_way else 1), p.id
        crew = [p for p in self.pilots.values() if p.kind == 'crime' and p.role != 'runner' and not p.out and p.obs and p.obs['shop_dist'] >= 0]
        return sorted(crew, key=turn)[:self.shops_left()[0] or None]         # nothing asked for: it is about money, so everybody

    def phase(self):
        """(word for the autopilot, sentence for the model)"""
        kinds = {p.kind for p in self.pilots.values() if not p.out}
        match = next((p.obs['match'] for p in self.pilots.values() if p.obs), {})
        can, scores = match.get('can_win', False), match.get('scores', [0, 0])
        mine, need = scores[self.side == 'B'], match.get('needed', 0)
        left, asked = self.shops_left()
        left = ('rob', 'rob a shop (%d of %d done)' % (asked - left, asked)) if left else None
        if self.win == 'escape':
            if 'law' in kinds:
                prey = self.targets()
                known = [i for i, r in prey.items() if self.now - r['t'] <= KNOWN_S]
                return ('pursue', 'chase and arrest %s now' % ', '.join(known)) if known else (
                    'search', 'search for %s where last seen, or guard the escape point' % ', '.join(prey)) if prey else (
                    'guard', 'nobody known yet: watch the shops and the escape point')
            if left:
                return left[0], left[1] + ', then escape'
            return 'escape', ('robbery done -> ' if self.robbed else '') + 'escape now to %s' % self.escape_point()
        if self.builds and self.works.site:
            return 'build', self.works.phase()
        if left and self.win in ('stop', 'survive', 'none'):
            return left                                 # the owner asked for it
        if not can and self.win == 'none':
            wish = next((w for u, p in self.pilots.items() if not p.out and (w := self.wish(u))), None)
            if wish:
                return 'follow', '%s %s, that is the task' % wish if wish[1] else 'find somebody of the other team to %s' % wish[0]
            seen = sum(n in self.visited for n in self.sights)
            return 'explore', 'explore, %d place%s seen' % (seen, '' if seen == 1 else 's')
        if not can:
            return ('prevent', 'the other team must not reach its goal until the time is up: stop its people')
        if self.win in ('cash', 'most_cash'):
            return 'rob', '$%d%s: rob the next shop' % (self.cash(), ' of $%d' % need if need else ' so far')
        if self.win == 'stop':
            return 'stop', '%d stopped: go after %s' % (mine, ', '.join(self.targets()) or 'the others, search for them')
        if self.win == 'survive':
            return 'survive', 'stay free and alive, keep away from the others'
        if self.win == 'deliver':
            return 'goal', '%d of %d delivered: carry on, each unit has its next goal' % (mine, need)
        return 'goal', 'checkpoint %d of %d is next' % (mine + 1, need) if self.win == 'race' else 'get somebody to the goal'

    def escape_point(self):
        p = next((p.obs['escape'] for p in self.pilots.values() if p.obs), None)
        return at(p) if p else 'the escape point'

    # -- for the model

    def prompt(self, units, news):
        """everything the planner needs for one decision, for the units (ids) that it leads"""
        def block(rows, most):
            text = '\n'.join(rows)
            return text if len(text) <= most else text[:most - 2].rsplit('\n', 1)[0] + '\n…'
        mine = [self.pilots[u] for u in units]
        rest = [p for u, p in self.pilots.items() if u not in units]
        head = [rules(self.crimes), *([builder.RULES_TEXT] if self.works.site else []), 'Your team: %s. %s' % (self.name, self.win_text), 'Task from the owner: ' + (self.task or 'win the match')]
        head += ['Task of %s: %s' % (u, self.own_tasks[u]) for u in units if self.own_tasks.get(u)]
        word, now = self.phase()
        head.append(('Time: %d of %d s. PHASE: %s. %s' % (self.now, self.limit, now, HOW.get(word, ''))).rstrip())
        body = ['YOUR UNITS'] + [p.line() for p in mine]
        if rest:
            body.append('OTHER UNITS OF YOUR TEAM (led by another model)')
            body += [p.line(short=True) for p in rest]
        body += self.car_lines()
        if self.works.site:
            body += self.works.lines()
        others = sorted(self.seen.items(), key=lambda kv: -kv[1]['t'])
        foes = ['%s %s%s: %s' % (i, r['role'], ' WANTED' if r['wanted'] else '', r['state'] if r['state'] in OVER else '%s at %s%s' % (
            'in view' if self.now - r['t'] < 1.5 else 'last seen %d s ago' % (self.now - r['t']), at(r['pos']), ', in a car' if r['vehicle'] >= 0 else ''))
            for i, r in others if self.hostile(r) or r['team'] in (0, 1)]
        body += ['OTHERS'] + (foes or ['nobody seen yet'])
        calm = [i for i, r in others if not self.hostile(r) and r['team'] not in (0, 1)]
        if calm:
            body.append('Bystanders, leave them alone: ' + ', '.join(calm[:6]))
        if self.places and not self.targets(KNOWN_S) and self.phase()[0] in ('search', 'guard', 'stop', 'prevent') and mine[0].obs:
            free = [q for i, q in enumerate(self.places) if self.now - self.searched.get(i, -999) > SEARCH_S]
            body.append('Not searched lately: ' + ' | '.join(at(q) for q in sorted(free, key=lambda q: flat(q, mine[0].obs['pos']))[:6]))
        if word in ('explore', 'follow') or re.search(r'\b(explor|report|describ|tell|say|find|look)', ' '.join([self.task, *self.own_tasks.values()]).lower()):
            body += self.place_lines(mine)
        if self.robbed:
            body.append('Shops already robbed (empty for 5 minutes): ' + ', '.join('%s by %s' % (at(r[2]), r[1]) for r in self.robbed[-6:]))
        told = ['NEWS: ' + ' · '.join(dict.fromkeys(news))[:900]] if news else []
        fixed = '\n'.join(head)[:PROMPT_MAX - 1500]
        return '\n'.join([fixed, block(body, PROMPT_MAX - len(fixed) - sum(map(len, told)) - 40), *told, 'Reply with one JSON object only.'])

    def car_lines(self):
        """the cars of this team: where, how far, who sits in them, what is in them"""
        out = []
        for i, v in sorted(self.cars.items()):
            if not self.owns(v):
                continue
            who = next((u for u, p in self.pilots.items() if p.obs.get('in_vehicle') and p.obs['vehicle'] == i), v['driver'])
            near = sorted((flat(p.obs['pos'], v['pos']), u) for u, p in self.pilots.items() if p.obs and not p.out)
            text = '%d %s at %s: %s' % (i, v['model'], at(v['pos']), who + ' drives it' if who else 'wrecked' if v['damage'] >= 700 else 'free' + ''.join(', %d m from %s' % n for n in near[:3]))
            if v['model'] in VANS and self.works.site:
                load = v.get('cargo') or {}
                text += ', loaded %d of %d%s, room for %d' % (sum(load.values()), VANS[v['model']], ' (%s)' % builder.count(load) if load else '', v['cargo_room'])
            out.append(text)
        return ['YOUR VEHICLES'] + out if out else []

    def place_lines(self, mine):
        """what is around the units, and what nobody has seen yet"""
        out = ['AROUND THEM']
        for p in mine:
            if p.obs and not p.out and 'places' in p.obs:
                near = ', '.join('%s %d m' % (q['name'], q['dist']) for q in p.obs['places'][:4])
                out.append('%s is in %s%s%s' % (p.id, p.obs['area'], ', ' + p.obs['street'] if p.obs['street'] else '', ', near ' + near if near else ''))
        if len(out) == 1:
            return []
        here = next(p.obs['pos'] for p in mine if p.obs)
        new = sorted((flat(pos, here), n, pos) for n, (_, pos) in self.sights.items() if n not in self.visited)[:5]
        if new:
            out.append('Not seen yet: ' + ' | '.join('%s at %s' % (n, at(pos)) for _, n, pos in new))
        lately = [(t, u, s) for t, u, s in self.said if self.now - t < SAID_S][-3:]
        if lately:
            out.append('Said already, do not repeat: ' + ' | '.join('%s: "%s"' % (u, s[:80]) for _, u, s in lately))
        return out


# ---- one unit

class Pilot:
    def __init__(self, team, unit, role, index=0):
        self.team, self.id, self.role, self.kind, self.index = team, unit, role, kind(role), index
        self.obs, self.out = {}, ''
        self.order, self.by, self.since = None, '', 0       # what the unit does, who said so ('model' or 'auto'), since when
        self.sent, self.sent_t = None, -9                   # the last command to the game
        self.start_cash, self.asked = 0, []                 # asked: side jobs that wait to be sent
        self.standing = None                                # whom its model told it to follow or chase, until there is another order
        self.walks = None                                   # since when whom it follows is on foot
        self.moved = None                                   # (time, place) of its car while it follows somebody, renewed every 20 m
        self.tries = {}                                     # what it was to do -> times when that failed
        self.done = collections.deque(maxlen=5)             # its last actions and how they ended
        self.events = []                                    # for the page: (kind, text)
        self.free_at = 0                                    # since when it is without an order of the model
        self.avoid = {}                                     # what has just failed -> time until which it is not tried again
        self.walk, self.dice = None, random.Random(unit)
        self.beat = None                                    # number of the place it is going to search
        team.pilots[unit] = self

    # -- orders

    def give(self, act, by='model'):
        """a new order. The same one again changes nothing. Returns why it is not carried out, '' when it is"""
        name = act['action']
        if by == 'model':
            act = self.team.works.complete(act)
            if name == 'enter_vehicle' and self.obs:
                act = self.team.car_for(self, act)
            why = self.unwise(act)
            if why:
                self.note('%s: %s' % (show(act), why))
                return why
        if name in SIDE_JOBS or name == 'assign_worker' and not self.own_work(act):
            if act not in self.asked:
                self.asked.append(act)
            if name == 'say':
                self.team.said = self.team.said[-9:] + [(self.team.now, self.id, act.get('text', ''))]
            return ''
        if by == 'model':
            self.walk = None                                # by itself it goes on from where this order ends, not from an old place
            if name in LASTING:
                self.standing = act
            elif name not in BESIDE:
                self.standing = None
        if self.order and self.by == by and all(self.order.get(k) == act.get(k) for k in ('action', 'target', 'id', 'x', 'z', 'plot', 'material', 'count')):
            self.order = act
            if act['action'] in HOLD_S:
                self.since = self.obs.get('time', 0)
            return ''
        if self.order and self.by == 'model' and by == 'model':
            self.note(show(self.order) + ' replaced')
        self.order, self.by, self.since, self.sent = act, by, self.obs.get('time', 0), None
        self.start_cash = self.obs.get('cash', 0)
        return ''

    def unwise(self, act):
        """why an order of the model is not carried out: it would only bring the same error again, or say the same again"""
        if act['action'] in CRIMES and not self.team.crimes and (self.kind != 'law' or act['action'] == 'rob'):
            return 'not carried out, there are no crimes in this match'
        if act['action'] == 'say' and self.team.repeated(act.get('text', '')):
            return 'left out, your team has just said the same: say it only when something is new'
        if self.tired(act):
            return 'failed %d times, not tried again: order something else' % TRIES
        if act['action'] == 'enter_vehicle' and act.get('id') is not None and act['id'] not in self.team.cars and self.obs:
            return 'your team sees no car %s' % act['id']
        plot = self.team.works.plot(act.get('plot')) if act['action'] == 'assign_worker' and self.own_work(act) else None
        if plot and plot['workers'] >= builder.RULES['plot_workers'] and self.key(self.order or act) != self.key(act):
            return 'not needed, %d work there and that is the most' % plot['workers']
        return ''

    @staticmethod
    def key(act):
        """what an order is about, to know it again"""
        return act['action'], act.get('target', act.get('id', act.get('plot', act.get('material', at((act['x'], act['z'])) if 'x' in act and 'z' in act else None))))

    def tired(self, act):
        now = self.obs.get('time', 0)
        return sum(now - t < TRIES_S for t in self.tries.get(self.key(act), ())) >= TRIES

    def failed(self, act):
        self.tries[self.key(act)] = self.tries.get(self.key(act), [])[-3:] + [self.obs.get('time', 0)]

    def own_work(self, act):
        """an assign_worker that sends this unit itself to a plot"""
        return self.role == 'worker' and act.get('worker') in (None, '', self.id) and act.get('on') is not False

    def note(self, text):
        self.done.append(text)

    def finish(self, how, good=True):
        """the order is over; the model hears of it when it was its own"""
        act, by = self.order, self.by
        self.order, self.by, self.sent = None, '', None
        if good:
            self.tries.pop(self.key(act), None)
        else:
            self.failed(act)
            self.avoid[act['action'], act.get('target', act.get('id', act.get('plot')))] = self.obs['time'] + 12
        if self.standing and self.key(self.standing) == self.key(act) and (
                not good or how in ('target is out', 'arrested the target') or self.team.seen.get(act.get('target'), {}).get('state') in OVER):
            self.standing = None                            # they are out, or the game knows nobody of that name
        if act.get('place') and how != 'arrived':           # behind a wall or in a house: seen from here is seen
            self.team.visited[act['place']] = (self.obs['time'], self.id)
        if by == 'model':
            self.free_at = self.obs['time']
            self.note('%s: %s' % (show(act), how))
            if act['action'] != 'rob' or not good:          # money is reported anyway
                self.events.append(('done' if good else 'failed', '%s %s' % (show(act), how)))

    def refused(self, act, error):
        """the game did not accept a command. Returns what to do about it, '' when nobody needs to know"""
        if error in ('weapon not ready', 'van must stand still'):
            self.sent = None
            return ''
        if error in ('target not active', 'target not arrestable') and act.get('target') in self.team.seen:
            self.team.seen[act['target']]['state'] = 'out of play'
        if error == 'already in vehicle' and not (self.obs.get('in_vehicle') and self.obs['vehicle'] != act.get('id')):
            self.sent = None                # it got in while this command was on its way
            return ''
        advice, now = self.advice(error), self.obs.get('time', 0)
        self.failed(act)
        if self.order and self.key(self.order) != self.key(act):
            self.failed(self.order)
        if self.standing and self.key(self.standing) == self.key(act):
            self.standing = None
        text = '%s failed: %s%s' % (show(act), error, ' -> ' + advice if advice else '')
        self.avoid[act['action'], act.get('target', act.get('id', act.get('plot')))] = now + 12
        if act['action'] in CONSTRUCTION and self.order and self.order['action'] in CONSTRUCTION:       # a step of a delivery
            self.avoid[self.order['action'], self.order.get('plot')] = now + 12
        if self.by != 'model' and act['action'] not in SIDE_JOBS:
            self.order, self.sent = None, None
            return ''
        self.note(text)
        if act['action'] not in SIDE_JOBS:
            self.order, self.by, self.sent = None, '', None
            self.free_at = self.obs.get('time', 0)
        return text

    def advice(self, error):
        if error in ('shop recently robbed', 'no shop nearby'):
            if self.team.phase()[0] == 'escape':
                return 'the robbery is done: escape'
            return 'the next shop with money is at %s, %d m: rob goes there' % (at(self.obs['shop']), self.obs['shop_dist']) if self.obs else ''
        return ADVICE.get(error, '')

    # -- one step, twice a game second

    def step(self, obs):
        """take in an observation; returns the command for the game, or None when everything goes on"""
        old, self.obs = self.obs, obs
        if old and obs['cash'] > old['cash']:
            self.team.robbed.append((obs['time'], self.id, old['shop'], obs['cash'] - old['cash']))
        if old and old['in_vehicle'] and not obs['in_vehicle'] and (self.sent or {}).get('action') not in ('exit_vehicle', 'assign_worker', 'hide'):
            self.avoid['enter_vehicle', old['vehicle']] = obs['time'] + (8 if self.team.builds else 90)      # it was stuck, or the road ended there
            self.team.works.jams[old['vehicle']] = obs['time'], self.team.works.jams.get(old['vehicle'], (0, 0))[1] + 1
            self.sent = None
        for state in OUT:
            if obs[state]:
                self.out, self.order = state, None
                return None
        if self.asked:
            return self.asked.pop(0)
        near = self.in_reach()
        if near:
            return {'action': 'arrest', 'target': near}
        self.react()
        if self.by != 'model':
            self.duty()
        if self.order:
            act = self.carry_out()
            if not self.order:              # over: go on at once with what the role asks for
                self.duty()
                act = self.order and self.carry_out()
            return self.command(act)
        return None

    def command(self, act):
        """act, unless the game is doing just that"""
        if not act:
            return None
        o, what = self.obs, act['action']
        busy = {'go_to': ('go', 'drive'), 'drive_to': ('drive', 'go'), 'chase': ('chase',), 'follow': ('follow',), 'flee_from': ('flee',),
                'enter_vehicle': ('enter',), 'escape': ('go', 'drive'), 'assign_worker': ('work',)}.get(what)
        if busy and self.sent and o['intent'] in busy and self.sent['action'] == what:
            if 'target' in act and o['intent_target'] == act['target'] or what == 'escape' or any(
                    k in act and self.sent.get(k) == act[k] for k in ('id', 'plot')):
                return None
            if 'x' in act and flat(o['target'], (act['x'], act['z'])) < 3:
                return None
        if not busy and what != 'fire' and self.sent == act:
            return None
        self.sent, self.sent_t = act, o['time']
        return act

    def waited(self):
        """has the game had the time to take the last command?"""
        return self.sent is not None and self.obs['time'] - self.sent_t > 0.3

    def ended(self):
        """why the way of the last command is over, '' while it goes on"""
        return self.obs['ended'] if self.waited() and self.obs['intent'] == 'none' else ''

    def in_reach(self):
        """a suspect next to a police unit: nobody has to order that arrest"""
        if self.kind != 'law':
            return None
        o, reach = self.obs, 6.5 if self.obs['in_vehicle'] else 3.8
        for s in o['others']:
            if s['team'] != o['team'] and (s['wanted'] or kind(s['role']) == 'crime') and s['state'] not in OVER and flat(s['pos'], o['pos']) < reach:
                if self.avoid.get(('arrest', s['id']), 0) < o['time']:
                    return s['id']
        return None

    def react(self):
        """what cannot wait for the next decision"""
        o, act = self.obs, self.order
        what = act['action'] if act else ''
        if self.kind == 'law' and what in ('', 'go_to', 'drive_to', 'wait', 'stop', 'follow', 'enter_vehicle', 'exit_vehicle'):
            seen = [(flat(s['pos'], o['pos']), s['id']) for s in o['others']
                    if s['team'] != o['team'] and (s['wanted'] or kind(s['role']) == 'crime') and s['state'] not in OVER]
            goal = o['match'].get('goal') if o['match'].get('can_win') else None
            if seen and min(seen)[0] < (60 if not goal else 12) and self.avoid.get(('chase', min(seen)[1]), 0) < o['time']:
                if self.by == 'model':
                    self.finish('left for %s, who is %d m away' % (min(seen)[1], min(seen)[0]))
                self.auto({'action': 'chase', 'target': min(seen)[1]})
        if self.kind != 'law' and self.team.win == 'escape' and what in ('', 'go_to', 'drive_to') and flat(o['escape'], o['pos']) < 25 \
                and self.team.phase()[0] == 'escape':
            if self.by == 'model':
                self.finish('arrived at the escape point')
            self.auto({'action': 'escape'})

    def auto(self, act):
        old = self.order if self.by == 'auto' else None
        self.give(act, 'auto')
        if not old or any(old.get(k) != act.get(k) for k in ('action', 'target', 'plot')) or \
                'x' in act and 'x' in old and flat((act['x'], act['z']), (old['x'], old['z'])) > 40:
            self.events.append(('auto', show(act)))

    # -- what the unit does without an order

    def duty(self):
        """the work of the role in the present phase of the team"""
        o, team = self.obs, self.team
        if self.standing:                               # what its model said last still counts
            self.order, self.by, self.since, self.sent = self.standing, 'model', o['time'], None
            return None
        wish = team.wish(self.id)
        if wish and wish[1] and self.avoid.get(wish, 0) < o['time']:
            return self.auto({'action': wish[0], 'target': wish[1]})
        phase, goal = team.phase()[0], o['match'].get('goal') if o['match'].get('can_win') else None
        if goal:
            prey = team.seen.get(self.order['target']) if self.order and self.order['action'] == 'chase' else None
            if prey and prey['state'] not in OVER and team.now - prey['t'] < 3 and flat(prey['pos'], o['pos']) < 20:
                return None                         # an arrest on the way
            return self.auto(self.to(goal))
        if phase == 'build' and (self.kind != 'law' or not team.targets(KNOWN_S)):
            order = team.works.duty(self)
            if order:
                return self.auto(order)
            near = next((p['pos'] for p in team.works.open()), None)
            return self.auto(self.stroll(near)) if near and not o['in_vehicle'] else self.auto({'action': 'wait'})
        if self.kind == 'law' or phase in ('stop', 'prevent'):
            prey = {i: r for i, r in team.targets().items() if self.avoid.get(('chase', i), 0) < o['time']}
            fresh = {i: r for i, r in prey.items() if team.now - r['t'] <= KNOWN_S}
            if fresh:
                now = self.order.get('target') if self.order else None
                near = min(fresh, key=lambda i: flat(fresh[i]['pos'], o['pos']) * (STICK if i == now else 1))
                return self.auto({'action': 'chase' if self.kind != 'crime' or not team.crimes else 'attack', 'target': near})
            # nobody known: some look where they were last, the others watch the places they need
            old = [r['pos'] for i, r in sorted(prey.items(), key=lambda kv: -kv[1]['t']) if team.now - r['t'] < 120]
            posts = old or ([o['escape'], o['shop']][:2 if 0 <= o['shop_dist'] < 500 else 1] if team.win == 'escape' else [])
            post = posts[self.index % len(posts)] if old or self.index < len(posts) else self.patrol() or o['pos']
            return self.auto(self.to(post) if flat(post, o['pos']) > 45 else self.stroll(post))
        if phase == 'rob' and self.role != 'runner' and team.crimes:
            if not o['robbing'] or o['rob_progress'] < 0.4:         # nobody starts a robbery next to the police
                law = [(flat(r['pos'], o['pos']), i) for i, r in team.targets(6).items() if r['role'] == 'police']
                running = self.order and self.order['action'] == 'flee_from'
                if law and min(law)[0] < (70 if running else 25):
                    return self.auto({'action': 'flee_from', 'target': min(law)[1]})
            crew = team.robbers()
            if self in crew or not crew:
                return self.auto({'action': 'rob'})
            post = crew[0].obs['shop']                  # a shop pays once: the others watch the street and are not wanted
            return self.auto(self.to(post) if flat(post, o['pos']) > 45 else self.stroll(post))
        if team.win == 'escape' and self.kind == 'crime':
            return self.auto({'action': 'escape'})
        if phase == 'survive' or self.role == 'runner':
            threat = [(flat(r['pos'], o['pos']), i) for i, r in team.targets(5).items()]
            if threat and min(threat)[0] < 70:
                return self.auto({'action': 'flee_from', 'target': min(threat)[1]})
        place = self.unseen() if phase in ('explore', 'follow') else None
        car = self.own_car() if place and phase == 'follow' and not o['in_vehicle'] else None
        if car:                                             # whom it is to follow is not in sight and may drive: it looks for them by car
            return self.auto(car)
        if place:
            return self.auto(dict(self.to(team.sights[place][1]), place=place))
        return self.auto(self.stroll(o['pos']))

    def unseen(self):
        """the next place to explore: near, new, and nobody else of the team is on the way there; when all are seen, the one that was seen first"""
        team, here = self.team, self.obs['pos']
        taken = {(p.order or {}).get('place') for p in team.pilots.values() if p is not self and not p.out}
        now = self.order.get('place') if self.order else None
        rows = [(team.visited.get(n, (-1,))[0], flat(pos, here) * (STICK if n == now else 1), n) for n, (_, pos) in team.sights.items() if n not in taken]
        rows = [r for r in rows if r[0] < 0] or rows
        return min(rows)[2] if rows else None

    def patrol(self):
        """the next place to search: near, and nobody of the team is on the way to it or was there lately"""
        team, here = self.team, self.obs['pos']
        for i, p in enumerate(team.places):
            if flat(p, here) < 46:
                team.searched[i] = team.now
        lately = {i for i, t in team.searched.items() if team.now - t < SEARCH_S}
        if self.beat is None or self.beat in lately:
            taken = {p.beat for p in team.pilots.values() if p is not self and not p.out}
            free = [i for i in range(len(team.places)) if i not in lately | taken]
            self.beat = min(free, key=lambda i: flat(team.places[i], here), default=None)
        return None if self.beat is None else team.places[self.beat]

    def to(self, p):
        return {'action': 'go_to', 'x': p[0], 'z': p[-1], 'auto': True}

    def stroll(self, centre):
        """a point near the centre; another one when it is reached. With the own position as centre the unit wanders on and never comes back to an old point"""
        if not self.walk or flat(self.walk, self.obs['pos']) < 6 or flat(self.walk, centre) > 90 or self.ended():
            turn = self.dice.uniform(0, 2 * math.pi)
            self.walk = [round(centre[0] + 35 * math.cos(turn), 1), round(centre[-1] + 35 * math.sin(turn), 1)]
        return dict(self.to(self.walk), speed=5)

    # -- how an order is carried out

    def free_car(self, reach=CAR_WALK):
        """the id of the nearest car this unit may simply take"""
        o, vans = self.obs, self.team.builds                      # the vans are for the material
        bold = self.kind == 'crime' and o['wanted'] and self.team.crimes
        rows = [(flat(v['pos'], o['pos']), v['id']) for v in o['vehicles']
                if not v['driver'] and v['speed'] < 3 and v['damage'] < 700 and (v['name'] or bold or not v['occupancy']) and not (vans and v['cargo_room'])
                and (not v['occupancy'] or bold) and self.avoid.get(('enter_vehicle', v['id']), 0) < o['time']]
        return min(rows)[1] if rows and min(rows)[0] < reach else None

    def ride(self, reach):
        """the car to take now: the one it is walking to, or a free one"""
        if self.sent and self.sent['action'] == 'enter_vehicle' and self.obs['intent'] == 'enter':
            return self.sent['id']
        if self.ended() in ('the vehicle is gone', 'the vehicle is taken') and self.sent['action'] == 'enter_vehicle':
            self.avoid['enter_vehicle', self.sent['id']] = self.obs['time'] + 60
        return self.free_car(reach)

    @staticmethod
    def go(p, speed=10):
        return {'action': 'go_to', 'x': p[0], 'z': p[-1], 'speed': speed}

    def travel(self, p, speed=None, car=True):
        """the next command on the way to p; far ways by car when one stands near"""
        o, far = self.obs, flat(p, self.obs['pos'])
        if o['in_vehicle']:
            return {'action': 'drive_to', 'x': p[0], 'z': p[-1], 'speed': speed if speed and speed > 12 else 22}
        ride = self.ride(CAR_WALK) if car and far > 150 else None
        if ride is not None:
            return {'action': 'enter_vehicle', 'id': ride}
        return self.go(p, min(speed or 10, 12))

    def carry_out(self):
        """the next command for the present order; ends the order when it is done"""
        o, act = self.obs, self.order
        what, speed = act['action'], act.get('speed')
        if what in ('go_to', 'drive_to'):
            if 'x' not in act or 'z' not in act:
                return act                          # the game says what is missing
            goal = (act['x'], act['z'])
            if flat(goal, o['pos']) < 3:
                return self.finish('arrived')
            if self.ended() and self.sent['action'] != 'enter_vehicle':
                return self.finish(self.ended(), self.ended() in ('arrived', 'no way closer'))
            return self.travel(goal, speed, car=act.get('auto') or what == 'drive_to')
        if what == 'rob':
            if o['cash'] > self.start_cash:
                return self.finish('got $%d' % (o['cash'] - self.start_cash))
            if o['robbing']:
                return None
            if o['shop_dist'] < 0:
                return self.finish('there is no shop', False)
            if o['in_vehicle'] and o['shop_dist'] < 25:
                return {'action': 'exit_vehicle'}
            return {'action': 'rob'} if o['shop_dist'] < 9 else self.travel(o['shop'], speed)
        if what == 'escape':
            left = flat(o['escape'], o['pos'])
            return {'action': 'escape'} if o['in_vehicle'] or left < 25 else self.travel(o['escape'], speed or 11)
        if what in ('chase', 'arrest', 'attack', 'fire', 'follow', 'flee_from'):
            return self.after(act)
        if what == 'enter_vehicle':
            if o['in_vehicle']:
                return self.finish('in the car') if act.get('id') in (None, o['vehicle']) else {'action': 'exit_vehicle'}
            if self.ended() and (self.sent['action'] == what or self.ended() != 'arrived'):
                return self.finish(self.ended(), False)
            car = self.team.cars.get(act.get('id'))
            return self.go(car['pos']) if car and flat(car['pos'], o['pos']) > CAR_WALK else act       # the game walks the last 60 m by itself
        if what in CONSTRUCTION:
            return self.construct(act)
        if what in RIDES:
            if o['riding'] == (what != 'alight') and self.waited() and o['intent'] == 'none' and what != 'ride_to' or o['time'] - self.since > 300:
                return self.finish('done')
            return act
        if what == 'exit_vehicle':
            return act if o['in_vehicle'] else self.finish('on foot')
        if o['time'] - self.since > HOLD_S.get(what, 5):
            return self.finish('for %d s' % HOLD_S.get(what, 5))
        return act

    def construct(self, act):
        """orders about buildings"""
        works, what = self.team.works, act['action']
        if 'construction' not in self.obs:
            return act                              # the game says why not
        if what == 'deliver':
            return works.deliver(self, act.get('plot'))
        if what == 'assign_worker':
            if self.ended():
                return self.finish(self.ended())
            return dict(act)
        if what in ('buy_material', 'load'):
            get, found = works.van(self) if what == 'load' else (None, True)
            if not found:
                return self.finish('no free cargo van here', False)
            come = get or works.at_yard(self)
            if come:
                return come
            if self.sent and self.sent['action'] == 'buy_material' and not self.waited():
                return None
            if not self.sent or self.sent['action'] != what:
                step, over = works.supply(self, act)
                return self.finish(over, False) if over else step
            return self.finish('done') if self.waited() else None
        return self.finish('done') if self.sent == act and self.waited() else act

    def after(self, act):
        """orders about somebody else"""
        o, target, what = self.obs, str(act.get('target', '')), act['action']
        row = self.team.seen.get(target)
        if row and row['state'] in OVER:
            return self.finish('%s is %s' % (target, row['state']))
        if self.ended() and self.sent['action'] != 'enter_vehicle':
            if row and self.ended() == 'target is out':
                row['state'] = 'out of play'
            return self.finish(self.ended())
        if what == 'follow':
            return self.tail(act, row)
        if not row:
            return act
        gap, known = flat(row['pos'], o['pos']), self.team.now - row['t']
        if what == 'flee_from':
            return dict(act, speed=act.get('speed') or 11) if known < 15 and gap < 120 else self.finish('got away')
        if self.by == 'auto' and known > 2 * KNOWN_S:
            return self.finish('lost sight')
        if what in ('attack', 'fire') and self.kind != 'civil':
            if any(s['id'] == target for s in o['others']) and gap < 40 and o['ammo'] > 0:
                return {'action': 'fire', 'target': target}
        if not o['in_vehicle'] and (gap > 130 or row['vehicle'] >= 0 and gap > 25):       # a car, when one stands near
            ride = self.ride(35)
            if ride is not None:
                return {'action': 'enter_vehicle', 'id': ride}
        speed = act.get('speed')
        return {'action': 'chase', 'target': target, 'speed': speed if isinstance(speed, (int, float)) and speed >= 6 else 10.5}

    def own_car(self, reach=80):
        """the command that gets the unit into the nearest free car of its team, None when there is none in reach"""
        rows = [(flat(v['pos'], self.obs['pos']), i) for i, v in self.team.cars.items() if self.team.owns(v) and self.team.free(v, self)]
        if not rows or min(rows)[0] >= reach:
            return None
        far, i = min(rows)
        return self.go(self.team.cars[i]['pos'], FOLLOW_V) if far > CAR_WALK else {'action': 'enter_vehicle', 'id': i}

    def tail(self, act, row):
        """follow somebody the way they go: by car when they drive, on foot when they walk or when no road leads nearer"""
        o, now = self.obs, self.obs['time']
        gap, fresh = (flat(row['pos'], o['pos']), self.team.now - row['t'] < 5) if row else (0, False)
        drives = bool(row) and row['vehicle'] >= 0
        self.walks = None if drives or not fresh else self.walks or now     # since when they are seen on foot; somebody who only changes the car is not
        if o['in_vehicle']:
            if not self.moved or flat(self.moved[1], o['pos']) > 20 or drives and fresh and gap < 25:
                self.moved = now, o['pos']
            still = now - self.moved[0]                     # so long it has not got 20 m ahead. Turning round takes some seconds, and on foot nobody keeps up with a car
            jam = o['vehicle_speed'] < 3 and still > (25 if drives else 7)
            if jam or fresh and self.walks and now - self.walks >= 3 and gap < 60:
                if jam:
                    self.avoid['enter_vehicle', o['vehicle']] = now + 10
                return {'action': 'exit_vehicle'}
            return act
        self.moved = None
        if drives or row and not fresh:                     # at once: when they are out of reach it is too late. Out of sight: by car it finds them sooner
            own, ride = self.own_car(), self.ride(60)
            if own or ride is not None:
                return own or {'action': 'enter_vehicle', 'id': ride}
        return dict(act, speed=max(act.get('speed') or 0, FOLLOW_V))        # the game alone would run at 6 m/s, slower than somebody who explores

    # -- for the model and the page

    def state(self):
        """what it is doing, in a few words; idle and blocked are two different things"""
        o = self.obs
        if self.out:
            return self.out
        if not o:
            return 'not here yet'
        text = show(self.order) if self.order else ''
        if o['blocked'] >= 3:
            return '%s, BLOCKED for %d s, trying another way' % (text or 'on its way', o['blocked'])
        if o['robbing']:
            return 'robbing, %d%%' % (o['rob_progress'] * 100)
        if self.by == 'model':
            goal = self.order.get('x') is not None and 'z' in self.order and flat((self.order['x'], self.order['z']), o['pos'])
            return 'doing ' + text + (', %d m left' % goal if goal else '')
        return 'no order, by itself: ' + text if text else 'idle (waiting for orders)'

    def line(self, short=False):
        """one line for the prompt"""
        o = self.obs
        if self.out or not o:
            return '%s %s: %s' % (self.id, self.role, self.state())
        parts = ['%s %s at %s' % (self.id, self.role, at(o['pos'])), 'health %d' % o['health']]
        site = o.get('construction') or {}
        if o['in_vehicle']:
            van = site.get('cargo') or site.get('cargo_room')
            full = van and not site['cargo_room']
            parts.append('in vehicle %d%s' % (o['vehicle'], ' (cargo van with %s, %s)' % (builder.count(site['cargo']) or 'nothing', 'FULL' if full else 'room for %d more' % site['cargo_room']) if van else ''))
        if o['wanted']:
            parts.append('WANTED')
        if self.kind != 'law' and not self.team.builds:
            parts.append('$%d' % o['cash'])
        parts.append(self.state())
        if short:
            return ', '.join(parts)
        goal = o['match'].get('goal') if o['match'].get('can_win') else None
        if goal:
            parts.append('%s %s, %d m' % ('bring the item to' if o['match'].get('carrying') else 'next goal', at(goal), flat(goal, o['pos'])))
        elif self.team.win == 'escape':
            parts.append('escape point %s, %d m' % (at(o['escape']), flat(o['escape'], o['pos'])))
        if self.kind != 'law' and self.role != 'runner' and self.team.phase()[0] == 'rob':
            parts.append('nearest shop with money %s, %d m' % (at(o['shop']), o['shop_dist']))
        cars = sorted((flat(v['pos'], o['pos']), v['id']) for v in o['vehicles'] if not v['driver'] and v['speed'] < 3 and (not site or v['model'] in builder.VANS))
        if not o['in_vehicle'] and cars and cars[0][0] < 60:
            parts.append('free %s %d at %d m' % ('cargo van' if site else 'car', cars[0][1], cars[0][0]))
        said = [s for s in o['says'] if s['id'] != self.id][-1:]
        if said:
            parts.append('hears %s: "%s"' % (said[0]['id'], said[0]['text'][:80]))
        if self.done:
            parts.append('did: ' + ' | '.join(d[:110] for d in self.done))
        return ', '.join(parts)


# ---- the answer of the model

def clean_order(act):
    """an order in its usual form, or None"""
    if isinstance(act, str):
        act = {'action': act}
    if not isinstance(act, dict):
        return None
    name = str(act.get('action') or act.get('name') or '').strip().lower()
    if name not in ORDERS:
        return None
    if isinstance(act.get('params'), list):                 # [{"name": "x", "value": "12"}, ...], see llm_agent.py
        act = {**{str(p.get('name')): p.get('value') for p in act['params'] if isinstance(p, dict)}, **{k: v for k, v in act.items() if k != 'params'}}
    elif isinstance(act.get('params'), dict):
        act = {**act['params'], **{k: v for k, v in act.items() if k != 'params'}}
    out, known = {'action': name}, ACTIONS[name]['params']
    for k, v in act.items():
        if isinstance(v, (list, tuple)) and len(v) in (2, 3) and all(isinstance(n, (int, float)) for n in v) and 'x' not in act:
            out['x'], out['z'] = v[0], v[-1]              # {"pos": [x, z]}
            continue
        k = {'vehicle': 'id', 'building': 'blueprint', 'amount': 'count', 'pieces': 'count'}.get(k, k) if k not in known else k
        if k in known and isinstance(v, (str, int, float)) and (not isinstance(v, bool) or known[k]['type'] == 'bool'):
            out[k] = v
    for k, rule in known.items():
        if k not in out:
            continue
        if rule['type'] == 'number':
            if isinstance(out[k], str):                     # "12", "plot 12"
                found = re.search(r'-?\d+(\.\d+)?', out[k])
                out[k] = float(found.group()) if found else math.nan
            if not math.isfinite(out[k]):
                del out[k]
            elif k in ('id', 'plot', 'count', 'stop_id', 'route'):
                out[k] = int(out[k])
        elif rule['type'] in ('material', 'blueprint'):
            word = str(out[k]).strip().lower().replace(' ', '_')
            names = MATERIALS if rule['type'] == 'material' else BLUEPRINTS
            out[k] = next((w for w in (word, word + 's', word.rstrip('s')) if w in names), word)
        elif rule['type'] == 'bool':
            out[k] = str(out[k]).strip().lower() in ('true', '1', 'yes')
    if name == 'say':
        out['text'] = str(out.get('text', ''))[:110]
    return out


class _Pairs(dict):
    """a JSON object that keeps names which are in it twice; for Python the last one would silently win"""
    def __init__(self, pairs):
        super().__init__(pairs)
        self.pairs = pairs


def read_json(text):
    """the first JSON object in the answer of a model, or None; forgives a comma too many"""
    text = re.sub(r'<think>.*?(</think>|$)', '', text or '', flags=re.S)
    decoder = json.JSONDecoder(object_pairs_hook=_Pairs)
    first = text.find('{')
    for body in (text, re.sub(r',(\s*[}\]])', r'\1', text)):
        start = body.find('{')
        while start >= 0:
            try:
                obj = decoder.raw_decode(body, start)[0]
                if start == first or 'action' not in obj:       # an order out of the middle of a broken answer belongs to nobody
                    return obj
            except ValueError:
                pass
            start = body.find('{', start + 1)
    return None


def whose(word, units, names):
    """(units that a model means with this word, was it a group?)"""
    ids = {u.lower(): u for u in units}
    found = [ids[w] for w in re.findall(r'[a-z]+\d+', str(word).lower()) if w in ids]
    if found:
        return found[:1], False
    word = plain(word)
    if word in names:
        return names[word], True
    m = re.fullmatch(r'(.*?) ?(\d+)', word)                      # "worker 2": the second one
    if m and m.group(1) in names and 0 < int(m.group(2)) <= len(names[m.group(1)]):
        return [names[m.group(1)][int(m.group(2)) - 1]], False
    if word.startswith(('team ', 'all ')) and not re.search(r'\d', word):      # "team_hire"
        return units, True
    return [], False


def parse_orders(text, units, names=None):
    """(plan, {unit: order}, [what was wrong], {unit: [side jobs beside that order]}) from the answer of a planner. Also takes a list of orders, orders
    without the outer object, and the single action of the older format, which then is for all units. names: other words for the units, see Team.names.
    What is there twice is repaired when it is clear what was meant, and else refused for that unit alone."""
    obj, names = read_json(text), names or {}
    if not isinstance(obj, dict):
        return '', None, ['your reply was not one JSON object'], {}
    plan = next((obj[k].strip() for k in ('plan', 'thinking') if isinstance(obj.get(k), str)), '')
    found = [v for k, v in obj.pairs if k == 'orders']
    rows = []
    for part in found:
        if isinstance(part, dict):
            rows += part.pairs
        for r in part if isinstance(part, list) else ():
            if isinstance(r, dict):
                key = next((k for k in ('unit', 'id', 'agent') if k in r), 'unit')
                rows.append((str(r.get(key) or ''), r.get('order', {k: v for k, v in r.items() if k != key})))
    if not found and 'action' in obj:
        act = obj['action'] if isinstance(obj['action'], dict) else {k: v for k, v in obj.items() if k != 'thinking'}
        rows = [(u, dict(act)) for u in units]
    elif not found:
        rows = [(k, v) for k, v in obj.pairs if isinstance(v, (dict, list)) and whose(k, units, names)[0]]
    if not rows and not any(isinstance(part, (dict, list)) for part in found):
        return plan, None, ['your reply had no "orders"'], {}
    todo, groups, wrong = {u: [] for u in units}, {}, []
    for word, acts in rows:
        who, group = whose(word, units, names)
        for act in acts if isinstance(acts, list) else [acts]:
            order = clean_order(act)
            if not who:
                wrong.append('%s is not one of your units in play: use the ids %s' % (str(word)[:16] or 'an order without a unit', ', '.join(units)))
            elif not order:
                wrong += ['%s: unknown action %s' % (word, json.dumps(act, ensure_ascii=False)[:60])] if act else []
            elif group:
                if order not in groups.setdefault(tuple(who), []):
                    groups[tuple(who)].append(order)
            elif order not in todo[who[0]]:
                todo[who[0]].append(order)
    main = lambda rows: [o for o in rows if o['action'] not in SIDE_JOBS]                               # noqa: E731
    for who, orders in groups.items():
        idle = [u for u in who if not main(todo[u])]                    # who has an order of its own does not get that of the group
        share = [o for o in orders if o['action'] not in ONE_DOES]
        for i, u in enumerate(idle if share else ()):
            todo[u].append(share[i % len(share)])                       # two orders for "van": the first van gets the first one
        for i, o in enumerate(o for o in orders if o['action'] in ONE_DOES):
            free = [u for u in who if not main(todo[u])] if o['action'] not in SIDE_JOBS else who
            if free:
                todo[free[i % len(free)]].append(o)
    good, jobs = {}, {}
    for unit, orders in todo.items():
        side = [o for o in orders if o['action'] in SIDE_JOBS]
        if len(main(orders)) > 1:
            wrong.append('%s is there %d times with different orders (%s), it got none of them: one order for each unit' % (
                unit, len(main(orders)), ', '.join(map(show, main(orders)))))
        elif main(orders):
            good[unit] = main(orders)[0]
        elif side:
            good[unit] = side.pop(0)
        if side:
            jobs[unit] = side
    wrong = list(dict.fromkeys(wrong))
    return plan, good if good or not wrong else None, wrong, jobs
