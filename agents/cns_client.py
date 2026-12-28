# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 gigabite20
"""The connection to the game: one JSON object per line over a local TCP port, see protocol/CNS_PROTOCOL.md."""
import json, socket

from cns_schema import VERSION


class WrongVersion(RuntimeError):
    """the game and this program speak different versions of the protocol"""

    def __init__(self, game):
        super().__init__('The game speaks %s of the CNS protocol, this program version %d. %s' % (
            'version %s' % game if game else 'an old version', VERSION,
            'Update the agent kit and the dashboard.' if isinstance(game, int) and game > VERSION else 'Update the game.'))


def check_version(hello):
    """raises WrongVersion for an answer to a handshake from a game that does not fit"""
    if hello.get('error') == 'wrong cns version' or hello.get('ok') and hello.get('cns_version') != VERSION:
        raise WrongVersion(hello.get('cns_version'))
    return hello


class CNSClient:
    """Line-delimited JSON client for the CNS game server. more: further fields of the handshake, such as spectator=True."""

    def __init__(self, host='127.0.0.1', port=7777, agent_id='agent', token=None, **more):
        self.sock = socket.create_connection((host, port), timeout=5)
        self.sock.settimeout(10)
        self.agent_id = agent_id
        self._buf = b''
        self._greeted = False
        self.last_error = None
        self._send(dict({'hello': 'cns', 'cns_version': VERSION, 'agent_id': agent_id}, **more, **({'token': token} if token else {})))

    def _send(self, obj):
        self.sock.sendall((json.dumps(obj) + '\n').encode())

    def recv_message(self, timeout=10):
        self.sock.settimeout(timeout)
        while b'\n' not in self._buf:
            chunk = self.sock.recv(1 << 16)
            if not chunk:
                raise ConnectionError('disconnected')
            self._buf += chunk
        line, self._buf = self._buf.split(b'\n', 1)
        msg = json.loads(line)
        if not self._greeted:               # the first answer is that to the handshake
            self._greeted = True
            check_version(msg)
        if msg.get('ok') is False:
            self.last_error = msg.get('error')
        return msg

    def handshake(self):
        msg = self.recv_message()
        if not msg.get('ok'):
            raise RuntimeError(msg.get('error', 'handshake failed'))
        return msg

    def recv_obs(self, timeout=10):
        while True:
            msg = self.recv_message(timeout)
            if 'obs' in msg:
                return msg['obs']

    def send_action(self, action, **kw):
        kw['action'] = action
        self._send(kw)

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass
