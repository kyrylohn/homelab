#!/usr/bin/env python3
"""homelab-mcp: read-only MCP server (stdio) for a Mac mini homelab.

Runs natively on the host (not in Docker/Colima), so most tools keep working
when the container runtime is down. stdlib only, Python 3.9 compatible.

Secrets are fetched lazily through a helper command (SECRET_CMD, e.g. a thin
wrapper around the Vaultwarden/Bitwarden CLI), kept in memory only and never
returned in tool output. No tool changes any state.
"""
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request

HOME = os.path.expanduser("~")
SECRET_CMD = os.environ.get("SECRET_CMD", os.path.join(HOME, "bin/secret.sh"))
LOG_DIR = os.path.join(HOME, "Library/Logs/homelab")
BACKREST_DB = os.path.join(HOME, ".local/share/backrest/oplog.sqlite")
WATCHDOG_PAUSE = os.path.join(HOME, ".colima-watchdog-pause")
PIHOLE_URL = os.environ.get("PIHOLE_URL", "http://127.0.0.1:8081")
PIHOLE_SECRET_ITEM = os.environ.get("PIHOLE_SECRET_ITEM", "Pi-hole admin")
DOCKER = shutil.which("docker") or "/opt/homebrew/bin/docker"

PROTOCOL = "2025-03-26"
SERVER_INFO = {"name": "homelab", "version": "0.1.0"}

_secrets = {}


def log(msg):
    print("[homelab-mcp] %s" % msg, file=sys.stderr, flush=True)


# ---------------------------------------------------------------- helpers

def secret(item, field="password"):
    key = (item, field)
    if key not in _secrets:
        try:
            r = subprocess.run([SECRET_CMD, item, field], capture_output=True,
                               text=True, timeout=60, stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            raise RuntimeError("secret helper timed out: password manager down?")
        val = r.stdout.strip()
        if r.returncode != 0 or not val:
            raise RuntimeError("secret helper failed for '%s' (rc=%s): keychain locked "
                               "or password manager down?" % (item, r.returncode))
        _secrets[key] = val
    return _secrets[key]


def http(url, method="GET", headers=None, data=None, timeout=8):
    """Return (status, body_text). status 0 = connection error."""
    body = None
    if data is not None:
        body = json.dumps(data).encode()
        headers = dict(headers or {}, **{"Content-Type": "application/json"})
    req = urllib.request.Request(url, data=body, headers=headers or {}, method=method)

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **k):
            return None

    opener = urllib.request.build_opener(NoRedirect)
    try:
        with opener.open(req, timeout=timeout) as r:
            return r.status, r.read().decode(errors="replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode(errors="replace")
    except Exception as e:  # noqa: BLE001
        return 0, "%s: %s" % (e.__class__.__name__, e)


def run(cmd, timeout=10):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                           stdin=subprocess.DEVNULL)
        return r.returncode, r.stdout, r.stderr
    except subprocess.TimeoutExpired:
        return -1, "", "timeout after %ss" % timeout
    except FileNotFoundError as e:
        return -1, "", str(e)


def fmt_ts(ms):
    if not ms:
        return "-"
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ms / 1000))


REDACT = [
    (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._\-]+"), r"\1[REDACTED]"),
    (re.compile(r"(?i)((?:pass(?:word)?|token|secret|api[_-]?key|sid)[\"']?\s*[:=]\s*[\"']?)[^\s\"',}]+"),
     r"\1[REDACTED]"),
    (re.compile(r"eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]+"), "[REDACTED_JWT]"),
]
ANSI = re.compile(r"\x1b\[[0-9;]*m")


def redact(text):
    text = ANSI.sub("", text)
    for rx, rep in REDACT:
        text = rx.sub(rep, text)
    return text


# ------------------------------------------------------------------ tools

