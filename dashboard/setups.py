# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 gigabite20
"""What the team builder can set: roles, starts, win conditions, building. Reads, checks and saves scenario files.

A setup is a normal CNS scenario (see protocol/CNS_PROTOCOL.md) with fields that only the dashboard uses: title, sides (names of
the teams), tasks (one per team), step (the game waits for the models), and in an agent its own task and the model that plays it, never a key."""
import json, math, os, re, subprocess, sys, tempfile, unicodedata

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, 'agents'))
from cns_schema import ALIASES as SAME, BLUEPRINTS, MODELS, RULES, S, WINS as WIN_RULES, cost, kind      # noqa: E402
sys.path.insert(0, HERE)
import demo_map                                                                         # noqa: E402
PRESETS = os.path.join(ROOT, 'scenarios')
SAVED = os.path.join(ROOT, 'scenarios', 'saved')
MAX_PLAYERS = 10            # both teams together; server.py --max-players changes it, at most to MOST. Measured, see README.md
MOST = 20
MAX_BYSTANDERS = 4          # the game takes 24 agents
MAX_CARS = 24
STREET = [-268, -114]       # near shops in the central city: where a team starts when nothing else is chosen

MEANS = {           # what the role is, in the words for its model. The roles themselves, their names and kinds are in the schema
    'main': 'the main character: armed, daring, loyal to your team', 'criminal': 'an armed criminal', 'robber': 'an armed robber',
    'runner': 'a runner: get away, do not fight', 'gang': 'a member of a rival gang, armed, against the other team',
    'police': 'a police officer. Never act against your own team, nor against civilians who are not wanted',
    'shopkeeper': 'a shopkeeper, unarmed; you may call the police with call_backup', 'civilian': 'a civilian, unarmed',
    'witness': 'a witness, unarmed; report crimes with call_backup', 'taxi_driver': 'a taxi driver; your taxi stands near the start',
    'delivery_driver': 'a delivery driver; your truck stands near the start', 'worker': 'a worker, unarmed; you can build on plots', 'tourist': 'a tourist, unarmed',
    'observer': 'an observer, unarmed',
}
ROLES = {r: (v['name'], v['kind'], MEANS[r]) for r, v in S['roles'].items()}         # role: (name in the list, kind, what it is)
CAR_OF = {'police': 'cop', 'taxi_driver': 'taxi', 'delivery_driver': 'truck'}
CARS = ('sedan', 'compact', 'hatch', 'suv', 'wagon', 'pickup')
VAN = 'minivan'             # what teams that build get instead of the usual cars
WINS = {w: (v['name'], v['one_team']) for w, v in WIN_RULES.items()}                 # win condition: (name in the list, can it be for one team only)
BUILD_WINS = ('build_first', 'most_built')
MONEY, HANDS = S['construction_fields']['money'], S['construction_fields']['workers']


class Bad(Exception):
    """This setup cannot be played; the text is shown on the page."""


MAP = os.path.join(HERE, 'world.json')          # the map of the installed game, written by load_map(); not part of the repository
WORLD, PLACES, PLOTS, YARDS, SIGHTS = {}, {}, {}, {}, {}


def use_map(world):
    """from now on this is the map, in the format of --cns-places"""
    global WORLD, PLACES, PLOTS, YARDS, SIGHTS
    PLACES = {p['name'].upper(): p for p in world['places']}
    PLOTS = {p['id']: p for p in world['plots']}
    YARDS = {y['region']: y for y in world['yards']}
    SIGHTS = {**{p['name']: (p['kind'], [p['x'], p['z']]) for p in world['places'] if p['kind'] not in ('city', 'town')},       # what one can go and look at, named like in the observations
              **{'PLOT %d' % p['id']: ('plot', [p['x'], p['z']]) for p in world['plots']}}
    WORLD = world


use_map(demo_map.world())


