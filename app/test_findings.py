import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pr_review as pr
import findings as fd
from comment_format import sanitize_comment
from test_pr_review import Base
import blocking
import board
import checklist
import diffplan

A, B, C = "a" * 40, "b" * 40, "c" * 40


def block(previous=(), new=()):
    return "```" + fd.TAG + "\n" + json.dumps({"previous": list(previous), "new": list(new)}) + "\n```\n"


def empty():
    return {"findings": [], "rounds": [], "next": 1}


class Extract(unittest.TestCase):
    def test_finding_id_limit_refuses_unreadable_ids(self):
        store = {"findings": [], "rounds": [], "next": fd.MAX_FINDING_ID}
        first = {"path": "a.py", "line": 1, "severity": "high", "kind": "correctness", "title": "First problem"}
        store, added = fd.apply(store, {"previous": [], "new": [first]}, A, "low", now=1)
        self.assertEqual(added, ["F999999999"])
        with self.assertRaisesRegex(ValueError, "finding ID limit"):
            fd.apply(store, {"previous": [], "new": [dict(first, path="b.py", title="Different failure")]}, B, "low", now=2)

    def test_block_is_removed_and_items_validated(self):
        text, out = fd.extract("Fix first.\n\n" + block(
            previous=[{"id": "F1", "status": "resolved", "note": "  gone\n now "}, {"id": "X1", "status": "open"}, {"id": "F2", "status": "dismissed"}],
            new=[{"path": "src/a.py", "line": 12, "severity": "high", "title": "Null deref"}, {"path": "../etc", "line": 1, "title": "x"},
                 {"path": "a.py", "line": True, "severity": "weird", "title": "No line"}, {"path": "a.py", "title": ""}]))
        self.assertEqual(text, "Fix first.")
        self.assertEqual(out["previous"], [{"id": "F1", "status": "resolved", "note": "gone now"}])
        self.assertEqual(out["new"], [{"path": "src/a.py", "line": 12, "severity": "high", "kind": "other", "title": "Null deref"},
                                      {"path": "a.py", "line": None, "severity": "high", "kind": "other", "title": "No line"}])

    def test_malformed_block_is_dropped(self):
        text, out = fd.extract("Review\n```" + fd.TAG + "\n{not json\n```\n")
        self.assertEqual((text, out), ("Review", {"previous": [], "new": []}))

    def test_statuses_and_ids_are_read_as_reviewers_write_them(self):
        _, out = fd.extract(block(previous=[
            {"id": "F1", "status": "Fixed", "note": "a"}, {"id": "f2", "status": "still present", "note": "b"},
            {"id": "F03", "status": "Partly-fixed.", "note": "c"}, {"id": "F-4", "status": "RESOLVED", "note": "d"},
            {"id": "1", "status": "resolved", "note": "bare number"}, {"id": 5, "status": "resolved"}, {"id": "F6", "status": "maybe"},
            {"id": "F7", "status": None}, "F8"]))
        self.assertEqual([(p["id"], p["status"]) for p in out["previous"]],
                         [("F1", "resolved"), ("F2", "open"), ("F3", "partial"), ("F4", "resolved")])

    def test_combine_trusts_the_part_that_holds_the_file(self):
        parts = [{"previous": [{"id": "F1", "status": "resolved", "note": "guarded"}, {"id": "F2", "status": "open", "note": "x"}], "new": []},
                 {"previous": [{"id": "F1", "status": "open", "note": "not in this part"}, {"id": "F2", "status": "resolved", "note": "y"},
                               {"id": "F3", "status": "partial", "note": "z"}], "new": []}]
        store = {"findings": [{"id": "F1", "path": "a.py", "status": "open"}, {"id": "F2", "path": "b.py", "status": "open"},
                              {"id": "F3", "path": "a.py", "status": "open"}, {"id": "F4", "path": "c.py", "status": "partial"},
                              {"id": "F5", "path": "a.py", "status": "resolved"}]}
        owners = fd.part_owners(store, [{"a.py": []}, {"b.py": [], "d.py": []}])
        self.assertEqual(owners, {"F1": [0], "F2": [1], "F3": [0]})
        out = fd.combine(fd.owned(parts, owners))
        # F1 and F2 take the owning part's word; F3's owner said nothing, so the other part's word counts.
        self.assertEqual({p["id"]: (p["status"], p["note"]) for p in out["previous"]},
                         {"F1": ("resolved", "guarded"), "F2": ("resolved", "y"), "F3": ("partial", "z")})
        self.assertEqual({p["id"]: p["status"] for p in fd.combine(parts)["previous"]}, {"F1": "open", "F2": "open", "F3": "partial"})

    def test_a_file_split_over_parts_belongs_to_the_part_whose_hunk_holds_the_line(self):
        ranges = diffplan.hunk_ranges("diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1,2 +1,40 @@\n+x\n@@ -90 +500,0 @@\n-y\n@@ -95 +600 @@\n+z\n")
        self.assertEqual(ranges, {"a.py": [(1, 1), (600, 600)]})
        parts = [{"a.py": [(1, 40)], "b.py": [(1, 5)]}, {"a.py": [(500, 540)]}, {"a.py": [(900, 910)]}]
        store = {"findings": [{"id": "F1", "path": "a.py", "line": 3, "status": "open"}, {"id": "F2", "path": "a.py", "line": 520, "status": "partial"},
                              {"id": "F3", "path": "a.py", "line": 300, "status": "open"}, {"id": "F4", "path": "a.py", "status": "open"},
                              {"id": "F5", "path": "b.py", "line": 200, "status": "open"}]}
        self.assertEqual(fd.part_owners(store, parts), {"F1": [0], "F2": [1], "F3": [0, 1, 2], "F4": [0, 1, 2], "F5": [0]})
        self.assertTrue(fd.shows([(10, 20)], 20))
        self.assertFalse(fd.shows([(10, 20)], 21))
        self.assertFalse(fd.shows([], 5))
        self.assertFalse(fd.shows([(10, 20)], None))

    def test_hunk_ranges_only_include_lines_in_the_diff_body(self):
        diff = ("diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n"
                "@@ -1,3 +1,3 @@\n one\n+two\n[... this file's diff was cut here ...]\n"
                "@@ -100,2 +99,0 @@\n-old\n-old\n@@ -200 +200 @@\n")
        ranges = diffplan.hunk_ranges(diff)["a.py"]
        self.assertEqual(ranges, [(1, 2)])
        self.assertFalse(fd.shows(ranges, 3))
        self.assertFalse(fd.shows(ranges, 99))

    def test_truncated_diff_does_not_treat_a_partial_line_as_evidence(self):
        diff = "diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1 +1,2 @@\n+first\n+" + "x" * 500
        part = diffplan.plan(diff, 300, 2)["parts"][0]
        self.assertEqual(diffplan.hunk_ranges(part)["a.py"], [(1, 1)])
        self.assertFalse(fd.shows(diffplan.hunk_ranges(part)["a.py"], 2))

    def test_without_a_checkout_a_resolved_from_a_part_that_does_not_hold_the_code_is_not_taken(self):
        parts = [{"previous": [], "new": []}, {"previous": [{"id": "F1", "status": "resolved", "note": "x"}, {"id": "F2", "status": "partial", "note": "y"}], "new": []}]
        owners = {"F1": [0], "F2": [0]}
        self.assertEqual([p["id"] for p in fd.combine(fd.owned(parts, owners))["previous"]], ["F1", "F2"])
        self.assertEqual([(p["id"], p["status"]) for p in fd.combine(fd.owned(parts, owners, strict=True))["previous"]], [("F2", "partial")])
        spoke = [{"previous": [{"id": "F1", "status": "resolved", "note": "x"}], "new": []}, parts[1]]
        self.assertEqual([(p["id"], p["status"]) for p in fd.combine(fd.owned(spoke, owners, strict=True))["previous"]], [("F1", "resolved"), ("F2", "partial")])

    def test_unchecked_and_restated_only_fill_gaps(self):
        store = {"findings": [{"id": "F1", "status": "open"}, {"id": "F2", "status": "partial"}, {"id": "F3", "status": "resolved"},
                              {"id": "F4", "status": "dismissed"}, {"id": "F5", "status": "open"}]}
        self.assertEqual(fd.unchecked(store, {"previous": [{"id": "F5", "status": "partial", "note": ""}], "new": []}), ["F1", "F2"])
        reply = "Sure.\n" + block(previous=[{"id": "F1", "status": "fixed", "note": "now guarded"}, {"id": "F5", "status": "resolved"},
                                            {"id": "F1", "status": "open"}])
        self.assertEqual(fd.restated(reply, ["F1", "F2"]), [{"id": "F1", "status": "resolved", "note": "now guarded"}])
        prompt = fd.repair_prompt("The review", {"findings": [{"id": "F1", "path": "a.py", "line": 3, "title": "Null deref"},
                                                              {"id": "F2", "path": "b.py", "title": "Leak"}]}, ["F1"])
        self.assertIn("<review>\nThe review\n</review>", prompt)
        self.assertIn("F1 a.py:3: Null deref", prompt)
        self.assertNotIn("Leak", prompt)

    def test_combine_keeps_most_cautious_status(self):
        out = fd.combine([{"previous": [{"id": "F1", "status": "resolved", "note": "a"}], "new": [1]},
                          {"previous": [{"id": "F1", "status": "open", "note": "b"}, {"id": "F2", "status": "partial", "note": ""}], "new": [2]}])
        self.assertEqual({p["id"]: p["status"] for p in out["previous"]}, {"F1": "open", "F2": "partial"})
        self.assertEqual(out["new"], [1, 2])


