#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 gigabite20
"""CNS dashboard: a local web page that runs AI agents against each other in THE BRO.

    python3 dashboard/server.py        then open the printed URL

One model plays each team and gives orders to all units of that team (A1, A2, B1, ...) in one call; a unit can also
have a model of its own. Between two calls the units carry out their orders by themselves (agents/team.py). API keys are kept in this process only: they never reach a file, a log, a child process or the page.
"""
import signal
if __name__ == '__main__':              # Ctrl-C while the rest is loaded ends it without a traceback; main() has its own way
    signal.signal(signal.SIGINT, signal.SIG_DFL)
import argparse, collections, email.utils, hashlib, hmac, http.server, ipaddress, json, math, os, re, secrets, shutil
import socket, subprocess, sys, tempfile, threading, time, urllib.error, urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
GAME = os.environ.get('THE_BRO_GAME') or os.path.join(ROOT, 'game', 'THE-BRO-linux')
sys.path.insert(0, os.path.join(ROOT, 'agents'))
from cns_client import CNSClient, WrongVersion, check_version                                                       # noqa: E402
import mock_llm_server                                                                  # noqa: E402
from llm_agent import CALLS as APIS, list_models                                        # noqa: E402
from team import OUT, RULES, Pilot, Team as Mind, at, flat, parse_orders                # noqa: E402
sys.path.insert(0, HERE)
import setups                                                                           # noqa: E402

HZ = 2                  # observations per game second; one observation is one step
SIZE = (1280, 720)
REACT_S = 12            # ask a model again after this long even when nothing happened
SILENCE_S = 10          # after so long without an observation the page says that the game hangs
SLOW_S = 6              # a model that takes longer for one decision is slow: its units mostly act without it
ANSWER_S = 30, 60       # a model may take this long for one decision, and for the first one and in step mode
DECIDES_S = 8           # so often a model that is quick and not limited was asked in matches of the owner
HANG_S = 10             # a model that is usually quick is asked again after this long: single calls get lost at every provider
STEP_PATIENCE_S = 90    # step mode: how long the game waits for a model that is limited or fails, before the units go on by themselves


def _p(name, url, api='openai', auth='bearer', model='', local=False):
    return {'name': name, 'url': url, 'api': api, 'auth': auth, 'model': model, 'local': local}


# api: which kind of request; auth: how the key is sent; local: a program on this computer, which needs no key
PROVIDERS = {
    'anthropic': _p('Anthropic', 'https://api.anthropic.com/v1', 'anthropic', 'x-api-key', 'claude-haiku-5-5'),
    'openai': _p('OpenAI', 'https://api.openai.com/v1', model='gpt-4o-mini'),
    'gemini': _p('Google Gemini', 'https://generativelanguage.googleapis.com/v1beta', 'gemini', 'x-goog-api-key', 'gemini-3.5-flash-lite'),
    'openrouter': _p('OpenRouter', 'https://openrouter.ai/api/v1'),
    'groq': _p('Groq', 'https://api.groq.com/openai/v1', model='openai/gpt-oss-20b'),
    'deepseek': _p('DeepSeek', 'https://api.deepseek.com'),
    'mistral': _p('Mistral', 'https://api.mistral.ai/v1'),
    'together': _p('Together', 'https://api.together.ai/v1'),
    'xai': _p('xAI', 'https://api.x.ai/v1'),
    'ollama': _p('Ollama (this computer)', 'http://127.0.0.1:11434/v1', local=True),
    'lmstudio': _p('LM Studio (this computer)', 'http://127.0.0.1:1234/v1', local=True),
    'llamacpp': _p('llama.cpp server (this computer)', 'http://127.0.0.1:8080/v1', local=True),
    'mock': _p('Mock (simple rules, no model)', 'http://127.0.0.1/built-in', 'mock', 'none', 'rules', local=True),
    'custom': _p('Custom', ''),
}


def call_mock(prompt, *_, seen=None, **__):
    """the built-in stand-in for a model: plays by simple rules inside of this process, and nothing leaves it"""
    if seen is not None:
        seen.update(headers={}, tokens=0)
    return mock_llm_server.play(prompt)


CALLS = {**APIS, 'mock': call_mock}
KEPT = '\u2022' * 4          # stands for the value of an extra header that only the server knows
# extra headers whose values are no secrets; the values of all others are removed from texts like keys
PLAIN_HEADERS = {'accept', 'anthropic-beta', 'anthropic-version', 'http-referer', 'openai-organization', 'openai-project',
                 'referer', 'user-agent', 'x-title'}
FIXED_HEADERS = {'connection', 'content-length', 'content-type', 'host', 'transfer-encoding'}
KEY_LIKE = re.compile(r'\b(?:sk|gsk|xai|pk|rk|tgp)[-_][A-Za-z0-9_\-]{8,}|\b(?:AIza|AQ\.)[A-Za-z0-9_\-]{20,}|(?<=Bearer )[^\s"\\]{8,}')


class Refused(setups.Bad):
    """A request that cannot be done now; the text is shown on the page."""


def clock(seconds):
    return '%02d:%02d' % divmod(int(seconds), 60)


def private_host(url):
    host = urllib.parse.urlparse(url).hostname or ''
    if host == 'localhost':
        return True
    try:
        return ipaddress.ip_address(host).is_private
    except ValueError:
        return False


def timed_out(e):
    return isinstance(getattr(e, 'reason', e), TimeoutError)


def explain(e, timeout):
    """(short text for the status bar, full text) for an error from a model call. The full text may repeat the key: it
    must go through Events.error before anything else, also before it is cut, or half a key could be left."""
    if isinstance(e, urllib.error.HTTPError):
        detail = getattr(e, 'text', '')
        try:
            body = json.loads(detail)
            body = body[0] if isinstance(body, list) else body          # Gemini
            err = body.get('error') or body.get('detail') or body.get('message') or body
            detail = str(err.get('message', err) if isinstance(err, dict) else err)
        except Exception:
            pass
        detail = re.sub(r'\borg[-_]\w{12,}', 'org', detail)                         # the account number of the owner
        detail = re.sub(r'[^\s"]*\*{3,}[^\s",]*', '[key removed]', detail)       # some show the ends of the key: ab***yz
        if e.code == 400 and 'api key' in detail.lower():               # Gemini and xAI
            short = 'KEY REJECTED'
        else:
            short = {400: 'REQUEST REFUSED', 401: 'KEY REJECTED', 402: 'NO CREDIT', 403: 'ACCESS REFUSED', 404: 'MODEL NOT FOUND',
                     413: 'REQUEST TOO LARGE', 429: 'RATE LIMIT'}.get(
                         e.code, 'REDIRECT REFUSED' if 300 <= e.code < 400 else 'PROVIDER ERROR')
        return '%s (%d)' % (short, e.code), detail or str(e.reason)
    reason = getattr(e, 'reason', e)
    if timed_out(e):
        return 'TIMEOUT AFTER %g S' % timeout, 'the model did not answer within %g s' % timeout
    if isinstance(e, urllib.error.URLError):
        return 'NOT REACHABLE', str(reason)
    if isinstance(e, (KeyError, IndexError, TypeError, AttributeError, ValueError)):
        return 'UNKNOWN REPLY', 'the server did not answer like this kind of API'
    return 'CONNECTION FAILED', str(e) or type(e).__name__


def retry_after(e, text=''):
    """seconds a provider asks to wait, 0 if it does not say: Retry-After (seconds or a date), or a number in the message"""
    said = 0
    header = (getattr(e, 'headers', None) or {}).get('Retry-After') or ''
    try:
        said = float(header)
    except ValueError:
        try:
            said = email.utils.parsedate_to_datetime(header).timestamp() - time.time()
        except (TypeError, ValueError):
            pass
    m = re.search(r'(?:try again in|retry in|retryDelay\W+)\s*((?:[\d.]+\s*(?:ms|h|m|s)\w*\s*)+)', text)
    return min(3600, max(0, said, span(m.group(1)) if m else 0))


def span(text):
    """seconds in 7.66s, 1m26.4s, 120ms"""
    unit = {'ms': 0.001, 's': 1, 'm': 60, 'h': 3600}
    return sum(float(n) * unit[u] for n, u in re.findall(r'(\d+(?:\.\d+)?)\s*(ms|h|m|s)', str(text)))


def call_cost(units):
    """about how many tokens one decision for this many units takes, question and answer"""
    return int((len(RULES) + 700 + 330 * units) / 4 + 250)


def show_action(act, quote=True):
    """drive_to(120, -40, speed 12) or chase("A1")"""
    parts = []
    for k in ('target', 'id', 'x', 'z', 'weapon', 'location', 'text', 'stop_id', 'blueprint', 'plot', 'material', 'count', 'worker'):
        if k in act:
            v = act[k]
            parts.append(json.dumps(v, ensure_ascii=False) if isinstance(v, str) and quote else
                         v if isinstance(v, str) else ('plot %.0f' if k == 'plot' else '%.0f') % v)
    if isinstance(act.get('speed'), (int, float)):
        parts.append('speed %g' % act['speed'])
    return '%s(%s)' % (act['action'], ', '.join(parts))


def building_entry(row):
    """(kind, text) for the thought stream from a "construction" event of the game, or None"""
    what, n = row['kind'], row.get('n', 0)
    place = 'plot %s' % row['plot'] if 'plot' in row else 'the yard'
    name = setups.BLUEPRINTS.get(row.get('blueprint'), {}).get('name', '').lower()
    return {
        'bought': lambda: ('BUY', '%d %s for $%d' % (n, row['material'], row['price'])),
        'loaded': lambda: ('BUY', 'loaded %d pieces into car %s' % (n, row['car'])),
        'delivered': lambda: ('DELIVER', '%d pieces to %s' % (n, place)),
        'started': lambda: ('BUILD', 'started a %s on %s' % (name, place)),
        'stage': lambda: ('BUILD', '%s: %s of the %s begins' % (place, row['name'], name)),
        'finished': lambda: ('BUILD', '%s: THE %s IS FINISHED, worth $%d' % (place, name.upper(), row['value'])),
        'hired': lambda: ('BUILD', 'hired %s for $%d' % (row.get('id', 'a worker'), row['price'])),
        'assigned': lambda: ('BUILD', '%s works on %s' % (row.get('id', 'a worker'), place)),
    }.get(what, lambda: None)()


def kept_buildings(state):
    """{side: text} for what a match with "save" goes on with"""
    out = {}
    for i, side in enumerate('AB'):
        team, rows = state['teams'][i], [p for p in state['plots'] if p['team'] == i]
        out[side] = ', '.join(['%s on plot %d %s' % (setups.BLUEPRINTS[p['blueprint']]['name'].lower(), p['id'], 'finished' if p['stage'] == len(setups.S['stages']) - 1 else
                                                     'at stage %d of %d' % (p['stage'], len(setups.S['stages']) - 1)) for p in rows] + ['$%d' % team['money'], '%d hired workers' % team['workers']])
    return out


# ---- events and recording

class Events:
    """Everything the page shows and the recording holds passes through here, and only here are keys removed."""

    def __init__(self, folder):
        self.folder = folder
        self.cond = threading.Condition()
        self.rows = collections.deque(maxlen=4000)   # (number, JSON text) for the page
        self.count = 0
        self.secrets = set()     # texts that must not leave this process, also those replaced since
        self.on = True
        self.file = None

    def keep_secret(self, texts):
        self.secrets = self.secrets | {t for t in texts if len(t) >= 8}

    def scrub(self, text):
        for key in sorted(self.secrets, key=len, reverse=True):
            text = text.replace(json.dumps(key)[1:-1], '[key removed]').replace(key, '[key removed]')
        return KEY_LIKE.sub('[key removed]', text)

    def error(self, text):
        return self.scrub(text)[:300]

    def dumps(self, obj):
        return self.scrub(json.dumps(obj, ensure_ascii=False, separators=(',', ':')))

    def show(self, row):
        with self.cond:
            self.count += 1
            self.rows.append((self.count, self.dumps(row)))
            self.cond.notify_all()

    def write(self, row):
        """row: a dict, or a line of the game's own log, which is kept as it is so --cns-replay can read it"""
        line = self.scrub(row) if isinstance(row, str) else self.dumps(row)
        with self.cond:
            if self.on and self.file:
                self.file.write(line + '\n')
                self.file.flush()

    def open(self, name):
        with self.cond:
            os.makedirs(self.folder, exist_ok=True)
            self.file = open(os.path.join(self.folder, name + '.jsonl'), 'x', encoding='utf-8')
            self.rows.clear()

    def close(self):
        with self.cond:
            if self.file:
                self.file.close()
            self.file = None

    def next_name(self):
        used = [int(m.group(1)) for f in (os.listdir(self.folder) if os.path.isdir(self.folder) else [])
                if (m := re.match(r'match_(\d+)\.', f))]
        return 'match_%04d' % (max(used, default=0) + 1)


