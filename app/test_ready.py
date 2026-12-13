import json
import shutil
import tempfile
import threading
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from test_pr_review import Base  # sets REPOS before pr_review is imported
import pr_review as pr
import findings as fd
import gate
import ready as rd
from test_findings import block, empty
from test_learning import ORIGINAL, REPEAT, finding, raised, tracked

A, B = "a" * 40, "b" * 40


def done(number=5, sha=A, model="sonnet", **extra):
    pr.save_review("o/a", number, sha, model, dict({"state": "done", "model": model, "finished": 1000, "truncated": False, "findings_listed": True}, **extra))


def row(number=5, sha=A, draft=False):
    return {"repo": "o/a", "number": number, "sha": sha, "draft": draft, "title": f"PR {number}", "url": f"https://github.com/o/a/pull/{number}",
            "author": "dev", "updated": "2026-11-25T00:00:00Z"}


class FakeGitHub:
    def __init__(self, fail=None):
        self.posted, self.fail = [], fail

    def gh_write(self, method, path, payload):
        if self.fail:
            raise self.fail
        self.posted.append((method, path, payload["context"], payload["state"], payload["description"]))
        return b"{}"


class ReadyBase(Base):
    def setUp(self):
        super().setUp()
        pr.update_settings({"comment_style": "separate"})
        for p in (mock.patch.object(pr, "REPOS", ["o/a"]), mock.patch.object(pr, "configured", lambda: {"github": True, "claude": True, "opencode": False}),
                  mock.patch.object(pr, "enrich", lambda rows: rows), mock.patch.object(fd, "settled", lambda f: isinstance(f.get("explained"), dict))):
            p.start()
            self.addCleanup(p.stop)
        self.rows = [row()]

    def cycle(self, fake=None):
        fake = fake or FakeGitHub()
        with mock.patch.object(pr, "open_prs", lambda force=False: self.rows), mock.patch.object(pr, "gh_write", fake.gh_write):
            rd.cycle()
        return fake.posted

    def state(self, r=None, allows="none"):
        return rd.evaluate(r or row(), allows)


class JudgedOnDashboardRows(ReadyBase):
    def test_the_cycle_and_a_refresh_judge_the_rows_with_conflicts_and_ci_filled_in(self):
        done()
        enriched = lambda rows: [dict(r, conflicts=True, checks="success") for r in rows]
        with mock.patch.object(pr, "enrich", enriched):
            posted = self.cycle()
            self.assertEqual(posted[-1][3], "pending")
            self.assertIn("merge conflicts", posted[-1][4])
            with mock.patch.object(pr, "PRS", {"data": [row()], "at": 1}), mock.patch.object(pr, "gh_write", FakeGitHub().gh_write):
                rd.refresh("o/a", 5)
            with mock.patch.object(pr, "open_prs", lambda force=False: [row()]):
                code, out = rd.route("")
        self.assertEqual((code, out["ready"]), (200, []))
        self.assertIn("merge conflicts", out["others"][0]["why"])
        self.assertNotIn("o/a#5", rd.load_state()["marks"])


class Listed(unittest.TestCase):
    def test_a_readable_block_with_no_findings_counts_as_listed(self):
        self.assertTrue(fd.listed("Looks good.\n" + block()))
        self.assertTrue(fd.listed("1. Null deref\n" + block(new=[{"path": "a.py", "line": 3, "severity": "high", "title": "Null deref"}])))

    def test_a_missing_or_damaged_block_is_not_listed(self):
        self.assertFalse(fd.listed("Looks good, no findings."))
        self.assertFalse(fd.listed("```" + fd.TAG + "\n{not json\n```\n"))
        self.assertFalse(fd.listed("```" + fd.TAG + "\n[]\n```\n"))
        for value in ({}, {"new": None}, {"new": False}):
            self.assertFalse(fd.listed("```" + fd.TAG + "\n" + json.dumps(value) + "\n```\n"))
        self.assertFalse(fd.listed("```" + fd.TAG + "\n" + json.dumps({"new": "none"}) + "\n```\n"))
        self.assertFalse(fd.listed(block() + "```" + fd.TAG + "\n{oops\n```\n"))

    def test_a_finding_the_server_cannot_read_is_not_listed(self):
        # A path the server refuses would drop the finding, so "no stored findings" would not mean "nothing found".
        self.assertFalse(fd.listed(block(new=[{"path": "/etc/passwd", "line": 1, "severity": "high", "title": "Bad"}])))
        self.assertFalse(fd.listed(block(new=[{"path": "a.py", "line": 1, "severity": "high", "title": ""}])))


