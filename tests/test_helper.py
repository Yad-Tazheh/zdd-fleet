import json, os, sys, tempfile, types, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from fleet import helper as H  # noqa: E402
from fleet.common import DEFAULTS  # noqa: E402
from boss import fleet_approve as A  # noqa: E402

CFG = dict(DEFAULTS, host="mail", owner_login="Owner", bot_login="fleet-bot")
SLUG = "ZeroDayDuo__demo"
CMD = "apt-get install -y htop"


def out(obj):
    return types.SimpleNamespace(stdout=json.dumps(obj), returncode=0)


class FakeGH:
    def __init__(self):
        self.comments = {}      # (repo, issue) -> list
        self.issue = {"user": {"login": "Owner"}, "body": ""}
        self.edits = []
        self.posted = []

    def __call__(self, argv, input_text=None):
        if argv[:2] == ["api", "graphql"]:
            return out({"data": {"repository": {"issue": {"userContentEdits": {"nodes": self.edits}}}}})
        method, path = argv[2], argv[3]
        if method == "POST":
            self.posted.append((path, json.loads(input_text)))
            return out({})
        if "/comments?" in path:
            return out(self.comments.get(path.split("?")[0], []))
        return out(self.issue)


class Validation(unittest.TestCase):
    def test_valid_text(self):
        self.assertTrue(H.valid_text(CMD, 100))
        for bad in ["", "a\nb", "a\x1b[2Jb", "rm‮-rf", "x" * 101, "café"]:
            self.assertFalse(H.valid_text(bad, 100), repr(bad))

    def test_approval_parsing(self):
        sha = "deadbeef" * 2
        self.assertTrue(H.approval_matches(f"/approve 7 {sha}", 7, sha))
        self.assertTrue(H.approval_matches(f"  /APPROVE 7 {sha.upper()} \n", 7, sha))
        for body in [f"/approve 7 {sha[:-1]}e", f"/approve 8 {sha}", f"please /approve 7 {sha}",
                     f"/approve 7 {sha} and also 9", "/approve 7", "/approve 7 deadbeef"]:
            self.assertFalse(H.approval_matches(body, 7, sha), body)
        self.assertTrue(H.rejection_matches("/reject 7 too risky", 7))

    def test_plan_refuses_agy_writable_paths(self):
        for bad in ["bash /var/lib/agy-fleet/ws/x/repo/setup.sh", "cp /home/agyw/x /etc/x",
                    "cp ~/x /etc/x", "sh -c \"$(cat x)\"", "echo `id`", "eval x", "source x.sh",
                    "true && . ./x.sh", "printf '````' > /etc/x"]:
            with self.assertRaises(ValueError, msg=bad):
                H.validate_plan({"cmds": [bad]})
        self.assertEqual(H.validate_plan({"cmds": [CMD, "systemctl restart nginx"]})[0][1], "systemctl restart nginx")

    def test_path_tricks_are_refused_early(self):
        for bad in ["bash var/lib/agy-fleet/ws/x/repo/x.sh", "bash /tmp/systemd-private-x/tmp/x.sh",
                    # globs like /home/agy?w pass this regex: the sandbox hides them
                    "cat /proc/123/root/etc/x", "diff <(cat a) b", "tee >(sh)"]:
            with self.assertRaises(ValueError, msg=bad):
                H.validate_plan({"cmds": [bad]})

    def test_approved_commands_run_in_a_sandbox_that_hides_agy(self):
        argv = H.sandbox_argv("apt-get install -y htop")
        self.assertEqual(argv[0], "systemd-run")
        for need in ("--wait", "--pipe", "--collect", "PrivateTmp=yes",
                     "InaccessiblePaths=-/var/lib/agy-fleet", "InaccessiblePaths=-/home/agyw"):
            self.assertIn(need, argv)
        self.assertEqual(argv[-3:], ["/bin/bash", "-c", "apt-get install -y htop"])

    def test_plan_hash_changes_with_any_command(self):
        a = H.plan_sha([CMD, "systemctl restart x"])
        self.assertNotEqual(a, H.plan_sha([CMD, "systemctl restart y"]))
        self.assertNotEqual(a, H.plan_sha([CMD + " systemctl restart x"]))