class Apply(unittest.TestCase):
    def test_high_severity_escalates_a_dismissed_risky_category_independently(self):
        for kind in ("correctness", "security"):
            for severity in ("low", "medium"):
                with self.subTest(kind=kind, severity=severity):
                    item = {"path": "a.py", "line": 10, "severity": severity, "kind": kind, "title": "Missing input validation"}
                    store, _ = fd.apply(empty(), {"previous": [], "new": [item]}, A, "low", now=1)
                    dismissed = store["findings"][0]
                    dismissed["status"] = "dismissed"
                    before = json.loads(json.dumps(dismissed))
                    store, added = fd.apply(store, {"previous": [], "new": [dict(item, severity="high")]}, B, "high", now=2)
                    self.assertEqual(added, ["F2"])
                    self.assertEqual(store["findings"][0], before)
                    raised = store["findings"][1]
                    self.assertEqual((raised["status"], raised["severity"], raised["raised"]), ("open", "high", B))
                    self.assertFalse(blocking.blocks(dismissed, "high"))
                    self.assertTrue(blocking.blocks(raised, "high"))
                    self.assertFalse(pr.ready.counts(dismissed, "medium"))
                    self.assertTrue(pr.ready.counts(raised, "medium"))
        self.assertIn("severity rises to high, even within security or correctness", fd.followup_instructions("high"))

    def test_same_risk_dismissals_still_suppress_matching_findings(self):
        for kind in ("correctness", "security"):
            for severity in ("low", "medium", "high"):
                with self.subTest(kind=kind, severity=severity):
                    item = {"path": "a.py", "line": 10, "severity": severity, "kind": kind, "title": "Missing input validation"}
                    store, _ = fd.apply(empty(), {"previous": [], "new": [item]}, A, "low", now=1)
                    store["findings"][0]["status"] = "dismissed"
                    store, added = fd.apply(store, {"previous": [], "new": [dict(item)]}, B, "low", now=2)
                    self.assertEqual(added, [])
                    self.assertEqual(len(store["findings"]), 1)
                    self.assertEqual(store["findings"][0]["status"], "dismissed")

    def first(self):
        store, added = fd.apply(empty(), {"previous": [], "new": [
            {"path": "a.py", "line": 10, "severity": "high", "title": "Missing null check on user lookup"},
            {"path": "b.py", "line": 3, "severity": "low", "title": "Rename variable for clarity"}]}, A, "medium", now=1)
        self.assertEqual(added, ["F1", "F2"])
        return store

    def test_findings_are_not_discarded_at_old_limits(self):
        items = [{"path": f"file{i}.py", "line": 1, "severity": "low", "title": f"Issue {i}"} for i in range(200)]
        store, _ = fd.apply(empty(), {"previous": [], "new": items}, A, "low", now=1)
        extra = [{"path": f"extra{i}.py", "line": 1, "severity": "low", "title": f"Extra {i}"} for i in range(30)]
        extra.append({"path": "critical.py", "line": 1, "severity": "high", "title": "Critical issue"})
        store, added = fd.apply(store, {"previous": [], "new": extra}, B, "low", now=2)
        self.assertEqual(len(store["findings"]), 231)
        self.assertEqual(len(added), 31)
        self.assertEqual(store["findings"][0]["path"], "file0.py")
        self.assertEqual(store["findings"][-1]["severity"], "high")

    def test_first_round_keeps_every_severity(self):
        store = self.first()
        self.assertEqual([f["status"] for f in store["findings"]], ["open", "open"])
        self.assertEqual(store["rounds"], [{"sha": A, "at": 1, "followup": False, "new": 2, "held": 0}])
        self.assertFalse(fd.is_followup(store, A))
        self.assertTrue(fd.is_followup(store, B))

    def test_followup_instructions_allow_resolved_recurrence_but_preserve_dismissal(self):
        prompt = fd.followup_instructions("low")
        self.assertIn("Never raise a finding listed as dismissed again, unless its severity rises to high, even within security or correctness", prompt)
        self.assertIn("when the dismissed finding was neither high severity nor a security or correctness problem", prompt)
        self.assertIn("report it as a new finding and retain the original dismissal", prompt)
        self.assertIn("except a reintroduced resolved finding may be reported at any severity", prompt)
        self.assertIn("listed as resolved may be reported again as new", prompt)

    def test_followup_updates_status_and_filters_new(self):
        store = self.first()
        store, added = fd.apply(store, {"previous": [{"id": "F1", "status": "resolved", "note": "Checks now."}, {"id": "F9", "status": "open", "note": ""}],
                                        "new": [{"path": "z.py", "line": 14, "severity": "high", "title": "Unchecked stream allocation"},
                                                {"path": "c.py", "line": 1, "severity": "low", "title": "Style nit"},
                                                {"path": "c.py", "line": 5, "severity": "medium", "title": "Off by one in pagination"}]}, B, "medium", now=2)
        self.assertEqual(added, ["F3", "F4"])  # findings are no longer capped per round
        f1 = store["findings"][0]
        self.assertEqual((f1["status"], f1["history"][-1]["note"], f1["history"][-1]["sha"]), ("resolved", "Checks now.", B))
        self.assertEqual(store["rounds"][-1]["followup"], True)

    def test_dismissed_never_changes_and_blocks_duplicates(self):
        store = self.first()
        store["findings"][1]["status"] = "dismissed"
        store, added = fd.apply(store, {"previous": [{"id": "F2", "status": "open", "note": "x"}],
                                        "new": [{"path": "b.py", "line": 4, "severity": "medium", "title": "Rename the variable for clarity"}]}, B, "low")
        self.assertEqual(store["findings"][1]["status"], "dismissed")
        self.assertEqual(added, [])

    def test_resolved_duplicate_below_followup_floor_reopens_and_clears_explanation(self):
        store = self.first()
        store, _ = fd.apply(store, {"previous": [{"id": "F1", "status": "resolved", "note": "Guarded."}], "new": []}, B, "low", now=2)
        store["findings"][0]["explained"] = {"reason": "Previously accepted explanation"}
        store, added = fd.apply(store, {"previous": [], "new": [
            {"path": "a.py", "line": 11, "severity": "low", "title": "Missing null check on user lookup"}]}, C, "medium", now=3)
        f = store["findings"][0]
        self.assertEqual(added, ["F1"])
        self.assertEqual((f["id"], f["status"], f["history"][-1]["sha"], f["history"][-1]["note"]),
                         ("F1", "open", C, "Reintroduced in changed code."))
        self.assertEqual((f["raised"], f["history"][0]["sha"], store["rounds"][-1]["new"]), (C, A, 1))
        self.assertEqual([entry["status"] for entry in f["history"]], ["open", "resolved", "open"])
        self.assertNotIn("explained", f)

    def test_a_dismissed_finding_does_not_hide_a_security_or_high_severity_escalation(self):
        for escalation in ({"severity": "high", "kind": "style"}, {"severity": "low", "kind": "security"}, {"severity": "high", "kind": "security"}):
            with self.subTest(escalation):
                store = self.first()
                store["findings"][1].update(status="dismissed", kind="style")
                store, added = fd.apply(store, {"previous": [], "new": [dict(escalation, path="b.py", line=4, title="Rename the variable for clarity")]}, B, "low")
                self.assertEqual(added, ["F3"])
                self.assertEqual((store["findings"][1]["status"], store["findings"][2]["status"]), ("dismissed", "open"))

    def test_a_dismissed_finding_of_another_kind_does_not_hide_a_security_report(self):
        for old, severity, title in ((("medium", "correctness"), "medium", "Token is not checked"), (("medium", "correctness"), "medium", "Token is never checked"),
                                     (("high", "performance"), "high", "Token is not checked"), (("high", "correctness"), "medium", "Token is not checked")):
            with self.subTest(old=old, severity=severity, title=title):
                item = {"path": "a.py", "line": 10, "severity": old[0], "kind": old[1], "title": "Token is not checked"}
                again = dict(item, severity=severity, kind="security", title=title)
                self.assertTrue(fd.duplicate(again, item))
                store, _ = fd.apply(empty(), {"previous": [], "new": [item]}, A, "low", now=1)
                store["findings"][0]["status"] = "dismissed"
                store, added = fd.apply(store, {"previous": [], "new": [again]}, B, "medium", now=2)
                self.assertEqual(added, ["F2"])
                self.assertEqual([(f["status"], f["kind"]) for f in store["findings"]], [("dismissed", old[1]), ("open", "security")])
                self.assertTrue(pr.ready.counts(store["findings"][1], "medium"))
                store, added = fd.apply(store, {"previous": [], "new": [again]}, A, "medium", now=3)
                self.assertEqual((added, len(store["findings"])), ([], 2))
        self.assertIn("a security problem and the dismissed finding was not a security one", fd.followup_instructions("high"))

    def test_an_explanation_does_not_survive_a_repeat_that_turns_the_finding_security(self):
        item = {"path": "a.py", "line": 10, "severity": "medium", "kind": "style", "title": "Token is not checked"}
        for settled in ({}, {"accepted": A}, {"check": {"verdict": "upheld"}}):
            for kind in ("security", "correctness"):
                with self.subTest(kind=kind, settled=settled):
                    store, _ = fd.apply(empty(), {"previous": [], "new": [item]}, A, "low", now=1)
                    store["findings"][0]["explained"] = dict({"by": "dev", "reason": "DISPROVED, it is checked", "url": "u1", "at": 1}, **settled)
                    store, _ = fd.apply(store, {"previous": [], "new": [dict(item, kind=kind)]}, B, "low", now=2)
                    (f,) = store["findings"]
                    self.assertEqual(f["kind"], kind)
                    self.assertEqual(("explained" in f, f.get("revoked")), (False, ["u1"]) if kind == "security" else (True, None))
                    self.assertFalse(fd.settled(f))

    def test_a_security_report_under_the_severity_floor_is_still_listed_with_the_dismissed_finding(self):
        item = {"path": "a.py", "line": 10, "severity": "medium", "kind": "correctness", "title": "Token is not checked"}
        low = dict(item, severity="low", kind="security")
        for hold, expected in ((None, [dict(low, sha=B, at=2)]), ("Not confirmed", [])):
            with self.subTest(hold=hold):
                store, _ = fd.apply(empty(), {"previous": [], "new": [item]}, A, "medium", now=1)
                store["findings"][0]["status"] = "dismissed"
                store, added = fd.apply(store, {"previous": [], "new": [dict(low, **({"hold": hold} if hold else {}))]}, B, "medium", now=2)
                (f,) = store["findings"]
                self.assertEqual((added, f.get("suppressed", [])), ([], expected))

    def test_a_dismissed_finding_still_hides_repeats_that_are_no_riskier(self):
        for repeat in ({"severity": "medium", "kind": "style"}, {"severity": "low", "kind": "maintainability"}):
            with self.subTest(repeat):
                store = self.first()
                store["findings"][1].update(status="dismissed", kind="style")
                store, added = fd.apply(store, {"previous": [], "new": [dict(repeat, path="b.py", line=4, title="Rename the variable for clarity")]}, B, "low")
                self.assertEqual(added, [])
        store = self.first()
        store["findings"][1].update(status="dismissed", kind="security", severity="high")
        store, added = fd.apply(store, {"previous": [], "new": [{"path": "b.py", "line": 4, "severity": "high", "kind": "security", "title": "Rename the variable for clarity"}]}, B, "low")
        self.assertEqual(added, [])

    def test_an_exact_repeat_that_is_riskier_raises_the_stored_finding(self):
        for old, again, expected in ((("low", "style"), ("high", "style"), ("high", "style")), (("low", "style"), ("low", "security"), ("low", "security")),
                                     (("low", "style"), ("low", "correctness"), ("low", "correctness")), (("low", "correctness"), ("medium", "security"), ("medium", "security")),
                                     (("high", "security"), ("low", "correctness"), ("high", "security")), (("high", "correctness"), ("low", "style"), ("high", "correctness"))):
            with self.subTest(old=old, again=again):
                item = {"path": "a.py", "line": 10, "severity": old[0], "kind": old[1], "title": "Token is not checked"}
                store, _ = fd.apply(empty(), {"previous": [], "new": [item]}, A, "low", now=1)
                store, added = fd.apply(store, {"previous": [], "new": [dict(item, severity=again[0], kind=again[1])]}, B, "high", now=2)
                (f,) = store["findings"]
                self.assertEqual((added, f["severity"], f["kind"]), ([], *expected))
                note = "Reported again." if expected == old else f"Reported again; now {expected[0]}, {expected[1]}."
                self.assertEqual(f["history"][-1]["note"], note)

    def test_a_report_hidden_by_a_dismissal_is_listed(self):
        store = self.first()
        store["findings"][1].update(status="dismissed", kind="style")
        item = {"path": "b.py", "line": 4, "severity": "medium", "kind": "style", "title": "Rename the variable for @bob clarity"}
        for _ in range(2):
            store, added = fd.apply(store, {"previous": [], "new": [dict(item)]}, B, "low", now=2)
        gone = store["findings"][1]
        self.assertEqual((added, gone["status"], gone["history"][-1]["status"]), ([], "dismissed", "open"))
        self.assertEqual(gone["suppressed"], [dict(item, sha=B, at=2)])
        shown = fd.status_markdown(store, B, sanitize_comment)
        self.assertIn("**Reported again, kept dismissed** (F2): Rename the variable for", shown)
        self.assertIn("(`b.py:4`)", shown)
        self.assertNotIn(" @bob", shown)
        self.assertNotIn("kept dismissed", fd.status_markdown(store, C, sanitize_comment))
        ctx = {"rows": [("opus", f) for f in store["findings"]], "entries": [], "latest": {}, "draft": None, "updated": 2, "open": [], "waiting": "", "fix": {}}
        self.assertIn("1 dismissed (1 reported again)", board.status_line(ctx))
        section = board.resolved_section(ctx, {"rd": 0})
        self.assertIn(f"reported again in `{B[:7]}`: Rename the variable for", section)
        self.assertNotIn(" @bob", section)

    def test_an_unconfirmed_report_hidden_by_a_dismissal_is_not_listed(self):
        store = self.first()
        store["findings"][1]["status"] = "dismissed"
        item = {"path": "b.py", "line": 4, "severity": "low", "title": "Rename the variable for clarity", "hold": "Not confirmed"}
        store, _ = fd.apply(store, {"previous": [], "new": [item]}, B, "low", now=2)
        self.assertNotIn("suppressed", store["findings"][1])

    def test_two_independent_findings_with_one_title_are_both_tracked_and_block_separately(self):
        title = "Validate input before use"
        store, added = fd.apply(empty(), {"previous": [], "new": [{"path": "a.py", "line": 10, "severity": "medium", "title": title},
                                                                  {"path": "a.py", "line": 14, "severity": "medium", "title": title}]}, A, "low", now=1)
        self.assertEqual(added, ["F1", "F2"])
        store, _ = fd.apply(store, {"previous": [{"id": "F1", "status": "resolved", "note": "Validated."}, {"id": "F2", "status": "open", "note": "Still unchecked."}],
                                    "new": []}, B, "low", now=2)
        self.assertEqual([f["status"] for f in store["findings"]], ["resolved", "open"])

    def raised(self, store, title, line=12, severity="high", sha=B, now=2):
        return fd.apply(store, {"previous": [], "new": [{"path": "a.py", "line": line, "severity": severity, "title": title}]}, sha, "medium", now=now)

    def test_a_distinct_defect_that_matches_an_open_finding_is_tracked_separately(self):
        store = self.first()
        store, added = self.raised(store, "Missing null check on session lookup")
        self.assertEqual((added, len(store["findings"])), (["F3"], 3))
        store, added = fd.apply(store, {"previous": [{"id": "F1", "status": "resolved", "note": "Guarded."}], "new": []}, C, "medium", now=3)
        self.assertEqual(added, [])
        fresh = store["findings"][-1]
        self.assertEqual((fresh["id"], fresh["status"], fresh["title"], fresh["line"], fresh["severity"], fresh["raised"]),
                         ("F3", "open", "Missing null check on session lookup", 12, "high", B))
        self.assertEqual(fresh["possible_duplicate_of"], "F1")
        self.assertNotIn("also", store["findings"][0])
        self.assertEqual(store["rounds"][-1]["new"], 0)

    def test_same_title_and_line_repeated_more_than_five_times_folds_into_the_open_finding(self):
        store = self.first()
        items = [{"path": "a.py", "line": 10, "severity": "high", "title": "Missing null check on user lookup"} for _ in range(7)]
        assignments = {}
        store, added = fd.apply(store, {"previous": [], "new": items}, B, "medium", now=2, assignments=assignments)
        self.assertEqual((added, len(store["findings"]), store["rounds"][-1]["new"]), ([], 2, 0))
        self.assertEqual(assignments, {id(item): "F1" for item in items})
        self.assertEqual(store["findings"][0]["history"][1:], [{"sha": B, "status": "open", "note": "Reported again.", "at": 2}])
        store, _ = fd.apply(store, {"previous": [{"id": "F1", "status": "resolved", "note": "Guarded."}], "new": []}, C, "medium", now=3)
        self.assertEqual([f["status"] for f in store["findings"]], ["resolved", "open"])
        self.assertTrue(all("possible_duplicate_of" not in f for f in store["findings"]))

    def test_an_exact_repeat_of_an_open_finding_is_not_a_new_finding(self):
        for sha, status in ((A, "open"), (B, "partial")):
            with self.subTest(sha=sha, status=status):
                store = self.first()
                store["findings"][0]["status"] = status
                again = {"path": "a.py", "line": 18, "severity": "high", "title": "  Missing NULL check, on user lookup! "}
                assignments = {}
                store, added = fd.apply(store, {"previous": [], "new": [again]}, sha, "medium", now=2, assignments=assignments)
                self.assertEqual((added, len(store["findings"]), store["rounds"][-1]["new"]), ([], 2, 0))
                self.assertEqual(assignments, {id(again): "F1"})
                f = store["findings"][0]
                self.assertEqual((f["status"], f["line"], f["history"][-1]), (status, 10, {"sha": sha, "status": status, "note": "Reported again.", "at": 2}))

    def test_exact_repeats_without_a_line_fold_too(self):
        item = {"path": "a.py", "severity": "low", "title": "Docs are out of date"}
        store, _ = fd.apply(empty(), {"previous": [], "new": [item]}, A, "low", now=1)
        store, added = fd.apply(store, {"previous": [], "new": [dict(item)]}, B, "low", now=2)
        self.assertEqual((added, len(store["findings"])), ([], 1))

    def test_a_repeat_that_is_only_similar_or_not_in_the_same_place_stays_separate(self):
        for item, duplicate_of in (({"line": 10, "title": "Missing null check on session lookup"}, "F1"), ({"line": None, "title": "Missing null check on user lookup"}, "F1"),
                                   ({"line": 19, "title": "Missing null check on user lookup"}, None), ({"path": "c.py", "line": 10, "title": "Missing null check on user lookup"}, None)):
            with self.subTest(item):
                store, added = fd.apply(self.first(), {"previous": [], "new": [dict({"path": "a.py", "severity": "high"}, **item)]}, B, "medium", now=2)
                self.assertEqual((added, len(store["findings"])), (["F3"], 3))
                self.assertEqual(store["findings"][2].get("possible_duplicate_of"), duplicate_of)

    def test_a_repeat_of_a_fixed_finding_keeps_its_old_handling(self):
        store, added = fd.apply(self.first(), {"previous": [{"id": "F1", "status": "resolved", "note": "Guarded."}],
                                               "new": [{"path": "a.py", "line": 10, "severity": "high", "title": "Missing null check on user lookup"}]}, B, "medium", now=2)
        self.assertEqual((added, store["findings"][0]["status"], store["findings"][0]["history"][-1]["note"]), (["F1"], "open", "Reintroduced in changed code."))

    def test_identical_findings_in_one_result_merge_only_when_on_the_same_line(self):
        title = "Validate input before use"
        items = [{"path": "a.py", "line": line, "severity": "medium", "title": title} for line in (10, 10, 14)]
        assignments = {}
        store, added = fd.apply(empty(), {"previous": [], "new": items}, A, "low", now=1, assignments=assignments)
        self.assertEqual((added, [f["line"] for f in store["findings"]]), (["F1", "F2"], [10, 14]))
        self.assertEqual([assignments[id(item)] for item in items], ["F1", "F1", "F2"])
        store, added = fd.apply(store, {"previous": [], "new": [dict(item) for item in items[1:]]}, B, "low", now=2)
        self.assertEqual((added, len(store["findings"])), ([], 2))

    def test_a_held_report_that_repeats_an_open_finding_is_still_held(self):
        item = {"path": "a.py", "line": 10, "severity": "high", "title": "Missing null check on user lookup", "hold": "Not confirmed"}
        store, added = fd.apply(self.first(), {"previous": [], "new": [item]}, B, "low", now=2)
        self.assertEqual((added, [f["status"] for f in store["findings"]], store["findings"][2]["possible_duplicate_of"]), ([], ["open", "open", "held"], "F1"))
        self.assertEqual(store["findings"][0]["history"][-1]["note"], "")

    def test_held_similar_report_is_not_guessed_to_be_a_later_confirmed_report(self):
        store = self.first()
        item = {"path": "a.py", "line": 10, "severity": "high", "title": "Missing null check on the user lookup"}
        store, _ = fd.apply(store, {"previous": [], "new": [dict(item, hold="Not confirmed")]}, B, "low", now=2)
        store, added = fd.apply(store, {"previous": [], "new": [item]}, C, "low", now=3)
        self.assertEqual(added, ["F4"])
        self.assertEqual([f["status"] for f in store["findings"][2:]], ["held", "open"])

    def test_legacy_candidates_are_promoted_even_when_they_resemble_another_finding(self):
        store = self.first()
        store, _ = self.raised(store, "Missing null check on session lookup", severity="low")
        self.assertNotIn("also", store["findings"][0])
        store["findings"][0]["also"] = [{"path": "a.py", "line": 11, "severity": "high", "kind": "other", "title": "Cookie parsing allows overflow", "sha": B}]
        store["findings"].append({"id": "F3", "path": "a.py", "line": 11, "severity": "high", "title": "Cookie parsing allows overflow", "status": "open", "raised": B})
        store["next"] = 4
        store, added = fd.apply(store, {"previous": [{"id": "F1", "status": "resolved", "note": "Guarded."}], "new": []}, C, "medium", now=3)
        self.assertEqual(added, ["F4"])
        self.assertEqual([f["title"] for f in store["findings"]], ["Missing null check on user lookup", "Rename variable for clarity",
                                                                  "Cookie parsing allows overflow", "Cookie parsing allows overflow"])

    def test_a_dismissed_finding_keeps_nothing_alongside(self):
        store = self.first()
        store["findings"][0]["status"] = "dismissed"
        store, added = self.raised(store, "Missing null check on session lookup")
        self.assertEqual((added, [f.get("also") for f in store["findings"]]), ([], [None, None]))

    def test_previous_sha_skips_rereviews_of_same_commit(self):
        store = self.first()
        store["rounds"].append({"sha": B, "at": 2, "followup": True})
        store["rounds"].append({"sha": B, "at": 3, "followup": True})
        self.assertEqual(fd.previous_sha(store, B), A)
        self.assertEqual(fd.previous_sha(store, C), B)


