# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 gigabite20
"""An example of a longer program for one agent: it builds a house through CNS, from buying the material to the roof, and says what happens.

    python3 agents/examples/play_house.py [--practice] [--speed 4] [--binary FILE] [--out FOLDER]

It needs the game. --practice: no window and no pictures. Steps, logs and pictures go to --out, else to a new temporary folder; the save folder is temporary too."""
import argparse, atexit, json, math, os, re, shutil, socket, subprocess, sys, tempfile, threading, time
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.dirname(HERE))
from cns_client import CNSClient, run                                               # noqa: E402
import cns_schema                                                                # noqa: E402
from cns_schema import BLUEPRINTS, MATERIALS, RULES, VANS, VERSION                   # noqa: E402

ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter); ap.add_argument('--practice', action='store_true'); ap.add_argument('--speed', type=float, default=1)
ap.add_argument('--binary', default=os.environ.get('THE_BRO_GAME') or os.path.join(ROOT, 'game', 'THE-BRO-linux')); ap.add_argument('--out', default=''); args = ap.parse_args()
if not os.path.isfile(args.binary):
    sys.exit('The game is not at %s. Say where it is with --binary, or with THE_BRO_GAME in the environment.' % args.binary)
SAVE = tempfile.mkdtemp(prefix='cns-house-save-'); OUT = os.path.abspath(args.out) if args.out else tempfile.mkdtemp(prefix='cns-house-'); os.makedirs(OUT, exist_ok=True)
atexit.register(shutil.rmtree, SAVE, True)
NAMES = list(MATERIALS); began = time.time(); notes, shots = [], []
report = open(OUT + '/steps.txt', 'w')


def say(text):
    line = '%6.1f s  %s' % (time.time() - began, text); print(line, flush=True); report.write(line + '\n'); report.flush()


def note(text):
    notes.append(text); say('NOTE  ' + text)


ENDED = cns_schema.S['ended']


def flat(a, b): return math.hypot(a[0] - b[0], a[-1] - b[-1])


def rows(d): return ' '.join('%s %d' % (k, v) for k, v in d.items() if v) or 'nothing'


CLOSE_WINDOW = '''
import ctypes, sys
x = ctypes.CDLL('libX11.so.6')
x.XOpenDisplay.restype = ctypes.c_void_p
x.XInternAtom.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
x.XInternAtom.restype = ctypes.c_ulong
class Message(ctypes.Structure):
    _fields_ = [('type', ctypes.c_int), ('serial', ctypes.c_ulong), ('sent', ctypes.c_int), ('display', ctypes.c_void_p),
                ('window', ctypes.c_ulong), ('kind', ctypes.c_ulong), ('format', ctypes.c_int), ('data', ctypes.c_long * 5), ('rest', ctypes.c_long * 24)]
d, w = x.XOpenDisplay(None), int(sys.argv[1])
m = Message(type=33, display=d, window=w, kind=x.XInternAtom(d, b'WM_PROTOCOLS', 0), format=32)
m.data[0] = x.XInternAtom(d, b'WM_DELETE_WINDOW', 0)
x.XSendEvent.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int, ctypes.c_long, ctypes.c_void_p]
x.XSendEvent(d, w, 0, 0, ctypes.byref(m))
x.XCloseDisplay.argtypes = [ctypes.c_void_p]
x.XCloseDisplay(d)
'''             # what a click on the X of the window sends


def x11(*what): return subprocess.run(['xprop', *what], capture_output=True, text=True).stdout