class Evaluate(ReadyBase):
    def test_a_clean_review_of_the_latest_commit_is_ready(self):
        done()
        out = self.state()
        self.assertEqual((out["state"], out["reviewers"], out["reviewed_at"], out["left_open"]), ("ready", ["sonnet"], 1000, 0))

    def test_a_superseded_review_does_not_make_its_commit_reviewed(self):
        done(superseded=True)
        state = self.state()
        self.assertEqual((state["state"], state["why"]), ("not_ready", "the latest commit has not been reviewed yet"))
        fields = pr.review_fields(row())
        self.assertEqual((fields["review"], fields["review_outcome"]), ({"state": "none"}, None))
        done(sha=B, finished=900)
        self.assertEqual(pr.review_fields(row())["review"], {"state": "stale"})
        done(model="opus", finished=500)
        self.assertEqual((self.state()["state"], self.state()["reviewers"]), ("ready", ["opus"]))
        self.assertEqual(pr.review_fields(row())["review"]["model"], "opus")

    def test_drafts_unreviewed_and_running_are_not(self):
        self.assertEqual(self.state(row(draft=True))["why"], "it is a draft")
        self.assertEqual(self.state()["why"], "the latest commit has not been reviewed yet")
        done(sha=B)  # a review of an older commit does not count for the head
        self.assertEqual(self.state()["state"], "not_ready")
        pr.RUNNING[("o/a", 5, A, "opus")] = {"state": "queued", "effort": "medium"}
        self.assertEqual(self.state()["state"], "waiting")

    def test_incomplete_ci_is_never_ready_even_after_a_clean_review(self):
        done()
        self.assertEqual(self.state(dict(row(), checks="unknown"))["state"], "not_ready")
        self.assertIn("merge commit of the base", self.state(dict(row(), checks="unknown"))["why"])
        self.assertEqual(self.state(dict(row(), checks="success"))["state"], "ready")

    def test_conflicts_failing_ci_or_no_ci_are_never_ready(self):
        done()
        for extra, why in (({"conflicts": True}, "merge conflicts"), ({"checks": "failure"}, "CI is failing"), ({"checks": "none"}, "no CI has reported")):
            with self.subTest(extra=extra):
                state = self.state(dict(row(), **dict({"checks": "success"}, **extra)))
                self.assertEqual(state["state"], "not_ready")
                self.assertIn(why, state["why"])

    def test_a_resolved_finding_waiting_for_the_fix_check_is_not_called_open(self):
        done()
        tracked("o/a", 5, [finding("Missing guard", severity="medium")])
        store = fd.load("o/a", 5, "sonnet")
        store["findings"][0]["status"] = "resolved"
        fd.save("o/a", 5, "sonnet", store)
        with mock.patch.object(pr, "load_settings", lambda: dict(pr.DEFAULTS, comment_style="board")):
            why = self.state()["why"]
        self.assertIn("1 finding not yet confirmed fixed (A-F1)", why)
        self.assertNotIn("open", why)

    def test_a_failed_review_alone_is_not_ready_but_does_not_spoil_a_clean_one(self):
        pr.save_review("o/a", 5, A, "opus", {"state": "failed", "error": "rate limited", "finished": 1})
        self.assertEqual(self.state()["state"], "not_ready")
        done()
        self.assertEqual(self.state()["state"], "ready")

    def test_a_later_complete_review_of_the_commit_replaces_an_incomplete_one(self):
        done(model="opus", findings_listed=False, finished=1000)
        done(model="sonnet", finished=2000)
        self.assertEqual(self.state()["state"], "ready")
        self.assertIs(pr.review_fields(row())["review_outcome"]["complete"], True)
        done(model="opus", truncated=True, finished=3000)
        self.assertIn("could only review part of the diff", self.state()["why"], "a newer incomplete review still counts")
        self.assertIs(pr.review_fields(row())["review_outcome"]["complete"], False)

    def test_a_partial_or_unlisted_review_is_not_ready(self):
        done(truncated=True)
        self.assertIn("could only review part of the diff", self.state()["why"])
        done(findings_listed=False)
        self.assertIn("did not list its findings", self.state()["why"])
        done(findings_listed=None)  # reviews saved before this change
        self.assertEqual(self.state()["state"], "not_ready")
        done(model="opus")
        done(model="sonnet", findings_listed=False)
        self.assertEqual(self.state()["state"], "not_ready", "every review of the head must have listed its findings")

    def test_any_open_finding_from_any_reviewer_stops_it(self):
        done()
        tracked("o/a", 5, [finding("Null deref in load", severity="high")], model="opus", sha=B)  # raised on an older commit, by another reviewer
        out = self.state()
        self.assertEqual((out["state"], out["why"]), ("not_ready", "1 open finding (B-F1)"))
        store = fd.load("o/a", 5, "opus")
        store["findings"][0]["status"] = "partial"
        fd.save("o/a", 5, "opus", store)
        self.assertEqual(self.state()["state"], "not_ready")
        for status in ("resolved", "dismissed"):
            store["findings"][0]["status"] = status
            fd.save("o/a", 5, "opus", store)
            self.assertEqual(self.state()["state"], "ready", status)

    def test_another_reviewers_copy_of_a_fixed_finding_stops_it_only_when_raised_after_the_fix(self):
        done()
        store = raised("sonnet", ORIGINAL, 1, status="resolved")
        store["findings"][0]["history"].append({"status": "resolved", "at": 5})
        fd.save("o/a", 5, "sonnet", store)
        raised("opus", REPEAT, 2)
        self.assertEqual((self.state()["state"], rd.tracked("o/a", 5)), ("ready", []))
        raised("opus", REPEAT, 7)
        out = self.state()
        self.assertEqual((out["state"], out["why"]), ("not_ready", "1 open finding (B-F1)"))

    def test_a_copy_reported_open_after_the_fix_stops_it(self):
        item = {"path": "a.py", "line": 10, "severity": "medium", "title": "Missing null check in user lookup"}
        c = "c" * 40
        again, fixed, still = {"new": [item]}, {"previous": ["resolved"]}, {"previous": ["open"]}

        def review(model, sha, at, new=(), previous=(), began=None):
            said = {"previous": [{"id": "F1", "status": s, "note": ""} for s in previous], "new": list(new)}
            fd.save("o/a", 5, model, fd.apply(fd.load("o/a", 5, model), said, sha, "medium", now=at, began=began)[0])
            done(sha=sha, model=model, finished=at)

        def confirm(model, sha, at):
            (f,) = fd.load("o/a", 5, model)["findings"]
            pr.fixcheck.apply_confirmed("o/a", 5, sha, {0: (model, f)}, {0: {"verdict": "confirm", "reason": "checked"}}, "opus", at, sha)

        def first_pass(sha, at, verdicts):
            answers = [(m, fd.load("o/a", 5, m)["findings"][0], {"verdict": v, "reason": "checked", "proof": "a.py:10"}) for m, v in verdicts.items()]
            pr.fixcheck.record_first("o/a", 5, sha, answers, at, "kimi", sha)

        for name, style, steps, head, expected in (
                ("never reported again", "separate", (("sonnet", B, 3, fixed),), B, "ready"),
                ("still open on the commit of the fix", "separate", (("sonnet", B, 3, fixed), ("opus", B, 4, still)), B, "not_ready"),
                ("reported again on the commit of the fix", "separate", (("sonnet", B, 3, fixed), ("opus", B, 4, again)), B, "not_ready"),
                ("reintroduced after both fixed it", "separate", (("sonnet", B, 3, fixed), ("opus", B, 4, fixed), ("opus", c, 5, again)), c, "not_ready"),
                ("reintroduced after both fixes were confirmed", "board", (("sonnet", B, 3, None), ("opus", B, 4, None), ("opus", c, 5, again)), c, "not_ready"),
                ("still open after a confirmed fix", "board", (("sonnet", B, 3, None), ("opus", B, 4, still)), B, "not_ready"),
                ("same commit, the fix saved last", "separate", (("opus", B, 5, dict(still, began=4)), ("sonnet", B, 6, dict(fixed, began=3))), B, "not_ready"),
                ("same commit, raised as new, the fix saved last", "separate",
                 (("opus", B, 5, dict(again, began=4)), ("sonnet", B, 6, dict(fixed, began=3))), B, "not_ready"),
                ("same commit, the fix confirmed last", "board", (("opus", B, 4, still), ("sonnet", B, 5, fixed), ("sonnet", B, 6, None)), B, "not_ready"),
                ("older commit, still open, the fix saved last", "separate",
                 (("opus", c, 6, dict(still, began=5)), ("sonnet", B, 7, dict(fixed, began=4))), c, "not_ready"),
                ("older commit, raised as new, the fix saved last", "separate",
                 (("opus", c, 6, dict(again, began=5)), ("sonnet", B, 7, dict(fixed, began=4))), c, "not_ready"),
                ("fixed in a commit reviewed after the report", "separate", (("opus", B, 4, still), ("sonnet", c, 7, dict(fixed, began=5))), c, "ready"),
                ("one first pass, one copy fixed and one still open", "board",
                 (("first", B, 3, {"sonnet": "fixed", "opus": "still_open"}), ("sonnet", B, 4, None)), B, "not_ready")):
            with self.subTest(name):
                shutil.rmtree(pr.DATA / "findings", ignore_errors=True)
                shutil.rmtree(pr.DATA / "reviews", ignore_errors=True)
                pr.update_settings({"comment_style": style})
                review("sonnet", A, 1, new=[item])
                review("opus", A, 2, new=[item])
                for model, sha, at, said in steps:
                    if model == "first":
                        first_pass(sha, at, said)
                    elif said is None:
                        done(sha=sha, model=model, finished=at)
                        confirm(model, sha, at)
                    else:
                        review(model, sha, at, **said)
                out = self.state(row(sha=head))
                self.assertEqual(out["state"], expected, out.get("why"))
                if expected == "not_ready":
                    self.assertIn("B-F1", out["why"])

    def test_another_reviewers_repeat_of_a_dismissed_finding_does_not_stop_it(self):
        done()
        raised("sonnet", ORIGINAL, 1, status="dismissed")
        raised("opus", REPEAT, 2)
        self.assertEqual(self.state()["state"], "ready")

    def test_another_reviewers_repeat_of_an_open_finding_is_not_counted_twice(self):
        done()
        raised("sonnet", ORIGINAL, 1)
        raised("opus", REPEAT, 2)
        out = self.state()
        self.assertEqual((out["state"], out["why"]), ("not_ready", "1 open finding (A-F1)"))
        self.assertEqual([(m, f["id"]) for m, f in rd.tracked("o/a", 5)], [("sonnet", "F1")])

    def test_the_reviewer_that_raised_a_finding_first_still_counts_it(self):
        done()
        raised("opus", ORIGINAL, 1)
        raised("sonnet", REPEAT, 2)
        out = self.state()
        self.assertEqual((out["state"], out["why"]), ("not_ready", "1 open finding (B-F1)"))

    def test_a_finding_no_other_reviewer_raised_earlier_still_stops_it(self):
        done()
        raised("opus", REPEAT, 2)
        raised("sonnet", "Rename the helper", 1)
        self.assertEqual(self.state()["why"], "2 open findings (B-F1, A-F1)")

    def test_reintroduced_resolved_finding_blocks_readiness_on_new_commit(self):
        store, _ = fd.apply({"findings": [], "rounds": [], "next": 1}, {"previous": [], "new": [
            {"path": "a.py", "line": 10, "severity": "low", "kind": "style", "title": "Missing null check"}]}, A, "low", now=1)
        store, _ = fd.apply(store, {"previous": [{"id": "F1", "status": "resolved", "note": "Guarded."}], "new": []}, B, "low", now=2)
        store["findings"][0]["explained"] = {"reason": "Previously accepted explanation"}
        store, added = fd.apply(store, {"previous": [], "new": [
            {"path": "a.py", "line": 11, "severity": "high", "kind": "security", "title": "Missing null check"}]}, "c" * 40, "low", now=3)
        fd.save("o/a", 5, "sonnet", store)
        done(sha="c" * 40)
        self.assertEqual(added, ["F1"])
        self.assertEqual(store["findings"][0]["status"], "open")
        self.assertEqual((store["findings"][0]["severity"], store["findings"][0]["kind"]), ("high", "security"))
        self.assertNotIn("explained", store["findings"][0])
        self.assertEqual(self.state(row(sha="c" * 40), allows="low")["state"], "not_ready")

    def test_a_finding_the_team_explained_stops_it_only_for_security(self):
        done()
        store = tracked("o/a", 5, [finding("Long function", severity="medium")])
        store["findings"][0]["explained"] = {"by": "dev", "reason": "split in the next pull request"}
        fd.save("o/a", 5, "sonnet", store)
        self.assertEqual(self.state()["state"], "ready")
        store["findings"][0]["kind"] = "security"
        fd.save("o/a", 5, "sonnet", store)
        self.assertEqual(self.state()["state"], "not_ready")

    def test_findings_of_a_removed_reviewer_stop_it(self):
        done()
        tracked("o/a", 5, [finding("Null deref in load", severity="high")], model="oc_gone")
        out = self.state()
        self.assertEqual((out["state"], out["why"]), ("not_ready", "1 open finding (oc_gone-F1)"))

    def test_an_unreadable_findings_store_is_not_ready(self):
        done()
        tracked("o/a", 5, [finding("Null deref in load", severity="high")])
        fd.path_for("o/a", 5, "sonnet").write_text("{broken", encoding="utf-8")
        out = self.state()
        self.assertEqual((out["state"], out["why"]), ("not_ready", "stored findings cannot be read, see the server's error log"))

    def test_conflicting_case_variant_findings_are_not_ready(self):
        done()
        tracked("o/a", 5, [finding("First finding", severity="high")])
        path = fd.path_for("o/a", 5, "sonnet")
        path.with_name(path.name + ".case-conflict").write_text(path.read_text(encoding="utf-8").replace("First finding", "Second finding"), encoding="utf-8")
        self.assertEqual(self.state()["state"], "not_ready")
        self.assertIn("cannot be read", self.state()["why"])
        path.unlink()
        self.assertEqual(self.state()["state"], "not_ready")
        self.assertIn("cannot be read", self.state()["why"])

    def test_a_finding_written_in_capitals_counts_at_every_allowed_level(self):
        done()
        _, out = fd.extract(block(new=[{"path": "a.py", "line": 3, "severity": "HIGH", "kind": "Correctness", "title": "Wrong total"}]))
        store, _ = fd.apply(empty(), out, A, "low", now=1)
        fd.save("o/a", 5, "sonnet", store)
        for allows in ("none", "low", "medium"):
            self.assertEqual(self.state(allows=allows)["state"], "not_ready", allows)

    def test_allowed_severities(self):
        done()
        tracked("o/a", 5, [finding("Rename x", severity="low"), finding("Missing test", severity="medium")])
        self.assertEqual(self.state(allows="none")["why"], "1 open finding (A-F2)", "a low finding is advisory at every level")
        self.assertEqual(self.state(allows="low")["why"], "1 open finding (A-F2)")
        out = self.state(allows="medium")
        self.assertEqual((out["state"], out["left_open"]), ("ready", 2))
        store = fd.load("o/a", 5, "sonnet")
        store["findings"][0]["kind"] = "security"
        fd.save("o/a", 5, "sonnet", store)
        self.assertEqual(self.state(allows="medium")["why"], "1 open finding (A-F1)")

    def test_many_findings_are_summed_up(self):
        done()
        tracked("o/a", 5, [finding(f"Problem number {n}", line=n * 10, path=f"f{n}.py") for n in range(5)])
        self.assertEqual(self.state()["why"], "5 open findings (A-F1, A-F2, A-F3, ...)")


