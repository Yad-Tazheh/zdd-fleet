import io, json, os, subprocess, sys, tempfile, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from fleet import dsh as D, session as S, watcher as W  # noqa: E402
from fleet.common import DEFAULTS, paths  # noqa: E402

ROOT = os.path.join(os.path.dirname(__file__), "..")
SID = "session-aacc1542-a5ac-4c54-b3ae-bb54cd4d493b"
CFG = dict(DEFAULTS, host="xdr", dsh_bin="/x/dsh", dsh_provider="prov", dsh_model="big/model-1",
           dsh_models=["big/model-1", "small"], workers=["agy", "dsh"])
# shape captured from a real `dsh --json` run (2026-11-15)
EVENTS = [
    {"type": "session", "sessionId": SID, "cwd": "/w"},
    {"type": "status", "phase": "turn_start", "turn": 1},
    {"type": "thinking", "text": "hm"},
    {"type": "tool_call", "callId": "c1", "tool": "bash", "input": {"command": "git status"}},
    {"type": "tool_result", "callId": "c1", "status": "completed", "result": "clean"},
    {"type": "status", "phase": "step_end", "turn": 1, "step": 1, "usage": {"totalTokens": 100}},
    {"type": "text", "text": "Committed abc."},
    {"type": "status", "phase": "step_end", "turn": 1, "step": 2, "usage": {"totalTokens": 50}},
    {"type": "status", "phase": "turn_end", "turn": 1, "reason": {"kind": "completed"}},
    {"type": "final", "sessionId": SID, "reason": {"kind": "completed"}, "text": "Committed abc."},
]


def turn(events):
    t = D.Turn()
    for e in events:
        t.feed(e)
    return t


class Events(unittest.TestCase):
    def test_success_result_line(self):
        r = turn(EVENTS).result(0)
        self.assertEqual((r["status"], r["response"], r["conversation_id"]), ("SUCCESS", "Committed abc.", SID))
        self.assertEqual((r["tokens"], r["steps"], r["tools"]), (150, 2, 1))

    def test_nonzero_exit_is_an_error(self):
        r = turn(EVENTS[:6]).result(1, "dsh: provider_error: 503\n")
        self.assertEqual(r["status"], "ERROR")
        self.assertIn("503", r["error"])

    def test_turn_end_error_wins_over_exit_code(self):
        ev = EVENTS[:8] + [{"type": "status", "phase": "turn_end", "reason": {
            "kind": "error", "error": {"code": "llm_failed", "message": "boom"}}}, EVENTS[-1]]
        r = turn(ev).result(0)
        self.assertEqual((r["status"], r["error"]), ("ERROR", "llm_failed: boom"))

    def test_no_final_event_is_an_error(self):
        self.assertEqual(turn(EVENTS[:-1]).result(0)["status"], "ERROR")

    def test_bad_session_id_and_token_values_are_dropped(self):
        t = turn([{"type": "session", "sessionId": "../../etc"},
                  {"type": "status", "phase": "step_end", "usage": {"totalTokens": "many"}}])
        self.assertEqual((t.session, t.use["tokens"]), ("", 0))


class Argv(unittest.TestCase):
    def test_fresh_and_resume(self):
        a = D.build_argv(CFG, "/p.yml")
        self.assertEqual(a, ["/x/dsh", "--profile", "fleet", "--patch", "/p.yml", "--json", "-"])
        b = D.build_argv(CFG, "/p.yml", SID)
        self.assertEqual(b[-3:], ["--session-id", SID, "-"])

    def test_model_allow_list(self):
        self.assertEqual(D.pick_model("small", CFG), "small")
        self.assertEqual(D.pick_model("gemini-4-hydrogen-high", CFG), "big/model-1")
        self.assertEqual(D.pick_model("", CFG), "big/model-1")

    def test_worker_of(self):
        self.assertEqual(D.worker_of('{"event":"user","worker":"dsh"}'), "dsh")
        self.assertEqual(D.worker_of('{"event":"user"}'), "agy")          # old inbox lines
        self.assertEqual(D.worker_of('{"worker":"rm -rf"}'), "agy")
        self.assertEqual(D.worker_of("not json"), "agy")


class FakeProc:
    def __init__(self, lines, code=0):
        self.stdin, self.stdout, self.code = io.StringIO(), iter(lines), code
        self.stdin.close = lambda: None

    def wait(self):
        return self.code


def inbox_line(text, worker="dsh", fresh=True, model=""):
    return json.dumps({"event": "user", "message": {"role": "user", "content": text},
                       "fresh": fresh, "model": model, "worker": worker})


