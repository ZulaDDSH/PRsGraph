"""The Code graphs page (codegraph_builds.py): uploads and repositories become saved graphs, bad requests build nothing, and the source never outlives its build."""
import contextlib
import os
import sqlite3
import subprocess
import threading
import types
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import test_pr_review as tp  # sets REPOS before pr_review is imported; imported as a module so its tests do not run twice
import pr_review as pr
import codegraph_builds as cb
import codegraph_context
import codegraph_store


def write_index(work, paths):
    folder = Path(work, ".codegraph")
    folder.mkdir(exist_ok=True)
    with contextlib.closing(sqlite3.connect(folder / "codegraph.db")) as db:
        db.executescript("CREATE TABLE nodes (id TEXT, name TEXT, file_path TEXT, kind TEXT, start_line INTEGER); CREATE TABLE files (path TEXT); CREATE TABLE edges (source TEXT, target TEXT, kind TEXT);")
        for number, path in enumerate(paths):
            db.execute("INSERT INTO files VALUES (?)", (path,))
            db.execute("INSERT INTO nodes VALUES (?,?,?,?,?)", (str(number), "name" + str(number), path, "function", 1))
        db.commit()


class Inline:
    """Stands in for threading.Thread so a build has ended when the request that started it returns."""
    def __init__(self, target, args, daemon):
        self.run = lambda: target(*args)

    def start(self):
        self.run()


def files(**texts):
    return [{"path": path.replace("__", "/").replace("_dot_", "."), "text": text} for path, text in texts.items()]


UPLOAD = files(src__a_dot_py="def a(): pass", notes_dot_txt="words")


class Setup(tp.Base):
    def setUp(self):
        super().setUp()
        cb.JOB.clear()
        self.addCleanup(cb.JOB.clear)
        self.built = []
        for patcher in (mock.patch.object(pr, "REPOS", ["o/a", "o/b"]), mock.patch.object(pr, "verify_checkout_storage", lambda root: None),
                        mock.patch.object(pr, "checkout_refusal", lambda: None), mock.patch.object(pr, "CHECKOUT_MIN_FREE", 0),
                        mock.patch.object(cb.shutil, "which", lambda name: "/usr/bin/" + name), mock.patch.object(codegraph_context, "build", self.index),
                        mock.patch.dict(os.environ, {"CHECKOUT_DIR": ""})):
            patcher.start()
            self.addCleanup(patcher.stop)

    def index(self, pr_module, work, timeout, seed=None):
        found = sorted(path.relative_to(work).as_posix() for path in Path(work).rglob("*") if path.is_file())
        self.built.append((Path(work), found, set(pr.ACTIVE_CHECKOUTS)))
        write_index(work, [path for path in found if path.endswith(".py")])

    def inline(self):
        return mock.patch.object(cb, "threading", types.SimpleNamespace(Thread=Inline))

    def post(self, **body):
        with self.inline():
            return cb.post_route(dict(body, _user="dev"))[1]

    def upload(self, listed=UPLOAD, name="demo"):
        return self.post(action="upload", name=name, files=listed)

    def left_behind(self):
        root = pr.checkout_root()
        return [path.name for path in root.iterdir()] if root.is_dir() else []


