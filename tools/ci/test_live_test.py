import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

SCRIPT = pathlib.Path(__file__).resolve().parents[1] / "live_test.py"
FAKE_APP = '''import json
import os
from pathlib import Path

DATA = Path(os.environ["DATA_DIR"])
CHECKOUT = os.environ.get("CHECKOUT_DIR")


def gh(path):
    return json.dumps({"head": {"sha": "a" * 40}})


def run_job(repo, number, sha, model, effort):
    (DATA / "findings").mkdir(parents=True, exist_ok=True)
    (DATA / "findings" / f"{number}-{model}.json").write_text('{"from": "live test"}')
    if os.environ.get("FAKE_FAILS"):
        raise RuntimeError("the model failed")
    return sha


def load_review(repo, number, sha, model):
    return {"verified": True, "repo_access": CHECKOUT is None, "draft": "draft text", "text": "final text"}
'''


class LiveTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name)
        self.server = self.root / "server-data"
        (self.server / "findings").mkdir(parents=True)
        self.theirs = self.server / "findings" / "7-sonnet.json"
        self.theirs.write_text('{"from": "server"}')
        (self.root / "app").mkdir()
        (self.root / "app" / "pr_review.py").write_text(FAKE_APP)

    def live_test(self, **extra):
        env = dict(os.environ, DATA_DIR=str(self.server), PYTHONPATH=str(self.root / "app"), CHECKOUT_DIR=str(self.root / "checkouts"), PYTHONUTF8="1", **extra)
        with open(SCRIPT, "rb") as script:
            return subprocess.run([sys.executable, "-", "acme/repo", "7", "sonnet"], stdin=script, capture_output=True, text=True, env=env, cwd=self.root, timeout=60)

    def leftovers(self):
        return sorted(p.name for p in self.server.iterdir())

    def test_a_run_for_the_same_pull_request_and_model_leaves_the_servers_data_alone(self):
        run = self.live_test()
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(self.theirs.read_text(), '{"from": "server"}')
        self.assertEqual(sorted(p.name for p in (self.server / "findings").iterdir()), ["7-sonnet.json"])
        self.assertEqual(self.leftovers(), ["findings"])
        self.assertIn("---- FINAL ----\nfinal text", run.stdout.replace("\r\n", "\n"))
        self.assertIn("data folder (deleted afterwards)", run.stdout)

    def test_the_run_uses_its_own_data_folder_and_checkouts(self):
        run = self.live_test()
        folder = next(line for line in run.stdout.splitlines() if line.startswith("data folder")).split(") ", 1)[1].strip()
        self.assertEqual(pathlib.Path(folder).parent, self.server)
        self.assertTrue(pathlib.Path(folder).name.startswith(".live-test-"))
        self.assertIn("repo_access True", run.stdout)

    def test_a_failed_run_still_removes_its_folder(self):
        run = self.live_test(FAKE_FAILS="1")
        self.assertNotEqual(run.returncode, 0)
        self.assertIn("the model failed", run.stderr)
        self.assertEqual(self.leftovers(), ["findings"])
        self.assertEqual(self.theirs.read_text(), '{"from": "server"}')


if __name__ == "__main__":
    unittest.main()
