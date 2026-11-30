"""run.sh preflight (final review #10). A fake `claude` on PATH records whether the
session would have started; the real CLI is never run."""
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


@unittest.skipUnless(os.path.exists("/usr/bin/python3") and shutil.which("perl") and os.path.exists("/bin/bash"),
                     "run.sh needs /usr/bin/python3, perl and bash")
class RunShPreflightTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(self.tmp), True)
        self.repo = self.tmp / "repo"
        shutil.copytree(str(ROOT / "fleet-doctor"), str(self.repo / "fleet-doctor"),
                        ignore=shutil.ignore_patterns("__pycache__"))
        self.home = self.tmp / "home"
        bindir = self.home / ".local" / "bin"
        bindir.mkdir(parents=True)
        self.marker = self.tmp / "claude-ran"
        fake = bindir / "claude"
        fake.write_text("#!/bin/sh\ntouch '%s'\nexit 0\n" % self.marker)
        fake.chmod(0o755)
        self.fleet = self.tmp / "fleet"

    def _run(self):
        env = {"HOME": str(self.home), "FLEET_HOME": str(self.fleet), "FLEET_REPO": str(self.repo),
               "FLEET_DRY_RUN": "1", "PATH": "/usr/bin:/bin"}
        return subprocess.run(["/bin/bash", str(self.repo / "fleet-doctor" / "deploy" / "run.sh")],
                              env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=60)

    def _set_matcher(self, matcher):
        p = self.repo / "fleet-doctor" / "deploy" / "settings.json"
        data = json.loads(p.read_text())
        data["hooks"]["PreToolUse"][0]["matcher"] = matcher
        p.write_text(json.dumps(data))

    def test_narrow_matcher_aborts(self):
        self._set_matcher("Bash")
        proc = self._run()
        self.assertEqual(proc.returncode, 1, proc.stdout)
        self.assertFalse(self.marker.exists(), "session started with a narrow hook matcher")
        self.assertIn("matcher", (self.fleet / "fleet-doctor.log").read_text())

    def test_star_matcher_starts(self):
        proc = self._run()
        self.assertEqual(proc.returncode, 0, proc.stdout)
        self.assertTrue(self.marker.exists())

    def test_failed_pull_is_logged_and_the_check_still_runs(self):
        # A checkout whose pull fails (here: no origin remote) must not stop the check silently.
        repo = self.fleet / "repo"
        shutil.copytree(str(self.repo), str(repo))
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        env = {"HOME": str(self.home), "FLEET_HOME": str(self.fleet), "FLEET_DRY_RUN": "1",
               "PATH": "/usr/bin:/bin"}
        proc = subprocess.run(["/bin/bash", str(repo / "fleet-doctor" / "deploy" / "run.sh")],
                              env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stdout)
        self.assertIn("git pull failed", (self.fleet / "fleet-doctor.log").read_text())
        self.assertTrue(self.marker.exists(), "the check should run on the code it has")


if __name__ == "__main__":
    unittest.main()
