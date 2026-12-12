#!/usr/bin/env python3
"""agy Stop hook (runs as agyw). A NUDGE only: the watcher checks git state itself.

If the turn ended normally with uncommitted changes in ./repo, ask agy once to commit.
"""
import json
import os
import subprocess
import sys


def decide(payload, repo):
    if payload.get("terminationReason") != "NO_TOOL_CALL" or payload.get("continuationActive"):
        return {}
    try:
        st = subprocess.run(["git", "-C", repo, "status", "--porcelain"], capture_output=True,
                            text=True, timeout=20)
    except Exception:
        return {}
    if st.returncode == 0 and st.stdout.strip():
        return {"decision": "continue", "reason": (
            "You have uncommitted changes in ./repo. Commit them on your task branch with a clear "
            "message (do not push, you have no credentials), then end your turn with your summary.")}
    return {}


def main():
    try:
        payload = json.load(sys.stdin)
        here = os.getcwd()
        ws = os.path.dirname(here) if os.path.basename(here) == ".agents" else (payload.get("cwd") or here)
        out = decide(payload, os.path.join(ws, "repo"))
    except Exception:
        out = {}
    print(json.dumps(out))


if __name__ == "__main__":
    main()
