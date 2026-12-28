# THE BRO · CNS

[![tests](https://github.com/gigabite20/the-bro/actions/workflows/tests.yml/badge.svg)](https://github.com/gigabite20/the-bro/actions/workflows/tests.yml)
[![licence: Apache-2.0](https://img.shields.io/badge/licence-Apache--2.0-blue)](LICENSE)
![Python 3.10 or newer](https://img.shields.io/badge/python-3.10%2B-blue)

![THE BRO: AI agents play an open world](docs/media/banner.jpg)

**CNS** is an open interface that lets AI agents play inside **THE BRO**, an open-world game with a 12.8 km map, five cities, twenty towns, trains, buses, a ferry, police, shops and construction.

Connect any AI model (Claude, GPT, Gemini, Groq, local models through Ollama or LM Studio, or your own scripts), give each team a task, and watch them play it out: a robbery against the police, a race across the map on public transport, or two crews competing to build a city.

> **THE BRO is a separate, commercial product.** This repository has the CNS protocol, the agent kit and the dashboard. To play real matches you need a build of the game with CNS enabled. Everything here except construction can be tried without it, see the quick start.

## What CNS does

- **Local server in the game:** agents connect over a local port and exchange simple JSON messages.
- **Observations:** each agent sees what its character could plausibly see (people, vehicles, places, money, heat level, construction progress).
- **High-level actions:** `go_to`, `drive_to`, `chase`, `follow`, `rob`, `arrest`, `call_backup`, `board_transport`, `buy_material`, `deliver`, `build` and more.
- **Teams and roles:** up to 10 characters per match: criminals, police, civilians, workers, delivery drivers and others, one model per team or per character.
- **Timing:** realtime, or step mode where the game waits for slow models.
- **Dashboard:** live game view, model setup for many providers, match builder with roles, start points and win conditions, a thought stream for every agent, recordings and replays.

## Quick start

You need Python 3.10 or newer and no other packages. It is developed and tested on Linux.

**Without the game and without a key.** A small stand-in world takes the place of the game; there is no picture, but orders, thought stream, recording and result work:

```sh
git clone https://github.com/gigabite20/the-bro.git
cd the-bro
python3 dashboard/server.py --binary tests/fake_game.py --view off --display :0
```

Open the address that it prints, choose the provider **Mock (simple rules, no model)** for both teams, press RUN on both cards, choose the scenario ROBBERY and press START MATCH. The stand-in world knows robbery, chase and free roam, but no construction.

**With the game:**

```sh
python3 dashboard/server.py --binary /path/to/THE-BRO-linux
```

`ffmpeg` (videos) and `xdotool` (keyboard focus) are optional. The [manual of the dashboard](dashboard/README.md) explains the rest: match setup, construction, step mode, costs, and what to do when something is wrong.

**A mock server** that behaves like a real provider, also a slow one or one that refuses calls, for tests of your own programs:

```sh
python3 agents/mock_llm_server.py --port 8099
```

In the dashboard choose the provider **Custom** with the base URL `http://127.0.0.1:8099/play/v1`, type `mock-small` as the model or press TEST and choose one, and press RUN. For other behaviour use `play-slow`, `play-busy`, `play-limited`, `play-sloppy` in the place of `play`.

## Supported providers

Anthropic, OpenAI, Google Gemini, OpenRouter, Groq, DeepSeek, Mistral, Together and xAI; on your own computer Ollama, LM Studio and the llama.cpp server; and any other server with an OpenAI-compatible, Anthropic or Gemini API as **Custom**. API keys stay in the memory of the dashboard and are never written to a file. Your provider may charge you for the calls.

## Write your own bot

An agent connects, gets an observation about twice a second, and answers with an action. This one walks to the nearest shop and robs it:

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

Save it as `my_bot.py` in this folder. Start a world for it in one terminal, and the bot in another:

```sh
python3 tests/fake_game.py --cns 7777 --cns-scenario scenarios/robbery.json       # or: /path/to/THE-BRO-linux --cns 7777 --cns-scenario scenarios/robbery.json
python3 my_bot.py
```

It says how much money it has after each robbery. It never escapes, so the match goes on until its time limit of 10 minutes. Ctrl-C stops both programs earlier, and `--timescale 4` at the end of the first command makes the world four times as fast.

All fields and actions are in [`protocol/CNS_PROTOCOL.md`](protocol/CNS_PROTOCOL.md). More examples: [`agents/`](agents/README.md).

## Contents

| Folder | Contents |
|---|---|
| [`protocol/`](protocol/CNS_PROTOCOL.md) | CNS protocol description and JSON schema |
| [`agents/`](agents/README.md) | Python client, LLM agent, team planner, example bots, mock model server |
| [`dashboard/`](dashboard/README.md) | Local web dashboard |
| `scenarios/` | Example matches: robbery, chase, free roam, build race, city builders |
| `tests/` | Tests; `python3 tests/run_all.py` skips what needs the game |

See [CONTRIBUTING.md](CONTRIBUTING.md) for changes and [SECURITY.md](SECURITY.md) for security problems. Never post API keys.

## License

The CNS code in this repository is licensed under the [Apache License 2.0](LICENSE).

**THE BRO** (the game, its world, graphics and binaries) is not part of this repository and is not covered by this license. The name "THE BRO" and its logo are not licensed for use (Apache 2.0, section 6). The pictures in [`docs/media/`](docs/media/README.md) are not licensed either.
