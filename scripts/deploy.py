#!/usr/bin/env python3
"""Render and deploy one VM. Dry runs use placeholders and never call SSH or Vault."""
import argparse
import base64
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import stat
from string import Template
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
KEYS = ("RELAY_AUTH_SECRET", "DATASTORE_ENCRYPTION_KEY", "SESSION_COOKIE_ENCRYPTION_KEY")
DEFAULTS = {"NETBIRD_DOMAIN": "netbird.example.com", "RELAY1_DOMAIN": "relay1.example.com",
            "RELAY2_DOMAIN": "relay2.example.com", "ACME_EMAIL": "admin@example.com"}


def run(argv, **kwargs):
    try:
        result = subprocess.run(argv, capture_output=True, check=False, **kwargs)
    except OSError:
        raise ValueError("Unable to execute required CLI") from None
    if result.returncode:
        raise ValueError("CLI failed (output suppressed)")
    return result.stdout


def settings(env_file=None, vault=False):
    """Literal KEY=value file; never evaluated by a shell. Environment takes precedence."""
    data = {}
    if env_file:
        path = Path(env_file)
        with path.open() as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600 or info.st_uid != os.geteuid():
                raise ValueError("Environment file must be owned by you with mode 0600")
            for line in stream:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                key, sep, value = line.partition("=")
                if not sep or not re.fullmatch(r"[A-Z][A-Z0-9_]*", key):
                    raise ValueError("Invalid environment file (values suppressed)")
                data[key] = value
    data.update(os.environ)
    if vault:
        if not data.get("VAULT_ADDR") or not data.get("VAULT_PATH"):
            raise ValueError("Vault requires VAULT_ADDR and VAULT_PATH")
        vault_env = dict(os.environ, VAULT_ADDR=data["VAULT_ADDR"])
        raw = run(["vault", "kv", "get", "-mount=" + data.get("VAULT_MOUNT", "secret"),
                   "-format=json", data["VAULT_PATH"]], text=True, env=vault_env)
        try:
            stored = json.loads(raw)["data"]["data"]
            if not isinstance(stored, dict):
                raise ValueError
            # Explicit environment/local inputs override the optional Vault source.
            data = {**stored, **data}
        except (ValueError, KeyError, TypeError):
            raise ValueError("Invalid Vault KV v2 response (values suppressed)") from None
    return data


def config(data):
    result = {key: data.get(key, default) for key, default in DEFAULTS.items()}
    for key in ("NETBIRD_DOMAIN", "RELAY1_DOMAIN", "RELAY2_DOMAIN"):
        if not re.fullmatch(r"(?=.{1,253}$)[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?", result[key]):
            raise ValueError("Invalid hostname")
    if len({result[k] for k in ("NETBIRD_DOMAIN", "RELAY1_DOMAIN", "RELAY2_DOMAIN")}) != 3:
        raise ValueError("Use three distinct hostnames")
    if not re.fullmatch(r"[A-Za-z0-9_.+%-]+@[A-Za-z0-9.-]+", result["ACME_EMAIL"]):
        raise ValueError("Invalid ACME email")
    return result


def values(role, data):
    required = ("RELAY_AUTH_SECRET",) if role == "vm2" else (*KEYS, "ADMIN_EMAIL", "ADMIN_PASSWORD_BCRYPT")
    try:
        if any(not isinstance(data.get(k), str) or not data[k] for k in required):
            raise ValueError
        for key in KEYS if role == "vm1" else ("RELAY_AUTH_SECRET",):
            if len(base64.b64decode(data[key], validate=True)) != 32:
                raise ValueError
        if role == "vm1":
            if not re.fullmatch(r"\$2[aby]\$12\$[./A-Za-z0-9]{53}", data["ADMIN_PASSWORD_BCRYPT"]):
                raise ValueError
            if "@" not in data["ADMIN_EMAIL"] or any(c.isspace() for c in data["ADMIN_EMAIL"]):
                raise ValueError
        return {k: data[k] for k in required}
    except (ValueError, KeyError, TypeError):
        raise ValueError("Missing or invalid required values (suppressed)") from None


