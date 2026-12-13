"""State the server must neither reset nor lose: saved settings that cannot be read (#92), reviewer notes (restart-safe migration, request size), and
the open pull request listing (every page, or an explicit failure)."""
import http.client
import json
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import test_pr_review as tp  # sets REPOS before pr_review is imported; imported as a module so its tests do not run twice
import pr_review as pr
import blocking as bl
import errorlog
import learning as lr
import outcomes as oc
import test_blocking as tb
from test_learning import finding, tracked


def logged(fragment):
    return [e for e in errorlog.read(status="all")["entries"] if fragment in e["what"]]


class SavedSettings(tp.Base):
    def settings_file(self):
        return pr.DATA / "settings.json"

    def break_file(self, text="{not json"):
        self.settings_file().write_text(text, encoding="utf-8")

    def test_a_disabled_auto_post_stays_disabled_when_the_file_cannot_be_read(self):
        pr.update_settings({"auto_post": False})
        self.assertFalse(pr.load_settings()["auto_post"])
        for bad in ("{not json", "[]", "null", ""):
            self.break_file(bad)
            self.assertFalse(pr.load_settings()["auto_post"], bad)
        self.settings_file().unlink()
        self.settings_file().mkdir()
        self.assertFalse(pr.load_settings()["auto_post"])

    def test_without_a_good_copy_nothing_is_posted_and_the_file_is_kept(self):
        self.break_file()
        loaded = pr.load_settings()
        self.assertEqual((loaded["auto_post"], loaded["auto_review"], loaded["enforce_draft"]), (False, False, False))
        with self.assertRaisesRegex(ValueError, "cannot be read"):
            pr.update_settings({"default_effort": "high"})
        self.assertEqual(self.settings_file().read_text(encoding="utf-8"), "{not json")

    def test_invalid_safety_values_keep_the_last_good_settings_or_fail_safe(self):
        pr.update_settings({"auto_post": False})
        self.break_file('{"auto_post": "yes"}')
        self.assertFalse(pr.load_settings()["auto_post"])
        pr.LAST_GOOD.clear()
        self.assertFalse(pr.load_settings()["auto_post"])
        with self.assertRaisesRegex(ValueError, "cannot be read"):
            pr.update_settings({"auto_post": True})
        self.assertEqual(self.settings_file().read_text(encoding="utf-8"), '{"auto_post": "yes"}')

    def test_a_missing_file_is_a_first_run_with_the_defaults(self):
        self.assertTrue(pr.load_settings()["auto_post"])
        self.assertEqual(pr.stored_settings(), {})

    def test_the_error_is_recorded_once_and_clears_when_the_file_is_fixed(self):
        self.break_file()
        for _ in range(3):
            pr.load_settings()
        self.assertEqual(len(logged("settings.json")), 1)
        pr.write_json(self.settings_file(), {"auto_post": False})
        self.assertFalse(pr.load_settings()["auto_post"])
        self.break_file()
        pr.load_settings()
        self.assertEqual(logged("settings.json")[0].get("repeats"), 1)

    def test_a_review_is_not_posted_while_the_settings_cannot_be_read(self):
        self.break_file()
        key = ("o/a", 5, "a" * 40, "sonnet")
        pr.RUNNING[key] = {"state": "queued"}
        with mock.patch.object(pr, "run_job"), mock.patch.object(pr, "post_review") as post:
            pr.process_job(key + ("medium",))
        post.assert_not_called()

    def test_a_good_copy_lets_a_change_replace_the_unreadable_file(self):
        pr.update_settings({"auto_post": False})
        self.break_file()
        self.assertFalse(pr.update_settings({"default_effort": "high"})["auto_post"])
        self.assertEqual(json.loads(self.settings_file().read_text(encoding="utf-8"))["default_effort"], "high")