class Advisory(ReadyBase):
    def test_low_and_docs_findings_never_block_but_security_always_does(self):
        import blocking
        import outcomes
        base = {"status": "open", "history": []}
        cases = [(dict(base, severity="low", kind="correctness"), False), (dict(base, severity="medium", kind="docs"), False),
                 (dict(base, severity="high", kind="docs"), False), (dict(base, severity="low", kind="security"), True),
                 (dict(base, severity="medium", kind="correctness"), True)]
        for f, blocks in cases:
            with self.subTest(f):
                self.assertEqual([rd.counts(f, allows) for allows in ("none", "low")], [blocks, blocks])
                self.assertEqual(blocking.blocks(f, "medium"), blocks and f["severity"] != "low")
                self.assertEqual(outcomes.is_advisory(dict(f, outcome="ignored")), not blocks)

    def test_upheld_disproved_security_finding_does_not_block_but_plain_explanation_still_does(self):
        base = {"status": "open", "kind": "security", "severity": "medium", "history": []}
        disproved_upheld = dict(base, explained={"reason": "DISPROVED: file is not touched", "check": {"verdict": "upheld"}})
        disproved_unsettled = dict(base, explained={"reason": "DISPROVED: file is not touched"})
        explained_upheld = dict(base, explained={"reason": "Only internal callers use this", "check": {"verdict": "upheld"}})
        self.assertFalse(rd.counts(disproved_upheld, "none"))
        self.assertTrue(rd.counts(explained_upheld, "none"))
        real_settled = lambda f: isinstance(f.get("explained"), dict) and (bool(f["explained"].get("accepted")) or (f["explained"].get("check") or {}).get("verdict") == "upheld")
        with mock.patch.object(fd, "settled", real_settled):
            self.assertTrue(rd.counts(disproved_unsettled, "none"))