def t_homelab_status(_args):
    out = []
    # Colima: Pi-hole web through port forwarding is the real health signal
    # (containers can show "Up" while the port forward is dead)
    code, _ = http(PIHOLE_URL + "/admin/", timeout=4)
    out.append("Colima (curl 127.0.0.1:8081): %s" % (
        "OK (HTTP %s)" % code if code else "DOWN: port forwarding dead"))
    out.append("Watchdog pause file: %s" % (
        "PRESENT (watchdog paused)" if os.path.exists(WATCHDOG_PAUSE) else "absent"))
    rc, so, se = run([DOCKER, "ps", "-a", "--format", "{{.Names}}\t{{.State}}"], timeout=8)
    if rc == 0:
        rows = [l.split("\t") for l in so.strip().splitlines() if l]
        bad = [n for n, s in rows if s != "running"]
        out.append("Docker: %d/%d running%s" % (len(rows) - len(bad), len(rows),
                                                 (" - not running: " + ", ".join(bad)) if bad else ""))
    else:
        out.append("Docker: unavailable (%s)" % (se.strip() or so.strip())[:120])
    for name, url in [("Uptime Kuma", "http://127.0.0.1:3001/"),
                      ("Backrest", "http://127.0.0.1:9898/")]:
        code, _ = http(url, timeout=5)
        out.append("%s: %s" % (name, ("HTTP %s" % code) if code else "DOWN"))
    rc, so, _ = run(["launchctl", "list"], timeout=5)
    agents = []
    for line in so.splitlines():
        p = line.split("\t")
        if len(p) == 3 and p[2].startswith("com.homelab."):
            pid, ex, label = p
            agents.append("  %s pid=%s last_exit=%s" % (label, pid, ex))
    out.append("LaunchAgents:\n" + "\n".join(sorted(agents)))
    du = shutil.disk_usage("/")
    out.append("Disk /: %.1f GB free of %.1f GB" % (du.free / 1e9, du.total / 1e9))
    out.append("Load: %s" % " ".join("%.2f" % x for x in os.getloadavg()))
    return "\n".join(out)


def t_docker_containers(_args):
    rc, so, se = run([DOCKER, "ps", "-a", "--format",
                      "{{.Names}}\t{{.State}}\t{{.Status}}\t{{.Image}}"], timeout=10)
    if rc != 0:
        return "Docker unavailable: %s" % (se.strip() or so.strip())[:200]
    return "name\tstate\tstatus\timage\n" + so.strip()


BR_STATUS = {0: "unknown", 1: "pending", 2: "in progress", 3: "success", 4: "ERROR",
             5: "cancelled (system)", 6: "cancelled (user)", 7: "WARNING"}
BR_TYPE = {100: "backup", 101: "index snapshots", 102: "forget", 103: "prune",
           104: "restore", 105: "stats", 106: "hook", 107: "check", 108: "command"}


def _pb_fields(b):
    i, out = 0, {}

    def varint(i):
        r = s = 0
        while True:
            c = b[i]
            i += 1
            r |= (c & 0x7F) << s
            s += 7
            if c < 0x80:
                return r, i
    while i < len(b):
        k, i = varint(i)
        f, w = k >> 3, k & 7
        if w == 0:
            v, i = varint(i)
        elif w == 2:
            ln, i = varint(i)
            v = b[i:i + ln]
            i += ln
        elif w == 1:
            v, i = b[i:i + 8], i + 8
        elif w == 5:
            v, i = b[i:i + 4], i + 4
        else:
            break
        out.setdefault(f, v)
    return out


