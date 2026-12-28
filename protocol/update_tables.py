#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 gigabite20
"""Writes the tables of CNS_PROTOCOL.md, which are made from cns_schema.json.

    python3 protocol/update_tables.py            write them
    python3 protocol/update_tables.py --check    change nothing, end with 1 when they are out of date"""
import json, os, re, sys

HERE = os.path.dirname(os.path.abspath(__file__))
DOC = os.path.join(HERE, 'CNS_PROTOCOL.md')

with open(os.path.join(HERE, 'cns_schema.json'), encoding='utf-8') as _f:
    S = json.load(_f)


def total(blueprint):
    return [sum(row[m] for row in blueprint['materials']) for m in range(len(S['materials']))]


def cost(blueprint):
    return sum(n * price for n, price in zip(total(blueprint), S['materials'].values()))


# ---- the tables of the document, between <!-- schema:NAME --> and <!-- /schema -->

def table(head, rows):
    line = lambda r: '| ' + ' | '.join(str(x).replace('|', '\\|') for x in r) + ' |'
    return '\n'.join([line(head), '| ' + ' | '.join('---' for _ in head) + ' |', *map(line, rows)])


def limits(p):
    text = ['needed' if p.get('required') else 'optional']
    if p['type'] in ('id', 'place', 'weapon', 'material', 'blueprint', 'bool'):
        text.insert(0, {'id': 'id of an agent', 'place': 'name of a region'}.get(p['type'], p['type']))
    if 'max' in p:
        text.append('%g to %g%s' % (p.get('min', 0), p['max'], ' ' + p['unit'] if 'unit' in p else '') if p['type'] == 'number' else 'at most %d characters' % p['max'])
    if p.get('clamp'):
        text.append('beyond that the limit counts')
    if p.get('note'):
        text.append(p['note'])
    return ', '.join(text)


def part_table(name):
    return table(['Field', 'Meaning'], [('`%s`' % k, v or k.replace('_', ' ')) for k, v in S['observation_parts'][name].items()])


