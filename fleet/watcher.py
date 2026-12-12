#!/usr/bin/env python3
"""agy-fleet watcher (runs as agyfleet, holds the bot's GitHub login).

GitHub is the bus:
  task      = issue in the org, labels agy-task + host:<host>, written by the owner
  follow-up = owner comment on that issue or on agy's PR
  work      = PR from the bot's fork, "Closes #N"
The watcher never runs git inside agyw's repo: agy's branch arrives as a bundle.
"""
import json
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from fleet.common import (load_config, paths, slug_for, run, read_json, write_json_atomic,  # noqa: E402
                          append_jsonl, log, fence, parse_waits_for, safe_read, safe_json,
                          MARK, same_account)
from fleet.tokensaver import (compact_output, compact_with_stats, output_limit,  # noqa: E402
                              prefix_enabled, saved_line, stable_prefix, terse_rules,
                              tokensaver_enabled)
import shutil

CMD_RE = re.compile(r"^\s*/(approve|reject)\b", re.I)
MAX_BUNDLE = 200 * 1024 * 1024
LESSONS_PATH = ".agents/LESSONS.md"   # short, boss-written (boss/fleet-lesson.sh); read from the default branch
LESSONS_MAX = 2000                    # characters put into a task message
SESSION_TIMEOUT = 4 * 3600   # a sent message with no result after this is treated as lost
# agy's text is posted by the same bot account as the helper's approval cards: defuse look-alikes
FAKE_CARD_RE = re.compile(r"/(approve|reject)\b|🔐|approval\s*#", re.I)


NOISE_RE = re.compile(r"^\s*(\(Reading database|\d+%|(Get|Hit|Ign):\d+ |Selecting previously|Preparing to unpack|"
                      r"Unpacking |Processing triggers|Reading package lists|Building dependency tree|"
                      r"Reading state information)")


def trim_output(text, exit_code=0):
    """Shorten command output before it is fed to agy: drop progress noise, keep the tail.
    A failed command keeps more lines, since the error is what agy needs."""
    keep, cap = (12, 1200) if exit_code == 0 else (40, 3000)
    lines = [ln.rstrip() for ln in str(text).replace("\r", "\n").split("\n")]
    lines = [ln for ln in lines if ln and not NOISE_RE.match(ln)]
    cut = len(lines) - keep
    out = "\n".join(lines[-keep:])[-cap:]
    return (f"[{cut} earlier lines left out]\n" if cut > 0 else "") + out


def usage_line(res, t):
    """This turn's token use and the task's running total (numbers come from the session: untrusted)."""
    def num(v):
        return v if isinstance(v, int) and not isinstance(v, bool) and 0 <= v < 10**10 else 0
    tok, steps, tools = num(res.get("tokens")), num(res.get("steps")), num(res.get("tools"))
    t["tokens"] = num(t.get("tokens")) + tok
    t["turns"] = num(t.get("turns")) + 1
    line = (f"📊 this turn: {tok:,} tokens, {steps} steps, {tools} tool calls. "
            f"Task total: {t['tokens']:,} tokens over {t['turns']} turn(s).")
    before = num(res.get("compact_before")) + num(t.pop("turn_compact_before", 0))
    after = min(before, num(res.get("compact_after")) + num(t.pop("turn_compact_after", 0)))
    saved_note = saved_line(before, after)
    if saved_note:
        t["saved_chars"] = num(t.get("saved_chars")) + (before - after)
        line += f"\n{saved_note}"
    return line


def pick_model(labels, cfg, worker="agy"):
    """Model asked for with a `model:<name>` label, if it is on the host's allow-list; else ""."""
    allowed = cfg.get("dsh_models" if worker == "dsh" else "models") or []
    for lb in labels or []:
        name = lb.get("name") if isinstance(lb, dict) else lb
        if isinstance(name, str) and name.startswith("model:"):
            want = name[len("model:"):].strip()
            if want in allowed:
                return want
            log("watcher", f"ignoring label {name!r}: not an allowed model")
    return ""


