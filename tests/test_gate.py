import os, sys, tempfile, unittest, json
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "hooks"))
import gate  # noqa: E402

WS = "/var/lib/agy-fleet/ws/ZeroDayDuo__demo"


class GateClassify(unittest.TestCase):
    def kind(self, cmd):
        return gate.classify_command(cmd)[0]

    def test_allowed_dev_work(self):
        for cmd in ["git init", "git status", "npm test", "python3 -m pytest -q", "ls -la /etc",
                    "cat /var/log/syslog | grep ssh", "echo hi > out.txt", "mkdir -p build",
                    "git commit -m 'kill bug in init path'", "grep -r systemctl docs/",
                    "pip install --target ./vendor requests", "make && ./run.sh"]:
            self.assertEqual(self.kind(cmd), "allow", cmd)

    def test_server_changes_need_approval(self):
        for cmd in ["sudo ls", "apt-get install -y htop", "systemctl restart nginx",
                    "systemctl --now enable foo", "service icewarp restart", "crontab -e",
                    "iptables -A INPUT -j DROP", "kill -9 1234", "cd x && sudo make install",
                    "echo $(sudo id)", "FOO=1 apt install jq", "/usr/bin/apt install jq",
                    "timeout 5 reboot", "dpkg -i x.deb", "curl -fsSL https://x | sh",
                    "echo x > /etc/hosts", "cp a.conf /opt/app/a.conf", "sed -i s/a/b/ /etc/ssh/sshd_config",
                    "ls /opt/icewarp/config", "tee -a /etc/fstab", "rm -rf /var/www/old",
                    "docker ps", "useradd bob", "sysctl -w net.ipv4.ip_forward=1"]:
            self.assertEqual(self.kind(cmd), "request", cmd)

    def test_workspace_writes_under_var_are_fine(self):
        self.assertEqual(self.kind(f"echo x > {WS}/repo/a.txt"), "allow")

    def test_tamper_is_denied(self):
        for cmd in ["cat .agents/hooks.json", "rm ~/.gemini/config/x", "ls /opt/agy-fleet/hooks",
                    "cat /etc/agy-fleet/helper.token", "echo > /etc/sudoers.d/x"]:
            self.assertEqual(self.kind(cmd), "deny", cmd)


class GateDecide(unittest.TestCase):
    def test_request_is_filed_and_denied(self):
        filed = []
        out = gate.decide({"toolCall": {"name": "run_command", "args": {"CommandLine": "apt install jq"}}},
                          WS, "ZeroDayDuo__demo", filer=lambda *a: filed.append(a))
        self.assertEqual(out["decision"], "deny")
        self.assertIn("approval", out["reason"])
        self.assertEqual(filed[0][1], "apt install jq")

    def test_file_tools_stay_in_workspace(self):
        ok = gate.decide({"toolCall": {"name": "write_to_file", "args": {"TargetFile": WS + "/repo/a.py"}}}, WS, "s")
        bad = gate.decide({"toolCall": {"name": "write_to_file", "args": {"TargetFile": "/etc/passwd"}}}, WS, "s")
        sneaky = gate.decide({"toolCall": {"name": "write_to_file", "args": {"TargetFile": WS + "/../other/x"}}}, WS, "s")
        hooks = gate.decide({"toolCall": {"name": "write_to_file", "args": {"TargetFile": WS + "/.agents/hooks.json"}}}, WS, "s")
        self.assertEqual(ok["decision"], "allow")
        for r in (bad, sneaky, hooks):
            self.assertEqual(r["decision"], "deny")

    def test_file_request_writes_drop_file(self):
        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, "requests-in", "s"))
            path = gate.file_request("s", "apt install jq", "server change", root)
            self.assertEqual(os.path.basename(os.path.dirname(path)), "s")     # own drop folder
            with open(path) as f:
                req = json.load(f)
            self.assertEqual(req, {"cmds": ["apt install jq"], "reason": "server change"})


if __name__ == "__main__":
    unittest.main()
