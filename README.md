# Self-hosted NetBird on two VMs

A reusable template for NetBird community edition on Ubuntu 24.04. Use two VMs on any cloud or VPS provider, each with a static public IP. VM1 keeps state on a separate data volume. Docker Compose runs the services.

The original VPN failed under ISP deep packet inspection. A November 2026 POC passed over QUIC on UDP 443 and WebSocket on TCP 443. That result applies to the tested connection. Test your own ISP before choosing a transport. The write-up is in [docs/linkedin-post.md](docs/linkedin-post.md).

![Architecture](docs/architecture.png)

The image shows the optional routing peer and exit node. [router/router.py](router/router.py) adds the client separately. SSO also needs separate setup. For the pinned client, relay auto mode races QUIC and WebSocket; the image's “last resort” label is conceptual, not the dial order.

## Components and limits

| | VM1 | VM2 |
| --- | --- | --- |
| Services | Management, signal, embedded local identity provider, dashboard, Traefik, relay1 | Relay2; optional routing peer and exit node |
| Public DNS | `netbird.example.com`, `relay1.example.com` | `relay2.example.com` |
| Persistent state | Separate volume mounted at `/data` | Relay certificates on boot disk |
| Small-team sizing | 1 vCPU / 4 GB RAM | 1 vCPU / 4 GB RAM |

1 vCPU / 4 GB is enough for a small team. Measure your own traffic and relay load.

Images retain the source pins: NetBird server and relay `0.82.0`, dashboard `v2.96.0`, Traefik `v3.7.14`. See [VM1 Compose](vm1/compose.yaml) and [VM2 Compose](vm2/compose.yaml). These are reproducible version pins, not a claim that the images have no vulnerabilities.

For this community-edition design, management and signal have one instance. Active-active control-plane HA requires the paid edition. Multiple relays work in the community edition. Each relay needs its own public IP and hostname. Relay1 shares VM1's IP with management, using Traefik SNI passthrough; relay2 uses VM2's IP directly. See [server config](vm1/config.yaml.tmpl) and the [write-up](docs/linkedin-post.md).

Already-open direct tunnels, or tunnels through a surviving relay, can keep working during a management outage. New logins, enrollment, policy updates and reconnects need the control plane back. VM1 loss also loses relay1. Test that failure path with your clients. Two relays do not make the control plane highly available.

The VPN runs on VMs because it must remain usable when the Kubernetes cluster it helps repair is down. SQLite state also remains a single-instance dependency. This design favors relay redundancy and a rebuildable control plane.

## Prerequisites

- Two Ubuntu 24.04 Linux VMs on any provider, in different zones or on different hosts. Each needs a static public IP.
- A separate data disk attached to VM1.
- A provider firewall allowing TCP 80/443 on VM1, TCP 443 on VM2, and UDP 443/3478 on both. Allow TCP 22 only from administrator CIDRs. UDP 51820 on VM2 is optional for direct routing-peer connections.
- DNS-only A records: management and relay1 point to VM1; relay2 points to VM2. Do not proxy these records through a CDN or add AAAA records for this IPv4 template.
- Local Python 3, the Python `bcrypt` package, and Docker with the Compose plugin for full local validation. SSH needs a verified `known_hosts` entry and a user with passwordless `sudo -n python3`.

**Bring your own IaC.** Provision the VMs, disks, public IPs and routes with whatever tool you use. Infrastructure provisioning is separate from container deployment.

## Quick start

These are operator steps; creating this template does not deploy anything.

1. Prepare each VM using [host/README.md](host/README.md). Set its role, administrator CIDR and VM1 data-device selector. Supply the prepared cloud-init as user-data, or run its files manually. Wait for `sudo cloud-init status --wait` when using user-data. Verify Docker, SSH restrictions and VM1's `/data` mount.
2. Set your domain names and ACME email, then generate the deployment settings:

   ```sh
   export NETBIRD_DOMAIN=netbird.example.com
   export RELAY1_DOMAIN=relay1.example.com
   export RELAY2_DOMAIN=relay2.example.com
   export ACME_EMAIL=admin@example.com
   python3 scripts/seed-secrets.py --output .env
   ```

   Use your real names before running this. The seeder asks for an owner email and password, makes three random 32-byte keys and stores only the cost-12 bcrypt password hash. Save the password in your password manager. It creates a private file and refuses to overwrite an existing one. [settings.env.example](scripts/settings.env.example) documents the inputs.