class Marking(ReadyBase):
    def test_a_ready_pull_request_gets_one_success_status(self):
        done()
        posted = self.cycle()
        self.assertEqual(posted, [("POST", f"/repos/o/a/statuses/{A}", rd.STATUS, "success", rd.READY_TEXT)])
        self.assertEqual(self.cycle(), [], "an unchanged status is not posted again")

    def test_the_status_says_how_many_open_findings_the_policy_allows(self):
        pr.update_settings({"ready_allows": "low"})
        done()
        tracked("o/a", 5, [finding("Rename x", severity="low")])
        posted = self.cycle()
        self.assertEqual(posted[0][3:], ("success", "Ready to merge under the configured policy: 1 open finding allowed or explained by the team"))
        self.assertNotIn("nothing wrong", posted[0][4])
        store = tracked("o/a", 5, [finding("Rename x", severity="low"), finding("Rename y", path="b.py", severity="low")])
        store["findings"][0]["explained"] = {"by": "dev", "reason": "later"}
        fd.save("o/a", 5, "sonnet", store)
        self.assertEqual(self.cycle()[0][4], "Ready to merge under the configured policy: 2 open findings allowed or explained by the team")
        pr.RUNNING[("o/a", 5, A, "opus")] = {"state": "running", "effort": "high"}
        self.assertEqual(self.cycle()[0][3:], ("pending", "A review of this commit is running"))
        self.assertEqual(rd.load_state()["marks"]["o/a#5"]["left_open"], 2, "a re-review in progress keeps the count it was marked with")
        pr.RUNNING.clear()
        store["findings"] = []
        fd.save("o/a", 5, "sonnet", store)
        self.assertEqual(self.cycle()[0][3:], ("success", rd.READY_TEXT))

    def test_an_explained_finding_is_counted_in_the_status(self):
        done()
        store = tracked("o/a", 5, [finding("Long function", severity="medium")])
        store["findings"][0]["explained"] = {"by": "dev", "reason": "split in the next pull request"}
        fd.save("o/a", 5, "sonnet", store)
        self.assertEqual(self.cycle()[0][4], "Ready to merge under the configured policy: 1 open finding allowed or explained by the team")

    def test_not_ready_status_is_posted_on_a_commit_that_was_never_ready(self):
        tracked("o/a", 5, [finding("Null deref", severity="high")])
        done()
        self.assertEqual(self.cycle()[0][3], "pending")
        self.rows = [row(draft=True)]
        self.assertEqual(self.cycle()[0][3], "pending")

    def test_a_finding_on_the_same_commit_withdraws_the_mark(self):
        done()
        self.cycle()
        tracked("o/a", 5, [finding("Off by one", severity="medium")], model="opus")
        posted = self.cycle()
        self.assertEqual(len(posted), 1)
        self.assertEqual(posted[0][3:], ("pending", "Not ready to merge: 1 open finding (B-F1)"))
        self.assertEqual(rd.load_state()["marks"], {})
        self.assertEqual(self.cycle(), [])

    def test_going_back_to_draft_withdraws_it(self):
        done()
        self.cycle()
        self.rows = [row(draft=True)]
        self.assertEqual(self.cycle()[0][3:], ("pending", "Not ready to merge: it is a draft"))

    def test_damaged_readiness_state_is_preserved_and_marks_current_heads_pending(self):
        done()
        self.cycle()
        path = rd.state_path()
        for broken in ("{bad json", '{"marks": {}}'):
            with self.subTest(broken=broken):
                path.write_text(broken, encoding="utf-8")
                fake = FakeGitHub()
                with mock.patch.object(pr, "gh_write", fake.gh_write), self.assertRaisesRegex(RuntimeError, "cannot be read"):
                    rd.sync(self.rows, post=True)
                self.assertEqual(path.read_text(encoding="utf-8"), broken)
                self.assertEqual(fake.posted[0][3:], ("pending", "Readiness state unavailable; check the server logs"))

    def test_read_error_preserves_readiness_state_and_marks_current_heads_pending(self):
        done()
        self.cycle()
        path = rd.state_path()
        before = path.read_text(encoding="utf-8")
        read_text = Path.read_text
        def read(file, *args, **kwargs):
            if file == path:
                raise PermissionError("denied")
            return read_text(file, *args, **kwargs)
        fake = FakeGitHub()
        with mock.patch.object(Path, "read_text", read), mock.patch.object(pr, "gh_write", fake.gh_write), self.assertRaisesRegex(RuntimeError, "cannot be read"):
            rd.sync(self.rows, post=True)
        self.assertEqual(path.read_text(encoding="utf-8"), before)
        self.assertEqual(fake.posted[0][3], "pending")

    def test_damaged_state_respects_disabled_status_and_deduplicates_heads(self):
        rd.state_path().write_text("{bad", encoding="utf-8")
        fake = FakeGitHub()
        pr.update_settings({"ready_status": False})
        with mock.patch.object(pr, "gh_write", fake.gh_write), self.assertRaises(RuntimeError):
            rd.sync([row(), row(number=6)], post=True)
        self.assertEqual(fake.posted, [])
        pr.update_settings({"ready_status": True})
        with mock.patch.object(pr, "gh_write", fake.gh_write), self.assertRaises(RuntimeError):
            rd.sync([row(), row(number=6)], post=True)
        self.assertEqual(len(fake.posted), 1)

    def test_damaged_state_stops_posting_after_a_rate_limit(self):
        rd.state_path().write_text("{bad", encoding="utf-8")
        with mock.patch.object(pr, "gh_write", side_effect=pr.RateLimited("limited")) as write, self.assertRaises(RuntimeError):
            rd.sync([row(), row(number=6, sha=B)], post=True)
        self.assertEqual(write.call_count, 1)

    def test_a_new_commit_clears_the_mark_and_fails_until_reviewed(self):
        done()
        self.cycle()
        first = rd.load_state()["marks"]["o/a#5"]
        self.rows = [row(sha=B)]
        self.assertEqual(self.cycle()[0][3], "pending")
        self.assertEqual(rd.load_state()["marks"], {})
        self.assertNotIn("o/a@" + A, rd.load_state()["posted"])
        done(sha=B, finished=2000)
        with mock.patch.object(rd.time, "time", lambda: first["at"] + 600):
            posted = self.cycle()
        self.assertEqual(posted[0][1:4], (f"/repos/o/a/statuses/{B}", rd.STATUS, "success"))
        self.assertEqual(rd.load_state()["marks"]["o/a#5"], {"sha": B, "base": None, "base_sha": None, "at": first["at"] + 600})

    def test_the_mark_keeps_its_time_and_survives_a_re_review_on_the_same_commit(self):
        done()
        with mock.patch.object(rd.time, "time", lambda: 1_700_000_000):
            self.cycle()
        pr.RUNNING[("o/a", 5, A, "opus")] = {"state": "running", "effort": "high"}
        self.assertEqual(self.cycle()[0][3], "pending")
        with mock.patch.object(pr, "open_prs", lambda force=False: self.rows):
            code, out = rd.route("")
        self.assertEqual((code, out["ready"][0]["marked_at"], out["ready"][0]["rechecking"]), (200, 1_700_000_000, True))
        pr.RUNNING.clear()
        done(model="opus")
        self.assertEqual(self.cycle()[0][3], "success")
        self.assertEqual(rd.load_state()["marks"]["o/a#5"]["at"], 1_700_000_000)

    def test_switched_off_it_posts_nothing_new_and_turns_its_own_statuses_to_success(self):
        done()
        self.cycle()
        pr.update_settings({"ready_status": False})
        tracked("o/a", 5, [finding("Off by one", severity="medium")])
        posted = self.cycle()
        self.assertEqual(posted, [("POST", f"/repos/o/a/statuses/{A}", rd.STATUS, "success", rd.OFF_TEXT)])
        self.assertEqual(self.cycle(), [])
        self.rows = [row(number=6)]
        done(number=6)
        self.assertEqual(self.cycle(), [], "switched off, a new ready pull request gets no status")
        with mock.patch.object(pr, "open_prs", lambda force=False: self.rows):
            out = rd.route("")[1]
        self.assertEqual(([i["number"] for i in out["ready"]], out["status_on"]), ([6], False), "the page still lists it")

    def test_reenabling_replaces_disabled_success_with_failure_or_pending(self):
        done()
        self.cycle()
        pr.update_settings({"ready_status": False})
        self.cycle()
        tracked("o/a", 5, [finding("Open bug", severity="high")])
        pr.update_settings({"ready_status": True})
        self.assertEqual(self.cycle()[0][3], "pending")
        pr.RUNNING[("o/a", 5, A, "opus")] = {"state": "running", "effort": "high"}
        self.assertEqual(self.cycle()[0][3], "pending")
        pr.RUNNING.clear()

    def test_returned_or_reopened_head_revokes_the_old_success(self):
        done()
        self.cycle()
        tracked("o/a", 5, [finding("Open bug", severity="high")])
        for intervening in ([row(sha=B)], []):
            self.rows = intervening
            self.cycle()
            self.rows = [row()]
            self.assertEqual(self.cycle()[0][3], "pending")
            store = fd.load("o/a", 5, "sonnet")
            store["findings"][0]["status"] = "resolved"
            fd.save("o/a", 5, "sonnet", store)
            self.assertEqual(self.cycle()[0][3], "success")
            store["findings"][0]["status"] = "open"
            fd.save("o/a", 5, "sonnet", store)

    def test_without_github_nothing_is_posted(self):
        done()
        with mock.patch.object(pr, "configured", lambda: {"github": False, "claude": True, "opencode": False}):
            self.assertEqual(self.cycle(), [])
        self.assertIn("o/a#5", rd.load_state()["marks"])

    def test_a_refused_status_is_logged_and_tried_again_next_time(self):
        done()
        fake = FakeGitHub(urllib.error.HTTPError("u", 403, "Forbidden", {}, None))
        with mock.patch.object(rd.errorlog, "report") as report:
            self.assertEqual(self.cycle(fake), [])
        self.assertEqual(report.call_args[0][:2], ("github", "Posting the ready-to-merge status failed"))
        self.assertEqual(rd.load_state()["posted"], {})
        self.assertEqual(len(self.cycle()), 1)

    def test_a_forbidden_repository_does_not_stop_the_others_and_b_replaces_its_stale_success(self):
        row_a, row_b = row(5, A), dict(row(6, B), repo="o/b")
        todo = [(row_a, f"o/a@{A}", ("success", rd.READY_TEXT)), (dict(row_a, number=7, sha="c" * 40), "o/a@" + "c" * 40, ("success", rd.READY_TEXT)),
                (row_b, f"o/b@{B}", ("failure", "Not ready to merge any more: CI is failing"))]
        calls = []

        def gh_write(method, path, payload):
            calls.append((path, payload["state"]))
            if "/repos/o/a/" in path:
                raise urllib.error.HTTPError(path, 403, "Forbidden", {}, None)
            return b"{}"
        with mock.patch.object(pr, "gh_write", gh_write), mock.patch.object(rd.errorlog, "report") as report:
            self.assertEqual(rd.send(todo), 1)
        self.assertEqual(calls, [(f"/repos/o/a/statuses/{A}", "success"), (f"/repos/o/b/statuses/{B}", "pending")])
        self.assertEqual(rd.load_state()["posted"], {f"o/b@{B}": ["failure", "Not ready to merge any more: CI is failing"]})
        self.assertEqual(report.call_count, 1)

    def test_a_rate_limit_ends_the_batch_without_losing_what_is_pending(self):
        todo = [(row(5, A), f"o/a@{A}", ("success", rd.READY_TEXT)), (row(6, B), f"o/a@{B}", ("success", rd.READY_TEXT))]
        with mock.patch.object(pr, "gh_write", mock.Mock(side_effect=pr.RateLimited("later"))) as write:
            self.assertEqual(rd.send(todo), 0)
        self.assertEqual(write.call_count, 1)
        self.assertEqual(rd.load_state()["posted"], {})

    def test_a_repository_that_could_not_be_listed_keeps_its_marks(self):
        done()
        self.cycle()
        self.rows = []
        pr.PRS["errors"] = {"o/a": "boom"}
        self.cycle()
        self.assertIn("o/a#5", rd.load_state()["marks"])
        pr.PRS["errors"] = {}
        self.cycle()
        self.assertEqual(rd.load_state(), {"marks": {}, "posted": {}}, "a closed or merged pull request is forgotten")

    def test_it_only_ever_writes_commit_statuses(self):
        done()
        writes = []
        with mock.patch.object(pr, "open_prs", lambda force=False: self.rows), \
                mock.patch.object(pr, "gh_write", lambda method, path, payload: writes.append((method, path)) or b"{}"):
            rd.cycle()
            tracked("o/a", 5, [finding("Off by one")])
            rd.cycle()
        self.assertEqual(writes, [("POST", f"/repos/o/a/statuses/{A}")] * 2)
        source = Path(rd.__file__).read_text()
        self.assertNotRegex(source, r"/merge\b|merge_pull|\"PUT\"|/reviews\b|/comments\b")


