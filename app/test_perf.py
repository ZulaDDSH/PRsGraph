import contextlib
import gzip
import http.client
import os
import threading
import time
import tracemalloc
import unittest
import urllib.error
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from test_pr_review import Base  # sets REPOS before pr_review is imported
import brain
import commands
import findings as fd
import freshness
import history
import learning
import merged
import pr_review as pr
import ready
import repos
import usage


class IndexSave(Base):
    def test_the_chunk_list_is_compressed_at_the_fast_level_and_reads_back(self):
        levels, real = [], gzip.compress

        def compress(data, compresslevel=9, **kw):
            levels.append(compresslevel)
            return real(data, compresslevel, **kw)

        files, chunks, vectors = {"a.py": "x"}, [{"path": "a.py", "start": 1, "text": "def a(): pass"}], [[0.5] * brain.DIM]
        with mock.patch.object(brain.gzip, "compress", compress):
            brain.save("o/a", files, chunks, vectors)
        self.assertEqual(levels, [1])
        brain._LOADED.clear()
        loaded = brain.load("o/a")
        self.assertEqual((loaded[0], loaded[1], list(loaded[2][0])), (files, chunks, vectors[0]))


def listings(fn, root):
    """(result, the folders under `root` that fn listed, in order)."""
    seen = []

    def counted(real):
        def call(path=".", *a, **k):
            if str(path).startswith(str(root)):
                seen.append(Path(path).relative_to(root).as_posix())
            return real(path, *a, **k)
        return call

    with mock.patch("os.listdir", counted(os.listdir)), mock.patch("os.scandir", counted(os.scandir)):
        out = fn()
    return out, seen


def store(repo, number, model, **extra):
    fd.save(repo, number, model, dict({"findings": [{"id": "F1", "status": "open", "severity": "high", "path": "a.py", "title": f"Bug {number}"}], "rounds": [], "next": 2}, **extra))


class LearningStores(Base):
    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(pr, "REPOS", ["o/a"])
        patcher.start()
        self.addCleanup(patcher.stop)
        for number in (5, 50, 500):
            for model in ("sonnet", "opus"):
                store("o/a", number, model)
        self.folder = fd.path_for("o/a", 5, "sonnet").parent

    def walk(self):
        return list(learning.stores("o/a"))

    def test_the_findings_folder_is_listed_once_whatever_the_number_of_stores(self):
        got, seen = listings(self.walk, pr.DATA)
        self.assertEqual(seen.count("findings/o__a"), 1)
        self.assertEqual(sorted((n, m) for n, m, _ in got), [(n, m) for n in (5, 50, 500) for m in ("opus", "sonnet")])
        self.assertTrue(all(s == fd.load("o/a", n, m) for n, m, s in got))

    def test_a_store_with_only_a_numbered_conflict_copy_is_unreadable(self):
        (self.folder / "50-opus.json.case-conflict2").write_text("{}", encoding="utf-8")
        with mock.patch.object(learning.errorlog, "report") as report:
            got = self.walk()
        self.assertEqual(sorted((n, m) for n, m, _ in got), [(5, "opus"), (5, "sonnet"), (50, "sonnet"), (500, "opus"), (500, "sonnet")])
        self.assertEqual((report.call_count, report.call_args.kwargs["number"], report.call_args.kwargs["model"]), (1, 50, "opus"))
        with self.assertRaises(fd.Unreadable):
            fd.load("o/a", 50, "opus")

    def test_a_repository_without_findings_has_no_stores(self):
        self.assertEqual(list(learning.stores("o/none")), [])

    def test_a_save_still_sees_a_conflict_copy_made_after_a_walk(self):
        loaded = self.walk()[0]
        (self.folder / f"{loaded[0]}-{loaded[1]}.json.case-conflict").write_text("{}", encoding="utf-8")
        with self.assertRaises(fd.Unreadable):
            fd.save("o/a", loaded[0], loaded[1], loaded[2])