def load_map(binary, path=''):
    """take the map of this game: from the file of the last time, or from the game itself, which needs a few seconds. '' or why the invented map stays"""
    path = path or MAP
    try:
        about = os.stat(binary)
        build = [about.st_size, int(about.st_mtime)]
        try:
            with open(path, encoding='utf-8') as f:
                world = json.load(f)
            if world.get('build') == build:
                use_map(world)
                return ''
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass                            # not there yet, or damaged: ask the game
        with tempfile.TemporaryDirectory(prefix='cns-map-') as tmp:
            new = os.path.join(tmp, 'world.json')
            done = subprocess.run([binary, '--headless', '--cns-places', new], env=dict(os.environ, BRO_SAVE_DIR=tmp), stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
            if not os.path.isfile(new):
                return 'the game wrote no map (exit code %d)' % done.returncode
            with open(new, encoding='utf-8') as f:
                world = json.load(f)
        use_map(world)
        with open(path + '.tmp%d' % os.getpid(), 'w', encoding='utf-8') as f:
            json.dump(dict(world, build=build), f)
        os.replace(path + '.tmp%d' % os.getpid(), path)
        return ''
    except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError) as e:
        return 'the game gave no map: %s' % (type(e).__name__ if isinstance(e, subprocess.SubprocessError) else e)
NEEDS_CRIME = ('cash', 'most_cash')         # money comes from robbing shops only
FAR = 300                   # metres from the yard to a plot from which on a delivery takes minutes


def point(spot):
    """[x, z] of a place name or a point"""
    return [PLACES[spot.upper()]['x'], PLACES[spot.upper()]['z']] if isinstance(spot, str) else spot


def spot_name(spot):
    return spot if isinstance(spot, str) else '%.0f, %.0f' % tuple(spot)


def number(value, low, high, what):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not low <= value <= high:
        raise Bad('%s must be a number from %g to %g.' % (what, low, high))
    return round(value, 1) if value != int(value) else int(value)


def spot(value, what):
    if isinstance(value, str) and value.strip():
        if value.strip().upper() not in PLACES:
            raise Bad('%s: there is no place called "%s".' % (what, value[:40]))
        return PLACES[value.strip().upper()]['name']
    if isinstance(value, (list, tuple)) and len(value) == 2:
        return [number(v, -WORLD['half'], WORLD['half'], what) for v in value]
    raise Bad('%s: choose a place, or a point on the map.' % what)


def text(value, limit):
    return re.sub(r'[\x00-\x08\x0b-\x1f]', '', value if isinstance(value, str) else '').strip()[:limit]


def clean(value):
    """one line that somebody typed or pasted: no spaces around it, and none of the characters that nobody can see"""
    return ''.join(c for c in str(value or '') if unicodedata.category(c) not in ('Cc', 'Cf')).strip()


def clean_url(value):
    """a base URL as it is used: without spaces around it, slash at the end or path of a call. Bad when it is none; '' stays ''"""
    url = re.sub(r'^[A-Za-z]+(?=://)', lambda m: m.group().lower(), clean(value))
    url = re.sub(r'/(chat/completions|messages|models)$', '', url.rstrip('/'))
    if url and not re.match(r'https?://[^\s/]+[^\s]*$', url):
        scheme = re.match(r'([^\s/:]{1,12})://', url)
        raise Bad('the base URL must start with http:// or https:// and have no spaces%s.' % (
            '. It starts with %s://' % scheme.group(1) if scheme and scheme.group(1) not in ('http', 'https') else ''))
    if re.search(r'[?#@]', url):
        raise Bad('the base URL must not contain a login, ? or #. Put keys into the key field or the extra headers.')
    return url


def slug(title):
    return re.sub(r'[^a-z0-9]+', '_', title.lower()).strip('_')[:40]


def side_of(agent_id):
    return agent_id[0] if re.fullmatch(r'[AB]\d+', agent_id) else ''


def members(setup, side):
    return [a for a in setup['agents'] if side_of(a['id']) == side]


def start_of(setup, side):
    """where a team starts, as a point"""
    team = setup['teams'][side == 'B']
    return point(team.get('start') or next((a['spawn'] for a in members(setup, side) if 'spawn' in a), STREET))