class Builds(Setup):
    def test_an_upload_becomes_a_saved_graph_and_its_source_is_removed(self):
        out = self.upload()
        graph = out["graphs"][0]
        self.assertEqual(out["job"], {"id": graph["id"], "name": "demo", "status": "done", "error": ""})
        self.assertEqual({k: graph[k] for k in ("name", "source", "user", "sha", "files", "skipped", "skippedCount", "only")},
                         {"name": "demo", "source": "upload", "user": "dev", "sha": "", "files": 1, "skipped": ["notes.txt"], "skippedCount": 1, "only": "src/a.py"})
        work, found, active = self.built[0]
        self.assertEqual((work.parent, found), (pr.checkout_root(), ["notes.txt", "src/a.py"]))
        self.assertIn(work, active)
        self.assertNotIn(work, pr.ACTIVE_CHECKOUTS)
        self.assertEqual(self.left_behind(), [])
        status, shown = codegraph_store.get_route("graph=" + graph["id"])
        self.assertEqual((status, shown["name"], shown["source"], shown["sha"]), (200, "demo", "upload", ""))
        self.assertEqual([n["id"] for n in shown["nodes"]], ["folder:src"])
        self.assertNotIn("user", shown)
        self.assertEqual(codegraph_store.get_route(f"graph={graph['id']}&search=name0")[1]["results"][0]["file"], "src/a.py")

    def test_a_repository_build_records_the_commit_and_leaves_review_graphs_alone(self):
        def checked_out(repo, number):
            work = pr.checkout_root() / "o__a-head-x"
            work.mkdir(parents=True)
            (work / "a.py").write_text("x")
            (work / "b.py").write_text("y")
            pr.CHECKOUT_SHAS[work] = "c" * 40
            self.addCleanup(pr.CHECKOUT_SHAS.pop, work, None)
            pr.ACTIVE_CHECKOUTS.add(work)
            return work
        with mock.patch.object(pr, "checkout", side_effect=checked_out) as checkout:
            graph = self.post(action="build", repo="o/a")["graphs"][0]
        checkout.assert_called_once_with("o/a", None)
        self.assertEqual((graph["name"], graph["source"], graph["sha"], graph["files"], graph["only"], graph["skipped"]), ("o/a", "repository", "c" * 40, 2, "", []))
        self.assertEqual(self.left_behind(), [])
        self.assertFalse(codegraph_store.filename(pr, "o/a").exists())
        # Precomputed summary table is stored in the saved DB and loaded cleanly.
        with contextlib.closing(codegraph_store.open_graph(codegraph_store.saved_file(pr, graph["id"]))) as db:
            row = db.execute("SELECT summary FROM pr_graph_summary LIMIT 1").fetchone()
            self.assertIsNotNone(row)
            loaded = codegraph_store.load_file_summary(db)
            self.assertEqual(sorted(loaded["files"]), ["a.py", "b.py"])

    def test_repository_rebuild_reuses_same_sha_and_seeds_new_sha(self):
        seq = [0]
        def make_checkout(sha_val):
            def checked_out(repo, number):
                seq[0] += 1
                work = pr.checkout_root() / f"o__a-head-{seq[0]}"
                work.mkdir(parents=True)
                (work / "a.py").write_text("x")
                pr.CHECKOUT_SHAS[work] = sha_val
                self.addCleanup(pr.CHECKOUT_SHAS.pop, work, None)
                pr.ACTIVE_CHECKOUTS.add(work)
                return work
            return checked_out
        with mock.patch.object(pr, "checkout", side_effect=make_checkout("c" * 40)):
            self.post(action="build", repo="o/a")
        # Rebuilding the same SHA reuses the saved DB directly without calling codegraph_context.build.
        with mock.patch.object(pr, "checkout", side_effect=make_checkout("c" * 40)), \
                mock.patch.object(codegraph_context, "build") as build_mock:
            second = self.post(action="build", repo="o/a")["graphs"][0]
        build_mock.assert_not_called()
        self.assertEqual(second["sha"], "c" * 40)
        # Rebuilding a new SHA passes the existing saved DB as seed for incremental codegraph sync.
        seen_seeds, seed_existed = [], []
        def capture_seed(pr_mod, work, timeout, seed=None):
            seen_seeds.append(seed)
            seed_existed.append(Path(seed).is_file())
            write_index(work, ["a.py"])
        with mock.patch.object(pr, "checkout", side_effect=make_checkout("e" * 40)), \
                mock.patch.object(codegraph_context, "build", side_effect=capture_seed):
            built = self.post(action="build", repo="o/a")
        third = next(g for g in built["graphs"] if g["id"] == built["job"]["id"])
        self.assertEqual(third["sha"], "e" * 40)
        self.assertEqual(len(seen_seeds), 1)
        self.assertIsNotNone(seen_seeds[0])
        self.assertEqual(seed_existed, [True])

    def test_delete_preserves_hidden_seed_and_refresh_updates_in_place(self):
        seq = [0]
        def make_checkout(sha_val):
            def checked_out(repo, number):
                seq[0] += 1
                work = pr.checkout_root() / f"o__a-head-{seq[0]}"
                work.mkdir(parents=True)
                (work / "a.py").write_text("x")
                pr.CHECKOUT_SHAS[work] = sha_val
                self.addCleanup(pr.CHECKOUT_SHAS.pop, work, None)
                pr.ACTIVE_CHECKOUTS.add(work)
                return work
            return checked_out
        with mock.patch.object(pr, "checkout", side_effect=make_checkout("1" * 40)):
            first = self.post(action="build", repo="o/a")["graphs"][0]
        # Deleting the only saved repo graph moves it to graph-seeds/ and hides it from saved().
        after_del = self.post(action="delete", id=first["id"])
        self.assertEqual(after_del["graphs"], [])
        self.assertTrue(codegraph_store.seed_file(pr, "o/a").is_file())
        # Rebuilding picks up the hidden seed and removes the duplicate seed after saving.
        seen_seeds = []
        def capture_seed(pr_mod, work, timeout, seed=None):
            seen_seeds.append(seed)
            write_index(work, ["a.py"])
        with mock.patch.object(pr, "checkout", side_effect=make_checkout("2" * 40)), \
                mock.patch.object(codegraph_context, "build", side_effect=capture_seed):
            rebuilt = self.post(action="build", repo="o/a")["graphs"][0]
        self.assertEqual(seen_seeds, [codegraph_store.seed_file(pr, "o/a")])
        self.assertFalse(codegraph_store.seed_file(pr, "o/a").exists())
        # Refresh updates the graph in-place under the same ID without creating duplicates.
        with mock.patch.object(pr, "checkout", side_effect=make_checkout("3" * 40)):
            refreshed = self.post(action="refresh", id=rebuilt["id"], repo="o/a")["graphs"]
        self.assertEqual(len(refreshed), 1)
        self.assertEqual((refreshed[0]["id"], refreshed[0]["sha"]), (rebuilt["id"], "3" * 40))
        # auto_sync_once skips unchanged SHA and updates in-place when remote HEAD advances.
        with mock.patch.object(cb, "remote_head_sha", return_value="3" * 40):
            self.assertEqual(cb.auto_sync_once(), 0)
        with mock.patch.object(cb, "remote_head_sha", return_value="4" * 40), \
                mock.patch.object(pr, "checkout", side_effect=make_checkout("4" * 40)):
            self.assertEqual(cb.auto_sync_once(), 1)
        final = cb.saved()
        self.assertEqual(len(final), 1)
        self.assertEqual((final[0]["id"], final[0]["sha"]), (rebuilt["id"], "4" * 40))

    def test_the_listing_shows_the_graphs_reviews_saved(self):
        work = pr.DATA / "review"
        work.mkdir()
        write_index(work, ["a.py"])
        self.assertTrue(codegraph_store.publish(pr, "o/b", 4, "d" * 40, 1, work))
        self.assertEqual(cb.get_route("")[1], {"graphs": [], "reviewed": [{"repo": "o/b", "number": 4, "sha": "d" * 40}], "repos": ["o/a", "o/b"], "job": None})

    def test_a_failed_build_says_why_and_leaves_nothing_behind(self):
        cases = ((RuntimeError("CodeGraph resource limit exceeded"), "CodeGraph resource limit exceeded", 1),
                 (OSError("/secret/path is full"), cb.FAILED, 1),
                 (None, cb.NOTHING, 0))
        for raised, shown, reports in cases:
            effect = raised or (lambda pr_module, work, timeout: write_index(work, []))
            with mock.patch.object(codegraph_context, "build", side_effect=effect), mock.patch.object(pr.errorlog, "report") as report:
                out = self.upload()
            self.assertEqual((out["job"]["status"], out["job"]["error"], out["graphs"], report.call_count), ("failed", shown, [], reports), shown)
            self.assertEqual(self.left_behind(), [], shown)
            self.assertEqual([path for path in pr.ACTIVE_CHECKOUTS if path.parent == pr.checkout_root()], [], shown)

    def test_a_repository_that_cannot_be_checked_out_fails_the_job(self):
        with mock.patch.object(pr, "checkout", return_value=None), mock.patch.object(pr.errorlog, "report"):
            out = self.post(action="build", repo="o/a")
        self.assertEqual((out["job"]["status"], out["job"]["error"]), ("failed", cb.FAILED))
        self.assertEqual(self.built, [])

    def test_a_graph_that_cannot_be_stored_leaves_no_staging_file(self):
        with mock.patch.object(codegraph_store, "SAVED_BYTES", 0), mock.patch.object(pr.errorlog, "report"):
            out = self.upload()
        self.assertEqual((out["job"]["error"], out["graphs"]), (cb.FAILED, []))
        self.assertEqual(list(codegraph_store.saved_folder(pr).iterdir()), [])

    def test_one_build_runs_at_a_time(self):
        hold, running = threading.Event(), threading.Event()

        def slow(pr_module, work, timeout):
            running.set()
            hold.wait(5)
            write_index(work, ["src/a.py"])
        with mock.patch.object(codegraph_context, "build", slow):
            first = cb.post_route({"action": "upload", "name": "one", "files": UPLOAD})[1]
            try:
                self.assertTrue(running.wait(5))
                self.assertEqual(first["job"]["status"], "building")
                with self.assertRaisesRegex(pr.Busy, cb.BUSY):
                    cb.post_route({"action": "build", "repo": "o/a"})
            finally:
                hold.set()
            for _ in range(500):
                if cb.get_route("")[1]["job"]["status"] != "building":
                    break
                threading.Event().wait(0.01)
        self.assertEqual([g["name"] for g in cb.get_route("")[1]["graphs"]], ["one"])
        self.assertEqual(self.upload(name="two")["job"]["status"], "done")

    def test_a_build_that_cannot_start_does_not_stay_building(self):
        class Dead(Inline):
            def start(self):
                raise RuntimeError("can't start new thread")
        with mock.patch.object(cb, "threading", types.SimpleNamespace(Thread=Dead)), mock.patch.object(pr.errorlog, "report") as report, \
                self.assertRaisesRegex(pr.Missing, cb.FAILED):
            cb.post_route({"action": "upload", "name": "x", "files": UPLOAD})
        self.assertEqual((cb.JOB["status"], cb.JOB["error"], report.call_count, self.left_behind()), ("failed", cb.FAILED, 1, []))
        self.assertEqual(self.upload()["job"]["status"], "done")

    def test_saved_graphs_are_capped_and_can_be_deleted(self):
        with mock.patch.object(cb, "MAX_SAVED", 1):
            graph = self.upload()["graphs"][0]["id"]
            with self.assertRaisesRegex(pr.Missing, "Delete one first"):
                self.upload()
            self.assertEqual(self.post(action="delete", id=graph)["graphs"], [])
            with self.assertRaisesRegex(pr.Missing, cb.GONE):
                self.post(action="delete", id=graph)
            self.assertEqual(len(self.upload()["graphs"]), 1)
        self.assertEqual(codegraph_store.get_route("graph=" + graph), (404, {"error": "That graph was deleted."}))

    def test_no_tool_or_no_isolation_starts_nothing(self):
        with mock.patch.object(cb.shutil, "which", lambda name: None), self.assertRaisesRegex(pr.Missing, cb.NO_TOOL):
            self.upload()
        with mock.patch.object(pr, "checkout_refusal", lambda: "no capability"), mock.patch.object(pr.errorlog, "warn"), self.assertRaisesRegex(pr.Missing, "isolation"):
            self.upload()
        self.assertEqual((self.built, dict(cb.JOB), self.left_behind()), ([], {}, []))

    def test_bad_requests_start_nothing(self):
        bodies = [{}, {"action": "drop"}, {"action": "build"}, {"action": "build", "repo": "other/repo"}, {"action": "build", "repo": ["o/a"]},
                  {"action": "delete"}, {"action": "delete", "id": "../../etc/passwd"}, {"action": "delete", "id": 7},
                  {"action": "upload", "files": UPLOAD}, {"action": "upload", "name": " ", "files": UPLOAD}, {"action": "upload", "name": "x" * (cb.MAX_NAME + 1), "files": UPLOAD},
                  {"action": "upload", "name": "x"}, {"action": "upload", "name": "x", "files": []}, {"action": "upload", "name": "x", "files": {"path": "a.py"}},
                  {"action": "upload", "name": "x", "files": ["a.py"]}, {"action": "upload", "name": "x", "files": [{"path": "a.py"}]},
                  {"action": "upload", "name": "x", "files": [{"path": "a.py", "text": "\ud800"}]}]
        for body in bodies:
            with self.assertRaises(ValueError, msg=body):
                self.post(**body)
        self.assertEqual((self.built, dict(cb.JOB), self.left_behind()), ([], {}, []))

    def test_only_plain_relative_paths_are_accepted(self):
        bad = ["", "/etc/passwd", "../a.py", "src/../../a.py", "src/./a.py", "src//a.py", "src/", ".env", "src/.git/config", "a\\b.py", "C:/a.py", "a\0.py", "a\n.py", "x" * 101, "\u4e00" * 86, "a/" * 150 + "a.py"]
        for path in bad:
            with self.assertRaisesRegex(ValueError, "not allowed", msg=repr(path)):
                cb.clean([{"path": path, "text": ""}])
        self.assertEqual(cb.clean([{"path": "src/a b/ünicode.py", "text": "é"}]), {("src", "a b", "ünicode.py"): "é".encode()})
        self.assertEqual(list(cb.clean([{"path": "\u4e00" * 85, "text": ""}])), [("\u4e00" * 85,)])
        for listed in ([("a.py", ""), ("a.py", "")], [("a", ""), ("a/b.py", "")]):
            with self.assertRaises(ValueError, msg=listed):
                cb.clean([{"path": path, "text": text} for path, text in listed])

    def test_an_upload_is_limited_in_files_and_size(self):
        with mock.patch.object(cb, "MAX_FILES", 2), mock.patch.object(cb, "MAX_TEXT", 5):
            self.assertEqual(len(cb.clean([{"path": "a", "text": "12345"}, {"path": "b", "text": ""}])), 2)
            with self.assertRaisesRegex(ValueError, "between 1 and 2"):
                cb.clean([{"path": name, "text": ""} for name in "abc"])
            with self.assertRaisesRegex(ValueError, "too large"):
                cb.clean([{"path": "a", "text": "123"}, {"path": "b", "text": "é1"}])
        with mock.patch.object(cb, "MAX_FILE", 2):
            self.assertEqual(len(cb.clean([{"path": "a", "text": "é"}, {"path": "b", "text": "12"}])), 2)
            with self.assertRaisesRegex(ValueError, "A file is too large"):
                cb.clean([{"path": "a", "text": "é1"}])

    def test_a_full_checkout_volume_refuses_the_upload(self):
        with mock.patch.object(pr, "CHECKOUT_QUOTA", -1), mock.patch.object(pr.errorlog, "report"):
            out = self.upload()
        self.assertEqual((out["job"]["status"], self.built, self.left_behind()), ("failed", [], []))

    def test_a_half_written_upload_is_removed(self):
        with mock.patch.object(cb.Path, "write_bytes", side_effect=OSError(28, "No space left on device")), self.assertRaises(OSError):
            cb.upload_folder({("a.py",): b"x"})
        self.assertEqual(self.left_behind(), [])

    def test_an_unreadable_saved_graph_is_left_out_and_reported(self):
        codegraph_store.saved_folder(pr).mkdir(parents=True)
        codegraph_store.saved_file(pr, "a" * 32).write_text("not a database")
        (codegraph_store.saved_folder(pr) / "someone-elses.db").write_text("x")
        with mock.patch.object(pr.errorlog, "warn") as warn:
            self.assertEqual(cb.get_route("")[1]["graphs"], [])
            self.assertEqual(codegraph_store.get_route("graph=" + "a" * 32)[0], 500)
        self.assertEqual(warn.call_count, 1)

    def test_a_graph_is_only_named_by_a_server_id(self):
        for query in ("graph=..%2F..%2Fx", "graph=abc", "graph=" + "A" * 32):
            self.assertEqual(codegraph_store.get_route(query)[0], 400, query)

    def test_the_page_carries_the_tab(self):
        for part in (".cg-card{", 'id="codegraphsBtn"', 'id="codegraphs"', "function openGraphs()"):
            self.assertIn(part, pr.PAGE)


