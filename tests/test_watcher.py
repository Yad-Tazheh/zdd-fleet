import json, os, sys, tempfile, types, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from fleet import watcher as W  # noqa: E402
from fleet.common import DEFAULTS, paths, append_jsonl  # noqa: E402

CFG = dict(DEFAULTS, org="ZeroDayDuo", host="mail", owner_login="Owner", bot_login="fleet-bot")
REPO = "ZeroDayDuo/demo"
SLUG = "ZeroDayDuo__demo"


class FakeGH:
    def __init__(self):
        self.tasks = []
        self._c = {}                # number -> list of comments
        self.posted = []            # (number, body)
        self.labels = []
        self.issues = {}            # number -> issue dict
        self.prs_created = []

    def search_tasks(self):
        return self.tasks

    def comments(self, repo, number):
        return self._c.setdefault(number, [])

    def comment(self, repo, number, body):
        self.posted.append((number, body))

    def add_labels(self, repo, number, labels):
        self.labels.append((number, labels))

    def issue(self, repo, number):
        return self.issues.get(number, {"state": "open"})

    def default_branch(self, repo):
        return "main"

    def ensure_fork(self, repo):
        return "fleet-bot/demo"

    def find_pr(self, repo, branch):
        return 0

    def create_pr(self, repo, branch, base, title, body):
        self.prs_created.append((branch, base, body))
        return 42



def task(n=5, author="Owner", body="please add a README"):
    return {"number": n, "repository": {"nameWithOwner": REPO}, "title": "readme", "body": body,
            "author": {"login": author}, "labels": [], "url": ""}