def t_backrest_status(args):
    limit = max(1, min(int(args.get("limit", 12)), 50))
    if not os.path.exists(BACKREST_DB):
        return "Backrest oplog not found: %s" % BACKREST_DB
    db = sqlite3.connect("file:%s?mode=ro" % BACKREST_DB, uri=True, timeout=5)
    rows = db.execute(
        "select o.operation, g.repo_id, g.plan_id from operations o "
        "join operation_groups g using(ogid) order by start_time_ms desc limit 300").fetchall()
    ops = []
    for blob, repo, plan in rows:
        f = _pb_fields(blob)
        typ = next((BR_TYPE.get(k, str(k)) for k in f if k >= 100), "?")
        msg = f.get(7, b"")
        ops.append({"type": typ, "status": BR_STATUS.get(f.get(4, 0), str(f.get(4))),
                    "start": f.get(5, 0), "end": f.get(6, 0), "repo": repo, "plan": plan,
                    "snapshot": (f.get(8, b"") or b"").decode()[:8],
                    "msg": redact(msg.decode(errors="replace"))[:120] if msg else ""})
    last_ok = next((o for o in ops if o["type"] == "backup" and o["status"] == "success"), None)
    last_bad = next((o for o in ops if o["status"] in ("ERROR", "WARNING")), None)
    nxt = sorted((o for o in ops if o["status"] == "pending"), key=lambda o: o["start"])
    out = []
    if last_ok:
        age_h = (time.time() * 1000 - last_ok["end"]) / 3.6e6
        out.append("Last successful backup: %s (%.1f h ago), snapshot %s, repo %s"
                   % (fmt_ts(last_ok["end"]), age_h, last_ok["snapshot"], last_ok["repo"]))
        if age_h > 26:
            out.append("!! Last successful backup is older than 26 h")
    else:
        out.append("!! No successful backup found in oplog")
    out.append("Last error/warning: %s" % (
        "%s %s %s %s" % (fmt_ts(last_bad["start"]), last_bad["type"], last_bad["status"], last_bad["msg"])
        if last_bad else "none in recent history"))
    out.append("Scheduled: " + ("; ".join("%s %s" % (o["type"], fmt_ts(o["start"])) for o in nxt) or "-"))
    out.append("\nRecent operations:")
    for o in [o for o in ops if o["status"] != "pending"][:limit]:
        out.append("  %s  %-15s %-9s %s/%s %s %s" % (fmt_ts(o["start"]), o["type"], o["status"],
                                                   o["repo"], o["plan"], o["snapshot"], o["msg"]))
    return "\n".join(out)


def t_pihole_summary(_args):
    pw = secret(PIHOLE_SECRET_ITEM)
    code, body = http(PIHOLE_URL + "/api/auth", "POST", data={"password": pw}, timeout=8)
    if code != 200:
        return "Pi-hole auth failed: HTTP %s" % code
    sid = json.loads(body).get("session", {}).get("sid")
    if not sid:
        return "Pi-hole auth: no session returned"
    h = {"X-FTL-SID": sid}
    try:
        _, s = http(PIHOLE_URL + "/api/stats/summary", headers=h)
        _, b = http(PIHOLE_URL + "/api/dns/blocking", headers=h)
        _, top = http(PIHOLE_URL + "/api/stats/top_domains?blocked=true&count=10", headers=h)
    finally:
        http(PIHOLE_URL + "/api/auth", "DELETE", headers=h)
    s, b, top = json.loads(s), json.loads(b), json.loads(top)
    q = s.get("queries", {})
    g = s.get("gravity", {})
    lines = [
        "Blocking: %s" % b.get("blocking"),
        "Queries: total %s, blocked %s (%.1f%%), cached %s, forwarded %s"
        % (q.get("total"), q.get("blocked"), q.get("percent_blocked") or 0,
           q.get("cached"), q.get("forwarded")),
        "Clients active: %s; unique domains: %s" % (s.get("clients", {}).get("active"),
                                                    q.get("unique_domains")),
        "Gravity: %s domains, updated %s" % (g.get("domains_being_blocked"),
                                            time.strftime("%Y-%m-%d %H:%M", time.localtime(g.get("last_update", 0)))),
        "Top blocked:",
    ]
    lines += ["  %s  %s" % (d.get("count"), d.get("domain")) for d in top.get("domains", [])]
    return "\n".join(lines)