def read(raw):
    """the setup in its one normal form: reading the result again gives the same. Bad tells what is wrong."""
    if not isinstance(raw, dict) or not isinstance(raw.get('agents'), list):
        raise Bad('This is not a scenario: it has no agents.')
    out = {'name': slug(text(raw.get('name'), 60)) or slug(text(raw.get('title'), 60)) or 'match', 'title': text(raw.get('title'), 60) or 'MATCH',
           'seed': number(raw.get('seed', 1), 1, 2 ** 31, 'Seed'), 'time_limit': number(raw.get('time_limit', 600), 10, 3600, 'The time limit in seconds'),
           'game_police': raw.get('game_police') is True, 'traffic_safe': raw.get('traffic_safe') is True, 'step': raw.get('step') is True}
    listed = [a for a in raw['agents'] if isinstance(a, dict)]
    given = {s: [a for a in listed if side_of(str(a.get('id', ''))) == s] for s in 'AB'}
    for s in 'AB':
        if not given[s]:
            raise Bad('TEAM %s needs at least one character.' % s)
    total = len(given['A']) + len(given['B'])
    if total > MAX_PLAYERS:
        raise Bad('Both teams together can have %d characters, not %d.%s' % (
            MAX_PLAYERS, total, ' Start server.py with --max-players %d for this scenario.' % total if total <= MOST else ''))

    names = [slug(str(given[s][0].get('team') or '')) or 'team_' + s.lower() for s in 'AB']
    if names[0] == names[1]:
        names = ['team_a', 'team_b']
    old = {str(given[s][0].get('team')): names[s == 'B'] for s in 'BA'}
    teams = [t for t in raw.get('teams') or () if isinstance(t, dict)]
    out['teams'] = []
    for i, s in enumerate('AB'):
        start = next((t['start'] for t in teams if old.get(str(t.get('name'))) == names[i] and t.get('start')), None)
        out['teams'].append(dict({'name': names[i]}, **({'start': spot(start, 'Start of TEAM ' + s)} if start else {})))

    out['agents'] = []
    for i, s in enumerate('AB'):
        for n, a in enumerate(sorted(given[s], key=lambda a: int(a['id'][1:])), 1):
            role = str(a.get('role') or '')
            role = SAME.get(role, role)
            if role not in ROLES:
                raise Bad('%s: unknown role "%s".' % (a['id'], role[:24]))
            row = {'id': '%s%d' % (s, n), 'role': role, 'team': names[i]}
            if a.get('spawn') and 'start' not in out['teams'][i]:
                row['spawn'] = spot(a['spawn'], 'Start of ' + a['id'])
            if text(a.get('task'), 1000):
                row['task'] = text(a.get('task'), 1000)
            own = a.get('model')
            if isinstance(own, dict) and text(own.get('provider'), 20):
                try:
                    row['model'] = {'provider': clean(own['provider'])[:20], 'base_url': clean_url(own.get('base_url'))[:200], 'model': clean(own.get('model'))[:200]}
                except Bad as e:
                    raise Bad('%s: %s' % (a['id'], e))
            out['agents'].append(row)
    read_construction(raw, out, old)
    for i, s in enumerate('AB'):
        if 'start' not in out['teams'][i] and not any('spawn' in a for a in members(out, s)):
            out['teams'][i]['start'] = yard_start(out, i) if 'construction' in out else list(STREET)
    seen = 0
    for a in listed:
        if a not in given['A'] and a not in given['B']:
            role = SAME.get(a.get('role'), a.get('role'))
            seen += 1
            if role not in ROLES or not re.fullmatch(r'\w{1,20}', str(a.get('id'))) or seen > MAX_BYSTANDERS:
                raise Bad('Bystanders: at most %d, each with a known role.' % MAX_BYSTANDERS)
            out['agents'].append({'id': a['id'], 'role': role, 'team': 'civilian', 'spawn': spot(a.get('spawn') or STREET, 'Start of ' + a['id'])})
    if len({a['id'] for a in out['agents']}) != len(out['agents']):
        raise Bad('Two characters have the same name.')

    read_win(raw, out, old)
    what = out['win']['type']
    out['crimes'] = what in NEEDS_CRIME or (raw['crimes'] if isinstance(raw.get('crimes'), bool) else WIN_RULES[what]['crimes'])
    pace = raw.get('pace') if isinstance(raw.get('pace'), list) else []
    pace = [number(p, 0, 600, 'The seconds between two decisions') for p in (pace + [0, 0])[:2]]
    if any(pace):
        out['pace'] = pace
    read_cars(raw, out)
    sides, tasks = ([x if isinstance(x, str) else '' for x in (raw.get(k) or ())][:2] + ['', ''] for k in ('sides', 'tasks'))
    out['sides'] = [text(sides[i], 20).upper() or default_side(out, s) for i, s in enumerate('AB')]
    out['tasks'] = [text(tasks[i], 2000) for i in (0, 1)]
    out['goal'] = win_text(out)
    return out