3. Check both placeholder renders, then deploy relay2 and VM1:

   ```sh
   python3 scripts/deploy.py vm1 --dry-run
   python3 scripts/deploy.py vm2 --dry-run
   python3 scripts/deploy.py vm2 VM2_HOST --ssh-key ~/.ssh/id_ed25519 --env-file .env
   python3 scripts/deploy.py vm1 VM1_HOST --ssh-key ~/.ssh/id_ed25519 --env-file .env
   ```

   Replace `VM1_HOST` and `VM2_HOST` with your DNS names, public IPs or SSH aliases. The default user is `ubuntu`. Override it with `--ssh-user` or `SSH_USER`; set the key through `--ssh-key` or `SSH_KEY_PATH`. A `user@host` target overrides the user option. Dry runs use placeholders only and never contact SSH or Vault.
4. Check valid TLS for all three names, dashboard login, enrollment of two test peers, both relay transports and relay failover. Enable user approval and narrow policies before inviting users. Reboot each VM and verify storage, certificates, SSH restrictions and peer reconnects.

[deploy.py](scripts/deploy.py) reads process environment variables or a literal mode-0600 `KEY=value` file owned by the current user. Process variables take precedence. File values have no surrounding quotes or shell expansion; do not `source` the file. Secret-bearing settings are validated, rendered in memory and sent over SSH stdin. Remote files are root-only under `/opt/netbird`. CLI failure output is suppressed to avoid leaking values. Only placeholders are used in local dry runs.

The `.env.example` files are input documentation. Deployment renders the real `dashboard.env` and `relay.env`; do not copy secret placeholders into a running stack.

## Optional HashiCorp Vault source

Authenticate the local Vault CLI through your normal method. Set `VAULT_ADDR` to your server URL, `VAULT_PATH` to a path you choose, and optionally `VAULT_MOUNT` (default `secret`). The scripts support KV v2. No address or secret path is built in.

`python3 scripts/seed-secrets.py --vault` creates a new entry with CAS=0 instead of a local file. `python3 scripts/deploy.py vm1 VM1_HOST --vault` reads it. Use the same flag for VM2 and the router. Environment variables and explicit local-file values override Vault values. Use one secret set for both relays. The seeder never prints passwords or keys. See [seed-secrets.py](scripts/seed-secrets.py).

## Optional routing peer and exit node

Keep the NetBird client off VM1. VM2 can carry relay2 and one routing peer, but private access then depends on that VM. Add independent routing peers if private-network HA is required.

1. Review `allow4` in [nbguard.nft](router/nbguard.nft). `10.10.0.0/16` is an RFC1918 example; replace it with your approved networks. The file is a template rendered by `router.py`, including the standard private 10/8 block. Never load the unrendered file directly with `nft`.
2. Confirm VM2 has routes to the target networks and their firewalls permit the intended traffic. Use masquerade in NetBird Networks if that matches your return-routing design. Infrastructure routes and application policies are your responsibility.
3. Create a single-use, short-lived setup key assigned only to a `routers` group. Supply it through `ROUTER_SETUP_KEY` in the process environment, private environment file or optional Vault entry.
4. Run `python3 router/router.py --dry-run`, then `python3 router/router.py VM2_HOST --env-file .env`. The same SSH options as deployment apply. Revoke the setup key after enrollment and remove its local copy. This installs and holds client `0.82.0`, enables forwarding and conntrack settings, and installs the guard before starting NetBird. Re-running it briefly stops the client while replacing the guard.
5. Create Networks and exact resource policies in the dashboard. Prefer split tunneling or explicit domain routes. Do not wildcard a domain containing the management or relay hostnames without testing for routing loops. Add an exit-node policy only for groups that need full internet egress.

