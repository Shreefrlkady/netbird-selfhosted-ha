#!/usr/bin/env python3
"""Create secrets once in a mode-0600 .env file, or optionally in Vault KV v2."""
import argparse
import base64
import getpass
import json
import os
from pathlib import Path
import secrets
import sys

from deploy import KEYS, config, run, values


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', default='.env', help='New local file; existing files are never overwritten')
    parser.add_argument('--vault', action='store_true', help='Create in VAULT_PATH instead of writing a file')
    args = parser.parse_args()
    try:
        import bcrypt
    except ImportError:
        sys.exit('Install the Python bcrypt package before running this script')
    try:
        email = os.environ.get('ADMIN_EMAIL') or input('Owner email: ').strip()
        hashed = os.environ.get('ADMIN_PASSWORD_BCRYPT')
        if not hashed:
            password = os.environ.get('ADMIN_PASSWORD') or getpass.getpass('Owner password (save in your password manager): ')
            if len(password.encode()) < 16 or len(password.encode()) > 72:
                raise ValueError('Use a password between 16 and 72 bytes')
            if 'ADMIN_PASSWORD' not in os.environ and password != getpass.getpass('Confirm owner password: '):
                raise ValueError('Passwords differ')
            hashed = bcrypt.hashpw(password.encode(), bcrypt.gensalt(rounds=12)).decode()
        data = {k: os.environ.get(k) or base64.b64encode(secrets.token_bytes(32)).decode() for k in KEYS}
        data.update(ADMIN_EMAIL=email, ADMIN_PASSWORD_BCRYPT=hashed)
        data = {**config(os.environ), **values('vm1', data)}
        if args.vault:
            if not os.environ.get('VAULT_ADDR') or not os.environ.get('VAULT_PATH'):
                raise ValueError('Set VAULT_ADDR and VAULT_PATH')
            run(['vault', 'kv', 'put', '-mount=' + os.environ.get('VAULT_MOUNT', 'secret'),
                 '-cas=0', os.environ['VAULT_PATH'], '-'], input=json.dumps(data), text=True)
            print('Created Vault KV v2 entry; no values displayed')
        else:
            path = Path(args.output)
            # Exclusive creation prevents replacement; permissions are private from the first write.
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, 'w') as stream:
                stream.write('# Literal KEY=value; do not source this file or expand dollar signs.\n')
                stream.write(''.join(key + '=' + value + '\n' for key, value in data.items()))
            print('Created mode-0600 environment file; no values displayed')
    except (ValueError, OSError, EOFError):
        sys.exit('Secret creation failed; check inputs, existing destination, or Vault KV v2 access (values/output suppressed)')


if __name__ == '__main__':
    main()