def default_side(setup, side):
    roles = {a['role'] for a in members(setup, side)}
    if len(roles) > 1:
        return 'CREW' if any(kind(r) == 'crime' for r in roles) else 'MIXED'
    return ROLES[roles.pop()][0].upper()


def read_construction(raw, out, old):
    """the part for a match with building. Without plots for a team it gets the next free ones"""
    asked, win = raw.get('construction'), raw.get('win') if isinstance(raw.get('win'), dict) else {}
    if not isinstance(asked, dict) and win.get('type') not in BUILD_WINS:
        return
    asked = asked if isinstance(asked, dict) else {}
    names = asked.get('blueprints') if isinstance(asked.get('blueprints'), list) and asked['blueprints'] else list(BLUEPRINTS)
    for b in names:
        if b not in BLUEPRINTS:
            raise Bad('Unknown building "%s".' % str(b)[:20])
    new = {'money': number(asked.get('money', MONEY['default']), MONEY['min'], MONEY['max'], 'The starting money'),
           'workers': number(asked.get('workers', HANDS['default']), HANDS['min'], HANDS['max'], 'The number of workers'),
           'blueprints': [b for b in BLUEPRINTS if b in names], **({'save': True} if asked.get('save') is True else {}), 'teams': []}
    taken = []
    rows = [r for r in asked.get('teams') or () if isinstance(r, dict)]
    for i, s in enumerate('AB'):
        row = next((r for r in rows if old.get(str(r.get('team'))) == out['teams'][i]['name']), {})
        plots = list(dict.fromkeys(row.get('plots') or ())) if isinstance(row.get('plots') or [], list) else []
        for p in plots:
            if isinstance(p, bool) or p not in PLOTS:
                raise Bad('TEAM %s: there is no building plot %s.' % (s, str(p)[:12]))
            if p in taken:
                raise Bad('Plot %s is given to both teams.' % p)
        if len(plots) > S['construction_fields']['plots']['max']:
            raise Bad('A team can have %d plots at most.' % S['construction_fields']['plots']['max'])
        taken += plots
        new['teams'].append(dict({'team': out['teams'][i]['name'], 'plots': plots}, **({'blueprint': row['blueprint']} if row.get('blueprint') in new['blueprints'] else {})))
    here = start_of(out, 'A')
    region = PLOTS[taken[0]]['region'] if taken else min(WORLD['yards'], key=lambda y: math.dist((y['x'], y['z']), here))['region']
    for t in new['teams']:
        free = sorted((p for p, v in PLOTS.items() if v['region'] == region and p not in taken),
                      key=lambda p: math.dist((PLOTS[p]['x'], PLOTS[p]['z']), (YARDS[region]['x'], YARDS[region]['z'])))         # the nearest to the yard first
        if not t['plots']:
            if not free:
                raise Bad('No free plot is left in %s. Choose the plots of both teams.' % region)
            t['plots'] = free[:1]
            taken += t['plots']
    out['construction'] = new


def yard_start(setup, i):
    """where a team that builds starts when nothing else is chosen: at the yard of its first plot"""
    yard = YARDS[PLOTS[setup['construction']['teams'][i]['plots'][0]]['region']]
    return [yard['x'] + (8 if i else -8), yard['z']]


