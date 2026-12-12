"""Shared helpers for agy-fleet (stdlib only).

Trust model (see README, "Security walls"):
  root      -> helper.py   (approvals, integrity watchdog). Trusts nothing agyw writes.
  agyfleet  -> watcher.py  (GitHub bus, bot token). Never runs git inside agyw's repos.
  agyw      -> session.py + agy (no token, no sudo, systemd sandbox).
"""
import json
import os
import re
import stat
import subprocess
import time

CONFIG_PATH = os.environ.get("AGY_FLEET_CONFIG", "/etc/agy-fleet/fleet.json")
STATE_ROOT = os.environ.get("AGY_FLEET_STATE", "/var/lib/agy-fleet")

DEFAULTS = {
    "org": "",
    "host": "",              # host label, e.g. "worker-1" -> GitHub label "host:worker-1"
    "owner_login": "",       # the only account whose issues/comments/approvals count
    "bot_login": "",         # machine user; its fork holds agy's branches
    "model": "gemini-4-hydrogen-high",
    # models a task may ask for with a `model:<name>` label (names as printed by `agy models`)
    "models": [
        "gemini-4-hydrogen-high",
        "gemini-4-hydrogen-xhigh",
        "gemini-4-hydrogen-medium",
        "gemini-4-hydrogen-low",
        "claude-sonnet-4-6",
        "claude-opus-4-6-thinking",
        "gpt-oss-120b-medium",
    ],
    "agy_bin": "agy",
    # second worker type (install/dsh.sh adds "dsh" to workers and fills the dsh_* keys per host)
    "workers": ["agy"],          # worker types this host runs; picked per task with a `worker:<name>` label
    "dsh_bin": "/opt/agy-fleet/bin/dsh",
    "dsh_profile": "fleet",
    "dsh_provider": "",
    "dsh_model": "",
    "dsh_models": [],
    "dsh_timeout_seconds": 3 * 3600,
    "poll_seconds": 60,
    "helper_poll_seconds": 30,
    "max_retries": 3,
    "retry_backoff_minutes": [5, 15, 30],
    "approval_timeout_seconds": 6 * 3600,  # requests wait for the owner (phone), then expire
    "max_pending_approvals_per_issue": 5,
    "alert_repo": "",
    "fleet_repo": "",        # the fleet's own code repo (e.g. "<org>/zdd-fleet"): never taken as a task
    "alert_issue": 0,        # issue number for watchdog alerts (0 = log only)
    "watchdog_ignore": [],   # hooks.json paths shipped by agy itself (set per host)
    "inaccessible_paths": [],  # hidden from agy by systemd (host specific)
    "tokensaver": True,
    "terse": True,
    "prefix": True,
    "output_limit": 4000,
}

SLUG_RE = re.compile(r"^[A-Za-z0-9._-]{1,100}$")


def load_config(path=None):
    from fleet.tokensaver import parse_bool, parse_int

    cfg = dict(DEFAULTS)
    p = path or CONFIG_PATH
    if os.path.exists(p):
        with open(p, encoding="utf-8") as f:
            cfg.update(json.load(f))
    if os.environ.get("FLEET_TOKENSAVER"):
        cfg["tokensaver"] = parse_bool(os.environ["FLEET_TOKENSAVER"], cfg["tokensaver"])
    if os.environ.get("FLEET_TERSE"):
        cfg["terse"] = parse_bool(os.environ["FLEET_TERSE"], cfg["terse"])
    if os.environ.get("FLEET_PREFIX"):
        cfg["prefix"] = parse_bool(os.environ["FLEET_PREFIX"], cfg["prefix"])
    if os.environ.get("FLEET_OUTPUT_LIMIT"):
        cfg["output_limit"] = parse_int(os.environ["FLEET_OUTPUT_LIMIT"], cfg["output_limit"])
    return cfg


def slug_for(repo_full):
    """'my-org/my-repo' -> 'my-org__my-repo' (safe for paths and unit names)."""
    owner, name = repo_full.split("/", 1)
    slug = f"{owner}__{name}"
    if not SLUG_RE.match(slug):
        raise ValueError(f"unsafe repo name: {repo_full!r}")
    return slug