class Run(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.p = paths("Org__demo", self.tmp.name)
        os.makedirs(self.p["session"])
        os.makedirs(self.p["ws"])
        self.live = []
        self.calls = []

    def tearDown(self):
        self.tmp.cleanup()

    def popen(self, lines, code=0):
        def fake(argv, **kw):
            self.calls.append((argv, kw))
            self.proc = FakeProc([json.dumps(e) + "\n" for e in lines], code)
            return self.proc
        return fake

    def note(self, p, line):
        self.live.append(line)

    def test_run_writes_result_audit_and_session(self):
        r = D.run_task(self.p, CFG, "do it", True, "small", self.note, popen=self.popen(EVENTS))
        self.assertEqual(r["status"], "SUCCESS")
        argv, kw = self.calls[0]
        self.assertNotIn("--session-id", argv)
        self.assertEqual(kw["cwd"], self.p["ws"])
        self.assertEqual(kw["env"]["DSH_PERMISSION_MODE"], "danger-full-access")
        self.assertIn('model: "small"', open(os.path.join(self.p["session"], "dsh-model.patch.yml")).read())
        self.assertTrue(self.proc.stdin.getvalue().endswith("do it"))
        self.assertEqual(open(D.session_file(self.p)).read(), SID)
        self.assertEqual(len(open(self.p["results_log"]).read().splitlines()), 1)
        audit = json.loads(open(os.path.join(self.p["session"], "tool-audit.jsonl")).read().splitlines()[0])
        self.assertEqual(audit["tool"], "bash")
        self.assertEqual(len(open(self.p["raw"]).read().splitlines()), len(EVENTS))
        # a follow-up continues the same dsh session
        D.run_task(self.p, CFG, "more", False, "", self.note, popen=self.popen(EVENTS))
        self.assertEqual(self.calls[1][0][-3:], ["--session-id", SID, "-"])
        self.assertEqual(self.proc.stdin.getvalue(), "more")            # rules only on a new task

    def test_missing_binary_gives_an_error_result(self):
        def boom(argv, **kw):
            raise FileNotFoundError("no dsh")
        r = D.run_task(self.p, CFG, "x", True, "", self.note, popen=boom)
        self.assertEqual(r["status"], "ERROR")
        self.assertIn("FileNotFoundError", r["error"])
        self.assertEqual(len(open(self.p["results_log"]).read().splitlines()), 1)

    def test_unset_provider_gives_an_error_result(self):
        r = D.run_task(self.p, dict(CFG, dsh_provider=""), "x", True, "", self.note, popen=self.popen(EVENTS))
        self.assertEqual(r["status"], "ERROR")
        self.assertEqual(self.calls, [])

    def test_loop_runs_dsh_messages_and_hands_agy_ones_back(self):
        with open(self.p["inbox"], "w") as f:
            f.write(inbox_line("one") + "\n" + inbox_line("two", fresh=False) + "\n" + inbox_line("three", worker="agy") + "\n")
        ran = []
        D.set_worker(self.p, "dsh")
        D.loop("Org__demo", CFG, self.p, S.parse_message, self.note,
               runner=lambda p, cfg, text, fresh, want, live: ran.append((text, fresh)))
        self.assertEqual(ran, [("one", True), ("two", False)])
        self.assertEqual(open(self.p["cursor"]).read(), "2")            # the agy message is still to deliver
        self.assertEqual(D.current_worker(self.p), "agy")

    def test_agy_feeder_hands_a_dsh_message_to_dsh(self):
        class Proc:
            terminated = False
            stdin = io.StringIO()

            def poll(self):
                return 0 if self.terminated else None

            def terminate(self):
                self.terminated = True
        with open(self.p["inbox"], "w") as f:
            f.write(inbox_line("for dsh") + "\n")
        proc, stop = Proc(), __import__("threading").Event()
        S.feeder(proc, self.p, stop, True, "m")
        self.assertTrue(proc.terminated)
        self.assertEqual(proc.stdin.getvalue(), "")                     # agy never saw it
        self.assertFalse(os.path.exists(self.p["cursor"]))
        self.assertEqual(D.current_worker(self.p), "dsh")


class Routing(unittest.TestCase):
    def test_pick_worker(self):
        self.assertEqual(W.pick_worker([{"name": "agy-task"}, {"name": "worker:dsh"}]), "dsh")
        self.assertEqual(W.pick_worker([{"name": "agy-task"}]), "agy")
        self.assertEqual(W.pick_worker(None), "agy")

    def test_model_label_uses_the_workers_list(self):
        labels = [{"name": "model:small"}]
        self.assertEqual(W.pick_model(labels, CFG, "dsh"), "small")
        self.assertEqual(W.pick_model(labels, CFG, "agy"), "")

    def test_scripts_parse(self):
        for f in ("install/dsh.sh", "bin/dsh", "boss/fleet-task.sh", "boss/_labels.sh"):
            try:
                r = subprocess.run(["bash", "-n", os.path.join(ROOT, f)], capture_output=True, text=True)
            except FileNotFoundError:
                self.skipTest("no bash")
            self.assertEqual(r.returncode, 0, f + r.stderr)

    def test_rules_file_ships(self):
        text = open(os.path.join(ROOT, "hooks", "RULES-dsh.md"), encoding="utf-8").read()
        self.assertIn("Do NOT push", text)
        self.assertTrue(D.with_rules("TASK", os.path.join(ROOT, "hooks", "RULES-dsh.md")).endswith("TASK"))
        self.assertEqual(D.with_rules("TASK", "/nope"), "TASK")


if __name__ == "__main__":
    unittest.main()