class Page(ReadyBase):
    def test_route_lists_ready_ones_newest_first_and_why_the_others_are_not(self):
        self.rows = [row(5), row(6), row(7, draft=True), row(8)]
        done(5)
        done(6)
        tracked("o/a", 8, [finding("Null deref", severity="high")])
        done(8)
        with mock.patch.object(rd.time, "time", lambda: 100):
            with mock.patch.object(pr, "open_prs", lambda force=False: self.rows[:1]):
                rd.route("")
        with mock.patch.object(rd.time, "time", lambda: 200), mock.patch.object(pr, "open_prs", lambda force=False: self.rows):
            code, out = pr.GET_ROUTES["/review/api/ready"]("")
        self.assertEqual(code, 200)
        self.assertEqual([(i["number"], i["marked_at"]) for i in out["ready"]], [(6, 200), (5, 100)])
        self.assertEqual(out["ready"][0]["url"], "https://github.com/o/a/pull/6")
        self.assertEqual([(i["number"], i["why"]) for i in out["others"]], [(8, "1 open finding (A-F1)")])
        self.assertEqual((out["drafts"], out["status_on"], out["allows"], out["github"]), (1, True, "none", True))
        self.assertEqual(out["draft_items"], [{"repo": "o/a", "number": 7, "sha": A, "draft_reasons": [], "draft_wip": False}])

    def test_route_reports_github_trouble(self):
        def boom(force=False):
            raise urllib.error.URLError("down")
        with mock.patch.object(pr, "open_prs", boom):
            code, out = rd.route("")
        self.assertEqual(code, 502)
        self.assertIn("Could not load pull requests", out["error"])


    def test_a_delayed_success_cannot_overwrite_a_later_failure(self):
        tracked("o/a", 5, [finding("Missing guard", severity="medium")])
        done()
        self.assertEqual(self.cycle()[0][3], "pending")
        fd.set_status("o/a", 5, "sonnet", "F1", "dismissed", "dev")
        pr.PRS.update(at=0.0, data=self.rows, errors={})
        entered, release, writes = threading.Event(), threading.Event(), []

        def slow_write(method, path, payload):
            writes.append(payload["state"])
            if payload["state"] == "success":
                entered.set()
                release.wait(5)
            return b"{}"
        with mock.patch.object(pr, "gh_write", slow_write):
            first = threading.Thread(target=rd.refresh, args=("o/a", 5))
            first.start()
            self.assertTrue(entered.wait(5))
            fd.set_status("o/a", 5, "sonnet", "F1", "open", "dev")
            second = threading.Thread(target=rd.refresh, args=("o/a", 5))
            second.start()
            second.join(0.3)
            release.set()
            first.join(5)
            second.join(5)
        self.assertEqual(writes, ["success", "pending"])
        self.assertEqual(rd.load_state()["posted"][f"o/a@{A}"][0], "pending")

    def test_reopened_finding_before_publication_prevents_stale_success_without_followup_refresh(self):
        tracked("o/a", 5, [finding("Missing guard", severity="medium")])
        done()
        self.assertEqual(self.cycle()[0][3], "pending")
        fd.set_status("o/a", 5, "sonnet", "F1", "dismissed", "dev")
        pr.PRS.update(at=0.0, data=self.rows, errors={})
        writes, reopened = [], False
        real_send = rd.send

        def reopen_before_send(todo, **kwargs):
            nonlocal reopened
            if not reopened:
                reopened = True
                fd.set_status("o/a", 5, "sonnet", "F1", "open", "dev")
            return real_send(todo, **kwargs)

        def record_write(method, path, payload):
            writes.append(payload["state"])
            return b"{}"

        with mock.patch.object(rd, "send", reopen_before_send), mock.patch.object(pr, "gh_write", record_write):
            rd.refresh("o/a", 5)
        self.assertEqual(writes, ["pending"])
        self.assertEqual(rd.load_state()["posted"][f"o/a@{A}"][0], "pending")

    def test_reopened_finding_during_inflight_success_is_corrected_even_without_followup_refresh(self):
        tracked("o/a", 5, [finding("Missing guard", severity="medium")])
        done()
        self.assertEqual(self.cycle()[0][3], "pending")
        fd.set_status("o/a", 5, "sonnet", "F1", "dismissed", "dev")
        pr.PRS.update(at=0.0, data=self.rows, errors={})
        writes, reopened = [], False

        def write_and_reopen(method, path, payload):
            nonlocal reopened
            writes.append(payload["state"])
            if payload["state"] == "success" and not reopened:
                reopened = True
                fd.set_status("o/a", 5, "sonnet", "F1", "open", "dev")
            return b"{}"

        with mock.patch.object(pr, "gh_write", write_and_reopen):
            rd.refresh("o/a", 5)
        self.assertEqual(writes, ["success", "pending"])
        self.assertEqual(rd.load_state()["posted"][f"o/a@{A}"][0], "pending")
        self.assertNotIn("o/a#5", rd.load_state()["marks"])


