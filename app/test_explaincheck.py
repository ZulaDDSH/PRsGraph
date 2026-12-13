import json
import shutil
import tempfile
from pathlib import Path
from unittest import mock

from test_pr_review import Base  # sets REPOS before pr_review is imported
import blocking as bl
import explaincheck as ec
import findings as fd
import pr_review as pr
import ready as rd
from test_learning import finding, tracked

HEAD = "c" * 40
REPLY = {"by": "kim", "reason": "DISPROVED — the loop exits on line 2", "url": "https://github.com/o/a/pull/5#issuecomment-1", "at": 1}


def answer(verdict, reason="the loop exits on line 2", proof="a.py:2"):
    return json.dumps({"verdicts": [{"n": 1, "verdict": verdict, "reason": reason, "proof": proof}]})


class ExplanationCheck(Base):
    def setUp(self):
        super().setUp()
        self.work = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.work, True)
        Path(self.work, "a.py").write_text("while True:\n    break\n", encoding="utf-8")
        self.posted, self.answers = [], []
        store = tracked("o/a", 5, [finding("Loop never exits", severity="high")])
        store["findings"][0]["explained"] = dict(REPLY)
        fd.save("o/a", 5, "sonnet", store)
        copy = lambda *a, **k: shutil.copytree(self.work, tempfile.mkdtemp() + "/w")
        for name, value in (("REPOS", ["o/a"]), ("checkout", copy), ("run_claude", lambda *a, **k: self.answers.pop(0)),
                            ("gh_write", lambda method, path, payload: self.posted.append((path, payload["body"])) or b"{}"),
                            ("configured", lambda: {"github": True, "claude": True})):
            p = mock.patch.object(pr, name, value)
            p.start()
            self.addCleanup(p.stop)
        for target, name in ((ec.board, "refresh"), (rd, "refresh")):
            p = mock.patch.object(target, name, lambda *a, **k: None)
            p.start()
            self.addCleanup(p.stop)

    def f1(self):
        return fd.load("o/a", 5, "sonnet")["findings"][0]

    def test_an_unchecked_explanation_still_counts_and_blocks(self):
        self.assertTrue(fd.checking(self.f1()))
        self.assertTrue(rd.counts(self.f1(), "none"))
        self.assertTrue(bl.blocks(self.f1(), "medium"))

    def test_an_upheld_explanation_stops_the_finding_counting_without_a_reply(self):
        self.answers = [answer("upheld")]
        self.assertEqual(ec.run("o/a", 5, HEAD), {"upheld": 1, "rejected": 0, "unsure": 0})
        f = self.f1()
        self.assertEqual((f["explained"]["check"]["verdict"], f["explained"]["check"]["sha"]), ("upheld", HEAD))
        self.assertFalse(rd.counts(f, "none"))
        self.assertFalse(bl.blocks(f, "medium"))
        self.assertEqual(self.posted, [])

    def test_an_upheld_explanation_expires_on_a_new_head(self):
        new = "d" * 40
        self.answers = [answer("upheld")]
        ec.run("o/a", 5, HEAD)
        reply = {"user": "kim", "url": REPLY["url"], "body": "A-F1: " + REPLY["reason"]}
        for sha in (HEAD, new):
            pr.save_review("o/a", 5, sha, "opus", {"state": "done", "model": "opus", "finished": 1, "truncated": False, "findings_listed": True})
        row = lambda sha: {"repo": "o/a", "number": 5, "sha": sha, "draft": False}
        judges = (("evaluate", lambda sha: rd.evaluate(row(sha), "none")["state"], "ready", "not_ready"),
                  ("sync", lambda sha: rd.sync([row(sha)], store=False)[0][1]["state"], "ready", "not_ready"),
                  ("merge block", lambda sha: bl.judge(row(sha), "medium")[0], "success", "failure"))
        for name, judge, before, after in judges:
            with self.subTest(name), mock.patch.object(bl, "comments", lambda *a: [reply]), mock.patch.object(pr, "enrich_now", lambda rows: rows),                     mock.patch.object(pr, "enrich", lambda rows: rows):
                store = fd.load("o/a", 5, "sonnet")
                store["findings"][0]["explained"].update(check={"verdict": "upheld", "sha": HEAD}, check_tries=2)
                fd.save("o/a", 5, "sonnet", store)
                self.assertEqual(judge(HEAD), before)
                self.assertEqual(judge(new), after)
                self.assertTrue(fd.checking(self.f1()))
                self.assertNotIn("check_tries", self.f1()["explained"])
                self.assertEqual(len(ec.pending("o/a", 5)), 1)
                self.assertNotIn("revoked", self.f1())

    def test_a_new_report_of_an_explained_finding_has_the_explanation_checked_again(self):
        for standing, severity in (({"check": {"verdict": "upheld", "sha": HEAD}}, "medium"), ({"accepted": HEAD}, "medium"), ({"accepted": HEAD}, "high")):
            with self.subTest(standing=standing, severity=severity):
                store = tracked("o/a", 5, [finding("Loop never exits", severity="medium")])
                store["findings"][0]["explained"] = dict(REPLY, **standing)
                self.assertFalse(rd.counts(store["findings"][0], "none"))
                again = {k: store["findings"][0].get(k) for k in ("path", "line", "title", "kind")}
                store, added = fd.apply(store, {"previous": [], "new": [dict(again, severity=severity)]}, HEAD, "low")
                (f,) = store["findings"]
                self.assertEqual((added, f["explained"]), ([], REPLY))
                self.assertTrue(rd.counts(f, "none"))
                self.assertEqual(bl.blocks(f, "high"), severity == "high")

    def test_an_upheld_verdict_proven_by_a_line_range_stands_on_its_first_line(self):
        self.answers = [answer("upheld", proof="a.py:1-2")]
        self.assertEqual(ec.run("o/a", 5, HEAD), {"upheld": 1, "rejected": 0, "unsure": 0})
        self.assertEqual(self.f1()["explained"]["check"]["proof"], "a.py:1")
        self.assertTrue(fd.settled(self.f1()))

    def test_an_upheld_verdict_without_a_real_proof_does_not_stand(self):
        Path(self.work, "a`@bob`.py").write_text("x = 1" + chr(10), encoding="utf-8")
        for proof in ("", "a.py", "a.py:99", "missing.py:1", "../a.py:1", "a`@bob`.py:1", "a.py:99-100", "a.py:1-", "a.py:-2"):
            with self.subTest(proof):
                store = fd.load("o/a", 5, "sonnet")
                store["findings"][0]["explained"] = dict(REPLY)
                fd.save("o/a", 5, "sonnet", store)
                self.answers = [answer("upheld", proof=proof)]
                self.assertEqual(ec.run("o/a", 5, HEAD), {"upheld": 0, "rejected": 0, "unsure": 0})
                f = self.f1()
                self.assertEqual((f["explained"].get("check"), f["explained"]["check_tries"]), (None, 1))
                self.assertTrue(rd.counts(f, "none"))

    def test_a_rejection_does_not_post_a_proof_path_that_leaves_its_code_span(self):
        Path(self.work, "a`@bob`.py").write_text("x = 1" + chr(10), encoding="utf-8")
        self.answers = [answer("rejected", proof="a`@bob`.py:1")]
        ec.run("o/a", 5, HEAD)
        self.assertNotIn("@bob", self.posted[0][1])

    def test_a_stored_upheld_check_without_a_proof_is_checked_again(self):
        for proof, kept in (("", False), ("a.py:2", True)):
            with self.subTest(proof):
                store = fd.load("o/a", 5, "sonnet")
                store["findings"][0]["explained"] = dict(REPLY, check={"verdict": "upheld", "sha": HEAD, "proof": proof})
                fd.save("o/a", 5, "sonnet", store)
                with mock.patch.object(bl, "comments", lambda *a: [{"user": "kim", "url": REPLY["url"], "body": "A-F1: " + REPLY["reason"]}]):
                    self.assertTrue(bl.reconcile("o/a", 5, head=HEAD))
                self.assertEqual(fd.settled(self.f1()), kept)

    def test_a_rejected_explanation_reopens_the_finding_and_says_why_on_the_pull_request(self):
        self.answers = [answer("rejected", "the break is unreachable", "a.py:1")]
        ec.run("o/a", 5, HEAD)
        f = self.f1()
        self.assertNotIn("explained", f)
        self.assertIn(REPLY["url"], f["revoked"])
        self.assertTrue(rd.counts(f, "none"))
        self.assertEqual(len(self.posted), 1)
        path, body = self.posted[0]
        self.assertEqual(path, "/repos/o/a/issues/5/comments")
        for text in ("A-F1", "kim", "still there", "the break is unreachable", "`a.py:1`", HEAD[:7]):
            self.assertIn(text, body)
        self.assertEqual(bl.reasons(body), [], "the bot's reply must never read as a new tagged reason")
        bl.apply_replies("o/a", 5, ["sonnet"], [{"user": "kim", "body": "A-F1: " + REPLY["reason"], "url": REPLY["url"]}])
        self.assertNotIn("explained", self.f1(), "the same reply cannot explain the finding again")

    def test_after_a_rejection_only_a_newer_reply_can_explain_it_again(self):
        self.answers = [answer("rejected")]
        ec.run("o/a", 5, HEAD, now=2_000_000_000)
        older = {"user": "kim", "body": "A-F1: DISPROVED — said twice", "url": "https://github.com/o/a/pull/5#issuecomment-0", "at": "2026-11-28T00:00:00Z"}
        bl.apply_replies("o/a", 5, ["sonnet"], [older])
        self.assertNotIn("explained", self.f1(), "an older reply must not explain it again after the check rejected it")
        newer = dict(older, url="https://github.com/o/a/pull/5#issuecomment-9", at="2033-06-01T00:00:00Z")
        bl.apply_replies("o/a", 5, ["sonnet"], [newer])
        self.assertEqual(self.f1()["explained"]["url"], newer["url"])

    def test_the_prompt_lists_the_files_the_pull_request_changes(self):
        seen = []
        files = [{"filename": "a.py"}, {"filename": "docs/x.md"}]
        with mock.patch.object(pr, "gh_pages", lambda path: files if path.endswith("/pulls/5/files") else []), \
                mock.patch.object(pr, "run_claude", lambda prompt, *a, **k: seen.append(prompt) or answer("upheld")):
            ec.run("o/a", 5, HEAD)
        self.assertIn("Files this pull request changes (2): a.py, docs/x.md", seen[0])

    def test_cannot_tell_reopens_it_and_asks_for_more_evidence(self):
        self.answers = [answer("cannot_tell", "the loop body is generated", "")]
        ec.run("o/a", 5, HEAD)
        self.assertNotIn("explained", self.f1())
        self.assertIn("could not confirm", self.posted[0][1])

    def test_a_failed_check_leaves_it_waiting_and_gives_up_after_a_few_tries(self):
        self.answers = ["not json"] * ec.TRIES
        for _ in range(ec.TRIES):
            self.assertEqual(ec.run("o/a", 5, HEAD), {"upheld": 0, "rejected": 0, "unsure": 0})
        f = self.f1()
        self.assertNotIn("explained", f)
        self.assertIn(REPLY["url"], f["revoked"])
        self.assertFalse(fd.checking(f))
        self.assertIn("could not complete after repeated tries", f["history"][-1]["note"])
        self.assertTrue(rd.counts(f, "none"))
        self.assertEqual(ec.pending("o/a", 5), [])
        ((path, body),) = self.posted
        self.assertEqual(path, "/repos/o/a/issues/5/comments")
        for text in (ec.MARKER, "A-F1", "no usable answer", HEAD[:7], "new comment"):
            self.assertIn(text, body)
        self.assertEqual(bl.reasons(body), [], "the bot's reply must never read as a new tagged reason")
        newer = {"user": "kim", "body": "A-F1: DISPROVED — new evidence", "url": "https://github.com/o/a/pull/5#issuecomment-2"}
        self.assertEqual(bl.apply_replies("o/a", 5, ["sonnet"], [newer]), 1)
        self.assertEqual(self.f1()["explained"]["url"], newer["url"])

    def test_without_claude_configured_checks_do_not_run_or_burn_tries(self):
        rows = [{"repo": "o/a", "number": 5, "sha": HEAD}]
        with mock.patch.object(pr, "configured", lambda: {"github": True, "claude": False}):
            self.assertEqual(ec.run("o/a", 5, HEAD), {"upheld": 0, "rejected": 0, "unsure": 0})
            self.assertFalse(ec.soon("o/a", 5, HEAD))
            self.assertEqual(ec.cycle(rows), 0)
        self.assertNotIn("check_tries", self.f1()["explained"])
        self.assertEqual(len(ec.pending("o/a", 5)), 1)

    def test_a_usage_limit_does_not_use_up_the_tries(self):
        def limited(*a, **k):
            exc = RuntimeError("usage limit")
            exc.rate_limited = True
            raise exc
        with mock.patch.object(pr, "run_claude", limited):
            for _ in range(ec.TRIES + 1):
                ec.run("o/a", 5, HEAD)
        self.assertNotIn("check", self.f1()["explained"])
        self.assertNotIn("check_tries", self.f1()["explained"])

    def test_an_explanation_that_changed_during_the_check_is_left_alone(self):
        def swap(*a, **k):
            store = fd.load("o/a", 5, "sonnet")
            store["findings"][0]["explained"] = dict(REPLY, url="https://github.com/o/a/pull/5#issuecomment-2")
            fd.save("o/a", 5, "sonnet", store)
            return answer("rejected")
        with mock.patch.object(pr, "run_claude", swap):
            ec.run("o/a", 5, HEAD)
        self.assertNotIn("check", self.f1()["explained"])
        self.assertEqual(self.posted, [])

    def test_a_cycle_starts_only_a_few_checks_so_reviews_keep_their_slots(self):
        for n in (6, 7):
            store = tracked("o/a", n, [finding("Loop never exits")])
            store["findings"][0]["explained"] = dict(REPLY)
            fd.save("o/a", n, "sonnet", store)
        rows = [{"repo": "o/a", "number": n, "sha": HEAD} for n in (5, 6, 7)]
        with mock.patch.object(ec, "soon", lambda *a: True):
            self.assertEqual(ec.cycle(rows), ec.PER_CYCLE)

    def test_an_accepted_explanation_needs_no_check(self):
        store = fd.load("o/a", 5, "sonnet")
        store["findings"][0]["explained"]["accepted"] = HEAD
        fd.save("o/a", 5, "sonnet", store)
        self.assertEqual(ec.pending("o/a", 5), [])
        self.assertFalse(rd.counts(self.f1(), "none"))

    def test_a_light_check_goes_to_sonnet_and_a_weighty_one_to_opus(self):
        low = {"severity": "low", "kind": "docs"}
        self.assertEqual(ec.director([("sonnet", low)], ["a.py"]), ec.LIGHT)
        for heavy in ({"severity": "high", "kind": "docs"}, {"severity": "low", "kind": "security"}, {"severity": "medium", "kind": "correctness"}):
            self.assertEqual(ec.director([("sonnet", low), ("sonnet", heavy)], ["a.py"]), ec.HEAVY, heavy)
        self.assertEqual(ec.director([("sonnet", low)] * (ec.HEAVY_ITEMS + 1), ["a.py"]), ec.HEAVY)
        self.assertEqual(ec.director([("sonnet", low)], ["f%d" % i for i in range(ec.HEAVY_FILES + 1)]), ec.HEAVY)

    def test_the_run_uses_the_directors_model_and_records_it(self):
        used = []
        with mock.patch.object(pr, "run_claude", lambda prompt, system, model, *a, **k: used.append(model) or answer("upheld")), \
                mock.patch.object(ec, "director", lambda items, files: "haiku"):
            ec.run("o/a", 5, HEAD)
        self.assertEqual(used, ["haiku"])
        self.assertEqual(self.f1()["explained"]["check"]["by"], "haiku", "the checker, not the reviewer whose finding it is")