class Repeats(Base):
    def store(self, at, title="Missing null check in user lookup", path="a.py", line=10, status="open", **extra):
        store, _ = fd.apply(empty(), {"previous": [], "new": [{"path": path, "line": line, "severity": "high", "title": title}]}, A, "medium", now=at)
        store["findings"][0].update(status=status, **extra)
        return store

    def test_the_later_report_of_the_same_issue_by_another_reviewer_is_the_repeat(self):
        self.assertEqual(fd.repeats({"sonnet": self.store(1), "opus": self.store(2, "Null check missing on lookup")}), {("opus", "F1"): ("sonnet", "F1")})
        self.assertEqual(fd.repeats({"sonnet": self.store(3), "opus": self.store(2, line=14)}), {("sonnet", "F1"): ("opus", "F1")})
        self.assertEqual(fd.repeats({"sonnet": self.store(2), "opus": self.store(2)}), {("sonnet", "F1"): ("opus", "F1")})

    def test_the_original_can_be_fixed_or_dismissed_and_the_repeat_stays_a_repeat(self):
        for status in ("resolved", "dismissed", "partial"):
            with self.subTest(status):
                self.assertEqual(list(fd.repeats({"sonnet": self.store(1, status=status), "opus": self.store(2)})), [("opus", "F1")])

    def test_a_security_or_more_severe_or_after_closing_report_is_never_a_repeat(self):
        dismissed = {"status": "dismissed", "history": [{"at": 1, "status": "open"}, {"at": 5, "status": "dismissed"}]}
        resolved = {"status": "resolved", "history": [{"at": 1, "status": "open"}, {"at": 5, "status": "resolved"}]}
        again = {s: {"status": s, "history": [{"at": 1, "status": "open"}, {"at": 5, "status": s}, {"at": 9, "status": s}]} for s in ("dismissed", "resolved")}
        after = {"history": [{"at": 7, "status": "open"}]}
        for name, original, later in (("security", {}, {"kind": "security"}), ("security both", {"kind": "security"}, {"kind": "security"}),
                                      ("security behind fixed", resolved, {"kind": "security"}), ("more severe", {"severity": "low"}, {}),
                                      ("dismissed before", dismissed, after), ("fixed before", resolved, after),
                                      ("dismissed before, entry added later", again["dismissed"], after), ("fixed before, entry added later", again["resolved"], after)):
            with self.subTest(name):
                self.assertEqual(fd.repeats({"sonnet": self.store(1, **original), "opus": self.store(2, **later)}), {})
        for name, original, later in (("less severe", {}, {"severity": "low"}), ("dismissed after both were raised", dismissed, {}),
                                      ("fixed after both were raised", resolved, {}), ("fixed, no time recorded", {"status": "resolved", "history": [{"status": "resolved"}]}, after)):
            with self.subTest(name):
                self.assertEqual(list(fd.repeats({"sonnet": self.store(1, **original), "opus": self.store(2, **later)})), [("opus", "F1")])

    def test_a_finding_is_not_hidden_behind_one_that_is_itself_a_repeat(self):
        dismissed = {"status": "dismissed", "history": [{"at": 1, "status": "open"}, {"at": 5, "status": "dismissed"}]}
        stores = {"sonnet": self.store(1, **dismissed), "opus": self.store(2), "fable": self.store(7)}
        self.assertEqual(fd.repeats(stores), {("opus", "F1"): ("sonnet", "F1")})

    def test_an_inactive_reviewers_riskier_or_unfixed_finding_at_one_spot_still_counts(self):
        active = self.store(10, "Unrelated finding", path="z.py")
        for name, first, second in (("more severe", {"severity": "low"}, {"severity": "high"}), ("security", {}, {"kind": "security"}),
                                    ("first fixed before", {"status": "resolved", "history": [{"at": 1, "status": "resolved"}]}, {"history": [{"at": 4, "status": "open"}]})):
            with self.subTest(name):
                old = self.two_at_one_spot(1)
                old["findings"][0].update(dict({"severity": "high"}, **first))
                old["findings"][1].update(second)
                self.assertEqual(fd.repeats({"opus": old, "sonnet": active}), {})

    def test_a_fixed_neighbour_covers_an_inactive_reviewers_finding_only_with_matching_words(self):
        active = self.store(10, "Unrelated finding", path="z.py")
        for first, second, expected in (("Missing null check in user lookup", "Pagination skips the last row", {}),
                                        ("Dilation fills only one ring", "Dilation never grows past one pixel", {}),
                                        ("Missing null check in user lookup", "Missing null check in the user lookup path", {("opus", "F2"): ("opus", "F1")})):
            with self.subTest(second):
                items = [{"path": "a.py", "line": line, "severity": "medium", "title": title} for line, title in ((1, first), (3, second))]
                old, _ = fd.apply(empty(), {"previous": [], "new": items}, A, "medium", now=1)
                old, _ = fd.apply(old, {"previous": [{"id": "F1", "status": "resolved", "note": ""}], "new": []}, B, "medium", now=2)
                self.assertEqual(fd.repeats({"opus": old, "sonnet": active}), expected)

    def test_reports_that_differ_in_place_or_wording_or_reviewer_are_not_repeats(self):
        mine = self.store(1)
        for other in (self.store(2, line=30), self.store(2, path="b.py"), self.store(2, "Rename the helper")):
            self.assertEqual(fd.repeats({"sonnet": mine, "opus": other}), {})
        self.assertEqual(fd.repeats({"sonnet": {"findings": mine["findings"] + [dict(mine["findings"][0], id="F2", history=[{"at": 2}])]}}), {})

    def two_at_one_spot(self, at):
        store = self.store(at, "Dilation fills only one ring", path="n.cs", line=168)
        store, _ = fd.apply(store, {"previous": [], "new": [{"path": "n.cs", "line": 169, "severity": "medium", "title": "Dilation never grows past one pixel"},
                                                           {"path": "n.cs", "line": 40, "severity": "medium", "title": "Seed overflows on negative input"}]}, A, "medium", now=at + 1)
        return store

    def test_an_inactive_reviewer_repeating_itself_at_one_spot_counts_once(self):
        old, active = self.two_at_one_spot(1), self.store(10, "Unrelated finding", path="z.py")
        self.assertEqual(fd.repeats({"opus": old, "sonnet": active}), {("opus", "F2"): ("opus", "F1")})

    def test_the_active_reviewer_keeps_every_finding_at_one_spot(self):
        self.assertEqual(fd.repeats({"opus": self.two_at_one_spot(10), "sonnet": self.store(1, "Unrelated finding", path="z.py")}), {})
        self.assertEqual(fd.repeats({"opus": self.two_at_one_spot(1)}), {})

    def test_a_held_finding_is_neither_a_repeat_nor_an_original(self):
        self.assertEqual(fd.repeats({"sonnet": self.store(1, status="held", hold="Not confirmed"), "opus": self.store(2)}), {})
        self.assertEqual(fd.repeats({"sonnet": self.store(1), "opus": self.store(2, status="held", hold="Not confirmed")}), {})

    def test_a_snapshot_marks_a_repeat_and_does_not_count_it(self):
        stores = {"sonnet": self.store(1, status="resolved"), "opus": self.store(2)}
        mine, theirs = fd.snapshot(stores["sonnet"], "sonnet", fd.repeats(stores))[0], fd.snapshot(stores["opus"], "opus", fd.repeats(stores))[0]
        self.assertEqual(mine.get("repeat_of"), None)
        self.assertEqual((theirs["counts_open"], theirs["repeat_of"], theirs["status"]), (False, "sonnet:F1", "open"))
        self.assertTrue(fd.snapshot(stores["opus"])[0]["counts_open"])

    def test_the_view_of_a_saved_review_reads_the_other_reviewers_store(self):
        fd.save("o/a", 5, "sonnet", self.store(1, status="resolved"))
        fd.save("o/a", 5, "opus", self.store(2))
        view = fd.current_view({"model": "opus", "findings": []}, "o/a", 5)
        self.assertEqual((view["findings"][0]["counts_open"], view["findings"][0]["repeat_of"]), (False, "sonnet:F1"))
        self.assertIsNone(fd.current_view({"model": "sonnet", "findings": []}, "o/a", 5)["findings"][0].get("repeat_of"))


