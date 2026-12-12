#!/usr/bin/env python3
"""agy PostToolUse hook (runs as agyw). Appends each tool call to the session's tool audit.

UNTRUSTED: agyw can edit this file. The trusted record is the helper's root audit log
(approved commands) plus the watcher's GitHub comments.
"""
import json
import os
import sys
import time

STATE_ROOT = os.environ.get("AGY_FLEET_STATE", "/var/lib/agy-fleet")


def main():
    try:
        p = json.load(sys.stdin)
        here = os.getcwd()
        ws = os.path.dirname(here) if os.path.basename(here) == ".agents" else (p.get("cwd") or here)
        slug = os.path.basename(os.path.normpath(ws))
        tc = p.get("toolCall") or {}
        rec = {"ts": int(time.time()), "tool": tc.get("name"), "args": tc.get("args"),
               "error": p.get("error", "")}
        with open(os.path.join(STATE_ROOT, "sessions", slug, "tool-audit.jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False)[:4000] + "\n")
    except Exception:
        pass
    print("{}")


if __name__ == "__main__":
    main()
