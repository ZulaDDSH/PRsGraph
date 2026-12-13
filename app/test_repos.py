"""Settings > Repositories (repos.py): repositories added on the page join REPOS from .env at once, only after GitHub shows the server's token can
read them, only the Settings owner may change the list, and repositories from .env cannot be removed from the page."""
import http.client
import io
import json
import os
import tempfile
import threading
import unittest
import urllib.error
from pathlib import Path
from http.server import ThreadingHTTPServer
from unittest import mock

import test_pr_review as tp  # sets REPOS before pr_review is imported; imported as a module so its tests do not run twice
import pr_review as pr
import repos
import brain
import commands
import findings as fd
import history
import learning as lr
from test_learning import A, finding, tracked


def http_error(code):
    return urllib.error.HTTPError("https://api.github.com/x", code, "err", {}, io.BytesIO(b"{}"))


def github(known=("Owner/Godot",), no_pulls=()):
    """A stand-in for pr.gh: repositories in `known` exist (any spelling of the name finds them), those in `no_pulls` refuse the pull list."""
    calls = []

    def gh(path, accept=None):
        calls.append(path)
        name = path.split("/repos/", 1)[1].split("?", 1)[0]
        owner_repo = "/".join(name.split("/")[:2])
        match = next((k for k in known if k.lower() == owner_repo.lower()), None)
        if match is None:
            raise http_error(404)
        if "/pulls" in path:
            if match in no_pulls:
                raise http_error(403)
            return b"[]"
        return json.dumps({"full_name": match}).encode()
    gh.calls = calls
    return gh


class Base(tp.Base):
    def setUp(self):
        super().setUp()
        for patcher in (mock.patch.object(pr, "ENV_REPOS", ["o/a", "o/b"]), mock.patch.object(pr, "REPOS", ["o/a", "o/b"])):
            patcher.start()
            self.addCleanup(patcher.stop)


class Parsing(Base):
    def test_names_and_links(self):
        for text, want in (("owner/godot", "owner/godot"), ("  owner/godot  ", "owner/godot"), ("https://github.com/owner/godot", "owner/godot"),
                           ("github.com/owner/godot.git", "owner/godot"), ("https://www.github.com/owner/godot/pulls?q=1", "owner/godot"),
                           ("http://github.com/example-org/my.repo_1/tree/main", "example-org/my.repo_1")):
            self.assertEqual(repos.parse(text), want, text)

    def test_rejects_what_is_not_a_repository(self):
        for text in ("", "godot", "owner/", "/godot", "owner/..", "owner/.", "-owner/x", "own er/x", "owner/x y", "https://gitlab.com/owner/x",
                     "../../etc/passwd", None, 5, ["owner/x"], "a" * 40 + "/x"):
            self.assertIsNone(repos.parse(text), text)