class SavedLearningSettings(tp.Base):
    def setUp(self):
        super().setUp()
        bl.PUBLISHED.clear()
        saved = dict(pr.BOT)
        pr.BOT.clear()
        self.addCleanup(lambda: (pr.BOT.clear(), pr.BOT.update(saved)))
        for p in (mock.patch.object(pr, "REPOS", ["o/a"]), mock.patch.object(pr, "configured", lambda: {"github": True})):
            p.start()
            self.addCleanup(p.stop)
        self.file = pr.DATA / "learnings" / lr.SETTINGS_NAME
        tb.turn_on()
        tracked("o/a", 5, [finding("SQL built from user input", severity="high")])
        self.fake = tb.FakeGitHub()
        self.cycle()

    def cycle(self):
        with mock.patch.object(pr, "gh", self.fake.gh), mock.patch.object(pr, "gh_write", self.fake.gh_write):
            return bl.cycle()

    def test_an_enabled_gate_stays_failing_when_the_settings_cannot_be_read(self):
        self.assertEqual(self.fake.posted[-1][1], "pending")
        for bad in ("{not json", "[]", ""):
            self.file.write_text(bad, encoding="utf-8")
            bl.PUBLISHED.clear()
            self.cycle()
            self.assertEqual(self.fake.posted[-1][1], "pending", bad)
        self.assertTrue(lr.settings()["block"])

    def test_without_a_good_copy_the_failing_status_is_left_alone(self):
        self.file.write_text("{not json", encoding="utf-8")
        pr.LAST_GOOD.clear()
        bl.PUBLISHED.clear()
        before = len(self.fake.posted)
        with self.assertRaisesRegex(RuntimeError, "cannot be read"):
            self.cycle()
        self.assertEqual(len(self.fake.posted), before)
        self.assertEqual(self.fake.posted[-1][1], "pending")
        with self.assertRaisesRegex(ValueError, "cannot be read"):
            lr.save_settings({"block": False})
        self.assertEqual(self.file.read_text(encoding="utf-8"), "{not json")

    def test_invalid_gate_setting_keeps_the_last_good_gate_or_stops_publication(self):
        self.file.write_text('{"block": "false"}', encoding="utf-8")
        bl.PUBLISHED.clear()
        self.cycle()
        self.assertEqual(self.fake.posted[-1][1], "pending")
        self.assertTrue(lr.settings()["block"])
        pr.LAST_GOOD.clear()
        before = len(self.fake.posted)
        with self.assertRaisesRegex(RuntimeError, "cannot be read"):
            self.cycle()
        self.assertEqual(len(self.fake.posted), before)
        self.assertEqual(self.file.read_text(encoding="utf-8"), '{"block": "false"}')

    def test_switching_the_gate_off_on_purpose_still_clears_it(self):
        pr.POST_ROUTES["/review/api/learning"]({"action": "settings", "block": False})
        self.cycle()
        self.assertEqual(self.fake.posted[-1][1:], ("success", "Merge block is switched off"))


