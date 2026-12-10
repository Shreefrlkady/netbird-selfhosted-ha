Our team VPN kept dying on home internet. The ISPs' deep packet inspection was killing the tunnels. So I designed a replacement: self-hosted NetBird on two small cloud VMs.

How it's built and what I learned:

1. Prove it on the real network first
Before any design I put up one throwaway test VM and connected from the ISPs that were giving us trouble. NetBird passed DPI over QUIC on UDP 443 and over WebSocket on TCP 443. That test decided the tool.

2. Three ways through
Clients try direct peer-to-peer WireGuard first, through hole punching with no inbound port opened. If that fails, they fall back to a relay over QUIC, and WebSocket is the last resort. Users never pick a mode.

3. HA that fits the free edition
In the community edition the management server is a single instance (active-active is paid). Relays aren't limited, though. So it's two VMs in different zones. VM 1 runs management, signal, dashboard and relay 1. VM 2 runs relay 2. Clients fail over between relays, and open tunnels keep working if management goes down. Recovery is a cloud-init rebuild, a separate data volume and a static IP.

4. Not on Kubernetes, on purpose
The VPN must not depend on the cluster it's used to fix. Plain Linux VMs with Docker Compose, on any cloud or VPS, all as code.

5. One routing peer, locked down
VM 2 is also the routing peer and the exit node, so all traffic leaves from one static IP that services can allowlist. Guardrails:
→ Cloud metadata (169.254.0.0/16) is dropped, so a VPN user can never read the VM's instance credentials.
→ Routed traffic is allowlisted: our private ranges plus internet egress. Everything else is dropped.
→ NetBird adds its own accept rules to every forward chain, so the guard runs in nftables prerouting, before them.

6. Access by group, never all-to-all
The policy model: SSO login plus admin approval, developers reach dev networks on a short list of ports, and only DevOps reaches prod. Setup keys are single use and every secret lives in Vault.

7. The surprises
→ One laptop was slow and stuck on the relay. A "force relay" flag left over from the POC was the cause. Removing it brought back direct P2P.
→ Latency through the exit node hurt more than bandwidth did. Measure round-trip time, not only Mbit/s.
→ Add monitoring before real users arrive. Blackbox probes on the public endpoints feed the on-call alerts.

Next: Keycloak with MFA in front of the login.

What do you use for team access when the network fights back?

#NetBird #WireGuard #ZeroTrust #DevOps #Networking #InfrastructureAsCode #CloudSecurity