class AddAndRemove(Base):
    def test_add_checks_github_and_keeps_its_spelling(self):
        gh = github()
        with mock.patch.object(pr, "gh", gh), mock.patch.object(pr, "read_secret", lambda n: "tok"):
            self.assertEqual(repos.add("https://github.com/owner/godot"), "Owner/Godot")
        self.assertEqual(pr.REPOS, ["o/a", "o/b", "Owner/Godot"])
        self.assertEqual(repos.added(), ["Owner/Godot"])
        self.assertEqual(gh.calls, ["/repos/owner/godot", "/repos/Owner/Godot/pulls?state=open&per_page=1"])
        # The same repository again, in any spelling, and one from .env, are refused without asking GitHub.
        for text in ("owner/GODOT", "O/A"):
            with self.assertRaisesRegex(ValueError, "already reviewed"), mock.patch.object(pr, "gh", mock.Mock(side_effect=AssertionError)):
                repos.add(text)

    def test_a_repository_the_token_cannot_read_is_not_added(self):
        with mock.patch.object(pr, "gh", github(known=("x/hidden", "x/nopulls"), no_pulls=("x/nopulls",))):
            with self.assertRaisesRegex(ValueError, "cannot see x/missing"):
                repos.add("x/missing")
            with self.assertRaisesRegex(ValueError, "cannot list its pull requests"):
                repos.add("x/nopulls")
        with mock.patch.object(pr, "gh", mock.Mock(side_effect=http_error(401))), self.assertRaisesRegex(ValueError, "401"):
            repos.add("x/y")
        with mock.patch.object(pr, "gh", mock.Mock(side_effect=http_error(500))), self.assertRaises(urllib.error.HTTPError):
            repos.add("x/y")
        self.assertEqual((pr.REPOS, repos.added()), (["o/a", "o/b"], []))
        self.assertFalse(repos.path().exists())

    def test_bad_names_and_the_cap(self):
        with self.assertRaisesRegex(ValueError, "expected owner/name"):
            repos.add("not a repo")
        pr.write_json(repos.path(), {"added": [f"x/r{i}" for i in range(repos.MAX_ADDED)]})
        repos.refresh()
        with mock.patch.object(pr, "gh", github(known=("x/new",))), self.assertRaisesRegex(ValueError, "at most"):
            repos.add("x/new")

    def test_remove_only_what_was_added_here(self):
        with mock.patch.object(pr, "gh", github(known=("x/one", "x/two"))):
            repos.add("x/one")
            repos.add("x/two")
        self.assertEqual(repos.remove("X/ONE"), "x/one")
        self.assertEqual((pr.REPOS, repos.added()), (["o/a", "o/b", "x/two"], ["x/two"]))
        with self.assertRaisesRegex(ValueError, "server's .env"):
            repos.remove("o/a")
        with self.assertRaisesRegex(ValueError, "not in the list"):
            repos.remove("x/one")
        self.assertIn("o/a", pr.REPOS)

    def test_refresh_merges_env_first_and_deduplicates_entries(self):
        pr.write_json(repos.path(), {"added": ["x/new", "O/A", "x/NEW"]})
        pr.PRS["at"] = 99.0
        self.assertEqual(repos.refresh(), ["o/a", "o/b", "x/new"])
        self.assertEqual(pr.PRS["at"], 0.0)
        repos.path().write_text("{not json")
        self.assertEqual(repos.refresh(), ["o/a", "o/b", "x/new"])
        repos.path().unlink()
        self.assertEqual(repos.refresh(), ["o/a", "o/b"])

    def test_view_reports_load_errors_and_open_counts(self):
        pr.PRS.update(at=1.0, data=[{"repo": "o/a"}, {"repo": "o/a"}], errors={"o/b": "HTTP Error 404: Not Found", "gone/x": "old"})
        view = repos.view()
        self.assertEqual(view["server"], ["o/a", "o/b"])
        self.assertEqual(view["errors"], {"o/b": "HTTP Error 404: Not Found"})
        self.assertEqual(view["open"], {"o/a": 2})
        self.assertIn("repos", pr.settings_view())


