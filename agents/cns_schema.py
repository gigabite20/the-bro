# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 gigabite20
"""The names and rules of the CNS protocol for Python programs, read from protocol/cns_schema.json. Nothing of it is
written down a second time: the agents, the dashboard and the mock model take roles, actions, prices and hints from here."""
import json, os, re

PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'protocol', 'cns_schema.json')
with open(PATH, encoding='utf-8') as _f:
    S = json.load(_f)

VERSION = S['cns_version']
ROLES, ALIASES = S['roles'], S['role_aliases']
CRIME = tuple(r for r, v in ROLES.items() if v['kind'] == 'crime')
ACTIONS = S['actions']
CONSTRUCTION = tuple(a for a, v in ACTIONS.items() if v.get('group') == 'construction')
ADVICE = {e: v['advice'] for e, v in S['errors'].items() if 'advice' in v}
MATERIALS, BLUEPRINTS, STAGES = S['materials'], S['blueprints'], S['stages']
VANS, MODELS, WEAPONS = S['cargo_vans'], S['vehicle_models'], S['weapons']
RULES = S['construction_rules']
WINS, STATES, EVENTS = S['win'], S['states'], S['events']
WAITS = tuple(S['waits'])
NO_MATERIAL = ('materials missing', 'money missing')            # of them: these hold up a building until somebody delivers


def wait_reason(text):
    """which of WAITS a waits_for is, whatever number is in it; '' for an empty or unknown one"""
    return next((w for w in WAITS if re.fullmatch(re.escape(w).replace(r'\{n\}', '[1-9][0-9]*'), text)), '')


def unknown_texts(obs):
    """all texts of an observation that are not in the schema letter for letter, for tests"""
    out = [(k, obs[k]) for k, known in (('ended', S['ended']), ('intent', S['intents'])) if obs[k] and obs[k] not in known]
    out += [('action', obs['action'])] if obs['action'] and obs['action'] not in ACTIONS and obs['action'] not in ('arrested', 'escaped', 'dead') else []
    out += [('state', o['state']) for o in obs['others'] if o['state'] not in STATES] + [('role', r) for r in [obs['role']] + [o['role'] for o in obs['others']] if r not in ROLES]
    for p in obs.get('construction', {}).get('plots', ()):
        out += [('waits_for', p['waits_for'])] if p['waits_for'] and not wait_reason(p['waits_for']) else []
        out += [('stage_name', p['stage_name'])] if p['stage_name'] not in STAGES else []
        out += [('blueprint', p['blueprint'])] if p['blueprint'] and p['blueprint'] not in BLUEPRINTS else []
    return out


def kind(role):
    """'crime', 'law' or 'civil'"""
    return ROLES[ALIASES.get(role, role)]['kind'] if ALIASES.get(role, role) in ROLES else 'civil'


def usage(action, without=()):
    """go_to {x,z,speed?}: an action as the prompts show it"""
    params = [p + ('' if v.get('required') else '?') for p, v in ACTIONS[action]['params'].items() if p not in without]
    return action + (' {%s}' % ','.join(params) if params else '')


def pieces(blueprint):
    """{material: pieces} of a whole building"""
    return {m: n for i, m in enumerate(MATERIALS) if (n := sum(row[i] for row in BLUEPRINTS[blueprint]['materials']))}


def cost(blueprint):
    return sum(n * MATERIALS[m] for m, n in pieces(blueprint).items())