def _log_names():
    try:
        return sorted(f[:-4] for f in os.listdir(LOG_DIR) if f.endswith(".log"))
    except OSError:
        return []


def t_log_tail(args):
    name = str(args.get("name", ""))
    lines = max(1, min(int(args.get("lines", 40)), 300))
    grep = args.get("grep")
    names = _log_names()
    if name not in names:
        return "Unknown log '%s'. Available: %s" % (name, ", ".join(names))
    path = os.path.join(LOG_DIR, name + ".log")
    with open(path, "rb") as f:
        f.seek(0, 2)
        size = f.tell()
        f.seek(max(0, size - 2_000_000))
        data = f.read().decode(errors="replace").splitlines()
    if grep:
        rx = re.compile(str(grep), re.I)
        data = [l for l in data if rx.search(l)]
    return redact("\n".join(data[-lines:])) or "(empty)"


TOOLS = {
    "homelab_status": (t_homelab_status, "Overall homelab health: Colima (via Pi-hole :8081), "
                       "watchdog pause, Docker containers, Uptime Kuma, Backrest, "
                       "com.homelab.* LaunchAgents, disk, load. Needs no secrets.",
                       {}),
    "docker_containers": (t_docker_containers, "List all Docker (Colima) containers with state.", {}),
    "backrest_status": (t_backrest_status, "Backrest/restic: last successful backup, errors, "
                        "scheduled tasks and recent operations (reads oplog read-only).",
                        {"limit": {"type": "integer", "description": "recent operations to show (default 12)"}}),
    "pihole_summary": (t_pihole_summary, "Pi-hole v6 stats: blocking state, query counts, gravity, "
                       "top blocked domains.", {}),
    "log_tail": (t_log_tail, "Tail of a homelab LaunchAgent log in ~/Library/Logs/homelab "
                 "(secrets redacted). Call with an unknown name to list logs.",
                 {"name": {"type": "string", "description": "log name without .log, e.g. backrest"},
                  "lines": {"type": "integer", "description": "default 40, max 300"},
                  "grep": {"type": "string", "description": "optional case-insensitive regex filter"}}),
}


def tool_list():
    res = []
    for name, (_, desc, props) in TOOLS.items():
        req = ["name"] if name == "log_tail" else []
        res.append({"name": name, "description": desc,
                    "inputSchema": {"type": "object", "properties": props, "required": req},
                    "annotations": {"readOnlyHint": True, "openWorldHint": False}})
    return res


# ------------------------------------------------------------ JSON-RPC

def handle(req):
    method = req.get("method")
    if method == "initialize":
        return {"protocolVersion": req.get("params", {}).get("protocolVersion", PROTOCOL),
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": SERVER_INFO,
                "instructions": "Read-only homelab status tools. Nothing here changes state."}
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": tool_list()}
    if method == "tools/call":
        p = req.get("params", {})
        name = p.get("name")
        if name not in TOOLS:
            raise KeyError("unknown tool: %s" % name)
        try:
            text = TOOLS[name][0](p.get("arguments") or {})
            return {"content": [{"type": "text", "text": text}], "isError": False}
        except Exception as e:  # noqa: BLE001
            return {"content": [{"type": "text", "text": "Error: %s" % e}], "isError": True}
    raise NotImplementedError(method)


def main():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            continue
        if "id" not in req:  # notification
            continue
        try:
            resp = {"jsonrpc": "2.0", "id": req["id"], "result": handle(req)}
        except NotImplementedError as e:
            resp = {"jsonrpc": "2.0", "id": req["id"],
                    "error": {"code": -32601, "message": "method not found: %s" % e}}
        except Exception as e:  # noqa: BLE001
            resp = {"jsonrpc": "2.0", "id": req["id"], "error": {"code": -32602, "message": str(e)}}
        sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