def render(role, data):
    public = config(data)
    compose = (ROOT / role / "compose.yaml").read_text()
    compose = re.sub(r"\$\{([A-Z0-9_]+):-([^}]+)\}", lambda m: public[m[1]], compose)
    files = {"compose.yaml": compose, "relay.env": "NB_AUTH_SECRET=" + data["RELAY_AUTH_SECRET"] + "\n"}
    if role == "vm1":
        safe = {k: json.dumps(v) for k, v in data.items() if k in (*KEYS, "ADMIN_EMAIL", "ADMIN_PASSWORD_BCRYPT")}
        files["config.yaml"] = Template((ROOT / role / "config.yaml.tmpl").read_text()).substitute({**safe, **public})
        files["dashboard.env"] = Template((ROOT / role / "dashboard.env.example").read_text()).substitute(public)
    return files


def add_connection_args(parser):
    parser.add_argument("ssh_target", nargs="?", help="Host or SSH config alias; may include user@")
    parser.add_argument("--ssh-user", default=os.environ.get("SSH_USER", "ubuntu"))
    parser.add_argument("--ssh-key", default=os.environ.get("SSH_KEY_PATH"))
    parser.add_argument("--env-file", help="Literal mode-0600 KEY=value file")
    parser.add_argument("--vault", action="store_true", help="Read optional Vault KV v2 source")
    parser.add_argument("--dry-run", action="store_true")


def ssh_command(args, remote):
    target = args.ssh_target
    if not target or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.@:-]*", target):
        raise ValueError("A valid SSH target is required")
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]*", args.ssh_user):
        raise ValueError("Invalid SSH user")
    argv = ["ssh", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes"]
    if args.ssh_key:
        argv += ["-i", str(Path(args.ssh_key).expanduser())]
    if "@" not in target:
        argv += ["-l", args.ssh_user]
    return argv + [target, "sudo -n python3 -c " + shlex.quote(remote)]


REMOTE = r'''
import json, os, pathlib, subprocess, sys, tempfile
if os.geteuid() != 0:
    sys.exit("Root is required")
os.umask(0o077)
root = pathlib.Path("/opt/netbird")
root.mkdir(mode=0o700, exist_ok=True)
os.chmod(root, 0o700)
files = json.load(sys.stdin)
if set(files) not in ({"compose.yaml", "relay.env"}, {"compose.yaml", "relay.env", "config.yaml", "dashboard.env"}):
    sys.exit("Invalid payload")
if "config.yaml" in files and not os.path.ismount("/data"):
    sys.exit("Data volume is not mounted")
for name, content in files.items():
    fd, temporary = tempfile.mkstemp(prefix=".deploy-", dir=root)
    try:
        with os.fdopen(fd, "w") as stream:
            stream.write(content)
        os.replace(temporary, root / name)
    finally:
        if os.path.exists(temporary): os.unlink(temporary)
for args in (["config", "-q"], ["pull"], ["up", "-d"]):
    result = subprocess.run(["docker", "compose", *args], cwd=root, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if result.returncode:
        sys.exit("Docker Compose failed (output suppressed)")
'''


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("role", choices=("vm1", "vm2"))
    add_connection_args(parser)
    args = parser.parse_args()
    try:
        compile(REMOTE, "remote", "exec")
        if args.dry_run:
            data = {**{k: base64.b64encode(b"x" * 32).decode() for k in KEYS},
                    "ADMIN_EMAIL": "owner@example.com", "ADMIN_PASSWORD_BCRYPT": "$2b$12$" + "x" * 53}
        else:
            data = settings(args.env_file, args.vault)
            data = {**config(data), **values(args.role, data)}
        files = render(args.role, data)
        if args.dry_run:
            with tempfile.TemporaryDirectory(prefix="netbird-dry-run-") as tmp:
                for name, content in files.items():
                    fd = os.open(Path(tmp) / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                    with os.fdopen(fd, "w") as stream:
                        stream.write(content)
                if shutil.which("docker"):
                    run(["docker", "compose", "-f", str(Path(tmp) / "compose.yaml"), "config", "-q"], text=True)
                    print(f"{args.role}: placeholder render and docker compose config -q passed")
                else:
                    print(f"{args.role}: placeholder render passed; docker compose config skipped (Docker unavailable)")
        else:
            run(ssh_command(args, REMOTE), input=json.dumps(files), text=True)
            print(f"{args.role}: deployed")
    except (ValueError, OSError, SyntaxError):
        sys.exit("Deployment/check failed; check inputs, CLI availability, SSH/sudo, storage and Compose (values/output suppressed)")


if __name__ == "__main__":
    main()