class LegacyCandidates(Base):
    def test_dismissing_parent_preserves_legacy_candidates(self):
        store, _ = fd.apply(empty(), {"previous": [], "new": [{"path": "a.py", "line": 1, "severity": "high", "title": "Missing guard"}]}, A, "low", now=1)
        store["findings"][0]["also"] = [{"path": "a.py", "line": 1, "severity": "high", "kind": "other", "title": "Missing guard", "sha": B}]
        fd.save("o/a", 1, "sonnet", store)
        fd.set_status("o/a", 1, "sonnet", "F1", "dismissed", "dev")
        saved = fd.load("o/a", 1, "sonnet")
        self.assertEqual([f["status"] for f in saved["findings"]], ["dismissed", "open"])
        self.assertEqual((saved["findings"][1]["possible_duplicate_of"], saved["findings"][1]["raised"]), ("F1", B))


class Render(unittest.TestCase):
    def store(self):
        store, _ = fd.apply(empty(), {"previous": [], "new": [
            {"path": "a.py", "line": 10, "severity": "high", "title": "Missing null check"},
            {"path": "b.py", "line": None, "severity": "medium", "title": "Unbounded retry loop"},
            {"path": "c.py", "line": 2, "severity": "medium", "title": "Leaked file handle"}]}, A, "medium", now=1)
        store, _ = fd.apply(store, {"previous": [{"id": "F1", "status": "resolved", "note": "Guarded."}, {"id": "F2", "status": "partial", "note": "Capped <b>only</b> one path."},
                                                 {"id": "F3", "status": "open", "note": ""}],
                                    "new": [{"path": "d.py", "line": 7, "severity": "high", "title": "SQL built from input"}]}, B, "medium", now=2)
        return store

    def test_prompt_section_lists_findings_and_changes(self):
        out = fd.prompt_section(self.store(), A, "diff --git a/a.py b/a.py")
        self.assertIn("F1 [resolved, high, other] a.py:10: Missing null check (raised in aaaaaaa)", out)
        self.assertIn("F2 [partial, medium, other] b.py: Unbounded retry loop", out)
        self.assertIn('<changes_since_last_review from="aaaaaaaaaaaa">\ndiff --git a/a.py b/a.py', out)
        self.assertIn("not available", fd.prompt_section(self.store(), A, None))
        self.assertIn("treat the whole diff below as changed", fd.prompt_section(self.store(), A, "x" * (fd.MAX_SINCE_DIFF + 5)))

    def test_status_markdown_shows_this_rounds_outcome(self):
        md = fd.status_markdown(self.store(), B, sanitize_comment)
        self.assertTrue(md.startswith("### Earlier findings\n"))
        self.assertIn("- **Fixed** in `bbbbbbb`: Missing null check (`a.py:10`). Guarded.", md)
        self.assertIn("- **Partly fixed**: Unbounded retry loop (`b.py`)", md)
        self.assertNotIn("<b>", md)
        self.assertIn("- **Still present**: Leaked file handle (`c.py:2`)", md)
        self.assertNotIn("SQL built", md)
        later = fd.status_markdown(self.store(), C, sanitize_comment)
        self.assertNotIn("Missing null check", later)
        self.assertEqual(fd.status_markdown(empty(), A, sanitize_comment), "")


    def test_open_finding_this_round_said_nothing_about_is_not_shown_as_still_present(self):
        store, _ = fd.apply(empty(), {"previous": [], "new": [
            {"path": "a.py", "line": 10, "severity": "high", "title": "Missing null check"},
            {"path": "b.py", "line": 4, "severity": "medium", "title": "Unbounded retry loop"},
            {"path": "c.py", "line": 2, "severity": "low", "title": "Leaked file handle"}]}, A, "medium", now=1)
        store["findings"][1]["status"] = "partial"
        # The follow-up's block only covers F3: F1 and F2 got no status this round.
        store, _ = fd.apply(store, {"previous": [{"id": "F3", "status": "partial", "note": "Closed on one path."}], "new": []}, B, "medium", now=2)
        md = fd.status_markdown(store, B, sanitize_comment)
        self.assertNotIn("Still present", md)
        self.assertNotIn("**Partly fixed**: Unbounded", md)
        self.assertIn("- **Not re-checked**: Missing null check (`a.py:10`). This review gave no status for it, so it still counts as open.", md)
        self.assertIn("- **Not re-checked**: Unbounded retry loop (`b.py:4`). This review gave no status for it, so it still counts as partly fixed.", md)
        self.assertIn("- **Partly fixed**: Leaked file handle (`c.py:2`). Closed on one path.", md)
        self.assertEqual(store["findings"][0]["status"], "open")