class Notes(tp.Base):
    def test_unreadable_notes_are_never_an_empty_baseline(self):
        path = pr.notes_path()
        pr.save_notes("global", "unseen saved notes")
        read_text = Path.read_text
        for error in (PermissionError("denied"), OSError("read failed")):
            with self.subTest(error=type(error).__name__):
                def unreadable(target, *args, **kwargs):
                    if target == path:
                        raise error
                    return read_text(target, *args, **kwargs)
                with mock.patch.object(Path, "read_text", unreadable):
                    with self.assertRaises(type(error)):
                        pr.all_notes()
                    with self.assertRaises(type(error)):
                        pr.handle_notes({"text": "replacement", "_expected": ""})
                self.assertEqual(path.read_text(encoding="utf-8"), "unseen saved notes")

    def test_only_missing_notes_have_an_empty_baseline(self):
        self.assertEqual(pr.all_notes()["global"], "")
        self.assertEqual(pr.handle_notes({"text": "first notes", "_expected": ""}), (200, {"saved": "first notes"}))

    def folder(self):
        folder = pr.DATA / "notes"
        folder.mkdir(parents=True, exist_ok=True)
        return folder

    def test_an_interruption_after_the_notes_were_written_does_not_duplicate_them(self):
        folder = self.folder()
        (folder / "global.md").write_text("Prefer small fixes.\n", encoding="utf-8")
        (folder / "o__a.md").write_text("Loader takes a file path only.\n", encoding="utf-8")
        real = Path.replace

        def killed(self, target):
            if self.suffix == ".md":
                raise OSError("killed")
            return real(self, target)
        with mock.patch.object(Path, "replace", killed), self.assertRaises(OSError):
            pr.migrate_notes()
        self.assertIn("Loader takes", (folder / "global.md").read_text(encoding="utf-8"))
        self.assertTrue((folder / "o__a.md").exists())
        self.assertEqual(pr.load_notes().count("Loader takes"), 1)
        self.assertEqual(pr.load_notes().count("Loader takes"), 1)
        self.assertEqual(sorted(p.name for p in folder.iterdir()), ["global.md", "o__a.md.migrated"])

    def test_legacy_notes_that_would_pass_the_limit_are_kept_and_reported_not_cut(self):
        folder = self.folder()
        (folder / "global.md").write_text("g" * 100, encoding="utf-8")
        for repo in ("a", "b", "c"):
            (folder / f"o__{repo}.md").write_text(repo * 5000, encoding="utf-8")
        text = pr.load_notes()
        self.assertLessEqual(len(text), pr.NOTES_MAX)
        self.assertEqual(sum(text.count(c * 5000) for c in "abc"), 2)
        self.assertEqual(sorted(p.name for p in folder.glob("o__*.md")), ["o__c.md"])
        self.assertEqual(len(logged("were not added")), 1)
        self.assertEqual(pr.system_with_notes("BASE").count("c" * 5000), 0)
        pr.save_notes("global", "short")
        self.assertIn("c" * 5000, pr.load_notes())
        self.assertEqual(list(folder.glob("o__*.md")), [])
        self.assertEqual((folder / "o__c.md.migrated").read_text(encoding="utf-8"), "c" * 5000)

    def test_notes_at_exactly_the_limit_are_accepted_and_one_more_is_not(self):
        self.assertEqual(len(pr.save_notes("global", "x" * pr.NOTES_MAX)), pr.NOTES_MAX)
        with self.assertRaises(ValueError):
            pr.save_notes("global", "x" * (pr.NOTES_MAX + 1))