class HistoryReviewers(Base):
    def setUp(self):
        super().setUp()
        for p in (mock.patch.object(pr, "REPOS", ["o/a"]),):
            p.start()
            self.addCleanup(p.stop)
        history.CACHE.clear()
        self.addCleanup(history.CACHE.clear)
        self.shas = {n: f"{n:x}".rjust(40, "a") for n in range(1, 9)}
        done = {"state": "done", "finished": 5}
        self.review(1, "sonnet", done)
        self.review(1, "opus", done)
        self.review(2, "sonnet", dict(done, superseded=True))
        self.review(2, "opus", {"state": "failed"})
        self.review(3, None, done)
        self.review(4, None, dict(done, model="opus"))
        self.review(4, "haiku", done)
        self.review(5, None, done)
        self.review(5, "sonnet", dict(done, superseded=True))
        self.review(6, None, dict(done, superseded=True))
        self.review(6, "sonnet", done)
        self.review(7, "sonnet", {"state": "failed"})
        pr.write_json(pr.DATA / "history" / "o__a" / f"7-{self.shas[7][:12]}-sonnet-1000.json", dict(done, model="sonnet"))
        pr.write_json(pr.DATA / merged.FILE, {"repos": {"o/a": [{"number": n, "title": "t", "author": "dev", "url": "u", "merged_at": n, "base": "main", "sha": sha,
                                                             "merge_sha": ""} for n, sha in self.shas.items()]}})

    def review(self, number, model, data):
        pr.write_json(pr.review_file("o/a", number, self.shas[number], model), data)

    def reviewers(self):
        return {i["number"]: i["reviewers"] for i in history.listing()[0] if i["type"] == "merged"}

    def test_the_reviewers_are_those_the_stored_reviews_of_the_head_name(self):
        expected = {n: sorted(m for m, (_, d) in pr.stored_files("o/a", n, sha).items() if freshness.usable(d)) for n, sha in self.shas.items()}
        self.assertEqual(expected, {1: ["opus", "sonnet"], 2: [], 3: ["sonnet"], 4: ["haiku", "opus"], 5: [], 6: ["sonnet"], 7: [], 8: []})
        self.assertEqual(self.reviewers(), expected)
        self.assertEqual(self.reviewers(), expected, "the same from the cached items")
        self.assertFalse([i for i in history.listing()[0] if "usable" in i])

    def test_a_review_rewritten_as_superseded_stops_naming_its_model(self):
        self.reviewers()
        self.review(1, "opus", {"state": "done", "finished": 5, "superseded": True})
        self.assertEqual(self.reviewers()[1], ["sonnet"])

    def test_the_reviews_folder_is_not_listed_again_for_each_merged_pull_request(self):
        history.listing()
        _, seen = listings(history.listing, pr.DATA)
        self.assertEqual(seen.count("reviews/o__a"), 1)


def head(number):
    return f"{number:x}".rjust(40, "c")


