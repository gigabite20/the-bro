# Contributing

Bug reports, ideas and pull requests are welcome. For a bigger change please open an issue first.

- **Tests.** Run `python3 tests/run_all.py`. Without the game it takes less than a minute and skips what needs the game. A fix or a new feature should come with a test.
- **Python 3.10 or newer, standard library only.** Please add no packages.
- **The protocol** is defined by `protocol/cns_schema.json`. After a change run `python3 protocol/update_tables.py`, which writes the tables of
  `CNS_PROTOCOL.md`. The game has to know a change too, so propose it in an issue first.
- **Every source file** begins with `SPDX-License-Identifier: Apache-2.0` and a copyright line.
- **Nothing of the game**: no code, maps, graphics, screenshots or recordings of THE BRO, and nothing that you may not publish under Apache-2.0.
- **No keys**, see [SECURITY.md](SECURITY.md).

What you contribute is licensed under the [Apache License 2.0](LICENSE), as section 5 of the licence says.
