# CNS Protocol

The CNS (central nervous system) server lets external programs control agents in THE BRO.
It is a plain TCP server on `127.0.0.1`, using newline-delimited JSON. It is off by default.

THE BRO is a separate product and not part of this repository. This document says how to talk to it.

The tables in this document are made from `protocol/cns_schema.json` by `python3 protocol/update_tables.py`. The agent kit and the dashboard read
the same file, and the game is built with it. `python3 tests/test_contract.py` fails when the file, this document, the kit and the scenarios do not
fit together.

## Version

<!-- schema:version -->
`cns_version` is **4**.
<!-- /schema -->

The game says its version in the answer to every handshake and in the `server_start` event of the log. A client may send its own version in the
handshake; when it is another one the game answers `wrong cns version` and closes the connection. The agent kit and the dashboard refuse a game
with another version, or with none, and say which side is older. The number goes up when an old client could misunderstand the game.

**Version 4 (2026-12-27).** Clients that say version 3 or older are refused. What is new since version 3:

- `waits_for` of a plot has other texts: `materials missing`, `money missing`, `workers missing`, `workers arriving (ETA Ns)`, `plot blocked`. It was `materials`, `worker` or empty.
- `ended` is never cut off any more: `the building is finished`.
- `drive_to` ends with `arrived` only when the vehicle stands, so `load` and `deliver` may follow at once.
- `deliver` works in the delivery zone and up to 20 m from the edge of the plot, also on foot beside the plot with the van that the team has parked there.
- A vehicle on a plot stops the work there; without a driver it is towed to the street. Hired workers appear near the plot.
- The scenario field `construction.save`, and the event `construction_restored`.

## Start options

- `--cns <port>`: enable the server on `127.0.0.1:<port>`.
- `--cns-token <token>`: require this token in the handshake.
- `--cns-hz <n>`: observation rate in game seconds, default 2, range 1..60.
- `--cns-mode realtime|step`: see "Timing modes".
- `--cns-step-timeout <seconds>`: wall-clock timeout for one step, default 2.0.
- `--cns-scenario <file>` (alias `--scenario`): load a scenario (see "Scenarios").
- `--cns-log <file>`: write the log as JSON lines (see "Log").
- `--cns-places <file>`: write the named places, roads, plots, yards and ground of the world as JSON and exit (see "Places").
- `--cns-replay <log>`: replay the actions of a log (see "Replay").
- `--cns-spectator` (alias `--spectator`): move the camera to the first active agent and draw the CNS panel.
- `--cns-stream`: let a client receive the picture as JPEG frames (see "Picture stream").
- `--hidden`: open no visible window and play no sound. The game draws and runs as usual, so with `--cns-stream` the picture is only in the stream.
- `--cns-owner <pid>`: end the game when the process with this number is gone, so that a dashboard that is killed leaves no game behind.
- `--timescale <factor>`: simulation speed multiplier, 0.05..20, default 1.
- `--headless`: run without a visible window (uses the offscreen render path).

## Handshake

The client sends one line:

```json
{"hello":"cns","agent_id":"c1","token":"secret","cns_version":4}
```

`token` is needed only when the server started with `--cns-token`. In a scenario `agent_id` must be one of its agents. The server replies:

```json
{"ok":true,"agent":"c1","role":"criminal","team":"criminals","cns_version":4}
```

`cns_version` is the version the client was written for. The game refuses another one with `{"ok":false,"error":"wrong cns version","cns_version":4}`.
A client that names none is let in and should compare the version in the answer; the agent kit and the dashboard do both.

A bad handshake returns `{"ok":false,"error":"..."}` and closes the connection. An agent whose connection is lost keeps its last order; the
client can connect again with the same id and goes on.

## Observations

The server sends one observation per connected agent, as one line `{"obs":{...}}`:

<!-- schema:observation -->
| Field | Meaning |
| --- | --- |
| `id` | own id |
| `team` | 0 or 1 for the teams that play, more for bystanders |
| `team_name` | team name |
| `role` | role |
| `pos` | [x, y, z] |
| `health` | 0 to 100 |
| `weapon` | number, see weapons |
| `ammo` | rounds in the gun |
| `action` | the last accepted action, or `arrested`, `escaped` or `dead` |
| `robbing` | robbing |
| `rob_progress` | 0 to 1 |
| `arrested` | arrested |
| `escaped` | escaped |
| `dead` | dead |
| `wanted` | committed a crime in this match |
| `cash` | $ of this agent |
| `heat` | wanted level 0 to 5 |
| `tick` | simulation steps, 60 a second |
| `time` | s |
| `target` | [x, z] of the way |
| `has_target` | is on a way |
| `escape` | [x, z] of the escape point, [0, 0] without one |
| `step` | step mode |
| `shop` | [x, z] of the nearest shop with money |
| `shop_dist` | m, -1 without a shop |
| `in_vehicle` | in vehicle |
| `vehicle` | id of the car it sits in, -1 on foot |
| `vehicle_speed` | m/s |
| `vehicle_damage` | 0 to 1000 |
| `intent` | what it is doing, see intents; none: waits for orders |
| `intent_target` | id |
| `ended` | why the last order is over, empty while it goes on |
| `blocked` | s without getting ahead, 0 below 2 s |
| `hiding` | hiding |
| `riding` | in a train, bus or ferry |
| `area` | city, district or town where it is |
| `street` | what it is on or beside, see streets; empty away from a road. The streets of this world have no names |
| `places` | the nearest named places within 300 m, at most 8 and 3 of a kind |
| `match` | what the match is about, see below |
| `others` | other agents in sight, at most 24 |
| `vehicles` | the nearest cars in sight and those of its own team wherever they are, at most 8 |
| `says` | what others near said in the last 6 s |
| `backups` | calls of the last 15 s within 400 m |
| `nearby_stops` | public transport |
| `next_departures` | public transport |
| `locations` | stations and landmarks in sight |
| `construction` | only in a match with construction, see below |
<!-- /schema -->

