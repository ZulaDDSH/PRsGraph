import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

SCRIPT = pathlib.Path(__file__).resolve().parents[1] / "deploy.sh"
STUBS = {
    # ssh runs its last argument here, so the server half of the script works on a folder in the test's own temp directory
    "ssh": 'for last; do :; done\nexec sh -c "$last"\n',
    "sudo": '[ "$1" = "-n" ] && shift\nexec "$@"\n',
    "docker": 'echo "docker $*" >> "$DOCKER_LOG"\n[ "$1" = exec ] || exit 0\nwhile [ "$1" != pr-review ]; do shift; done\nshift\nexec "$@"\n',
    "sleep": "exit 0\n",
    "scp": 'echo "scp must not be used" >&2\nexit 1\n',
}
CHECK = 'import os, sys\nprint("isolation check", *sys.argv[1:])\nsys.exit(int(os.environ.get("CHECK_EXIT", "0")))\n'


@unittest.skipUnless(os.name == "posix" and shutil.which("flock") and shutil.which("git"), "needs a POSIX shell with flock and git")
class Deploy(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name)
        self.bin, self.repo, self.server = self.root / "bin", self.root / "repo", self.root / "server"
        self.bin.mkdir()
        for name, body in dict(STUBS, python=f'exec "{pathlib.Path(sys.executable).as_posix()}" "$@"\n').items():
            (self.bin / name).write_text("#!/bin/sh\n" + body)
            (self.bin / name).chmod(0o755)
        self.write(self.repo / "app", {"pr_review.py": "new\n", "frontend/page.js": "page\n", "isolation.py": CHECK, "test_x.py": "not shipped\n"})
        git = ["git", "-C", str(self.repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
        for args in (["init", "-q", "-b", "main"], ["add", "-A"], ["commit", "-qm", "app"], ["remote", "add", "origin", str(self.repo)]):
            subprocess.run(git + args, check=True)
        self.write(self.server / "app", {"pr_review.py": "old\n", "gone.py": "removed from main\n", "test_kept.py": "kept\n"})

    def write(self, folder, files):
        for name, text in files.items():
            (folder / name).parent.mkdir(parents=True, exist_ok=True)
            (folder / name).write_text(text)

    def live(self):
        app = self.server / "app"
        return {str(p.relative_to(app)): p.read_text() for p in app.rglob("*") if p.is_file()}

    def deploy(self, **extra):
        env = dict(os.environ, PATH=f"{self.bin}{os.pathsep}{os.environ['PATH']}", DEPLOY_DIR=str(self.server), DOCKER_LOG=str(self.root / "docker.log"),
                   DEPLOY_HOST="stub@invalid.invalid", DEPLOY_KEY=str(self.root / "no-key"), **extra)
        run = subprocess.run(["sh", str(SCRIPT), "test"], cwd=self.repo, env=env, capture_output=True, text=True, timeout=60)
        return run.returncode, run.stdout + run.stderr

    def test_main_replaces_the_live_app(self):
        code, out = self.deploy()
        self.assertEqual(code, 0, out)
        self.assertIn("all files match", out)
        self.assertEqual(self.live(), {"pr_review.py": "new\n", "frontend/page.js": "page\n", "isolation.py": CHECK, "test_kept.py": "kept\n"})
        self.assertEqual(len(list(self.server.glob("app-backup-*-test.tgz"))), 1)
        self.assertIn("compose restart pr-review", (self.root / "docker.log").read_text())

    def test_a_failed_isolation_check_in_the_container_stops_the_deploy_before_anything_is_replaced(self):
        before = self.live()
        for status, message in (("3", "reviewer isolation is not ready"), ("1", "the reviewer isolation check could not run")):
            code, out = self.deploy(CHECK_EXIT=status)
            self.assertNotEqual(code, 0, out)
            self.assertIn("isolation check deploy", out)
            self.assertIn(message, out)
            self.assertIn("nothing was changed", out)
        self.assertEqual(self.live(), before)
        self.assertEqual(list(self.server.glob("app-backup-*")), [])
        log = (self.root / "docker.log").read_text()
        self.assertIn("exec -i -u 10001:10001 pr-review", log)
        self.assertNotIn("restart", log)

    def test_the_isolation_check_can_be_skipped_on_purpose(self):
        code, out = self.deploy(CHECK_EXIT="3", DEPLOY_SKIP_ISOLATION_CHECK="1")
        self.assertEqual(code, 0, out)
        self.assertNotIn("docker exec", (self.root / "docker.log").read_text())

    def test_a_second_deploy_changes_nothing_while_one_is_running(self):
        import fcntl
        before = self.live()
        held = os.open(self.server / "app", os.O_RDONLY)
        self.addCleanup(os.close, held)
        fcntl.flock(held, fcntl.LOCK_EX)
        code, out = self.deploy()
        self.assertNotEqual(code, 0, out)
        self.assertIn("another deploy is running", out)
        self.assertEqual(self.live(), before)
        self.assertEqual(list(self.server.glob("app-backup-*")), [])
        self.assertFalse((self.root / "docker.log").exists())

    def test_an_upload_without_the_app_deletes_nothing(self):
        before = self.live()
        subprocess.run(["git", "-C", str(self.repo), "rm", "-q", "app/pr_review.py"], check=True)
        subprocess.run(["git", "-C", str(self.repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "broken"], check=True)
        code, out = self.deploy()
        self.assertNotEqual(code, 0, out)
        self.assertEqual(self.live(), before)


if __name__ == "__main__":
    unittest.main()
