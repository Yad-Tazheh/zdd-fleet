import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from fleet import dsh as D, export as E, tokensaver as TS, watcher as W  # noqa: E402
from fleet.common import DEFAULTS, load_config, paths  # noqa: E402
from hooks import session_start  # noqa: E402
from tests.test_watcher import Flow, task, SLUG  # noqa: E402


class EnvMixin:
    KEYS = ("FLEET_TOKENSAVER", "FLEET_TERSE", "FLEET_PREFIX", "FLEET_OUTPUT_LIMIT")

    def setUp(self):
        super().setUp()
        self._saved_env = {k: os.environ.get(k) for k in self.KEYS}
        for k in self.KEYS:
            os.environ.pop(k, None)

    def tearDown(self):
        for k, v in self._saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        super().tearDown()


class CompactOutputTests(EnvMixin, unittest.TestCase):
    def test_short_output_unchanged(self):
        short = "\x1b[32mok\x1b[0m\n" + ("same\n" * 10)
        self.assertLess(len(short), 4000)
        self.assertEqual(TS.compact_output("ls", short), short)

    def test_long_output_gets_cut_keeping_first_and_last_40(self):
        lines = [f"item {i:03d}: " + ("x" * 35) for i in range(150)]
        raw = "\n".join(lines)
        self.assertGreater(len(raw), 4000)
        out = TS.compact_output("cat big.log", raw)
        self.assertLessEqual(len(out), 4000)
        self.assertIn("item 000:", out)
        self.assertIn("item 039:", out)
        self.assertNotIn("item 075:", out)
        self.assertIn("item 110:", out)
        self.assertIn("item 149:", out)
        self.assertIn("lines omitted", out)

    def test_repeated_lines_collapse(self):
        raw = "header\n" + ("polling status ok\n" * 300) + "footer"
        self.assertGreater(len(raw), 4000)
        out = TS.compact_output("watch", raw)
        self.assertIn("header", out)
        self.assertIn("… (299 similar lines)", out)
        self.assertIn("footer", out)

    def test_ansi_stripped_when_over_limit(self):
        body = "\x1b[31mERROR:\x1b[0m failed step\n" + ("detail line " * 400)
        out = TS.compact_output("build", body)
        self.assertNotIn("\x1b[", out)
        self.assertIn("ERROR: failed step", out)

    def test_pytest_output_keeps_failures_and_summary(self):
        passed = "\n".join(f"tests/test_mod.py::test_ok_{i} PASSED [ 50%]" + (" " * 20) for i in range(120))
        raw = (
            "============================= test session starts ==============================\n"
            "collected 122 items\n\n"
            f"{passed}\n"
            "=================================== FAILURES ===================================\n"
            "_________________________________ test_broken __________________________________\n\n"
            "    def test_broken():\n"
            ">       assert 1 == 2\n"
            "E       AssertionError: assert 1 == 2\n\n"
            "tests/test_mod.py:42: AssertionError\n"
            "=========================== short test summary info ============================\n"
            "FAILED tests/test_mod.py::test_broken - AssertionError: assert 1 == 2\n"
            "======================== 1 failed, 121 passed in 2.50s =========================\n"
        )
        self.assertGreater(len(raw), 4000)
        out = TS.compact_output("pytest -v", raw)
        self.assertNotIn("test_ok_50", out)
        self.assertIn("=== FAILURES ===", out)
        self.assertIn("AssertionError: assert 1 == 2", out)
        self.assertIn("FAILED tests/test_mod.py::test_broken", out)
        self.assertIn("1 failed, 121 passed in 2.50s", out)

    def test_unittest_output_keeps_failures_and_summary(self):
        noise = "\n".join(f"test_pass_{i} (t.Suite) ... ok " + ("." * 30) for i in range(120))
        raw = (
            f"{noise}\n"
            "======================================================================\n"
            "FAIL: test_bad (t.Suite.test_bad)\n"
            "----------------------------------------------------------------------\n"
            "Traceback (most recent call last):\n"
            '  File "t.py", line 9, in test_bad\n'
            "    self.assertEqual(1, 2)\n"
            "AssertionError: 1 != 2\n\n"
            "----------------------------------------------------------------------\n"
            "Ran 121 tests in 1.234s\n\n"
            "FAILED (failures=1)\n"
        )
        self.assertGreater(len(raw), 4000)
        out = TS.compact_output("python3 -m unittest discover -s tests", raw)
        self.assertNotIn("test_pass_50", out)
        self.assertIn("FAIL: test_bad", out)
        self.assertIn("AssertionError: 1 != 2", out)
        self.assertIn("Ran 121 tests in 1.234s", out)
        self.assertIn("FAILED (failures=1)", out)

    def test_git_status_diff_log_compact_forms(self):
        status = (
            "On branch main\n"
            "Changes not staged for commit:\n"
            '  (use "git add <file>..." to update what will be committed)\n'
            '  (use "git restore <file>..." to discard changes)\n\n'
            + "\n".join(f"\tmodified:   src/file_{i:03d}.py" + (" " * 15) for i in range(140))
        )
        st_out = TS.compact_output("git status", status)
        self.assertNotIn('use "git add', st_out)
        self.assertIn("On branch main", st_out)
        self.assertLessEqual(len(st_out), 4000)

        ctx = "\n".join(f" context line {i:03d} " + ("z" * 40) for i in range(80))
        diff = (
            "diff --git a/app.py b/app.py\n"
            "--- a/app.py\n"
            "+++ b/app.py\n"
            "@@ -1,84 +1,84 @@\n"
            f"{ctx}\n"
            "-old = 1\n"
            "+new = 2\n"
        )
        self.assertGreater(len(diff), 4000)
        diff_out = TS.compact_output("git diff", diff)
        self.assertIn("diff --git a/app.py b/app.py", diff_out)
        self.assertIn("-old = 1", diff_out)
        self.assertIn("+new = 2", diff_out)
        self.assertLess(len(diff_out), len(diff))

        glog = "\n\n".join(
            f"commit {i:040x}\nAuthor: Dev <dev@example.com>\nDate: Fri Dec 11 2026\n\n    commit message {i} " + ("m" * 30)
            for i in range(60)
        )
        self.assertGreater(len(glog), 4000)
        log_out = TS.compact_output("git log", glog)
        self.assertNotIn("Author: Dev", log_out)
        self.assertIn("0000000 commit message 0", log_out)
        self.assertLessEqual(len(log_out), 4000)

    def test_switches_disable_compaction_and_set_limit(self):
        raw = "a" * 5000
        os.environ["FLEET_TOKENSAVER"] = "0"
        self.assertEqual(TS.compact_output("echo", raw), raw)

        os.environ["FLEET_TOKENSAVER"] = "1"
        os.environ["FLEET_OUTPUT_LIMIT"] = "500"
        out = TS.compact_output("echo", "x" * 1000)
        self.assertLessEqual(len(out), 500)

        self.assertEqual(TS.compact_output(None, "short"), "short")
        diff_list_out = TS.compact_output(["git", "diff"], "diff --git a/x b/x\n" + "\n".join(f"+line {i} " + "a" * 30 for i in range(150)))
        self.assertLessEqual(len(diff_list_out), 500)