def read_win(raw, out, old):
    win = raw.get('win') if isinstance(raw.get('win'), dict) else {'type': 'escape' if raw.get('escape_point') else 'none'}
    what = str(win.get('type'))
    if what not in WINS:
        raise Bad('Unknown win condition "%s".' % what[:20])
    new = {'type': what}
    only = old.get(str(win.get('team'))) if win.get('team') else None
    if only and WINS[what][1]:
        new['team'] = only
    if what == 'escape':
        out['escape_point'] = spot(raw.get('escape_point'), 'Escape point')
        kinds = [{kind(a['role']) for a in members(out, s)} for s in 'AB']
        if not ('crime' in kinds[0] and 'law' in kinds[1] or 'crime' in kinds[1] and 'law' in kinds[0]):
            raise Bad('"Escape or arrest" needs criminals in one team and police in the other. Change roles or choose another win condition.')
    if what in ('reach', 'race', 'deliver'):
        new['radius'] = number(win.get('radius', 8), 2, 100, 'The radius of the goal')
    if what == 'reach':
        new['point'] = spot(win.get('point'), 'The place to reach')
        for s in 'AB':
            if new.get('team') in (None, out['teams'][s == 'B']['name']) and math.dist(start_of(out, s), point(new['point'])) < new['radius'] + 15:
                raise Bad('TEAM %s starts at the place to reach. Choose another start or goal.' % s)
    elif what == 'race':
        points = win.get('points')
        if not isinstance(points, list) or not 1 <= len(points) <= 16:
            raise Bad('A race needs 1 to 16 points: click them on the map, the last one is the finish.')
        new['points'] = [spot(p, 'Checkpoint %d' % i) for i, p in enumerate(points, 1)]
    elif what == 'deliver':
        new['pickup'], new['drop'] = spot(win.get('pickup'), 'Pickup point'), spot(win.get('drop'), 'Delivery point')
        new['count'] = number(win.get('count', 3), 1, 50, 'The number of items')
        if math.dist(point(new['pickup']), point(new['drop'])) < 2 * new['radius']:
            raise Bad('Pickup and delivery point are too close together.')
    elif what == 'cash':
        new['amount'] = number(win.get('amount', 500), 1, 100000, 'The amount of cash')
    elif what == 'survive':
        new['time'] = number(win.get('time', 60), 5, out['time_limit'], 'The time to survive, within the time limit,')
    out['win'] = new


def read_cars(raw, out):
    """cars that belong to a team stand at its start; those of a scenario file without a team stay where they are"""
    listed = [v for v in raw.get('vehicles') or () if isinstance(v, dict)]
    asked = raw.get('cars') if isinstance(raw.get('cars'), dict) else {}
    out['vehicles'] = []
    for n, v in enumerate((v for v in listed if v.get('team') not in ('A', 'B')), 1):
        if str(v.get('model') or 'sedan') not in MODELS:
            raise Bad('Unknown model of a car: "%s".' % str(v['model'])[:20])
        out['vehicles'].append({'id': re.sub(r'\W', '', str(v.get('id') or v.get('name') or 'car%d' % n))[:20], 'model': str(v.get('model') or 'sedan'),
                                'spawn': spot(v.get('spawn'), 'Start of a car'), 'yaw': number(v.get('yaw', 0), -360, 360, 'Direction of a car')})
    for s in 'AB':
        drivers = [a['role'] for a in members(out, s) if a['role'] in ('taxi_driver', 'delivery_driver')]
        others = [a['role'] for a in members(out, s) if a['role'] not in ('taxi_driver', 'delivery_driver')]
        builds = 'construction' in out
        least = len(drivers) + (builds and 'delivery_driver' not in drivers)                  # nobody can build without a cargo van
        n = max(least, number(asked.get(s, sum(v.get('team') == s for v in listed)), 0, 10, 'The number of cars'))
        for i, role in enumerate((drivers + others + ['criminal'] * n)[:n]):
            model = CAR_OF.get(role, CARS[i % len(CARS)]) if not builds or role in drivers else VAN
            out['vehicles'].append({'id': '%scar%d' % (s.lower(), i + 1), 'model': model, 'spawn': list(start_of(out, s)), 'team': s})
    if len(out['vehicles']) > MAX_CARS:
        raise Bad('At most %d cars.' % MAX_CARS)


