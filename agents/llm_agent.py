# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 gigabite20
"""The calls to the providers, which the dashboard uses too, and as a program: one agent that is led by a language model.

    python3 agents/llm_agent.py --port 7777 --id A1 --model gpt-4o-mini --task "Rob SHOP 4, then escape"

The key comes from OPENAI_API_KEY or ANTHROPIC_API_KEY. A server of your own (--base-url) may need none."""
import errno, http.client, itertools, json, math, os, re, selectors, socket, sys, time, urllib.error, urllib.parse, urllib.request
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from cns_client import join, run
from cns_schema import ACTIONS as ACTION_SPECS, BLUEPRINTS, CONSTRUCTION, RULES, cost, pieces, usage


# hints for a model beside the parameters; the names themselves come from the schema
_HINTS = {
    'rob': 'on foot, within 10 m of shop, takes 4 s: keep still until cash rises', 'arrest': 'police only, within 4 m: chase first',
    'escape': 'travel to the escape point', 'enter_vehicle': 'an id from vehicles, within 60 m: walks there first', 'drive_to': 'only in a vehicle',
    'call_backup': 'police, shopkeeper, witness', 'buy_material': "within 14 m of the builder's yard", 'load': 'at the wheel of a cargo van at the yard',
    'deliver': 'van stopped at most %d m from the plot, in it or beside it' % RULES['deliver_reach'], 'build': 'starts a building', 'assign_worker': 'workers build, they must be sent to a plot',
}
_NOT_ASKED = ('continue', 'board_transport', 'ride_to', 'alight')         # understood, but not offered: they help no goal
ACTIONS = tuple(ACTION_SPECS)


def offered(construction, crimes=True):
    """the actions as a prompt lists them"""
    names = [a for a in ACTIONS if a not in _NOT_ASKED and (a in CONSTRUCTION) == construction and (crimes or a not in ('rob', 'attack', 'fire'))]
    return ', '.join(usage(a) + (' (%s)' % _HINTS[a] if a in _HINTS else '') for a in names)


PROMPT = (
    'You control one game agent over a JSON protocol. Units are metres, positions are x (east) and z (south). '
    'Reply with one JSON object and nothing else: {"thinking": "...", "action": {"action": "<name>", ...}}. '
    '"thinking" is one short sentence for the spectators: why you do this now. '
    'Actions (? marks what may be left out): ' + offered(False) + '. '
    'Police may arrest, chase and shoot only criminals of another team and people who are wanted. '
    'An action goes on until you send another one, so repeat it only to change it. '
    'Observation keys include pos [x,y,z], role, team, team_name, health, weapon, ammo, cash, robbing, '
    'shop [x,z], shop_dist, escape [x,z], others (agents you can see, with their role; those with your team number are on your side; '
    'wanted: this one committed a crime), match (win: how this match is won, can_win: whether your team can win that way, '
    'goal [x,z]: where to go next for it, scores of both teams, needed, passed, carrying, time_left in seconds), '
    'vehicles, says, backups, heat, time, in_vehicle, vehicle, vehicle_speed, vehicle_damage, '
    'area, street and places (named places around you: use these names when you say where you are), '
    'intent and intent_target (what you are doing now), ended (why the last order is over), blocked (seconds without getting ahead), hiding. dist is the distance from you.')

PROMPT_CONSTRUCTION = (
    'This match is about building. Actions for it: ' + offered(True) + '. '
    'A building needs its material on the plot stage by stage and workers there. construction in the observation has money of the team, yard_pos, '
    'stock (paid, waits at the yard), cargo and cargo_room of your van, plots with pos (delivery zone), needs, workers and waits_for. '
    'Buildings (cost, pieces): ' + ', '.join('%s $%d %d' % (b, cost(b), sum(pieces(b).values())) for b in BLUEPRINTS) + '.')

# parts of an observation that no action above can use
_UNUSED = {'action', 'tick', 'step', 'riding', 'nearby_stops', 'next_departures', 'locations'}
_UNUSED_CAR = {'damage', 'occupancy', 'seats'}         # area, street and places stay: they are what an agent can tell about


