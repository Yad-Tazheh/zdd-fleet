import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from boss import fleet_approve as A  # noqa: E402
from fleet.common import DEFAULTS  # noqa: E402


def find_bash():
    """Git for Windows bash or POSIX bash; never the WSL launcher in System32."""
    cands = [shutil.which("bash")]
    git = shutil.which("git")
    if git:
        cands.append(os.path.join(os.path.dirname(os.path.dirname(git)), "bin", "bash.exe"))
    for c in cands:
        if c and os.path.isfile(c) and "system32" not in c.lower():
            return c
    return None


BASH = find_bash()

GH_STUB = """#!/bin/bash
d=$(dirname "$0")
echo "$*" >> "$d/gh.log"
case "$1 $2" in
  "issue create") echo "https://github.com/org/repo/issues/1"; exit 0;;
  "api repos/"*"/comments"*) printf '%s\n' "${GH_COMMENTS:-[]}"; exit 0;;
  "api repos/"*) echo '{"sha":"111","content":""}'; exit 0;;
  "api -X"*) echo '{"commit":{"sha":"abcdef1234567"}}'; exit 0;;
  "issue comment"*) exit 0;;
  *) exit 0;;
esac
"""


class PluginKitFiles(unittest.TestCase):
    def test_plugin_and_marketplace_json(self):
        plugin = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
        market = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text(encoding="utf-8"))
        self.assertEqual(plugin["name"], "zdd-fleet")
        self.assertEqual(plugin["version"], "0.1.0")
        self.assertEqual(plugin["author"]["name"], "ZeroDayDuo")
        self.assertTrue(plugin.get("description"))
        self.assertTrue(plugin.get("license"))
        self.assertIsInstance(plugin.get("keywords"), list)
        self.assertTrue(plugin["keywords"])
        self.assertEqual(market["plugins"][0]["name"], "zdd-fleet")
        self.assertEqual(market["plugins"][0]["source"], "./")

    def test_commands_and_skill_and_docs(self):
        expected = {
            "fleet-task.md": "boss/fleet-task.sh",
            "fleet-run.md": "boss/fleet-run.sh",
            "fleet-status.md": "boss/fleet-status.sh",
            "fleet-lesson.md": "boss/fleet-lesson.sh",
            "fleet-approve.md": "boss/fleet-approve.sh",
        }
        for name, script in expected.items():
            text = (ROOT / "commands" / name).read_text(encoding="utf-8")
            self.assertTrue(text.startswith("---\n"), name)
            self.assertIn("description:", text, name)
            self.assertIn("argument-hint:", text, name)
            self.assertIn("${CLAUDE_PLUGIN_ROOT}/" + script, text, name)

        approve_text = (ROOT / "commands" / "fleet-approve.md").read_text(encoding="utf-8").lower()
        self.assertIn("show", approve_text)
        self.assertIn("yes in chat", approve_text)

        skill_lines = (ROOT / "skills" / "fleet-boss" / "SKILL.md").read_text(encoding="utf-8").splitlines()
        self.assertLess(len(skill_lines), 150)

        quickstart = (ROOT / "docs" / "QUICKSTART.md").read_text(encoding="utf-8")
        step_headings = [ln for ln in quickstart.splitlines() if ln.startswith("## ")]
        self.assertGreaterEqual(len(step_headings), 5)
        self.assertLessEqual(len(step_headings), 10)

        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("Install as a plugin", readme)
        self.assertIn("docs/QUICKSTART.md", readme)

        env_ex = (ROOT / "boss.env.example").read_text(encoding="utf-8")
        for key in ("FLEET_ORG", "FLEET_BOT", "FLEET_DEFAULT_HOST", "FLEET_DEFAULT_MODEL"):
            self.assertIn(key + "=", env_ex)

    def test_common_defaults_are_generic_and_hydrogen(self):
        self.assertEqual(DEFAULTS["org"], "")
        self.assertEqual(DEFAULTS["fleet_repo"], "")
        self.assertEqual(DEFAULTS["alert_repo"], "")
        self.assertEqual(DEFAULTS["model"], "gemini-4-hydrogen-high")
        for variant in ("high", "xhigh", "medium", "low"):
            self.assertIn(f"gemini-4-hydrogen-{variant}", DEFAULTS["models"])
        self.assertFalse(any("3.8" in m for m in DEFAULTS["models"]))

    def test_fleet_approve_loads_boss_env_without_overriding(self):
        with tempfile.TemporaryDirectory() as tmp:
            env_path = Path(tmp) / "boss.env"
            env_path.write_text(
                'FLEET_ORG="EnvOrg"\nFLEET_BOT="env-bot"\n# comment\n',
                encoding="utf-8",
            )
            saved = {k: os.environ.get(k) for k in ("FLEET_ORG", "FLEET_BOT")}
            try:
                os.environ.pop("FLEET_ORG", None)
                os.environ["FLEET_BOT"] = "explicit-bot"
                A.load_boss_env(str(env_path))
                self.assertEqual(os.environ.get("FLEET_ORG"), "EnvOrg")
                self.assertEqual(os.environ.get("FLEET_BOT"), "explicit-bot")
                self.assertEqual(A.qualify_repo("my-repo"), "EnvOrg/my-repo")
                self.assertEqual(A.qualify_repo("Other/my-repo"), "Other/my-repo")
            finally:
                for k, v in saved.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v


