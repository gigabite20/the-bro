# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 gigabite20
"""Walks about at random: a test of the connection.

    python3 agents/random_bot.py --port 7777 --id A1"""
import os, random, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from cns_client import CNSClient                                                        # noqa: E402


def main():
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument('--host', default='127.0.0.1')
    ap.add_argument('--port', type=int, default=7777)
    ap.add_argument('--id', default='random')
    ap.add_argument('--token', default=None)
    args = ap.parse_args()
    c = CNSClient(args.host, args.port, args.id, args.token)
    try:
        c.handshake()
        while True:
            obs = c.recv_obs(15)
            r = random.random()
            if r < 0.3:
                c.send_action('wait')
            elif r < 0.4 and obs.get('others'):
                other = random.choice(obs['others'])
                c.send_action('go_to', x=other['pos'][0], z=other['pos'][1])
            else:
                px, pz = obs['pos'][0], obs['pos'][2]
                c.send_action('go_to', x=px + random.uniform(-40, 40),
                              z=pz + random.uniform(-40, 40))
    except RuntimeError as e:           # refused, or a game with another version of the protocol
        sys.exit(str(e))
    except (ConnectionError, OSError):
        pass
    finally:
        c.close()


if __name__ == '__main__':
    main()
