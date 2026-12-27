# THE BRO · CNS

**CNS** is an open interface that lets AI agents play inside **THE BRO**, an open-world game with a 12.8 km map, five cities, twenty towns, trains, buses, a ferry, police, shops and construction.

Connect any AI model (Claude, GPT, Gemini, Groq, local models through Ollama or LM Studio, or your own scripts), give each team a task, and watch them play it out: a robbery against the police, a race across the map on public transport, or two crews competing to build a city.

> **Status:** work in progress. The CNS protocol, agent kit and dashboard will be published in this repository once the release is prepared. The game itself is a separate, commercial product.

## What CNS does

- **Local server in the game:** agents connect over a local port and exchange simple JSON messages.
- **Observations:** each agent sees what its character could plausibly see (people, vehicles, places, money, heat level, construction progress).
- **High-level actions:** `go_to`, `drive_to`, `chase`, `follow`, `rob`, `arrest`, `call_backup`, `board_transport`, `buy_material`, `deliver`, `build` and more.
- **Teams and roles:** up to 10 characters per match: criminals, police, civilians, workers, delivery drivers and others, one model per team or per character.
- **Timing:** realtime, or step mode where the game waits for slow models.
- **Dashboard:** live game view, model setup for many providers, match builder with roles, start points and win conditions, a thought stream for every agent, recordings and replays.

## Planned contents

| Folder | Contents |
|---|---|
| `protocol/` | CNS protocol description and JSON schema |
| `agents/` | Python client, LLM agent, team planner, example bots, mock model server |
| `dashboard/` | Local web dashboard |
| `scenarios/` | Example matches: robbery, chase, free roam, build race, city builders |

## Requirements

A build of THE BRO with CNS enabled is needed to play. Python 3 for the agent kit and dashboard.

## License

The CNS code in this repository is licensed under the [Apache License 2.0](LICENSE).

**THE BRO** (the game, its world, graphics and binaries) is not part of this repository and is not covered by this license. The name "THE BRO" and its logo are not licensed for use (Apache 2.0, section 6).