In realtime mode the observations of the agents are spread over the interval, so each agent gets its own at a slightly different time.

**`match`** tells what the match is about. Fields that the win condition does not need are missing.

<!-- schema:observation_match -->
| Field | Meaning |
| --- | --- |
| `win` | type of the win condition |
| `can_win` | whether the own team can win that way |
| `crimes` | false: rob, attack and the like are refused |
| `scores` | [team 0, team 1] |
| `needed` | the score that wins |
| `passed` | race: checkpoints passed |
| `carrying` | deliver: has an item |
| `goal` | [x, z] to go to next |
| `goal_dist` | m |
| `time_left` | s |
<!-- /schema -->

**`others`** lists the other agents of the scenario, at most 24. States: `idle`, `active`, `arrested`, `escaped`, `dead`.

<!-- schema:observation_others -->
| Field | Meaning |
| --- | --- |
| `id` | id |
| `team` | team |
| `role` | role |
| `wanted` | wanted |
| `pos` | [x, z] |
| `state` | see states |
| `vehicle` | id or -1 |
<!-- /schema -->

**`vehicles`** lists the vehicles within 100 m.

<!-- schema:observation_vehicles -->
| Field | Meaning |
| --- | --- |
| `id` | for enter_vehicle |
| `model` | name |
| `pos` | [x, z] |
| `speed` | m/s |
| `damage` | 0 to 1000 |
| `occupancy` | people in it |
| `seats` | seats |
| `driver` | id of an agent or empty |
| `name` | its id in the scenario or empty |
| `cargo_room` | pieces a cargo van can take, 0 for other cars |
| `cargo` | material in it, by name |
<!-- /schema -->

**`says`** lists what agents nearby have said.

<!-- schema:observation_says -->
| Field | Meaning |
| --- | --- |
| `id` | id |
| `text` | text |
| `t` | s |
<!-- /schema -->

**`backups`** lists calls for help within 400 m.

<!-- schema:observation_backups -->
| Field | Meaning |
| --- | --- |
| `from` | from |
| `target` | id or empty |
| `pos` | [x, z] |
| `t` | s |
<!-- /schema -->

**`places`** says in names what is around: districts, landmarks, shops, stations, stops and building plots, whether they are in sight or not. With `area` and
`street` an agent can tell where it is ("Marina Esplanade, crossing, 40 m from SHOP 4") instead of giving coordinates.

<!-- schema:observation_places -->
| Field | Meaning |
| --- | --- |
| `name` | name |
| `kind` | district, landmark, shop, station, stop or plot |
| `pos` | [x, z] |
| `dist` | m |
<!-- /schema -->

`street` is one of <!-- schema:streets -->
`crossing`, `north-south street`, `east-west street`, `slanting street`
<!-- /schema -->

**`locations`** lists stops and landmarks in sight, with the ids of the game.

<!-- schema:observation_locations -->
| Field | Meaning |
| --- | --- |
| `id` | id |
| `kind` | kind |
| `pos` | [x, z] |
| `dist` | m |
| `region` | region |
<!-- /schema -->

**`construction`** is only there in a match with construction. It belongs to the agent's team.

<!-- schema:observation_construction -->
| Field | Meaning |
| --- | --- |
| `money` | $ of the team |
| `yard_pos` | [x, z] of the nearest builder's yard |
| `yard_dist` | m |
| `yard_open` | yard open |
| `stock` | pieces that are paid and wait at the yard, by material |
| `cargo` | pieces in the van the agent drives, by material |
| `cargo_room` | pieces that still fit in it, 0 without a cargo van |
| `workers` | hired workers of the team |
| `blueprints` | allowed ones |
| `plots` | all plots of the match |
<!-- /schema -->

**`plots`** of `construction` lists the plots of the team, or the nearest ones when the match names none.

<!-- schema:observation_plots -->
| Field | Meaning |
| --- | --- |
| `id` | id |
| `team` | 0, 1 or -1 for free |
| `pos` | [x, z] of the delivery zone, where the van stops |
| `dist` | m |
| `blueprint` | name or empty |
| `stage` | 0 to 4 |
| `stage_name` | stage name |
| `finished` | finished |
| `progress` | 0 to 1 of the whole building |
| `site` | pieces on site |
| `needs` | pieces that must still come, by material |
| `workers` | at work or on their way |
| `waits_for` | why the building does not get ahead, see below; empty while it is built, when it is finished and before it is started |
<!-- /schema -->

**`waits_for`** of a plot says why its building does not get ahead. It is empty only while the building is built, when it is finished, and before one is
started. With `money missing` earn some or deliver what the team has; a finished stage needs the material of the next one.