def sections():
    who = lambda a: 'all' if a['roles'] == 'all' else ', '.join('`%s`' % r for r in a['roles'])
    act = lambda group: table(['Action', 'What it does', 'Parameters', 'Roles'], [
        ('`%s`' % n, a['does'] + ('. Ends when ' + a['until'] if a.get('until') else ''), '<br>'.join('`%s`: %s' % (p, limits(v)) for p, v in a['params'].items()) or 'none', who(a))
        for n, a in S['actions'].items() if a.get('group', '') == group])
    prices = list(S['materials'])
    rules = S['construction_rules']
    return {
        'version': '`cns_version` is **%d**.' % S['cns_version'],
        'roles': table(['Role', 'Kind', 'Also written'], [('`%s`' % r, v['kind'], ', '.join('`%s`' % a for a, t in S['role_aliases'].items() if t == r)) for r, v in S['roles'].items()])
        + '\n\n' + '\n'.join('- `%s`: %s.' % kv for kv in S['role_kinds'].items()),
        'actions': act(''),
        'construction_actions': act('construction'),
        'observation': table(['Field', 'Meaning'], [('`%s`' % k, v or k.replace('_', ' ')) for k, v in S['observation'].items()]),
        **{'observation_' + k: part_table(k) for k in S['observation_parts']},
        'ended': '\n'.join('- `%s`%s' % (k, ': ' + v if v else '') for k, v in S['ended'].items()),
        'waits': '\n'.join('- `%s`: %s' % (k.format(n='N'), v[0].upper() + v[1:]) for k, v in S['waits'].items()),
        'intents': ', '.join('`%s`' % i for i in S['intents']),
        'errors': table(['Error', 'In answer to', 'What helps'], [('`%s`' % e, v['in'], v.get('advice', '')) for e, v in S['errors'].items()]),
        'streets': ', '.join('`%s`' % i for i in S['streets']),
        'win': table(['Type', 'Won by', 'Crimes', 'Fields'], [('`%s`' % w, v['won_by'], 'allowed' if v['crimes'] else 'off', ', '.join('`%s`' % f for f in (['team'] if v['one_team'] else []) + v['fields'])) for w, v in S['win'].items()]),
        'scenario': table(['Field', 'Type', 'Read by', 'Note'], [('`%s`' % k, v['type'], v['by'], v.get('note', '') + (' Default: %s.' % json.dumps(v['default']) if 'default' in v else '')) for k, v in S['scenario'].items()]),
        'events': table(['Type', 'Fields'], [('`%s`' % e, ', '.join('`%s`' % f for f in v['fields']) + ''.join('; %s: ' % k + ', '.join('`%s`' % x for x in v[k]) for k in ('kinds', 'reasons', 'crimes') if k in v) + ('. ' + v['note'][0].upper() + v['note'][1:] if 'note' in v else '')) for e, v in S['events'].items()]),
        'end_reasons': ', '.join('`%s`' % r for r in S['end_reasons']),
        'stream': table(['Kind', 'Meaning'], [('`%s`' % k, v) for k, v in S['stream'].items()]),
        'names': 'Weapons: %s. Vehicle models: %s.' % tuple(', '.join('`%s`' % n for n in S[k]) for k in ('weapons', 'vehicle_models')),
        'blueprints': table(['Blueprint', *(m.capitalize() for m in prices), 'Pieces', 'Cost', 'Work'],
                            [('`%s`' % n, *total(b), sum(total(b)), '$%d' % cost(b), '%d s for one worker' % b['work']) for n, b in S['blueprints'].items()]),
        'construction_rules': '\n'.join('- ' + t for t in (
            'A piece costs %s.' % ', '.join('$%d (%s)' % (v, k) for k, v in S['materials'].items()),
            'Cargo vans: %s.' % ', '.join('`%s` for %d pieces' % kv for kv in S['cargo_vans'].items()),
            'Stages: %s. They take %s of the work.' % (', '.join(S['stages'][1:]), ', '.join('%d%%' % round(x * 100) for x in rules['stage_work'])),
            'A hired worker costs $%d. A team has at most %d, a plot at most %d at a time; two build twice as fast as one.' % (rules['worker_price'], rules['team_workers'], rules['plot_workers']),
            'In normal play the yards are open from %d to %d o\'clock, in a match always.' % (rules['yard_opens'], rules['yard_closes']),
            'A van that stands can unload in the delivery zone (%d m around `pos`) and up to %d m from the edge of the plot. Where the road ends before the plot, the driver parks and walks the rest: `deliver` then takes the van that the team has parked there.' % (rules['zone_radius'], rules['deliver_reach']),
            'A vehicle on a plot stops the work there. Without a driver it is towed to the street after %d s.' % rules['tow_s'],
            'Score: the cost of finished buildings, and %d%% of the cost of the work done on unfinished ones.' % (rules['unfinished_share'] * 100))),
    }


def document(text):
    made, used = sections(), set()

    def fill(m):
        if m.group(1) not in made:
            raise SystemExit('CNS_PROTOCOL.md asks for an unknown table: ' + m.group(1))
        used.add(m.group(1))
        return '<!-- schema:%s -->\n%s\n<!-- /schema -->' % (m.group(1), made[m.group(1)])
    text = re.sub(r'<!-- schema:(\w+) -->\n.*?<!-- /schema -->', fill, text, flags=re.S)
    missing = set(made) - used
    if missing:
        raise SystemExit('CNS_PROTOCOL.md has no place for: ' + ', '.join(sorted(missing)))
    return text


def main():
    check = '--check' in sys.argv
    with open(DOC, encoding='utf-8') as f:
        old = f.read()
    new = document(old)
    if new != old and not check:
        with open(DOC, 'w', encoding='utf-8') as f:
            f.write(new)
    print('up to date' if new == old else 'out of date: CNS_PROTOCOL.md' if check else 'written: CNS_PROTOCOL.md')
    return check and new != old


if __name__ == '__main__':
    sys.exit(main())