class RequestSize(tp.Base):
    def setUp(self):
        super().setUp()
        for patcher in (mock.patch.object(pr, "read_secret", lambda name: "sek" if name == "proxy-secret" else ""), mock.patch.object(pr, "REPOS", ["o/a"]),
                        mock.patch.object(pr, "ALLOWED_USERS", {"*"}), mock.patch.object(pr, "SETTINGS_OWNERS", {"nomad"})):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), pr.Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def post(self, path, raw):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1], timeout=30)
        conn.request("POST", path, raw, {"X-Review-Proxy": "sek", "X-Auth-Request-Preferred-Username": "nomad", "X-Requested-With": "pr-review"})
        resp = conn.getresponse()
        return resp.status, json.loads(resp.read())

    def note(self, text, ensure_ascii=True):
        return self.post("/review/api/notes", json.dumps({"repo": "global", "text": text, "_expected": pr.load_notes()}, ensure_ascii=ensure_ascii).encode("utf-8"))

    def test_a_note_of_ten_thousand_characters_is_saved(self):
        self.assertEqual(self.note("n" * 10_000)[0], 200)
        self.assertEqual(pr.load_notes(), "n" * 10_000)

    def test_a_full_note_of_multibyte_characters_is_saved_however_the_client_encodes_it(self):
        for text in ("é" * pr.NOTES_MAX, "日" * pr.NOTES_MAX, "\U0001F600" * pr.NOTES_MAX, "\n" * pr.NOTES_MAX, '"' * pr.NOTES_MAX):
            for ensure_ascii in (True, False):
                self.assertEqual(self.note(text, ensure_ascii)[0], 200, (text[0], ensure_ascii))
                self.assertEqual(pr.load_notes(), text)

    def test_a_note_over_the_character_limit_is_refused_clearly(self):
        pr.save_notes("global", "kept")
        code, out = self.note("x" * (pr.NOTES_MAX + 1))
        self.assertEqual(code, 400)
        self.assertIn(str(pr.NOTES_MAX), out["error"])
        self.assertEqual(pr.load_notes(), "kept")

    def test_a_body_over_the_limit_is_refused_with_413_and_never_parsed(self):
        pr.save_notes("global", "kept")
        code, out = self.post("/review/api/notes", b'{"repo": "global", "text": "' + b"x" * pr.NOTES_BODY + b'"}')
        self.assertEqual(code, 413)
        self.assertIn("too large", out["error"])
        self.assertEqual(pr.load_notes(), "kept")

    def test_other_routes_keep_their_small_limit_to_the_byte(self):
        def body(size):
            pad = size - len(json.dumps({"auto_post": True, "pad": ""}))
            raw = json.dumps({"auto_post": True, "pad": "x" * pad}).encode()
            self.assertEqual(len(raw), size)
            return raw
        self.assertEqual(self.post("/review/api/settings", body(pr.MAX_BODY))[0], 400)
        code, out = self.post("/review/api/settings", body(pr.MAX_BODY + 1))
        self.assertEqual(code, 413)
        self.assertIn(str(pr.MAX_BODY), out["error"])

    def test_a_bad_length_is_a_plain_error(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1], timeout=30)
        conn.request("POST", "/review/api/notes", None, {"X-Review-Proxy": "sek", "X-Auth-Request-Preferred-Username": "nomad", "X-Requested-With": "pr-review", "Content-Length": "x"})
        self.assertEqual(conn.getresponse().status, 400)


def numbered(total):
    return [tp.pull(n) for n in range(1, total + 1)]