<!-- schema:waits -->
- `materials missing`: The next stage needs more pieces on site, see needs: load and deliver them
- `money missing`: The same, and the team cannot pay for the pieces that it does not have yet
- `workers missing`: The material is there, but nobody works here or is on the way: hire_worker or assign_worker
- `workers arriving (ETA Ns)`: N: whole seconds until the first one begins
- `plot blocked`: A vehicle stands where the house is to be. Drive it away; without a driver it is towed away after 15 s
<!-- /schema -->

**`ended`** says why the last order is over. It is empty while an order goes on and after a new one; `intent` is then `none`, the agent waits for orders.

<!-- schema:ended -->
- `arrived`: on foot: it is there; at the wheel: it is there and the vehicle stands still
- `no way closer`: the point is inside a house or behind a wall
- `arrested the target`
- `target is out`: arrested, dead or gone
- `the vehicle is gone`
- `the vehicle is taken`
- `timeout`: step mode: no reply in time
- `arrested`: this agent was arrested
- `the building is finished`
- `the work is over`: the plot has no more work for this agent
<!-- /schema -->

**`intent`** is one of:

<!-- schema:intents -->
`none`, `go`, `drive`, `chase`, `follow`, `flee`, `hide`, `aim`, `enter`, `work`
<!-- /schema -->

**`blocked`** is the number of seconds in which an agent on its way has not got ahead, 0 below 2 s. This is rare: on foot the way leads round walls,
fences and poles, out of yards and alleys too, and a chase follows the target and not the place where it was. When something holds an agent up
all the same, the game frees it by itself: another path, some steps to one side and to the other; a driver backs off and passes what stands in the
way, takes another route, and at last gets out and walks on.

Drivers pass lamps and trees that stand on a lane, go round streets with a wall across, and wait at a closed level crossing; that wait does not count
as blocked. Who only goes to and fro in one place is on no way to anywhere: a driver who does not leave a circle of 20 m for 35 s gets out and walks on, and
a `go_to` on foot ends with `no way closer` after 20 s within 8 m.

Who follows by car (`follow`) drives the way that the other car has driven, at its speed and faster while it is far behind, and keeps about 25 m between
them. When the other one gets out it drives to that place; getting out and walking on is up to the client (`exit_vehicle`).

A `go_to` into a building, or into a yard without a way in, ends with `no way closer` at the closest place that can be reached.

## Actions

An agent sends one JSON object per line. The server replies `{"ok":true,"action":"..."}` or `{"ok":false,"error":"..."}`, and changes nothing
when it refuses. Every line gets an answer, except `continue`.

<!-- schema:actions -->
| Action | What it does | Parameters | Roles |
| --- | --- | --- | --- |
| `go_to` | walk along the footpaths to a point, or drive there when at the wheel. Ends when it has arrived | `x`: needed, -6400 to 6400 m<br>`z`: needed, -6400 to 6400 m<br>`speed`: optional, 1 to 35 m/s, beyond that the limit counts, on foot at most 12, usual 4.5 | all |
| `wait` | stand still; ends a robbery, a way and work on a plot | none | all |
| `stop` | the same as wait | none | all |
| `continue` | nothing new, go on. No answer, not logged. For step mode, which needs a reply from every agent | none | all |
| `escape` | go to the escape point of the scenario; criminals leave the game there | none | all |
| `rob` | rob the shop within 10 m, on foot; takes 4 s. A shop pays once in 300 s, also when several rob it together | none | all |
| `arrest` | arrest somebody within 4 m (7 m when one of the two is in a car); from farther away go there first. It keeps the officer busy for 3 s: no step and no other arrest | `target`: id of an agent, needed | `police` |
| `fire` | fire the gun at a target, a point or the nearest enemy | `target`: id of an agent, optional<br>`x`: optional, -6400 to 6400 m<br>`z`: optional, -6400 to 6400 m | all |
| `attack` | like fire, with whatever weapon is in hand; fists, knife and bat reach only close targets | `target`: id of an agent, optional<br>`x`: optional, -6400 to 6400 m<br>`z`: optional, -6400 to 6400 m | all |
| `equip` | take a weapon in hand | `weapon`: weapon, needed, a name or its number | all |
| `enter_vehicle` | take the wheel of a car within 60 m, walking there first. Ends when it sits in the car | `id`: optional, 0 to 95, from vehicles; without it the nearest car within 12 m<br>`speed`: optional, 1 to 12 m/s, beyond that the limit counts | all |
| `exit_vehicle` | leave the car | none | all |
| `drive_to` | drive to a point, a named place or an agent; where the road ends, get out and walk the rest. Ends when it has arrived and the vehicle stands still | `x`: optional, -6400 to 6400 m<br>`z`: optional, -6400 to 6400 m<br>`location`: name of a region, optional<br>`target`: id of an agent, optional<br>`speed`: optional, 3 to 35 m/s, beyond that the limit counts, usual 20 | all |
| `chase` | go after somebody, on foot or in a car; police arrest as soon as they are in reach. Ends when the target is out | `target`: id of an agent, needed<br>`speed`: optional, 1 to 12 m/s, beyond that the limit counts, on foot | all |
| `follow` | stay near somebody. Ends when the target is out | `target`: id of an agent, needed<br>`speed`: optional, 1 to 12 m/s, beyond that the limit counts | all |
| `flee_from` | get away from somebody. Ends when the target is out | `target`: id of an agent, needed<br>`speed`: optional, 1 to 12 m/s, beyond that the limit counts | all |
| `hide` | crouch; others see it only within 6 m. Leaves the car | none | all |
| `aim` | aim at a target or a point | `target`: id of an agent, optional<br>`x`: optional, -6400 to 6400 m<br>`z`: optional, -6400 to 6400 m | all |
| `call_backup` | tell everybody within 400 m where a suspect is | `target`: id of an agent, optional<br>`x`: optional, -6400 to 6400 m<br>`z`: optional, -6400 to 6400 m | `police`, `shopkeeper`, `witness` |
| `say` | show a speech bubble for 6 s | `text`: needed, at most 119 characters, beyond that the limit counts | all |
| `board_transport` | board a train, bus or ferry at a stop | `stop_id`: needed, 0 to 99999<br>`route`: optional, 0 to 99999 | all |
| `ride_to` | ride to a stop | `stop_id`: needed, 0 to 99999 | all |
| `alight` | leave the train, bus or ferry | none | all |
<!-- /schema -->