class Unreadable(Base):
    def corrupt(self, text="{not json"):
        repos.path().parent.mkdir(parents=True, exist_ok=True)
        repos.path().write_text(text, encoding="utf-8")

    def test_restart_with_an_invalid_list_keeps_the_file_and_refuses_changes(self):
        for bad in ("{not json", "[]", '{"added": "x/y"}', ""):
            pr.LAST_GOOD.clear()
            pr.UNREADABLE.clear()
            self.corrupt(bad)
            self.assertEqual(repos.refresh(), ["o/a", "o/b"], bad)
            self.assertIn("cannot be read", repos.view()["error"])
            with mock.patch.object(pr, "gh", mock.Mock(side_effect=AssertionError)):
                for change in (lambda: repos.add("x/new"), lambda: repos.remove("x/new")):
                    with self.assertRaisesRegex(ValueError, "cannot be read"):
                        change()
            self.assertEqual(repos.path().read_text(encoding="utf-8"), bad)

    def test_a_list_that_is_not_a_file_is_unreadable_not_empty(self):
        repos.path().mkdir(parents=True)
        self.assertIsNone(repos.stored())
        with self.assertRaisesRegex(ValueError, "cannot be read"):
            repos.remove("x/new")

    def test_a_missing_list_is_a_first_run(self):
        self.assertEqual((repos.stored(), repos.view()["error"]), ([], ""))
        with mock.patch.object(pr, "gh", github(known=("x/new",))):
            self.assertEqual(repos.add("x/new"), "x/new")

    def test_a_list_that_breaks_after_it_was_read_keeps_the_repositories_in_use(self):
        with mock.patch.object(pr, "gh", github(known=("x/one", "x/two"))):
            repos.add("x/one")
            self.corrupt()
            self.assertEqual(repos.refresh(), ["o/a", "o/b", "x/one"])
            with self.assertRaisesRegex(ValueError, "cannot be read"):
                repos.add("x/two")
        self.assertEqual(repos.path().read_text(encoding="utf-8"), "{not json")
        self.assertEqual(pr.REPOS, ["o/a", "o/b", "x/one"])

    def test_invalid_saved_entry_keeps_last_good_list_and_refuses_addition(self):
        with mock.patch.object(pr, "gh", github(known=("x/one", "x/two"))):
            repos.add("x/one")
            bad = '{"added": ["x/one", "not a repo"]}'
            self.corrupt(bad)
            self.assertEqual(repos.refresh(), ["o/a", "o/b", "x/one"])
            with self.assertRaisesRegex(ValueError, "cannot be read"):
                repos.add("x/two")
            self.assertEqual(repos.path().read_text(encoding="utf-8"), bad)

    def test_the_failure_is_recorded_once_and_clears_when_the_file_is_fixed(self):
        self.corrupt()
        for _ in range(3):
            repos.added()
        self.assertEqual(len([e for e in pr.errorlog.read(status="all")["entries"] if "repos.json" in e["what"]]), 1)
        pr.write_json(repos.path(), {"added": ["x/new"]})
        self.assertEqual(repos.added(), ["x/new"])
        self.assertEqual(repos.view()["error"], "")


class Capacity(Base):
    def test_concurrent_additions_at_the_limit_never_report_success_for_a_dropped_one(self):
        pr.write_json(repos.path(), {"added": [f"x/r{i}" for i in range(repos.MAX_ADDED - 1)]})
        repos.refresh()
        barrier, inner = threading.Barrier(2, timeout=10), github(known=("x/n1", "x/n2"))

        def gh(path, accept=None):
            if "/pulls" not in path:
                barrier.wait()
            return inner(path, accept)
        results = {}

        def add(name):
            try:
                results[name] = repos.add(name)
            except ValueError as exc:
                results[name] = exc
        with mock.patch.object(pr, "gh", gh):
            threads = [threading.Thread(target=add, args=(n,)) for n in ("x/n1", "x/n2")]
            for t in threads:
                t.start()
            for t in threads:
                t.join(20)
        won = [n for n, r in results.items() if r == n]
        self.assertEqual(len(won), 1)
        self.assertEqual(sum(isinstance(r, ValueError) and "at most" in str(r) for r in results.values()), 1)
        self.assertEqual(len(repos.added()), repos.MAX_ADDED)
        self.assertIn(won[0], pr.REPOS)

    def test_extra_entries_beyond_the_limit_survive_a_removal_and_block_additions(self):
        names = [f"x/r{i}" for i in range(repos.MAX_ADDED + 2)]
        pr.write_json(repos.path(), {"added": names})
        self.assertEqual(repos.refresh()[2:], names[:repos.MAX_ADDED])
        with mock.patch.object(pr, "gh", github(known=("x/new",))), self.assertRaisesRegex(ValueError, "at most"):
            repos.add("x/new")
        repos.remove("x/r0")
        self.assertEqual(json.loads(repos.path().read_text(encoding="utf-8"))["added"], names[1:])