class Indexing(tp.Base):
    def test_a_build_runs_the_indexer_without_the_service_secrets(self):
        work = pr.DATA / "work"
        work.mkdir()
        with mock.patch.dict(os.environ, {"REVIEW_ISOLATION": "off", "OPENCODE_API_KEY": "secret"}), \
                mock.patch.object(codegraph_context.shutil, "which", lambda name: "/bin/" + name), mock.patch.object(codegraph_context, "run") as run:
            codegraph_context.build(pr, work, 33)
        command, env = run.call_args.args[1], run.call_args.args[3]
        self.assertEqual(command[-3:], ["init", "--yes", "--local-only"])
        self.assertEqual((run.call_args.args[4], env["DO_NOT_TRACK"], env["CODEGRAPH_TELEMETRY"]), (33, "1", "0"))
        self.assertNotIn("OPENCODE_API_KEY", env)

    def test_a_repository_cannot_bring_its_own_index(self):
        work = pr.DATA / "work"
        write_dir = work / ".codegraph"
        write_dir.mkdir(parents=True)
        with mock.patch.object(codegraph_context.shutil, "which", lambda name: "/bin/" + name), mock.patch.object(codegraph_context, "run") as run, \
                self.assertRaisesRegex(RuntimeError, "^CodeGraph "):
            codegraph_context.build(pr, work, 33)
        run.assert_not_called()

    def test_a_checkout_without_a_pull_request_fetches_head(self):
        seen = []

        def git(cmd, **kw):
            seen.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, "e" * 40 + "\n", "")
        with mock.patch.dict(os.environ, {"CHECKOUT_DIR": ""}), mock.patch.object(pr, "verify_checkout_storage", lambda root: None), mock.patch.object(pr, "checkout_refusal", lambda: None), \
                mock.patch.object(pr, "run_limited", git), mock.patch.object(pr, "strip_links", lambda path: 0), mock.patch.object(pr.appauth, "token", lambda repo: "t"):
            work = pr.checkout("o/a", None)
        self.addCleanup(pr.ACTIVE_CHECKOUTS.discard, work)
        self.addCleanup(pr.CHECKOUT_SHAS.pop, work, None)
        self.assertEqual([cmd[-1] for cmd in seen if "fetch" in cmd], ["HEAD"])
        self.assertTrue(work.name.startswith("o__a-head-"))
        self.assertEqual(pr.CHECKOUT_SHAS[work], "e" * 40)