The guard runs on **prerouting** because NetBird 0.82 injects `iifname wt0 accept` into every other forward chain. A forward-chain guard can be bypassed. The template drops VPN traffic to **169.254.0.0/16** before local or established-flow exceptions. Most clouds serve instance metadata in that range; VPN users must not reach it. It allows configured private networks, drops other non-public destinations and IPv6, and permits public destinations for domain routes or an exit node. NetBird policies must still narrow who can use those routes and ports. See [nbguard.nft](router/nbguard.nft).

The host and relay container retain their private 10/8 egress blocks. `DOCKER-USER` exempts `wt0` so routed traffic reaches the guard. Never reload the entire persistent iptables ruleset over live Docker and NetBird chains. Use individual rule changes or a planned reboot. See [host firewall](host/rules.v4) and [router installer](router/router.py).

## Access and security

- Enable **User Approval Required**. Delete the default **All → All** policy. Keep users in explicit groups such as `developers`, `operators` and `routers`. Give developers only the required resources and ports. Restrict production access to its own group.
- Local owner authentication is included. Configure SSO and MFA separately; do not assume identity-provider groups automatically become NetBird policy groups. Keep a protected owner account for recovery.
- Use one-time setup keys for servers. Do not place secrets in infrastructure variables, cloud-init, command-line arguments, version control or screenshots. Preserve all three generated keys through rebuilds. Both relays share the relay auth key.
- The configured owner password hash is reapplied on server restart. Rotate the stored password hash and redeploy; a UI-only password change is insufficient for this pinned configuration.
- Review the provider firewall and the host rules together. Set the administrator CIDR in [rules.v4](host/rules.v4). Docker-published ports also need provider-level filtering. This template supports IPv4 only.
- Protect the VM1 data volume and both static public IPs from accidental deletion using your provider's controls. VM1 refuses Docker startup without the expected mounted volume. Existing disk signatures are never reformatted. See [cloud-init](host/cloud-init.yaml).
- Back up the SQLite databases consistently, plus configuration, encryption keys and certificates. Test recovery to a replacement VM with the same volume and static public IP. Deletion protection is not a backup. Apply reviewed host changes separately on existing VMs.
- Monitor endpoint reachability, certificate expiry, CPU, network, conntrack, disk space and backup age. Logs rotate at 20 MB × 3 files per container. Review image and OS security updates before production use.

## Lessons from the POC

A leftover `NB_FORCE_RELAY=true` forced a client onto relays. Remove it after transport tests and check `netbird status -d` before tuning throughput. Use `NB_RELAY_TRANSPORT=quic` and then `ws` on test clients to prove both paths; auto mode alone proves only the winning transport.

Latency mattered more than peak bandwidth for interactive work. Measure round-trip time alongside single-stream and parallel-stream throughput. Compare direct, relayed and exit-node traffic on the actual ISP. The [write-up](docs/linkedin-post.md) records the force-relay and latency lessons from November 2026.

Check MTU when small packets work but larger transfers stall. Test path MTU and fragmentation before changing client settings. A universal best MTU is **UNVERIFIED**; this template deliberately sets none. Do not run another VPN client alongside NetBird during diagnosis. Nested VPNs change routes, DNS and MTU and can invalidate the result.

## Local validation

```sh
python3 -m py_compile scripts/deploy.py scripts/seed-secrets.py router/router.py
python3 scripts/deploy.py vm1 --dry-run
python3 scripts/deploy.py vm2 --dry-run
python3 router/router.py --dry-run
```

When Docker is installed, dry-run deployment runs `docker compose -f <rendered-file> config -q` against each stack with placeholder environment files. Without Docker it reports that the Compose check was skipped. It does not pull images or start containers. Local validation does not verify provider permissions, DNS, ACME, ISP behavior, live routing or failover. Verify those on your deployment before admitting users.