class Game:
    """the game with one scenario, or without: then it is the normal game with its save"""
    def __init__(self, scenario, log):
        with socket.socket() as s:
            s.bind(('127.0.0.1', 0)); self.port = s.getsockname()[1]
        self.err = open('%s/%s.txt' % (OUT, log), 'w'); self.frame = None
        look = ['--headless'] if args.practice else ['--cns-stream']
        self.p = subprocess.Popen([args.binary, '--windowed', '--size', '1280x720', '--cns', str(self.port), '--cns-hz', '2', '--cns-spectator', '--timescale', str(args.speed),
                                   '--save-inputs', os.devnull, '--cns-log', '%s/%s.jsonl' % (OUT, log), *look, *(['--cns-scenario', scenario] if scenario else [])],
                                  env=dict(os.environ, BRO_SAVE_DIR=SAVE), stdout=self.err, stderr=self.err)
        end = time.time() + 60
        while True:
            try:
                socket.create_connection(('127.0.0.1', self.port), 1).close(); break
            except OSError:
                if self.p.poll() is not None or time.time() > end:
                    sys.exit('the game did not start: exit code %s, see %s' % (self.p.poll(), self.err.name))
                time.sleep(0.2)
        if not args.practice:
            threading.Thread(target=self.stream, daemon=True).start()

    def stream(self):
        try:
            with socket.create_connection(('127.0.0.1', self.port)) as s:
                s.sendall(json.dumps({'hello': 'cns', 'cns_version': VERSION, 'agent_id': 'view', 'stream': True, 'fps': 5}).encode() + b'\n')
                f = s.makefile('rb'); f.readline()
                while line := f.readline():
                    self.frame = f.read(json.loads(line)['size'])
        except (OSError, ValueError):
            pass

    def photo(self, plot, name, wait=3):
        if args.practice:
            return
        cam = CNSClient(port=self.port, agent_id='camera', spectator=True); cam.handshake()
        cam._send({'camera': 'plot', 'plot': plot}); answer = cam.recv_message(); time.sleep(wait)
        if self.frame and answer.get('ok'):
            path = '%s/%s.jpg' % (OUT, name); open(path, 'wb').write(self.frame); shots.append(path); say('PICTURE  %s' % path)
        else:
            note('no picture %s: camera answered %s' % (name, answer))
        cam.close()

    def stop(self):
        if self.p.poll() is None and not args.practice:            # like a player: close the window, then the game may save
            w = [x for x in re.findall(r'0x[0-9a-f]+', x11('-root', '_NET_CLIENT_LIST')) if re.search(r'= %d\b' % self.p.pid, x11('-id', x, '_NET_WM_PID'))]
            for x in w:
                subprocess.run([sys.executable, '-c', CLOSE_WINDOW, str(int(x, 16))])
            try:
                return '%s (window closed normally)' % self.p.wait(10)
            except subprocess.TimeoutExpired:
                note('closing the window did not end the game (windows: %s)' % w)
        if self.p.poll() is None:
            self.p.terminate()
        try:
            return self.p.wait(15)
        except subprocess.TimeoutExpired:
            note('the game did not stop within 15 s'); self.p.kill(); return self.p.wait()