def shorten(obs):
    """the observation as the model sees it: only what it can use, with distances, nearest first"""
    x, z = obs['pos'][0], obs['pos'][2]

    def near(rows, unused=()):
        rows = [dict({k: v for k, v in r.items() if k not in unused},
                     dist=round(math.hypot(r['pos'][0] - x, r['pos'][1] - z))) for r in rows]
        return sorted(rows, key=lambda r: r['dist'])
    small = {k: v for k, v in obs.items() if k not in _UNUSED}
    if 'others' in obs:
        small['others'] = near(obs['others'])
    if 'vehicles' in obs:
        small['vehicles'] = near(obs['vehicles'], _UNUSED_CAR)
    return small


def build_prompt(obs, task='', notes=''):
    """The whole prompt for one decision. task: the owner's instruction, notes: news since the last one."""
    crimes = obs.get('match', {}).get('crimes', True)
    parts = [PROMPT if crimes else PROMPT.replace(offered(False), offered(False, False)) + ' There are no crimes in this match: no robbery, no shots.']
    parts += [PROMPT_CONSTRUCTION] if 'construction' in obs else []
    if task:
        parts.append('Your task from the owner: ' + task)
    if notes:
        parts.append(notes)
    parts.append('Observation JSON: ' + json.dumps(shorten(obs), separators=(',', ':')))
    parts.append('Reply with one JSON object only.')
    return '\n'.join(parts)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a):    # a redirect would carry the API key to another host
        return None


_family = {}            # host -> IPv4 or IPv6, whichever answered last
_UNDER_WAY = (0, errno.EINPROGRESS, errno.EWOULDBLOCK, getattr(errno, 'WSAEWOULDBLOCK', 0))


def _dial(address, timeout=None, source=None):
    """socket.create_connection, but it does not wait for one address before it tries the next (RFC 8305). Many networks announce an IPv6 that leads nowhere,
    and a provider has up to eight such addresses: one after the other they would take minutes."""
    timeout = timeout if isinstance(timeout, (int, float)) else 30
    rows = socket.getaddrinfo(*address, type=socket.SOCK_STREAM)
    good = _family.get(address[0], rows[0][0])
    left = [r for pair in itertools.zip_longest([r for r in rows if r[0] == good], [r for r in rows if r[0] != good]) for r in pair if r]
    end, error, tried = time.monotonic() + timeout, TimeoutError('timed out'), []
    with selectors.DefaultSelector() as ready:
        try:
            while left or ready.get_map():
                if left:
                    family, kind, proto, _, to = left.pop(0)
                    try:
                        tried.append(socket.socket(family, kind, proto))
                        tried[-1].setblocking(False)
                        code = tried[-1].connect_ex(to)
                        if code not in _UNDER_WAY:
                            raise OSError(code, os.strerror(code))
                        ready.register(tried[-1], selectors.EVENT_WRITE)
                    except OSError as e:        # no way to this kind of address: the next one, at once
                        error = e
                        continue
                now = time.monotonic()
                if now >= end:
                    raise TimeoutError('timed out')
                for key, _ in ready.select(min(end - now, 0.25 if left else end - now)):
                    s = key.fileobj
                    ready.unregister(s)
                    code = s.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
                    if code:
                        error = OSError(code, os.strerror(code))
                        continue
                    tried.remove(s)
                    s.settimeout(timeout)
                    _family[address[0]] = s.family
                    return s
            raise error
        finally:
            for s in tried:
                s.close()


class _Http(http.client.HTTPConnection):
    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self._create_connection = _dial


class _Https(http.client.HTTPSConnection):
    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self._create_connection = _dial


class _HttpHandler(urllib.request.HTTPHandler):
    def http_open(self, req):
        return self.do_open(_Http, req)


class _HttpsHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_Https, req, context=self._context)


_opener = urllib.request.build_opener(_NoRedirect, _HttpHandler, _HttpsHandler)


def _open(req, timeout):
    """An HTTP error keeps its text in e.text and its connection is closed at once: not everybody who catches it reads it."""
    try:
        return _opener.open(req, timeout=timeout)
    except urllib.error.HTTPError as e:
        try:
            e.text = e.read(1 << 20).decode(errors='replace').strip()
        except Exception:
            e.text = ''
        e.close()
        raise