class PrefixAndTerseTests(EnvMixin, unittest.TestCase):
    def test_prefix_order_is_stable_across_two_calls(self):
        rules = "RULES_TEXT"
        lessons = "LESSONS_TEXT"
        template = "TEMPLATE_TEXT"
        p1 = TS.stable_prefix({
            "body": "Issue 1 body",
            "template": template,
            "lessons": lessons,
            "rules": rules,
        })
        p2 = TS.stable_prefix({
            "rules": rules,
            "lessons": lessons,
            "template": template,
            "body": "Completely different issue 2 body",
        })
        expected_prefix = f"{rules}\n\n{lessons}\n\n{template}\n\n"
        self.assertTrue(p1.startswith(expected_prefix))
        self.assertTrue(p2.startswith(expected_prefix))
        self.assertTrue(p1.endswith("Issue 1 body"))
        self.assertTrue(p2.endswith("Completely different issue 2 body"))

    def test_terse_rules_switch(self):
        self.assertIn("tersely", TS.terse_rules().lower())
        os.environ["FLEET_TERSE"] = "0"
        self.assertEqual(TS.terse_rules(), "")

    def test_stable_prefix_accepts_tuples_and_preserves_custom_keys(self):
        out = TS.stable_prefix([("body", "B"), ("custom", "C"), ("rules", "R"), ("lessons", "L")])
        self.assertEqual(out, "R\n\nL\n\nC\n\nB")
        self.assertEqual(TS.stable_prefix(["one", "", None, "two"]), "one\n\ntwo")

    def test_usage_line_ignores_bad_compact_numbers(self):
        t = {}
        line = W.usage_line({"tokens": 100, "steps": 1, "tools": 1, "compact_before": "bad", "compact_after": -5}, t)
        self.assertNotIn("compact_output saved", line)
        t2 = {}
        line2 = W.usage_line({"tokens": 100, "steps": 1, "tools": 1, "compact_before": 5000, "compact_after": 1000}, t2)
        self.assertIn("compact_output saved ~1,000 tokens (5,000 → 1,000 chars)", line2)

    def test_session_start_includes_terse_when_enabled(self):
        rules_file = ROOT / "hooks" / "RULES.md"
        msg_on = session_start.build_system_message(str(rules_file), dict(DEFAULTS))
        self.assertIn("Response style (terse mode)", msg_on)
        os.environ["FLEET_TERSE"] = "0"
        msg_off = session_start.build_system_message(str(rules_file), dict(DEFAULTS))
        self.assertNotIn("Response style (terse mode)", msg_off)

    def test_common_config_and_boss_env_example(self):
        os.environ["FLEET_TOKENSAVER"] = "0"
        os.environ["FLEET_TERSE"] = "0"
        os.environ["FLEET_OUTPUT_LIMIT"] = "2500"
        cfg = load_config("/nonexistent/fleet.json")
        self.assertFalse(cfg["tokensaver"])
        self.assertFalse(cfg["terse"])
        self.assertEqual(cfg["output_limit"], 2500)

        env_ex = (ROOT / "boss.env.example").read_text(encoding="utf-8")
        for key in ("FLEET_TOKENSAVER=1", "FLEET_TERSE=1", "FLEET_OUTPUT_LIMIT=4000"):
            self.assertIn(key, env_ex)