def for_game(setup):
    """the scenario file of a match: without the texts for the models, and the cars with the name of their team, which is told where they are"""
    names = dict(zip('AB', (t['name'] for t in setup['teams'])))
    return dict({k: v for k, v in setup.items() if k not in ('tasks', 'sides', 'title')},
                agents=[{k: v for k, v in a.items() if k not in ('task', 'model')} for a in setup['agents']],
                vehicles=[dict(v, team=names[v['team']]) if v.get('team') in names else v for v in setup['vehicles']])


def win_side(setup):
    """'A' or 'B' when only that team can reach the goal, else ''"""
    only = setup['win'].get('team')
    return '' if not only else 'AB'[setup['teams'][1]['name'] == only]


def win_text(setup, side=''):
    """the win condition in one or two sentences; side: for the models of that team"""
    win, only = setup['win'], win_side(setup)
    where = {'reach': 'point', 'deliver': 'drop'}.get(win['type'])
    where = spot_name(win[where]) if where else ''
    act = {
        'escape': 'Criminals win by getting away through the escape point, police by arresting them.',
        'reach': 'be the first at the goal (%s)' % where,
        'cash': 'collect $%s together by robbing shops' % win.get('amount'),
        'stop': 'arrest or stop everybody in the other team',
        'survive': 'still have somebody free and alive after %s seconds' % win.get('time'),
        'deliver': 'deliver %s items: pick one up by going to %s, bring it to %s' % (win.get('count'), spot_name(win['pickup']) if 'pickup' in win else '', where),
        'race': 'be the first at the finish (%s)%s' % (spot_name(win['points'][-1]), ' after passing %d checkpoint%s in order' % (
            len(win['points']) - 1, 's' * (len(win['points']) > 2)) if len(win['points']) > 1 else '') if 'points' in win else '',
        'most_cash': 'The team with the most money at the time limit wins. Money comes from robbing shops.',
        'build_first': 'The first team that finishes a building wins. When the time is up before that, the team that has built more value.',
        'most_built': 'The team that has built the most value at the time limit wins. A finished building counts what its material costs, unfinished work half.',
        'none': 'Nobody wins this match. It ends at the time limit.',
    }[win['type']]
    if win['type'] in ('escape', 'most_cash', 'none', *BUILD_WINS):
        return act
    if win['type'] == 'survive' and not only:
        return 'To win, have more people free and alive than the other team after %s seconds.' % win['time']
    if not only:
        return 'To win, %s.' % act if side else 'Both teams: %s.' % act
    if side == only:
        return 'To win, %s. When the time is up without that, the other team wins.' % act
    if side:
        return 'The other team wants to %s. Your team wins by preventing it until the time is up.' % act
    return 'TEAM %s: %s. The other team wins by preventing it.' % (only, act)


def default_task(setup, side):
    """what a team is told when the owner wrote no task"""
    return {'none': 'Play your role. Move around, look at the town and talk about what you see.',
            'escape': 'Play your role and win the match.', 'build_first': 'Share the work: some bring material, others build. Finish a building first.',
            'most_built': 'Share the work: some bring material, others build. Build as much as you can.'}.get(setup['win']['type'], 'Work together and win the match.')