class WideIdentifiers(Base):
    def test_a_finding_numbered_past_9999_is_stored_read_back_and_acted_on_everywhere(self):
        store = empty()
        store["next"] = 10000
        store, added = fd.apply(store, {"previous": [], "new": [{"path": "a.py", "line": 3, "severity": "high", "kind": "correctness", "title": "Null deref"}]}, A, "low", now=1)
        self.assertEqual(added, ["F10000"])
        fd.save("o/a", 1, "sonnet", store)
        loaded = fd.load("o/a", 1, "sonnet")
        self.assertEqual((loaded["findings"][0]["id"], loaded["next"]), ("F10000", 10001))
        _, out = fd.extract(block(previous=[{"id": "f010000", "status": "fixed", "note": "ok"}]))
        self.assertEqual([(p["id"], p["status"]) for p in out["previous"]], [("F10000", "resolved")])
        marked = checklist.line("sonnet", loaded["findings"][0], sanitize_comment)
        self.assertEqual(board.UNTICKED_RE.findall(marked), [checklist.tag("sonnet", loaded["findings"][0])])
        self.assertEqual(checklist.retick(marked.replace("- [ ]", "- [x]"), "sonnet", loaded), marked)
        reason = "the caller validates this before the call"
        self.assertEqual(blocking.reasons("A-F10000: " + reason), [("A", "F10000", reason)])
        loaded, _ = fd.apply(loaded, out, B, "low", now=2)
        self.assertEqual(loaded["findings"][0]["status"], "resolved")
        self.assertEqual(fd.set_status("o/a", 1, "sonnet", "F10000", "dismissed", "sam")[0]["status"], "dismissed")