def label_names(labels):
    return [lb.get("name") if isinstance(lb, dict) else lb for lb in labels or []]


def pick_worker(labels):
    """Worker asked for with a `worker:<name>` label; agy when there is none."""
    for name in label_names(labels):
        if isinstance(name, str) and name.startswith("worker:"):
            return name[len("worker:"):].strip().lower()
    return "agy"


def neutralise(text):
    return FAKE_CARD_RE.sub(lambda m: m.group(0).replace("/", "∕").replace("#", "＃").replace("🔐", "[lock]"), text)


class GH:
    """Thin gh wrapper; tests replace .call."""

    def __init__(self, cfg):
        self.cfg = cfg

    def call(self, argv, input_text=None, check=True):
        return run(["gh", *argv], input_text=input_text, check=check, timeout=90)

    def api(self, path, method="GET", data=None):
        argv = ["api", "-X", method, path]
        if data is not None:
            argv += ["--input", "-"]
        r = self.call(argv, input_text=json.dumps(data) if data is not None else None)
        return json.loads(r.stdout) if r.stdout.strip() else None

    def search_tasks(self):
        r = self.call(["search", "issues", "--owner", self.cfg["org"], "--label", "agy-task",
                       "--label", f"host:{self.cfg['host']}", "--state", "open", "--limit", "50",
                       "--json", "number,repository,title,body,url,author,labels"])
        return json.loads(r.stdout or "[]")

    def comments(self, repo, number):
        """All comments, oldest first (paged: long threads must not hide new approvals)."""
        out, page = [], 1
        while page <= 50:
            got = self.api(f"repos/{repo}/issues/{number}/comments?per_page=100&page={page}") or []
            out += got
            if len(got) < 100:
                break
            page += 1
        return out

    def comment(self, repo, number, body):
        return self.api(f"repos/{repo}/issues/{number}/comments", "POST", {"body": f"{body}\n\n{MARK}"})

    def add_labels(self, repo, number, labels):
        return self.api(f"repos/{repo}/issues/{number}/labels", "POST", {"labels": labels})

    def issue(self, repo, number):
        return self.api(f"repos/{repo}/issues/{number}")

    def default_branch(self, repo):
        return self.api(f"repos/{repo}")["default_branch"]

    def push_owner(self, repo):
        """Account that holds agy's branches: the org itself (same-account mode) or the bot's fork."""
        return repo.split("/", 1)[0] if same_account(self.cfg) else self.cfg["bot_login"]

    def ensure_fork(self, repo):
        if same_account(self.cfg):
            return repo                      # branches go straight to the org repo
        self.call(["repo", "fork", repo, "--clone=false", "--default-branch-only"], check=False)
        return f"{self.cfg['bot_login']}/{repo.split('/', 1)[1]}"

    def find_pr(self, repo, branch):
        head = f"{self.push_owner(repo)}:{branch}"
        prs = self.api(f"repos/{repo}/pulls?state=open&head={head}") or []
        return prs[0]["number"] if prs else 0

    def create_pr(self, repo, branch, base, title, body):
        pr = self.api(f"repos/{repo}/pulls", "POST", {
            "title": title, "head": f"{self.push_owner(repo)}:{branch}", "base": base, "body": body})
        return pr["number"]