class Player:
    def __init__(self, game):
        self.game, self.plot, self.seen, self.stages, self.odd, self.hired, self.shown = game, None, (None, None), [], set(), 0, 0
        self.c = CNSClient(port=game.port, agent_id='me'); say('handshake -> %s' % self.c.handshake()); self.look()

    def look(self):
        self.take(self.c.recv_obs(20)); return self.o

    def take(self, o):
        """a new observation: reports every new stage of the plot"""
        self.o, self.site = o, o.get('construction') or {}
        if o['ended'] and o['ended'] not in ENDED and o['ended'] not in self.odd:
            self.odd.add(o['ended']); note('"ended" is %r, which is not in the schema (nearest: %r)' % (o['ended'], next((e for e in ENDED if e.startswith(o['ended'][:12])), None)))
        if self.hired and self.mine() and self.mine()['progress'] > 0:
            say('first progress %.0f s of play after the first worker was hired' % (o['time'] - self.hired)); self.hired = 0
        if o['time'] - self.shown > 20 and self.mine():
            self.shown = o['time']; q = self.mine(); say('... %s at %.0f, %.0f, %.0f m/s | %s | workers %s, waits for: %s' % (
                o['intent'], o['pos'][0], o['pos'][-1], o['vehicle_speed'], self.status(), q['workers'], q['waits_for'] or '-'))
        p = self.mine()
        if p and p['blueprint'] and (p['stage'], p['finished']) != self.seen:
            self.seen = (p['stage'], p['finished']); self.stages.append((o['time'], p['stage'], p['stage_name'], p['progress']))
            say('STAGE  %d %s, progress %.0f %%, on site: %s, still needs: %s, workers %s, waits for: %s [game time %.0f s]' % (
                p['stage'], p['stage_name'], 100 * p['progress'], rows(p['site']), rows(p['needs']), p['workers'], p['waits_for'] or '-', o['time']))
            if p['stage'] or p['finished']:
                picture = 'stage-%d-%s' % (p['stage'], 'finished' if p['finished'] else p['stage_name'])
                if not any(s.endswith('/%s.jpg' % picture) for s in shots):       # not again after the reload
                    threading.Thread(target=self.game.photo, args=(p['id'], picture, 2), daemon=True).start()

    def mine(self): return next((p for p in self.site.get('plots', ()) if p['id'] == self.plot), None)

    def status(self):
        p = self.mine()
        return '$%s | stock: %s | van: %s | %s' % (self.site.get('money'), rows(self.site.get('stock', {})), rows(self.site.get('cargo', {})),
                                                   'plot %d: stage %d %s, %.0f %%' % (p['id'], p['stage'], p['stage_name'], 100 * p['progress']) if p else 'no plot yet')

    def do(self, what, action, expect=None, **kw):
        """one order; expect: the refusal that I want to see"""
        self.c.send_action(action, **kw)
        while True:
            m = self.c.recv_message(20)
            if 'obs' in m:
                self.take(m['obs'])
            elif 'ok' in m:
                break
        self.look(); short = '%s(%s)' % (action, ', '.join('%s=%s' % kv for kv in kw.items()))
        say('%s: %s -> %s | %s' % (what, short, json.dumps({k: v for k, v in m.items() if k != 'action'}), self.status()))
        if expect is not None and m.get('error') != expect:
            note('expected the refusal "%s" for %s, got %s' % (expect, short, m))
        if expect is None and not m['ok']:
            note('refused: %s -> %s' % (short, m))
        return m

    def until(self, what, good, limit):
        """waits, in game time; False when it takes too long or the order ends without success"""
        start = self.o['time']; stuck = 0
        while self.o['time'] - start < limit:
            if good(self.o):
                say('%s after %.0f s of play | at %.0f, %.0f' % (what, self.o['time'] - start, self.o['pos'][0], self.o['pos'][-1])); return True
            if self.o['blocked'] >= stuck + 10:
                stuck = self.o['blocked']; note('blocked for %.0f s at %.0f, %.0f (%s, in vehicle: %s)' % (stuck, self.o['pos'][0], self.o['pos'][-1], self.o['intent'], self.o['in_vehicle']))
            if self.o['ended'] and self.o['intent'] == 'none' and self.o['time'] - start > 2 and not good(self.o):
                note('%s: the order ended with "%s" at %.0f, %.0f' % (what, self.o['ended'], self.o['pos'][0], self.o['pos'][-1])); return False
            self.look()
        note('%s: not within %d s, now at %.0f, %.0f, intent %s, ended "%s"' % (what, limit, self.o['pos'][0], self.o['pos'][-1], self.o['intent'], self.o['ended'])); return False

    def board(self):
        """to the wheel of a cargo van"""
        for _ in range(4):
            if self.o['in_vehicle'] and self.site.get('cargo_room', 0) + sum(self.site.get('cargo', {}).values()) > 0:
                return True
            vans = sorted((flat(v['pos'], self.o['pos']), v['id'], v['model']) for v in self.o['vehicles'] if v['model'] in VANS and not v['driver'])
            if not vans:
                note('no cargo van in sight: %s' % [(v['id'], v['model']) for v in self.o['vehicles']]); self.look(); time.sleep(1); continue
            self.do('take the %s, %.0f m away' % (vans[0][2], vans[0][0]), 'enter_vehicle', id=vans[0][1])
            self.until('at the wheel', lambda o: o['in_vehicle'], 90)
        return self.o['in_vehicle']

    def drive(self, what, spot, near):
        """to a spot; three tries: another speed, then a point beside it"""
        for x, z, speed in ((spot[0], spot[-1], 16), (spot[0], spot[-1], 9), (spot[0] + 5, spot[-1] + 5, 7)):
            if not self.board():
                return False
            began_at = self.o['time']; self.do('drive to %s, %.0f m' % (what, flat(spot, self.o['pos'])), 'drive_to', x=round(x, 1), z=round(z, 1), speed=speed)
            if self.until('arrived at ' + what, lambda o: o['ended'] == 'arrived' and o['time'] - began_at > 1, 300):
                rolls, d = self.o['vehicle_speed'], flat(spot, self.o['pos'])
                say('arrived %.1f m from the point at %.1f m/s, %s' % (d, rolls, 'at the wheel' if self.o['in_vehicle'] else 'on foot: the van stands before it'))
                if rolls > 0.5:
                    note('it says "arrived" at %.1f m/s' % rolls)
                if d <= near:                         # whatever comes next is ordered at once, also on foot
                    return True
                note('stopped too far from %s: %.1f m, needed %.1f m, in vehicle: %s' % (what, d, near, self.o['in_vehicle']))
        return False


