# CNS agent kit

Python 3.10 or newer, no other packages. The protocol is described in [`protocol/CNS_PROTOCOL.md`](../protocol/CNS_PROTOCOL.md); all names, units, limits and rules come from `protocol/cns_schema.json`.

## A first match

One command starts the game without a window, connects a rule bot for every agent and prints the result. `--binary FILE`, or `THE_BRO_GAME` in the environment, says where the game is:

```sh
python3 agents/run_match.py scenarios/robbery.json --timescale 4 --binary /path/to/THE-BRO-linux
```

Without the game, `--binary tests/fake_game.py` plays the same match in a very small stand-in world, which is enough to try a bot of your own.

An agent of your own needs few lines. This one walks to the nearest shop and robs it. Save it in the main folder of the repository; the [README](../README.md#write-your-own-bot) there says how to start a world for it:

```python
import sys
sys.path.insert(0, 'agents')
from cns_client import join

game = join(port=7777, id='A1')         # the id of an agent in the scenario
cash = 0
try:
    while True:
        obs = game.recv_obs()
        if obs['cash'] > cash:
            cash = obs['cash']
            print('I have $%d.' % cash)
        if obs['robbing'] or 0 <= obs['shop_dist'] < 8:         # the nearest shop that has money
            game.send_action('rob')
        else:
            game.send_action('go_to', x=obs['shop'][0], z=obs['shop'][1], speed=6)
except (ConnectionError, KeyboardInterrupt):                    # the game has ended, or Ctrl-C
    print('The match is over.')
```

## Files

| File | What it does |
| --- | --- |
| `cns_schema.py` | reads the schema: roles, actions, blueprints, materials, limits, version |
| `cns_client.py` | connection to the game: handshake, `recv_obs()`, `send_action()`; `join()` connects and greets, or ends the program with a clear reason when there is no game; `run(main)` ends it quietly after Ctrl-C. Raises `WrongVersion` when game and kit do not fit together, with what to do |
| `run_match.py` | a match of rule bots without a window; `--mode step`, `--timescale N`, `--log FILE` |
| `rule_bot.py` | plays its role by simple rules: robs, flees, chases, arrests, calls for backup, drives, builds |
| `random_bot.py` | walks about, for tests |
| `llm_agent.py` | one agent led by a language model, and the calls to the providers that the dashboard uses too |
| `team.py` | what the dashboard has between model and game: the memory of a team, one short prompt for all its units, and the autopilot (`Pilot`) that carries out orders and goes on without them. No network |
| `builder.py` | the building part of `team.py`: what a team knows about its plots, and the trips between yard and plot |
| `mock_llm_server.py` | a stand-in for the providers, for tests and for trying things out without a key |

`examples/play_house.py` is a longer one: a single agent buys material, drives a van, and builds a house from the foundation to the roof. It needs the game, because the stand-in world has no construction.

## One agent with a language model

```sh
export OPENAI_API_KEY=...          # or ANTHROPIC_API_KEY
python3 agents/llm_agent.py --id A1 --model gpt-4o-mini --task "Rob SHOP 4, then escape"
```

`--base-url` or `OPENAI_BASE_URL` / `ANTHROPIC_BASE_URL` choose another server, `LLM_MODEL` the model, `CNS_TOKEN` the token of the game. Keys are read only from environment variables and are never written to files or logs. A server of your own, such as Ollama or LM Studio, may need no key.
For whole teams, Gemini, rate limits and a picture use the dashboard ([`dashboard/README.md`](../dashboard/README.md)).

The answer of a model is `{"plan": "...", "orders": {"A1": {"action": "..."}}}`. `llm_agent.py` asks for it in the JSON mode of the provider, or with a JSON schema where that is the only way (Anthropic); a field that a server refuses is left out from the next call on.
`parse_orders` in `team.py` reads it: names of the team, roles and vans stand for units, the same order twice is one order, two different orders for one unit are refused with a reason. `match.crimes` of the observation says whether robbery and attacks are allowed; without it the prompt does not offer them.

## The stand-in for the providers

`python3 agents/mock_llm_server.py --port 8099` speaks the OpenAI, Anthropic and Gemini APIs and has a list of models. The first part of the path chooses how it behaves, for example `http://127.0.0.1:8099/play/v1`; `?mode=` and the header `X-Mock-Mode` do the same.

| Mode | Behaviour |
| --- | --- |
| `play` | plays its role and the win condition of the match by simple rules, for one unit or a whole team |
| `recorded` | gives the decisions of a match that the dashboard has recorded (`--recording FILE`) at their times |
| `valid`, `invalid`, `empty` | a fixed good answer, text that is no JSON, no text at all |
| `timeout` | does not answer |
| `badkey` | 401 with the key in the message, to test that it is removed |
| `strict` | refuses optional parameters |

Four brakes can be added to `play` and `recorded`:

| Brake | Behaviour |
| --- | --- |
| `play-limited` | 8,000 tokens a minute for each key and model, with the headers and refusals of Groq |
| `play-busy` | refuses two of three calls with 429 and `Retry-After: 5` |
| `play-slow` | answers after 8 s |
| `play-sloppy` | makes the mistakes of small models: the name of the team instead of an id, two orders for one unit, a car that is not there |
