# homelab-mcp

A read-only [MCP](https://modelcontextprotocol.io) server (stdio) that lets an AI agent
inspect the state of the homelab without being able to change anything.

- Python 3.9, standard library only (no dependencies to install).
- Runs natively on the host, not in Docker/Colima, so most tools keep working while the
  container runtime is down.
- Every tool is advertised with `readOnlyHint: true`; none of them writes, restarts or
  deletes anything.

| Tool | What it reads |
|---|---|
| `homelab_status` | Colima health (via the Pi-hole web port forward), watchdog pause file, Docker container counts, Uptime Kuma, Backrest, `com.homelab.*` LaunchAgents, disk, load |
| `docker_containers` | `docker ps -a` (name, state, status, image) |
| `backrest_status` | Backrest operation log (SQLite, opened read-only): last successful backup, errors, scheduled runs; warns if the last good backup is older than 26 h |
| `pihole_summary` | Pi-hole v6 API stats: blocking state, query counts, gravity, top blocked domains (the API session is logged out after use) |
| `log_tail` | Tail of `~/Library/Logs/homelab/*.log` with secrets redacted |

## Secrets

Credentials (currently only the Pi-hole admin password) are fetched lazily at call time
through a helper command, kept in memory and never returned in tool output. Log output is
passed through a redaction filter (bearer tokens, `password=`/`token=`/`api_key=` pairs,
JWTs).

| Variable | Default | Meaning |
|---|---|---|
| `SECRET_CMD` | `$HOME/bin/secret.sh` | Executable called as `SECRET_CMD "<item>" [field]`; must print the secret on stdout (for example a wrapper around the Bitwarden/Vaultwarden CLI) |
| `PIHOLE_SECRET_ITEM` | `Pi-hole admin` | Name of the password-manager item holding the Pi-hole password |
| `PIHOLE_URL` | `http://127.0.0.1:8081` | Pi-hole web/API endpoint |

## Register with an MCP client

Example `.mcp.json`:

```json
{
  "mcpServers": {
    "homelab": {
      "type": "stdio",
      "command": "/usr/bin/python3",
      "args": ["-I", "/Users/admin/src/homelab/mcp/server.py"]
    }
  }
}
```

## Quick manual test

```sh
printf '%s\n' '{"jsonrpc":"2.0","id":1,"method":"tools/list"}' | python3 -I mcp/server.py
```