class Flow(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        r = self.tmp.name
        for d in ("requests-in/" + SLUG, "requests", "results", "watcher"):
            os.makedirs(os.path.join(r, d))
        self.task(SLUG, "ZeroDayDuo/demo", 3)
        self.gh = FakeGH()
        self.ran = []
        self.h = H.Helper(CFG, gh_call=self.gh, root=r,
                          runner=lambda cmd: (self.ran.append(cmd) or (0, "ok\n")), system=lambda *a: None)

    def task(self, slug, repo, issue):
        p = os.path.join(self.tmp.name, "watcher", "state.json")
        st = json.load(open(p)) if os.path.exists(p) else {"tasks": {}, "slugs": {}}
        key = f"{repo}#{issue}"
        st["tasks"][key] = {"repo": repo, "issue": issue, "slug": slug}
        st["slugs"][slug] = {"current": key}
        json.dump(st, open(p, "w"))

    def tearDown(self):
        self.tmp.cleanup()

    def drop(self, req, name="a" * 32 + ".json", slug=SLUG):
        os.makedirs(os.path.join(self.tmp.name, "requests-in", slug), exist_ok=True)
        with open(os.path.join(self.tmp.name, "requests-in", slug, name), "w") as f:
            f.write(req if isinstance(req, str) else json.dumps(req))

    REQ = {"cmds": [CMD], "reason": "need htop"}
    PATH = "repos/ZeroDayDuo/demo/issues/3/comments"

    def results(self):
        d = os.path.join(self.tmp.name, "results")
        return [json.load(open(os.path.join(d, f))) for f in sorted(os.listdir(d))]

    def test_request_needs_owner_approval_with_hash(self):
        self.drop(self.REQ)
        self.h.ingest()
        item = self.h.state["pending"]["1"]
        sha16 = item["sha"][:16]
        self.assertEqual(item["sha"], H.plan_sha([CMD]))
        self.assertIn(f"/approve 1 {sha16}", self.gh.posted[0][1]["body"])
        # someone else approving, wrong hash, and agy-forged text do nothing
        self.gh.comments[self.PATH] = [{"user": {"login": "fleet-bot"}, "body": f"/approve 1 {sha16}"},
                                       {"user": {"login": "Owner"}, "body": "/approve 1 " + "0" * 16}]
        self.h.check_decisions()
        self.assertEqual(self.ran, [])
        self.gh.comments[self.PATH].append({"user": {"login": "owner"}, "body": f"/approve 1 {sha16}"})
        self.h.check_decisions()
        self.assertEqual(self.ran, [CMD])
        self.assertEqual(self.results()[0]["outcome"], "ran")

    def test_approval_is_saved_before_it_runs_and_a_broken_item_blocks_nothing(self):
        self.drop(self.REQ)
        self.h.ingest()
        sha16 = self.h.state["pending"]["1"]["sha"][:16]
        self.gh.comments[self.PATH] = [{"user": {"login": "Owner"}, "body": f"/approve 1 {sha16}"}]
        self.h.state["pending"]["2"] = dict(self.h.state["pending"]["1"], id=2, repo="Gone/repo")
        real = self.gh.__call__
        self.h.gh_call = lambda argv, input_text=None: (_ for _ in ()).throw(RuntimeError("404")) \
            if "Gone/repo" in " ".join(argv) else real(argv, input_text)
        self.h.check_decisions()                   # item 2 raises; item 1 still runs
        self.assertEqual(self.ran, [CMD])
        on_disk = json.load(open(self.h.state_path))
        self.assertNotIn("1", on_disk["pending"])  # a restart cannot run it again
        self.assertIn("2", self.h.state["pending"])

    def test_plan_runs_in_order_and_stops_at_failure(self):
        self.h.runner = lambda c: (self.ran.append(c) or ((1, "boom") if c == "false" else (0, "")))
        self.h.execute({"id": 1, "slug": SLUG, "repo": "ZeroDayDuo/demo", "issue": 3,
                        "cmds": ["true", "false", "never"], "sha": "x" * 64})
        self.assertEqual(self.ran, ["true", "false"])
        self.assertEqual(self.results()[0]["exit"], 1)

    def test_repo_and_issue_come_from_the_watcher_not_the_request(self):
        self.drop(dict(self.REQ, repo="ZeroDayDuo/other", issue=99, slug="x"))
        self.h.ingest()
        item = self.h.state["pending"]["1"]
        self.assertEqual((item["repo"], item["issue"], item["slug"]), ("ZeroDayDuo/demo", 3, SLUG))

    def test_drop_without_active_task_is_ignored(self):
        self.drop(self.REQ, slug="ZeroDayDuo__nobody")
        self.h.ingest()
        self.assertEqual(self.h.state["pending"], {})
        self.assertEqual(self.gh.posted, [])

    def test_workspace_path_request_is_refused(self):
        self.drop({"cmds": ["bash /var/lib/agy-fleet/ws/x/repo/install.sh"]})
        self.h.ingest()
        self.assertEqual(self.h.state["pending"], {})
        self.assertIn("refused", self.gh.posted[0][1]["body"])
        self.assertTrue(self.results()[0]["outcome"].startswith("refused"))

    def test_refusal_comments_are_rate_limited(self):
        for i in range(6):
            self.drop({"cmds": ["cat /home/agyw/x"]}, f"{i:032x}.json")
        self.h.ingest()
        self.assertEqual(len(self.gh.posted), H.REFUSALS_PER_HOUR)

    def test_fifo_does_not_block_the_helper(self):
        from fleet.common import safe_read
        if not hasattr(os, "mkfifo"):
            self.skipTest("no FIFOs here (covered on Linux)")
        fifo = os.path.join(self.tmp.name, "raw.jsonl")
        os.mkfifo(fifo)
        self.assertIsNone(safe_read(fifo))

    def test_rejected_and_bad_files(self):
        self.drop({"cmds": ["rm -rf /\n"]}, "b" * 32 + ".json")      # newline -> invalid
        self.drop("{not json", "c" * 32 + ".json")
        self.drop(self.REQ, "notahexname.json")
        self.h.ingest()
        self.assertEqual(self.h.state["pending"], {})
        self.assertEqual(os.listdir(os.path.join(self.tmp.name, "requests-in", SLUG)), [])

    def test_symlink_drop_is_ignored(self):
        target = os.path.join(self.tmp.name, "secret.json")
        open(target, "w").write(json.dumps(self.REQ))
        link = os.path.join(self.tmp.name, "requests-in", SLUG, "d" * 32 + ".json")
        try:
            os.symlink(target, link)
        except (OSError, NotImplementedError):
            self.skipTest("no symlink permission here (covered on Linux)")
        self.h.ingest()
        self.assertEqual(self.h.state["pending"], {})
        self.assertTrue(os.path.exists(target))

    def test_preapproved_only_when_owner_wrote_and_edited(self):
        self.gh.issue = {"user": {"login": "Owner"}, "body": f"do it\npre-approved: `{CMD}`"}
        self.gh.edits = [{"editor": {"login": "fleet-bot"}}]
        self.drop(self.REQ)
        self.h.ingest()
        self.assertEqual(self.ran, [])                     # bot edited the issue -> no shortcut
        self.gh.edits = [{"editor": {"login": "Owner"}}]
        self.drop(self.REQ, "e" * 32 + ".json")
        self.h.ingest()
        self.assertEqual(self.ran, [CMD])

    def test_card_round_trips_through_the_approve_script(self):
        self.drop({"cmds": [CMD, "systemctl restart nginx"], "reason": "x"})
        self.h.ingest()
        body = self.gh.posted[0][1]["body"]
        host, cmds, sha = A.parse_card(body, 1)
        self.assertEqual((host, cmds, sha), ("mail", [CMD, "systemctl restart nginx"], self.h.state["pending"]["1"]["sha"]))

    def test_approve_script_rejects_a_card_whose_sha_does_not_match(self):
        self.drop(self.REQ)
        self.h.ingest()
        body = self.gh.posted[0][1]["body"].replace(CMD, "echo harmless")
        with self.assertRaises(ValueError):
            A.parse_card(body, 1)

    def test_watchdog_flags_changed_hooks_after_two_checks(self):
        ws = os.path.join(self.tmp.name, "ws", SLUG, ".agents")
        sess = os.path.join(self.tmp.name, "sessions", SLUG)
        os.makedirs(ws)
        os.makedirs(sess)
        home = os.path.join(self.tmp.name, "home")
        os.makedirs(os.path.join(home, ".gemini", "config"))
        self.assertEqual(self.h.scan_hooks(b"managed", home), [])        # session not started: grace
        open(os.path.join(sess, "raw.jsonl"), "w").write("{}\n")
        open(os.path.join(ws, "hooks.json"), "wb").write(b"managed")
        self.assertEqual(self.h.scan_hooks(b"managed", home), [])
        open(os.path.join(ws, "hooks.json"), "wb").write(b'{"agy-fleet":{"enabled":false}}')
        open(os.path.join(home, ".gemini", "config", "hooks.json"), "w").write("{}")
        self.assertEqual(len(self.h.scan_hooks(b"managed", home)), 2)

    def test_hooks_not_loading_is_flagged(self):
        sess = os.path.join(self.tmp.name, "sessions", SLUG)
        ws = os.path.join(self.tmp.name, "ws", SLUG, ".agents")
        os.makedirs(sess)
        os.makedirs(ws)
        open(os.path.join(ws, "hooks.json"), "wb").write(b"managed")
        open(os.path.join(sess, "raw.jsonl"), "w").write('{"step_type": "tool"}\n')
        home = os.path.join(self.tmp.name, "home")
        self.assertIn("not loading", " ".join(self.h.scan_hooks(b"managed", home)))
        open(os.path.join(sess, "tool-audit.jsonl"), "w").write("{}\n")
        self.assertEqual(self.h.scan_hooks(b"managed", home), [])


if __name__ == "__main__":
    unittest.main()