class Server(Base):
    def setUp(self):
        super().setUp()
        self.assertIs(fd.PR, pr)

    def test_set_status_dismisses_and_reopens(self):
        store, _ = fd.apply(empty(), {"previous": [], "new": [{"path": "a.py", "line": 1, "severity": "high", "title": "Bug"}]}, A, "medium")
        fd.save("o/a", 1, "sonnet", store)
        snap = fd.set_status("o/a", 1, "sonnet", "F1", "dismissed", "sam")
        self.assertEqual((snap[0]["status"], snap[0]["history"][-1]["note"]), ("dismissed", "by sam"))
        self.assertEqual(fd.load("o/a", 1, "sonnet")["findings"][0]["status"], "dismissed")
        self.assertEqual(fd.set_status("o/a", 1, "sonnet", "F1", "open", "")[0]["status"], "open")
        for bad in (("F1", "resolved"), ("../x", "open"), ("F7", "open")):
            with self.assertRaises(ValueError):
                fd.set_status("o/a", 1, "sonnet", bad[0], bad[1], "")

    def test_finding_endpoint_validates(self):
        store, _ = fd.apply(empty(), {"previous": [], "new": [{"path": "a.py", "line": 1, "severity": "high", "title": "Bug"}]}, A, "medium")
        fd.save("o/a", 2, "sonnet", store)
        code, out = pr.handle_finding({"repo": "o/a", "number": 2, "model": "sonnet", "id": "F1", "status": "dismissed", "_user": "sam"})
        self.assertEqual((code, out["findings"][0]["status"]), (200, "dismissed"))
        for bad in ({"repo": "x/y", "number": 2, "model": "sonnet"}, {"repo": "o/a", "number": True, "model": "sonnet"}, {"repo": "o/a", "number": 2, "model": "gpt"}):
            with self.assertRaises(ValueError):
                pr.handle_finding(dict(bad, id="F1", status="open"))

    def test_a_removed_reviewers_findings_can_still_be_managed(self):
        store, _ = fd.apply(empty(), {"previous": [], "new": [{"path": "a.py", "line": 1, "severity": "high", "title": "Bug"}]}, A, "medium")
        fd.save("o/a", 2, "oc_gone", store)
        code, out = pr.handle_finding({"repo": "o/a", "number": 2, "model": "oc_gone", "id": "F1", "status": "dismissed", "_user": "sam"})
        self.assertEqual((code, out["findings"][0]["status"]), (200, "dismissed"))
        with self.assertRaises(ValueError):
            pr.handle_finding({"repo": "o/a", "number": 3, "model": "oc_gone", "id": "F1", "status": "open"})

    def test_followup_job_rechecks_earlier_findings(self):
        prompts = []
        replies = iter([
            "Fix first.\n1. Null deref.\n2. Nit.\n" + block(new=[{"path": "a.py", "line": 3, "severity": "high", "title": "Null deref in load"},
                                                              {"path": "a.py", "line": 9, "severity": "low", "title": "Rename helper"}]),
            "Looks good now.\n" + block(previous=[{"id": "F1", "status": "resolved", "note": "Guarded now."}, {"id": "F2", "status": "open", "note": ""}],
                                        new=[{"path": "a.py", "line": 4, "severity": "high", "title": "Null deref in load function"},
                                             {"path": "b.py", "line": 2, "severity": "low", "title": "Typo"}])])

        def fake_gh(path, accept=None):
            if "/compare/" in path:
                return b"diff --git a/a.py b/a.py\n+guard"
            if accept and "diff" in accept:
                return b"diff --git a/a.py b/a.py\n+x"
            return json.dumps({"number": 1, "title": "T", "body": "B", "head": {"ref": "h"}, "base": {"ref": "main"}, "changed_files": 1, "additions": 1, "deletions": 0}).encode()

        def fake_claude(prompt, system, model, effort, cwd, **kw):
            prompts.append((system, prompt))
            return next(replies)

        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        pr.update_settings({"verify": False})
        with mock.patch.object(pr, "gh", fake_gh), mock.patch.object(pr, "ci_summary", lambda *a: "ci"), mock.patch.object(pr, "run_claude", fake_claude), \
                mock.patch.object(pr, "checkout", lambda *a: tmp):
            pr.run_job("o/a", 1, A, "sonnet", "medium")
            pr.run_job("o/a", 1, B, "sonnet", "medium")
        first, second = pr.load_review("o/a", 1, A, "sonnet"), pr.load_review("o/a", 1, B, "sonnet")
        self.assertNotIn(fd.TAG, first["text"])
        self.assertIsNone(first["followup"])
        self.assertIn("was reviewed before", prompts[1][0])
        self.assertIn("<earlier_findings>\nF1 [open, high, other] a.py:3: Null deref in load", prompts[1][1])
        self.assertIn("+guard", prompts[1][1])
        # The reviewer resolved F1 and, in the same round, raised it again reworded: the existing record is reopened, never silently dropped.
        self.assertEqual(second["followup"], {"since": A, "new": ["F1"]})
        self.assertEqual({f["id"]: f["status"] for f in second["findings"]}, {"F1": "open", "F2": "open"})
        self.assertNotIn("**Fixed** in `bbbbbbb`: Null deref in load", second["findings_md"])
        self.assertIn("**Still present**: Rename helper", second["findings_md"])


    def run_after_base_moved(self, parents):
        prompts, base = [], [A]

        def fake_gh(path, accept=None):
            if "/compare/" in path and not accept:
                return json.dumps({"status": "ahead", "total_commits": 1, "commits": [{"parents": [{"sha": p} for p in parents]}]}).encode()
            if accept and "diff" in accept:
                return b"diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-x\n+y\n"
            return json.dumps({"number": 1, "title": "T", "body": "B", "head": {"ref": "h"}, "base": {"ref": "main", "sha": base[0]}, "changed_files": 1, "additions": 1, "deletions": 0}).encode()

        def fake_claude(prompt, system, model, effort, cwd, **kw):
            prompts.append(prompt)
            return "Looks good.\n" + block()

        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        pr.update_settings({"verify": False})
        with mock.patch.object(pr, "gh", fake_gh), mock.patch.object(pr, "ci_summary", lambda *a: "ci"), mock.patch.object(pr, "run_claude", fake_claude), \
                mock.patch.object(pr, "checkout", lambda *a: tmp):
            pr.run_job("o/a", 1, A, "sonnet", "medium")
            base[0] = B
            pr.run_job("o/a", 1, B, "sonnet", "medium")
        self.assertEqual(pr.load_review("o/a", 1, B, "sonnet")["base_sha"], B)
        return prompts[-1]

    def test_followup_rechecks_full_diff_when_the_branch_merged_the_moved_base(self):
        self.assertIn("treat the whole diff below as changed", self.run_after_base_moved(["p1", "p2"]))

    def test_a_moved_base_alone_still_allows_a_follow_up(self):
        prompt = self.run_after_base_moved(["p1"])
        self.assertNotIn("treat the whole diff below as changed", prompt)
        self.assertIn(f"the changes since the last reviewed commit {A[:7]}", prompt)

    def followup(self, first, second, repair=None):
        """Run a first review at A and a follow-up at B with the given reviewer replies; `repair` answers the restating call (an exception
        raises). Returns (follow-up review, prompts of the restating calls)."""
        replies, repairs = iter([first, second]), []

        def fake_gh(path, accept=None):
            if "/compare/" in path:
                return b"diff --git a/a.py b/a.py\n+guard"
            if accept and "diff" in accept:
                return b"diff --git a/a.py b/a.py\n+x"
            return json.dumps({"number": 1, "title": "T", "body": "B", "head": {"ref": "h"}, "base": {"ref": "main"}, "changed_files": 1, "additions": 1, "deletions": 0}).encode()

        def fake_claude(prompt, system, model, effort, cwd, **kw):
            if system == fd.REPAIR_SYSTEM:
                repairs.append((prompt, cwd))
                if isinstance(repair, Exception):
                    raise repair
                return repair
            return next(replies)

        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        pr.update_settings({"verify": False})
        with mock.patch.object(pr, "gh", fake_gh), mock.patch.object(pr, "ci_summary", lambda *a: "ci"), mock.patch.object(pr, "run_claude", fake_claude), \
                mock.patch.object(pr, "checkout", lambda *a: tmp):
            pr.run_job("o/a", 1, A, "sonnet", "medium")
            pr.run_job("o/a", 1, B, "sonnet", "medium")
        return pr.load_review("o/a", 1, B, "sonnet"), repairs

    FIRST = "Fix first.\n1. Null deref.\n2. Leak.\n3. Names.\n" + block(new=[
        {"path": "a.py", "line": 3, "severity": "high", "title": "Null deref in load"},
        {"path": "a.py", "line": 30, "severity": "medium", "title": "File handle leaked on error"},
        {"path": "b.py", "line": 9, "severity": "medium", "title": "Worker names not scrubbed"}])
    SECOND = ("Verdict: Ship.\n- F1 (null deref) resolved: load guards it now.\n- F2 (leak) resolved: closed in finally.\n"
              "- F3 still partial.\n" + block(previous=[{"id": "F3", "status": "partial", "note": "Only ssh names are scrubbed."}]))

    def test_followup_restates_statuses_its_block_left_out(self):
        review, repairs = self.followup(self.FIRST, self.SECOND, "```" + fd.TAG + "\n" + json.dumps({"previous": [
            {"id": "F1", "status": "resolved", "note": "load guards it now."}, {"id": "F2", "status": "resolved", "note": "closed in finally."},
            {"id": "F3", "status": "open", "note": "a repair cannot change a status the block gave"}], "new": []}) + "\n```")
        self.assertEqual(len(repairs), 1)
        prompt, cwd = repairs[0]
        self.assertIsNone(cwd)
        self.assertIn("F1 (null deref) resolved", prompt)
        self.assertIn("F1 a.py:3: Null deref in load", prompt)
        self.assertNotIn("F3 b.py", prompt)
        self.assertEqual({f["id"]: f["status"] for f in review["findings"]}, {"F1": "resolved", "F2": "resolved", "F3": "partial"})
        md = review["findings_md"]
        self.assertIn("- **Fixed** in `bbbbbbb`: Null deref in load (`a.py:3`). load guards it now.", md)
        self.assertIn("- **Fixed** in `bbbbbbb`: File handle leaked on error (`a.py:30`). closed in finally.", md)
        self.assertIn("- **Partly fixed**: Worker names not scrubbed (`b.py:9`). Only ssh names are scrubbed.", md)
        self.assertNotIn("Still present", md)

    def test_followup_never_shows_unchecked_findings_as_still_present(self):
        review, repairs = self.followup(self.FIRST, self.SECOND, RuntimeError("claude failed"))
        self.assertEqual(len(repairs), 1)
        self.assertEqual({f["id"]: f["status"] for f in review["findings"]}, {"F1": "open", "F2": "open", "F3": "partial"})
        md = review["findings_md"]
        self.assertNotIn("Still present", md)
        self.assertIn("- **Not re-checked**: Null deref in load (`a.py:3`)", md)
        self.assertIn("- **Not re-checked**: File handle leaked on error (`a.py:30`)", md)

    def test_complete_block_needs_no_restating(self):
        second = "Ship.\n" + block(previous=[{"id": "F1", "status": "Fixed", "note": "Guarded."}, {"id": "F2", "status": "still present", "note": "Still leaks."},
                                               {"id": "F3", "status": "resolved", "note": "Scrubbed."}])
        review, repairs = self.followup(self.FIRST, second)
        self.assertEqual(repairs, [])
        self.assertIn("- **Fixed** in `bbbbbbb`: Null deref in load", review["findings_md"])
        self.assertIn("- **Still present**: File handle leaked on error (`a.py:30`). Still leaks.", review["findings_md"])


