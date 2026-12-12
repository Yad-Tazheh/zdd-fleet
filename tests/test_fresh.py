import json, os, sys, tempfile, threading, unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from fleet import session as S, watcher as W  # noqa: E402
from fleet.common import DEFAULTS  # noqa: E402
from tests.test_watcher import Flow, task, SLUG  # noqa: E402

FLASH, LOW = "gemini-4-hydrogen-high", "gemini-4-hydrogen-low"


class FakeProc:
    def __init__(self):
        self.sent, self.dead = [], False
        self.stdin = self

    def write(self, s):
        self.sent.append(s)

    def flush(self):
        pass

    def poll(self):
        return 0 if self.dead else None

    def terminate(self):
        self.dead = True


class Decide(unittest.TestCase):
    def test_restart_rules(self):
        self.assertFalse(S.needs_restart(True, FLASH, True, FLASH))    # new task, empty conversation
        self.assertTrue(S.needs_restart(True, FLASH, False, FLASH))    # new task, used conversation
        self.assertFalse(S.needs_restart(False, "", False, FLASH))     # follow-up keeps its conversation
        self.assertTrue(S.needs_restart(False, LOW, True, FLASH))      # other model

    def test_parse_strips_control_fields_and_bad_models(self):
        line = json.dumps({"event": "user", "message": {"role": "user", "content": "hi"},
                           "fresh": True, "model": "x; rm -rf /"})
        msg, fresh, model = S.parse_message(line)
        self.assertEqual(msg, {"event": "user", "message": {"role": "user", "content": "hi"}})
        self.assertTrue(fresh)
        self.assertEqual(model, "")
        self.assertIsNone(S.parse_message("not json"))


class Feeder(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.p = {k: os.path.join(self.d, k) for k in ("inbox", "cursor", "conversation", "live")}
        self.p["session"] = self.d

    def put(self, **kw):
        with open(self.p["inbox"], "a") as f:
            f.write(json.dumps({"event": "user", "message": {"role": "user", "content": "x"}, **kw}) + "\n")

    def run_feeder(self, proc, clean, model=FLASH):
        stop = threading.Event()
        self.restarting = threading.Event()
        t = threading.Thread(target=S.feeder, args=(proc, self.p, stop, clean, model, self.restarting), daemon=True)
        t.start(); t.join(1.0); stop.set(); proc.dead = True; t.join(3)

    def cursor(self):
        return open(self.p["cursor"]).read() if os.path.exists(self.p["cursor"]) else "0"

    def test_new_task_on_used_conversation_restarts_without_losing_the_message(self):
        open(self.p["conversation"], "w").write("old-conv")
        self.put(fresh=True, model=FLASH)
        proc = FakeProc()
        self.run_feeder(proc, clean=False)
        self.assertEqual(proc.sent, [])                               # not sent to the old conversation
        self.assertTrue(self.restarting.is_set())                     # agy's dying "cancelled" result is dropped
        self.assertFalse(os.path.exists(self.p["conversation"]))      # next start is a new one
        self.assertEqual(self.cursor(), "0")                          # message still waiting
        proc2 = FakeProc()
        self.run_feeder(proc2, clean=True)                            # the restarted session
        self.assertEqual(len(proc2.sent), 1)
        self.assertNotIn("fresh", proc2.sent[0])
        self.assertEqual(self.cursor(), "1")

    def test_follow_up_stays_in_the_conversation(self):
        open(self.p["conversation"], "w").write("conv")
        self.put(fresh=False, model="")
        proc = FakeProc()
        self.run_feeder(proc, clean=False)
        self.assertEqual(len(proc.sent), 1)
        self.assertTrue(os.path.exists(self.p["conversation"]))
        self.assertFalse(self.restarting.is_set())

    def test_model_change_is_recorded_for_the_next_start(self):
        self.put(fresh=True, model=LOW)
        proc = FakeProc()
        self.run_feeder(proc, clean=True)
        self.assertEqual(proc.sent, [])
        self.assertEqual(open(S.model_file(self.p)).read(), LOW)

    def test_second_message_after_first_is_not_clean(self):
        self.put(fresh=True, model=FLASH)
        self.put(fresh=True, model=FLASH)                             # a second task queued behind it
        proc = FakeProc()
        self.run_feeder(proc, clean=True)
        self.assertEqual(len(proc.sent), 1)
        self.assertEqual(self.cursor(), "1")


class PickModel(unittest.TestCase):
    def test_allow_list(self):
        cfg = dict(DEFAULTS)
        self.assertEqual(cfg["model"], "gemini-4-hydrogen-high")
        for m in ("gemini-4-hydrogen-high", "gemini-4-hydrogen-xhigh", "gemini-4-hydrogen-medium", "gemini-4-hydrogen-low"):
            self.assertEqual(W.pick_model([{"name": "agy-task"}, {"name": f"model:{m}"}], cfg), m)
        self.assertEqual(W.pick_model([{"name": "model:gemini-3.8-flash-high"}], cfg), "")
        self.assertEqual(W.pick_model([{"name": "model:made-up-9000"}], cfg), "")
        self.assertEqual(W.pick_model(None, cfg), "")


class WatcherMarksTasksFresh(Flow):
    def test_task_is_fresh_once_and_follow_up_is_not(self):
        t = task()
        t["labels"] = [{"name": f"model:{LOW}"}]
        self.gh.tasks = [t]
        self.w.tick()
        first = self.inbox()[-1]
        self.assertTrue(first["fresh"])
        self.assertEqual(first["model"], LOW)
        self.assertFalse(self.w.state["slugs"][SLUG]["pending_item"].get("fresh", False))   # a retry is not fresh

    def test_default_model_when_no_label(self):
        self.gh.tasks = [task()]
        self.w.tick()
        self.assertEqual(self.inbox()[-1]["model"], self.w.cfg["model"])


del Flow   # do not run the imported base tests twice

if __name__ == "__main__":
    unittest.main()
