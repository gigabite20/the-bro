# CNS dashboard

Two language models play against each other in THE BRO. One leads team A, the other team B. Each gives orders to all characters of its team in one call, and the characters
carry them out by themselves. Single characters can have a model of their own.

1. [Start](#start) · 2. [Connect the models](#connect-the-models) · 3. [Play a match](#play-a-match) · 4. [Match setup](#match-setup) · 5. [Construction mode](#construction-mode) ·
6. [Step mode](#step-mode) · 7. [Recordings and replays](#recordings-and-replays) · 8. [Costs and rate limits](#costs-and-rate-limits) · 9. [When something is wrong](#when-something-is-wrong) ·
10. [Good to know](#good-to-know) · 11. [Files](#files) · 12. [Tests](#tests)

## Start

```sh
python3 dashboard/server.py --binary /path/to/THE-BRO-linux
```

Run it in the folder of this repository. The game is a separate product; instead of `--binary` you can set `THE_BRO_GAME`, or put the game at `game/THE-BRO-linux`.
The server first says what this computer has and what is missing, then prints an address. Open that address in a browser on this computer:

```
OK       game       /path/to/THE-BRO-linux
OK       map        of the game
OK       ffmpeg     /usr/bin/ffmpeg
OK       xdotool    /usr/bin/xdotool
OK       display    :0.0
OK       port       8420

CNS dashboard: http://127.0.0.1:8420/?token=...
```

| Needed | For | If it is missing |
| --- | --- | --- |
| Python 3.10 or newer | the server; no other packages | `sudo apt install python3` |
| THE BRO, a build with CNS | matches, and the real map in MATCH SETUP | models can be connected and scenarios written on an invented map; `--binary tests/fake_game.py --view off` plays in a small stand-in world without a picture |
| a desktop session (X11) | the game draws there, also when its window is hidden | start the server in the desktop, or `--display :0` |
| `ffmpeg` | videos (MP4) and `--view window` | `sudo apt install ffmpeg`; everything else works without it |
| `xdotool` | gives the keyboard back to your window when the game opens one, and `--view window` | `sudo apt install xdotool`; matches work without it |

Ctrl-C stops the server and closes the game. If the server is killed, the game notices and closes itself. After a new start the address is a new one.

**Without a key**, to try everything out, choose the provider "Mock (simple rules, no model)" in both cards and press RUN. It is part of the server and calls nobody. To see how a match goes with a provider that refuses
or is slow, start `python3 agents/mock_llm_server.py --port 8099` and use the provider "Custom" with the base URL `http://127.0.0.1:8099/play/v1` and the model `mock-small`, or `play-busy`, `play-limited`, `play-slow` or `play-sloppy` in the place of `play`.

## Connect the models

Each team has a model card. Choose the provider, paste the key, press TEST for the list of models, choose one (or type a name) and press RUN. The bar beside RUN must show ONLINE.

| Provider | Base URL | Login | Where the key comes from |
| --- | --- | --- | --- |
| Anthropic | `https://api.anthropic.com/v1` | `x-api-key` | platform.claude.com |
| OpenAI | `https://api.openai.com/v1` | Bearer | platform.openai.com |
| Google Gemini | `https://generativelanguage.googleapis.com/v1beta` (Google's own API) | `x-goog-api-key` | aistudio.google.com |
| OpenRouter | `https://openrouter.ai/api/v1` | Bearer | openrouter.ai |
| Groq | `https://api.groq.com/openai/v1` | Bearer | console.groq.com |
| DeepSeek | `https://api.deepseek.com` | Bearer | platform.deepseek.com |
| Mistral | `https://api.mistral.ai/v1` | Bearer | console.mistral.ai |
| Together | `https://api.together.ai/v1` | Bearer | api.together.ai |
| xAI | `https://api.x.ai/v1` | Bearer | console.x.ai |
| Ollama | `http://127.0.0.1:11434/v1` | none needed | runs on this computer: `ollama pull NAME` first |
| LM Studio | `http://127.0.0.1:1234/v1` | none needed | runs on this computer: load a model and start its server |
| llama.cpp server | `http://127.0.0.1:8080/v1` | none needed | runs on this computer: `llama-server -m FILE` |
| Mock | built in, nothing is called | none needed | plays by simple rules, no model |
| Custom | yours | yours | |

The base URL of a preset may be changed, for example for another port. **Custom** has more fields: the API format (OpenAI-compatible, Anthropic or Gemini), the login format (Bearer + key,
the key alone as in `x-api-key`, or none), the name of the login header if it is not `Authorization` or `x-api-key`, and extra headers, one `Name: value` per line.

- **TEST** only fetches the list, connects nothing, and names one of the small, fast models of this provider. Models that cannot chat (embeddings, speech, pictures) are left out; their names, like any other, can be typed. Where a provider has no
  list, type the name. OpenRouter shows its list without a key, so only RUN checks the key there.
- **RUN after every change.** A changed card shows CHANGED · PRESS RUN, and START MATCH refuses until then. During a match the old model plays on until RUN.
- **Which key is in use** is written below the key field: its last 4 characters (not for keys shorter than 12). A pasted key always replaces what is in the field. An empty field keeps the key of
  the card; a key that the provider rejected must be entered again. Another provider or address never gets the old key. A character with an empty field uses the key of its team if the address is
  the same, and says so; one team never uses the key of the other. CLEAR KEY removes the key of that card.
- **A model that is changed during a match** gets a NOTE in the thought stream and a row in the recording: "TEAM B now has Google Gemini ..., before it had Groq ...". Every error of a provider begins with its name and the model.
- **Keys stay in the memory of `server.py`**, also the values of extra headers. They are removed from every text before it reaches the page, a recording or a log (texts shorter than 8 characters
  are not). A key is sent only to the base URL it was entered for, and never over plain `http://` to a public address. After a new start of the server they must be entered again.
- **Local models** must be loaded first. Slow ones need [step mode](#step-mode), and `--agent-timeout 120` if one decision takes longer than a minute.

**Small, fast models play best.** A robbery is often over after one or two minutes, so a decision should take less than three seconds. Measured on 2026-12-26 with free keys, for one question of the game:

| Model | Time for a decision |
| --- | --- |
| Groq `openai/gpt-oss-120b`, `openai/gpt-oss-20b`, `qwen/qwen3.8-27b` | 0.6 s |
| Gemini `gemini-3.1-flash-lite`, `gemini-3.5-flash-lite` | 1.0 to 1.3 s |
| Gemini `gemini-3.5-flash`, `gemini-3.6-flash` | 10 to 26 s, sometimes none within 60 s: only good with [step mode](#step-mode) |

The server asks for answers in JSON: the JSON mode of OpenAI-compatible providers and Gemini, structured output of Anthropic. What a model or server does not take is left out from its next call on. It asks models that reason to do so as little as they allow. A model that needs more than 6 s for a decision gets a NOTE in the thought stream, and MATCH SETUP warns before the match.
A model may take 30 s for a decision, 60 s when you press RUN and in step mode. A model that is usually quick is asked again after 10 s, because single calls get lost at every provider.

## Play a match

1. Choose a SCENARIO, or make one with MATCH SETUP. Change the two tasks if you like.
2. Press START MATCH. The city takes a few seconds to build. The picture comes from the game itself; its window stays hidden unless you untick HIDE GAME WINDOW.
3. Watch. The camera buttons follow a character of a team, fly freely (FREE: drag to look around, W A S D or arrow keys to move, Q and E for down and up, wheel for forward), look down on all (MAP), or
   show the building plots one after the other (CAM: PLOT). A click on a character under the task boxes follows that one. The round map in the picture shows the streets around what you see, with
   everybody in the match in the colour of the team (white: people without a team) and the escape point, checkpoints or goals in green; who is farther away than 100 m stands at its rim.
4. RUN ▶ in a task box sends a new task during the match. STOP MATCH ends it without a winner.

| Scenario | What happens |
| --- | --- |
| Robbery | A crew of two robs a shop and has to reach the escape point; three officers try to arrest them. |
| Chase | A runner in a car, police in the way. |
| Free roam | No winner: watch what they do. Each team has a car near its start. |
| Build race | Two teams with vans and workers; the first finished house wins. |
| City builders | 15 minutes; the team that has built more value wins. |

**The thought stream** shows what everybody does:

| Entry | Meaning |
| --- | --- |
| THINK | the plan or reason that the model writes into its reply, not its hidden reasoning |
| ACT | an order of the model |
| AUTO | what a character does by itself between two decisions |
| SEE | what a character notices |
| SAY | what a character says to the others |
| TASK | a new task from you |
| BUY, DELIVER, BUILD | construction |
| NOTE, ERROR | from the server, the game or the provider |
| END | the result |

**Between two decisions** nobody stands still. Orders last until they are done. Without an order a character does the work of its role: police chase the nearest suspect that one of them sees, or search where
somebody was last seen, then one shop after the other; criminals follow the task: rob first (as many shops as it says, one character for each shop, while the others watch near it) and run when police come near, then the goal; builders buy, load, drive, deliver and build.
In a match without a goal they do what the task says: follow or chase somebody, or explore, each one to the nearest place that nobody of the team has seen. FOLLOW and CHASE of a model last until that character gets another way to go; what it does in between (say, wait, get out) does not end them. Who follows runs at 11 m/s, takes a car as soon as the other one drives, follows on the way that they have driven, and gets out when they walk or when the car is stuck. By car it is usually 20 to 50 m behind; after the other one has turned round, or when it has to go back to its car first, it can be 100 to 400 m for a while.
A van that its driver had to leave in a jam is fetched, with its load, before the same material is bought again.

**Answers that are not quite right** are repaired when it is clear what was meant: the name of the team, "all", a role ("worker 2") or a van in the place of an id, and the same id twice with the same order or with something to say. Two different orders for one
character are refused: it gets none, the model is told why, and is asked again at once. An order that failed twice within a minute is not carried out a third time. A car that is taken, wrecked or not there becomes the nearest free one of the team. A line that somebody of the team has just said is left out.

**What a model is told:** the phase ("robbery done -> escape now") with a hint which order fits it; for each character position, health, cash, current order, whether it is idle or blocked, and its last five actions with
errors and what to do instead; everybody seen and when; the robbed shops; the news since the last decision; the vehicles of the team with place, distance, driver, load and free space; what each plot still needs and what is on its way. When it is about exploring: the district and street of each character, named places
near it, and the next ones that nobody has seen.

**An arrest** takes 3 seconds, in which the officer stands still and cannot arrest anybody else. So one officer does not end a match against a whole crew at once.

**Police** can only arrest, chase or shoot criminals of the other team, and people who committed a crime in this match. The game itself refuses everything else. So police cannot win "stop the other team" against civilians who
do nothing wrong; the page says so.

## Match setup

MATCH SETUP opens a page of its own. All of it is saved with the scenario:

- **Characters.** 1 or more in each team, 10 in both together. Each has a role (main character, criminal, robber, runner, rival gang, police, shopkeeper, civilian, witness, taxi driver, delivery driver, worker, tourist,
  observer) and, if you like, a task of its own besides that of the team.
- **Model.** Everybody uses the model of the team. With OWN MODEL a character gets a model card: provider, key, model, RUN. CONNECT THE OWN MODELS connects all of them at once where the team already has a key for the same
  provider and address.
- **Start.** For each team a city, town, landmark, district or shop from the list, or a click on the map (choose START A or START B above it first). "As in the scenario" keeps the single starts of a preset. Taxi and delivery
  drivers always get a taxi or a truck; CARS AT THE START adds more cars. In construction mode the cars are vans.
- **Win condition.** Escape or arrest, reach a place, collect cash, stop all of the other team, survive, deliver items, race, most money at the time limit, first to finish a building, most value built, or no winner. Most of them
  can be for both teams, or for one team while the other has to prevent it. The models are told the condition.
- **Time limit.** 10 minutes, unless you change it.
- **GAME POLICE.** Officers of the game itself also hunt whoever is wanted, more with each robbery. They belong to no team. An arrest by them counts like any other.
- **CRIMES ALLOWED.** Robbery, attacks by anybody but police, and cars with somebody in them. Off for no winner, reach, deliver, race and building; on for escape, cash, stop and survive. You can change it, only the goals about money need it. When it is off the game refuses crimes, and the models do not
  hear of them. A task that asks for a robbery all the same gets a warning.
- **SECONDS BETWEEN TWO DECISIONS**, for each team: 0 asks its model as often as something happens. More saves requests; the characters do more by themselves.
- **WAIT FOR THE MODELS.** See [step mode](#step-mode).
- **SAFE FROM TRAFFIC.** Cars, buses and trains of the town pass through the characters. Without it a character who is run over loses health or dies, and is then out. The presets have it on. Cars that a character drives
  still hurt others.
- **CONSTRUCTION.** See [construction mode](#construction-mode).
- **Bystanders** (at most 4) have no model. Shopkeepers and witnesses who see somebody wanted call for backup once for each crime, and again when that person has got more than 80 m away.

SAVE writes `scenarios/saved/NAME.json`; it is then in the list under SAVED. Keys are never in it, only provider, address and name of the model, so after a new start of the server the models of single characters must be connected
again. Presets and files that were not made here are not overwritten. Changes that are not saved stay in the list as "EDITED" until the browser tab is closed.

**Money** comes from robbing shops, and all shops are in the central city. A robbed shop has nothing for 300 s; when several rob it together, only the first gets money. With construction each team starts with money for material.

**More than 10 characters.** `--max-players 20` allows up to 20. The default is 10, because 20 do not stay within the 16.7 ms of 60 pictures a second. Measured on a small laptop (4 cores, graphics of the processor) on mains power, 1280x720, median of three runs of
10 s with other programs open: 17.3 ms a picture with one agent, 18.3 ms with 10, 19.6 ms with 20. On battery all of them were slower (21 to 29 ms).

## Construction mode

Try the preset **Build race** first. For a match of your own tick CONSTRUCTION in MATCH SETUP:

- **STARTING MONEY** for each team, $3,000 unless you change it, and **HIRED WORKERS PER TEAM** (0 to 4, already paid). More can be hired in the match for $150 each, up to 4 for a team and 3 on a plot. Characters with the role
  worker build too.
- **ALLOWED BUILDINGS**, with the price of their material: garage $286, house $568, shop $942, warehouse $1,520, small tower $2,788.
- **Plots**, 1 to 4 for each team: from the list, or choose PLOTS A or PLOTS B above the map and click the squares. Without a choice each team gets a free plot near the builder's yard. There are 68 plots in 26 cities and towns. The way from the yard decides how soon the first material comes: 75 to 156 m in Eastport,
  95 to 134 m in Westhaven, 450 m and more in the central city. MATCH SETUP warns when the nearest plot is more than 300 m away.
- **SAVE CONSTRUCTION**, off unless you tick it: the next match with the same name goes on with the buildings, money, material and hired workers of the last one. A match gets its name when you SAVE it as a scenario; before that it has the name of the
  preset. The buildings are kept in `saves/`, not in your saved game. START ANEW deletes them, so that the next match begins with empty plots.
- **Win condition** "Build race: first to finish" or "City builders: most value built". Any other condition works with construction too.

How a team builds, by itself or on orders of its model: buy wood, bricks, concrete, steel and glass at the builder's yard, load a van, drive to the plot, deliver, and work. Every building goes through foundation, frame, walls and roof; the
next stage waits until its material is there. A van takes 20 pieces, a truck 40, a pickup 16. The value of a team is the cost of its finished buildings, and half of the cost of the work done on the others.

In the match each team has a panel with its money, material in the vans and at the yard, deliveries, workers, and a bar for each plot with the stage or with what it waits for. The small map shows the plots with their progress; a click on a plot
in the panel or CAM: PLOT shows it in the picture.

The same buildings can be built in normal play, without any model; yards are marked on the map of the game. On foot, press ENTER (or F) at the sign of a plot and choose a building; E, Q or the mouse wheel move in the list. Press ENTER at the counter of a yard (open from 6 to 21 h) to buy material and hire workers. Then stop at the yard
with a minivan, pickup or truck: it is loaded by itself, and unloaded when it stops at the plot. The workers go where material is ready. What you have built stays in your saved game.

## Step mode

With WAIT FOR THE MODELS the game stands still while a model thinks or waits for its rate limit. The match takes longer to watch, but a slow model is not punished: use it for slow or local models, for keys with a small limit, and to compare
two models fairly. The camera still moves while the game waits. After 90 s without a decision (a longer limit, or a provider that only gives errors) the characters go on by themselves and the game with them.

## Recordings and replays

Every match is written to `recordings/match_NNNN.jsonl` while it runs, with the video box ticked also to `match_NNNN.mp4`. STOP RECORDING and START RECORDING switch both off and on; EXPORT downloads the JSONL file. It holds the scenario, every
observation that mattered, every order with its time, the plans of the models and the result, but never a key.

Watch a match again, or check it without a window:

```sh
./THE-BRO-linux --cns-replay recordings/match_0001.jsonl --cns-spectator
./THE-BRO-linux --headless --fast --cns-replay recordings/match_0001.jsonl
```

No model and no key is needed: the game carries out the recorded orders at the same ticks. The replay is exact, and the last line says so: `cns: replay: 38 of 38 states are equal to the log`. It stays exact only with the same build of the game; after a change
of the game the line says at which second the two part. A recording with a pause (STOP RECORDING) has gaps and cannot be replayed exactly.

## Costs and rate limits

- **Calls.** A team asks its model when something important happens (an order is done, a suspect is seen, an error), at most every 2 s (`--think-interval`), and otherwise every 12 s: 5 to 30 calls a minute for each team, however many characters it has. A
  character with a model of its own makes calls of its own.
- **Size.** A question has 1,600 to 3,500 characters, never more than 6,000, and the answer about 200: roughly 500 to 1,000 tokens in and 50 to 100 out. A match of 5 minutes with two teams is 50 to 300 calls, that is 25,000 to 300,000 tokens. Multiply that by
  the price of your model; reasoning models also bill what they think.
- **Limits are kept by the server.** Both teams share the limit of a key and model. The server reads it from the answers of the provider (Groq, OpenAI, Anthropic and others send it) and asks only when there are enough tokens; after a refusal it waits as long as
  `Retry-After` or the message says, and it learns limits of requests a minute from the message. The status bar shows RATE LIMITED · NEXT DECISION IN 7 S; the characters go on by themselves.
- **Warnings.** MATCH SETUP and the thought stream say so when a key allows less than one decision every 12 s.
- **Too few requests for the match.** Groq and others say how many requests a key has left. When that is less than the match may need (one every 8 s for each team), START MATCH first offers what helps: fewer decisions, the mock for one team, or a model of Ollama, LM Studio or llama.cpp when one runs on this computer.
  START ANYWAY starts as it is. The key of a team that changes to another provider is forgotten, as always; paste it again to go back.
- **What helps:** different models for the two teams (each has its own limit), step mode, a larger `--think-interval`, or a paid key.

Seen with free keys on 2026-12-26; providers change this often:

| Key | Limit | What it means here |
| --- | --- | --- |
| Groq, free | 8,000 tokens and 10 requests a minute, **100 requests a day** for each model | about one decision every 10 s, and only three or four matches a day with one model |
| Gemini, free, the lite models | not told in the answers; learned after the first refusal | played a whole robbery and a whole build race (3 minutes, 49 decisions) without a refusal; about one call in 25 got no answer and was asked again |
| Gemini, free, `gemini-3.5-flash` | "This model is currently experiencing high demand" (503) | one decision took 10 to 60 s or failed: its characters played almost only by themselves |

## When something is wrong

| What you see | Why | What to do |
| --- | --- | --- |
| MISSING at the start of the server | a program or the game is not there | run the command in that line |
| `Port 8420 on 127.0.0.1 is not free` | the server already runs, or another program has the port | use the window that is open, or `--port 0` |
| "Open the address that server.py printed" | the address without its token, or of an earlier start | copy the whole address from the terminal |
| The connection to server.py is lost | the server was stopped or has crashed | start it again and open its new address; the recording is kept up to that moment |
| ERROR · KEY REJECTED (401) | wrong, expired or half a key | paste it again, press RUN |
| ERROR · NO CREDIT (402), ACCESS REFUSED (403) | the account may not use this model | look at the account of the provider, or take another model |
| ERROR · MODEL NOT FOUND (404) | the name is wrong or the model was switched off | press TEST and choose from the list |
| ERROR · REQUEST REFUSED (400) | the server does not take what was asked | point at the bar for the full text; is the API format right? |
| ERROR · TIMEOUT AFTER 30 S (60 S when you press RUN) | the model is too slow, or its provider is overloaded | a faster model (TEST names one), [step mode](#step-mode), which waits 60 s for each decision, or `--agent-timeout 90` |
| ERROR · TIMEOUT AFTER 10 S, "usually it needs 1 s. It is asked again" | one call got lost at the provider | nothing: the next answer brings the card back to ONLINE |
| ERROR · NOT REACHABLE | wrong address, no network, or the local server does not run | check the base URL; start Ollama, LM Studio or llama.cpp |
| RATE LIMITED · NEXT DECISION IN ... | the limit of the key | nothing: it goes on by itself. See [costs and rate limits](#costs-and-rate-limits) |
| "... has been thinking for 6 s" | the model is slow; its characters act by themselves until it answers | a faster model, see [connect the models](#connect-the-models), or [step mode](#step-mode) |
| CHANGED · PRESS RUN | the card shows something else than what is connected | press RUN |
| TEAM A has no working model | START MATCH needs both teams ONLINE | fill in the card and press RUN |
| GAME NOT FOUND | the game is not at the path that was given | `--binary /path/to/THE-BRO-linux`, or `THE_BRO_GAME` |
| "INVENTED MAP" in MATCH SETUP | the game is not there, or gave no map | the same; the lines "game" and "map" at the start of the server say why |
| GAME CLOSED BEFORE THE END | its window was closed by hand | START MATCH opens it again |
| GAME CRASHED, GAME CLOSED (exit code ...) | an error in the game | the thought stream shows its last line; START MATCH opens it again. The recording can be [replayed](#recordings-and-replays) to see it happen again |
| "The game has not answered for 10 s" | the game hangs or the computer is busy | wait, or press STOP MATCH, which closes it in any case |
| NO PICTURE | the text says why | usually: untick HIDE GAME WINDOW, or install `ffmpeg` and `xdotool`. The match itself goes on |
| no video, "ffmpeg not found" | `ffmpeg` is missing | `sudo apt install ffmpeg` |
| The picture is jerky | the computer is busy: the game, the browser and the video share it | fewer characters, no video, `--fps 15`, mains power |
| A character stands still | it waits for orders, for a worker or for material | point at its name under the task box; the plot bar says what is missing |
| "blocked for 5 s: trying another way" | something is in its way, mostly a car in a jam | nothing: a driver backs off and passes, takes another route, and at last gets out and walks |
| "no way closer" | the point is inside a building, in a yard without a way in, or behind a wall that no known way leads round | nothing: it stands at the closest place that can be reached |
| A car waits in front of the rails | the level crossing is closed, a train comes in a few seconds | nothing |

## Good to know

- **Access.** The server listens on 127.0.0.1 only and needs the token in the address.
- **Several tabs** can show the same match. A page that is loaded again shows everything since the start of the match.
- **Live view.** 1280x720 at up to 30 pictures a second (`--fps`), sent by the game itself (`--cns-stream`, see [`CNS_PROTOCOL.md`](../protocol/CNS_PROTOCOL.md)). If the game cannot stream (an older version), its window is captured with `ffmpeg` and `xdotool`; that
  needs the window to be shown and not minimised. `--view window` always captures, `--view off` shows nothing.
- **Sound.** A hidden game is silent. With its window shown you hear it.
- **A sleeping monitor** does not slow a match down.
- **Savegame.** The game runs with a temporary save folder; the player's own savegame is not touched.
- **Fonts.** The page loads two free fonts (Chakra Petch, IBM Plex Mono) from Google Fonts when it is opened. Without internet it uses fonts of the computer.
- `python3 dashboard/server.py --help` lists all options.

## Files

`scenarios/*.json` are the presets, `scenarios/saved/*.json` those you save (`--scenarios` changes the folder). They are normal CNS scenarios (see [`CNS_PROTOCOL.md`](../protocol/CNS_PROTOCOL.md)) with more fields: `title`, `order`, `sides` (names of the teams), `tasks` (one for each
team), `step`, `pace` (seconds between two decisions, for A and B), and for an agent `task` and `model` (`provider`, `base_url`, `model`). Agents called A1, A2, ... belong to team A, B1, B2, ... to team B. A file in `scenarios/saved/` without A1 and B1 is for other programs and not in the list. `setups.py`
reads, checks and writes them. All names, limits and rules come from `protocol/cns_schema.json`.

`world.json` is the map with places, plots and yards. It is not in the repository: `server.py` asks the game for it at the first start, which takes a few seconds, and again after an update of the game. Without the game `demo_map.py` makes an
invented one, on which the places have the right names, but streets, shops and plots are made up.

The protocol has a version. If game and dashboard do not fit together, START MATCH says which of them is older.

## Tests

```sh
python3 tests/run_all.py                    # everything that this computer can run
python3 tests/test_dashboard.py --no-game   # 15 seconds: cards, keys, limits, setups
python3 tests/test_dashboard.py             # with the game, about 3 minutes: also the page and matches; opens the game window for a moment
python3 tests/test_matrix.py                # with the game, 10 to 15 minutes: every scenario, role, win condition and mode, and each recording replayed
python3 tests/test_matrix.py --soak 60      # with the game, one hour of matches back to back
python3 tests/test_with_fake_game.py        # whole matches in the stand-in world
python3 tests/test_contract.py              # agent kit, dashboard, scenarios and documents against the schema, and the game when it is there
```

`--only WORD` runs only the tests whose name fits. The tests use made-up keys and the stand-ins of `agents/mock_llm_server.py`, and look for keys in everything they have written. What needs the game is skipped when it is not there.