<!-- schema:names -->
Weapons: `fist`, `pistol`, `smg`, `shotgun`, `rifle`, `knife`, `bat`. Vehicle models: `sedan`, `compact`, `hatch`, `minivan`, `pickup`, `suv`, `wagon`, `offroad`, `cop`, `taxi`, `truck`.
<!-- /schema -->

- An order lasts until it is done (see `ended`) or the agent gets another one.
- Numbers must be finite. A number outside its limits is an error, except where the table says that the limit counts.
- `arrest` works within 4 m, 7 m when one of the two is in a car. Farther away the agent goes after the target first, like `chase`.
- `enter_vehicle` walks to a vehicle that is up to 60 m away. Cars of a scenario and cars driven by agents are not removed by the traffic system.
- `drive_to`: where the road does not reach the point, the driver stops at the nearest place on the road, gets out and walks the rest.

### Construction

In a match with `construction` each team has money, a stock at the builder's yards, and plots. The way of a building: `build` starts the job,
`buy_material` at a yard, `load` into a cargo van at the yard, `deliver` at the plot, and workers build one stage after the other. A stage begins
when all its material is on the site and somebody works there.

<!-- schema:construction_actions -->
| Action | What it does | Parameters | Roles |
| --- | --- | --- | --- |
| `buy_material` | buy building material at a builder's yard within 14 m, with the money of the team. It waits at the yard until it is loaded | `material`: material, needed<br>`count`: needed, 1 to 200 pieces | all |
| `load` | load bought material into the cargo van that stands at the yard, with the agent at the wheel; without material everything that fits | `material`: material, optional<br>`count`: optional, 1 to 200 pieces | all |
| `deliver` | unload a cargo van that stands in the delivery zone or at most 20 m from the edge of the plot, as much as the building still needs; on foot beside the plot, the van that your team has parked there | `plot`: needed, 1 to 999<br>`material`: material, optional<br>`count`: optional, 1 to 200 pieces | all |
| `build` | start a building on an empty plot of the team | `plot`: needed, 1 to 999<br>`blueprint`: blueprint, needed | all |
| `assign_worker` | send a worker to a plot, where it works until the building is finished. Without worker: the agent itself when it is a worker, else a free hired one. on false: release | `plot`: needed, 1 to 999<br>`worker`: id of an agent, optional<br>`on`: bool, optional | all |
| `hire_worker` | hire a worker for $150, at most 4 for a team. It gets out near the plot, walks the last metres and works there, without plot where the team needs it | `plot`: optional, 1 to 999 | all |
<!-- /schema -->

<!-- schema:construction_rules -->
- A piece costs $10 (wood), $12 (bricks), $15 (concrete), $30 (steel), $25 (glass).
- Cargo vans: `minivan` for 20 pieces, `pickup` for 16 pieces, `truck` for 40 pieces.
- Stages: foundation, frame, walls, roof. They take 20%, 30%, 30%, 20% of the work.
- A hired worker costs $150. A team has at most 4, a plot at most 3 at a time; two build twice as fast as one.
- In normal play the yards are open from 6 to 21 o'clock, in a match always.
- A van that stands can unload in the delivery zone (9 m around `pos`) and up to 20 m from the edge of the plot. Where the road ends before the plot, the driver parks and walks the rest: `deliver` then takes the van that the team has parked there.
- A vehicle on a plot stops the work there. Without a driver it is towed to the street after 15 s.
- Score: the cost of finished buildings, and 50% of the cost of the work done on unfinished ones.
<!-- /schema -->

<!-- schema:blueprints -->
| Blueprint | Wood | Bricks | Concrete | Steel | Glass | Pieces | Cost | Work |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `garage` | 4 | 8 | 6 | 2 | 0 | 20 | $286 | 60 s for one worker |
| `house` | 12 | 14 | 8 | 2 | 4 | 40 | $568 | 120 s for one worker |
| `shop` | 8 | 16 | 12 | 8 | 10 | 54 | $942 | 180 s for one worker |
| `warehouse` | 10 | 20 | 24 | 24 | 4 | 82 | $1520 | 280 s for one worker |
| `small_tower` | 10 | 34 | 40 | 36 | 24 | 144 | $2788 | 420 s for one worker |
<!-- /schema -->

