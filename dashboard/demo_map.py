# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 gigabite20
"""An invented map for the match setup while the game is not installed.

The map of THE BRO is not part of this repository. server.py asks an installed game for it (option --cns-places) and keeps it in
dashboard/world.json. Without a game this one is shown: the places have the names that the protocol uses, so that a scenario can be
written and checked, but the streets, shops, plots and yards are made up here by simple rules. The format is described in
protocol/CNS_PROTOCOL.md, "Places"."""

HALF, CELL = 6400, 80
CITIES = {'CENTRAL CITY': (0, 0), 'WESTHAVEN': (-3328, -2560), 'EASTPORT': (2816, -3072), 'NORTHRIDGE': (-3072, 2816), 'SUNCOAST': (3072, 2816), 'HIGHLAND': (0, 4096)}
TOWNS = {'PINEFORD': (-4608, -4608), 'REDMESA': (-2560, -4608), 'FARMWELL': (0, -4608), 'STONEBAY': (2560, -4608), 'SEACLIFF': (4608, -4608),
         'OAKGLEN': (-4608, -2048), 'MILLFIELD': (-2048, -2048), 'BRIDGEWICK': (2048, -2048), 'IRONFORD': (4608, -2048), 'WESTMERE': (-4608, 0),
         'ASHVALE': (-2304, 0), 'CROSSDALE': (2304, 0), 'BAYFIELD': (4608, 0), 'LAKEWOOD': (-4608, 2048), 'RIDGEMONT': (-2048, 2048),
         'GREENHOLLOW': (2048, 2048), 'TIDEWATER': (4608, 2048), 'SILVERPINE': (-4608, 4608), 'MOORLAND': (-2304, 4608), 'CAPEPOINT': (4608, 4608)}
YARD = (150, -150)          # of the central city; its plots are far from it on purpose, so that the warning about long ways can be seen


def streets(x, z, reach, step):
    """a square grid around a point"""
    lines = range(-reach, reach + 1, step)
    return [(x + i, z - reach, x + i, z + reach) for i in lines] + [(x - reach, z + i, x + reach, z + i) for i in lines]


def ground():
    """rows from north to south: sea at the edge, a round lake in the west, stripes of forest"""
    size, rows = 2 * HALF // CELL, []
    for j in range(size):
        row = ''
        for i in range(size):
            x, z = i * CELL - HALF, j * CELL - HALF
            row += '~' if max(abs(x), abs(z)) > 5800 or (x + 1100) ** 2 + (z - 1100) ** 2 < 600 ** 2 else 'f' if (i // 9 + j // 7) % 5 == 0 else '.'
        rows.append(row)
    return rows


def world():
    """the map in the format of --cns-places"""
    places, plots, yards, roads = [], [], [], []
    settlements = [(n, 'city', *p) for n, p in CITIES.items()] + [(n, 'town', *p) for n, p in TOWNS.items()]
    for number, (name, kind, x, z) in enumerate(settlements):
        central = name == 'CENTRAL CITY'
        places.append({'name': name, 'kind': kind, 'x': x, 'z': z})
        roads += streets(x, z, *((600, 120) if central else (300, 100) if kind == 'city' else (160, 80)))
        if central:
            yards.append({'x': YARD[0], 'z': YARD[1], 'region': name})
            spots = [(sx * a, sz * b) for a, b in ((450, 330), (330, 570)) for sx in (-1, 1) for sz in (1, -1)]
            spots = sorted(spots, key=lambda p: (p[0] > 0 and p[1] < 0, p))             # the ones near the yard last
        else:
            yards.append({'x': x + 20, 'z': z + 20, 'region': name})
            spots = [(x + 110, z + 30), (x + 30, z - 70), (x - 70, z + 10), (x + 10, z + 110)][:4 if kind == 'city' else 2]
            places.append({'name': name + ' LANDMARK', 'kind': 'landmark', 'x': x + 140, 'z': z - 140})
        if kind == 'city':
            places += [{'name': '%s %s' % (name.title(), part), 'kind': 'district', 'x': x + dx, 'z': z + dz} for part, dx, dz in (('North', 0, -220), ('South', 0, 220))]
        plots += [{'id': 10 * number + i, 'x': px, 'z': pz, 'region': name} for i, (px, pz) in enumerate(spots, 1)]
        for _, _, x2, z2 in sorted(settlements, key=lambda s: abs(s[2] - x) + abs(s[3] - z))[1:3]:           # a road to the two nearest ones
            roads += [(x, z, x2, z), (x2, z, x2, z2)]
    places += [{'name': 'CITY HOSPITAL', 'kind': 'landmark', 'x': 200, 'z': 260}, {'name': 'CITY POLICE STATION', 'kind': 'landmark', 'x': -400, 'z': -200}]
    places += [{'name': 'SHOP %d' % n, 'kind': 'shop', 'x': -460 + 115 * (n - 1), 'z': (-80, 160, 400)[n % 3]} for n in range(1, 11)]
    return {'half': HALF, 'cell': CELL, 'demo': True, 'places': places, 'plots': plots, 'yards': yards, 'ground': ground(),
            'roads': [round(v) for line in roads for v in line]}
