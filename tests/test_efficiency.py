import os, sys, unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from fleet import session as S, watcher as W  # noqa: E402

APT = """Reading package lists...
Building dependency tree...
The following NEW packages will be installed:
  jq libjq1 libonig5
Get:1 https://mirror.example/ubuntu noble/main arm64 libonig5 [172 kB]
(Reading database ...
(Reading database ... 5%
(Reading database ... 95%
Preparing to unpack .../jq_1.7.1_arm64.deb ...
Unpacking jq (1.7.1) ...
Setting up jq (1.7.1) ...
"""


class Tally(unittest.TestCase):
    def ev(self, typ, state="DONE", tok=None):
        su = {"state": state, "step_type": typ}
        if tok is not None:
            su["usage"] = {"total_tokens": tok}
        return {"event": "step_update", "step_update": su}

    def test_counts_done_steps_only(self):
        use = {"tokens": 0, "steps": 0, "tools": 0}
        for e in (self.ev("agent_response", tok=2500), self.ev("agent_response", tok=3000),
                  self.ev("tool"), self.ev("tool", state="ACTIVE"),
                  self.ev("agent_response", tok="lots"), self.ev("agent_response", tok=-5),
                  {"event": "init", "tools": ["x"]}):
            S.tally(e, use)
        self.assertEqual(use, {"tokens": 5500, "steps": 4, "tools": 1})


class Trim(unittest.TestCase):
    def test_progress_noise_is_dropped(self):
        out = W.trim_output(APT, 0)
        self.assertNotIn("Reading database", out)
        self.assertNotIn("Get:1", out)
        self.assertIn("Setting up jq", out)
        self.assertIn("jq libjq1 libonig5", out)

    def test_success_is_short_and_failure_keeps_more(self):
        long = "\n".join(f"line {i}" for i in range(200))
        ok, bad = W.trim_output(long, 0), W.trim_output(long, 1)
        self.assertIn("[188 earlier lines left out]", ok)
        self.assertIn("line 199", ok)
        self.assertNotIn("line 100\n", ok)
        self.assertIn("line 160\n", bad)
        self.assertLessEqual(len(ok), 1300)
        self.assertLessEqual(len(bad), 3100)

    def test_short_output_is_untouched(self):
        self.assertEqual(W.trim_output("done\n", 0), "done")


class Usage(unittest.TestCase):
    def test_running_total(self):
        t = {}
        a = W.usage_line({"tokens": 190000, "steps": 16, "tools": 15}, t)
        b = W.usage_line({"tokens": 1000, "steps": 2, "tools": 0}, t)
        self.assertIn("190,000 tokens, 16 steps, 15 tool calls", a)
        self.assertIn("Task total: 191,000 tokens over 2 turn(s)", b)

    def test_bad_numbers_count_as_zero(self):
        t = {"tokens": "x"}
        line = W.usage_line({"tokens": "/approve 1 abc", "steps": True, "tools": -3}, t)
        self.assertIn("this turn: 0 tokens, 0 steps, 0 tool calls", line)
        self.assertNotIn("approve", line)
        self.assertEqual(t["tokens"], 0)


if __name__ == "__main__":
    unittest.main()
