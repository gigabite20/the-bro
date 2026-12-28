#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 gigabite20
"""Runs all tests that this computer can run, one file after the other. Without the game the matches that need it are skipped.

    python3 tests/run_all.py [--no-game]"""
import os, subprocess, sys

HERE = os.path.dirname(os.path.abspath(__file__))


def main():
    without = '--no-game' in sys.argv
    failed = []
    for name, *options in (('test_contract.py', *(['--static'] if without else [])), ('test_mock_models.py',), ('test_with_fake_game.py',),
                           ('test_dashboard.py', *(['--no-game'] if without else [])), *([] if without else [('test_matrix.py',)])):
        print('== ' + name, flush=True)
        if subprocess.run([sys.executable, os.path.join(HERE, name), *options]).returncode:
            failed.append(name)
    print('ALL TESTS: ' + ('FAILED: ' + ', '.join(failed) if failed else 'PASS'))
    return bool(failed)


if __name__ == '__main__':
    sys.exit(main())