def notes(setup):
    """what the owner should know about a setup that can be played"""
    found = []
    for s, o in ('AB', 'BA'):
        law = [a for a in members(setup, s) if kind(a['role']) == 'law']
        safe = [a['id'] for a in members(setup, o) if kind(a['role']) == 'civil']
        if setup['win']['type'] == 'stop' and win_side(setup) in ('', s) and len(law) == len(members(setup, s)) and safe:
            found.append('Police may arrest %s of TEAM %s only after a crime, so TEAM %s cannot win unless they commit one.' % (', '.join(safe), o, s))
    if setup['win']['type'] in ('cash', 'most_cash') and any(max(map(abs, start_of(setup, s))) > 900 for s in 'AB'):
        found.append('All shops are in the central city, and robbing them is the only income. A team that starts elsewhere has a long way.')
    for i, s in enumerate('AB'):
        words = ' '.join([setup['tasks'][i], *(a.get('task', '') for a in members(setup, s))])
        if not setup['crimes'] and re.search(r'\b(rob|robs|robbing|robbery|steal|shoot|kill|attack|loot)\b', words, re.I):
            found.append('The task of TEAM %s speaks of a crime, but crimes are off in this match. Tick CRIMES ALLOWED, or change the task.' % s)
    if 'construction' in setup:
        c, cheap = setup['construction'], min(map(cost, setup['construction']['blueprints']))
        if c['money'] < cheap:
            found.append('The cheapest allowed building needs material for $%d, the teams start with $%d: none can be finished.' % (cheap, c['money']))
        for s, t in zip('AB', c['teams']):
            hands = c['workers'] or any(a['role'] == 'worker' for a in members(setup, s))
            if not hands and c['money'] < cheap + RULES['worker_price']:
                found.append('TEAM %s has nobody who can build: give it workers, or money to hire one ($%d).' % (s, RULES['worker_price']))
            regions = {PLOTS[p]['region'] for p in t['plots']}
            yard = YARDS[PLOTS[t['plots'][0]]['region']]
            if len(regions) > 1:
                found.append('The plots of TEAM %s are in different places (%s): long ways.' % (s, ', '.join(sorted(regions))))
            ways = [math.dist((PLOTS[p]['x'], PLOTS[p]['z']), (yard['x'], yard['z'])) for p in t['plots'] if PLOTS[p]['region'] == PLOTS[t['plots'][0]]['region']]
            if min(ways) > FAR:
                found.append('The nearest plot of TEAM %s is %d m from the builder\'s yard: the first delivery takes minutes. Plots in Eastport, Westhaven or Northridge are nearer.' % (s, min(ways)))
            if math.dist(start_of(setup, s), (yard['x'], yard['z'])) > 900:
                found.append('TEAM %s starts far from the builder\'s yard of its plot.' % s)
    return found


# ---- files

def load_all():
    """{id: {'setup': ..., 'preset': bool}} or {'error': ...} for a file that cannot be used; presets first"""
    found = {}
    for folder, preset in ((PRESETS, True), (SAVED, False)):
        rows = []
        for name in sorted(os.listdir(folder)) if os.path.isdir(folder) else ():
            if not name.endswith('.json'):
                continue
            try:
                with open(os.path.join(folder, name), encoding='utf-8') as f:
                    raw = json.load(f)
                ids = {a.get('id') for a in raw['agents']}
                if not preset and not {'A1', 'B1'} <= ids:
                    continue            # for other programs: its agents have other names
                rows.append((raw.get('order', 99), name[:-5], {'setup': read(raw), 'preset': preset}))
            except Bad as e:
                rows.append((99, name[:-5], {'error': str(e), 'preset': preset}))
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                if not preset:
                    rows.append((99, name[:-5], {'error': 'The file is not a scenario.', 'preset': preset}))
        for _, name, row in sorted(rows, key=lambda r: r[:2]):
            found.setdefault(name, row)
    return found


def save(raw, title, replace, safe=lambda t: True):
    """write scenarios/saved/NAME.json and return its name. safe: False when the text holds a secret"""
    title = text(title, 60)
    name = slug(title)
    if not name:
        raise Bad('Give the scenario a name with letters or digits.')
    path = os.path.join(SAVED, name + '.json')
    if os.path.exists(os.path.join(PRESETS, name + '.json')):
        raise Bad('"%s" is a preset. Choose another name.' % name)
    if os.path.lexists(path):
        try:
            with open(path, encoding='utf-8') as f:
                mine = json.load(f).get('made_by') == 'dashboard'
        except (OSError, ValueError, AttributeError):
            mine = False
        if not mine:
            raise Bad('scenarios/saved/%s.json was not made here. Choose another name.' % name)
        if not replace:
            raise Bad('EXISTS: "%s" is already saved. Press SAVE again to replace it.' % name)
    setup = read(dict(raw, name=name, title=title.upper()))
    data = json.dumps(dict(setup, made_by='dashboard'), indent=2, ensure_ascii=False) + '\n'
    if not safe(data):
        raise Bad('A task or name contains an API key. Remove it first.')
    os.makedirs(SAVED, exist_ok=True)
    with open(path + '.tmp', 'w', encoding='utf-8') as f:
        f.write(data)
    os.replace(path + '.tmp', path)
    return name
