import os, sys, types, unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from fleet import watcher as W  # noqa: E402
from tests.test_watcher import Flow, task  # noqa: E402


class Lessons(Flow):
    def with_file(self, text, rc=0):
        real = self.w.git

        def git(mirror, *args):
            if args[0] == "show":
                self.shown = args[1]
                return types.SimpleNamespace(returncode=rc, stdout=text, stderr="")
            return real(mirror, *args)
        self.w.git = git

    def test_lessons_are_put_into_the_task_message(self):
        self.with_file("# Lessons\n- jq is missing on workers: guard it\n")
        self.gh.tasks = [task()]
        self.w.tick()
        msg = self.inbox()[-1]["message"]["content"]
        self.assertIn("Lessons from earlier tasks in this repo", msg)
        self.assertIn("jq is missing on workers", msg)
        self.assertEqual(self.shown, "refs/heads/main:.agents/LESSONS.md")
        self.assertIn("Follow the fleet rules. End with a short summary.", msg)
        self.assertLess(msg.index("Lessons from earlier tasks"), msg.index("please add a README"))

    def test_no_file_means_no_lessons_block(self):
        self.with_file("", rc=128)
        self.gh.tasks = [task()]
        self.w.tick()
        self.assertNotIn("Lessons from earlier", self.inbox()[-1]["message"]["content"])

    def test_long_file_keeps_only_the_newest_whole_lines(self):
        lines = [f"- lesson number {i} " + "x" * 60 for i in range(100)]
        self.with_file("\n".join(lines))
        out = self.w.lessons("ZeroDayDuo__demo", "main")
        self.assertIn("lesson number 99", out)
        self.assertNotIn("lesson number 0 ", out)
        self.assertLess(len(out), W.LESSONS_MAX + 200)
        body = out.split("\n", 1)[1]
        self.assertTrue(body.startswith("- lesson number"))      # no half line at the cut


del Flow

if __name__ == "__main__":
    unittest.main()