# Some providers (Groq, behind Cloudflare) answer 403 to Python's own name.
_AGENT = {'User-Agent': 'cns-agent/1.0', 'Accept': 'application/json'}


def _merged(body, more):
    """body with the fields of more in it, also inside of objects that both have"""
    out = dict(body)
    for k, v in more.items():
        out[k] = _merged(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


# Fields that not every model takes: how an error calls them.
_HINTS_400 = {'temperature': r'temperature', 'effort': r'effort|reasoning|thinking', 'json': r'response_?format|json|schema|structured|mime|output_config.?.?format'}


def _post(url, data, tuning, headers, timeout, seen=None):
    """POST JSON. tuning: {name: [fields, the best first]} are fields that some models refuse with a 400. The one that the error names is then left out or
    takes its next version, and the others stay; when it names none, they go one after the other.
    seen: a dict that takes the headers and the number of tokens of the answer, and as "form" the versions that were accepted, to begin with them the next time."""
    seen = {} if seen is None else seen
    headers = {**_AGENT, 'Content-Type': 'application/json', **headers}
    before = dict(seen.get('form') or {})
    form = dict(before)
    while True:
        body = data
        for name, versions in tuning.items():
            if form.get(name, 0) < len(versions):
                body = _merged(body, versions[form.get(name, 0)])
        req = urllib.request.Request(url, data=json.dumps(body).encode(), headers=headers)
        try:
            with _open(req, timeout=timeout) as r:
                seen['headers'], j = r.headers, json.loads(r.read())
            use = (j.get('usage') or j.get('usageMetadata') or {}) if isinstance(j, dict) else {}
            seen['tokens'] = use.get('total_tokens') or use.get('totalTokenCount') or (use.get('input_tokens') or 0) + (use.get('output_tokens') or 0)
            seen['form'] = form
            return j
        except urllib.error.HTTPError as e:
            left = [n for n, versions in tuning.items() if form.get(n, 0) < len(versions)]
            if e.code != 400 or not left or re.search(r'api.?key', e.text, re.I) or 'json_validate_failed' in e.text:
                seen['form'] = before           # it was not about these fields
                raise
            name = next((n for n in left if re.search(_HINTS_400[n], e.text, re.I)), left[0])
            form[name] = form.get(name, 0) + 1


# What an answer looks like when a provider can hold the model to a schema. The names of objects must be known before, so orders are a list there.
_PARAMS = {'type': 'array', 'items': {'type': 'object', 'properties': {'name': {'type': 'string'}, 'value': {'type': 'string'}},
                                      'required': ['name', 'value'], 'additionalProperties': False}}
_ORDERS = {'type': 'object', 'properties': {
    'plan': {'type': 'string'},
    'orders': {'type': 'array', 'items': {'type': 'object', 'properties': {'unit': {'type': 'string'}, 'action': {'type': 'string', 'enum': list(ACTIONS)}, 'params': _PARAMS},
                                          'required': ['unit', 'action', 'params'], 'additionalProperties': False}}},
    'required': ['plan', 'orders'], 'additionalProperties': False}
_AS_LIST = ('\nHere "orders" is a list with one entry for each unit: {"unit":"A1","action":"go_to","params":[{"name":"x","value":"12"},{"name":"z","value":"-40"}]}. '
            'An empty list lets all go on.')


def _anthropic_url(base_url, path):
    base = base_url.rstrip('/')
    return base + ('' if base.endswith('/v1') else '/v1') + path


# The three kinds of API. headers: the login, when it is not the usual one of that API. json_mode: the prompt asks for JSON, so the provider may enforce it.

def call_openai_compatible(prompt, base_url, model, api_key, timeout=30, extra=None, headers=None, seen=None, json_mode=False):
    data, seen = {'model': model, 'messages': [{'role': 'user', 'content': prompt}]}, {} if seen is None else seen
    if headers is None:
        headers = {'Authorization': 'Bearer ' + api_key} if api_key else {}
    # some models refuse only the temperature (gpt-5), some only the extra fields, some servers JSON mode (LM Studio)
    tuning = {'temperature': [{'temperature': 0.2}], **({'effort': [extra]} if extra else {}), **({'json': [{'response_format': {'type': 'json_object'}}]} if json_mode else {})}
    try:
        j = _post(base_url.rstrip('/') + '/chat/completions', data, tuning, headers, timeout, seen)
    except urllib.error.HTTPError as e:
        if e.code != 400 or 'json_validate_failed' not in e.text:
            raise
        # Groq: what the model wrote was no JSON. It comes with the error, and the reader of the answers may still make something of it
        seen.update(headers=e.headers, tokens=0)
        try:
            return json.loads(e.text)['error'].get('failed_generation') or ''
        except (ValueError, KeyError, TypeError, AttributeError):
            return ''
    return j['choices'][0]['message'].get('content') or ''


def call_anthropic(prompt, base_url, model, api_key, timeout=30, headers=None, seen=None, json_mode=False):
    # Current models reject temperature, and their thinking counts toward max_tokens. Low effort
    # keeps the answer quick; models without the effort setting get the request again without it.
    ask = lambda text: [{'role': 'user', 'content': text}]                                              # noqa: E731
    data, tuning = {'model': model, 'max_tokens': 4096, 'messages': ask(prompt)}, {'effort': [{'output_config': {'effort': 'low'}}]}
    if json_mode and '"orders"' in prompt:
        tuning['json'] = [{'output_config': {'format': {'type': 'json_schema', 'schema': _ORDERS}}, 'messages': ask(prompt + _AS_LIST)}]
    if headers is None:
        headers = {'x-api-key': api_key} if api_key else {}
    j = _post(_anthropic_url(base_url, '/messages'), data, tuning, {'anthropic-version': '2023-06-01', **headers}, timeout, seen)
    if j.get('stop_reason') in ('schema_enforcement_failed', 'refusal'):       # what is there is not an answer
        return ''
    return ''.join(p.get('text', '') for p in j.get('content', []) if p.get('type') == 'text')


def call_gemini(prompt, base_url, model, api_key, timeout=30, headers=None, seen=None, json_mode=False):
    """Google's own API: its newer keys (AQ...) are not reliable on the OpenAI-compatible address."""
    data = {'contents': [{'role': 'user', 'parts': [{'text': prompt}]}]}
    if headers is None:
        headers = {'x-goog-api-key': api_key}
    name = model if '/' in model else 'models/' + model
    # as little thinking as the model allows: it costs time, and its tokens count. Not every model knows every level.
    tuning = {'effort': [{'generationConfig': {'thinkingConfig': {'thinkingLevel': level}}} for level in ('MINIMAL', 'LOW')], 'temperature': [{'generationConfig': {'temperature': 0.2}}],
              **({'json': [{'generationConfig': {'responseMimeType': 'application/json'}}]} if json_mode else {})}
    j = _post('%s/%s:generateContent' % (base_url.rstrip('/'), urllib.parse.quote(name)), data, tuning, headers, timeout, seen)
    parts = j['candidates'][0].get('content', {}).get('parts', [])
    return ''.join(p.get('text', '') for p in parts if not p.get('thought'))


CALLS = {'openai': call_openai_compatible, 'anthropic': call_anthropic, 'gemini': call_gemini}
_NOT_CHAT = re.compile(r'embed|whisper|tts|speech|orpheus|transcribe|moderation|rerank|dall-e|image|imagen|veo|sora|guard|realtime|lyria|'
                       r'deep-research|antigravity|banana|genie|robotics|computer-use|customtools|\blive\b|gemini-omni', re.I)


def list_models(api, base_url, headers, timeout=15):
    """Names of the models a provider offers, without those that cannot chat. ValueError: it sends no such list."""
    base = base_url.rstrip('/')
    url = {'openai': base + '/models', 'anthropic': _anthropic_url(base_url, '/models?limit=1000'),
           'gemini': base + '/models?pageSize=1000'}[api]
    if api == 'anthropic':
        headers = {'anthropic-version': '2023-06-01', **headers}
    with _open(urllib.request.Request(url, headers={**_AGENT, **headers}), timeout=timeout) as r:
        j = json.loads(r.read())
    rows = j if isinstance(j, list) else (j.get('data') or j.get('models')) if isinstance(j, dict) else None
    if not isinstance(rows, list):
        raise ValueError('no list of models')
    names = set()
    for m in rows:
        if not isinstance(m, dict):
            continue
        name = m.get('id') or m.get('name') or m.get('model')
        if not isinstance(name, str) or _NOT_CHAT.search(name):
            continue
        if 'generateContent' not in m.get('supportedGenerationMethods', ['generateContent']):
            continue
        names.add(name[7:] if api == 'gemini' and name.startswith('models/') else name)
    return sorted(names, key=str.lower)


def parse_reply(text):
    """(thinking, action) from {"thinking": "...", "action": {...}} or a bare action; action is None if unusable."""
    text = re.sub(r'<think>.*?(</think>|$)', '', text or '', flags=re.S)   # some local models print their reasoning
    decoder, start = json.JSONDecoder(), text.find('{')
    while start >= 0:
        try:
            obj, _ = decoder.raw_decode(text, start)
        except ValueError:
            start = text.find('{', start + 1)
            continue
        thinking = obj.get('thinking')
        thinking = thinking.strip() if isinstance(thinking, str) else ''
        act = obj.get('action')
        if isinstance(act, str):
            act = {k: v for k, v in obj.items() if k != 'thinking'}
        if not isinstance(act, dict) or act.get('action') not in ACTIONS:
            return thinking, None
        known = ACTION_SPECS[act['action']]['params']
        act = {k: v for k, v in act.items() if isinstance(v, (str, int, float)) and (not isinstance(v, bool) or known.get(k, {}).get('type') == 'bool')}
        if act['action'] == 'enter_vehicle' and 'id' not in act and 'vehicle' in act:
            act['id'] = act.pop('vehicle')   # what models like to call it
        return thinking, act
    return '', None


def parse_action(text):
    return parse_reply(text)[1]


def main():
    import argparse
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--host', default='127.0.0.1')
    ap.add_argument('--port', type=int, default=7777)
    ap.add_argument('--id', default='llm')
    ap.add_argument('--token', default=os.environ.get('CNS_TOKEN'))
    ap.add_argument('--provider', default=None, choices=['openai', 'anthropic'])
    ap.add_argument('--base-url', default=None)
    ap.add_argument('--model', default=None)
    ap.add_argument('--task', default='', help='instruction added to the prompt')
    args = ap.parse_args()

    if args.provider is None:
        if os.environ.get('ANTHROPIC_API_KEY') and not os.environ.get('OPENAI_API_KEY'):
            args.provider = 'anthropic'
        else:
            args.provider = 'openai'

    if args.provider == 'anthropic':
        api_key = os.environ.get('ANTHROPIC_API_KEY')
        own_url = args.base_url or os.environ.get('ANTHROPIC_BASE_URL')
        base_url = own_url or 'https://api.anthropic.com/v1'
        model = args.model or os.environ.get('LLM_MODEL', 'claude-haiku-5-5')
        caller = call_anthropic
    else:
        api_key = os.environ.get('OPENAI_API_KEY')
        own_url = args.base_url or os.environ.get('OPENAI_BASE_URL')
        base_url = own_url or 'https://api.openai.com/v1'
        model = args.model or os.environ.get('LLM_MODEL', 'gpt-4o-mini')
        caller = call_openai_compatible

    if not api_key and not own_url:             # Ollama and LM Studio need none
        sys.exit('There is no key. Set OPENAI_API_KEY or ANTHROPIC_API_KEY, or choose a server of your own with --base-url.')

    c = join(args)
    said, seen = '', {}
    try:
        while True:
            obs = c.recv_obs(20)
            try:
                reply = caller(build_prompt(obs, args.task), base_url, model, api_key, json_mode=True, seen=seen)
                act = parse_action(reply)
                if act is None:
                    c.send_action('wait')
                else:
                    action = act.pop('action')
                    c.send_action(action, **act)
            except Exception as e:
                if str(e) != said:          # a wrong key or an unknown model must not look like a model that waits
                    said = str(e)
                    print('The model gave no answer: %s: %s' % (type(e).__name__, said), file=sys.stderr, flush=True)
                c.send_action('wait')
    except (ConnectionError, OSError):
        pass
    finally:
        c.close()


if __name__ == '__main__':
    run(main)