class StatePass(Base):
    NUMBERS = (5, 50, 500, 6, 7, 8, 9)

    def setUp(self):
        super().setUp()
        pr.update_settings({"comment_style": "separate"})
        for p in (mock.patch.object(pr, "REPOS", ["o/a"]), mock.patch.object(pr.errorlog, "report")):
            p.start()
            self.addCleanup(p.stop)
        done = {"state": "done", "finished": 100, "findings_listed": True, "truncated": False}
        old = "d" * 40
        self.review(5, "sonnet", done)
        self.review(5, "opus", dict(done, finished=90))
        store("o/a", 5, "sonnet")
        finding = {"id": "F1", "status": "open", "severity": "high", "path": "b.py", "title": "Explained"}
        store("o/a", 5, "opus", findings=[dict(finding, explained={"accepted": True})])
        self.review(50, "sonnet", dict(done, superseded=True))
        self.review(50, "opus", {"state": "failed", "error": "boom", "finished": 80})
        self.review(50, "haiku", done, old)
        store("o/a", 50, "haiku")
        self.review(500, None, dict(done, model="opus"))
        store("o/a", 500, "opus")
        self.review(6, "sonnet", done)
        store("o/a", 6, "sonnet")
        copy = fd.path_for("o/a", 6, "opus")
        copy.with_name(copy.name + ".case-conflict2").write_text("{}", encoding="utf-8")
        self.review(7, "sonnet", dict(done, superseded=True), old)
        self.review(8, "sonnet", done, old)
        self.review(8, "opus", done, "e" * 40)
        store("o/a", 8, "sonnet")
        self.rows = [self.row(n) for n in self.NUMBERS]

    def row(self, number):
        return {"repo": "o/a", "number": number, "sha": head(number), "draft": False, "title": f"PR {number}", "url": "u", "author": "dev", "updated": "x"}

    def review(self, number, model, data, sha=None):
        pr.write_json(pr.review_file("o/a", number, sha or head(number), model), data)

    def age(self):
        for kind in ("reviews", "findings"):
            os.utime(pr.DATA / kind / "o__a", (1000, 1000))

    def test_the_rows_are_those_built_without_a_listing(self):
        expected = [pr.with_freshness(dict(r, **pr.review_fields(r)), cached=True) for r in self.rows]
        got = pr.overlay_local(self.rows)
        self.assertEqual(got, expected)
        by = {r["number"]: r for r in got}
        self.assertEqual(by[5]["review_outcome"]["open"], 1)
        self.assertEqual([by[n]["fresh"]["state"] for n in (50, 7, 8, 9)], ["stale", "stale", "stale", "never"])
        self.assertEqual((by[500]["review"]["state"], by[9]["review"]["state"]), ("done", "none"))
        self.assertTrue(by[6]["review_outcome"]["unavailable"])
        self.assertTrue(by[50]["waiting_findings"] and by[8]["waiting_findings"])

    def test_rows_and_verdicts_are_the_same_when_a_sync_rewrites_a_findings_store(self):
        def run():
            check = {"verdict": "upheld", "sha": "e" * 40, "proof": "line 3"}
            store("o/a", 5, "opus", findings=[{"id": "F1", "status": "open", "severity": "high", "path": "b.py", "title": "Checked earlier", "explained": {"check": check}}])
            ready.state_path().unlink(missing_ok=True)
            before = pr.overlay_local(self.rows)
            with mock.patch.dict(pr.ENRICHED, {"rows": before}), mock.patch.dict(ready.LATEST_SYNC), mock.patch.object(pr, "enrich_snapshot", lambda *a, **k: (None, False)),                     mock.patch.object(pr, "gh", side_effect=AssertionError("asked GitHub")), mock.patch("time.time", return_value=2_000_000):
                results = ready.sync(self.rows, cached=True)
            after = pr.overlay_local(self.rows)
            self.assertEqual(after, [pr.with_freshness(dict(r, **pr.review_fields(r)), cached=True) for r in self.rows])
            self.assertNotIn("check", fd.load("o/a", 5, "opus")["findings"][0]["explained"])
            self.assertEqual((before[0]["review_outcome"]["open"], after[0]["review_outcome"]["open"]), (1, 2))
            return [result for _, result in results], [row for row, _ in results], after

        listed = run()
        with mock.patch.object(repos, "one_pass", lambda names: contextlib.nullcontext()):
            unlisted = run()
        self.assertEqual(listed, unlisted)

    def test_each_folder_is_listed_once_however_many_pull_requests_there_are(self):
        for rows in (self.rows[:1], self.rows, self.rows * 3):
            _, seen = listings(lambda: pr.overlay_local(rows), pr.DATA)
            self.assertEqual([f for f in seen if f.endswith("/o__a")], ["reviews/o__a", "findings/o__a"])

    def test_nothing_that_decides_or_writes_runs_inside_a_pass(self):
        refuse = mock.Mock(side_effect=AssertionError("ran while the folders were listed for a pass"))
        with mock.patch.object(ready, "evaluate", refuse), mock.patch.object(ready, "_current_change", refuse), \
                mock.patch.object(fd, "save", refuse), mock.patch.object(pr, "enrich_now", refuse):
            pr.overlay_local(self.rows)
        refuse.assert_not_called()

    def test_a_write_during_a_pass_is_seen_by_the_next_lookup(self):
        self.age()
        with repos.one_pass(["o/a"]):
            self.assertEqual(ready.tracked("o/a", 9), [])
            self.assertEqual(pr.stored_files("o/a", 9, head(9)), {})
            store("o/a", 9, "sonnet")
            self.review(9, "sonnet", {"state": "done", "finished": 1})
            self.assertEqual([m for m, _ in ready.tracked("o/a", 9)], ["sonnet"])
            self.assertEqual(list(pr.stored_files("o/a", 9, head(9))), ["sonnet"])

    def test_a_review_that_turns_done_after_the_listing_shows_its_findings(self):
        self.review(9, "sonnet", {"state": "failed", "finished": 1})
        self.age()
        real = pr.entries

        def entries(*args):
            store("o/a", 9, "sonnet")
            self.review(9, "sonnet", {"state": "done", "finished": 2, "findings_listed": True})
            return real(*args)

        with mock.patch.object(pr, "entries", entries):
            got = pr.overlay_local([self.row(9)])
        self.assertEqual((got[0]["review"]["state"], got[0]["review_outcome"]["open"]), ("done", 1))
        self.assertEqual(got, [pr.with_freshness(dict(self.row(9), **pr.review_fields(self.row(9))), cached=True)])

    def test_another_thread_reads_the_folders_itself_during_a_pass(self):
        found = []
        self.age()
        with repos.one_pass(["o/a"]):
            store("o/a", 9, "sonnet")
            os.utime(pr.DATA / "findings" / "o__a", (1000, 1000))
            self.assertEqual(ready.tracked("o/a", 9), [], "this thread still has its listing")
            other = threading.Thread(target=lambda: found.append((repos.listed(pr.DATA / "findings" / "o__a", "9-*"), [m for m, _ in ready.tracked("o/a", 9)])))
            other.start()
            other.join(10)
        self.assertEqual(found, [(None, ["sonnet"])])
        self.assertEqual([m for m, _ in ready.tracked("o/a", 9)], ["sonnet"])

    def test_a_failed_pass_leaves_no_listing_behind(self):
        with mock.patch.object(pr, "review_fields", side_effect=ValueError("boom")), self.assertRaises(ValueError):
            pr.overlay_local(self.rows)
        self.assertIsNone(repos.listed(pr.DATA / "findings" / "o__a", "5-*"))

    def test_the_listing_matches_what_a_glob_matches(self):
        folder = pr.DATA / "findings" / "o__a"
        for name in ("5-sonnet.json.case-conflict", "5-OPUS.JSON", "5-sonnet.json.damaged", "55-sonnet.json", "5.json", "x-5-sonnet.json"):
            (folder / name).write_text("{}", encoding="utf-8")
        patterns = ("5-*.json", "5-*.json*", "5-sonnet.json.case-conflict*", "5-*.case-conflict*", "50-*.json", f"5-{head(5)[:12]}-*.json", "999-*.json")
        with repos.one_pass(["o/a"]):
            inside = [list(repos.glob(folder, p)) for p in patterns]
            missing = list(repos.glob(pr.DATA / "findings" / "o__none", "5-*.json"))
        self.assertEqual(inside, [list(folder.glob(p)) for p in patterns])
        self.assertEqual(missing, [])

    def test_an_inner_pass_leaves_the_outer_one_in_place(self):
        folder = pr.DATA / "findings" / "o__a"
        with repos.one_pass(["o/a"]):
            with repos.one_pass(["o/a"]):
                pass
            self.assertEqual(sorted(repos.listed(folder, "5-*.json") or []), ["5-opus.json", "5-sonnet.json"])
        self.assertIsNone(repos.listed(folder, "5-*.json"))