Doors stay open. Finished buildings stand for good. In normal play the player builds in the same way: ENTER at the counter of a yard or at the sign
of a plot opens a list; a cargo van that stops at the yard is loaded and at the plot unloaded.

### Errors

<!-- schema:errors -->
| Error | In answer to | What helps |
| --- | --- | --- |
| `bad handshake` | handshake |  |
| `bad token` | handshake |  |
| `unknown agent` | handshake |  |
| `agent already connected` | handshake |  |
| `wrong cns version` | handshake |  |
| `stream off` | stream |  |
| `stream busy` | stream |  |
| `no thread` | stream |  |
| `unknown camera` | camera |  |
| `unknown plot for the camera` | camera |  |
| `camera target not found` | camera |  |
| `not a json object` | line |  |
| `line too long` | line |  |
| `too many messages` | line |  |
| `unknown place` | scenario, action | use the name of a city or town, or x and z |
| `scenario not readable` | scenario |  |
| `unknown role` | scenario |  |
| `unknown vehicle model` | scenario |  |
| `unknown win condition` | scenario |  |
| `point outside the world` | scenario | choose a point inside the city |
| `missing action` | action |  |
| `unknown action` | action |  |
| `go_to needs x and z` | action |  |
| `drive_to needs location or x and z` | action |  |
| `aim needs target or x and z` | action |  |
| `arrest needs target` | action | name a target from the list |
| `target needed` | action | name a target from the list |
| `say needs text` | action |  |
| `ride_to needs stop_id` | action |  |
| `board_transport needs stop_id` | action |  |
| `unknown weapon` | action |  |
| `agent is not active` | action |  |
| `no escape point` | action | this match has none: see how it is won |
| `exit vehicle to rob` | action | exit_vehicle first |
| `no shop nearby` | action |  |
| `shop recently robbed` | action |  |
| `crimes are off in this match` | action | no robbery, no shots, no car with somebody in it: do something else for the task |
| `unknown target` | action | there is no such unit: choose one from the list |
| `cannot arrest self` | action |  |
| `target not arrestable` | action | this one is out: choose another target |
| `target not active` | action | this one is out: choose another target |
| `only police can arrest` | action | use attack, or go on with the goal |
| `same team` | action |  |
| `police cannot target their own team` | action | choose somebody of the other team |
| `police cannot target a civilian who committed no crime` | action | choose a criminal or somebody wanted |
| `someone else is in the line of fire` | action | move first, or chase |
| `weapon not ready` | action |  |
| `already in vehicle` | action | use drive_to, or exit_vehicle first |
| `vehicle not found` | action | take another car or walk |
| `vehicle wrecked` | action | take another car or walk |
| `vehicle too far` | action | only cars within 60 m: go nearer or walk |
| `driver seat occupied` | action | take another car or walk |
| `not in vehicle` | action | enter_vehicle first, or go_to |
| `role cannot call backup` | action | use say |
| `target is no suspect` | action | call only for criminals and wanted people |
| `no construction in this match` | action | this match has no building: see how it is won |
| `unknown material` | action | wood, bricks, concrete, steel or glass |
| `count needed` | action | say how many pieces, 1 to 200 |
| `no yard nearby` | action | go to the builder's yard first |
| `yard is closed` | action | it opens at 6 in the morning |
| `not enough money` | action | buy fewer pieces, only what the plots need |
| `not in a cargo van` | action | enter a minivan, pickup or truck first |
| `van is not at the yard` | action | drive the van to the yard |
| `van must stand still` | action | stop first |
| `van is full` | action | deliver what is in the van |
| `nothing to load` | action | buy_material first |
| `nothing in the van` | action | load at the yard first |
| `unknown plot` | action | use the id of a plot from the list |
| `van is not at the plot` | action | stop the van in the delivery zone, or at most 20 m from the edge of the plot |
| `no job on this plot` | action | build first |
| `plot needs none of this` | action | bring what the plot still needs |
| `unknown blueprint` | action | choose one from the list |
| `blueprint not allowed` | action | choose one that this match allows |
| `plot belongs to the other team` | action | use a plot of your own team |
| `plot has another job` | action | go on with the building that is there |
| `plot is finished` | action | choose another plot |
| `unknown worker` | action | name a worker of your team |
| `worker role needed` | action | only units with the role worker, or hired ones |
| `plot has enough workers` | action | three at a plot are the most |
| `no free worker` | action | hire_worker first |
| `team has enough workers` | action | four are the most: use those you have |
| `bad parameter` | action | numbers as numbers, names as text |
| `too many agents` | scenario |  |
| `unknown team` | scenario |  |
<!-- /schema -->

### Police

Police can use `arrest`, `fire`, `attack`, `chase` and `aim` only against suspects of another team. Suspects are all agents with a role of the
kind `crime`, and everybody who is `wanted` because of a crime during the match: robbing a shop, attacking or shooting somebody, taking a car from
its driver. Without a target these actions choose the nearest suspect. Police who `chase` a suspect arrest it as soon as it is in reach and in
sight; no `arrest` is needed. An arrest keeps the officer busy for 3 s: it stands still (a car stops), arrests nobody else, and then goes on with its
order. Orders that arrive meanwhile are accepted and start afterwards.