class Removal(Base):
    def setUp(self):
        super().setUp()
        pr.write_json(repos.path(), {"added": ["x/new"]})
        repos.refresh()
        pr.RUNNING.clear()
        pr.QUEUE.clear()
        self.key = ("x/new", 5, "a" * 40, "sonnet")

    def test_removal_reports_reviews_already_saving_and_running_commands(self):
        import commands
        key = ("x/new", 5, "a" * 40, "describe", "sonnet")
        with pr.RUN_LOCK:
            commands.RUN[key] = {"state": "running"}
        self.addCleanup(lambda: commands.RUN.pop(key, None))
        with mock.patch.object(pr, "cancel_status", return_value=(2, 1)):
            code, result = repos.post_route({"action": "remove", "repo": "x/new"})
        self.assertEqual(code, 200)
        self.assertEqual(result["activity"], {"cancelled_reviews": 2, "finishing_reviews": 1, "running_commands": 1, "queued_commands": 0})

    def test_a_queued_review_does_not_run_after_its_repository_is_removed(self):
        pr.RUNNING[self.key] = {"state": "queued"}
        pr.QUEUE.append(self.key)
        repos.remove("x/new")
        with mock.patch.object(pr, "run_job") as run, mock.patch.object(pr, "post_review") as post:
            pr.process_job(self.key + ("medium",))
        run.assert_not_called()
        post.assert_not_called()
        self.assertEqual((pr.RUNNING, pr.QUEUE), ({}, []))

    def test_a_review_in_flight_when_its_repository_is_removed_is_not_posted(self):
        pr.RUNNING[self.key] = {"state": "queued"}
        pr.QUEUE.append(self.key)
        with mock.patch.object(pr, "run_job", lambda *a: repos.remove("x/new")), mock.patch.object(pr, "post_review") as post, \
                mock.patch.object(pr, "load_settings", lambda: dict(pr.DEFAULTS, auto_post=True)):
            pr.process_job(self.key + ("medium",))
        post.assert_not_called()
        self.assertEqual(pr.RUNNING, {})

    def test_removing_a_repository_cancels_its_queued_and_running_reviews(self):
        running = mock.Mock(cancel=mock.Mock(return_value=True))
        pr.RUNNING[self.key] = {"state": "running", "progress": running}
        other = ("x/new", 6, "b" * 40, "sonnet")
        pr.RUNNING[other] = {"state": "queued"}
        pr.QUEUE.append(other)
        kept = ("o/a", 7, "c" * 40, "sonnet")
        pr.RUNNING[kept] = {"state": "queued"}
        repos.remove("x/new")
        running.cancel.assert_called_once_with()
        self.assertEqual((list(pr.RUNNING), pr.QUEUE), ([self.key, kept], []))

    def test_a_review_that_could_not_be_cancelled_at_removal_can_still_be_cancelled_by_name(self):
        running = mock.Mock(cancel=mock.Mock(side_effect=[False, True]))
        pr.RUNNING[self.key] = {"state": "running", "progress": running}
        repos.remove("x/new")
        self.assertEqual(pr.handle_cancel({"repo": "x/new", "number": 5}), (200, {"cancelled": 1}))
        with self.assertRaises(ValueError):
            pr.handle_cancel({"repo": "x/other", "number": 5})
        with self.assertRaises(ValueError):
            pr.handle_cancel({"repo": "x/new", "number": "5"})

    def test_nothing_is_written_to_github_for_a_repository_removed_after_the_posting_check(self):
        pr.save_review("x/new", 5, "a" * 40, "sonnet", {"state": "done", "text": "t"})
        repos.remove("x/new")
        with mock.patch.object(pr, "gh_write") as write, self.assertRaisesRegex(ValueError, "removed"):
            pr.post_review("x/new", 5, "a" * 40, "sonnet")
        write.assert_not_called()

    def test_the_fix_check_does_not_run_for_a_repository_removed_while_its_review_ran(self):
        import fixcheck
        pr.RUNNING[self.key] = {"state": "queued"}
        committed_then_removed = lambda *a: (pr.progress.current().commit(), repos.remove("x/new"))
        with mock.patch.object(pr, "run_job", committed_then_removed), mock.patch.object(fixcheck, "active", lambda: True), mock.patch.object(fixcheck, "run") as run:
            pr.process_job(self.key + ("medium",))
        run.assert_not_called()

    def test_the_board_is_not_updated_for_a_repository_removed_during_the_fix_check(self):
        import fixcheck
        repos.remove("x/new")
        with mock.patch.object(pr, "configured", lambda: {"github": True}), mock.patch.object(fixcheck.board, "refresh") as refresh,                 mock.patch.object(fixcheck.review_threads, "reconcile") as reconcile:
            fixcheck.finish("x/new", 5, "a" * 40)
        refresh.assert_not_called()
        reconcile.assert_not_called()

    def test_removal_waits_for_a_post_in_flight_so_nothing_is_written_after_it_returns(self):
        done = threading.Event()
        thread = threading.Thread(target=lambda: (repos.remove("x/new"), done.set()))
        with pr.POST_LOCK:
            thread.start()
            self.assertFalse(done.wait(0.3))
            self.assertIn("x/new", pr.REPOS)
        thread.join(10)
        self.assertTrue(done.is_set())
        self.assertNotIn("x/new", pr.REPOS)

    def test_a_command_result_is_not_posted_for_a_repository_removed_while_the_post_waited_for_its_lock(self):
        import commands
        commands.install(pr)
        sha = "a" * 40
        commands.save(("x/new", 5, sha, "describe", "sonnet"), {"state": "done", "text": "t"})

        class Removing:
            def __enter__(self):
                pr.write_json(repos.path(), {"added": []})
                repos.refresh()

            def __exit__(self, *exc):
                return False
        with mock.patch.object(pr, "POST_LOCK", Removing()), mock.patch.object(pr, "gh_write", return_value=b'{"html_url": "u"}') as write,                 mock.patch.object(pr, "gh", return_value=b'{"state": "open"}'), mock.patch.object(commands, "find_comment", lambda *a: None),                 self.assertRaisesRegex(ValueError, "removed"):
            commands.handle_post(dict(repo="x/new", number=5, sha=sha, kind="describe", model="sonnet", mode="comment"))
        write.assert_not_called()

    def test_a_review_of_a_configured_repository_still_posts(self):
        pr.RUNNING[self.key] = {"state": "queued"}
        with mock.patch.object(pr, "run_job"), mock.patch.object(pr, "post_review") as post, mock.patch.object(pr, "load_settings", lambda: dict(pr.DEFAULTS, auto_post=True)):
            pr.process_job(self.key + ("medium",))
        post.assert_called_once()

    def test_a_queued_command_does_not_run_after_its_repository_is_removed(self):
        import commands
        commands.install(pr)
        key = ("x/new", 5, "a" * 40, "describe", "sonnet")
        commands.RUN[key] = {"state": "queued"}
        repos.remove("x/new")
        with mock.patch.object(commands, "generate") as generate:
            commands.job(("cmd", key, "medium", None))
        generate.assert_not_called()
        self.assertNotIn(key, commands.RUN)

    def test_a_listing_in_flight_when_a_repository_is_removed_does_not_bring_it_back(self):
        started, release, errors = threading.Event(), threading.Event(), []

        def listing():
            try:
                pr.open_prs(force=True)
            except OSError as exc:
                errors.append(str(exc))

        def gh(path, accept=None):
            if path.startswith("/repos/x/new/pulls"):
                started.set()
                release.wait(10)
            return json.dumps([tp.pull(1)]).encode()
        with mock.patch.object(pr, "gh", gh):
            thread = threading.Thread(target=listing)
            thread.start()
            self.assertTrue(started.wait(10))
            repos.remove("x/new")
            release.set()
            thread.join(20)
            self.assertEqual(len(errors), 1)
            self.assertIn("repository list changed", errors[0])
            self.assertEqual(pr.PRS["at"], 0.0)
            self.assertNotIn("x/new", {r["repo"] for r in pr.PRS["data"]})
            self.assertEqual({r["repo"] for r in pr.open_prs()}, {"o/a", "o/b"})

    def test_configuration_change_serializes_with_final_cache_publication(self):
        for added in ([], ["x/new", "x/two"]):
            with self.subTest(added=added):
                pr.write_json(repos.path(), {"added": ["x/new"]})
                repos.refresh()
                publishing, release, changing, changed = (threading.Event() for _ in range(4))
                errors = []
                class PausedCache(dict):
                    def update(self, *args, **kwargs):
                        if kwargs.get("at", 0) > 0 and "data" in kwargs:
                            publishing.set()
                            if not release.wait(10):
                                raise RuntimeError("publication not released")
                        return super().update(*args, **kwargs)
                def listing():
                    try:
                        pr.open_prs(force=True)
                    except Exception as exc:
                        errors.append(exc)
                def change():
                    changing.set()
                    try:
                        repos.refresh()
                    except Exception as exc:
                        errors.append(exc)
                    finally:
                        changed.set()
                def fetch(repo, now):
                    self.assertFalse(pr.PRS_CONFIG_LOCK.locked())
                    return [{"repo": repo, "number": 1}]
                with mock.patch.object(pr, "PRS", PausedCache(pr.PRS)), mock.patch.object(pr, "list_repo", fetch):
                    reader = threading.Thread(target=listing)
                    reader.start()
                    writer = None
                    try:
                        self.assertTrue(publishing.wait(10))
                        self.assertTrue(pr.PRS_CONFIG_LOCK.locked())
                        pr.write_json(repos.path(), {"added": added})
                        writer = threading.Thread(target=change)
                        writer.start()
                        self.assertTrue(changing.wait(10))
                        self.assertFalse(changed.wait(0.1))
                    finally:
                        release.set()
                        reader.join(10)
                        if writer:
                            writer.join(10)
                    self.assertFalse(reader.is_alive())
                    self.assertFalse(writer.is_alive())
                    self.assertEqual(errors, [])
                    self.assertEqual(pr.PRS["at"], 0.0)
                    self.assertEqual(set(pr.REPOS), {"o/a", "o/b", *added})
                    self.assertTrue(all(row["repo"] in pr.REPOS for row in pr.PRS["data"]))
                    self.assertEqual({row["repo"] for row in pr.open_prs()}, set(pr.REPOS))

    def test_a_listing_in_flight_when_a_repository_is_added_is_not_kept_as_complete(self):
        started, release, errors = threading.Event(), threading.Event(), []

        def listing():
            try:
                pr.live_prs(force=True)
            except OSError as exc:
                errors.append(str(exc))

        def gh(path, accept=None):
            if path.startswith("/repos/o/b/pulls"):
                started.set()
                release.wait(10)
            return json.dumps([tp.pull(1)]).encode()
        with mock.patch.object(pr, "gh", gh):
            thread = threading.Thread(target=listing)
            thread.start()
            self.assertTrue(started.wait(10))
            pr.write_json(repos.path(), {"added": ["x/new", "x/two"]})
            repos.refresh()
            release.set()
            thread.join(20)
            self.assertEqual(len(errors), 1)
            self.assertIn("repository list changed", errors[0])
            self.assertEqual(pr.PRS["at"], 0.0)
            self.assertEqual({r["repo"] for r in pr.open_prs()}, {"o/a", "o/b", "x/new", "x/two"})