class WatcherAndDshIntegration(EnvMixin, Flow):
    def test_watcher_uses_stable_prefix_and_reports_saved_tokens(self):
        self.gh.tasks = [task(body="Fix the bug in app.py")]
        self.w.tick()
        content = self.inbox()[0]["message"]["content"]
        self.assertIn("Follow the fleet rules", content)
        self.assertIn("Response style (terse mode)", content)
        self.assertLess(content.index("Response style (terse mode)"), content.index("Fix the bug in app.py"))
        self.assertTrue(content.endswith("Fix the bug in app.py"))

        long_summary = "Summary start\n" + ("check line passed ok\n" * 350) + "Summary end"
        self.assertGreater(len(long_summary), 4000)
        self.result(response=long_summary)
        self.w.tick()
        comment_body = self.gh.posted[-1][1]
        self.assertIn("… (", comment_body)
        self.assertIn("compact_output saved", comment_body)
        self.assertIn("→", comment_body)

    def test_approval_output_compaction_tracks_savings_in_tally(self):
        self.gh.tasks = [task()]
        self.w.tick()
        self.result()
        self.w.tick()

        long_test = (
            "============================= test session starts ==============================\n"
            + "\n".join(f"tests/test_a.py::test_{i} PASSED" + (" " * 30) for i in range(100))
            + "\n=================================== FAILURES ===================================\n"
            "FAILED tests/test_a.py::test_fail - AssertionError: boom\n"
            "======================== 1 failed, 100 passed in 1.1s ==========================\n"
        )
        os.makedirs(os.path.join(self.root, "results"))
        with open(os.path.join(self.root, "results", "1-1.json"), "w", encoding="utf-8") as f:
            json.dump({
                "id": 1, "slug": SLUG, "repo": "ZeroDayDuo/demo", "issue": 5,
                "cmds": ["pytest -v"], "outcome": "ran", "exit": 1, "output": long_test,
            }, f)
        self.w.tick()
        followup_msg = self.inbox()[-1]["message"]["content"]
        self.assertIn("FAILED tests/test_a.py::test_fail", followup_msg)
        self.assertNotIn("test_50 PASSED", followup_msg)

        self.result(response="Fixed it.")
        self.w.tick()
        self.assertIn("compact_output saved", self.gh.posted[-1][1])

    def test_export_compacts_large_dirty_status_and_reports_in_pr_comment(self):
        with tempfile.TemporaryDirectory() as tmp:
            sp = paths("Org__demo", tmp)
            os.makedirs(sp["session"], exist_ok=True)
            os.makedirs(sp["repo"], exist_ok=True)
            subprocess.run(["git", "init", "-q", sp["repo"]], check=True)
            subprocess.run(["git", "-C", sp["repo"], "config", "user.name", "t"], check=True)
            subprocess.run(["git", "-C", sp["repo"], "config", "user.email", "t@t.invalid"], check=True)
            (Path(sp["repo"]) / "a.txt").write_text("init\n", encoding="utf-8")
            subprocess.run(["git", "-C", sp["repo"], "add", "a.txt"], check=True)
            subprocess.run(["git", "-C", sp["repo"], "commit", "-q", "-m", "init"], check=True)
            subprocess.run(["git", "-C", sp["repo"], "checkout", "-q", "-b", "agy/issue-5"], check=True)
            (Path(sp["repo"]) / "b.txt").write_text("work\n", encoding="utf-8")
            subprocess.run(["git", "-C", sp["repo"], "add", "b.txt"], check=True)
            subprocess.run(["git", "-C", sp["repo"], "commit", "-q", "-m", "work"], check=True)
            # leave many untracked files (> 1500 chars) so export compacts dirty_summary
            for i in range(120):
                (Path(sp["repo"]) / f"untracked_extra_long_filename_{i:03d}.txt").write_text("x", encoding="utf-8")
            with open(os.path.join(sp["session"], "export-request.json"), "w", encoding="utf-8") as f:
                json.dump({"branch": "agy/issue-5"}, f)
            from unittest import mock
            with mock.patch.object(E, "paths", side_effect=lambda s: paths(s, tmp)), \
                 mock.patch.object(E, "load_config", return_value=dict(DEFAULTS)):
                E.main("Org__demo")
            st = json.loads(Path(sp["outbox"], "status.json").read_text(encoding="utf-8"))
            self.assertTrue(st["dirty"])
            self.assertLessEqual(len(st["dirty_summary"]), 1500)
            self.assertGreater(st["compact_before"], st["compact_after"])

    def test_dsh_turn_compacts_long_response_and_adds_terse_rules(self):
        prefixed = D.with_rules("ISSUE BODY", str(ROOT / "hooks" / "RULES-dsh.md"), dict(DEFAULTS))
        self.assertIn("Response style (terse mode)", prefixed)
        self.assertTrue(prefixed.endswith("ISSUE BODY"))

        t = D.Turn(dict(DEFAULTS))
        t.feed({"type": "final", "reason": {"kind": "completed"}, "text": "x\n" * 3000})
        res = t.result(0)
        self.assertLessEqual(len(res["response"]), 4000)
        self.assertGreater(res["compact_before"], res["compact_after"])


del Flow

if __name__ == "__main__":
    unittest.main()