class PageCache(Base):
    def setUp(self):
        super().setUp()
        for patcher in (mock.patch.object(pr, "read_secret", lambda name: "sek" if name == "proxy-secret" else ""), mock.patch.object(pr, "REPOS", ["o/a"]),
                        mock.patch.object(pr, "page_prs", lambda **kw: []), mock.patch.object(pr, "page_enrich", lambda prs, **kw: [])):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), pr.Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def get(self, path, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1], timeout=10)
        self.addCleanup(conn.close)
        conn.request("GET", path, headers=dict({"X-Review-Proxy": "sek", "X-Auth-Request-Preferred-Username": "nomad"}, **(headers or {})))
        resp = conn.getresponse()
        return resp.status, resp.headers, resp.read()

    def test_the_page_is_answered_304_when_the_browser_already_has_it(self):
        for path in ("/review", "/review/", "/review?x=1"):
            code, first, body = self.get(path)
            tag = first["ETag"]
            self.assertEqual((code, body, first["Cache-Control"]), (200, pr.PAGE.encode(), "private, no-cache, no-transform"))
            for sent in (tag, f"W/{tag}", f'{tag[:-1]}-gzip"', f'"other", {tag}'):
                code, headers, body = self.get(path, {"If-None-Match": sent})
                self.assertEqual((code, body, headers["ETag"], headers["Cache-Control"], headers["Content-Length"]), (304, b"", tag, "private, no-cache, no-transform", None), sent)
                for name in ("Content-Security-Policy", "X-Content-Type-Options"):
                    self.assertEqual(headers[name], first[name])
            for sent in ('"other"', "*", ""):
                self.assertEqual(self.get(path, {"If-None-Match": sent})[::2], (200, pr.PAGE.encode()), sent)

    def test_the_sign_in_checks_come_before_a_304(self):
        tag = self.get("/review")[1]["ETag"]
        self.assertTrue(tag)
        for refused in ({"X-Review-Proxy": "bad"}, {"X-Auth-Request-Preferred-Username": "eve"}):
            code, headers, _ = self.get("/review", dict({"If-None-Match": tag}, **refused))
            self.assertEqual((code, headers["Cache-Control"], headers["ETag"]), (403, "no-store", None))

    def test_every_other_answer_stays_uncached(self):
        tag = self.get("/review")[1]["ETag"]
        for path, code in (("/review/api/settings", 200), ("/review/api/state", 200), ("/review/nothing", 404)):
            got, headers, _ = self.get(path, {"If-None-Match": tag or "x"})
            self.assertEqual((got, headers["Cache-Control"], headers["ETag"]), (code, "no-store", None), path)