class Route(Base):
    def setUp(self):
        super().setUp()
        for patcher in (mock.patch.object(pr, "read_secret", lambda name: "sek" if name == "proxy-secret" else "tok"),
                        mock.patch.object(pr, "gh", github(known=("x/new",))), mock.patch.object(pr, "ALLOWED_USERS", {"*"}),
                        mock.patch.object(pr, "SETTINGS_OWNERS", {"example-user"})):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), pr.Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def call(self, body, user):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1])
        headers = {"X-Review-Proxy": "sek", "X-Auth-Request-Preferred-Username": user, "X-Requested-With": "pr-review"}
        conn.request("POST", "/review/api/repos", json.dumps(body), headers)
        resp = conn.getresponse()
        return resp.status, json.loads(resp.read())

    def test_only_the_owner_changes_the_list(self):
        code, out = self.call({"action": "add", "repo": "x/new", "_user": "example-user"}, "somedev")
        self.assertEqual((code, out["error"]), (403, pr.OWNER_ONLY))
        self.assertEqual(repos.added(), [])
        code, out = self.call({"action": "add", "repo": "x/new"}, "example-user")
        self.assertEqual((code, out["changed"], out["added"], out["server"]), (200, "x/new", ["x/new"], ["o/a", "o/b"]))
        self.assertIn("x/new", pr.REPOS)
        code, out = self.call({"action": "add", "repo": "x/missing"}, "example-user")
        self.assertEqual(code, 400)
        self.assertIn("cannot see x/missing", out["error"])
        self.assertEqual(self.call({"action": "rename", "repo": "x/new"}, "example-user")[0], 400)
        self.assertEqual(self.call({"action": "add", "repo": "x/new", "extra": 1}, "example-user")[0], 400)
        code, out = self.call({"action": "remove", "repo": "x/new"}, "example-user")
        self.assertEqual((code, out["added"]), (200, []))
        self.assertNotIn("x/new", pr.REPOS)

    def test_without_a_token_the_page_is_told_so(self):
        with mock.patch.object(pr, "gh", mock.Mock(side_effect=pr.Missing("GitHub token is not set on the server"))):
            code, out = self.call({"action": "add", "repo": "x/new"}, "example-user")
        self.assertEqual((code, out["error"]), (409, "GitHub token is not set on the server"))