**Game police.** With `"game_police":true` in the scenario the game sends officers of its own when somebody is wanted: as many as the wanted
level (one step for each robbery, at most 5), in patrol cars, from 90 to 170 m away and out of sight. They know where the crime was and what any
police officer sees, chase and arrest wanted people of both teams, and leave when nobody is wanted any more. They are in `others` as `cop1`,
`cop2`, ... with team 9, and count for no team. Agents cannot take these names. The police of the normal game only hunt the player, who takes no
part in a match.

## Timing modes

**Realtime** sends observations at `--cns-hz`. Agents may act at any time; actions take effect on the next simulation tick.

**Step** sends one observation to all connected agents, then waits until all have replied or `--cns-step-timeout` is over. An agent that is too
late is logged as `timeout` and its order is cancelled. The game stands still while it waits: no game time passes, only the picture and the camera
go on. An agent that has nothing new to order replies with `continue`.

## Scenarios

```json
{
  "name":"robbery","seed":1,"time_limit":600,
  "escape_point":[4608,4608],
  "agents":[
    {"id":"c1","role":"criminal","team":"criminals","spawn":[-268,-114]},
    {"id":"p1","role":"police","team":"police","spawn":[-260,-110]}
  ],
  "goal":"Criminals rob a shop; police arrest them."
}
```

<!-- schema:scenario -->
| Field | Type | Read by | Note |
| --- | --- | --- | --- |
| `name` | text | game |  |
| `seed` | number | game |  |
| `time_limit` | number | game |  |
| `goal` | text | game |  |
| `escape_point` | spot | game |  |
| `snap` | bool | game | move starts to the nearest footpath Default: true. |
| `game_police` | bool | game | officers of the game hunt wanted agents of both teams Default: false. |
| `traffic_safe` | bool | game | cars of the traffic cannot hurt agents Default: false. |
| `crimes` | bool | game | false: rob, shots of anybody but police, and pulling a driver out of a car are refused. Without it: true for the win conditions escape, cash, stop, survive and most_cash, false for the others. A file without win counts as escape |
| `agents` | list | game |  |
| `teams` | list | game |  |
| `vehicles` | list | game |  |
| `win` | object | game |  |
| `construction` | object | game | money: at the start for each team; workers: hired ones each team starts with, 0 to 4; blueprints: the allowed ones, without it all; teams: list of {team, plots, blueprint}, blueprint starts a job on the first plot; save: true keeps plots, stages, material, money and hired workers under the name of the scenario, and the next match with this name goes on with them |
| `title` | text | dashboard |  |
| `sides` | list | dashboard |  |
| `tasks` | list | dashboard |  |
| `step` | bool | dashboard |  |
| `pace` | list | dashboard | for TEAM A and TEAM B: seconds that pass at least between two decisions of its model, 0 for as often as needed. For keys with few requests |
| `cars` | object | dashboard |  |
| `order` | number | dashboard |  |
| `made_by` | text | dashboard |  |
<!-- /schema -->

A scenario can have 24 agents and 24 vehicles. The first two teams in the list of agents compete, as team 0 and team 1. All others are
bystanders. Mistakes in a scenario (unknown place, role, model, plot or win condition) are logged as `error` and do not stop the game.

**Roles** set clothes, weapon and who police may act against. A role that is not in the table is logged as an error and treated as `observer`.

<!-- schema:roles -->
| Role | Kind | Also written |
| --- | --- | --- |
| `main` | crime | `main_character` |
| `criminal` | crime |  |
| `robber` | crime |  |
| `runner` | crime |  |
| `gang` | crime | `gangster`, `rival_gang` |
| `police` | law | `cop`, `officer` |
| `shopkeeper` | civil |  |
| `civilian` | civil |  |
| `witness` | civil |  |
| `taxi_driver` | civil | `taxi` |
| `delivery_driver` | civil | `delivery` |
| `worker` | civil | `builder` |
| `tourist` | civil |  |
| `observer` | civil |  |

- `crime`: criminals, with a pistol; police may arrest them at any time.
- `law`: police, with a pistol.
- `civil`: unarmed; police may arrest them only after a crime.
<!-- /schema -->

**Start positions.** `spawn` of an agent or vehicle, `escape_point`, and all points below are `[x,z]` or the name of a place, for example
`"PINEFORD"` (capital letters do not matter). A team can have one start for all: `"teams":[{"name":"criminals","start":"PINEFORD"}]`. An agent
starts at its own `spawn`, else at the start of its team, else where a colleague starts. Agents and vehicles with the same start are placed next
to each other. `snap` moves starts to a footpath nearby.

**Vehicles**: `"vehicles":[{"id":"getaway","model":"sedan","spawn":[-268,-114],"yaw":90}]`, with a model by name or number. With `"team":"red"`, the `team` of its agents, that team
is told in `vehicles` where the car is, wherever it stands.

**Crimes**: `"crimes":false` makes a match in which nobody can rob, shoot (police can) or pull a driver out of a car: the game answers
`crimes are off in this match`. Without the field it goes by the win condition, see the table; a file without `win` counts as escape. A log says in `server_start` what counted.

**Win condition**: `"win":{"type":"...", ...}`.