class EtagOrder(Base):
    def test_an_answer_read_for_free_is_the_last_to_be_dropped(self):
        pr.ETAGS.clear()
        self.addCleanup(pr.ETAGS.clear)

        class Answer:
            headers = {"ETag": '"v"'}

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self, size):
                return b"{}"

        def urlopen(req, timeout=0):
            if req.get_header("If-none-match"):
                raise urllib.error.HTTPError(req.full_url, 304, "Not Modified", {}, None)
            return Answer()

        with mock.patch.object(pr, "read_secret", lambda name: "tok" if name == "github-token" else ""), mock.patch.object(pr.urllib.request, "urlopen", urlopen),                 mock.patch.object(pr, "ETAG_MAX_ENTRIES", 3):
            for path in ("/a", "/b", "/c", "/a", "/d"):
                pr.gh(path)
        self.assertEqual([key[1] for key in pr.ETAGS], ["/c", "/a", "/d"])


class FreshList(Base):
    HEAD = {"repo": "o/a", "number": 1, "sha": "a" * 40, "author": "dev", "draft": False, "title": "t", "url": "u", "branch": "b", "base": "main",
            "updated": "2999-01-01T00:00:00Z", "labels": []}

    def setUp(self):
        super().setUp()
        patcher = mock.patch.dict(pr.PRS, {"at": time.time(), "data": [self.HEAD], "errors": {}})
        patcher.start()
        self.addCleanup(patcher.stop)

    def while_another_listing_runs(self, call, publishes=None):
        """(what `call` had answered while the listing lock was held, what it answered in the end); the lock holder publishes `publishes`."""
        got = []
        worker = threading.Thread(target=lambda: got.append(call()), daemon=True)
        with mock.patch.object(pr, "list_repo", lambda repo, now: []), mock.patch.object(pr, "REPOS", ["o/a"]):
            with pr.PRS_LOCK:
                worker.start()
                worker.join(0.5)
                early = list(got)
                if publishes is not None:
                    with pr.PRS_CONFIG_LOCK:
                        pr.PRS.update(at=time.time(), data=publishes)
            worker.join(10)
        return early, got

    def test_the_display_reading_is_answered_while_another_listing_runs(self):
        self.assertEqual(self.while_another_listing_runs(pr.cached_prs)[0], [[self.HEAD]])

    def test_the_learning_page_does_not_wait_for_a_running_listing(self):
        self.assertEqual(self.while_another_listing_runs(lambda: learning.get_route("")[0])[0], [200])

    def test_a_default_reading_waits_and_gets_what_that_listing_read(self):
        self.assertEqual(self.while_another_listing_runs(pr.open_prs, []), ([], [[]]))

    def test_a_forced_reading_still_waits_and_reads_again(self):
        self.assertEqual(self.while_another_listing_runs(lambda: pr.open_prs(force=True)), ([], [[]]))

    def test_an_old_list_still_waits(self):
        pr.PRS["at"] = time.time() - 3600
        self.assertEqual(self.while_another_listing_runs(pr.cached_prs)[0], [])

    def test_a_settle_timer_does_not_queue_the_head_a_running_listing_replaces(self):
        commands.install(pr)
        pr.update_settings({"auto_review": True})
        pr.activity.HEADS[("o/a", self.HEAD["sha"])] = {"pushed": "2000-01-01T00:00:00Z", "pushed_by": "u"}
        queued = []

        def fire():
            commands._on_settle_timer("o/a", 1, self.HEAD["sha"])

        with mock.patch.object(pr, "configured", lambda: {"github": True, "claude": True}), \
                mock.patch.object(pr, "queue_pr", lambda repo, number, *a, **k: queued.append(number) or (None, True)):
            fire()
            self.assertEqual(queued, [1])
            queued.clear()
            self.while_another_listing_runs(fire, [dict(self.HEAD, sha="b" * 40)])
        self.assertEqual(queued, [])

    def test_a_same_issue_search_waits_for_a_listing_that_closes_the_pull_request(self):
        for model in ("sonnet", "opus"):
            store("o/a", 1, model)

        def search():
            return [c["model"] for c in fd.same_issue("o/a", 1, "sonnet", "F1")]

        self.assertEqual(search(), ["opus"])
        self.assertEqual(self.while_another_listing_runs(search, []), ([], [[]]))