class Hooks(ReadyBase):
    def test_a_finished_review_marks_the_pull_request_at_once(self):
        pr.PRS.update(at=0.0, data=self.rows, errors={})
        fake = FakeGitHub()

        def run_job(repo, number, sha, model, effort, moved=None):
            done(number, sha, model)
        pr.update_settings({"auto_post": False})
        with mock.patch.object(pr, "run_job", run_job), mock.patch.object(pr, "gh_write", fake.gh_write):
            pr.process_job(("o/a", 5, A, "sonnet", "medium"))
        self.assertEqual([p[3] for p in fake.posted], ["success"])

    def test_a_review_of_an_older_commit_marks_nothing(self):
        pr.PRS.update(at=0.0, data=[row(sha=B)], errors={})
        fake = FakeGitHub()
        pr.update_settings({"auto_post": False})
        with mock.patch.object(pr, "run_job", lambda *a: done()), mock.patch.object(pr, "gh_write", fake.gh_write):
            pr.process_job(("o/a", 5, A, "sonnet", "medium"))
        self.assertEqual(fake.posted, [])

    def test_dismissing_the_last_finding_checks_again(self):
        done()
        tracked("o/a", 5, [finding("Missing guard", severity="medium")])
        with mock.patch.object(rd, "soon") as soon:
            code, _ = pr.handle_finding({"repo": "o/a", "number": 5, "model": "sonnet", "id": "F1", "status": "dismissed", "_user": "dev"})
        self.assertEqual((code, soon.call_args[0]), (200, ("o/a", 5)))
        pr.PRS.update(at=0.0, data=self.rows, errors={})
        fake = FakeGitHub()
        with mock.patch.object(pr, "gh_write", fake.gh_write):
            rd.refresh("o/a", 5)
        self.assertEqual([p[3] for p in fake.posted], ["success"])

    def test_refresh_never_raises(self):
        pr.PRS.update(at=0.0, data=self.rows, errors={})
        with mock.patch.object(rd, "sync", side_effect=RuntimeError("disk full")), mock.patch.object(rd.errorlog, "report") as report:
            rd.refresh("o/a", 5)
        self.assertEqual(report.call_args[0][:2], ("automation", "Ready-to-merge check failed"))

    def test_shared_commit_requires_every_pull_request_to_be_ready(self):
        done(number=5)
        self.rows = [row(5), row(6)]
        fake = FakeGitHub()
        self.assertEqual(self.cycle(fake)[0][3], "pending")
        done(number=6)
        self.assertEqual([p[3] for p in self.cycle(FakeGitHub())], ["success"])
        pr.save_review("o/a", 6, A, "sonnet", {"state": "failed"})
        self.assertEqual([p[3] for p in self.cycle(FakeGitHub())], ["pending"])

    def test_base_change_revokes_ready_status(self):
        self.rows = [dict(row(), base="main", base_sha=B)]
        done(base="main", base_sha=B)
        self.assertEqual([p[3] for p in self.cycle()], ["success"])
        self.rows = [dict(row(), base="release", base_sha=B)]
        self.assertEqual([p[3] for p in self.cycle()], ["pending"])

    def test_our_own_status_is_not_read_as_ci(self):
        items = [{"context": rd.STATUS, "state": "failure"}, {"context": gate.STATUS, "state": "failure"}, {"context": "ci/build", "state": "success"}]
        self.assertEqual([r["name"] for r in gate.runs_from("statuses", items)], ["ci/build"])


