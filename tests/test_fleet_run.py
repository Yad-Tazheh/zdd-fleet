import json, os, shutil, subprocess, sys, tempfile, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "boss" / "fleet-run.sh"
BOT = "zdd-fleet"
USAGE = "\U0001F4CA this turn: 53,946 tokens, 5 steps, 1 tool calls. Task total: 53,946 tokens over 1 turn(s)."
CARD = "\U0001F510 **Approval #3** for agy@mail\n\nApprove: `/approve 3 0123456789abcdef`   Reject: `/reject 3`"
PR_URL = "https://github.com/ZeroDayDuo/demo/pull/9"


def find_bash():
    """Git for Windows bash; never the WSL launcher in System32."""
    cands = [shutil.which("bash")]
    git = shutil.which("git")
    if git:
        cands.append(os.path.join(os.path.dirname(os.path.dirname(git)), "bin", "bash.exe"))
    for c in cands:
        if c and os.path.isfile(c) and "system32" not in c.lower():
            return c
    return None


BASH = find_bash()

# the stub logs every call, answers label/issue create, and replays poll-<n>.json (the last one repeats)
STUB = """#!/bin/bash
d=$(dirname "$0")
echo "$*" >> "$d/calls.log"
case "$1 $2" in
  "label create") exit 0;;
  "issue create") echo "https://github.com/ZeroDayDuo/demo/issues/7"; exit 0;;
  "api graphql") n=$(( $(cat "$d/count" 2>/dev/null || echo 0) + 1 )); echo $n > "$d/count"
    f="$d/poll-$n.json"; [[ -f $f ]] || f=$(ls "$d"/poll-*.json | sort -V | tail -n1); cat "$f";;
  *) exit 1;;
esac
"""


def comment(body, when="2999-01-01T00:00:00Z", who=BOT, url="https://github.com/c/1"):
    return {"body": body, "createdAt": when, "url": url, "author": {"login": who}}


def poll(issue_comments=(), pr_comments=None):
    prs = [] if pr_comments is None else [{
        "url": PR_URL, "comments": {"nodes": list(pr_comments)},
        "files": {"nodes": [{"path": "a.py", "additions": 3, "deletions": 1}]}}]
    return {"data": {"repository": {"issue": {"comments": {"nodes": list(issue_comments)}},
                                    "pullRequests": {"nodes": prs}}}}