class Classification(unittest.TestCase):
    def test_severity_and_kind_are_read_in_any_case(self):
        text = block(new=[{"path": "a.py", "line": 1, "severity": "HIGH", "kind": "Security", "title": "SQL built from input"},
                          {"path": "b.py", "line": 1, "severity": " Medium ", "title": "Missing check"}])
        _, out = fd.extract(text)
        self.assertEqual([(n["severity"], n["kind"]) for n in out["new"]], [("high", "security"), ("medium", "other")])
        self.assertTrue(fd.listed(text))

    def test_a_missing_or_unknown_classification_is_never_read_as_lower_risk(self):
        for bad, want in (({"severity": "urgent"}, ("high", "other")), ({}, ("high", "other")), ({"severity": None}, ("high", "other")),
                          ({"severity": "low", "kind": "bug"}, ("low", "other"))):
            text = block(new=[dict({"path": "c.py", "line": 1, "title": "Something wrong"}, **bad)])
            _, out = fd.extract(text)
            self.assertEqual((out["new"][0]["severity"], out["new"][0]["kind"]), want, bad)
            self.assertFalse(fd.listed(text), bad)

    def test_uppercase_values_survive_high_only_followups(self):
        first, _ = fd.apply(empty(), {"previous": [], "new": [{"path": "a.py", "line": 1, "severity": "low", "title": "Typo in comment"}]}, A, "high", now=1)
        _, out = fd.extract(block(new=[{"path": "d.py", "line": 2, "severity": "HIGH", "kind": "Correctness", "title": "Wrong total"},
                                       {"path": "e.py", "line": 2, "title": "Missing classification entirely"}]))
        store, added = fd.apply(first, out, B, "high", now=2)
        self.assertEqual([(f["id"], f["severity"], f["kind"]) for f in store["findings"][1:]], [("F2", "high", "correctness"), ("F3", "high", "other")])
        self.assertEqual(added, ["F2", "F3"])


