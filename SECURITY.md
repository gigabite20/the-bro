# Security

## Never post API keys

Do not put API keys, tokens or passwords into issues, pull requests, logs, screenshots or scenario files. If a key has been posted anywhere, revoke
it at its provider first and delete the text afterwards: a deleted text may already have been copied.

The dashboard keeps keys only in the memory of `server.py`. It removes them from what it shows, records and logs, but texts shorter than 8 characters
are not removed. Look through a recording (`recordings/*.jsonl`) before you share it: it holds your tasks and everything the models wrote.

The dashboard and the server of the game listen on `127.0.0.1` only. Do not make them reachable from other computers. The address that `server.py`
prints contains a token; who has it and can use your computer can control the dashboard.

## How to report a problem

Please do not open a public issue for a security problem. Use **Security → Report a vulnerability** on the GitHub page of this repository. If that
button is not there, open an issue that only says that you have found a security problem, without any details, and wait for an answer.

Say which version (commit) you used, what happens, and the steps to see it, with made-up keys.
