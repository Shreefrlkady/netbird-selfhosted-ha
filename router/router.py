#!/usr/bin/env python3
"""Optionally install VM2 as a routing peer. Review nbguard allow4 before use."""
import argparse
import ipaddress
import json
from pathlib import Path
import re
from string import Template
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "scripts"))
from deploy import add_connection_args, config, run, settings, ssh_command

NETBIRD_VERSION = "0.82.0"
FILES = {
    "nbguard.nft": "/etc/netbird-router/nbguard.nft",
    "nbguard.service": "/etc/systemd/system/nbguard.service",
    "99-netbird-router.conf": "/etc/sysctl.d/99-netbird-router.conf",
    "nf_conntrack.conf": "/etc/modules-load.d/nf_conntrack.conf",
}
PRIVATE_10_CIDR = str(ipaddress.ip_network("10.10.0.0/8", strict=False))


REMOTE = r'''
import json, os, pathlib, subprocess, sys
if os.geteuid() != 0:
    sys.exit("Root is required")
p = json.load(sys.stdin)
env = dict(os.environ, DEBIAN_FRONTEND="noninteractive")

def sh(*argv, check=True, data=None):
    r = subprocess.run(list(argv), input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
    if check and r.returncode:
        sys.exit(f"step failed: {' '.join(argv[:3])} (output suppressed)")
    return r

def put(path, content, mode):
    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name("." + path.name + ".tmp")
    tmp.write_bytes(content.encode())
    os.chmod(tmp, mode)
    os.replace(tmp, path)

# 1. Guard + forwarding (before any NetBird code runs).
sh("systemctl", "stop", "netbird.service", check=False)
for name, dest in p["dests"].items():
    put(dest, p["files"][name], 0o644)
put("/etc/systemd/system/netbird.service.d/10-nbguard.conf",
    "[Unit]\nRequires=nbguard.service\nAfter=nbguard.service\n", 0o644)
sh("systemctl", "daemon-reload")
sh("systemctl", "enable", "nbguard.service")
sh("systemctl", "restart", "nbguard.service")
sh("nft", "list", "table", "inet", "nbguard")
sh("modprobe", "nf_conntrack")
sh("sysctl", "-q", "-p", "/etc/sysctl.d/99-netbird-router.conf")

# 1b. The DOCKER-USER 10/8 block must not hit routed VPN traffic: Docker re-inserts its
# DOCKER-USER jump at the top of FORWARD whenever it starts, above NetBird's wt0 accept.
# Scope it to "! -i wt0" (relay container stays blocked from 10/8). Edit single rules
# only: iptables-restore / netfilter-persistent reload would wipe Docker + NetBird chains.
old = ["-d", "__PRIVATE_10_CIDR__", "-m", "comment", "--comment", "netbird-prod-no-internal",
       "-j", "REJECT", "--reject-with", "icmp-port-unreachable"]
new = ["!", "-i", "wt0"] + old
if sh("iptables", "-C", "DOCKER-USER", *new, check=False).returncode:
    sh("iptables", "-I", "DOCKER-USER", "1", *new)
while not sh("iptables", "-C", "DOCKER-USER", *old, check=False).returncode:
    sh("iptables", "-D", "DOCKER-USER", *old)
rules = pathlib.Path("/etc/iptables/rules.v4")
text = rules.read_text()
line_old = "-A DOCKER-USER -d __PRIVATE_10_CIDR__ -m comment --comment netbird-prod-no-internal -j REJECT\n"
line_new = "-A DOCKER-USER ! -i wt0 -d __PRIVATE_10_CIDR__ -m comment --comment netbird-prod-no-internal -j REJECT\n"
if line_old in text:
    put(rules, text.replace(line_old, line_new), rules.stat().st_mode & 0o777)
elif line_new not in text:
    sys.exit("step failed: rules.v4 DOCKER-USER line not found")

# 2. Pinned client from the official apt repo (same as the POC test-target).
keyring = pathlib.Path("/usr/share/keyrings/netbird-archive-keyring.gpg")
if not keyring.exists():
    armored = sh("curl", "-fsSL", "https://pkgs.netbird.io/debian/public.key").stdout
    sh("gpg", "--batch", "--yes", "--dearmor", "-o", str(keyring), data=armored)
    os.chmod(keyring, 0o644)
put("/etc/apt/sources.list.d/netbird.list",
    f"deb [signed-by={keyring}] https://pkgs.netbird.io/debian stable main\n", 0o644)
have = sh("dpkg-query", "-W", "-f=${Version}", "netbird", check=False).stdout.decode()
if have != p["version"]:
    sh("apt-get", "update", "-q")
    sh("apt-get", "install", "-y", "-q", "--allow-change-held-packages", "netbird=" + p["version"])
sh("apt-mark", "hold", "netbird")
sh("netbird", "service", "install", check=False)   # no-op if the unit already exists
sh("systemctl", "daemon-reload")
sh("systemctl", "enable", "--now", "netbird.service")

# 3. Join once.
status = sh("netbird", "status", check=False).stdout.decode()
if "Management: Connected" not in status:
    keyfile = pathlib.Path("/run/netbird-router.key")
    fd = os.open(keyfile, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        os.write(fd, p["key"].encode())
        os.close(fd)
        sh("netbird", "up", "--management-url", p["mgmt"], "--setup-key-file", str(keyfile))
    finally:
        keyfile.unlink(missing_ok=True)
    status = sh("netbird", "status", check=False).stdout.decode()
print("\n".join(l for l in status.splitlines()
                if l.split(":")[0].strip() in ("Daemon version", "CLI version", "Management", "Signal", "Relays", "NetBird IP", "FQDN", "Interface type")))
'''


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    add_connection_args(parser)
    args = parser.parse_args()
    try:
        remote = REMOTE.replace("__PRIVATE_10_CIDR__", PRIVATE_10_CIDR)
        compile(remote, "remote", "exec")
        files = {name: Template((HERE / name).read_text()).substitute(PRIVATE_10_CIDR=PRIVATE_10_CIDR)
                 for name in FILES}
        if args.dry_run:
            print("router: templates rendered; remote program compiles (no Vault or SSH)")
            return
        data = settings(args.env_file, args.vault)
        key = data.get("ROUTER_SETUP_KEY", "")
        if not re.fullmatch(r"[A-Za-z0-9-]{20,100}", key):
            raise ValueError("Missing or invalid setup key (value suppressed)")
        payload = {"files": files, "dests": FILES, "version": NETBIRD_VERSION,
                   "mgmt": "https://" + config(data)["NETBIRD_DOMAIN"] + ":443", "key": key}
        run(ssh_command(args, remote), input=json.dumps(payload), text=True)
        print("router: deployed. Revoke the one-time setup key in the dashboard.")
    except (ValueError, OSError, SyntaxError):
        sys.exit("Router setup failed; check inputs, SSH/sudo and apt access (values/output suppressed)")


if __name__ == "__main__":
    main()