class Listing(tp.Base):
    def test_graphql_does_not_return_an_incomplete_list_at_its_cap(self):
        page = {"repository": {"pullRequests": {"nodes": [{"number": n} for n in range(50)], "pageInfo": {"hasNextPage": True, "endCursor": "next"}}}}
        with mock.patch.object(pr, "MAX_PR_PAGES", 1), mock.patch.object(pr, "gh_graphql", return_value=page):
            with self.assertRaisesRegex(ValueError, "GraphQL list would be incomplete"):
                pr.graphql_pulls("o/a", 1)

    def test_graphql_retries_when_pull_requests_move_between_pages(self):
        def page(numbers, more=False, cursor=None):
            return {"repository": {"pullRequests": {"nodes": [{"number": n} for n in numbers],
                                                    "pageInfo": {"hasNextPage": more, "endCursor": cursor}}}}
        pages = [page(range(1, 51), True, "next"), page(range(51, 101)),
                 page(range(2, 52), True, "next"), page(range(52, 102)),
                 page(range(2, 52), True, "next"), page(range(52, 102)),
                 page(range(2, 52), True, "next"), page(range(52, 102))]
        with mock.patch.object(pr, "gh_graphql", side_effect=pages), mock.patch.object(pr, "pull_row", side_effect=lambda repo, node: node), \
                mock.patch.object(pr, "remember") as remember:
            rows = pr.graphql_pulls("o/a", 1)
        self.assertEqual([r["number"] for r in rows], list(range(2, 102)))
        self.assertEqual(remember.call_count, 100)

    def test_graphql_never_accepts_duplicate_pull_requests(self):
        page = {"repository": {"pullRequests": {"nodes": [{"number": 1}, {"number": 1}],
                                                "pageInfo": {"hasNextPage": False, "endCursor": None}}}}
        with mock.patch.object(pr, "gh_graphql", return_value=page), mock.patch.object(pr, "remember") as remember:
            with self.assertRaisesRegex(ValueError, "kept changing"):
                pr.graphql_pulls("o/a", 1)
        remember.assert_not_called()

    def serve(self, order, calls=None, after_page=None):
        def gh(path, accept=None):
            page = int(path.rsplit("page=", 1)[1])
            if calls is not None:
                calls.append(page)
            out = order[(page - 1) * 100:page * 100]
            if after_page:
                after_page(page)
            return json.dumps(out).encode()
        return gh

    def test_more_than_a_thousand_open_pull_requests_are_all_listed(self):
        calls = []
        with mock.patch.object(pr, "gh", self.serve(numbered(1001), calls)):
            found = pr.repo_pulls("o/a")
        self.assertEqual(sorted(p["number"] for p in found), list(range(1, 1002)))
        self.assertEqual(calls, list(range(1, 12)) * 2)

    def test_a_full_final_page_at_the_cap_is_probed_and_one_more_is_reported(self):
        with mock.patch.object(pr, "MAX_PR_PAGES", 2):
            calls = []
            with mock.patch.object(pr, "gh", self.serve(numbered(200), calls)):
                self.assertEqual(len(pr.repo_pulls("o/a")), 200)
            self.assertEqual(calls, [1, 2, 3] * 2)
            with mock.patch.object(pr, "gh", self.serve(numbered(201))), self.assertRaisesRegex(ValueError, "more than 200 open pull requests"):
                pr.repo_pulls("o/a")

    def test_an_incomplete_listing_keeps_the_last_rows_and_is_reported_not_trusted(self):
        with mock.patch.object(pr, "REPOS", ["o/a"]), mock.patch.object(pr, "MAX_PR_PAGES", 1):
            with mock.patch.object(pr, "gh", self.serve(numbered(50))):
                self.assertEqual(len(pr.open_prs(force=True)), 50)
            pr.PRS["retry"] = {}
            with mock.patch.object(pr, "gh", self.serve(numbered(150))):
                rows = pr.open_prs(force=True)
            self.assertTrue(rows and all(r.get("stale") for r in rows))
            self.assertIn("more than 100", pr.repo_errors())
            self.assertEqual(pr.live_prs(force=False), [])

    def test_a_pull_request_moving_from_the_second_page_to_the_first_is_not_lost(self):
        order, moved, calls = numbered(250), [], []

        def move(page):
            if page == 1 and not moved:
                moved.append(True)
                order.insert(0, order.pop(149))
        with mock.patch.object(pr, "gh", self.serve(order, calls, move)):
            found = pr.repo_pulls("o/a")
        self.assertEqual(sorted(p["number"] for p in found), list(range(1, 251)))
        self.assertEqual(calls, [1, 2, 1, 2, 3, 1, 2, 3])

    def test_a_listing_that_keeps_moving_is_reported_and_never_cached(self):
        order = numbered(250)

        def churn(page):
            if page == 1:
                order.insert(0, order.pop(149))
        with mock.patch.object(pr, "REPOS", ["o/a"]), mock.patch.object(pr, "gh", self.serve(order, None, churn)):
            with self.assertRaisesRegex(ValueError, "kept changing"):
                pr.open_prs(force=True)
            self.assertEqual(pr.PRS["data"], [])

    def test_outcomes_do_not_close_pull_requests_of_a_repository_that_could_not_be_listed(self):
        tracked("o/a", 5, [finding("A")])
        pr.PRS["errors"] = {"o/a": "more than 3000 open pull requests"}
        with mock.patch.object(pr, "open_prs", lambda force=False: []), mock.patch.object(pr, "REPOS", ["o/a"]), mock.patch.object(oc, "close_out") as close:
            self.assertEqual(oc.sweep(), 0)
        close.assert_not_called()
        pr.PRS["errors"] = {}
        with mock.patch.object(pr, "open_prs", lambda force=False: []), mock.patch.object(pr, "REPOS", ["o/a"]), mock.patch.object(oc, "close_out") as close:
            self.assertEqual(oc.sweep(), 1)


if __name__ == "__main__":
    unittest.main()