# ---- teams

class Login:
    """Where a model is and how to get in. Never changed after it is made, so a key cannot reach another address."""

    def __init__(self, provider='', base_url='', model='', key='', api='', auth='', auth_name='', extra=()):
        self.provider, self.base_url, self.model, self.key = provider, base_url, model, key
        self.api, self.auth, self.auth_name, self.extra = api, auth, auth_name, dict(extra)
        self.local = PROVIDERS[provider]['local']
        self.slow_start = self.local or provider == 'custom' and private_host(base_url)
        self.rejected = False       # the provider refused the key: only the owner can bring it back, by entering it again

    @classmethod
    def read(cls, who, body, known):
        """from what the page sent; known: the logins in use, whose keys and header values may be used again"""
        def text(name):
            return setups.clean(body.get(name))

        def refuse(why):
            raise Refused('%s: %s' % (who, why))
        provider = text('provider')
        if provider not in PROVIDERS:
            refuse('unknown provider.')
        preset, custom = PROVIDERS[provider], provider == 'custom'
        try:
            url = setups.clean_url(text('base_url') or preset['url'])
        except setups.Bad as e:
            refuse(str(e))
        if not url:
            refuse('enter the base URL, for example https://models.example/v1')
        try:
            urllib.parse.urlparse(url).port
        except ValueError:
            refuse('the port in the base URL is not valid.')
        api = text('api') or 'openai' if custom else preset['api']
        auth = text('auth') or 'bearer' if custom else preset['auth']
        if api not in CALLS or auth not in ('bearer', 'x-api-key', 'none') and custom:
            refuse('unknown API format or login.')
        auth_name = text('auth_name') if custom else ''
        # a stored secret only ever goes to the place it was entered for
        same = [k for k in known if (provider, url) == (k.provider, k.base_url)]
        # a character of a loaded scenario asks for no format at all: like the card that has the same address
        alike = same and custom and not {'api', 'auth', 'auth_name', 'extra'} & set(body)
        if alike:
            api, auth, auth_name = same[0].api, same[0].auth, same[0].auth_name
        key = text('key')
        if key and re.fullmatch(r'[*.\u2022\u25cf\u2026]+', key):
            refuse('the key field holds the dots that hide a key, not the key. Empty it and paste the key.')
        if not re.fullmatch(r'[\x21-\x7e]*', key):
            refuse('the API key contains a space or a character that no key has. Copy it again.')
        if any(len(k.key) >= 12 and k.key in key and k.key != key for k in known) or len(key) >= 24 and key[:len(key) // 2] * 2 == key:
            refuse('the key field holds two keys, one behind the other. Empty it and paste only the new one.')
        if auth == 'none':
            key = ''
        elif not key:               # an empty field: the key this card has, but never one that was refused for the same login
            held = [k for k in same if k.key]
            fine = [k.key for k in held if not (k.rejected and (k.auth, k.auth_name) == (auth, auth_name))]
            if held and not fine:
                refuse('the key%s was rejected by the provider. Paste another one.' % (' ending in ' + held[0].key_end() if held[0].key_end() else ''))
            key = fine[0] if fine else ''
        if auth_name and not cls.header_name(auth_name):
            refuse('"%s" cannot be the name of a login header.' % auth_name[:40])
        extra = dict(same[0].extra) if alike else {}
        for line in str(body.get('extra') or '').splitlines() if custom else ():
            if not line.strip():
                continue
            name, colon, value = (x.strip() for x in line.partition(':'))
            if not colon or not value or not cls.header_name(name) or not re.fullmatch(r'[\x20-\x7e\u2022]*', value):
                refuse('write each extra header on its own line as Name: value')
            if value == KEPT:
                value = next((k.extra[name] for k in same if name in k.extra), None)
                if value is None:
                    refuse('enter the value of the extra header %s again.' % name)
            elif '\u2022' in value:
                refuse('write each extra header on its own line as Name: value')
            extra[name] = value
        if (key or extra) and url.startswith('http://') and not private_host(url):
            refuse('the key would travel unencrypted. Use an https:// base URL.')
        return cls(provider, url, text('model'), key, api, auth, auth_name, extra)

    @staticmethod
    def header_name(name):
        return re.fullmatch(r"[A-Za-z0-9!#$%&'*+.^_`|~-]{1,80}", name) and name.lower() not in FIXED_HEADERS

    def key_end(self):
        """the last 4 characters, to tell keys apart; not of a key so short that this would give it away"""
        return self.key[-4:] if len(self.key) >= 12 else ''

    def without_key(self):
        return Login(self.provider, self.base_url, self.model, '', self.api, self.auth, self.auth_name, self.extra)

    def headers(self):
        login = {}
        if self.key and self.auth == 'bearer':
            login = {self.auth_name or 'Authorization': 'Bearer ' + self.key}
        elif self.key:
            login = {self.auth_name or self.auth: self.key}
        return {**self.extra, **login}

    def secrets(self):
        return (self.key, *(v for k, v in self.extra.items() if k.lower() not in PLAIN_HEADERS))


class Limit:
    """What a provider allows for one key and model. Shared by everybody who uses them, so that two teams with the same
    key do not take the tokens away from each other, and nobody asks before the provider wants to hear from them again."""
    clock = staticmethod(time.monotonic)        # the tests have their own

    def __init__(self):
        self.lock = threading.Lock()
        self.quiet, self.gap = 0, 0             # no calls before this time; seconds between calls when the provider does not say
        self.space = 0                          # seconds between calls that a limit of requests a minute asks for
        self.tokens = 0                         # a minute, 0: not known
        self.left, self.at = 0, 0               # tokens left at that time
        self.requests, self.asked_at = None, 0  # requests left at that time, None: not known
        self.refill = 0                         # requests a second that come back
        self.day_over = False                   # the provider said that the requests of the day are used up
        self.flying = {}                        # who asks at the moment -> tokens; the provider may not have counted them yet
        self.queue, self.served = {}, {}        # who wants to ask -> when it last said so; who -> when it was last allowed to

    def pause(self, cost=0):
        """seconds until a call of this size is allowed"""
        now = self.clock()
        wait = self.quiet - now
        if self.tokens and cost:
            short = min(cost, self.tokens * 0.95) - min(self.tokens, self.left + (now - self.at) * self.tokens / 60)
            wait = max(wait, short * 60 / self.tokens)
        return max(0, wait)

    def turn(self, who, cost):
        """0: go ahead, or the seconds to wait. Who has waited longest goes first"""
        with self.lock:
            now = self.clock()
            self.queue[who] = now
            wait = self.pause(cost)
            if wait > 0:
                return wait
            first = min((w for w, t in self.queue.items() if now - t < 1), key=lambda w: self.served.get(w, 0))
            if first != who and self.served.get(who, 0) > self.served.get(first, 0):
                return 0.2
            self.queue.pop(who)
            self.served[who], self.flying[who] = now, cost
            if self.gap or self.space:
                self.quiet = now + max(self.gap, self.space)
            if self.tokens:
                self.left, self.at = min(self.tokens, self.left + (now - self.at) * self.tokens / 60) - cost, now
            return 0

    def landed(self, who):
        with self.lock:
            self.flying.pop(who, None)

    def learn(self, headers):
        """from the headers of an answer, good or bad: Groq, OpenAI and others, Anthropic"""
        def number(*names):
            for n in names:
                try:
                    return float(headers.get(n))
                except (TypeError, ValueError):
                    pass
            return None
        most = number('x-ratelimit-limit-tokens', 'anthropic-ratelimit-tokens-limit', 'anthropic-ratelimit-input-tokens-limit')
        left = number('x-ratelimit-remaining-tokens', 'anthropic-ratelimit-tokens-remaining', 'anthropic-ratelimit-input-tokens-remaining')
        with self.lock:
            asked, all_ = number('x-ratelimit-remaining-requests'), number('x-ratelimit-limit-requests')
            if asked is not None:
                self.requests, self.asked_at = int(asked), self.clock()
                back = span(headers.get('x-ratelimit-reset-requests') or '')       # until all of them are there again
                if all_ and back and all_ > asked:
                    self.refill = (all_ - asked) / back
            if most and most > 0 and left is not None:
                self.tokens, self.left, self.at = most, left - sum(self.flying.values()), self.clock()

    def requests_for(self, seconds):
        """how many requests this key has in the next seconds, None: not known"""
        return None if self.requests is None else int(self.requests + self.refill * (self.clock() - self.asked_at + seconds))

    def good(self):
        with self.lock:
            if self.day_over:                   # another day
                self.day_over, self.requests = False, None
            self.gap = self.gap * 0.9 if self.gap > 0.5 else 0

    def refused(self, e, text):
        """after 429 or 503"""
        if getattr(e, 'headers', None):
            self.learn(e.headers)
        with self.lock:
            now = self.clock()
            said = retry_after(e, text)
            m = re.search(r'tokens per minute[^:]*:\s*Limit\s+(\d+)', text)
            if m and not self.tokens:
                self.tokens, self.left, self.at = float(m.group(1)), 0, now
            m = re.search(r'requests per minute[^:]*:\s*Limit\s+(\d+)', text, re.I) or re.search(r'RequestsPerMinute.{0,400}?quotaValue\W+(\d+)', text, re.S)
            if m and int(m.group(1)):
                self.space = 60 / int(m.group(1))
            m = re.search(r'requests per day[^:]*:\s*Limit\s+(\d+)', text, re.I)
            if m or re.search(r'PerDay', text):
                self.day_over, self.requests, self.asked_at, self.refill = True, 0, now, int(m.group(1)) / 86400 if m else 0
            if now >= self.quiet and not said:              # answers to calls that were already on their way count once
                self.gap = min(15, max(1.5, self.gap * 1.6))
            self.quiet = max(self.quiet, now + (said + 0.25 if said else self.gap))


FAST = ('flash-lite', 'gpt-oss-20b', 'haiku', r'(?<!ge)mini\b', 'instant', 'nano', 'small')       # the small models of a provider, by their names
SLOW_HELP = ('Meanwhile its units go on by themselves. For more decisions: a faster model (often with "lite" or "mini" in its name), '
             'or WAIT FOR THE MODELS.')


class Model:
    """The connection to one model: that of a team, or of one unit which has its own."""

    def __init__(self, app, side, provider, unit=''):
        self.app, self.side, self.unit = app, side, unit
        self.who = unit or 'TEAM ' + side
        preset = PROVIDERS[provider]
        self.login = Login(provider, preset['url'], api=preset['api'], auth=preset['auth'])
        self.lock = threading.Lock()
        self.phase, self.text, self.detail = 'offline', 'OFFLINE', ''
        self.tries = 0
        self.latency, self.limit = 0, 0
        self.pace, self.hung = 0, 0         # seconds that an answer usually takes; calls without an answer in a row
        self.calls = {}          # who asked (team or unit) -> start time of the running model call
        self.need = 0            # tokens of its usual question
        self.noted = -99         # when the last rate limit was written into the stream
        self.form = {}           # which tuning fields this model takes, see _post in llm_agent.py
        self.spent = {}          # who asked -> tokens of a call, smoothed

    @property
    def rate(self):
        return self.app.limit(self.login)

    def may_ask(self, who, cost):
        """0: ask now, or the seconds until the provider allows it"""
        self.need = cost
        return self.rate.turn(who, cost)

    def connect(self, body):
        with self.lock:
            login = Login.read(self.who, body, self.app.logins(self))
            self.app.events.keep_secret(login.secrets())
            self.login, self.form, self.spent = login, {}, {}
            self.pace = self.hung = 0
            self.tries += 1
            mine = self.tries
        if not login.model:
            return self.set('error', 'NO MODEL NAME', 'Press TEST for a list of models, or type the name.')
        if not login.key and login.provider != 'custom' and not login.local and login.base_url == PROVIDERS[login.provider]['url']:
            return self.set('error', 'NO API KEY', 'Enter the API key of this provider.')
        self.set('connecting', 'CONNECTING')
        threading.Thread(target=self.test, args=(mine,), daemon=True).start()

    def clear_key(self):
        with self.lock:
            self.login = self.login.without_key()
            self.tries += 1             # an answer to the old key counts no more
            self.set('offline', 'KEY CLEARED')

    def models(self, body):
        """what the TEST button shows; changes nothing for a running match"""
        login = Login.read(self.who, body, self.app.logins(self))
        self.app.events.keep_secret(login.secrets())
        if login.api == 'mock':
            return {'models': [PROVIDERS['mock']['model']], 'good': True, 'text': 'NO MODEL NEEDED · PRESS RUN'}
        try:
            names = list_models(login.api, login.base_url, login.headers())
        except Exception as e:
            short, full = explain(e, 15)
            full = self.app.events.error(full)
            if getattr(e, 'code', 0) in (404, 405, 501) or short == 'UNKNOWN REPLY':
                return {'models': [], 'text': 'NO MODEL LIST HERE · TYPE THE NAME', 'good': True}
            return {'models': [], 'text': short, 'detail': full, 'good': False}
        if not names:
            return {'models': [], 'text': 'THE LIST IS EMPTY · TYPE THE NAME', 'good': True}
        fast = next((n for word in FAST for n in reversed(names) if re.search(word, n) and not re.search('preview|exp|latest|image|audio|live|tts', n)), '')
        return {'models': names, 'good': True, 'text': '%d MODEL%s · CHOOSE ONE, THEN RUN%s' % (
            len(names), '' if len(names) == 1 else 'S', ' · A FAST ONE: ' + fast if fast and len(names) > 1 else '')}

    def name(self, login=None):
        """provider and model, as the owner reads them"""
        login = login or self.login
        return ' '.join(x for x in (PROVIDERS[login.provider]['name'], login.model) if x)

    def set(self, phase, text, detail=''):
        self.phase, self.text, self.detail = phase, text, detail

    def test(self, mine):
        question = 'Connection test. Reply with one JSON object and nothing else: {"plan":"ready","orders":{}}'       # the form of a match, so what the model does not take shows now
        try:
            try:
                reply, ms = self.ask(question, first=True)
            except Exception as e:
                if not timed_out(e) or self.login.slow_start or mine != self.tries:
                    raise
                self.text = 'CONNECTING · SECOND TRY'
                reply, ms = self.ask(question, first=True)
        except Exception as e:
            if mine == self.tries:
                self.fail(e)
            return
        if mine != self.tries:
            return
        self.latency = ms
        self.set('online', 'ONLINE')
        if parse_orders(reply, [self.side + '1'])[1] is None:
            self.app.log(self.side, self.unit or self.side, 'ERROR', 'The model answers, but not in the JSON format: ' + repr(reply[:80]))

    def ask(self, prompt, first=False, who=None):
        with self.lock:                 # the address, the key and what is known of them belong together, also when the owner connects another model now
            login, form = self.login, self.form
        rate, match = self.app.limit(login), self.app.match
        limit = self.app.args.agent_timeout or ANSWER_S[bool(first or match and match.live and match.step)]
        if login.slow_start:
            limit = max(limit, 120 if first else 0)       # the first call loads the model into memory
        elif first and not self.hung:
            limit /= 3
        elif self.pace:
            limit = min(limit, max(HANG_S, 6 * self.pace) * 2 ** self.hung)
        self.limit = limit
        # nobody reads long reasoning, it costs time and counts for the limit
        effort = 'none' if login.local else 'low' if re.search(r'gpt-oss|(^|/)(gpt-5|o\d)', login.model) else ''
        extra = {'extra': {'reasoning_effort': effort}} if effort and login.api == 'openai' else {}
        started, seen = time.monotonic(), {'form': form}
        try:
            text = CALLS[login.api](prompt, login.base_url, login.model, login.key, timeout=limit, headers=login.headers(), seen=seen, json_mode=True, **extra)
        except Exception as e:
            e.login = login             # the owner may enter another key while this call is on its way
            self.hung += timed_out(e)
            raise
        finally:
            rate.landed(who)
        took = time.monotonic() - started
        if login is self.login:
            self.form, self.hung = seen.get('form', {}), 0
            self.pace = 0.6 * self.pace + 0.4 * took if self.pace else took
        rate.learn(seen['headers'])
        rate.good()
        if who and seen['tokens'] > 50:           # some servers do not count
            self.spent[who] = int(0.6 * self.spent.get(who, seen['tokens']) + 0.4 * seen['tokens'])
        return text, int(took * 1000)

    def fail(self, e, who=None):
        short, full = explain(e, self.limit)
        login = getattr(e, 'login', self.login)
        full = '%s: %s' % (self.name(login), self.app.events.error(full))            # whose answer it is: a team can have changed its model
        if timed_out(e):
            full += (', usually it needs %d s. It is asked again' % math.ceil(self.pace) if 0 < self.pace < SLOW_S else
                     '. A faster model plays better, TEST shows the list; for this one start server.py with --agent-timeout %d' % (3 * self.limit))
        if getattr(e, 'code', 0) in (429, 503):
            for rate in self.app.limits_of(login, explain(e, self.limit)[1]):
                rate.refused(e, full)
            if who:                       # in a match this passes: the status bar counts down, the stream says it once a minute
                if time.monotonic() - self.noted > 60:
                    self.noted = time.monotonic()
                    self.app.log(self.side, who, 'ERROR', '%s: %s The units go on by themselves.' % (short.lower(), full))
                return short
        if short.startswith('KEY REJECTED'):
            login.rejected = True
        self.set('error', short, full)
        self.app.log(self.side, who or self.unit or self.side, 'ERROR', '%s: %s' % (short.lower(), full))
        return short

    def status(self):
        phase, text = self.phase, self.text
        calls = list(self.calls.values())
        if phase == 'online':
            if calls:
                phase, text = 'thinking', 'THINKING · %.1f S' % (time.monotonic() - min(calls))
            elif self.app.running() and self.rate.pause(self.need) > 1:
                phase, text = 'limited', 'RATE LIMITED · NEXT DECISION IN %d S' % math.ceil(self.rate.pause(self.need))
            else:
                text = 'ONLINE · %d MS' % self.latency
                if self.rate.tokens:
                    text += ' · {:,.0f} TOKENS/MIN'.format(self.rate.tokens)
        elif phase == 'error':
            text = 'ERROR · ' + text
        login = self.login
        return {'provider': login.provider, 'model': login.model, 'base_url': login.base_url, 'has_key': bool(login.key),
                'key_end': login.key_end(), 'key_rejected': login.rejected,
                'api': login.api, 'auth': login.auth, 'auth_name': login.auth_name,
                'extra': '\n'.join('%s: %s' % (name, KEPT) for name in login.extra),
                'phase': phase, 'text': text, 'detail': self.detail}


class Team(Model):
    """One side of the match: the model for its units, its task, and the units that have a model of their own."""

    def __init__(self, app, side, provider):
        super().__init__(app, side, provider)
        self.task, self.running = '', False
        self.own = {}            # unit id -> Model

    def model_of(self, unit):
        return self.own.get(unit, self)

    def state(self):
        match = self.app.match
        units = [u for u in match.units if u.team is self] if match else []
        act, progress = self.job(match, units)
        cash = sum(u.obs.get('cash', 0) for u in units)
        arrests = sum(u.arrests for u in units)
        score = '%d ARREST%s' % (arrests, '' if arrests == 1 else 'S') if any(u.police for u in units) or not match and self.side == 'B' else '$%d' % cash
        score = match and match.score(self.side) or score
        n = sum(u.actions for u in units)
        return dict(self.status(), task=self.task, running=self.running, act=act, progress=progress, score=score, cash=cash, arrests=arrests,
                    actions=n, score_text='%s · %d ACTION%s' % (score, n, '' if n == 1 else 'S'),
                    own={unit: m.status() for unit, m in list(self.own.items())})

    def job(self, match, units):
        """status line and progress (0..1) of the task box: the first unit still in play"""
        if not self.running:
            return 'READY', 0
        if not match or match.phase == 'ended':
            return 'READY · STARTS WITH THE MATCH', 0
        lead = next((u for u in units if not u.out), None)
        if not lead:
            return 'OUT · ' + ', '.join('%s %s' % (u.id, u.out) for u in units), 1
        name = lead.id + ' ' if len(units) > 1 else ''
        if not lead.action:
            return 'RUNNING · %sfirst decision' % name, 0
        done = lead.progress()
        text = 'RUNNING · %s%s' % (name, show_action({k: v for k, v in lead.action.items() if k != 'speed'}, quote=False))
        return (text, 0) if done is None else ('%s · %d%%' % (text, done * 100), done)


# ---- units: one CNS connection each

class Unit:
    """the connection of one character: observations in, commands out. What it does is decided by its Pilot (agents/team.py)"""

    def __init__(self, match, spec, team, index=0):
        self.match, self.team, self.id, self.role = match, team, spec['id'], spec['role']
        self.kind = setups.kind(self.role)
        self.police = self.kind == 'law'
        self.obs, self.out = {}, ''
        self.client, self.open = None, False
        self.waiting = collections.deque()    # actions sent, not answered yet
        self.start_dist, self.started = 0, None
        self.actions = self.arrests = 0
        self.said_idle, self.said_blocked = False, 0
        self.fresh = False                    # step mode: has an observation that is not answered yet
        self.mind = match.minds[team.side] if team else None
        self.pilot = Pilot(self.mind, self.id, self.role, index) if team else None
        self.told, self.reported = set(), {}

    @property
    def action(self):
        return self.pilot.order if self.pilot else None

    def connect(self):
        c = CNSClient(port=self.match.port, agent_id=self.id, token=self.match.token)
        hello = c.recv_message(30)             # raises WrongVersion for a game that does not fit
        if not hello.get('ok'):
            raise RuntimeError('%s: %s' % (self.id, hello.get('error')))
        self.client, self.open = c, True
        threading.Thread(target=self.read, daemon=True).start()

    def log(self, kind, text):
        self.match.app.log(self.team.side, self.id, kind, text, self.obs.get('time', 0))

    def read(self):
        while self.match.live:
            try:
                msg = self.client.recv_message(30)
            except TimeoutError:
                continue
            except (OSError, ValueError):
                break
            if 'obs' in msg:
                obs = msg['obs']
                self.match.heard = time.monotonic()
                self.match.time = max(self.match.time, obs['time'])
                if not self.team:
                    self.bystander(obs)
                    continue
                with self.mind.lock:
                    news = self.look(obs)
                    self.obs = obs
                if news:
                    self.log('SEE', ' \u00b7 '.join(news))
                if self.match.step:
                    with self.match.turn:
                        self.fresh = True
                        self.match.turn.notify_all()
                else:
                    self.play()
            elif self.waiting:
                act = self.waiting.popleft()
                if msg.get('ok') is False and self.team:
                    self.refused(act, msg['error'])
        with self.match.turn:
            self.open = False
            self.match.turn.notify_all()

    def refused(self, act, error):
        with self.mind.lock:
            text = self.pilot.refused(act, error)
        if text:
            self.log('ERROR', text)
            self.match.hear(self, '%s: %s' % (self.id, text), True)

    def play(self):
        """one step of the pilot"""
        with self.mind.lock:
            act = self.pilot.step(self.obs) if self.obs else None
            events, self.pilot.events = self.pilot.events, []
            order = self.pilot.order
            if order is not self.started:
                self.started, self.start_dist = order, order and self.goal(order, self.obs)
            if act or self.match.step:
                self.send(act or {'action': 'continue'})
        now = self.obs.get('time', 0)
        for kind, text in events:
            if now - self.reported.get(text, -99) < 30:       # the same again: it must not wake the model over and over
                continue
            self.reported[text] = now
            if kind == 'auto':
                self.log('AUTO', text)
            else:
                self.log('SEE', text)
                self.match.hear(self, '%s: %s' % (self.id, text), True)

    def look(self, obs):
        """what is new in this observation, in words for the page; the planner hears what matters to it"""
        old, news, mind = self.obs, [], self.mind
        for i in mind.look(obs):
            row = mind.seen[i]
            text = '%s %s' % (i, row['state'] if row['state'] in OUT else '%s at %s, %d m' % (
                'in view' if row['by'] == self.id else 'reported by ' + row['by'], at(row['pos']), flat(row['pos'], obs['pos'])))
            news.append(text)
            self.match.hear(self, text, True)
        for s in obs['says']:
            if (s['id'], s['t']) not in self.told:
                self.told.add((s['id'], s['t']))
                news.append('%s says "%s"' % (s['id'], s['text']))
        if old:
            if obs['cash'] > old['cash']:
                news.append('got $%d' % (obs['cash'] - old['cash']))
                self.match.hear(self, '%s got $%d from a shop' % (self.id, obs['cash'] - old['cash']), True)
            if obs['health'] < old['health'] and not obs['escaped']:        # who is gone has no health
                news.append('hit, health %d' % obs['health'])
                self.match.hear(self, '%s was hit, health %d' % (self.id, obs['health']), False)
            if obs['heat'] != old['heat'] and obs['wanted']:
                news.append('heat %d/5' % obs['heat'])
            if obs['in_vehicle'] != old['in_vehicle'] and not any(obs[s] for s in OUT):
                news.append('in vehicle %d' % obs['vehicle'] if obs['in_vehicle'] else 'on foot')
        if obs['blocked'] >= 5 and not self.said_blocked:
            news.append('blocked for %d s: trying another way' % obs['blocked'])
        self.said_blocked = obs['blocked'] >= 5
        idle = self.pilot.by != 'model' and obs['time'] - self.pilot.free_at > 10
        if idle and not self.said_idle:
            news.append('no order for 10 s, by itself: ' + show_action(self.pilot.order) if self.pilot.order else 'idle (waiting for orders)')
        self.said_idle = idle
        for state in OUT:
            if obs[state] and not self.out:
                self.out = state
                news.append('%s, out of the match' % state)
                self.match.hear(self, '%s is %s' % (self.id, state), True)
        return news

    def bystander(self, obs):
        """shopkeeper and witness report a crime once, and again when the one who did it has got far; no model behind them"""
        act = None
        if self.role in ('shopkeeper', 'witness'):
            for o in obs['others']:
                if o['wanted'] and o['state'] == 'active' and self.match.report(o, obs['time']):
                    act = {'action': 'call_backup', 'target': o['id']}
                    break
        if act:
            self.send(act)
        elif self.match.step:
            self.send({'action': 'continue'})

    def send(self, act):
        if act['action'] != 'continue':       # the only one without an answer
            self.waiting.append(act)
        try:
            self.client._send({k: v for k, v in act.items() if k != 'auto'})
        except OSError:
            pass

    def goal(self, act, obs):
        """distance to what the action is about, or None"""
        if 'target' in act:
            row = self.mind.seen.get(act['target'])
            return flat(row['pos'], obs['pos']) if row else None
        if act['action'] == 'escape':
            return flat(obs['escape'], obs['pos'])
        if act['action'] in ('go_to', 'drive_to') and 'x' in act and 'z' in act:
            return flat((act['x'], act['z']), obs['pos'])
        return None

    def progress(self):
        act, obs = self.action, self.obs
        if act['action'] == 'rob':
            return obs['rob_progress'] if obs['robbing'] else 0
        now = self.goal(act, obs)
        if act['action'] in ('build', 'assign_worker'):
            plot = self.mind.works.plot(act.get('plot'))
            return plot['progress'] if plot else None
        if now is None or not self.start_dist:
            return None
        return min(1, max(0, 1 - now / self.start_dist))


class Planner:
    """asks one model for orders: for all units of a team in one call, or for the one unit that has a model of its own"""

    def __init__(self, match, team, unit=''):
        self.match, self.team, self.unit, self.who = match, team, unit, unit or team.side
        self.mind = match.minds[team.side]
        self.news, self.urgent = [], True
        self.last, self.fails = -99, 0
        self.corrected = False                  # its last answer had mistakes too: it is told, but not asked again at once
        self.slow = match.step                  # said that its model is slow; in step mode the game waits for it
        self.cond = threading.Condition()

    @property
    def model(self):
        return self.team.model_of(self.unit) if self.unit else self.team

    def units(self):
        """the ids of the units in play that it leads now; the owner may change that at any time"""
        if self.unit and self.unit not in self.team.own:
            return []
        return [u.id for u in self.match.units if u.team is self.team and u.obs and not u.out and
                (u.id == self.unit if self.unit else u.id not in self.team.own)]

    def hear(self, text, urgent):
        with self.cond:
            if text not in self.news:
                self.news.append(text)
                del self.news[:-12]
            self.urgent = self.urgent or urgent
            self.cond.notify_all()

    def say_slow(self):
        """once in a match, while the owner waits for a decision"""
        asked = self.model.calls.get(self.who)
        if self.slow or not asked or time.monotonic() - asked < SLOW_S or 0 < self.model.pace < SLOW_S / 2:      # one call of a quick model hangs
            return
        self.slow = True
        self.match.app.log(self.team.side, self.who, 'NOTE', '%s has been thinking for %d s. ' % (self.model.login.model, time.monotonic() - asked) + SLOW_HELP)

    def now(self):
        return self.match.time if self.match.step else time.monotonic()

    def due(self):
        """is there reason to ask the model? Whether it may be asked is up to the limit of its key"""
        age = self.now() - self.last
        pace = self.match.info.get('pace', (0, 0))[self.team.side == 'B']         # the owner wants fewer decisions
        least = max(pace, 3 if self.match.step else self.match.app.args.think_interval * 2 ** min(self.fails, 3))
        if any(not u.obs for u in self.match.units if u.team is self.team):
            return False                    # the match begins, some have not seen anything yet
        return bool(self.team.running and self.model.phase == 'online' and age >= least and
                    (self.urgent or self.fails or age > max(REACT_S, pace)) and self.units())

    def run(self):
        while self.match.live:
            with self.cond:
                self.cond.wait(0.1)
            if self.due() and not self.model.may_ask(self.who, self.cost()):
                self.decide()

    def cost(self):
        """tokens of the next call: like the last ones, or a guess before the first"""
        return self.model.spent.get(self.who) or call_cost(len(self.units()))

    def decide_now(self):
        """step mode: the game waits, so a limit is waited for, but not for ever"""
        end = time.monotonic() + STEP_PATIENCE_S
        while self.match.live and self.due():
            pause = self.model.may_ask(self.who, self.cost())
            if pause:
                if time.monotonic() + pause > end:
                    self.last = self.now()          # the units go on by themselves
                    return
                time.sleep(min(pause, 0.25))
            elif self.decide() or time.monotonic() > end:
                return

    def decide(self):
        """one question and its answer; True when there are new orders"""
        model, units, match = self.model, self.units(), self.match
        with self.cond:
            news, self.news, self.urgent = self.news, [], False
        self.last = self.now()
        with self.mind.lock:
            prompt, names = self.mind.prompt(units, news), self.mind.names(units)
        model.calls[self.who] = time.monotonic()
        try:
            text, ms = model.ask(prompt, who=self.who)
        except Exception as e:
            if match.live:
                with self.cond:
                    self.news, self.urgent = (news + self.news)[-12:], True
                if getattr(e, 'login', model.login) is not model.login:
                    return False                # the owner has connected another model meanwhile
                if getattr(e, 'code', 0) in (429, 503):
                    self.last = -99                 # when it may ask again is up to the limit
                    model.fail(e, self.who)
                    return False
                self.fails += 1
                if not model.fail(e, self.who).startswith(('KEY REJECTED', 'ACCESS REFUSED', 'NO CREDIT', 'MODEL NOT FOUND')):
                    model.phase = 'error'       # else it stays in ERROR until the owner connects again
                    threading.Timer(2, self.recover, (model, model.tries)).start()
            return False
        finally:
            model.calls.pop(self.who, None)
        model.latency = ms
        if not match.live:
            return False
        plan, orders, wrong, jobs = parse_orders(text, units, names)
        log = lambda kind, what, unit='': match.app.log(self.team.side, unit or self.who, kind, what, match.time)      # noqa: E731
        if plan:
            log('THINK', plan[:400])
        for what in wrong:
            self.hear(what, not self.corrected)         # asked again at once, but only once in a row
        self.corrected = bool(wrong)
        if orders is None:
            self.fails += 1
            log('ERROR', 'reply not usable: ' + '; '.join(wrong)[:200] + ': ' + (repr(text if len(text) < 170 else text[:80] + ' … ' + text[-80:]) if text else 'empty'))
            return False
        if wrong:
            log('NOTE', 'part of the reply was not usable: ' + '; '.join(wrong)[:300])
        self.fails = 0
        for u in match.units:
            for act in [orders[u.id], *jobs.get(u.id, ())] if u.id in orders and not u.out else ():
                self.order(u, act, log)
            if u.id in orders and not u.out and not match.step:
                u.play()
        return True

    def order(self, u, act, log):
        """give one order to one unit, and tell the page"""
        with self.mind.lock:
            before = show_action(u.pilot.order) if u.pilot.by == 'model' else ''
            why = u.pilot.give(act)
            now = u.pilot.asked[-1] if u.pilot.asked and u.pilot.asked[-1]['action'] == act['action'] else u.pilot.order or act
        if why:
            if act['action'] != 'say':
                log('NOTE', '%s: %s' % (show_action(act), why), u.id)
            return
        u.actions += 1
        if act['action'] == 'say':
            log('SAY', '"%s"' % act['text'], u.id)
        elif show_action(now) != before:
            log('ACT', show_action(now), u.id)

    @staticmethod
    def recover(model, tries):
        # a timeout passes: the error stays readable for a moment, then the team tries again
        if model.phase == 'error' and model.tries == tries:
            model.phase = 'online'


# ---- game view

# Asks the X server to keep the picture of one window apart from the screen for as long as this runs.
# Without that, a capture of a covered window holds whatever lies on top of it, for example a mail.
KEEP_WINDOW = """
import ctypes, sys
x = ctypes.CDLL('libX11.so.6')
x.XOpenDisplay.restype = ctypes.c_void_p
d = ctypes.c_void_p(x.XOpenDisplay(sys.argv[1].encode()))
if d: ctypes.CDLL('libXcomposite.so.1').XCompositeRedirectWindow(d, ctypes.c_ulong(int(sys.argv[2])), 0)
x.XSync(d, 0)
print('ok', flush=True)
sys.stdin.read()
"""


class View:
    """Newest JPEG of the game, for the page and the video file. The game sends its pictures itself (--cns-stream);
    if it cannot, ffmpeg captures the game window."""

    def __init__(self, app):
        self.app = app
        self.cond = threading.Condition()
        self.frame, self.number = b'', 0
        self.times = collections.deque(maxlen=150)
        self.proc = None
        self.source = ''         # 'stream', 'window' or '' while there is no picture
        self.problem = ''

    def fps(self):
        now = time.monotonic()
        return sum(1 for t in list(self.times) if now - t < 2) / 2

    def show(self, data):
        with self.cond:
            self.frame, self.number = data, self.number + 1
            self.times.append(time.monotonic())
            self.problem = ''
            self.cond.notify_all()

    def fail(self, text):
        self.problem = text
        self.app.log(None, 'SERVER', 'ERROR', text)

    def run(self, match):
        self.source = self.problem = ''
        self.times.clear()
        if self.app.args.view == 'off':
            return
        if self.app.args.view == 'stream':
            why = self.stream(match)
            if not match.live or match.game.poll() is not None:
                return
            if match.hidden:
                self.fail('NO PICTURE: %s The game window is hidden, so it cannot be captured either. '
                          'Untick HIDE GAME WINDOW and start the match again.' % why)
                return
            self.app.log(None, 'SERVER', 'ERROR', 'no picture stream: %s The game window is captured instead.' % why)
        self.grab(match)

    # ---- pictures from the game

    def stream(self, match):
        """read pictures while the match runs; returns why there are none"""
        why, misses = '', 0
        while match.live and match.game.poll() is None and misses < 3:
            try:
                sock = socket.create_connection(('127.0.0.1', match.port), timeout=2)
            except OSError:              # still building the city
                time.sleep(0.2)
                continue
            before = self.number
            with sock:
                try:
                    why = self.read_stream(match, sock)
                except (OSError, ValueError, KeyError, TypeError) as e:
                    why = 'The connection to the game broke (%s).' % (str(e) or type(e).__name__)
            misses = 0 if self.number > before else misses + 1
            time.sleep(0.5)
        return why

    def read_stream(self, match, sock):
        data = bytearray()

        def fill(size):
            """wait until there are so many bytes; size 0: a whole line"""
            quiet = time.monotonic()
            while (b'\n' not in data) if not size else len(data) < size:
                sock.settimeout(1)
                try:
                    more = sock.recv(1 << 18)
                except TimeoutError:
                    if not match.live:
                        return False
                    if self.source and time.monotonic() - quiet > 5:
                        self.problem = 'NO NEW PICTURE FOR %d S: the game is busy or has stopped.' % (time.monotonic() - quiet)
                    continue
                if not more:
                    return False
                data.extend(more)
            return True

        def line():
            if not fill(0):
                return None
            text, _, rest = bytes(data).partition(b'\n')
            data[:] = rest
            return json.loads(text)

        sock.sendall(json.dumps({'hello': 'cns', 'cns_version': setups.S['cns_version'], 'agent_id': 'view', 'stream': True, 'fps': self.app.args.fps,
                                 'token': match.token}).encode() + b'\n')
        hello = line()
        if hello is None:
            return 'The game closed the connection.'
        try:
            check_version(hello)
        except WrongVersion as e:
            return str(e)
        if not hello.get('ok') or not hello.get('stream'):
            error = str(hello.get('error', 'no stream'))
            return ('This version of the game is too old for it. Update the game.' if error == 'unknown agent'
                    else 'The game answered "%s".' % error)
        while match.live:
            head = line()
            if head is None or not fill(head['size']):
                return 'The game ended the stream.'
            self.source = 'stream'
            self.show(bytes(data[:head['size']]))
            del data[:head['size']]
        return ''

    # ---- pictures of the game window

    def grab(self, match):
        """find the window, then keep ffmpeg reading it while the match runs"""
        a = self.app.args
        missing = [t for t in (a.ffmpeg, a.xdotool) if not shutil.which(t)]
        if missing:
            self.fail('NO PICTURE: %s NOT FOUND, needed to capture the game window. The match goes on. Install: sudo apt install %s' % (
                ' AND '.join(os.path.basename(t).upper() for t in missing), ' '.join(os.path.basename(t) for t in missing)))
            return
        window = self.find_window(match)
        if not window:
            if match.live:
                self.fail('NO PICTURE: THE GAME WINDOW WAS NOT FOUND. The match goes on.')
            return
        # A window that has not been drawn yet shows the desktop behind it, so wait until the game
        # has been running for some frames: the first observation comes after half a second of play.
        while match.live and not any(u.obs for u in match.units):
            time.sleep(0.05)
        if not match.live:
            return
        with subprocess.Popen([sys.executable, '-I', '-c', KEEP_WINDOW, a.display, window], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as keeper:       # ends when its input is closed
            if keeper.stdout.readline().strip() != b'ok':
                self.fail('NO PICTURE: the game window cannot be captured on its own here (libXcomposite is missing).')
                return
            self.capture(match, window)

    def capture(self, match, window):
        a = self.app.args
        while match.live:
            cmd = [a.ffmpeg, '-hide_banner', '-loglevel', 'error', '-nostdin', '-f', 'x11grab', '-draw_mouse', '0',
                   '-framerate', str(a.fps), '-window_id', window, '-i', a.display,
                   '-vf', 'scale=%d:%d' % SIZE, '-c:v', 'mjpeg', '-q:v', '5', '-f', 'mpjpeg', 'pipe:1']
            with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as self.proc:
                self.source = 'window'
                started = time.monotonic()
                self.read(self.proc.stdout)
                error = self.proc.stderr.read().decode(errors='replace').strip().splitlines()
            if match.live:
                self.problem = 'PICTURE LOST: is the game window minimised? ' + (error[-1][:120] if error else '')
                time.sleep(1 if time.monotonic() - started > 1 else 2)

    def read(self, pipe):
        while True:
            size = 0
            while True:
                line = pipe.readline()
                if not line:
                    return
                if line.lower().startswith(b'content-length:'):
                    size = int(line.split(b':')[1])
                elif size and not line.strip():
                    break
            data = pipe.read(size)
            if len(data) < size:
                return
            self.show(data)

    def find_window(self, match):
        a = self.app.args
        for _ in range(150):
            if not match.live:
                return None
            r = subprocess.run([a.xdotool, 'search', '--all', '--onlyvisible', '--pid', str(match.game.pid), '--name', 'THE BRO'],
                               env=dict(os.environ, DISPLAY=a.display), capture_output=True, text=True)
            if r.stdout.split():
                if match.focus:    # the game takes focus and the mouse when it opens; give them back
                    subprocess.run([a.xdotool, 'windowactivate', match.focus], env=dict(os.environ, DISPLAY=a.display),
                                   capture_output=True)
                return r.stdout.split()[0]
            time.sleep(0.2)
        return None

    def next(self, number, timeout):
        with self.cond:
            self.cond.wait_for(lambda: self.number != number, timeout)
            return self.frame, self.number

    def stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()


class Video:
    """Writes the frames of the live view to an MP4 file."""

    def __init__(self, app, path):
        self.app, self.path, self.on = app, path, True
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def run(self):
        view = self.app.view
        number = view.number
        while self.on and view.number == number:
            time.sleep(0.05)
        if not self.on:
            return
        cmd = [self.app.args.ffmpeg, '-hide_banner', '-loglevel', 'error', '-y', '-use_wallclock_as_timestamps', '1',
               '-f', 'mjpeg', '-i', 'pipe:0', '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '26',
               '-pix_fmt', 'yuv420p', self.path]
        error = ''
        try:
            with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE) as proc:
                try:
                    while self.on:
                        frame, new = view.next(number, 0.5)
                        if new != number:
                            number = new
                            proc.stdin.write(frame)
                    proc.stdin.close()
                except OSError:
                    pass                   # ffmpeg has ended before; what it said comes next
                error = proc.stderr.read().decode(errors='replace').strip()
            if proc.returncode:
                error = error or 'ffmpeg ended with code %d' % proc.returncode
        except OSError as e:
            error = error or str(e)
        if error:
            self.app.log(None, 'SERVER', 'ERROR', 'The video of this match is not complete: ' + error[-200:])

    def stop(self):
        self.on = False
        self.thread.join(10)


# ---- match

class Match:
    def __init__(self, app, setup, video, hidden):
        self.app, self.kind, self.video_on = app, setup['name'], video
        self.hidden = hidden and app.args.view != 'window'
        self.info = setup
        self.name = app.events.next_name()
        self.phase, self.live = 'starting', True
        self.time, self.result, self.winner = 0, '', ''
        self.stopped = False
        self.tmp = tempfile.mkdtemp(prefix='cns-dashboard-')
        self.token = secrets.token_hex(16)
        with socket.socket() as s:
            s.bind(('127.0.0.1', 0))
            self.port = s.getsockname()[1]
        self.sides = {s: [a['id'] for a in setups.members(setup, s)] for s in 'AB'}
        self.step = setup['step']               # the game stands still until all have decided
        self.turn = threading.Condition()       # step mode: a unit has an observation
        self.minds = {s: Mind(setup, s, setup['sides'][s == 'B'], setups.win_text(setup, s)) for s in 'AB'}
        for s, mind in self.minds.items():
            mind.own_tasks = {a['id']: a['task'] for a in setups.members(setup, s) if a.get('task')}
            mind.places = [[p['x'], p['z']] for p in setups.WORLD['places'] if p['kind'] == 'shop'
                           and math.dist((p['x'], p['z']), setups.start_of(setup, s)) < 1500]
            mind.sights = dict(setups.SIGHTS)
        self.brought = {'A': 0, 'B': 0}         # pieces of material that were unloaded at plots
        self.built = set()                      # finished plots: the match may end before an observation tells it
        self.fates = {}                         # id -> arrested, dead or escaped, from the log of the game
        self.crimes, self.reports = {}, {}      # unit -> time of its last crime; suspect -> (time, place) of the last report
        self.units = []
        for a in self.info['agents']:
            side = next((s for s in 'AB' if a['id'] in self.sides[s]), '')
            self.units.append(Unit(self, a, app.teams.get(side), self.sides[side].index(a['id']) if side else 0))
        self.planners = [Planner(self, t) for t in app.teams.values()] + [Planner(self, u.team, u.id) for u in self.units if u.team]
        self.new_tasks()
        self.spectator, self.camera_lock = None, threading.Lock()
        self.camera = {'view': self.sides['A'][0]}
        self.video, self.segments = None, 0
        self.game, self.focus = None, ''

    def new_tasks(self, side=''):
        """take over the tasks of the owner, at the start and when one is changed during the match"""
        for s, mind in self.minds.items():
            if side in ('', s):
                mind.task = self.app.teams[s].task or setups.default_task(self.info, s)
        for p in self.planners:
            if side and p.team.side == side:
                p.hear('the owner gave you a new task', True)

    def hear(self, unit, text, urgent):
        """news from one unit for the models of its team; it is urgent only for the one that leads the unit"""
        lead = unit.id if unit.id in unit.team.own else ''
        for p in self.planners:
            if p.team is unit.team and (not p.unit or p.unit in unit.team.own):
                p.hear(text, urgent and p.unit == lead)

    def report(self, suspect, t):
        """may a bystander call the police about this one now? Once for a crime, and again when the suspect has got far"""
        with self.turn:
            last = self.reports.get(suspect['id'])
            if last and self.crimes.get(suspect['id'], 0) <= last[0] + 1 and (t - last[0] < 15 or flat(last[1], suspect['pos']) < 80):
                return False
            self.reports[suspect['id']] = (t, suspect['pos'])
            return True

    def stepper(self):
        """step mode: when every unit has seen the present moment, the models decide, then all units answer the game"""
        players = [u for u in self.units if u.team]
        while self.live:
            with self.turn:
                if not self.turn.wait_for(lambda: not self.live or all(u.fresh or not u.open for u in players), 1):
                    continue
                for u in players:
                    u.fresh = False
            jobs = [threading.Thread(target=p.decide_now, daemon=True) for p in self.planners if p.due()]
            for j in jobs:
                j.start()
            for j in jobs:
                j.join()
            for u in players:
                if u.open and self.live:
                    u.play()
            if not any(u.open for u in players):
                return

    def start(self):
        a = self.app.args
        self.log_path = os.path.join(self.tmp, 'cns.jsonl')
        self.err_path = os.path.join(self.tmp, 'game.txt')
        scenario = os.path.join(self.tmp, 'scenario.json')
        with open(scenario, 'w', encoding='utf-8') as f:         # without the texts for the models
            json.dump(setups.for_game(self.info), f)
        kept = self.info.get('construction', {}).get('save')           # buildings that the next match goes on with
        env = dict(os.environ, DISPLAY=a.display, BRO_SAVE_DIR=a.saves if kept else self.tmp)    # leaves the player's savegame alone
        if kept:
            os.makedirs(a.saves, exist_ok=True)
        if not self.hidden and shutil.which(a.xdotool):
            self.focus = subprocess.run([a.xdotool, 'getactivewindow'], env=env, capture_output=True, text=True).stdout.strip()
        with open(self.err_path, 'wb') as err:
            self.game = subprocess.Popen(
                [a.binary, '--size', '%dx%d' % SIZE, '--cns', str(self.port), '--cns-token', self.token, '--cns-hz', str(HZ), '--cns-owner', str(os.getpid()),
                 *(['--cns-mode', 'step', '--cns-step-timeout', str(STEP_PATIENCE_S + 5 * (a.agent_timeout or ANSWER_S[1]))] if self.step else []),
                 '--cns-scenario', scenario, '--cns-log', self.log_path, '--cns-spectator', '--save-inputs', os.devnull,
                 *(['--timescale', str(a.timescale)] if a.timescale != 1 else []),
                 *(['--cns-stream'] if a.view == 'stream' else []), *(['--hidden'] if self.hidden else [])],
                env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=err)
        self.app.events.open(self.name)
        self.app.events.show({'type': 'match', 'name': self.name})
        self.app.events.write({'t': 0, 'type': 'match_start', 'match': self.name, 'started': time.strftime('%Y-%m-%dT%H:%M:%S%z'),
                               'scenario': self.info, 'teams': {
                                   s: {'provider': t.login.provider, 'model': t.login.model, 'task': t.task, 'units': self.sides[s],
                                       'own': {u: {'provider': m.login.provider, 'model': m.login.model} for u, m in t.own.items() if u in self.sides[s]}}
                                   for s, t in self.app.teams.items()}})
        for note in self.app.limit_notes(self.info):
            self.app.log(None, 'SERVER', 'NOTE', note)
        for job in (self.run, self.read_log):
            threading.Thread(target=job, daemon=True).start()
        threading.Thread(target=self.app.view.run, args=(self,), daemon=True).start()
        if self.focus and a.view != 'window':
            threading.Thread(target=self.app.view.find_window, args=(self,), daemon=True).start()     # only for the focus
        if self.video_on and not shutil.which(a.ffmpeg):
            self.app.log(None, 'SERVER', 'ERROR', 'no video: %s not found. Install: sudo apt install ffmpeg' % os.path.basename(a.ffmpeg))
        self.record()

    def record(self):
        """start or end the video together with the recording"""
        want = self.live and self.video_on and self.app.events.on and shutil.which(self.app.args.ffmpeg)
        if want and not self.video:
            self.segments += 1
            tail = '' if self.segments == 1 else '-%d' % self.segments
            self.video = Video(self.app, os.path.join(self.app.events.folder, self.name + tail + '.mp4'))
        elif not want and self.video:
            self.video.stop()
            self.video = None

    def run(self):
        try:
            end = time.monotonic() + 60
            while self.game.poll() is None and time.monotonic() < end:
                try:
                    socket.create_connection(('127.0.0.1', self.port), timeout=0.3).close()
                    break
                except OSError:
                    time.sleep(0.1)
            for u in self.units:
                if self.game.poll() is None:
                    u.connect()
            if self.game.poll() is None:
                self.connect_camera()
                self.heard = time.monotonic()
                self.phase = 'running'
                for job in [self.stepper] if self.step else [p.run for p in self.planners]:
                    threading.Thread(target=job, daemon=True).start()
        except Exception as e:
            if self.game.poll() is None:
                self.result = 'START FAILED: %s' % e
                self.game.terminate()
        self.watch()
        self.end()

    heard = 0          # when the last observation came, for watch()

    def watch(self):
        """until the game has ended; says so when it hangs"""
        silent = False
        while True:
            try:
                self.game.wait(1)
                return
            except subprocess.TimeoutExpired:
                pass
            for p in self.planners:
                p.say_slow()
            quiet = time.monotonic() - self.heard
            if quiet < 5:
                if silent:
                    self.app.log(None, 'SERVER', 'NOTE', 'The game answers again.')
                silent = False
            elif quiet > SILENCE_S and not silent and not self.step and self.phase == 'running':
                silent = True
                self.app.log(None, 'SERVER', 'ERROR', 'The game has not answered for %d s. It goes on by itself when it can; STOP MATCH closes it.' % quiet)

    def connect_camera(self):
        c = CNSClient(port=self.port, agent_id='dashboard', token=self.token, spectator=True)
        if not c.recv_message(30).get('ok'):
            c.close()
            self.app.log(None, 'SERVER', 'ERROR', 'camera: the game answered "%s"' % c.last_error)
            return
        self.spectator = c
        self.look_at(self.camera)

    def look_at(self, want):
        view = str(want.get('view', ''))
        msg = {'camera': view}
        if view == 'free':
            msg.update({k: float(want[k]) for k in ('forward', 'right', 'up', 'yaw', 'pitch') if k in want})
            if not all(math.isfinite(v) for v in msg.values() if v != 'free'):
                raise ValueError
        elif view.startswith('plot'):
            plots = [p for r in self.info.get('construction', {}).get('teams', ()) for p in r['plots']]
            number = int(want.get('plot') or view[4:] or plots[0] if plots else 0)
            if number not in plots:
                raise Refused('There is no building plot %s in this match.' % (number or ''))
            msg, view = {'camera': 'plot', 'plot': number}, 'plot %d' % number
        elif view != 'map':
            if not any(view == u.id for u in self.units):
                raise Refused('There is no unit %s in this match.' % view[:12])
            msg = {'camera': 'agent', 'target': view}
        self.camera = {'view': view}
        if not self.spectator:
            return
        with self.camera_lock:
            try:
                self.spectator._send(msg)
                answer = self.spectator.recv_message(5)
            except (OSError, ValueError):
                return
        if answer.get('ok') is False:
            raise Refused('Camera: ' + str(answer.get('error')))

    def read_log(self):
        """follow the game's own log: into the recording as it is, and for score and winner"""
        by_id = {u.id: u for u in self.units}
        pos, rest = 0, ''
        while True:
            last = self.game.poll() is not None
            if os.path.exists(self.log_path):
                with open(self.log_path, encoding='utf-8', errors='replace') as f:
                    f.seek(pos)
                    rest += f.read()
                    pos = f.tell()
            *lines, rest = rest.split('\n')
            for line in lines:
                self.app.events.write(line)
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if row['type'] == 'construction':
                    side = 'AB'[row['team']] if row.get('team') in (0, 1) else None
                    entry = side and building_entry(row)
                    if entry:
                        self.app.events.show({'t': row['t'], 'type': 'agent', 'kind': entry[0], 'team': side, 'unit': side, 'text': entry[1]})
                        if row['kind'] == 'delivered':
                            self.brought[side] += row['n']
                        if row['kind'] == 'finished':
                            self.built.add(row['plot'])
                            for p in self.planners:
                                p.hear('%s finished a building on plot %s' % ('your team' if p.team.side == side else 'the other team', row['plot']), True)
                elif row['type'] == 'construction_restored':
                    for side, text in kept_buildings(row['state']).items():
                        self.app.events.show({'t': row['t'], 'type': 'agent', 'kind': 'BUILD', 'team': side, 'unit': side, 'text': 'goes on with ' + text})
                elif row['type'] in ('arrest', 'death', 'escape'):
                    self.fates[row.get('target', row['id'])] = {'arrest': 'arrested', 'death': 'dead', 'escape': 'escaped'}[row['type']]
                    if row['type'] == 'arrest' and row['id'] in by_id:
                        by_id[row['id']].arrests += 1
                elif row['type'] in ('crime', 'robbery'):
                    if row['t'] - self.crimes.get(row['id'], -99) > 12:     # a first robbery has two rows: when it begins and when it is done
                        self.crimes[row['id']] = row['t']
                elif row['type'] == 'scenario_end':
                    self.time = max(self.time, row['t'])
                    self.winner = {0: 'A', 1: 'B'}.get(row.get('winner_team'), '')
                    self.result = ('WINNER: TEAM %s · %s' % (self.winner, self.info['sides'][self.winner == 'B'])
                                   if self.winner else 'NO WINNER · NOBODY LEFT' if row.get('reason') == 'nobody_left' else 'TIME UP · NO WINNER')
            if last:
                self.log_done = True
                return
            time.sleep(0.1)

    log_done = False

    def end(self):
        for _ in range(30):
            if self.log_done:
                break
            time.sleep(0.05)
        self.live = False
        if not self.result:
            if self.stopped:
                self.result = 'STOPPED'
            else:
                with open(self.err_path, errors='replace') as f:
                    tail = [l for l in f.read().splitlines() if l.strip()]
                code = self.game.returncode
                how = signal.Signals(-code).name if code < 0 and -code in set(signal.Signals) else 'code %d' % code
                self.result = ('GAME CLOSED BEFORE THE END' if not code else 'GAME CLOSED (exit code %d)' % code if code > 0 else
                               'GAME CLOSED FROM OUTSIDE (%s)' % how if -code in (signal.SIGTERM, signal.SIGKILL, signal.SIGINT, signal.SIGHUP) else
                               'GAME CRASHED (%s)' % how)
                self.app.log(None, 'SERVER', 'ERROR' if code else 'NOTE', 'The game ended before the match did (%s)%s. START MATCH opens it again.' % (
                    how if code else 'its window was closed', ': ' + tail[-1] if code and tail else ''))
        self.app.view.stop()
        for u in self.units:
            if u.client:
                u.client.close()
        with self.turn:
            self.turn.notify_all()
        if self.spectator:
            self.spectator.close()
        for t in self.app.teams.values():
            for m in (t, *t.own.values()):
                m.calls.clear()
        for u in self.units:                    # the match is over before the last one is told what has happened to it
            if u.team and not u.out and u.id in self.fates:
                u.out = self.fates[u.id]
                self.app.log(u.team.side, u.id, 'SEE', u.out + ', out of the match', self.time)
        self.app.log(None, 'MATCH', 'END', self.result, self.time)
        self.app.events.write({'t': self.time, 'type': 'match_end', 'match': self.name, 'result': self.result, 'winner': self.winner,
                               'teams': {s: {k: v for k, v in t.state().items() if k in ('cash', 'arrests', 'actions')}
                                         for s, t in self.app.teams.items()}})
        self.record()
        self.app.events.close()
        self.phase = 'ended'
        shutil.rmtree(self.tmp, ignore_errors=True)

    def score(self, side):
        """how far a team is towards the goal of the match, '' where the usual score says it"""
        what, units = self.info['win']['type'], [u for u in self.units if u.team and u.team.side == side]
        if setups.win_side(self.info) not in ('', side):
            return ''               # this team only has to prevent it
        seen = [u.obs['match'] for u in self.units if u.team and u.obs]
        mine = max((m['scores'][side == 'B'] for m in seen), default=0)
        if what == 'race':
            return 'CHECKPOINT %d/%d' % (mine, len(self.info['win']['points']))
        if what == 'deliver':
            return '%d/%d DELIVERED' % (mine, self.info['win']['count'])
        if what in ('stop', 'survive'):
            others = [u for u in self.units if u.team and u.team.side != side]
            return ('%d/%d STOPPED' % (sum(u.out in ('arrested', 'dead') for u in others), len(others)) if what == 'stop' else
                    '%d/%d IN PLAY' % (sum(not u.out for u in units), len(units)))
        if what in setups.BUILD_WINS:
            return '$%d BUILT' % mine
        if what == 'reach':
            left = [u.obs['match']['goal_dist'] for u in units if u.obs and not u.out and 'goal_dist' in u.obs['match']]
            return '%d M TO GO' % min(left) if left else ''
        return '$%d' % sum(u.obs.get('cash', 0) for u in units) if what in ('cash', 'most_cash') else ''

    def building(self):
        """the panel of a match with construction: money, material, workers and plots of each team; None in other matches"""
        if 'construction' not in self.info:
            return None
        out = {}
        for i, side in enumerate('AB'):
            works = self.minds[side].works
            carried = {}
            for u in self.units:
                if u.team and u.team.side == side and not u.out:
                    for m, n in u.obs.get('construction', {}).get('cargo', {}).items():
                        carried[m] = carried.get(m, 0) + n
            site = works.site
            rows = {p['id']: p for p in site.get('plots', ())}
            plots = []
            for number in self.info['construction']['teams'][i]['plots']:
                p, place = rows.get(number, {}), setups.PLOTS[number]
                if number in self.built:
                    p = dict(p, finished=True, progress=1, needs={}, waits_for='', stage_name='finished')
                plots.append({'id': number, 'pos': [place['x'], place['z']], 'progress': p.get('progress', 0), 'finished': p.get('finished', False),
                              'blueprint': p.get('blueprint', ''), 'name': setups.BLUEPRINTS.get(p.get('blueprint'), {}).get('name', ''),
                              'stage': p.get('stage_name', '') if p.get('blueprint') else '', 'site': p.get('site', {}), 'needs': p.get('needs', {}),
                              'workers': p.get('workers', 0), 'waits_for': p.get('waits_for', '')})
            out[side] = {'money': site.get('money', self.info['construction']['money']), 'stock': site.get('stock', {}), 'carried': carried,
                         'workers': site.get('workers', self.info['construction']['workers']), 'delivered': self.brought[side], 'plots': plots}
        return out

    def roster(self):
        return [{'id': u.id, 'side': u.team.side if u.team else '', 'role': u.role, 'out': u.out,
                 'act': show_action({k: v for k, v in u.action.items() if k != 'speed'}, quote=False) if u.action else '',
                 'health': u.obs.get('health', 100), 'cash': u.obs.get('cash', 0), 'wanted': u.obs.get('wanted', False),
                 'pos': u.obs.get('pos', [0, 0, 0])[::2]} for u in self.units]

    def stop(self):
        self.stopped = True
        if self.game and self.game.poll() is None:
            self.game.terminate()
            try:
                self.game.wait(5)
            except subprocess.TimeoutExpired:
                self.game.kill()


# ---- the application

class App:
    def __init__(self, args):
        self.args = args
        self.token = secrets.token_urlsafe(24)
        self.events = Events(args.recordings)
        self.teams = {'A': Team(self, 'A', 'anthropic'), 'B': Team(self, 'B', 'openai')}
        self.view = View(self)
        self.match = None
        self.lock = threading.Lock()
        self.limits, self.salt = {}, secrets.token_bytes(16)
        self.looked, self.local = -99, []            # when somebody looked for model servers on this computer, and what was there

    def log(self, side, unit, kind, text, t=None):
        """one entry of the thought stream: shown, and written to the recording"""
        if t is None:
            t = self.match.time if self.match else 0
        row = {'t': round(t, 2), 'type': 'agent', 'kind': kind, 'team': side, 'unit': unit, 'text': text}
        with self.events.cond:       # same order on the page and in the file
            self.events.show(row)
            self.events.write(row)

    def limit(self, login):
        """the limit of a key and model, one for all who use them"""
        key = hashlib.blake2b(login.key.encode(), key=self.salt).digest()       # not the key itself, that may be cleared
        return self.limits.setdefault((login.base_url, key, login.model), Limit())

    def limits_of(self, login, text):
        """whom a refusal concerns: the model that it names, or everything with this key"""
        mine = self.limit(login)
        lane = next(k for k, v in self.limits.items() if v is mine)
        return [v for k, v in list(self.limits.items()) if v is mine or k[:2] == lane[:2] and login.model not in text]

    def lanes(self, setup):
        """{limit: [(name, side, model, tokens of a decision)]} for the models that lead somebody in this setup"""
        found = {}
        for side, team in self.teams.items():
            groups = {}
            for a in setups.members(setup, side):
                model = team.model_of(a['id'])
                groups.setdefault(model.who, [model, 0])[1] += 1
            for who, (model, units) in groups.items():
                if model.phase not in ('offline', 'error', 'connecting'):
                    found.setdefault(model.rate, []).append((who, side, model, model.spent.get(who if model.unit else side) or call_cost(units)))
        return found

    def limit_notes(self, setup):
        """a warning for each model or key that allows too few decisions for the characters of this setup"""
        notes = []
        if 'construction' in setup and setups.WORLD.get('demo'):
            notes.append('Building needs the game: the stand-in world has no construction, so nobody can finish a building there.')
        for rate, users in self.lanes(setup).items():
            for who, _, model, _ in users:
                if model.latency > SLOW_S * 1000 and not setup.get('step'):
                    notes.append('%s: %s needed %d s for its last answer. ' % (who, model.login.model, model.latency / 1000) + SLOW_HELP)
            names, cost = ' and '.join(u[0] for u in users), sum(u[3] for u in users)
            every = cost * 60 / rate.tokens if rate.tokens else 0
            if every > REACT_S:
                notes.append('The key of %s allows {:,.0f} tokens a minute. That is one decision about every %d seconds%s; in between the units '
                             'go on by themselves. For more decisions: fewer characters, another key or model for one team, or WAIT FOR THE MODELS.'
                             .format(rate.tokens) % (names, math.ceil(every), ' for each' if len(users) > 1 else ''))
        return notes + [o['text'] for o in self.offers(setup)]

    def offers(self, setup):
        """[{text, sides, choices}] for each key with fewer requests left than this match needs: what the owner can do about it before START"""
        found, seconds, paces = [], setup['time_limit'], setup.get('pace', [0, 0])
        for rate, users in self.lanes(setup).items():
            left = rate.requests_for(seconds)
            if left is None:
                continue
            every = sum(u[3] for u in users) * 60 / rate.tokens if rate.tokens else 0
            need = sum(math.ceil(seconds / max(DECIDES_S, every, paces[u[1] == 'B'])) for u in users)
            if left >= need:
                continue
            sides = sorted({u[1] for u in users})
            choices = []
            for pace in (15, 20, 30, 45, 60, 90, 120):
                if sum(math.ceil(seconds / max(pace, every)) for _ in users) <= left * 0.9:
                    choices.append({'do': 'pace', 'sides': sides, 'pace': pace, 'text': 'ONE DECISION EVERY %d S' % pace})
                    break
            for side in sides:
                if any(u[1] == side and not u[2].unit for u in users):
                    choices += [dict(c, sides=[side], text='TEAM %s: %s' % (side, c['text'])) for c in [
                        {'do': 'connect', 'provider': 'mock', 'model': PROVIDERS['mock']['model'], 'text': 'MOCK, SIMPLE RULES'}, *self.local_models()]]
            found.append({'sides': sides, 'left': left, 'need': need, 'choices': choices, 'text': 'The key of %s has about %d request%s for this match, which may need %d. After that its units go on by themselves.' % (
                ' and '.join(u[0] for u in users), left, '' if left == 1 else 's', need)})
        return found

    def local_models(self):
        """the model servers that answer on this computer now, as choices of an offer"""
        if time.monotonic() - self.looked > 10:
            self.looked, self.local = time.monotonic(), []
            for name, p in PROVIDERS.items():
                if p['local'] and name != 'mock':
                    try:
                        models = [m for m in list_models(p['api'], p['url'], {}, timeout=1) if 'embed' not in m]
                    except Exception:
                        continue
                    if models:
                        self.local.append({'do': 'connect', 'provider': name, 'model': models[0], 'text': '%s, %s' % (p['name'].split(' (')[0].upper(), models[0])})
        return self.local

    def logins(self, card):
        """whose keys a card may use when its own field is empty: its own; a character also that of its team and its colleagues"""
        team = self.teams[card.side]
        return [card.login] + ([m.login for m in (team, *team.own.values()) if m is not card] if card.unit else [])

    def model(self, side, unit):
        """the card of a team, or that of one unit, made when it is first used"""
        team = self.teams[side]
        if not unit:
            return team
        if not re.fullmatch(side + r'[1-9]\d?', str(unit)):
            raise Refused('Unknown character.')
        return team.own.get(unit) or Model(self, side, team.login.provider, unit)

    def connect(self, side, unit, body):
        model, team = self.model(side, unit), self.teams[side]
        before = team.model_of(unit).login if unit else team.login
        if unit and not body.get('provider'):          # back to the model of the team
            team.own.pop(unit, None)
            self.changed(side, unit, before, team.login)
            return None
        model.connect(body)
        if unit:
            team.own[unit] = model
        self.changed(side, unit, before, model.login)
        return model.login

    def changed(self, side, unit, old, new):
        """a team or a unit goes on with another model in the middle of a match: the stream and the recording say so, or later errors look like those of the wrong provider"""
        if not self.running():
            return
        name, who, t = self.teams[side].name, unit or 'TEAM ' + side, round(self.match.time, 2)
        if (old.provider, old.base_url, old.model) != (new.provider, new.base_url, new.model):
            text = '%s now has %s, before it had %s.' % (who, name(new), name(old))
        else:
            text = '%s is connected to %s again%s.' % (who, name(new), '' if old.key == new.key else ', with another key')
        self.log(side, unit or side, 'NOTE', text)
        self.events.write({'t': t, 'type': 'model', 'team': side, 'unit': unit or '', 'provider': new.provider, 'model': new.model,
                           'before': {'provider': old.provider, 'model': old.model}})

    def clear_key(self, side, unit):
        model = self.teams[side].model_of(unit) if unit else self.teams[side]
        if not unit or model.unit == unit:          # never the key of the team through a character
            model.clear_key()

    def scenarios(self):
        return {k: dict(v, title=v['setup']['title'] if 'setup' in v else k) for k, v in setups.load_all().items()}

    def save_scenario(self, raw, title, replace):
        return setups.save(raw, title, replace, lambda t: self.events.scrub(t) == t)

    def kept(self, setup):
        """the file with the buildings that a match with this setup would go on with, '' without one"""
        path = os.path.join(self.args.saves, 'construction-%s.json' % setup['name'])
        return path if setup.get('construction', {}).get('save') and os.path.isfile(path) else ''

    def kept_note(self, setup):
        path = self.kept(setup)
        if not path:
            return []
        try:
            with open(path, encoding='utf-8') as f:
                teams = kept_buildings(json.load(f))
        except (OSError, ValueError, KeyError, IndexError, TypeError):
            return ['The saved buildings of this match cannot be read. It begins anew.']
        return ['This match goes on with its saved buildings. ' + ' '.join('TEAM %s: %s.' % row for row in teams.items())]

    def forget(self, setup):
        """the next match with this setup begins with empty plots"""
        if self.running():
            raise Refused('A match is running. Stop it first.')
        path = self.kept(setup)
        if path:
            os.remove(path)

    def running(self):
        return bool(self.match and self.match.phase != 'ended')

    def state(self):
        m = self.match
        teams = {s: t.state() for s, t in self.teams.items()}
        names = m.info['sides'] if m else ('CREW', 'POLICE')
        for s, name in zip('AB', names):
            teams[s]['name'] = name
        obs = [u.obs for u in m.units if u.obs] if m else []
        seconds = m.info['time_limit'] if m else 0
        return {'teams': teams, 'match': {
                    'phase': m.phase if m else 'none', 'title': m.info['title'] if m else 'NO MATCH', 'name': m.name if m else '',
                    'kind': m.kind if m else '', 'clock': clock(m.time if m else 0),
                    'step': min(int(m.time * HZ), seconds * HZ) if m else 0, 'steps': seconds * HZ,
                    'result': m.result if m else '', 'winner': m.winner if m else '',
                    'units': {s: m.sides[s] for s in 'AB'} if m else {'A': [], 'B': []}, 'roster': m.roster() if m else [],
                    'heat': max((o['heat'] for o in obs), default=0), 'camera': m.camera['view'] if m else '',
                    'building': m.building() if m else None},
                'recording': {'on': self.events.on, 'file': m.name + '.jsonl' if m else '', 'video': bool(m and m.video_on)},
                'view': {'live': self.running() and self.view.fps() > 0, 'fps': round(self.view.fps()), 'problem': self.view.problem,
                         'mode': self.args.view, 'source': self.view.source}}

    def set_task(self, side, task, checked=False):
        team = self.teams[side]
        if not checked and team.phase not in ('online', 'connecting') and not team.own:
            raise Refused('TEAM %s has no working model. Fill in the model card and press RUN there first.' % side)
        team.task, team.running = task.strip()[:2000], True
        if self.running():
            self.log(side, side, 'TASK', team.task or '(no task)')
            self.match.new_tasks(side)

    def start_match(self, scenario, raw, tasks, video, hidden):
        """scenario: the name of a stored one, or raw: a setup from the page"""
        with self.lock:
            if self.running():
                raise Refused('A match is already running.')
            if raw is None:
                found = self.scenarios().get(scenario)
                if not found:
                    raise Refused('Unknown scenario.')
                if 'error' in found:
                    raise Refused(found['error'])
                raw = found['setup']
            setup = setups.read(raw)
            if not (os.path.isfile(self.args.binary) and os.access(self.args.binary, os.X_OK)):
                raise Refused('GAME NOT FOUND: %s. Start server.py with --binary and the path of the game.' % self.args.binary)
            if not self.args.display:
                raise Refused('NO DISPLAY: start the server in a desktop session, or give it one with --display :0')
            for side, team in self.teams.items():
                units = {a['id']: a for a in setups.members(setup, side)}
                for unit in [u for u in team.own if 'model' not in units.get(u, ())]:
                    del team.own[unit]                      # the setup says who has a model of its own
                for unit, a in units.items():
                    login = unit in team.own and team.own[unit].login
                    if 'model' in a and not (login and a['model'] == {k: getattr(login, k) for k in ('provider', 'base_url', 'model')}):
                        raise Refused('%s has a model of its own, which is not connected. Open MATCH SETUP and press RUN there, or choose TEAM MODEL.' % unit)
                for unit in units:
                    model = team.model_of(unit)
                    if model.phase != 'online':
                        where = 'Fill in the model card and press RUN there first.' if model is team else 'Open MATCH SETUP and press RUN at its model first.'
                        raise Refused('%s has no working model (%s). %s' % (model.who, model.status()['text'], where))
            for i, side in enumerate('AB'):
                self.teams[side].running = False
                self.set_task(side, str(tasks.get(side) or setup['tasks'][i]), True)
                setup['tasks'][i] = self.teams[side].task
            self.match = Match(self, setup, video, hidden)
            self.match.start()

    def set_recording(self, on):
        if on == self.events.on:
            return
        t = round(self.match.time, 2) if self.match else 0
        if not on:
            self.events.write({'t': t, 'type': 'recording', 'on': False})
        self.events.on = on
        if on:
            self.events.write({'t': t, 'type': 'recording', 'on': True})
        if self.running():
            self.match.record()

    def close(self):
        m = self.match
        if m and self.running():
            m.stop()
            for _ in range(100):
                if m.phase == 'ended':
                    break
                time.sleep(0.1)


class Handler(http.server.BaseHTTPRequestHandler):
    app = None
    server_version, sys_version = 'CNS', ''
    protocol_version, disable_nagle_algorithm = 'HTTP/1.1', True      # one connection for many small answers

    def log_message(self, *a):       # request lines contain the session token
        pass

    def handle_one_request(self):
        try:
            super().handle_one_request()
        except (BrokenPipeError, ConnectionResetError):     # the browser has left: a tab closed or loaded again
            self.close_connection = True

    def answer(self, status, body, kind='application/json', **headers):
        data = body if isinstance(body, bytes) else self.app.events.dumps(body).encode()
        self.send_response(status)
        self.send_header('Content-Type', kind)
        self.send_header('Content-Length', str(len(data)))
        self.common(headers)
        self.wfile.write(data)

    def common(self, headers=()):
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Referrer-Policy', 'no-referrer')     # the address holds the session token
        self.send_header('X-Content-Type-Options', 'nosniff')
        if self.close_connection:
            self.send_header('Connection', 'close')
        for k, v in dict(headers).items():
            self.send_header(k.replace('_', '-'), v)
        self.end_headers()

    def allowed(self):
        """right host name (no DNS rebinding) and session token"""
        self.url = urllib.parse.urlparse(self.path)
        self.query = {k: v[0] for k, v in urllib.parse.parse_qs(self.url.query).items()}
        host = self.headers.get('Host', '').rsplit(':', 1)[0]
        token = self.headers.get('X-CNS-Token') or self.query.get('token', '')
        if host in ('127.0.0.1', 'localhost') and hmac.compare_digest(token.encode(), self.app.token.encode()):
            return True
        self.close_connection = True      # a request body may be left unread
        self.answer(403, {'error': 'Open the address that server.py printed; it contains the session token.'})
        return False

    def do_GET(self):
        if not self.allowed():
            return
        path = self.url.path
        try:
            if path == '/':
                with open(os.path.join(HERE, 'index.html'), 'rb') as f:
                    self.answer(200, f.read(), 'text/html; charset=utf-8', Content_Security_Policy=(
                        "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline' https://fonts.googleapis.com; "
                        "font-src https://fonts.gstatic.com; img-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'"))
            elif path == '/api/state':
                self.answer(200, self.app.state())
            elif path == '/api/providers':
                self.answer(200, PROVIDERS)
            elif path == '/api/scenarios':
                self.answer(200, self.app.scenarios())
            elif path == '/api/builder':
                self.answer(200, {'roles': {k: {'name': n, 'kind': kind} for k, (n, kind, _) in setups.ROLES.items()},
                                  'wins': {k: {'name': n, 'one': one, 'crimes': setups.WIN_RULES[k]['crimes']} for k, (n, one) in setups.WINS.items()}, 'world': setups.WORLD,
                                  'limits': {'players': setups.MAX_PLAYERS, 'bystanders': setups.MAX_BYSTANDERS, **setups.S['construction_fields']},
                                  'build_wins': setups.BUILD_WINS, 'worker_price': setups.RULES['worker_price'],
                                  'blueprints': {k: {'name': v['name'], 'cost': setups.cost(k)} for k, v in setups.BLUEPRINTS.items()}})
            elif path == '/api/events':
                self.stream_events()
            elif path == '/api/frame':
                self.one_frame()
            elif path == '/stream.mjpg':
                self.stream_view()
            elif path == '/api/export':
                self.export()
            else:
                self.answer(404, {'error': 'not found'})
        except (BrokenPipeError, ConnectionResetError):
            pass
        except ValueError:
            self.close_connection = True
            self.answer(400, {'error': 'A number was expected.'})

    def stream_events(self):
        app, ev = self.app, self.app.events
        number = int(self.headers.get('Last-Event-ID') or self.query.get('after') or 0)
        self.close_connection = True
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream')
        self.common()
        if number > ev.count:          # left over from an earlier server
            number = 0
        shown, beat = '', time.monotonic()
        while True:
            with ev.cond:
                ev.cond.wait_for(lambda: ev.count > number, 0.25)
                rows = [r for r in ev.rows if r[0] > number]
            out = ''.join('id: %d\nevent: log\ndata: %s\n\n' % r for r in rows)
            if rows:
                number = rows[-1][0]
            state = ev.dumps(app.state())
            if state != shown:
                shown = state
                out += 'event: state\ndata: %s\n\n' % state
            if not out and time.monotonic() - beat > 10:
                out = ': still here\n\n'
            if out:
                beat = time.monotonic()
                self.wfile.write(out.encode())

    def one_frame(self):
        """The next picture. The page asks for them one by one, so a slow browser skips pictures; with
        /stream.mjpg in an <img> Firefox queues them without limit and the page stops reacting."""
        frame, number = self.app.view.next(int(self.query.get('after') or 0), 2)
        if number == int(self.query.get('after') or 0) or not frame:
            self.answer(204, b'')
        else:
            self.answer(200, frame, 'image/jpeg', X_Frame=str(number))

    def stream_view(self):
        view, number = self.app.view, 0
        self.close_connection = True
        self.send_response(200)
        self.send_header('Content-Type', 'multipart/x-mixed-replace; boundary=frame')
        self.common()
        while True:
            frame, new = view.next(number, 5)
            if new != number and frame:
                number = new
                self.wfile.write(b'--frame\r\nContent-Type: image/jpeg\r\nContent-Length: %d\r\n\r\n%s\r\n' % (len(frame), frame))

    def export(self):
        name = self.query.get('match') or (self.app.match.name if self.app.match else '')
        path = os.path.join(self.app.events.folder, name + '.jsonl')
        if not re.fullmatch(r'match_\d+', name) or not os.path.isfile(path):
            self.answer(404, {'error': 'There is no recording to export yet.'})
            return
        with open(path, 'rb') as f:
            self.answer(200, f.read(), 'application/x-ndjson', Content_Disposition='attachment; filename="%s.jsonl"' % name)

    def do_POST(self):
        if not self.allowed():
            return
        app = self.app
        try:
            size = int(self.headers.get('Content-Length', 0))
            if size < 0:                # read(-1) would wait until the other side closes
                self.close_connection = True
                raise ValueError(size)
            if size > 262144:
                self.close_connection = True
                raise Refused('Request too large.')
            body = json.loads(self.rfile.read(size) or b'{}')
            path = self.url.path
            side, unit = body.get('team'), body.get('unit') or ''
            if path in ('/api/connect', '/api/models', '/api/task', '/api/key/clear') and side not in ('A', 'B'):
                raise Refused('Unknown team.')
            if path == '/api/connect':
                login = app.connect(side, unit, body)
                self.answer(200, {'ok': True, 'login': login and {k: getattr(login, k) for k in ('provider', 'base_url', 'model')}})
                return
            elif path == '/api/models':
                self.answer(200, app.model(side, unit).models(body))
                return
            elif path == '/api/key/clear':
                app.clear_key(side, unit)
            elif path == '/api/setup/check':
                setup = setups.read(body.get('setup'))
                self.answer(200, {'setup': setup, 'notes': app.kept_note(setup) + setups.notes(setup) + app.limit_notes(setup), 'offers': app.offers(setup), 'win': setups.win_text(setup), 'kept': bool(app.kept(setup)),
                                  'auto': [setups.default_side(setup, s) for s in 'AB']})
                return
            elif path == '/api/setup/forget':
                app.forget(setups.read(body.get('setup')))
            elif path == '/api/setup/save':
                self.answer(200, {'name': app.save_scenario(body.get('setup') or {}, body.get('title'), bool(body.get('replace')))})
                return
            elif path == '/api/task':
                app.set_task(side, str(body.get('task') or ''))
            elif path == '/api/match/start':
                app.start_match(body.get('scenario'), body.get('setup'), body.get('tasks') or {}, bool(body.get('video')),
                                body.get('hidden', True) is not False)
            elif path == '/api/match/stop':
                if app.running():
                    app.match.stop()
            elif path == '/api/recording':
                app.set_recording(bool(body.get('on')))
            elif path == '/api/camera':
                if not app.running():
                    raise Refused('The camera needs a running match.')
                app.match.look_at(body)
            else:
                self.answer(404, {'error': 'not found'})
                return
            self.answer(200, {'ok': True})
        except setups.Bad as e:
            self.answer(409, {'error': str(e)})
        except (ValueError, AttributeError, TypeError):
            self.answer(400, {'error': 'The request is not valid.'})
        except (BrokenPipeError, ConnectionResetError):
            pass


def checks(args):
    """[(there or not, what, text)]: what this computer needs for a match. Nothing here stops the server: models can be connected without a game."""
    game, rows = args.binary, []
    if not os.path.isfile(game):
        rows.append((False, 'game', game + ' is not there. THE BRO is a separate product; say where it is with --binary FILE or THE_BRO_GAME=FILE'))
    elif not os.access(game, os.X_OK):
        rows.append((False, 'game', game + ' may not be run. Allow it with: chmod +x ' + game))
    else:
        rows.append((True, 'game', game))
    if os.path.isfile(game):
        rows.append((not args.no_map, 'map', args.no_map + ': an invented one is shown' if args.no_map else 'of the stand-in world' if setups.WORLD.get('demo') else 'of the game'))
    for tool, need in ((args.ffmpeg, 'videos of matches'), (args.xdotool, 'giving the keyboard back when the game window opens, and --view window')):
        found = shutil.which(tool)
        rows.append((bool(found), os.path.basename(tool), found or 'needed for %s. Install it with: sudo apt install %s' % (
            need, 'ffmpeg' if tool == args.ffmpeg else 'xdotool')))
    rows.append((bool(args.display), 'display', args.display or 'needed by the game. Start the server in a desktop session, or give it one with --display :0'))
    return rows


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--port', type=int, default=8420, help='port on 127.0.0.1 (0: any free one)')
    ap.add_argument('--binary', default=GAME, help='the game; THE_BRO_GAME in the environment does the same')
    ap.add_argument('--display', default=os.environ.get('DISPLAY', ''), help='X display for the game window')
    ap.add_argument('--fps', type=int, default=30, help='frame rate of the live view, at most 60')
    ap.add_argument('--view', choices=('stream', 'window', 'off'), default='stream',
                    help='where the live view comes from: the game itself, a capture of its window (ffmpeg and xdotool), or none')
    ap.add_argument('--agent-timeout', type=float, default=0, metavar='SECONDS',
                    help='how long a model may take for one decision (usual: %d, and %d for the first one and in step mode)' % ANSWER_S)
    ap.add_argument('--think-interval', type=float, default=2, help='shortest time between two decisions of one model')
    ap.add_argument('--max-players', type=int, default=setups.MAX_PLAYERS, metavar='N',
                    help='characters of both teams together, 2 to %d; more than %d make the picture slower' % (setups.MOST, setups.MAX_PLAYERS))
    ap.add_argument('--timescale', type=float, default=1, help='speed of the game, 0.25 to 8; for tests, because the models do not get faster')
    ap.add_argument('--recordings', default=os.path.join(ROOT, 'recordings'))
    ap.add_argument('--saves', default=os.path.join(ROOT, 'saves'), help='folder for the buildings of matches with SAVE CONSTRUCTION')
    ap.add_argument('--scenarios', default=setups.SAVED, help='folder for the scenarios that SAVE writes')
    ap.add_argument('--map', default=setups.MAP, help='where the map of the game is kept')
    ap.add_argument('--ffmpeg', default='ffmpeg')
    ap.add_argument('--xdotool', default='xdotool')
    args = ap.parse_args(argv)
    if not 2 <= args.max_players <= setups.MOST:
        ap.error('--max-players must be from 2 to %d' % setups.MOST)
    if not 0 <= args.port <= 65535:
        ap.error('--port must be from 0 to 65535')
    if not 0.25 <= args.timescale <= 8:
        ap.error('--timescale must be from 0.25 to 8')
    setups.MAX_PLAYERS, setups.SAVED = args.max_players, args.scenarios
    args.binary = os.path.abspath(args.binary)
    args.no_map = setups.load_map(args.binary, args.map)
    app = App(args)
    handler = type('BoundHandler', (Handler,), {'app': app})
    http.server.ThreadingHTTPServer.daemon_threads = True
    try:
        server = http.server.ThreadingHTTPServer(('127.0.0.1', args.port), handler)
    except OSError as e:
        sys.exit('Port %d on 127.0.0.1 is not free (%s). Use --port 0 for any free port.' % (args.port, e.strerror))

    def quit_(*_):
        for s in (signal.SIGINT, signal.SIGTERM):
            signal.signal(s, signal.SIG_IGN)       # a second Ctrl-C must not leave the game running
        # not an exception: it would hit the server in the middle of a connection, or the lines below before there is somebody to catch it
        threading.Thread(target=server.shutdown, daemon=True).start()
    for s in (signal.SIGINT, signal.SIGTERM):
        signal.signal(s, quit_)
    for good, name, text in checks(args):
        print('%-8s %-10s %s' % ('OK' if good else 'MISSING', name, text))
    print('OK       port       %d' % server.server_port)
    print('\nCNS dashboard: http://127.0.0.1:%d/?token=%s' % (server.server_port, app.token), flush=True)
    print('Stop it with Ctrl-C.', flush=True)
    try:
        server.serve_forever(0.1)
    finally:
        app.close()
        server.server_close()


if __name__ == '__main__':
    signal.signal(signal.SIGINT, signal.default_int_handler)
    try:
        main()
    except KeyboardInterrupt:           # before the server is there, while the game writes its map
        sys.exit(130)