class CausesMemory(Base):
    def test_only_the_counted_fields_are_kept_while_the_totals_are_summed(self):
        now = time.time()
        steps = [{"name": "Review by Sonnet 5.5", "who": "sonnet", "tokens": 10}, {"name": "Posting comments", "who": None, "tokens": 5}]
        for number in range(200):
            pr.save_review("o/a", number, "a" * 40, "sonnet", {"state": "done", "model": "sonnet", "started": now - number, "findings_md": "x" * 100_000,
                                                               "progress": {"steps": steps}})
        tracemalloc.start()
        try:
            body = usage.causes_route("days=7")[1]
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        self.assertEqual((body["reviews"], body["claude_tokens"], body["by_cause"], body["by_model"], body["by_kind"]),
                         (200, 2000, {"review": 2000}, {"sonnet": 2000}, {"first review": 2000}))
        self.assertLess(peak, 4_000_000)


class CachedEnrich(Base):
    ROW = {"repo": "o/a", "number": 5, "sha": "a" * 40, "title": "t", "author": "dev", "url": "u", "draft": False, "updated": "x"}

    def setUp(self):
        super().setUp()
        saved = dict(pr.ENRICHED)
        self.addCleanup(lambda: pr.ENRICHED.update(saved))
        self.overlays, self.started, real = [], [], pr.overlay_local
        thread = type("Thread", (), {"__init__": lambda t, target, **kw: setattr(t, "name", kw.get("name")), "start": lambda t: self.started.append(t.name)})
        for p in (mock.patch.object(pr, "overlay_local", lambda rows: self.overlays.append(len(rows)) or real(rows)),
                  mock.patch.object(pr, "ENRICH_SECONDS", 15),
                  mock.patch.object(pr.threading, "Thread", thread)):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(lambda: pr.ENRICH_REFRESHING.locked() and pr.ENRICH_REFRESHING.release())

    def cache(self, rows, age=0):
        pr.ENRICHED.update(key=pr.enrich_key(rows), rows=[dict(r, checks="success") for r in rows], at=time.time() - age)

    def test_the_local_fields_are_built_once(self):
        self.cache([self.ROW])
        rows = pr.ready._cached_enrich([dict(self.ROW, listed_at=7)])
        self.assertEqual(self.overlays, [1])
        self.assertEqual((rows[0]["checks"], rows[0]["listed_at"], rows[0]["fresh"]["state"]), ("success", 7, "never"))
        self.assertEqual(self.started, [])

    def test_a_stale_cache_starts_one_refresh(self):
        self.cache([self.ROW], age=pr.ENRICH_SECONDS + 1)
        pr.ready._cached_enrich([self.ROW])
        pr.ready._cached_enrich([self.ROW])
        self.assertEqual((self.started, self.overlays), (["enrich-refresh"], [1, 1]))

    def test_a_new_head_does_not_inherit_the_old_fields(self):
        self.cache([self.ROW])
        rows = pr.ready._cached_enrich([dict(self.ROW, sha="b" * 40)])
        self.assertNotIn("checks", rows[0])
        self.assertEqual((rows[0]["sha"], self.started), ("b" * 40, ["enrich-refresh"]))


if __name__ == "__main__":
    unittest.main()
