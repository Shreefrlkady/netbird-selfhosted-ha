# Generic host bootstrap

Use fresh Ubuntu 24.04 VMs on any cloud or VPS provider. Give each a static public IP and install your SSH public key for a non-root administrator. Attach VM1's separate data disk before boot. This bootstrap installs Docker CE, the Compose plugin, unattended security upgrades, key-only SSH and the persistent IPv4 firewall.

Prepare one user-data file per VM locally. Copy `rules.v4` to a temporary directory, replace `203.0.113.10/32` with your administrator CIDR, and on VM2 change `--dports 80,443` to `--dports 443`. Uncomment UDP 51820 only if needed on VM2. Mirror service-port rules in the provider firewall; Docker publishes ports outside host INPUT filtering. NetBird manages traffic on `wt0`; the routing peer adds its prerouting guard separately.

From the repository root, copy the rules, edit them, then prepare user-data:

```sh
cp host/rules.v4 /tmp/netbird-rules.v4
# Edit /tmp/netbird-rules.v4 before running the next command.
python3 - <<'PY'
import base64
from pathlib import Path
role = 'vm1'  # Use vm2 for the second VM.
device = 'REPLACE_DATA_DEVICE'  # VM1: LABEL=netbird-data or /dev/<your-data-disk>; VM2: unused.
assert device != 'REPLACE_DATA_DEVICE'
text = Path('host/cloud-init.yaml').read_text()
text = text.replace('REPLACE_ROLE', role).replace('REPLACE_DATA_DEVICE', device)
text = text.replace('REPLACE_RULES_BASE64', base64.b64encode(Path('/tmp/netbird-rules.v4').read_bytes()).decode())
Path(f'/tmp/netbird-{role}-user-data.yaml').write_text(text)
PY
```

Use a simple device path or `LABEL=netbird-data`, without spaces or shell syntax. An existing disk must contain ext4. A missing label fails closed. An explicit blank device is formatted as ext4 and labeled `netbird-data` only after signature checks. Verify the device carefully: blank disks are erased. Disks with a filesystem or partition-table signature are never formatted. Mount existing partitions by their label or partition path. Docker checks the expected UUID at `/data` before each start; VM2 uses its boot disk instead.

Paste the prepared file into your provider's user-data / cloud-init field. Wait for `sudo cloud-init status --wait`. Check `findmnt /data` on VM1, `systemctl status docker netfilter-persistent`, and key-only SSH from a second session. Keep console access available while changing the firewall. This template supports IPv4 only; do not expose IPv6 services.

For manual setup on a fresh VM, install the listed `packages` first. Copy each prepared `write_files` entry to its specified path with its permissions (base64-decode the firewall content), then run `sudo /usr/local/sbin/netbird-bootstrap`. Do not rerun this bootstrap on a host with running containers or NetBird: restoring the full firewall replaces their chains. Apply individual reviewed rules or reboot during maintenance instead.