def case_sensitive():
    with tempfile.TemporaryDirectory() as tmp:
        (Path(tmp) / "a").mkdir()
        return not (Path(tmp) / "A").exists()


class CaseOnlyChange(Base):
    def setUp(self):
        super().setUp()
        commands.install(pr)

    def put_everything(self):
        tracked("o/a", 5, [finding("Missing null check")])
        pr.save_review("o/a", 5, A, "sonnet", tp.stored("sonnet", 100))
        history.archive("o/a", 5, A, "sonnet", tp.stored("sonnet", 50))
        key = ("o/a", 5, A, "describe", "sonnet")
        pr.write_json(commands.path_for(key), {"state": "done", "kind": "describe", "text": "t"})
        brain.folder("o/a").mkdir(parents=True)
        (brain.folder("o/a") / "files.json").write_text("{}")

    def test_the_data_follows_the_repository_to_the_new_spelling(self):
        self.put_everything()
        with mock.patch.object(pr, "REPOS", ["O/A", "o/b"]):
            self.assertEqual(len(fd.load("O/A", 5, "sonnet")["findings"]), 1)
            self.assertEqual(len(fd.load("o/a", 5, "sonnet")["findings"]), 1)
            self.assertEqual(pr.load_review("O/A", 5, A, "sonnet")["finished"], 100)
            self.assertEqual(commands.load(("O/A", 5, A, "describe", "sonnet"))["text"], "t")
            self.assertTrue((brain.folder("O/A") / "files.json").exists())
            self.assertEqual([(i["repo"], i["number"]) for i in history.listing()[0]], [("O/A", 5)] * 3)
            for kind in ("findings", "reviews", "history", "commands", "brain"):
                self.assertEqual(os.listdir(pr.DATA / kind), ["O__A"], kind)

    def test_a_spelling_moved_to_settings_keeps_the_data_too(self):
        self.put_everything()
        with mock.patch.object(pr, "ENV_REPOS", ["o/b"]), mock.patch.object(pr, "REPOS", ["o/b"]), mock.patch.object(repos, "stored", lambda: ["O/a"]):
            repos.refresh()
            self.assertEqual(pr.REPOS, ["o/b", "O/a"])
            self.assertEqual(len(fd.load("o/a", 5, "sonnet")["findings"]), 1)
            self.assertEqual(os.listdir(pr.DATA / "findings"), ["O__a"])
            self.assertEqual(lr.known_repos(), ["O/a", "o/b"])

    def test_two_spellings_of_one_pull_request_are_one_vote(self):
        item = {"evidence": [{"signal": "ignored", "repo": "o/a", "pr": 5}, {"signal": "ignored", "repo": "O/A", "pr": 5},
                             {"signal": "ignored", "repo": "o/a", "pr": 6}]}
        self.assertEqual(lr.votes(item), 2)
        self.assertEqual(lr.prs_with(item, ("ignored",)), {("o/a", 5), ("o/a", 6)})

    def test_both_spellings_listed_as_known_are_one_repository(self):
        tracked("o/a", 5, [finding("Missing null check")])
        with mock.patch.object(pr, "REPOS", ["O/A"]):
            self.assertEqual(lr.known_repos(), ["O/A"])

    def test_merging_keeps_both_files_when_each_folder_has_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, dst = Path(tmp) / "src", Path(tmp) / "dst"
            for folder, name, text, mtime in ((src, "5-sonnet.json", "new", 200), (dst, "5-sonnet.json", "old", 100), (src, "6-sonnet.json", "only", 100)):
                folder.mkdir(exist_ok=True)
                (folder / name).write_text(text)
                os.utime(folder / name, (mtime, mtime))
            (src / "gen-1").mkdir()
            (src / "gen-1" / "files.json").write_text("{}")
            self.assertEqual(repos.merge_folder(src, dst), ["5-sonnet.json"])
            self.assertFalse(src.exists())
            self.assertEqual({p.name: p.read_text() for p in dst.glob("*.json")}, {"5-sonnet.json": "new", "6-sonnet.json": "only"})
            self.assertEqual((dst / "5-sonnet.json.case-conflict").read_text(), "old")
            self.assertTrue((dst / "gen-1" / "files.json").exists())

    @unittest.skipUnless(case_sensitive(), "needs a case-sensitive file system, like the server's")
    def test_conflicting_case_variant_findings_block_readiness_until_resolved(self):
        import ready
        tracked("o/a", 5, [finding("Old finding")])
        source = pr.DATA / "findings" / "o__a" / "5-sonnet.json"
        target = pr.DATA / "findings" / "O__A" / "5-sonnet.json"
        target.parent.mkdir()
        target.write_text(source.read_text(encoding="utf-8").replace("Old finding", "Different finding"), encoding="utf-8")
        with mock.patch.object(pr, "REPOS", ["O/A"]):
            self.assertEqual(fd.stored_models("O/A", 5), ["sonnet"])
            with self.assertRaisesRegex(fd.Unreadable, "conflicting case-variant"):
                fd.load("O/A", 5, "sonnet")
            with self.assertRaises(fd.Unreadable):
                ready.tracked("O/A", 5)
        self.assertTrue((target.parent / "5-sonnet.json.case-conflict").exists())

    @unittest.skipUnless(case_sensitive(), "needs a case-sensitive file system, like the server's")
    def test_folders_of_both_spellings_are_merged_into_the_current_one(self):
        tracked("o/a", 5, [finding("Old finding")])
        old = (pr.DATA / "findings" / "o__a" / "5-sonnet.json").read_text(encoding="utf-8")
        (pr.DATA / "findings" / "O__A").mkdir()
        (pr.DATA / "findings" / "O__A" / "6-sonnet.json").write_text(old.replace("Old finding", "New finding"), encoding="utf-8")
        self.assertEqual(sorted(os.listdir(pr.DATA / "findings")), ["O__A", "o__a"])
        with mock.patch.object(pr, "REPOS", ["O/A"]):
            self.assertEqual([f["title"] for f in fd.load("O/A", 5, "sonnet")["findings"]], ["Old finding"])
            self.assertEqual([f["title"] for f in fd.load("O/A", 6, "sonnet")["findings"]], ["New finding"])
        self.assertEqual(os.listdir(pr.DATA / "findings"), ["O__A"])

if __name__ == "__main__":
    import unittest
    unittest.main()