class Watcher:
    def __init__(self, cfg, gh=None, root=None, system=None, git=None):
        self.cfg = cfg
        self.gh = gh or GH(cfg)
        self.p = paths(root=root)
        self.root = root
        self.system = system or self._system
        self.git = git or self._git
        self.state = read_json(self.p["watcher_state"], None) or {"tasks": {}, "slugs": {}, "results_seen": []}

    # ---- side effects that tests replace ----
    def _system(self, kind, slug):
        """kind: 'session' | 'export'. Only the root-owned fleet-unit wrapper is allowed via sudo."""
        return run(["sudo", "-n", "/opt/agy-fleet/bin/fleet-unit", "start", kind, slug], check=False, timeout=900)

    def ensure_dirs(self, slug):
        sp = paths(slug, self.root)
        for d in (sp["ws"], sp["session"], sp["outbox"], sp["drop"]):
            os.makedirs(d, exist_ok=True)
            try:
                shutil.chown(d, group="agyshare")   # requests-in has no setgid: set the group here
                os.chmod(d, 0o2770)                 # agyw (group agyshare) can write
            except (OSError, LookupError, AttributeError):
                pass

    def _git(self, mirror, *args):
        return run(["git", "-C", mirror, "-c", "core.hooksPath=/dev/null", "-c", "transfer.fsckObjects=true", *args],
                   check=False, timeout=300)

    def save(self):
        write_json_atomic(self.p["watcher_state"], self.state, mode=0o600)

    # ---- helpers ----
    def who(self, t):
        return f"{'dsh' if (t or {}).get('worker') == 'dsh' else 'agy'}@{self.cfg['host']}"

    def _record_compaction(self, t, before, after):
        if t is not None and isinstance(before, int) and isinstance(after, int) and before > after >= 0:
            t["turn_compact_before"] = t.get("turn_compact_before", 0) + before
            t["turn_compact_after"] = t.get("turn_compact_after", 0) + after

    def slug_state(self, slug):
        return self.state["slugs"].setdefault(slug, {"pending": None, "sent_at": 0, "results_seen": 0, "queue": []})

    def enqueue(self, slug, key, kind, text, front=False, not_before=0, fresh=False, model=""):
        # fresh: start this message in a new agy conversation (a new task must not pay for old ones)
        item = {"key": key, "kind": kind, "text": text, "not_before": not_before, "fresh": fresh, "model": model}
        q = self.slug_state(slug)["queue"]
        q.insert(0, item) if front else q.append(item)

    def results_count(self, slug):
        raw = safe_read(paths(slug, self.root)["results_log"], 64 * 1024 * 1024)
        return raw.count(b"\n") if raw else 0

    def last_result(self, slug):
        raw = safe_read(paths(slug, self.root)["results_log"], 64 * 1024 * 1024) or b""
        try:
            return json.loads(raw.decode("utf-8", "replace").splitlines()[-1])
        except (ValueError, IndexError):
            return {"status": "ERROR", "error": "unreadable result line"}

    # ---- discovery ----
    def discover(self):
        owner = self.cfg["owner_login"].lower()
        for it in self.gh.search_tasks():
            repo = it["repository"]["nameWithOwner"]
            key = f"{repo}#{it['number']}"
            if key in self.state["tasks"]:
                continue
            own = {f"{self.cfg['org']}/{n}".lower() for n in ("agy-fleet", "zdd-fleet") if self.cfg.get("org")}
            if self.cfg.get("fleet_repo"):
                own.add(self.cfg["fleet_repo"].lower())
            if repo.lower() in own:
                log("watcher", f"ignoring {key}: the fleet does not work on its own code")
                self.state["tasks"][key] = {"status": "ignored"}
                continue
            if any((lb.get("name") if isinstance(lb, dict) else lb) == "agy-taken" for lb in it.get("labels") or []):
                log("watcher", f"ignoring {key}: already agy-taken but not in my state (lost state?)")
                self.state["tasks"][key] = {"status": "ignored"}
                continue
            if (it.get("author") or {}).get("login", "").lower() != owner:
                log("watcher", f"ignoring {key}: not written by the owner")
                self.state["tasks"][key] = {"status": "ignored"}
                continue
            worker = pick_worker(it.get("labels"))
            if worker not in (self.cfg.get("workers") or ["agy"]):
                log("watcher", f"refusing {key}: worker {worker!r} is not set up on this host")
                self.state["tasks"][key] = {"status": "ignored"}
                self.gh.comment(repo, it["number"], f"❌ host `{self.cfg['host']}` has no `{worker[:20]}` worker. "
                                                    "Fix the `worker:` label and file the task again.")
                self.gh.add_labels(repo, it["number"], ["agy-failed"])
                continue
            self.state["tasks"][key] = {"repo": repo, "issue": it["number"], "title": it["title"],
                                        "body": it.get("body") or "", "status": "new", "retries": 0,
                                        "last_comment_id": 0, "pr": 0, "slug": slug_for(repo),
                                        "branch": f"agy/issue-{it['number']}",
                                        "worker": worker,
                                        "model": pick_model(it.get("labels"), self.cfg, worker)}
            log("watcher", f"new task {key}")

    def waits_ok(self, t):
        for repo, num in parse_waits_for(t["body"], t["repo"]):
            iss = self.gh.issue(repo, num)
            if iss.get("state") != "closed":
                return False
            if iss.get("pull_request") and not (iss["pull_request"].get("merged_at")):
                return False
        return True

    def pickup(self, key, t):
        if not self.waits_ok(t):
            return
        repo, slug = t["repo"], t["slug"]
        t["base"] = self.gh.default_branch(repo)
        self.gh.ensure_fork(repo)
        self.ensure_mirror(slug, repo)
        existing = self.gh.comments(repo, t["issue"])   # earlier comments are context, not follow-ups
        t["last_comment_id"] = max([c["id"] for c in existing] or [0])
        self.gh.add_labels(repo, t["issue"], ["agy-taken"])
        self.gh.comment(repo, t["issue"], f"🤖 {self.who(t)} picked this up on branch `{t['branch']}`.")
        task_meta = (f"Task from issue {repo}#{t['issue']}: {t['title']}\n"
                     f"Branch: {t['branch']} (create it from origin/{t['base']} if missing)")
        lessons_text = self.lessons(slug, t["base"]).strip()
        if prefix_enabled(self.cfg):
            text = stable_prefix({
                "rules": "Follow the fleet rules. End with a short summary.",
                "terse": terse_rules(self.cfg),
                "lessons": lessons_text,
                "task": task_meta,
                "body": t["body"],
            })
        else:
            parts = [task_meta, t["body"], lessons_text, "Follow the fleet rules. End with a short summary."]
            text = "\n\n".join(p for p in parts if p and p.strip())
        default = self.cfg.get("dsh_model", "") if t.get("worker") == "dsh" else self.cfg["model"]
        self.enqueue(slug, key, "task", text, fresh=True, model=t.get("model") or default)
        t["status"] = "queued"

    def lessons(self, slug, base):
        """The repo's lessons file from the default branch, put into the task message so a worker that
        starts with an empty conversation still knows what earlier tasks taught. Costs no extra step."""
        res = self.git(paths(slug, self.root)["mirror"], "show", f"refs/heads/{base}:{LESSONS_PATH}")
        body = (getattr(res, "stdout", "") or "").strip() if getattr(res, "returncode", 1) == 0 else ""
        if not body:
            return ""
        if len(body) > LESSONS_MAX:
            body = body[-LESSONS_MAX:].split("\n", 1)[-1]        # keep the newest lines, whole
        return f"Lessons from earlier tasks in this repo ({LESSONS_PATH}, do not edit it):\n{body}\n\n"

    def ensure_mirror(self, slug, repo):
        m = paths(slug, self.root)["mirror"]
        if not os.path.isdir(m):
            run(["git", "clone", "--bare", "-c", "core.sharedRepository=group",
                 f"https://github.com/{repo}.git", m], timeout=600)
            target = repo if same_account(self.cfg) else f"{self.cfg['bot_login']}/{repo.split('/', 1)[1]}"
            fork = f"https://github.com/{target}.git"      # remote "fork" = where agy's branches go
            self.git(m, "remote", "add", "fork", fork)
        self.git(m, "fetch", "--prune", "origin", "+refs/heads/*:refs/heads/*")

    # ---- follow-ups and approval results ----
    def collect_followups(self):
        owner = self.cfg["owner_login"].lower()
        for key, t in self.state["tasks"].items():
            if t.get("status") not in ("queued", "sent", "done"):
                continue
            try:
                self._followups(key, t, owner)
            except Exception as e:      # a deleted repo or lost access must not stall every task
                log("watcher", f"follow-ups for {key} failed: {e}")

    def _followups(self, key, t, owner):
        numbers = [t["issue"]] + ([t["pr"]] if t.get("pr") else [])
        for num in numbers:
            for c in self.gh.comments(t["repo"], num):
                if c["id"] <= t["last_comment_id"]:
                    continue
                t["last_comment_id"] = max(t["last_comment_id"], c["id"])
                body = c.get("body") or ""
                if (c.get("user") or {}).get("login", "").lower() != owner or CMD_RE.match(body) or MARK in body:
                    continue
                self.enqueue(t["slug"], key, "followup",
                             f"Follow-up from the owner on {t['repo']}#{num} (branch {t['branch']}):\n{c['body']}")
        iss = self.gh.issue(t["repo"], t["issue"])
        if iss.get("state") == "closed":
            t["status"] = "closed"

    def collect_approval_results(self):
        d = self.p["results"]
        if not os.path.isdir(d):
            return
        for name in sorted(os.listdir(d)):
            if not name.endswith(".json") or name in self.state["results_seen"]:
                continue
            r = read_json(os.path.join(d, name), {})
            self.state["results_seen"].append(name)
            slug = r.get("slug")
            if not slug:
                continue
            key = f"{r.get('repo')}#{r.get('issue')}"
            cmds = "\n".join(str(c) for c in (r.get("cmds") or []))
            if r.get("outcome") == "ran":
                raw_out = r.get("output", "")
                t = self.state["tasks"].get(key)
                if tokensaver_enabled(self.cfg):
                    compacted, b, a = compact_with_stats(cmds, raw_out, cfg=self.cfg)
                    self._record_compaction(t, b, a)
                    shown_out = trim_output(compacted, r["exit"])
                else:
                    shown_out = trim_output(raw_out, r["exit"])
                text = (f"Approval #{r['id']} was approved and run as root.\nCommands:\n{cmds}\n"
                        f"Exit code: {r['exit']}\nOutput (tail):\n{shown_out}")
            else:
                text = (f"Your server request was {r.get('outcome')}.\nCommands:\n{cmds}\n"
                        "Do not run it; adjust your plan.")
            self.enqueue(slug, key, "approval", text)

    # ---- sending and results ----
    def send_next(self, slug):
        s = self.slug_state(slug)
        now = time.time()
        for i, item in enumerate(s["queue"]):
            if item.get("not_before", 0) <= now:
                s["queue"].pop(i)
                break
        else:
            return
        t = self.state["tasks"].get(item["key"], {})
        sp = paths(slug, self.root)
        self.ensure_dirs(slug)
        write_json_atomic(sp["current"], {"repo": t.get("repo"), "issue": t.get("issue"),
                                          "branch": t.get("branch")}, mode=0o644)
        if t.get("slug"):
            self.ensure_mirror(slug, t["repo"])
        self.system("session", slug)
        # "fresh" is used once: a retry of the same task continues in the conversation it started
        append_jsonl(sp["inbox"], {"event": "user", "message": {"role": "user", "content": item["text"]},
                                   "fresh": bool(item.pop("fresh", False)), "model": item.get("model") or "",
                                   # every message of a task goes to that task's worker (follow-ups too)
                                   "worker": "dsh" if t.get("worker") == "dsh" else "agy"})
        s["pending"], s["pending_item"], s["sent_at"] = item["key"], item, now
        s["current"] = item["key"]          # the helper maps this slug's requests to this task
        s["results_seen"] = self.results_count(slug)
        if t:
            t["status"] = "sent"
        log("watcher", f"{slug}: sent {item['kind']} for {item['key']}")

    def check_pending(self, slug):
        s = self.slug_state(slug)
        if not s["pending"]:
            return
        if self.results_count(slug) <= s["results_seen"]:
            if time.time() - s["sent_at"] > SESSION_TIMEOUT:
                self.retry_or_fail(slug, s, "no result within 4h")
            return
        res = self.last_result(slug)
        if res.get("status") == "ERROR":
            # agy can fail on its last model call AFTER committing the work: keep that work instead
            # of paying for the whole task again
            t = self.state["tasks"].get(s["pending"])
            pushed = self.export_and_push(slug, t) if t and t.get("branch") else {}
            if pushed.get("new"):
                self.finish(slug, s, res, pushed, res.get("error") or "worker error")
                return
            self.retry_or_fail(slug, s, res.get("error") or "worker error")
            return
        self.finish(slug, s, res)

    def retry_or_fail(self, slug, s, why):
        key, item = s["pending"], s["pending_item"]
        t = self.state["tasks"].get(key, {})
        t["retries"] = t.get("retries", 0) + 1
        s["pending"] = None
        if t["retries"] <= self.cfg["max_retries"]:
            mins = self.cfg["retry_backoff_minutes"][min(t["retries"], len(self.cfg["retry_backoff_minutes"])) - 1]
            item["not_before"] = time.time() + mins * 60
            s["queue"].insert(0, item)
            log("watcher", f"{slug}: {why}; retry {t['retries']} in {mins} min")
        else:
            t["status"] = "failed"
            shown_why = compact_output("", why, limit=min(output_limit(self.cfg), 1500), cfg=self.cfg) if tokensaver_enabled(self.cfg) else why
            self.gh.comment(t["repo"], t["issue"], f"❌ {self.who(t)} gave up after "
                                                   f"{self.cfg['max_retries']} retries.\n\n{fence(shown_why, 1500)}")
            self.gh.add_labels(t["repo"], t["issue"], ["agy-failed"])

    def finish(self, slug, s, res, pushed=None, error=""):
        key = s["pending"]
        s["pending"] = None
        t = self.state["tasks"].get(key)
        if not t:
            return
        t["retries"] = 0
        t["status"] = "done"
        if pushed is None:
            pushed = self.export_and_push(slug, t)
        raw_summary = (res.get("response") or "").strip()
        if raw_summary and tokensaver_enabled(self.cfg):
            raw_summary, sb, sa = compact_with_stats("", raw_summary, cfg=self.cfg)
            self._record_compaction(t, sb, sa)
        summary = neutralise(raw_summary[:6000]) or "(no summary)"
        head = "finished a turn"
        if error:
            head = "committed work, then its turn ended with an error (not retried: check that the work is complete)"
            log("watcher", f"{slug}: {error[:200]}; new commits kept, no retry")
        body = (f"🤖 **{self.who(t)}** {head}. Its summary (untrusted, shown as text):"
                f"\n\n{fence(summary)}")
        if error:
            shown_err = error
            if tokensaver_enabled(self.cfg):
                shown_err, eb, ea = compact_with_stats("", shown_err, limit=min(output_limit(self.cfg), 1500), cfg=self.cfg)
                self._record_compaction(t, eb, ea)
            body += f"\n\n⚠️ error:\n\n{fence(neutralise(shown_err[:600]))}"
        if pushed.get("note"):
            body += f"\n\n{pushed['note']}"
        body += f"\n\n{usage_line(res, t)}"
        target = t["pr"] or t["issue"]
        self.gh.comment(t["repo"], target, body)

    def export_and_push(self, slug, t):
        sp = paths(slug, self.root)
        write_json_atomic(os.path.join(sp["session"], "export-request.json"), {"branch": t["branch"]}, mode=0o644)
        status_path = os.path.join(sp["outbox"], "status.json")
        bundle = os.path.join(sp["outbox"], t["branch"].replace("/", "__") + ".bundle")   # our path, not agy's
        for old in (status_path, bundle):
            try:
                os.unlink(old)           # a failed export must not leave an old result behind
            except FileNotFoundError:
                pass
        self.system("export", slug)
        st = safe_json(status_path, {}) or {}
        if isinstance(st.get("compact_before"), int) and isinstance(st.get("compact_after"), int):
            self._record_compaction(t, st["compact_before"], st["compact_after"])
        note = []
        if st.get("dirty"):
            msg = "⚠️ the worker left uncommitted changes; they are NOT in the PR."
            if st.get("dirty_summary"):
                msg += f"\n\n{fence(neutralise(str(st['dirty_summary'])), 1500)}"
            note.append(msg)
        data = safe_read(bundle, MAX_BUNDLE)        # no symlink/FIFO swap: copy, then use the copy
        if data is None:
            return {"note": " ".join(note)}
        bundle = os.path.join(os.path.dirname(self.p["watcher_state"]), f"{slug}.bundle")
        with open(bundle, "wb") as f:
            f.write(data)
        m = sp["mirror"]
        if self.git(m, "bundle", "verify", bundle).returncode != 0:
            return {"note": "⚠️ bundle failed verification; nothing pushed."}
        ref = f"refs/agy/{t['branch']}"
        before = (self.git(m, "rev-parse", "--verify", "-q", ref).stdout or "").strip()
        self.git(m, "fetch", bundle, f"+refs/heads/{t['branch']}:{ref}")
        after = (self.git(m, "rev-parse", "--verify", "-q", ref).stdout or "").strip()
        ahead = self.git(m, "rev-list", "--count", f"refs/heads/{t['base']}..refs/agy/{t['branch']}")
        if ahead.returncode != 0 or int((ahead.stdout or "0").strip() or 0) == 0:
            return {"note": " ".join(note)}
        push = self.git(m, "push", "--force", "fork", f"refs/agy/{t['branch']}:refs/heads/{t['branch']}")
        if push.returncode != 0:
            perr = push.stderr or ""
            if perr and tokensaver_enabled(self.cfg):
                perr, pb, pa = compact_with_stats("git push", perr, limit=min(output_limit(self.cfg), 1000), cfg=self.cfg)
                self._record_compaction(t, pb, pa)
            return {"note": "⚠️ push to the bot fork failed: " + perr[-300:]}
        if not t["pr"]:
            t["pr"] = self.gh.find_pr(t["repo"], t["branch"]) or self.gh.create_pr(
                t["repo"], t["branch"], t["base"], f"{self.who(t).split('@')[0]}: {t['title']}",
                f"Closes #{t['issue']}\n\nWork by {self.who(t)}. Review before merging.")
        note.append(f"📦 commits pushed to PR #{t['pr']}.")
        # "new": this export brought commits the fork did not have yet, with nothing left uncommitted
        return {"note": " ".join(note), "new": bool(after) and after != before and not st.get("dirty")}

    # ---- main loop ----
    def tick(self):
        if os.path.exists(self.p["paused"]):
            log("watcher", "PAUSED by the helper watchdog; doing nothing")
            return
        self.discover()
        for key, t in list(self.state["tasks"].items()):
            if t.get("status") == "new":
                try:
                    self.pickup(key, t)
                except Exception as e:
                    log("watcher", f"pickup {key} failed: {e}")
        self.collect_followups()
        self.collect_approval_results()
        for slug in list(self.state["slugs"]):
            self.check_pending(slug)
            if not self.slug_state(slug)["pending"]:
                self.send_next(slug)
        self.save()


def main():
    cfg = load_config()
    for k in ("org", "host", "owner_login"):
        if not cfg.get(k):
            sys.exit(f"config is missing {k}")
    w = Watcher(cfg)
    log("watcher", f"started for host:{cfg['host']} org={cfg['org']}")
    while True:
        try:
            w.tick()
        except Exception as e:
            log("watcher", f"tick error: {e}")
        time.sleep(cfg["poll_seconds"])


if __name__ == "__main__":
    main()