class ReviewJob(Base):
    def setUp(self):
        super().setUp()
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))

    def review(self, reply):
        def fake_gh(path, accept=None):
            if accept and "diff" in accept:
                return b"diff --git a/a.py b/a.py\n+x"
            return json.dumps({"number": 1, "title": "T", "body": "B", "head": {"ref": "h"}, "base": {"ref": "main"}, "changed_files": 1, "additions": 1, "deletions": 0}).encode()
        pr.update_settings({"verify": False})
        with mock.patch.object(pr, "gh", fake_gh), mock.patch.object(pr, "ci_summary", lambda *a: "ci"), mock.patch.object(pr, "run_claude", lambda *a, **k: reply), \
                mock.patch.object(pr, "checkout", lambda *a: self.tmp):
            pr.run_job("o/a", 1, A, "sonnet", "medium")
        return pr.load_review("o/a", 1, A, "sonnet")

    def test_the_review_records_whether_it_listed_its_findings(self):
        self.assertTrue(self.review("Looks good, nothing to fix.\n" + block())["findings_listed"])
        self.assertEqual(rd.evaluate(row(1), "none")["state"], "ready")
        self.assertFalse(self.review("Looks good, nothing to fix.")["findings_listed"])
        self.assertEqual(rd.evaluate(row(1), "none")["state"], "not_ready")


if __name__ == "__main__":
    unittest.main()