class Explanations(Base):
    def explained(self, **extra):
        store, _ = fd.apply(empty(), {"previous": [], "new": [dict({"path": "a.py", "line": 1, "severity": "medium", "title": "Missing check"}, **extra)]},
                            A, "medium", now=1)
        store["findings"][0]["explained"] = {"by": "kim", "reason": "the caller checks it", "url": "https://github.com/o/a/pull/1#c1", "at": 1}
        return store

    def test_a_later_review_that_keeps_the_finding_open_withdraws_the_explanation(self):
        for status in ("open", "partial"):
            store, _ = fd.apply(self.explained(), {"previous": [{"id": "F1", "status": status, "note": "The reason does not hold."}], "new": []}, B, "medium", now=2)
            f = store["findings"][0]
            self.assertNotIn("explained", f)
            self.assertEqual((f["status"], f["revoked"]), (status, ["https://github.com/o/a/pull/1#c1"]))

    def test_resolved_and_refused_acceptance_keep_the_teams_explanation(self):
        store, _ = fd.apply(self.explained(), {"previous": [{"id": "F1", "status": "resolved", "note": "Gone."}], "new": []}, B, "medium", now=2)
        self.assertIn("explained", store["findings"][0])
        store = self.explained()
        store["findings"][0]["kind"] = "security"
        store, _ = fd.apply(store, {"previous": [{"id": "F1", "status": "accepted", "note": "Fine."}], "new": []}, B, "medium", now=2,
                            replies={"F1": [{"user": "kim", "body": "ok", "url": "u"}]})
        self.assertIn("explained", store["findings"][0])

    def test_reopening_by_hand_withdraws_the_explanation(self):
        fd.save("o/a", 1, "sonnet", self.explained())
        fd.set_status("o/a", 1, "sonnet", "F1", "dismissed", "sam")
        self.assertIn("explained", fd.load("o/a", 1, "sonnet")["findings"][0])
        fd.set_status("o/a", 1, "sonnet", "F1", "open", "sam")
        f = fd.load("o/a", 1, "sonnet")["findings"][0]
        self.assertNotIn("explained", f)
        self.assertEqual(f["revoked"], ["https://github.com/o/a/pull/1#c1"])


class Unreadable(Base):
    def test_invalid_persisted_status_or_severity_blocks_gates_and_writes(self):
        import test_ready as tr
        tr.done()
        path = fd.path_for("o/a", 5, "sonnet")
        path.parent.mkdir(parents=True, exist_ok=True)
        backup = path.with_name(path.name + ".damaged")
        for field in ("status", "severity"):
            for value in ("missing", None, "unknown", False, []):
                with self.subTest(field=field, value=value):
                    finding = {"id": "F1", "status": "open", "severity": "high"}
                    if value == "missing":
                        finding.pop(field)
                    else:
                        finding[field] = value
                    content = json.dumps({"findings": [finding]})
                    path.write_text(content, encoding="utf-8")
                    backup.unlink(missing_ok=True)
                    with self.assertRaises(fd.Unreadable):
                        fd.load("o/a", 5, "sonnet")
                    with mock.patch.object(pr, "gh", side_effect=AssertionError("invalid local state must stop first")):
                        self.assertEqual(blocking.check(tr.row(), "high")[0], "pending")
                        self.assertEqual(pr.ready.evaluate(tr.row(), "none")["state"], "not_ready")
                    with self.assertRaises(fd.Unreadable):
                        fd.save("o/a", 5, "sonnet", empty())
                    self.assertEqual(path.read_text(encoding="utf-8"), content)
                    self.assertEqual(backup.read_text(encoding="utf-8"), content)

    def test_supported_legacy_records_keep_optional_fields_optional(self):
        path = fd.path_for("o/a", 5, "sonnet")
        path.parent.mkdir(parents=True, exist_ok=True)
        for status in fd.STATUSES:
            for severity in fd.SEVERITIES:
                finding = {"id": "F1", "status": status, "severity": severity}
                path.write_text(json.dumps({"findings": [finding]}), encoding="utf-8")
                self.assertEqual(fd.load("o/a", 5, "sonnet")["findings"], [finding])

    def test_new_invalid_finding_records_cannot_be_saved(self):
        path = fd.path_for("o/a", 5, "sonnet")
        fd.save("o/a", 5, "sonnet", empty())
        before = path.read_bytes()
        for finding in ({"id": "F1", "status": "open"}, {"id": "F1", "severity": "high"}):
            with self.assertRaises(ValueError):
                fd.save("o/a", 5, "sonnet", dict(empty(), findings=[finding]))
            self.assertEqual(path.read_bytes(), before)

    def test_an_absent_store_is_empty_but_a_damaged_one_is_refused_and_kept(self):
        self.assertEqual(fd.load("o/a", 9, "sonnet")["findings"], [])
        path = fd.path_for("o/a", 9, "sonnet")
        backup = path.with_name(path.name + ".damaged")
        path.parent.mkdir(parents=True, exist_ok=True)
        for content in ("{broken", "", "[]", "{}", '{"findings": "x"}', '{"findings": [1]}', '{"findings": [{"id": "X9"}]}', '{"findings": [], "next": "abc"}'):
            path.write_text(content, encoding="utf-8")
            backup.unlink(missing_ok=True)
            with self.assertRaises(fd.Unreadable, msg=content):
                fd.load("o/a", 9, "sonnet")
            self.assertEqual(path.read_text(encoding="utf-8"), content)
            self.assertEqual(backup.read_text(encoding="utf-8"), content)

    def test_a_read_error_on_an_existing_store_is_not_an_empty_store(self):
        fd.save("o/a", 9, "sonnet", empty())
        with mock.patch.object(Path, "read_text", side_effect=PermissionError("denied")):
            with self.assertRaises(fd.Unreadable):
                fd.load("o/a", 9, "sonnet")
        self.assertEqual(fd.load("o/a", 9, "sonnet")["findings"], [])

    def test_a_review_stops_instead_of_overwriting_a_damaged_store(self):
        path = fd.path_for("o/a", 1, "sonnet")
        path.parent.mkdir(parents=True, exist_ok=True)

        def fake_gh(path, accept=None):
            if accept and "diff" in accept:
                return b"diff --git a/a.py b/a.py\n+x"
            return json.dumps({"number": 1, "title": "T", "body": "B", "head": {"ref": "h"}, "base": {"ref": "main"}, "changed_files": 1, "additions": 1, "deletions": 0}).encode()
        for content in ("{broken", json.dumps({"findings": [{"id": "F1", "severity": "high"}]}),
                        json.dumps({"findings": [{"id": "F1", "status": "open", "severity": "unknown"}]})):
            path.write_text(content, encoding="utf-8")
            with mock.patch.object(pr, "gh", fake_gh), mock.patch.object(pr, "ci_summary", lambda *a: "ci"), \
                    mock.patch.object(pr, "run_claude", side_effect=AssertionError("the reviewer must not run")):
                with self.assertRaises(fd.Unreadable):
                    pr.run_job("o/a", 1, A, "sonnet", "medium")
            self.assertEqual(path.read_text(encoding="utf-8"), content)

    def test_a_conflict_without_the_active_store_is_still_detected(self):
        path = fd.path_for("o/a", 3, "sonnet")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.with_name(path.name + ".case-conflict2").write_text("{}", encoding="utf-8")
        self.assertEqual(fd.stored_models("o/a", 3), ["sonnet"])
        with self.assertRaisesRegex(fd.Unreadable, "conflicting case-variant"):
            fd.load("o/a", 3, "sonnet")

    def test_stored_models_lists_every_reviewer_with_a_store(self):
        for model in ("sonnet", "oc_gone"):
            fd.save("o/a", 3, model, empty())
        fd.save("o/a", 30, "opus", empty())
        self.assertEqual(fd.stored_models("o/a", 3), ["oc_gone", "sonnet"])
        self.assertEqual(fd.stored_models("o/a", 4), [])


class FollowupUnchangedFilter(unittest.TestCase):
    def test_drops_only_unchanged_medium_and_low_on_followup(self):
        changed = {"a.py": [(20, 30)]}
        store = {"findings": [{"id": "F1", "status": "resolved", "path": "old.py", "line": 50, "severity": "medium", "kind": "correctness", "title": "Missing null guard on load"}]}
        items = [
            {"path": "a.py", "line": 25, "severity": "medium", "kind": "correctness", "title": "Bug in changed hunk"},
            {"path": "a.py", "line": 38, "severity": "medium", "kind": "correctness", "title": "Bug near changed hunk"},
            {"path": "a.py", "line": 120, "severity": "medium", "kind": "maintainability", "title": "Nitpick far from changed hunk"},
            {"path": "other.py", "line": 10, "severity": "medium", "kind": "maintainability", "title": "Nitpick in untouched file"},
            {"path": "other.py", "line": 15, "severity": "low", "kind": "style", "title": "Low nitpick in untouched file"},
            {"path": "other.py", "line": 20, "severity": "high", "kind": "correctness", "title": "High bug in untouched file"},
            {"path": "other.py", "line": 25, "severity": "medium", "kind": "security", "title": "Security bug in untouched file"},
            {"path": "old.py", "line": 50, "severity": "medium", "kind": "correctness", "title": "Missing null guard on load"},
        ]
        dropped = fd.unchanged_followup_drops(items, changed, store)
        self.assertEqual([d["title"] for d in dropped], [
            "Nitpick far from changed hunk",
            "Nitpick in untouched file",
            "Low nitpick in untouched file",
        ])

    def test_followup_instructions_forbid_reauditing_unchanged_lines(self):
        text = fd.followup_instructions("medium")
        self.assertIn("Do not re-audit unchanged lines", text)


if __name__ == "__main__":
    unittest.main()
