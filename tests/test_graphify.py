import os, shutil, subprocess, sys, tempfile, unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from fleet import session as S  # noqa: E402
from hooks import gate  # noqa: E402

REAL = shutil.which("graphify")


class RefreshGraph(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        subprocess.run(["git", "init", "-q", self.d], check=True)
        with open(os.path.join(self.d, "m.py"), "w") as f:
            f.write("def a():\n    return 1\n\ndef b():\n    return a()\n")

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def test_missing_graphify_is_not_fatal(self):
        msg = S.refresh_graph(self.d, graphify=os.path.join(self.d, "nope"))
        self.assertIn("not installed", msg)
        self.assertFalse(os.path.exists(os.path.join(self.d, "graphify-out")))

    def test_committed_graph_is_left_alone(self):
        os.makedirs(os.path.join(self.d, "graphify-out"))
        with open(os.path.join(self.d, "graphify-out", "graph.json"), "w") as f:
            f.write("{}")
        subprocess.run(["git", "-C", self.d, "add", "graphify-out"], check=True)
        msg = S.refresh_graph(self.d, graphify=sys.executable)   # would fail loudly if it were run
        self.assertIn("committed", msg)
        self.assertEqual(open(os.path.join(self.d, "graphify-out", "graph.json")).read(), "{}")

    def test_failure_is_reported_not_raised(self):
        # sys.executable exists but "python update ." exits non-zero
        self.assertIn("failed", S.refresh_graph(self.d, graphify=sys.executable))

    @unittest.skipUnless(REAL, "graphify not installed on this machine")
    def test_real_build_is_excluded_from_git(self):
        msg = S.refresh_graph(self.d, graphify=REAL)
        self.assertIn("code graph ready", msg)
        self.assertTrue(os.path.exists(os.path.join(self.d, "graphify-out", "graph.json")))
        status = subprocess.run(["git", "-C", self.d, "status", "--porcelain"], capture_output=True, text=True).stdout
        self.assertNotIn("graphify-out", status)
        S.refresh_graph(self.d, graphify=REAL)                   # second run must not duplicate the exclude
        ex = open(os.path.join(self.d, ".git", "info", "exclude")).read()
        self.assertEqual(ex.count("graphify-out/"), 1)


class GateAllowsGraphify(unittest.TestCase):
    def test_graph_commands_are_not_server_changes(self):
        for c in ('graphify update .', 'graphify query "where is x"', 'cd repo && graphify explain "foo"'):
            self.assertEqual(gate.classify_command(c)[0], "allow", c)


if __name__ == "__main__":
    unittest.main()