<!-- schema:win -->
| Type | Won by | Crimes | Fields |
| --- | --- | --- | --- |
| `escape` | criminals when they get away through the escape point, police when they arrest them | allowed |  |
| `reach` | the first team with somebody at the point | off | `team`, `point`, `radius` |
| `cash` | the team whose agents have the amount together | allowed | `team`, `amount` |
| `stop` | the team that is left when all of the other are arrested or dead | allowed | `team` |
| `survive` | the team with more agents free and alive after the time; with team: that team, if it has any | allowed | `team`, `time` |
| `deliver` | the team that brought count items from pickup to drop; each agent carries one at a time | off | `team`, `pickup`, `drop`, `count`, `radius` |
| `race` | the first agent that passed all points in order | off | `team`, `points`, `radius` |
| `most_cash` | the team with more money at the time limit | allowed |  |
| `build_first` | the first team that finishes a building; at the time limit the team that has built more value | off |  |
| `most_built` | the team that has built more value at the time limit | off |  |
| `none` | nobody; the match ends at the time limit | off |  |
<!-- /schema -->

`radius` (2 to 100 m, default 8) is the size of a point. A point that no footpath comes near moves to the nearest footpath. With
`"team":"criminals"` only that team can win this way, and the other one wins when the time is up or that team is out. In `stop` and `survive` the
team whose agents are all out has lost at once; in the other types the remaining team still has to reach the goal. Equal results have no winner.

**Construction**: `"construction":{"money":3000,"workers":2,"blueprints":["garage","house"],"teams":[{"team":"red","plots":[1,2],"blueprint":"house"}]}`.
`money` and `workers` are for each team, `blueprints` are the allowed ones (all when missing), `plots` are the ids that only this team may build
on, and `blueprint` starts the first job at once. Plot ids are in the places file.

With `"save":true` the match is kept: plots, stages, material on site, stock, money and hired workers go to `construction-NAME.json` in the save
folder of the game (`BRO_SAVE_DIR`, else `saves`), every few seconds and at the end, whatever ends it. The next match with the same `name` goes on
from there; `money`, `workers` and `blueprint` of the scenario then do not count. Material in a van waits at the yard again. A building that was
finished in an earlier match stays and counts for the score, but does not win `build_first`. To begin anew, delete the file or give the scenario
another name. The log of a match that goes on has a `construction_restored` event, and a replay takes the buildings from there, not from the file.

**The usual end.** With agents of the kinds `crime` and `law` on both sides, the match ends when all criminals have escaped, been arrested or
died. `scenario_end` has the `winner` (name of the team), `winner_team` (0, 1 or -1), `scores` and a `reason`:

<!-- schema:end_reasons -->
`escaped`, `arrested`, `reach`, `cash`, `stopped`, `survive`, `deliver`, `race`, `build_first`, `time_limit`, `nobody_left`
<!-- /schema -->

Included scenarios are in `scenarios/`.

### Places

`THE-BRO-linux --headless --cns-places world.json` writes `half` (the world reaches from `-half` to `half`), `places` (`name`, `kind`: `city`,
`town`, `landmark`, `district`, `shop`, and `x`, `z`), `plots` (`id`, `x`, `z`, `region`), `yards` (`x`, `z`, `region`), `roads` (`x1,z1,x2,z2`
for each piece) and `ground` (rows from north to south, one character for `cell` metres: `~` water, `f` forest or park, `.` other). The
dashboard's map is made of it: it asks the installed game for this file and keeps it in `dashboard/world.json`.

## Log

`--cns-log` writes one JSON object per line, with the game time `t` and the `type`:

<!-- schema:events -->
| Type | Fields |
| --- | --- |
| `server_start` | `protocol`, `cns_version`, `crimes`. Crimes: whether they are allowed; a replay takes it from here, and allows them when it is missing |
| `vehicle` | `name`, `car`, `model`, `x`, `z` |
| `spawn` | `role`, `team`, `team_id`, `ped` |
| `connect` | `tick` |
| `disconnect` | `tick` |
| `action` | `msg`, `tick`. With after: true when it was given while the game waited in step mode |
| `action_ok` | `action` |
| `error` | `error`. With param for a wrong parameter, with value for a mistake in the scenario |
| `timeout` | `action`, `tick` |
| `robbery` | `shop`, `cash` |
| `rob_cancel` | `reason`; reasons: `left shop`, `shop recently robbed` |
| `arrest` | `target` |
| `death` |  |
| `escape` |  |
| `crime` | `crime`; crimes: `attack`, `carjacking`, `robbery` |
| `checkpoint` | `n`, `of` |
| `pickup` |  |
| `delivery` | `n`, `of` |
| `backup` | `target`, `x`, `z` |
| `construction` | `kind`, `team`; kinds: `started`, `bought`, `loaded`, `delivered`, `hired`, `assigned`, `released`, `stage`, `finished` |
| `construction_restored` | `state`. The match goes on with the buildings of an earlier one, see `save`; a replay takes them from here |
| `view` | `tick`, `eye`, `target`. Where the picture looks from, as far as the traffic around it depends on that; a replay needs it |
| `state` | `tick`, `hash`. A check value of all agents, people and cars every 5 s, equal in an exact replay |
| `scenario_end` | `winner`, `winner_team`, `reason`, `scores`. For the win condition escape also with the numbers escaped, arrested and dead |
<!-- /schema -->