def main():
    say('output in %s, save folder %s' % (OUT, SAVE))
    g = Game(HERE + '/house.json', 'match'); say('game started, port %d, pid %d' % (g.port, g.p.pid)); done = False
    try:
        me = Player(g); o = me.o
        say('I am %s (%s) at %.0f, %.0f | team money $%s, own cash $%s' % (o['id'], o['role'], o['pos'][0], o['pos'][-1], me.site.get('money'), o['cash']))
        if 'yard_pos' not in me.site:
            sys.exit('There is no construction in this world. This example needs the game; the stand-in world is not enough.')
        say('nearest yard at %s, %.0f m, open: %s | allowed: %s' % (me.site['yard_pos'], me.site['yard_dist'], me.site['yard_open'], me.site['blueprints']))
        free = sorted((flat(p['pos'], me.site['yard_pos']), p['id'], p['pos']) for p in me.site['plots'] if not p['blueprint'] and p['team'] in (-1, o['team']))
        say('free plots by distance from the yard: %s' % ', '.join('%d (%.0f m)' % (i, d) for d, i, _ in free))
        house = BLUEPRINTS['house']; need = dict(zip(NAMES, map(sum, zip(*house['materials'])))); price = sum(MATERIALS[m] * n for m, n in need.items())
        say('house needs %s = %d pieces, $%d; two workers $%d; I have $%d' % (rows(need), sum(need.values()), price, 2 * RULES['worker_price'], me.site['money']))
        for i, (m, n) in enumerate(zip(('foundation', 'frame', 'walls', 'roof'), house['materials'])):
            say('  stage %d %s: %s' % (i + 1, m, rows(dict(zip(NAMES, n)))))
        me.do('test: buy away from the yard', 'buy_material', expect='no yard nearby' if me.site['yard_dist'] > 14 else 'not enough money', material='steel', count=200)
        for _, plot, _ in free:                       # the next plot if one does not work
            me.plot = plot
            if me.do('start the house on plot %d' % plot, 'build', plot=plot, blueprint='house')['ok']:
                break
        zone = me.mine()['pos']
        if not me.drive('the yard', me.site['yard_pos'], RULES['yard_reach'] - 2):
            return note('never reached the yard') or 1
        me.do('test: too expensive', 'buy_material', expect='not enough money', material='steel', count=200)
        me.do('test: nothing bought yet', 'load', expect='nothing to load')
        for m, n in need.items():
            me.do('buy', 'buy_material', material=m, count=int(n))
        if me.site['money'] != 1000 - price:
            note('money is $%s after buying, expected $%s' % (me.site['money'], 1000 - price))
        order = [(NAMES[i], n) for stage in house['materials'] for i, n in enumerate(stage) if n]           # what is built first is brought first
        trip = 0
        while any(me.mine()['needs'].values()) and trip < 5:
            trip += 1; say('--- trip %d' % trip)
            if not me.drive('the yard', me.site['yard_pos'], RULES['yard_reach'] - 2):
                return note('never reached the yard') or 1
            if not me.o['in_vehicle']:                 # material is loaded at the wheel
                me.board()
            for i, (m, n) in enumerate(order):
                n = min(n, me.site['cargo_room'], me.site['stock'].get(m, 0))
                if n > 0 and me.do('load', 'load', material=m, count=int(n))['ok']:
                    order[i] = (m, order[i][1] - n)
            if trip == 1:
                me.do('test: unload at the yard', 'deliver', expect='van is not at the plot', plot=me.plot)
            if not me.drive('plot %d' % me.plot, zone, RULES['zone_radius'] - 1):
                return note('never reached the plot') or 1
            before = dict(me.site['cargo']); me.do('unload', 'deliver', plot=me.plot)
            if any(me.site['cargo'].values()):
                note('still in the van after the delivery: %s (before: %s)' % (rows(me.site['cargo']), rows(before)))
            if trip == 1:
                for _ in range(2):
                    me.do('hire', 'hire_worker', plot=me.plot); me.hired = me.hired or me.o['time']
        me.do('work myself', 'assign_worker', plot=me.plot)
        last = me.o['time']
        while not me.mine()['finished'] and me.o['time'] - last < 600:
            me.look()
        done = me.mine()['finished']; say('FINISHED: %s | %s | my last order ended with "%s"' % (done, me.status(), me.look()['ended']))
        me.do('test: build on the finished plot', 'build', expect='plot is finished', plot=me.plot, blueprint='house')
        time.sleep(3); g.photo(me.plot, 'house-finished', 4)
        say('stages seen: %s' % ', '.join('%s at %.0f s' % (s[2] + (' (finished)' if i == len(me.stages) - 1 and done else ''), s[0]) for i, s in enumerate(me.stages)))
        say('played %.0f s of game time, %.0f s of real time' % (me.o['time'], time.time() - began))
    finally:
        say('game stopped, exit code %s' % g.stop())
    say('--- save and reload'); say('files in the save folder: %s' % (os.listdir(SAVE) or 'none'))
    for scenario, name in ((HERE + '/house.json', 'the same match again'), (None, 'the normal game')):
        g = Game(scenario, 'reload-' + ('match' if scenario else 'normal'))
        try:
            if scenario:
                again = Player(g); again.plot = me.plot; again.look(); p = again.mine(); stays = bool(p and p['finished'])
                say('%s: plot %d has "%s", stage %s, finished %s -> the house %s' % (name, me.plot, p and p['blueprint'], p and p['stage'], p and p['finished'], 'is there' if stays else 'is GONE'))
                if done and not stays:
                    note('the finished house does not stay after a restart of the match')
            else:
                me2 = CNSClient(port=g.port, agent_id='me'); say('%s: handshake -> %s' % (name, me2.handshake())); me2.recv_obs(20); me2.send_action('build', plot=me.plot, blueprint='house')
                m = next(m for m in iter(me2.recv_message, None) if 'ok' in m); say('%s: build(plot=%d) -> %s' % (name, me.plot, m)); time.sleep(2)
            g.photo(me.plot, 'after-reload-' + ('match' if scenario else 'normal'), 4)
        finally:
            say('game stopped, exit code %s; files in the save folder: %s' % (g.stop(), os.listdir(SAVE) or 'none'))
    say('=== built end to end: %s | %d notes' % ('YES' if done else 'NO', len(notes)))
    for n in notes:
        say('  - ' + n)
    return 0 if done else 1


run(main)
