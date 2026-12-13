import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest

BASH = os.environ.get("TEST_BASH") or shutil.which("bash")
SCRIPT = pathlib.Path(__file__).resolve().parents[2] / "deploy" / "gh-runner" / "entrypoint.sh"
FILES = (".credentials", ".credentials_rsaparams", ".runner")
INJECT = 'n=$(cat "$COUNT" 2>/dev/null || echo 0); n=$((n + 1)); echo $n > "$COUNT"\nif [ "$n" = "$FAIL_AT" ]; then echo "$0: injected failure" >&2; exit 1; fi\nexec "%s" "$@"\n'
STUBS = {
    "config.sh": 'echo "$RUNNER_TOKEN" >> "$CALLS"\nif [ -n "$CONFIG_FAILS" ]; then echo "config.sh: bad token" >&2; exit 1; fi\n'
                 'for f in .credentials .credentials_rsaparams .runner; do echo "$f of $RUNNER_TOKEN" > "$f"; done\n',
    "run.sh": 'echo started >> "$RUNS"\ncat .runner >> "$RUNS"\necho "jobs see token: ${RUNNER_TOKEN-nothing}" >> "$RUNS"\n',
}


@unittest.skipUnless(BASH and subprocess.run([BASH, "-c", "true"], capture_output=True).returncode == 0, "needs a working bash")
class Entrypoint(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name)
        self.home, self.state, self.bin = self.root / "home", self.root / "state", self.root / "bin"
        for folder in (self.home, self.state, self.bin):
            folder.mkdir()
        for name, body in STUBS.items():
            self.write(self.home / name, "#!/bin/sh\n" + body)
        for name in ("cp", "mv"):
            self.write(self.bin / name, "#!/bin/sh\n" + INJECT % shutil.which(name).replace("\\", "/"))
        self.write(self.root / "entrypoint.sh", SCRIPT.read_bytes().decode("utf-8").replace("\r\n", "\n"))
        self.calls, self.runs = self.root / "calls", self.root / "runs"

    def write(self, path, text):
        with open(path, "w", newline="\n") as f:
            f.write(text)
        path.chmod(0o755)

    def start(self, token=None, fail_at=None, **extra):
        env = dict(os.environ, PATH=f"{self.bin.as_posix()}{os.pathsep}{os.environ['PATH']}", RUNNER_HOME=self.home.as_posix(), STATE_DIR=self.state.as_posix(),
                   CALLS=self.calls.as_posix(), RUNS=self.runs.as_posix(), COUNT=(self.root / "count").as_posix(), FAIL_AT=str(fail_at or 0), **extra)
        for name in ("RUNNER_TOKEN", "RUNNER_URL"):
            env.pop(name, None)
        if token:
            env.update(RUNNER_URL="https://github.com/acme/repo", RUNNER_TOKEN=token)
        (self.root / "count").unlink(missing_ok=True)
        for f in FILES:
            (self.home / f).unlink(missing_ok=True)
        self.runs.unlink(missing_ok=True)
        run = subprocess.run([BASH, (self.root / "entrypoint.sh").as_posix()], capture_output=True, text=True, env=env, timeout=60)
        return run, run.stdout + run.stderr

    def registrations(self):
        return self.calls.read_text().split() if self.calls.exists() else []

    def started(self):
        return self.runs.exists()

    def saved(self):
        return sorted(f for f in FILES if (self.state / f).is_file() and (self.state / f).stat().st_size)

    def test_a_first_start_registers_saves_all_three_files_and_runs(self):
        run, out = self.start("T1")
        self.assertEqual(run.returncode, 0, out)
        self.assertEqual((self.registrations(), self.saved()), (["T1"], sorted(FILES)))
        self.assertTrue(self.started())
        self.assertEqual([p.name for p in self.state.iterdir() if p.name.endswith(".new")], [])

    def test_the_registration_token_is_not_handed_to_the_jobs(self):
        for attempt in ("first start", "restart with the token still set"):
            with self.subTest(attempt):
                run, out = self.start("T1")
                self.assertEqual(run.returncode, 0, out)
                self.assertIn("jobs see token: nothing", self.runs.read_text())

    def test_a_complete_saved_registration_restarts_without_a_token(self):
        self.start("T1")
        run, out = self.start()
        self.assertEqual(run.returncode, 0, out)
        self.assertEqual(self.registrations(), ["T1"])
        self.assertIn(".runner of T1", self.runs.read_text())
        self.assertEqual(self.start("T2")[0].returncode, 0)
        self.assertEqual(self.registrations(), ["T1"])

    def test_a_save_that_fails_at_any_copy_leaves_nothing_that_looks_complete_and_the_next_start_recovers(self):
        for step in range(1, 7):
            with self.subTest(step=step):
                shutil.rmtree(self.state)
                self.state.mkdir()
                self.calls.unlink(missing_ok=True)
                run, out = self.start("T1", fail_at=step)
                self.assertNotEqual(run.returncode, 0, out)
                self.assertIn("could not save", out)
                self.assertFalse(self.started())
                self.assertFalse((self.state / ".runner").exists())
                run, out = self.start()
                self.assertEqual(run.returncode, 1, out)
                self.assertFalse(self.started())
                run, out = self.start("T2")
                self.assertEqual(run.returncode, 0, out)
                self.assertEqual(self.saved(), sorted(FILES))
                self.assertEqual(self.registrations()[-1], "T2")
                run, out = self.start()
                self.assertEqual(run.returncode, 0, out)
                self.assertIn(".runner of T2", self.runs.read_text())

    def test_an_incomplete_registration_from_an_older_start_is_reported_or_replaced(self):
        for missing in FILES[:2]:
            with self.subTest(missing=missing):
                shutil.rmtree(self.state)
                self.state.mkdir()
                self.calls.unlink(missing_ok=True)
                for f in FILES:
                    if f != missing:
                        (self.state / f).write_text("old")
                run, out = self.start()
                self.assertEqual(run.returncode, 1, out)
                self.assertIn(f"incomplete (missing: {missing})", out)
                self.assertIn("RUNNER_TOKEN", out)
                self.assertEqual((self.registrations(), self.started()), ([], False))
                run, out = self.start("T3")
                self.assertEqual(run.returncode, 0, out)
                self.assertEqual((self.registrations(), self.saved()), (["T3"], sorted(FILES)))
                self.assertIn("registering again", out)

    def test_an_empty_saved_file_counts_as_missing(self):
        for f in FILES:
            (self.state / f).write_text("old")
        (self.state / ".credentials").write_text("")
        run, out = self.start()
        self.assertEqual(run.returncode, 1, out)
        self.assertIn("missing: .credentials)", out)

    def test_re_registering_is_explicit_and_a_failed_one_keeps_the_saved_registration(self):
        self.start("T1")
        run, out = self.start("T2", RUNNER_REREGISTER="1", CONFIG_FAILS="1")
        self.assertNotEqual(run.returncode, 0, out)
        self.assertEqual(self.saved(), sorted(FILES))
        self.assertIn(".runner of T1", (self.state / ".runner").read_text())
        run, out = self.start("T2", RUNNER_REREGISTER="1")
        self.assertEqual(run.returncode, 0, out)
        self.assertEqual(self.registrations(), ["T1", "T2", "T2"])
        self.assertIn(".runner of T2", (self.state / ".runner").read_text())

    def test_a_first_start_without_a_token_says_what_to_set(self):
        run, out = self.start()
        self.assertNotEqual(run.returncode, 0)
        self.assertIn("RUNNER_URL", out)


if __name__ == "__main__":
    unittest.main()
