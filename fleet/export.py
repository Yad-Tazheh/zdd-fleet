#!/usr/bin/env python3
"""Pack agy's task branch into a git bundle (runs as agyw inside agy-export@<slug>.service,
same sandbox as the session). The watcher only ever reads the bundle file, never agy's repo.
"""
import json
import os
import re
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from fleet.common import load_config, paths, write_json_atomic, SLUG_RE  # noqa: E402
from fleet.tokensaver import compact_with_stats, output_limit, tokensaver_enabled  # noqa: E402

BRANCH_RE = re.compile(r"^agy/issue-\d{1,7}$")
SAFE_GIT = ["-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false"]


def git(repo, *args):
    return subprocess.run(["git", "-C", repo, *SAFE_GIT, *args], capture_output=True, text=True, timeout=120)


def main(slug):
    if not SLUG_RE.match(slug):
        sys.exit("bad slug")
    cfg = load_config()
    p = paths(slug)
    req = json.load(open(os.path.join(p["session"], "export-request.json"), encoding="utf-8"))
    branch = req.get("branch", "")
    if not BRANCH_RE.match(branch):
        sys.exit("bad branch")
    os.makedirs(p["outbox"], exist_ok=True)
    status = {"branch": branch, "exists": False, "dirty": False, "bundle": ""}
    compact_before = 0
    compact_after = 0
    dirty = git(p["repo"], "status", "--porcelain")
    dirty_text = dirty.stdout.strip()
    status["dirty"] = bool(dirty_text)
    if dirty_text and tokensaver_enabled(cfg):
        summary, db, da = compact_with_stats("git status", dirty_text, limit=min(output_limit(cfg), 1500), cfg=cfg)
        status["dirty_summary"] = summary
        if db > da:
            compact_before += db
            compact_after += da
    elif dirty_text:
        status["dirty_summary"] = dirty_text[:1500]
    if git(p["repo"], "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}").returncode == 0:
        status["exists"] = True
        out = os.path.join(p["outbox"], branch.replace("/", "__") + ".bundle")
        tmp = out + ".tmp"
        r = git(p["repo"], "bundle", "create", tmp, f"refs/heads/{branch}")
        if r.returncode == 0:
            os.replace(tmp, out)
            status["bundle"] = out
        else:
            err = r.stderr
            if tokensaver_enabled(cfg):
                err, eb, ea = compact_with_stats("git bundle", err, limit=min(output_limit(cfg), 500), cfg=cfg)
                if eb > ea:
                    compact_before += eb
                    compact_after += ea
            status["error"] = err[-500:]
    if compact_before > compact_after:
        status["compact_before"] = compact_before
        status["compact_after"] = compact_after
    write_json_atomic(os.path.join(p["outbox"], "status.json"), status, mode=0o640)


if __name__ == "__main__":
    main(sys.argv[1])