## Replay

```sh
./THE-BRO-linux --cns-replay recordings/match_0001.jsonl --cns-spectator                       # watch a match of the dashboard again
./THE-BRO-linux --headless --fast --cns-replay recordings/match_0001.jsonl                     # only check it, much faster
./THE-BRO-linux --headless --fast --cns-replay match.jsonl --cns-scenario scenario.json --cns-log again.jsonl      # a log of --cns-log
```

applies the logged actions at the same simulation ticks, without clients and without `--cns PORT`. A recording of the dashboard holds its scenario in the first line;
for a log of the game the scenario of the match must be given. The log has a `state` event with a check value of all agents, people and cars every 5 seconds. The replay
computes the same values and prints at its end how many of them agree: `cns: replay: 38 of 38 states are equal to the log`. The replay is exact, whether the match was
played with a window, hidden, at another `--timescale` or in step mode, as long as the build of the game is the same: another build may drive or walk differently, and then the
message says at which second the two part. The game ends with the match, or half a second after the last line when the match was stopped.

## Spectator and panel

`--cns-spectator` follows the first active agent and draws a panel in the lower left with agent id, role, state, health, cash and position. In
offscreen capture mode (`--script`, `--shots`) the panel is included when spectator mode is on.

### Camera client

A second kind of client moves the camera and controls no agent. It says so in the handshake:

```json
{"hello":"cns","agent_id":"dashboard","spectator":true,"token":"secret","cns_version":4}
```

The answer is `{"ok":true,"spectator":true,"cns_version":4}`. This client gets no observations. Each message gets one answer,
`{"ok":true,"camera":"..."}` or an error:

- `{"camera":"agent","target":"A1"}`: follow an agent.
- `{"camera":"free","forward":3,"right":0,"up":1,"yaw":0.1,"pitch":0}`: fly freely, starting from the current picture. All values are
  optional and relative: metres (at most 60 per message) and radians. Positive `yaw` turns left, positive `pitch` looks up.
- `{"camera":"map"}`: look straight down on all agents.
- `{"camera":"plot","plot":11}`: look at a building plot.

While such a client is connected the names of the agents are drawn in team colours instead of the panel, and the player character is kept near
the view, unhurt and hidden from arrest, because the game only builds the city in detail around the player.

### Picture stream

With `--cns-stream` a third kind of client receives what the game shows, on the same port. It says so in the handshake:

```json
{"hello":"cns","stream":true,"fps":30,"token":"secret","cns_version":4}
```

`fps` is optional (1..60, default 30). The answer is `{"ok":true,"stream":"jpeg","fps":30,"cns_version":4}`, or an error and a closed
connection. From then on the game only sends. Each picture is one line of JSON followed directly by `size` bytes of JPEG, without a line break
after them:

```
{"frame":1,"t":3.45,"width":1280,"height":720,"size":101234}\n<101234 bytes>
```

- `t` is the game time of the picture. The picture has the size of the window, a bigger one is reduced to fit 1280x720.
- It is the finished picture with HUD and names, so the camera client above changes it.
- Pictures that the client or the computer is too slow for are left out; the game does not wait. A client that reads nothing for 2 seconds is
  disconnected. It may connect again. There is one stream client at a time.
- With `--cns-stream` the game paces itself to 60 pictures a second without vertical sync, because a hidden window, or any window while the
  monitor sleeps, gets only one sync a second.
- Not in offscreen runs (`--headless`, `--script`, `--record`).

## Dashboard

`python3 dashboard/server.py` starts a local web page that lets language models play against each other, with live view, thought stream and
recording. See `dashboard/README.md`. An entry of its thought stream is a line of the recording with the type `agent` and a `kind`:

<!-- schema:stream -->
| Kind | Meaning |
| --- | --- |
| `TASK` | a team got its task |
| `ACT` | an order of a model |
| `THINK` | what a model says about its plan |
| `SAY` | what a character says |
| `SEE` | news for a character |
| `AUTO` | what a character does by itself |
| `BUY` | construction: material bought or loaded |
| `DELIVER` | construction: material unloaded at a plot |
| `BUILD` | construction: buildings, stages and workers |
| `NOTE` | a hint of the server |
| `ERROR` | a refused order, or a problem of a model, the game or the server |
| `END` | the result |
<!-- /schema -->

## Python agent kit

`agents/` contains:

- `cns_schema.py`: loads the schema for all the others.
- `cns_client.py`: line-delimited JSON client with handshake, version check, `recv_obs()` and `send_action()`.
- `rule_bot.py`: role-aware bot that robs shops and escapes, chases and arrests, or builds.
- `random_bot.py`: random walk test bot.
- `llm_agent.py`: bot with a language model behind it, using `OPENAI_API_KEY` or `ANTHROPIC_API_KEY`, endpoint from `OPENAI_BASE_URL`, model from
  `LLM_MODEL`, optional `CNS_TOKEN`. Option `--task TEXT` adds a task to the prompt. The model is asked for `{"thinking":"...","action":{...}}`; a
  plain action object is still accepted.
- `run_match.py`: starts a headless match with a scenario, waits for the port, and starts one rule bot per scenario agent.

```sh
python3 agents/run_match.py scenarios/robbery.json --mode realtime --timescale 4
```
