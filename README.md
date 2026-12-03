# Homelab

Self-hosted infrastructure on a single Mac mini: Docker stacks behind a Caddy reverse proxy with wildcard TLS, private by default, with selected apps published through Cloudflare Tunnel.

[![CI](https://github.com/kyrylohn/homelab/actions/workflows/ci.yml/badge.svg)](https://github.com/kyrylohn/homelab/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

> Sanitized snapshot of a private repo; domains and IPs are examples
> (`home.example.com`, `example.net`, `192.168.1.0/24`).

## Architecture

<p align="center"><img src="docs/architecture.png" alt="Homelab architecture: clients, Cloudflare Tunnel and WireGuard entry points, Caddy reverse proxy and services in Docker on a Mac mini, native backups and monitoring" width="100%"></p>

<details>
<summary>Text version</summary>

```
                         Internet
                            |
            +---------------+----------------+
            |                                |
   Cloudflare Tunnel (outbound only)    WireGuard (UDP 51820)
   + Cloudflare Access for full apps         |
            |                                |
 +----------|--------------------------------|-------------------------+
 | Mac mini (Apple Silicon, static LAN IP 192.168.1.10)                 |
 |          |                                |                          |
 |  +-------v--------------------------------v----------------------+   |
 |  | Colima (Docker)                                               |   |
 |  |                                                               |   |
 |  |  cloudflared --> Caddy :8088 (public allowlist)               |   |
 |  |              \-> Caddy :8089 (behind Cloudflare Access)       |   |
 |  |                                                               |   |
 |  |  LAN / VPN --> Caddy :443  *.home.example.com                 |   |
 |  |                 (wildcard TLS, DNS-01, no inbound 80/443)     |   |
 |  |                   |-> Vaultwarden   (secrets)                 |   |
 |  |                   |-> wg-easy       (VPN admin)               |   |
 |  |                   |-> Paperless-ngx (+ Postgres, Redis, Tika) |   |
 |  |                   |-> CouchDB       (Obsidian LiveSync)       |   |
 |  |                                                               |   |
 |  |  Pi-hole  (DNS for LAN + VPN clients)                         |   |
 |  +---------------------------------------------------------------+   |
 |                                                                      |
 |  Native (LaunchAgents):                                              |
 |    Backrest/restic  05:00 daily, pre-backup hook = DB dumps          |
 |    Uptime Kuma      monitoring + public read-only status page        |
 |    homelab-mcp      read-only MCP server for an AI agent             |
 +----------------------------------------------------------------------+
```

</details>

## Services

| Service | Purpose | Exposure |
|---|---|---|
| Caddy | Reverse proxy, wildcard TLS via DNS-01 | LAN / VPN (80/443) |
| Pi-hole | DNS and ad blocking; resolves `*.home.example.com` to the Mac | LAN / VPN (DNS), web UI on localhost |
| wg-easy | WireGuard VPN, split tunnel to the home LAN | UDP 51820; admin UI LAN / VPN |
| Vaultwarden | Password manager, holds all secrets | LAN / VPN |
| Paperless-ngx | Document management (OCR, Tika, Gotenberg) | LAN / VPN; share links via Tunnel |
| CouchDB | Obsidian LiveSync backend | LAN / VPN |
| Backrest (restic) | Scheduled encrypted backups | LAN / VPN (native, localhost) |
| Uptime Kuma | Monitoring | LAN / VPN; status page via Tunnel |
| cloudflared | Outbound tunnel to Cloudflare | Tunnel (no inbound ports) |
| Example app (`app.example.net`) | Placeholder for a full app | Tunnel + Access |
| homelab-mcp | Read-only status tools for an AI agent (stdio) | local process |

## Design decisions

- **No inbound ports from the internet.** The only published ports are DNS, HTTPS on the LAN and the WireGuard UDP port. Admin UIs and databases are bound to `127.0.0.1`; public apps go through Cloudflare Tunnel.
- **Wildcard TLS via DNS-01.** Certificates are issued without exposing 80/443, and only the wildcard name appears in certificate transparency logs. Internal names resolve only through Pi-hole.
- **Two public listeners, two trust levels.** Caddy `:8088` is a per-host allowlist (anything not listed returns 404, e.g. only the Uptime Kuma status page and Paperless share links). Caddy `:8089` serves full apps behind Cloudflare Access; `cloudflared` validates the Access JWT (`originRequest.access.required`) before traffic reaches Caddy. Neither listener is published on the host.
- **Secrets never in git.** Runtime secrets live in `.env` files (ignored by git, `.env.example` lists names only) and the master copies in Vaultwarden. Use `gitleaks` as a pre-commit hook; CI also runs it.
- **Backups follow a 3-2-1 plan, honestly incomplete.** Backrest/restic runs at 05:00; a pre-backup hook first writes consistent dumps (SQLite `.backup`, CouchDB, Pi-hole Teleporter, Caddy ACME data, Paperless export, Vaultwarden snapshot). Copies today: live data, local dump directory and the restic repository. **Off-site copy: not yet.**
- **Stateful data in named volumes.** Databases live in volumes inside the Colima VM, not on the virtiofs host mount, which is slow and fragile for SQLite/Postgres/CouchDB.
- **Hardening where cheap.** Pinned images where practical, `read_only`, `cap_drop: [ALL]`, `no-new-privileges` and memory limits on the small edge containers.
- **Health checks that tell the truth.** Containers can show "Up" while a port forward is dead, so the MCP server checks Colima through a real HTTP request to Pi-hole.

## Repo layout

```
.
├── stacks/
│   ├── caddy/         Caddyfile, Dockerfile (xcaddy + DNS provider plugin), compose
│   ├── cloudflared/   Cloudflare Tunnel connector
│   ├── pihole/        DNS
│   ├── wg-easy/       WireGuard VPN
│   ├── vaultwarden/   password manager + backup.sh
│   ├── paperless/     Paperless-ngx stack, backup.sh, sharefix/ (nginx rewrite of share links)
│   ├── obsidian/      CouchDB for Obsidian LiveSync
│   └── backrest/      pre-backup.sh hook, Dockerfile.sqlite (helper image with sqlite3)
├── mcp/               read-only MCP server (Python, stdlib only)
├── .github/workflows/ CI: shellcheck, compose config, caddy fmt, gitleaks
└── LICENSE
```

Every stack that reads environment variables ships a `.env.example`. Stacks share an external Docker network named `proxy`, so Caddy can reach them by container name.

## How to run a stack

```sh
docker network create proxy          # once
cd stacks/vaultwarden
cp .env.example .env                 # fill in real values; never commit .env
docker compose up -d
```

Start `caddy` last (`docker compose up -d --build`, it builds a custom image with the DNS plugin), then point your DNS (Pi-hole local records) at the host. Backups: run `stacks/backrest/pre-backup.sh` as the Backrest pre-backup hook and `stacks/vaultwarden/backup.sh` / `stacks/paperless/backup.sh` from a scheduler.

Not included: the CouchDB `local.d/` config, Pi-hole data and the Cloudflare-side tunnel/Access configuration (managed remotely).

## License

[MIT](LICENSE)