@unittest.skipUnless(BASH, "bash is not available")
class FleetRun(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)
        (self.dir / "gh").write_text(STUB, encoding="utf-8", newline="\n")
        (self.dir / "gh").chmod(0o755)
        (self.dir / "task.md").write_text("## Files\n## Done when\n", encoding="utf-8", newline="\n")

    def run_it(self, polls, *args, repo="ZeroDayDuo/demo", env_extra=None, use_default_bot=True):
        for i, p in enumerate(polls, 1):
            (self.dir / f"poll-{i}.json").write_text(json.dumps(p), encoding="utf-8")
        env = dict(os.environ, PATH=str(self.dir) + os.pathsep + os.environ["PATH"],
                   PYTHONUTF8="1", HOME=str(self.dir / "home"))
        env.pop("FLEET_ORG", None)
        env.pop("FLEET_BOT", None)
        env.pop("FLEET_DEFAULT_HOST", None)
        env.pop("FLEET_DEFAULT_MODEL", None)
        env.pop("FLEET_BOSS_ENV", None)
        if use_default_bot:
            env["FLEET_BOT"] = BOT
        if env_extra:
            env.update(env_extra)
        r_args = ["-R", repo] if repo else []
        p = subprocess.run([BASH, SCRIPT.as_posix(), *r_args, "--interval", "0", *args],
                           capture_output=True, text=True, encoding="utf-8", env=env, timeout=60)
        calls = (self.dir / "calls.log").read_text(encoding="utf-8") if (self.dir / "calls.log").exists() else ""
        return p, calls

    def file_args(self):
        return ["-H", "mail", "-t", "demo task", "-f", (self.dir / "task.md").as_posix()]

    def test_happy_path_prints_each_state_once_and_the_summary(self):
        summary = "\U0001F916 **agy@mail** finished a turn.\n\n" + "\n".join(f"line {i}" for i in range(30))
        polls = [poll(), poll(pr_comments=[]), poll(pr_comments=[]),
                 poll(pr_comments=[comment(summary + "\n\n" + USAGE)])]
        p, calls = self.run_it(polls, *self.file_args())
        self.assertEqual(p.returncode, 0, p.stderr)
        out = p.stdout
        self.assertIn("issue filed: https://github.com/ZeroDayDuo/demo/issues/7", out)
        self.assertEqual(out.count("PR opened: " + PR_URL), 1)
        self.assertIn("turn finished", out)
        self.assertIn("a.py | +3 -1", out)
        self.assertIn("1 file(s) changed, +3 -1", out)
        self.assertEqual(out.count(USAGE), 1)
        self.assertIn("line 29", out)
        self.assertNotIn("line 14\n", out)                    # only the last 15 lines of the summary
        self.assertIn("head=agy/issue-7", calls)
        self.assertNotIn("merge", calls)
        self.assertNotIn("close", calls)

    def test_approval_card_stops_with_exit_3(self):
        card = comment(CARD, url="https://github.com/ZeroDayDuo/demo/issues/7#issuecomment-5")
        p, _ = self.run_it([poll(), poll(issue_comments=[card])], *self.file_args())
        self.assertEqual(p.returncode, 3, p.stderr)
        self.assertIn("approval waiting: https://github.com/ZeroDayDuo/demo/issues/7#issuecomment-5", p.stdout)

    def test_timeout_exits_4_and_names_the_state(self):
        p, _ = self.run_it([poll(pr_comments=[])], "--timeout", "0", *self.file_args())
        self.assertEqual(p.returncode, 4, p.stderr)
        self.assertIn("timeout after 0 min: PR open, turn not finished", p.stdout)

    def test_failed_polls_are_named_in_the_timeout_line(self):
        p, _ = self.run_it([{"errors": [{"message": "bad credentials"}]}], "--timeout", "0", "--issue", "7")
        self.assertEqual(p.returncode, 4, p.stderr)
        self.assertIn("issue #7 open, no PR yet (1 of 1 polls failed)", p.stdout)

    def test_existing_issue_ignores_old_and_foreign_usage_comments(self):
        old = [comment(USAGE, when="2000-01-01T00:00:00Z"), comment(USAGE, who="someone")]
        polls = [poll(pr_comments=old), poll(pr_comments=old + [comment("done\n\n" + USAGE)])]
        p, calls = self.run_it(polls, "--issue", "12")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("waiting on issue: https://github.com/ZeroDayDuo/demo/issues/12", p.stdout)
        self.assertIn("turn finished", p.stdout)
        self.assertNotIn("issue create", calls)
        self.assertEqual(calls.count("api graphql"), 2)

    def test_bad_args_exit_2(self):
        p, _ = self.run_it([poll()], "--issue", "x")
        self.assertEqual(p.returncode, 2)

    def test_missing_bot_exits_2(self):
        p, _ = self.run_it([poll()], "--issue", "12", use_default_bot=False)
        self.assertEqual(p.returncode, 2)

    def test_boss_env_provides_defaults_for_fleet_run(self):
        cfg_dir = self.dir / "home" / ".config" / "zdd-fleet"
        cfg_dir.mkdir(parents=True)
        (cfg_dir / "boss.env").write_text(
            "FLEET_ORG=AcmeOrg\nFLEET_BOT=acme-bot\nFLEET_DEFAULT_HOST=node-1\nFLEET_DEFAULT_MODEL=gemini-4-hydrogen-high\n",
            encoding="utf-8",
        )
        summary = "\U0001F916 **acme@node-1** finished a turn.\n\nok"
        polls = [poll(pr_comments=[comment(summary + "\n\n" + USAGE, who="acme-bot")])]
        p, calls = self.run_it(
            polls, "-t", "demo task", "-f", (self.dir / "task.md").as_posix(),
            repo="demo", use_default_bot=False,
        )
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("issue create -R AcmeOrg/demo", calls)
        self.assertIn("host:node-1", calls)
        self.assertIn("model:gemini-4-hydrogen-high", calls)
        self.assertIn("owner=AcmeOrg", calls)


if __name__ == "__main__":
    unittest.main()