@unittest.skipUnless(BASH, "bash is not available")
class ScriptsAndConfig(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)
        (self.dir / "gh").write_text(GH_STUB, encoding="utf-8", newline="\n")
        (self.dir / "gh").chmod(0o755)
        (self.dir / "task.md").write_text("## Files\n- a\n## Done when\n- ok\n", encoding="utf-8", newline="\n")
        self.home = self.dir / "home"
        self.cfg_dir = self.home / ".config" / "zdd-fleet"
        self.cfg_dir.mkdir(parents=True)

    def env(self, **extra):
        e = dict(os.environ, PATH=str(self.dir) + os.pathsep + os.environ["PATH"],
                 HOME=str(self.home), PYTHONUTF8="1")
        for k in ("FLEET_ORG", "FLEET_BOT", "FLEET_DEFAULT_HOST", "FLEET_DEFAULT_MODEL", "FLEET_BOSS_ENV"):
            e.pop(k, None)
        e.update(extra)
        return e

    def run_sh(self, rel_path, *args, **env_extra):
        return subprocess.run(
            [BASH, (ROOT / rel_path).as_posix(), *args],
            capture_output=True, text=True, encoding="utf-8", env=self.env(**env_extra), timeout=30,
        )

    def log(self):
        p = self.dir / "gh.log"
        return p.read_text(encoding="utf-8") if p.exists() else ""

    def test_all_shell_scripts_pass_syntax_check(self):
        for sh in list((ROOT / "boss").glob("*.sh")) + list((ROOT / "install").glob("*.sh")):
            r = subprocess.run([BASH, "-n", sh.as_posix()], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, f"{sh}: {r.stderr}")

    def test_install_help_and_dry_run_make_no_changes(self):
        h = self.run_sh("install/install.sh", "--help")
        self.assertEqual(h.returncode, 0, h.stderr)
        self.assertIn("--org", h.stdout)
        self.assertIn("--host", h.stdout)

        bad = self.run_sh("install/install.sh", "--host", "worker1", "--owner", "alice")
        self.assertEqual(bad.returncode, 2)

        dry = self.run_sh(
            "install/install.sh", "--org", "example-org", "--host", "worker-1",
            "--owner", "alice", "--bot", "example-bot", "--hide", "/opt/secret",
        )
        self.assertEqual(dry.returncode, 0, dry.stderr)
        self.assertIn("DRY RUN", dry.stdout)
        self.assertIn('"org": "example-org"', dry.stdout)
        self.assertIn('"host": "worker-1"', dry.stdout)
        self.assertIn('"fleet_repo": "example-org/zdd-fleet"', dry.stdout)
        self.assertNotIn("ZeroDayDuo", dry.stdout)

    def test_boss_scripts_read_boss_env_and_preserve_legacy_values(self):
        (self.cfg_dir / "boss.env").write_text(
            "FLEET_ORG=ZeroDayDuo\n"
            "FLEET_BOT=zdd-fleet\n"
            "FLEET_DEFAULT_HOST=mail\n"
            "FLEET_DEFAULT_MODEL=gemini-4-hydrogen-high\n",
            encoding="utf-8",
        )
        r = self.run_sh("boss/fleet-task.sh", "-R", "demo", "-t", "hi", "-f", (self.dir / "task.md").as_posix())
        self.assertEqual(r.returncode, 0, r.stderr)
        log = self.log()
        self.assertIn("label create host:mail -R ZeroDayDuo/demo", log)
        self.assertNotIn("host:xdr", log)
        self.assertIn("label create model:gemini-4-hydrogen-high -R ZeroDayDuo/demo", log)
        self.assertIn("issue create -R ZeroDayDuo/demo", log)

        s = self.run_sh("boss/fleet-status.sh")
        self.assertEqual(s.returncode, 0, s.stderr)
        self.assertIn("search issues --owner ZeroDayDuo", self.log())
        self.assertIn("zdd-fleet", self.log())

        nr = self.run_sh("boss/new-repo.sh", "sample", "desc")
        self.assertEqual(nr.returncode, 0, nr.stderr)
        self.assertIn("repo create ZeroDayDuo/sample", self.log())

        nr2 = self.run_sh("boss/new-repo.sh", "OtherOrg/sample", "desc")
        self.assertEqual(nr2.returncode, 0, nr2.stderr)
        self.assertIn("repo create OtherOrg/sample", self.log())

        ls = self.run_sh("boss/fleet-lesson.sh", "-R", "demo", "check jq")
        self.assertEqual(ls.returncode, 0, ls.stderr)
        self.assertIn("api repos/ZeroDayDuo/demo/contents/.agents/LESSONS.md", self.log())

        rj = self.run_sh("boss/fleet-approve.sh", "reject", "demo", "3", "1")
        self.assertEqual(rj.returncode, 0, rj.stderr)
        self.assertIn("issue comment 3 -R ZeroDayDuo/demo -b /reject 1", self.log())

        cmd = "systemctl restart nginx"
        sha = hashlib.sha256(cmd.encode("ascii")).hexdigest()
        card = (
            "🔐 **Approval #7** for agy@mail\n\n"
            "Plan: 1 command(s)\n"
            f"1.\n````text\n{cmd}\n````\n\n"
            f"plan sha256 `{sha}`"
        )
        comments_json = json.dumps([{"user": {"login": "zdd-fleet"}, "body": card}])
        sh = self.run_sh("boss/fleet-approve.sh", "show", "demo", "3", "7", GH_COMMENTS=comments_json)
        self.assertEqual(sh.returncode, 0, sh.stderr)
        self.assertIn("VERIFIED card #7 for agy@mail", sh.stdout)
        self.assertIn(cmd, sh.stdout)

        ap = self.run_sh("boss/fleet-approve.sh", "approve", "demo", "3", "7", GH_COMMENTS=comments_json)
        self.assertEqual(ap.returncode, 0, ap.stderr)
        self.assertIn(f"issue comment 3 -R ZeroDayDuo/demo -b /approve 7 {sha[:16]}", self.log())

    def test_boss_scripts_fail_cleanly_when_required_config_missing(self):
        self.assertEqual(self.run_sh("boss/fleet-status.sh").returncode, 2)
        self.assertEqual(self.run_sh("boss/new-repo.sh", "demo").returncode, 2)
        self.assertEqual(
            self.run_sh("boss/fleet-task.sh", "-R", "org/demo", "-t", "hi", "-f", (self.dir / "task.md").as_posix()).returncode,
            2,
        )


if __name__ == "__main__":
    unittest.main()