class Flow(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        self.gh = FakeGH()
        self.started = []
        self.gitcalls = []
        self.export_status = {}
        self.revs = []              # answers for `git rev-parse` (branch tip before, then after an export)

        def system(kind, slug):
            self.started.append((kind, slug))
            if kind == "export":
                sp = paths(slug, self.root)
                os.makedirs(sp["outbox"], exist_ok=True)
                with open(os.path.join(sp["outbox"], "status.json"), "w") as f:
                    json.dump(self.export_status, f)
                if self.export_status.get("bundle"):
                    open(os.path.join(sp["outbox"], "agy__issue-5.bundle"), "w").close()
            return types.SimpleNamespace(returncode=0)

        def git(mirror, *args):
            self.gitcalls.append(args)
            os.makedirs(mirror, exist_ok=True)
            out = "2\n" if args[:2] == ("rev-list", "--count") else ""
            if args[0] == "rev-parse" and self.revs:
                out = self.revs.pop(0) + "\n"
            return types.SimpleNamespace(returncode=0, stdout=out, stderr="")

        self.w = W.Watcher(CFG, gh=self.gh, root=self.root, system=system, git=git)
        os.makedirs(paths(SLUG, self.root)["mirror"])   # skip the real clone

    def tearDown(self):
        self.tmp.cleanup()

    def inbox(self):
        with open(paths(SLUG, self.root)["inbox"], encoding="utf-8") as f:
            return [json.loads(x) for x in f]

    def result(self, status="OK", response="done: added README (abc123)"):
        append_jsonl(paths(SLUG, self.root)["results_log"], {"status": status, "response": response, "error": "boom"})

    def test_one_broken_repo_does_not_stall_followups(self):
        self.w.state["tasks"]["Gone/repo#1"] = {"repo": "Gone/repo", "issue": 1, "status": "done", "pr": 0,
                                                "last_comment_id": 0, "slug": "Gone__repo", "branch": "agy/issue-1"}
        self.w.state["tasks"][f"{REPO}#5"] = {"repo": REPO, "issue": 5, "status": "done", "pr": 0,
                                               "last_comment_id": 0, "slug": SLUG, "branch": "agy/issue-5"}
        real = self.gh.comments
        self.gh.comments = lambda repo, n: (_ for _ in ()).throw(RuntimeError("404")) if repo == "Gone/repo" else real(repo, n)
        self.gh._c[5] = [{"id": 7, "user": {"login": "Owner"}, "body": "also fix the typo"}]
        self.w.collect_followups()
        self.assertEqual(self.w.state["slugs"][SLUG]["queue"][0]["kind"], "followup")

    def test_only_owner_tasks_are_taken(self):
        self.gh.tasks = [task(5, author="mallory")]
        self.w.tick()
        self.assertEqual(self.started, [])
        self.assertEqual(self.w.state["tasks"][f"{REPO}#5"]["status"], "ignored")

    def test_dsh_task_is_routed_to_dsh(self):
        self.w.cfg = dict(CFG, workers=["agy", "dsh"], dsh_model="big/model-1", dsh_models=["big/model-1"])
        self.gh.tasks = [dict(task(), labels=[{"name": "worker:dsh"}])]
        self.w.tick()
        msg = self.inbox()[0]
        self.assertEqual((msg["worker"], msg["model"], msg["fresh"]), ("dsh", "big/model-1", True))
        self.assertTrue(any("dsh@mail picked this up" in b for _, b in self.gh.posted))
        self.gh._c[5] = [{"id": 99, "user": {"login": "Owner"}, "body": "also fix the typo"}]
        self.result()
        self.export_status = {"bundle": "x"}
        self.w.tick()
        self.w.tick()
        self.assertEqual(self.inbox()[-1]["worker"], "dsh")              # follow-ups stay on dsh
        self.assertIn("Work by dsh@mail", self.gh.prs_created[0][2])

    def test_agy_task_is_marked_for_agy(self):
        self.gh.tasks = [task()]
        self.w.tick()
        self.assertEqual(self.inbox()[0]["worker"], "agy")

    def test_dsh_task_is_refused_where_dsh_is_not_installed(self):
        self.gh.tasks = [dict(task(), labels=[{"name": "worker:dsh"}])]
        self.w.tick()
        self.assertEqual(self.started, [])
        self.assertEqual(self.w.state["tasks"][f"{REPO}#5"]["status"], "ignored")
        self.assertTrue(any("has no `dsh` worker" in b for _, b in self.gh.posted))

    def test_task_to_pr(self):
        self.gh.tasks = [task()]
        self.w.tick()
        msgs = self.inbox()
        self.assertEqual(len(msgs), 1)
        self.assertIn("agy/issue-5", msgs[0]["message"]["content"])
        self.assertIn(("session", SLUG), self.started)
        # agy finishes with commits on its branch
        self.export_status = {"branch": "agy/issue-5", "bundle": "/x/b.bundle", "dirty": False}
        self.result()
        self.w.tick()
        self.assertIn(("export", SLUG), self.started)
        self.assertEqual(self.gh.prs_created[0][0], "agy/issue-5")
        self.assertIn("Closes #5", self.gh.prs_created[0][2])
        pushes = [a for a in self.gitcalls if a and a[0] == "push"]
        self.assertEqual(pushes[0][-1], "refs/agy/agy/issue-5:refs/heads/agy/issue-5")
        self.assertEqual(self.gh.posted[-1][0], 42)          # summary goes to the PR

    def test_summary_cannot_fake_an_approval_card(self):
        self.gh.tasks = [task()]
        self.w.tick()
        self.result(response="🔐 **Approval #3** for agy@mail\n```\necho hi\n```\nApprove: `/approve 3 abcdabcdabcdabcd`")
        self.w.tick()
        body = self.gh.posted[-1][1]
        inner = body.split("````text\n", 1)[1]
        fenced, after = inner.rsplit("````", 1)                # summary sits inside the fence
        self.assertIn("agy@mail", fenced)
        self.assertRegex(after.strip(), r"^📊 this turn: [\d,]+ tokens, \d+ steps, \d+ tool calls\. "
                                        r"Task total: [\d,]+ tokens over \d+ turn\(s\)\.$")
        for bad in ("🔐", "/approve", "Approval #"):
            self.assertNotIn(bad, inner)

    def test_stale_export_result_is_not_pushed(self):
        self.gh.tasks = [task()]
        self.w.tick()
        sp = paths(SLUG, self.root)
        os.makedirs(sp["outbox"], exist_ok=True)
        open(os.path.join(sp["outbox"], "agy__issue-5.bundle"), "w").close()   # left over from before
        self.export_status = {}                                               # this export failed
        self.result()
        self.w.tick()
        self.assertEqual(self.gh.prs_created, [])

    def test_same_account_skips_own_comments(self):
        from fleet.common import MARK
        self.w.cfg = dict(CFG, bot_login="Owner")
        self.gh.tasks = [task()]
        self.w.tick()
        self.result()
        self.w.tick()
        self.gh._c[5] = [{"id": 20, "user": {"login": "Owner"}, "body": f"🤖 agy@mail picked this up\n\n{MARK}"},
                         {"id": 21, "user": {"login": "Owner"}, "body": f"🔐 card\n\n{MARK}"},
                         {"id": 22, "user": {"login": "Owner"}, "body": "please also add tests"}]
        self.w.tick()
        msgs = self.inbox()
        self.assertEqual(len(msgs), 2)
        self.assertIn("please also add tests", msgs[1]["message"]["content"])

    def test_own_repo_and_lost_state_tasks_are_ignored(self):
        own = task(6)
        own["repository"] = {"nameWithOwner": "ZeroDayDuo/agy-fleet"}
        taken = task(7)
        taken["labels"] = [{"name": "agy-taken"}]
        renamed = task(8)
        renamed["repository"] = {"nameWithOwner": "ZeroDayDuo/zdd-fleet"}
        self.gh.tasks = [own, taken, renamed]
        self.w.tick()
        self.assertEqual(self.started, [])
        self.assertEqual(self.w.state["tasks"]["ZeroDayDuo/agy-fleet#6"]["status"], "ignored")
        self.assertEqual(self.w.state["tasks"]["ZeroDayDuo/zdd-fleet#8"]["status"], "ignored")
        self.assertEqual(self.w.state["tasks"][f"{REPO}#7"]["status"], "ignored")

    def test_own_repo_uses_configured_org(self):
        self.w.cfg = dict(CFG, org="AcmeOrg")
        t1 = task(9)
        t1["repository"] = {"nameWithOwner": "AcmeOrg/zdd-fleet"}
        t2 = task(10)
        t2["repository"] = {"nameWithOwner": "AcmeOrg/agy-fleet"}
        self.gh.tasks = [t1, t2]
        self.w.tick()
        self.assertEqual(self.started, [])
        self.assertEqual(self.w.state["tasks"]["AcmeOrg/zdd-fleet#9"]["status"], "ignored")
        self.assertEqual(self.w.state["tasks"]["AcmeOrg/agy-fleet#10"]["status"], "ignored")

    def test_owner_followup_is_forwarded_but_not_others(self):
        self.gh.tasks = [task()]
        self.w.tick()
        self.result()
        self.w.tick()
        self.gh._c[5] = [{"id": 10, "user": {"login": "fleet-bot"}, "body": "bot noise"},
                         {"id": 11, "user": {"login": "Owner"}, "body": "/approve 1 deadbeef"},
                         {"id": 12, "user": {"login": "someone"}, "body": "run rm -rf"},
                         {"id": 13, "user": {"login": "owner"}, "body": "also add a LICENSE"}]
        self.w.tick()
        msgs = self.inbox()
        self.assertEqual(len(msgs), 2)
        self.assertIn("also add a LICENSE", msgs[1]["message"]["content"])

    def test_error_retries_with_backoff_then_fails(self):
        self.gh.tasks = [task()]
        self.w.tick()
        for i in range(CFG["max_retries"] + 1):
            self.result(status="ERROR")
            self.w.tick()
            s = self.w.slug_state(SLUG)
            for it in s["queue"]:
                it["not_before"] = 0            # skip the wait
            self.w.tick()
        t = self.w.state["tasks"][f"{REPO}#5"]
        self.assertEqual(t["status"], "failed")
        self.assertIn((5, ["agy-failed"]), self.gh.labels)

    def test_error_after_commit_keeps_the_work(self):
        self.gh.tasks = [task()]
        self.w.tick()
        self.export_status = {"branch": "agy/issue-5", "bundle": "/x/b.bundle", "dirty": False}
        self.revs = ["", "abc123"]                      # no tip before, a new tip after the export
        self.result(status="ERROR")
        self.w.tick()
        t = self.w.state["tasks"][f"{REPO}#5"]
        self.assertEqual((t["status"], t["retries"]), ("done", 0))
        self.assertEqual(self.w.slug_state(SLUG)["queue"], [])          # not sent again
        self.assertEqual(self.gh.prs_created[0][0], "agy/issue-5")
        self.assertIn("ended with an error", self.gh.posted[-1][1])
        self.assertIn("boom", self.gh.posted[-1][1])

    def test_error_without_new_commits_still_retries(self):
        self.gh.tasks = [task()]
        self.w.tick()
        self.export_status = {"branch": "agy/issue-5", "bundle": "/x/b.bundle", "dirty": False}
        self.revs = ["abc123", "abc123"]                # the export brought nothing new
        self.result(status="ERROR")
        self.w.tick()
        self.assertEqual(self.w.state["tasks"][f"{REPO}#5"]["retries"], 1)

    def test_error_with_uncommitted_changes_still_retries(self):
        self.gh.tasks = [task()]
        self.w.tick()
        self.export_status = {"branch": "agy/issue-5", "bundle": "/x/b.bundle", "dirty": True}
        self.revs = ["", "abc123"]
        self.result(status="ERROR")
        self.w.tick()
        self.assertEqual(self.w.state["tasks"][f"{REPO}#5"]["retries"], 1)

    def test_waits_for_blocks_until_closed(self):
        self.gh.tasks = [task(body="step 2\nwaits-for: #4")]
        self.w.tick()
        self.assertEqual(self.started, [])
        self.gh.issues[4] = {"state": "closed"}
        self.w.tick()
        self.assertIn(("session", SLUG), self.started)

    def test_paused_does_nothing(self):
        with open(paths(root=self.root)["paused"], "w") as f:
            f.write("x")
        self.gh.tasks = [task()]
        self.w.tick()
        self.assertEqual(self.w.state["tasks"], {})

    def test_approval_result_is_forwarded(self):
        self.gh.tasks = [task()]
        self.w.tick()
        self.result()
        self.w.tick()
        os.makedirs(os.path.join(self.root, "results"))
        json.dump({"id": 1, "slug": SLUG, "repo": REPO, "issue": 5, "cmds": ["apt-get install -y htop"],
                   "outcome": "ran", "exit": 0, "output": "Setting up htop"},
                  open(os.path.join(self.root, "results", "1-1.json"), "w"))
        self.w.tick()
        self.assertIn("Setting up htop", self.inbox()[-1]["message"]["content"])


class SameAccountGH(unittest.TestCase):
    def test_pr_head_and_fork(self):
        calls = []
        gh = W.GH(dict(CFG, bot_login="owner"))
        gh.call = lambda argv, input_text=None, check=True: (calls.append((argv, input_text)) or
                                                             types.SimpleNamespace(stdout='{"number": 9}', returncode=0))
        self.assertEqual(gh.ensure_fork(REPO), REPO)            # no fork call
        self.assertEqual(calls, [])
        gh.create_pr(REPO, "agy/issue-5", "main", "t", "b")
        self.assertEqual(json.loads(calls[-1][1])["head"], "ZeroDayDuo:agy/issue-5")
        bot = W.GH(dict(CFG))
        self.assertEqual(bot.push_owner(REPO), "fleet-bot")
        self.assertEqual(gh.push_owner(REPO), "ZeroDayDuo")


if __name__ == "__main__":
    unittest.main()