class GraphsHttp(Setup):
    """Over HTTP, through the same server setup as test_pr_review.Http (not a subclass, so its own tests do not run again here)."""
    def setUp(self):
        super().setUp()
        for patcher in (mock.patch.object(pr, "read_secret", lambda name: "sek" if name == "proxy-secret" else ""), mock.patch.object(pr, "SETTINGS_OWNERS", {"boss"}),
                        mock.patch.object(pr, "ALLOWED_USERS", {"*"}), self.inline()):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), pr.Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    call = tp.Http.call

    def test_any_signed_in_user_uploads_more_than_the_usual_body_limit(self):
        someone = {"X-Auth-Request-Preferred-Username": "dev"}
        listed = [{"path": "a.py", "text": "#" * (pr.MAX_BODY * 3)}]
        code, out = self.call("POST", "/review/api/graphs", {"action": "upload", "name": "big", "files": listed, "_user": "boss"}, someone)
        self.assertEqual((code, out["graphs"][0]["user"]), (200, "dev"))
        self.assertEqual(self.call("GET", "/review/api/graphs", headers=someone), (200, out))
        graph = out["graphs"][0]["id"]
        self.assertEqual(self.call("GET", "/review/api/codegraph?graph=" + graph, headers=someone)[0], 200)

    def test_one_large_body_is_read_at_a_time(self):
        large = {"action": "upload", "name": "x", "files": [{"path": "a.py", "text": "#" * pr.MAX_BODY}]}
        self.assertTrue(cb.UPLOADS.acquire(blocking=False))
        try:
            self.assertEqual(self.call("POST", "/review/api/graphs", large), (429, {"error": cb.UPLOADING}))
            self.assertEqual(self.call("POST", "/review/api/graphs", {"action": "delete", "id": "a" * 32}), (409, {"error": cb.GONE}))
        finally:
            cb.UPLOADS.release()
        self.assertEqual(self.built, [])
        refused = dict(large, files=large["files"] + [{"path": "../b", "text": ""}])
        self.assertEqual(self.call("POST", "/review/api/graphs", refused)[0], 400)
        self.assertTrue(cb.UPLOADS.acquire(timeout=5))  # given back after a refused body too
        cb.UPLOADS.release()
        for _ in range(2):
            self.assertEqual(self.call("POST", "/review/api/graphs", large)[0], 200)

    def test_gates_and_errors(self):
        upload = {"action": "upload", "name": "x", "files": UPLOAD}
        self.assertEqual(self.call("POST", "/review/api/graphs", upload, {"X-Requested-With": ""})[0], 400)
        self.assertEqual(self.call("POST", "/review/api/graphs", upload, {"X-Review-Proxy": "wrong"})[0], 403)
        self.assertEqual(self.call("GET", "/review/api/graphs", headers={"X-Review-Proxy": "wrong"})[0], 403)
        self.assertEqual(self.call("POST", "/review/api/graphs", {"action": "upload"})[0], 400)
        self.assertEqual(self.call("POST", "/review/api/graphs", {"action": "delete", "id": "a" * 32}), (409, {"error": cb.GONE}))
        cb.JOB.update(status="building")
        self.assertEqual(self.call("POST", "/review/api/graphs", upload), (429, {"error": cb.BUSY}))
        self.assertEqual(self.built, [])