def paths(slug=None, root=None):
    r = root or STATE_ROOT
    p = {
        "root": r,
        "paused": os.path.join(r, "PAUSED"),
        "requests_in": os.path.join(r, "requests-in"),   # agyw drops requests (1733)
        "requests": os.path.join(r, "requests"),         # root-only spool (0700)
        "results": os.path.join(r, "results"),           # root writes, agyfleet reads
        "watcher_state": os.path.join(r, "watcher", "state.json"),
        "mirror_root": os.path.join(r, "mirror"),
    }
    if slug:
        p.update({
            "ws": os.path.join(r, "ws", slug),                 # agy workspace (cwd)
            "repo": os.path.join(r, "ws", slug, "repo"),       # agy's checkout
            "session": os.path.join(r, "sessions", slug),      # bus files
            "inbox": os.path.join(r, "sessions", slug, "inbox.jsonl"),
            "cursor": os.path.join(r, "sessions", slug, "cursor"),
            "results_log": os.path.join(r, "sessions", slug, "results.jsonl"),
            "live": os.path.join(r, "sessions", slug, "live.log"),
            "raw": os.path.join(r, "sessions", slug, "raw.jsonl"),
            "conversation": os.path.join(r, "sessions", slug, "conversation.txt"),
            "current": os.path.join(r, "sessions", slug, "current.json"),
            "outbox": os.path.join(r, "outbox", slug),
            "drop": os.path.join(r, "requests-in", slug),     # this session's request drop
            "mirror": os.path.join(r, "mirror", slug),
        })
    return p


def run(argv, check=True, env=None, cwd=None, timeout=300, input_text=None):
    """subprocess with an argument list only (never shell=True)."""
    if isinstance(argv, str):
        raise TypeError("pass a list, not a shell string")
    res = subprocess.run(argv, capture_output=True, text=True, env=env, cwd=cwd,
                         timeout=timeout, input=input_text)
    if check and res.returncode != 0:
        raise RuntimeError(f"{argv[0]} failed ({res.returncode}): {res.stderr.strip()[:500]}")
    return res


def read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def write_json_atomic(path, data, mode=0o640):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.tmp{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1, sort_keys=True)
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def append_jsonl(path, obj):
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(obj, ensure_ascii=False) + "\n")


def log(component, msg):
    print(f"{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())} [{component}] {msg}", flush=True)


# Every comment the fleet posts ends with this marker. When the fleet uses the owner's own
# account (same-account mode), it is how the watcher tells its own posts from the owner's.
MARK = "<!-- agy-fleet -->"


def same_account(cfg):
    """True when the fleet posts as the owner (no separate bot): no fork, push to the org repo."""
    return not cfg.get("bot_login") or cfg["bot_login"].lower() == cfg["owner_login"].lower()


def safe_read(path, limit=4 * 1024 * 1024):
    """Read a file agy could have swapped: no symlinks, no FIFOs/devices (O_NONBLOCK + fstat),
    bounded size. Returns bytes, or None if missing / not a regular file / too big."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > limit:
            return None
        chunks, left = [], limit + 1
        while left > 0:
            b = os.read(fd, min(left, 1 << 20))
            if not b:
                break
            chunks.append(b)
            left -= len(b)
        data = b"".join(chunks)
        return data if len(data) <= limit else None
    finally:
        os.close(fd)


def safe_json(path, default=None, limit=1024 * 1024):
    raw = safe_read(path, limit)
    try:
        return json.loads(raw.decode("utf-8")) if raw is not None else default
    except (ValueError, UnicodeDecodeError):
        return default


def fence(text, limit=6000):
    """Wrap untrusted text in a 4-backtick fence that it cannot break out of."""
    text = (text or "")[-limit:]
    text = re.sub(r"`{4,}", lambda m: " ".join(m.group(0)), text)
    return f"````text\n{text}\n````"


# ---- task body parsing (issue bodies written by the owner via boss scripts) ----

WAITS_RE = re.compile(r"^\s*waits-for:\s*((?:[\w.-]+/[\w.-]+)?#\d+)\s*$", re.M | re.I)
PREAPPROVED_RE = re.compile(r"^\s*pre-approved:\s*`(.+)`\s*$", re.M | re.I)


def parse_waits_for(body, default_repo):
    out = []
    for ref in WAITS_RE.findall(body or ""):
        repo, num = ref.split("#")
        out.append((repo or default_repo, int(num)))
    return out


def parse_preapproved(body):
    return [c.strip() for c in PREAPPROVED_RE.findall(body or "")]
