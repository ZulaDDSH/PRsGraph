import itertools
import json
import shutil
import tempfile
import threading
import time
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from test_pr_review import Base  # sets REPOS before pr_review is imported
import diffplan
import findings as fd
import freshness
import grading as gr
import history
import merged
import pr_review as pr
import progress
import reviewer
import suggestions

SHA = "a" * 40
NEW = "b" * 40
DIFF = ("diff --git a/src/a.py b/src/a.py\n--- a/src/a.py\n+++ b/src/a.py\n@@ -1,3 +1,4 @@\n def load(user):\n-    return db.get(user)\n"
        "+    row = db.get(user)\n+    return row.name\n # end\n")


def item(path="src/a.py", line=3, severity="medium", title="Null deref when row is missing", kind="other"):
    return {"path": path, "line": line, "severity": severity, "kind": kind, "title": title}


def draft_text(new=(), previous=(), suggestion_items=()):
    text = "Review.\n```" + fd.TAG + "\n" + json.dumps({"previous": list(previous), "new": list(new)}) + "\n```\n"
    if suggestion_items:
        text += "```" + suggestions.TAG + "\n" + json.dumps(list(suggestion_items)) + "\n```\n"
    return text


class JobCase(Base):
    MODELS = {"oc_kimi": "kimi-k3"}

    def setUp(self):
        super().setUp()
        self.calls = []

    def meta(self, head=SHA, **extra):
        return dict({"number": 1, "title": "T", "body": "B", "head": {"ref": "h", "sha": head}, "base": {"ref": "main", "sha": "c" * 40}, "changed_files": 1,
                     "additions": 2, "deletions": 1}, **extra)

    def run_job(self, model="oc_kimi", draft="", answer="{}", settings=None, sha=SHA, work=True, diff=DIFF, claude=None, gh=None, trace=False, started=None):
        def fake_gh(path, accept=None):
            if accept and "diff" in accept:
                return diff.encode()
            return json.dumps(self.meta(sha)).encode()

        def fake_claude(prompt, system, name, effort, cwd, **kw):
            self.calls.append({"model": name, "cwd": cwd, "system": system, "prompt": prompt, **kw})
            if claude:
                return claude(prompt, system, name, effort, cwd, **kw)
            return draft if name == model else answer
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        (tmp / "src").mkdir()
        (tmp / "src" / "a.py").write_text("def load(user):\n    row = db.get(user)\n    return row.name\n")
        pr.update_settings(dict({"verify": True}, **(settings or {})))
        with mock.patch.object(pr, "OPENCODE_MODELS", self.MODELS), mock.patch.object(pr, "gh", gh or fake_gh), mock.patch.object(pr, "ci_summary", lambda *a: "ci"), \
                mock.patch.object(pr, "run_claude", fake_claude), mock.patch.object(pr, "checkout", lambda *a: tmp if work else None), \
                mock.patch.object(pr, "MODELS", pr.MODELS + tuple(self.MODELS)), mock.patch.object(reviewer, "prose_agrees", return_value=True):
            try:
                if trace:
                    progress.begin(model, "medium")
                pr.run_job("o/a", 1, sha, model, "medium")
            finally:
                if trace:
                    progress.end()
        return pr.load_review("o/a", 1, sha, model)


class SecondCheckKeepsOutputConsistent(JobCase):
    def test_suggestions_keep_the_saved_identity_of_a_finding_without_a_line(self):
        edits = [{"finding": 1, "path": "src/a.py", "start_line": line, "end_line": line, "replacement": "fix()", "note": "n"} for line in (2, 3)]
        draft = draft_text([item(line=None, title="Missing guard")], suggestion_items=edits).replace("Review.\n", "Fix first\n1. **Missing guard** (`src/a.py`).\n", 1)
        review = self.run_job(draft=draft, settings={"verify": False})
        self.assertEqual([s.get("finding_id") for s in review["suggestions"]], ["F1", "F1"])
        self.assertTrue(all("_finding_id" not in s for s in review["suggestions"]))

    def test_a_globally_assigned_second_choice_does_not_get_a_finding_identity(self):
        items = [item(line=2, title="First bug"), item(line=3, title="Second bug")]
        edits = [{"finding": n, "path": "src/a.py", "start_line": n + 1, "end_line": n + 1, "replacement": "fix()", "note": "n"} for n in (1, 2)]
        draft = draft_text(items, suggestion_items=edits).replace("Review.\n", "Fix first\n1. **First bug** (`src/a.py:2`).\n2. **Second bug** (`src/a.py:3`).\n", 1)
        def score(entry, finding):
            first_entry = "First bug" in " ".join(entry["lines"])
            first_finding = finding["title"] == "First bug"
            return (2 if first_finding else 1) if first_entry else (3 if first_finding else 0.1)
        with mock.patch.object(reviewer.prose, "score", side_effect=score):
            review = self.run_job(draft=draft, settings={"verify": False})
        self.assertIsNone(review["suggestions"][0].get("finding_id"))
        self.assertEqual(review["suggestions"][1].get("finding_id"), "F1")

    def test_a_hint_for_one_finding_does_not_allow_passed_over_for_another(self):
        items = [item(title="Null deref when row is missing"), item(line=21, title="Off by one in loop")]
        answer = json.dumps({"verdicts": [{"n": 1, "verdict": "passed_over"}, {"n": 2, "verdict": "passed_over"}]})
        hinted = lambda picked: ("\n<past_feedback>\nFinding 1 (src/a.py: x) resembles findings the team passed over\n</past_feedback>\n", {1})
        diff = DIFF + "@@ -20,2 +21,2 @@\n-    pass\n+    return 1\n"
        with mock.patch.object(pr, "run_claude", return_value=answer):
            grade = gr.run_check(items, None, diff, "sonnet", {"check_min_severity": "low", "claude_cap": 0}, "o/a", hints=hinted, protected=lambda i: False)
        self.assertEqual([r["verdict"] for r in grade["items"]], [gr.PASSED, "unverified"])
        self.assertIn("no past feedback or local prediction named", grade["items"][1]["reason"])

    def test_dropped_findings_take_their_suggestions_with_them(self):
        found = [{"path": "src/a.py", "start_line": 3, "end_line": 3, "replacement": "x", "finding": 1},
                 {"path": "src/a.py", "start_line": 21, "end_line": 22, "replacement": "y", "finding": 2},
                 {"path": "src/b.py", "start_line": 3, "end_line": 3, "replacement": "z", "finding": 3}]
        rows = [dict(item(), verdict="wrong"), dict(item(line=22), verdict="confirmed"), dict(item(path="src/b.py"), verdict="unverified"), dict(item(line=30), verdict=gr.PASSED)]
        self.assertEqual([s["finding"] for s in reviewer.keep_suggestions(found, rows)], [2, 3])

    def test_a_job_publishes_no_suggestion_for_a_finding_the_check_called_wrong(self):
        text = draft_text([item(line=3), item(line=1, title="Missing docstring")], suggestion_items=[
            {"finding": 1, "path": "src/a.py", "start_line": 3, "end_line": 3, "replacement": "    return row.name or ''", "note": "n"},
            {"finding": 2, "path": "src/a.py", "start_line": 1, "end_line": 1, "replacement": "def load(user):  # x", "note": "n"}])
        text = text.replace("Review.\n", "Fix first\n1. **Null deref when row is missing** (`src/a.py:3`).\n2. **Missing docstring** (`src/a.py:1`).\n", 1)
        answer = json.dumps({"verdicts": [{"n": 1, "verdict": "wrong", "reason": "row is checked"}, {"n": 2, "verdict": "confirmed"}]})
        review = self.run_job(draft=text, answer=answer, settings={"check_min_severity": "low"})
        self.assertEqual([s["finding"] for s in review["suggestions"]], [2])
        self.assertEqual([f["title"] for f in review["findings"]], ["Missing docstring"])

    def test_nearby_confirmed_finding_does_not_keep_rejected_findings_suggestion(self):
        findings = [item(line=3, title="Missing guard"), item(line=6, title="Incorrect return")]
        edits = [{"finding": 1, "path": "src/a.py", "start_line": 4, "end_line": 4, "replacement": "bad()", "note": "n"},
                 {"finding": 2, "path": "src/a.py", "start_line": 6, "end_line": 6, "replacement": "good()", "note": "n"}]
        answer = json.dumps({"verdicts": [{"n": 1, "verdict": "wrong", "reason": "already guarded"}, {"n": 2, "verdict": "confirmed"}]})
        draft = draft_text(findings, suggestion_items=edits).replace("Review.\n", "Fix first\n1. **Missing guard** (`src/a.py:3`).\n2. **Incorrect return** (`src/a.py:6`).\n", 1)
        review = self.run_job(draft=draft, answer=answer,
                              settings={"check_min_severity": "low", "check_strictness": "lenient"})
        self.assertEqual([s["finding"] for s in review["suggestions"]], [2])
        self.assertNotIn("_finding_id", review["suggestions"][0])

    def test_unmatched_suggestion_number_is_not_assigned_by_block_position(self):
        answer = json.dumps({"verdicts": [{"n": 1, "verdict": "confirmed"}]})
        edit = {"finding": 1, "path": "src/a.py", "start_line": 3, "end_line": 3, "replacement": "fix()", "note": "n"}
        review = self.run_job(draft=draft_text([item()], suggestion_items=[edit]), answer=answer,
                              settings={"check_min_severity": "low", "check_strictness": "lenient"})
        self.assertEqual(review["suggestions"], [])

    def test_suggestion_number_follows_review_prose_when_findings_block_is_reordered(self):
        first, second = item(line=3, title="Missing guard"), item(line=6, title="Incorrect return")
        edits = [{"finding": 1, "path": "src/a.py", "start_line": 4, "end_line": 4, "replacement": "bad()", "note": "n"},
                 {"finding": 2, "path": "src/a.py", "start_line": 6, "end_line": 6, "replacement": "good()", "note": "n"}]
        draft = draft_text([second, first], suggestion_items=edits).replace("Review.\n", "Fix first\n1. **Missing guard** (`src/a.py:3`).\n2. **Incorrect return** (`src/a.py:6`).\n", 1)
        answer = json.dumps({"verdicts": [{"n": 1, "verdict": "confirmed"}, {"n": 2, "verdict": "wrong", "reason": "already guarded"}]})
        review = self.run_job(draft=draft, answer=answer, settings={"check_min_severity": "low", "check_strictness": "lenient"})
        self.assertEqual([s["finding"] for s in review["suggestions"]], [2])

    def test_part_local_suggestion_numbers_follow_their_own_finding(self):
        diff = DIFF + DIFF.replace("src/a.py", "src/b.py")
        def claude(prompt, system, name, effort, cwd, **kwargs):
            if name == "oc_kimi" and "<diff scope" not in prompt:
                return "Merged"
            if name == "oc_kimi":
                path = "src/b.py" if "+++ b/src/b.py" in prompt.split("<diff scope")[1] else "src/a.py"
                edit = {"finding": 1, "path": path, "start_line": 3, "end_line": 3, "replacement": "fix()", "note": "n"}
                return draft_text([item(path=path, title="Bug in " + path)], suggestion_items=[edit]).replace("Review.\n", f"Fix first\n1. **Bug in {path}** (`{path}:3`).\n", 1)
            return json.dumps({"verdicts": [{"n": 1, "verdict": "wrong", "reason": "already fixed"}, {"n": 2, "verdict": "confirmed"}]})
        with mock.patch.object(reviewer, "OPENCODE_PART_CHARS", len(DIFF) + 50):
            review = self.run_job(claude=claude, diff=diff, settings={"check_min_severity": "low", "check_strictness": "lenient"})
        self.assertEqual([s["path"] for s in review["suggestions"]], ["src/b.py"])

    def test_parts_share_one_usage_count(self):
        pr.usage_begin()
        self.addCleanup(pr.usage_end)

        def run(i):
            pr.usage_add("oc_kimi" if i % 2 else "sonnet", {"input_tokens": 100 * (i + 1)})
            return i
        with mock.patch.object(pr, "OPENCODE_MODELS", self.MODELS):
            self.assertEqual(reviewer.run_parts(4, run, 4, None, pr.usage_share()), [0, 1, 2, 3])
        usage = pr.usage_end()
        pr.usage_begin()
        self.assertEqual((usage["claude"]["total"], usage["claude"]["calls"], usage["opencode"]["total"], usage["opencode"]["calls"]), (400, 2, 600, 2))

    def test_failed_later_part_stops_queued_work_and_drains_active_part(self):
        started, detected, release = threading.Event(), threading.Event(), threading.Event()
        calls, errors = [], []
        real_wait = reviewer.wait
        def observed_wait(*args, **kwargs):
            done, remaining = real_wait(*args, **kwargs)
            if any(f.exception() for f in done):
                detected.set()
            return done, remaining
        def run(index):
            calls.append(index)
            if index == 0:
                started.set()
                release.wait(10)
                return "done"
            if index == 1:
                started.wait(10)
                raise ValueError("part failed")
            return "should not start"
        def review():
            try:
                reviewer.run_parts(5, run, 2)
            except ValueError as exc:
                errors.append(str(exc))
        thread = threading.Thread(target=review)
        with mock.patch.object(reviewer, "wait", observed_wait):
            thread.start()
            self.assertTrue(detected.wait(10))
            self.assertTrue(thread.is_alive())
            release.set()
            thread.join(10)
        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, ["part failed"])
        self.assertEqual(sorted(calls), [0, 1])

    def test_concurrent_parts_cannot_pass_the_claude_cap_together(self):
        audits, lock = [], threading.Lock()

        def claude(prompt, system, name, effort, cwd, **kw):
            if name == "sonnet":
                with lock:
                    audits.append(1)
                time.sleep(0.15)
            pr.usage_add(name, {"input_tokens": 600})
            return "text"
        pr.usage_begin()
        shared = pr.usage_share()
        self.addCleanup(pr.usage_end)
        with mock.patch.object(pr, "OPENCODE_MODELS", self.MODELS), mock.patch.object(pr, "run_claude", claude), \
                mock.patch.object(pr, "load_settings", lambda: {"verify": True, "claude_cap": 1000}), \
                mock.patch.object(gr, "AUDIT_CALL_TOKENS", 0), mock.patch.object(gr, "check_reserve", lambda strict: 0):
            reviewer.run_parts(3, lambda i: reviewer.review_part("p", "o/a", "oc_kimi", "medium", "/w", audit="sonnet"), 3, None, shared)
        self.assertEqual(len(audits), 2)
        self.assertEqual(pr.claude_tokens_used(), 1200)


class SeverityOrderedCheck(unittest.TestCase):
    def test_a_long_item_does_not_keep_smaller_later_items_out_of_the_check(self):
        items = [item(severity="high"), item(severity="medium", title="x" * 6000), item(severity="medium", title="Short")]
        one = len(gr.check_prompt(items[:1], None, DIFF, None)[0])
        budget = gr.RESERVED_TOKENS + (one * 2) // gr.CHARS_PER_TOKEN
        prompt, fitted = gr.check_prompt(items, None, DIFF, budget)
        self.assertEqual(fitted, [0, 2])
        self.assertIn('<finding n="3"', prompt)
        self.assertNotIn("xxxx", prompt)

    def test_the_budget_goes_to_the_most_severe_finding_first(self):
        items = [item(severity="medium", title="Earlier medium"), item(severity="high", title="Later high")]
        one = len(gr.check_prompt(items[:1], None, DIFF, None)[0])
        settings = {"check_min_severity": "low", "claude_cap": gr.RESERVED_TOKENS + one // gr.CHARS_PER_TOKEN + 20}
        answer = json.dumps({"verdicts": [{"n": 1, "verdict": "confirmed"}]})
        with mock.patch.object(pr, "run_claude", return_value=answer) as run:
            grade = gr.run_check(items, None, DIFF, "sonnet", settings, "o/a")
        self.assertIn("Later high", run.call_args[0][0])
        self.assertNotIn("Earlier medium", run.call_args[0][0])
        self.assertEqual([r["verdict"] for r in grade["items"]], [None, "confirmed"])
        self.assertIn("token cap", grade["items"][0]["reason"])


class UnauditedParts(JobCase):
    AUDIT_SHA = "0000000a" + "0" * 32

    def test_a_part_whose_audit_failed_gets_the_normal_check(self):
        diff = DIFF + DIFF.replace("src/a.py", "src/b.py")
        grade_block = "\n```" + gr.TAG + "\n" + json.dumps({"score": 8, "confirmed": 1, "dropped": 0, "unverified": 0, "reasoning": "strong", "summary": "ok"}) + "\n```\n"

        def claude(prompt, system, name, effort, cwd, **kw):
            if name == "oc_kimi" and "<diff scope" not in prompt:
                return "Merged"
            if name == "oc_kimi":
                path = "src/b.py" if "+++ b/src/b.py" in prompt.split("<diff scope")[1] else "src/a.py"
                return draft_text([item(path=path, title=f"Problem in {path}")])
            if "This is an audit" in system:
                if "+++ b/src/b.py" in prompt.split("<diff scope")[1].split("</diff>")[0]:
                    raise RuntimeError("audit crashed")
                return "Audited review" + grade_block
            return json.dumps({"verdicts": [{"n": 1, "verdict": "confirmed"}]})
        with mock.patch.object(reviewer, "OPENCODE_PART_CHARS", len(DIFF) + 50):
            review = self.run_job(claude=claude, settings={"audit_every": 5, "claude_cap": 250_000}, sha=self.AUDIT_SHA, diff=diff)
        checks = [c for c in self.calls if "You check findings" in c["system"]]
        self.assertEqual(len(checks), 1)
        self.assertIn("Problem in src/b.py", checks[0]["prompt"])
        self.assertNotIn("Problem in src/a.py", checks[0]["prompt"])
        self.assertEqual((review["grade"]["mode"], review["grade"]["unaudited_parts"]), ("audit", 1))
        self.assertIn("### Second check", review["text"])


    def test_a_missing_audit_grade_falls_back_for_only_that_part(self):
        self.assert_invalid_audit_fallback("")

    def test_score_only_audit_falls_back_for_only_that_part(self):
        self.assert_invalid_audit_fallback("\n```" + gr.TAG + "\n" + json.dumps({"score": 8}) + "\n```")

    def test_malformed_audit_counts_fall_back_for_only_that_part(self):
        self.assert_invalid_audit_fallback("\n```" + gr.TAG + "\n" + json.dumps({"score": 8, "confirmed": 1, "dropped": False, "unverified": 0}) + "\n```")

    def assert_invalid_audit_fallback(self, invalid):
        diff = DIFF + DIFF.replace("src/a.py", "src/b.py")
        grade = "\n```" + gr.TAG + "\n" + json.dumps({"score": 8, "confirmed": 1, "dropped": 0, "unverified": 0, "reasoning": "strong", "summary": "ok"}) + "\n```\n"
        def claude(prompt, system, name, effort, cwd, **kw):
            if name == "oc_kimi" and "<diff scope" not in prompt:
                return "Merged"
            if name == "oc_kimi":
                path = "src/b.py" if "+++ b/src/b.py" in prompt.split("<diff scope")[1] else "src/a.py"
                return draft_text([item(path=path, title=f"Problem in {path}")])
            if "This is an audit" in system:
                return "Audited review" + (invalid if "+++ b/src/b.py" in prompt.split("<diff scope")[1].split("</diff>")[0] else grade)
            return json.dumps({"verdicts": [{"n": 1, "verdict": "confirmed"}]})
        with mock.patch.object(reviewer, "OPENCODE_PART_CHARS", len(DIFF) + 50):
            review = self.run_job(claude=claude, settings={"audit_every": 5, "claude_cap": 250_000}, sha=self.AUDIT_SHA, diff=diff)
        checks = [c for c in self.calls if "You check findings" in c["system"]]
        self.assertEqual(len(checks), 1)
        self.assertIn("Problem in src/b.py", checks[0]["prompt"])
        self.assertNotIn("Problem in src/a.py", checks[0]["prompt"])
        self.assertEqual((review["grade"]["mode"], review["grade"]["unaudited_parts"]), ("audit", 1))



class LessonUseAfterReview(JobCase):
    def test_failed_review_does_not_count_lesson_use_but_success_does(self):
        import learning
        learning.add_lesson("o/a", "Check for missing rows", "sam")
        def fail(*args, **kwargs):
            raise RuntimeError("model unavailable")
        with mock.patch.object(learning, "fetch_rules", return_value=""):
            with self.assertRaisesRegex(RuntimeError, "model unavailable"):
                self.run_job(claude=fail, settings={"verify": False})
            item = learning.load()["items"][0]
            self.assertEqual((item["used"], item["last_used"]), (0, None))
            self.run_job(draft=draft_text(), settings={"verify": False})
        item = learning.load()["items"][0]
        self.assertEqual(item["used"], 1)
        self.assertIsNotNone(item["last_used"])



class GradeRecovery(JobCase):
    def test_two_ungraded_reruns_recover_pending_removal_before_replacing_review(self):
        answer = json.dumps({"verdicts": [{"n": 1, "verdict": "confirmed"}]})
        graded = self.run_job(draft=draft_text([item()]), answer=answer,
                              settings={"check_min_severity": "low", "check_strictness": "lenient"})
        self.assertTrue(graded["grade"])
        self.assertEqual(len(gr.entries()), 1)
        path = reviewer.grade_pending_path("o/a", 1, SHA, "oc_kimi")
        with mock.patch.object(gr, "record_ungraded", side_effect=OSError("disk full")):
            ungraded = self.run_job(draft=draft_text(), settings={"verify": False})
            self.assertIsNone(ungraded["grade"])
            note = pr.read_json(path)
            self.assertEqual(note["attempt"], ungraded["grade_attempt"])
            before = fd.load("o/a", 1, "oc_kimi")
            with self.assertRaisesRegex(OSError, "disk full"):
                self.run_job(draft=draft_text(), settings={"verify": False})
            self.assertEqual(pr.load_review("o/a", 1, SHA, "oc_kimi"), ungraded)
            self.assertEqual(pr.read_json(path), note)
            self.assertEqual(fd.load("o/a", 1, "oc_kimi"), before)
        replacement = self.run_job(draft=draft_text(), settings={"verify": False})
        self.assertIsNone(replacement["grade"])
        self.assertIsNone(replacement["grade_attempt"])
        self.assertFalse(path.exists())
        self.assertEqual(gr.entries(), [])
        history = gr.path().read_text(encoding="utf-8")
        self.assertEqual(sum(json.loads(line).get("attempt") == note["attempt"] for line in history.splitlines()), 1)
        reviewer.recover_grades()
        self.assertEqual(gr.path().read_text(encoding="utf-8"), history)

    def test_failed_grade_write_is_retried_from_the_saved_review(self):
        answer = json.dumps({"verdicts": [{"n": 1, "verdict": "confirmed"}]})
        with mock.patch.object(gr, "record", side_effect=OSError("disk full")):
            review = self.run_job(draft=draft_text([item()]), answer=answer, settings={"check_min_severity": "low", "check_strictness": "lenient"})
        self.assertEqual(review["state"], "done")
        pending = reviewer.grade_pending_path("o/a", 1, SHA, "oc_kimi")
        self.assertTrue(pending.exists())
        reviewer.recover_grades()
        self.assertFalse(pending.exists())
        self.assertEqual(len(gr.entries()), 1)
        self.assertEqual(gr.entries()[0]["confirmed"], 1)

    def test_partial_grade_log_entry_does_not_hide_a_retried_record(self):
        gr.path().parent.mkdir(parents=True, exist_ok=True)
        gr.path().write_text('{"truncated":', encoding="utf-8")
        answer = json.dumps({"verdicts": [{"n": 1, "verdict": "confirmed"}]})
        self.run_job(draft=draft_text([item()]), answer=answer, settings={"check_min_severity": "low", "check_strictness": "lenient"})
        self.assertEqual(len(gr.entries()), 1)
        self.assertEqual(gr.entries()[0]["confirmed"], 1)

    def test_a_retried_grade_attempt_is_not_appended_twice(self):
        answer = json.dumps({"verdicts": [{"n": 1, "verdict": "confirmed"}]})
        with mock.patch.object(gr, "record", side_effect=OSError("disk full")):
            self.run_job(draft=draft_text([item()]), answer=answer, settings={"check_min_severity": "low", "check_strictness": "lenient"})
        path = reviewer.grade_pending_path("o/a", 1, SHA, "oc_kimi")
        note = pr.read_json(path)
        reviewer.recover_grade(path)
        pr.write_json(path, note)
        reviewer.recover_grade(path)
        self.assertEqual(len(gr.path().read_text(encoding="utf-8").splitlines()), 1)

    def test_an_old_journal_does_not_grade_a_replacement_with_the_same_start_time(self):
        path = reviewer.grade_pending_path("o/a", 1, SHA, "oc_kimi")
        pr.save_review("o/a", 1, SHA, "oc_kimi", {"state": "done", "started": 100, "grade_attempt": "new"})
        pr.write_json(path, {"repo": "o/a", "number": 1, "sha": SHA, "model": "oc_kimi", "started": 100, "attempt": "old", "grade": None})
        reviewer.recover_grade(path)
        self.assertFalse(path.exists())
        self.assertEqual(gr.entries(), [])

    def test_a_journal_without_its_saved_attempt_is_discarded(self):
        path = reviewer.grade_pending_path("o/a", 1, SHA, "oc_kimi")
        pr.write_json(path, {"repo": "o/a", "number": 1, "sha": SHA, "model": "oc_kimi", "started": 100, "attempt": "old", "grade": None})
        reviewer.recover_grades()
        self.assertFalse(path.exists())
        self.assertEqual(gr.entries(), [])



class FailedRerun(Base):
    def test_a_failed_rerun_keeps_the_successful_review_and_its_comment_for_the_next_head(self):
        from test_pr_review import put, SHA as SHA1
        url = "https://github.com/o/a/pull/1#issuecomment-55"
        put("sonnet", 100, posted={"url": url, "at": 1})
        with mock.patch.object(pr, "run_job", side_effect=RuntimeError("claude failed")):
            pr.process_job(("o/a", 1, SHA1, "sonnet", "low"))
        saved = pr.load_review("o/a", 1, SHA1, "sonnet")
        self.assertEqual((saved["state"], saved["posted"]["url"], saved["rerun_failure"]["error"]), ("done", url, "claude failed"))
        self.assertEqual(pr.freshness.info({"repo": "o/a", "number": 1, "sha": SHA1})["state"], "current")
        comment = {"body": "<!-- pr-review:A -->\n### Automated review\n_Commit `" + SHA1[:7] + "`_\n\nText", "user": {"login": "bot"}}
        writes = []
        gh = lambda path, accept=None: json.dumps(comment).encode()
        with mock.patch.object(pr, "gh", gh), mock.patch.object(pr, "gh_write", lambda *a: writes.append(a)), mock.patch.object(pr, "bot_login", lambda: "bot"):
            pr.freshness.mark_outdated({"repo": "o/a", "number": 1, "sha": NEW})
        self.assertEqual(len(writes), 1)
        self.assertIn(pr.freshness.OUTDATED_NOTE, writes[0][2]["body"])

    def test_a_failure_with_no_earlier_success_is_still_saved_as_failed(self):
        from test_pr_review import SHA as SHA1
        with mock.patch.object(pr, "run_job", side_effect=RuntimeError("claude failed")):
            pr.process_job(("o/a", 1, SHA1, "sonnet", "low"))
        self.assertEqual(pr.load_review("o/a", 1, SHA1, "sonnet")["state"], "failed")

    def test_a_later_success_replaces_the_rerun_note(self):
        from test_pr_review import put, SHA as SHA1
        put("sonnet", 100, rerun_failure={"error": "x", "finished": 1})
        put("sonnet", 200)
        self.assertNotIn("rerun_failure", pr.load_review("o/a", 1, SHA1, "sonnet"))


class CancellationIsAtomic(JobCase):
    KEY = ("o/a", 5, "a" * 40, "opus")

    def setUp(self):
        super().setUp()
        pr.RUNNING.clear()
        pr.QUEUE.clear()
        pr.CANCELLED.clear()
        self.addCleanup(pr.CANCELLED.clear)

    def test_the_worker_checks_the_cancel_marker_and_starts_the_review_under_one_lock(self):
        pr.RUNNING[self.KEY] = {"state": "queued"}
        pr.QUEUE.append(self.KEY)
        held, real = [], progress.begin
        with mock.patch.object(pr.progress, "begin", lambda *a: held.append(pr.RUN_LOCK.locked()) or real(*a)), mock.patch.object(pr, "run_job"):
            pr.process_job(self.KEY + ("high",))
        self.assertEqual(held, [True])

    def test_a_queued_review_is_taken_out_of_the_worker_queue(self):
        prs = [{"repo": "o/a", "number": 1, "sha": SHA}]
        self.assertEqual(pr.queue_pr("o/a", 1, "sonnet", "low", prs), (SHA, True))
        self.assertEqual(pr.JOBS.qsize(), 1)
        self.assertEqual(pr.cancel_review("o/a", 1), 1)
        self.assertEqual((pr.JOBS.qsize(), len(pr.CANCELLED), len(pr.QUEUE)), (0, 0, 0))
        for _ in range(5):
            pr.queue_pr("o/a", 1, "sonnet", "low", prs)
            pr.cancel_review("o/a", 1)
        self.assertEqual(pr.JOBS.qsize(), 0)

    def test_a_review_of_a_pull_request_with_failing_ci_needs_confirmation(self):
        prs = [{"repo": "o/a", "number": 1, "sha": SHA, "checks": "failure"}]
        with self.assertRaises(pr.CIFailed):
            pr.queue_pr("o/a", 1, "sonnet", "low", prs)
        self.assertEqual(pr.JOBS.qsize(), 0)
        self.assertEqual(pr.queue_pr("o/a", 1, "sonnet", "low", prs, True), (SHA, True))

    def test_a_job_a_worker_already_holds_is_marked_and_skipped(self):
        prs = [{"repo": "o/a", "number": 1, "sha": SHA}]
        pr.queue_pr("o/a", 1, "sonnet", "low", prs)
        job = pr.JOBS.get_nowait()
        self.assertEqual(pr.cancel_review("o/a", 1), 1)
        with mock.patch.object(pr, "run_job") as run:
            pr.process_job(job)
        run.assert_not_called()
        self.assertEqual(pr.CANCELLED, set())

    def test_cancel_is_refused_once_the_result_is_being_committed(self):
        trace = progress.begin("opus", "high")
        try:
            pr.RUNNING[self.KEY] = {"state": "running", "progress": trace}
            self.assertTrue(trace.commit())
            self.assertEqual(pr.cancel_status("o/a", 5), (0, 1))
            self.assertFalse(trace.cancelled)
            self.assertEqual(pr.handle_cancel({"repo": "o/a", "number": 5}), (200, {"cancelled": 0, "committing": 1}))
        finally:
            progress.end()
            pr.RUNNING.clear()

    def test_a_cancelled_review_cannot_commit(self):
        trace = progress.begin("opus", "high")
        try:
            self.assertTrue(trace.cancel())
            self.assertFalse(trace.commit())
        finally:
            progress.end()

    def test_cancelling_during_the_second_check_saves_nothing(self):
        text = draft_text([item()])
        real = gr.run_check

        def cancelling(*a, **k):
            progress.current().cancel()
            return real(*a, **k)
        with mock.patch.object(gr, "run_check", cancelling), self.assertRaises(pr.Superseded):
            self.run_job(draft=text, answer=json.dumps({"verdicts": [{"n": 1, "verdict": "confirmed"}]}), trace=True, settings={"check_min_severity": "low"})
        self.assertEqual(fd.load("o/a", 1, "oc_kimi")["rounds"], [])
        self.assertIsNone(pr.load_review("o/a", 1, SHA, "oc_kimi"))

    def test_cancelling_just_before_persistence_saves_nothing(self):
        def cancelling(plan, shown=None):
            progress.current().cancel()
            return ""
        with mock.patch.object(reviewer.diffplan, "coverage_note", cancelling), self.assertRaises(pr.Superseded):
            self.run_job(draft=draft_text([item()]), trace=True)
        self.assertEqual(fd.load("o/a", 1, "oc_kimi")["rounds"], [])
        self.assertIsNone(pr.load_review("o/a", 1, SHA, "oc_kimi"))

    def test_a_cancel_after_the_commit_cannot_stop_the_save(self):
        outcome = []
        real = fd.save

        def saving(*a):
            outcome.append(progress.current().cancel())
            return real(*a)
        with mock.patch.object(fd, "save", saving):
            review = self.run_job(draft=draft_text([item()]), trace=True)
        self.assertEqual(outcome, [False])
        self.assertEqual(review["state"], "done")

    def test_a_failed_review_write_puts_the_findings_back(self):
        with mock.patch.object(pr, "save_review", side_effect=OSError("disk full")), self.assertRaises(OSError):
            self.run_job(draft=draft_text([item()]))
        self.assertEqual((fd.load("o/a", 1, "oc_kimi")["findings"], fd.load("o/a", 1, "oc_kimi")["rounds"]), ([], []))

    def test_a_failed_grade_log_does_not_turn_a_finished_review_into_a_failure(self):
        answer = json.dumps({"verdicts": [{"n": 1, "verdict": "confirmed"}]})
        with mock.patch.object(gr, "record", side_effect=OSError("disk full")):
            review = self.run_job(draft=draft_text([item()]), answer=answer, settings={"check_min_severity": "low"})
        self.assertEqual((review["state"], review["grade"]["confirmed"]), ("done", 1))


class WorkerQueues(Base):
    def test_claude_jobs_never_hold_a_worker_so_an_opencode_job_still_runs(self):
        for n in range(3):
            pr.JOBS.put(("o/a", n, "s", "sonnet", "high"))
        pr.JOBS.put(("o/a", 9, "s", "oc_x", "high"))
        ran = []
        self.addCleanup(lambda: [pr.CLAUDE_JOBS.get_nowait() for _ in range(pr.CLAUDE_JOBS.qsize())])
        with mock.patch.object(pr, "OPENCODE_MODELS", {"oc_x": "x"}), mock.patch.object(pr, "process_job", lambda job: ran.append(job[1])):
            for _ in range(4):
                pr.dispatch(pr.JOBS.get_nowait())
        self.assertEqual((ran, pr.CLAUDE_JOBS.qsize()), ([9], 3))

    def test_commands_and_reviews_share_the_queue_limit(self):
        prs = [{"repo": "o/a", "number": 1, "sha": SHA}]
        with mock.patch.object(pr, "COMMAND_BACKLOG", lambda: pr.MAX_QUEUE):
            with self.assertRaises(pr.Busy):
                pr.queue_pr("o/a", 1, "sonnet", "low", prs)
        with mock.patch.object(pr, "COMMAND_BACKLOG", lambda: pr.MAX_QUEUE - 1):
            self.assertTrue(pr.queue_pr("o/a", 1, "sonnet", "low", prs)[1])


def seed(model="oc_kimi", new=(), sha="p" * 40):
    store, _ = fd.apply(fd.load("o/a", 1, model), {"previous": [], "new": list(new)}, sha, "low")
    fd.save("o/a", 1, model, store)
    return store


class OlderReviewsDoNotOverwriteNewerOnes(JobCase):
    def test_a_slower_review_of_an_older_commit_leaves_the_newer_findings_alone(self):
        seed(new=[item()])
        entered, release, heads = threading.Event(), threading.Event(), {}

        def gh(path, accept=None):
            if accept and "diff" in accept:
                return DIFF.encode()
            return json.dumps(self.meta(heads[threading.current_thread().name])).encode()

        def claude(prompt, system, name, effort, cwd, **kw):
            if threading.current_thread().name == "older":
                entered.set()
                release.wait(10)
                return draft_text(previous=[{"id": "F1", "status": "resolved", "note": "fixed on A"}])
            return draft_text(previous=[{"id": "F1", "status": "open", "note": "still there on B"}])
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        (tmp / "src").mkdir()
        (tmp / "src" / "a.py").write_text("x\n")
        pr.update_settings({"verify": True})
        errors = []

        def older():
            try:
                pr.run_job("o/a", 1, SHA, "oc_kimi", "medium")
            except Exception as exc:
                errors.append(exc)
        heads.update(older=SHA, MainThread=NEW)
        with mock.patch.object(pr, "OPENCODE_MODELS", self.MODELS), mock.patch.object(pr, "gh", gh), mock.patch.object(pr, "ci_summary", lambda *a: "ci"), \
                mock.patch.object(pr, "run_claude", claude), mock.patch.object(pr, "checkout", lambda *a: tmp), mock.patch.object(pr, "MODELS", pr.MODELS + ("oc_kimi",)):
            thread = threading.Thread(target=older, name="older")
            thread.start()
            self.assertTrue(entered.wait(10))
            pr.run_job("o/a", 1, NEW, "oc_kimi", "medium")
            release.set()
            thread.join(10)
        self.assertEqual(errors, [])
        store = fd.load("o/a", 1, "oc_kimi")
        self.assertEqual([f["status"] for f in store["findings"]], ["open"])
        self.assertEqual([r["sha"] for r in store["rounds"]][-1], NEW)
        newer, older_review = pr.load_review("o/a", 1, NEW, "oc_kimi"), pr.load_review("o/a", 1, SHA, "oc_kimi")
        self.assertFalse(newer["superseded"])
        self.assertTrue(older_review["superseded"])
        self.assertEqual([f["status"] for f in older_review["findings"]], ["open"])

    def test_a_commit_forced_back_after_its_review_was_dropped_is_reviewed_in_full(self):
        seed(new=[item()], sha=NEW)
        status = {"value": "behind"}

        def gh(path, accept=None):
            if accept and "diff" in accept:
                return b"" if "/compare/" in path else DIFF.encode()
            if "/compare/" in path:
                return json.dumps({"status": status["value"], "ahead_by": 0, "files": []}).encode()
            return json.dumps(self.meta(SHA)).encode()
        self.addCleanup(freshness.COMPARE.clear)
        freshness.COMPARE.clear()
        self.run_job(draft=draft_text(previous=[{"id": "F1", "status": "open", "note": "still there"}]), gh=gh, settings={"verify": False})
        prompt = self.calls[0]["prompt"]
        self.assertIn(f"The diff since {NEW[:7]} is not available", prompt)
        self.assertNotIn("(no code changes)", prompt)

    def test_a_reviewed_commit_forced_back_after_a_later_review_cleared_its_finding_is_not_ready(self):
        import ready
        found = draft_text([item(severity="high")]).replace("Review.\n", "Fix first\n1. **Null deref when row is missing** (`src/a.py:3`).\n", 1)
        self.run_job(draft=found, settings={"verify": False, "comment_style": "separate"})
        self.run_job(draft=draft_text(previous=[{"id": "F1", "status": "resolved", "note": "fixed at src/a.py:2"}]), settings={"verify": False}, sha=NEW)
        self.assertEqual(fd.load("o/a", 1, "oc_kimi")["findings"][0]["status"], "resolved")
        self.assertFalse(pr.load_review("o/a", 1, NEW, "oc_kimi")["superseded"])
        state = ready.evaluate({"repo": "o/a", "number": 1, "sha": SHA, "draft": False}, "none")
        self.assertEqual((state["state"], state["why"]), ("not_ready", "the latest commit has not been reviewed yet"))

    def superseded_after(self, change):
        seed("sonnet", new=[item()])

        def claude(*args, **kw):
            store = fd.load("o/a", 1, "sonnet")
            change(store, time.time() + 1)
            fd.save("o/a", 1, "sonnet", store)
            return draft_text()
        self.run_job(settings={"verify": False}, claude=claude)
        return pr.load_review("o/a", 1, SHA, "oc_kimi")["superseded"]

    def test_a_review_is_superseded_when_another_reviewer_began_on_another_commit_while_it_ran(self):
        self.assertTrue(self.superseded_after(lambda store, now: store["rounds"].append({"sha": NEW, "at": now, "began": now})))

    def test_a_review_is_superseded_when_a_finding_was_fixed_on_another_commit_while_it_ran(self):
        self.assertTrue(self.superseded_after(lambda store, now: store["findings"][0].update(status="resolved", fixed={"sha": NEW, "at": now})))

    def test_another_reviewer_of_the_same_commit_does_not_supersede_a_review(self):
        def same(store, now):
            store["rounds"].append({"sha": SHA, "at": now, "began": now})
            store["findings"][0].update(status="resolved", fixed={"sha": SHA, "at": now})
        self.assertFalse(self.superseded_after(same))

    def test_changes_on_another_commit_from_before_a_review_began_do_not_supersede_it(self):
        def earlier(store, now):
            store["rounds"].append({"sha": NEW, "at": now, "began": 1})
            store["findings"][0].update(status="resolved", fixed={"sha": NEW, "at": 1})
        self.assertFalse(self.superseded_after(earlier))

    def test_a_superseded_review_does_not_name_its_model_as_a_reviewer(self):
        from test_pr_review import put, SHA as SHA1
        put("sonnet", 100, superseded=True)
        put("opus", 90)
        pr.write_json(pr.DATA / merged.FILE, {"repos": {"o/a": [{"number": 1, "title": "t", "author": "d", "url": "u", "merged_at": 5, "base": "main", "sha": SHA1,
                                                             "merge_sha": ""}]}})
        with mock.patch.object(pr, "REPOS", ["o/a"]):
            self.assertEqual([i["reviewers"] for i in history.listing()[0] if i["type"] == "merged"], [["opus"]])

    def test_a_superseded_review_is_not_posted_automatically(self):
        from test_pr_review import put, SHA as SHA1
        pr.update_settings({"auto_post": True})
        put("sonnet", 100, superseded=True)
        with mock.patch.object(pr, "run_job", lambda *a: None), mock.patch.object(pr, "post_review") as post:
            pr.process_job(("o/a", 1, SHA1, "sonnet", "low"))
        post.assert_not_called()

    def test_is_stale_compares_start_times(self):
        store = {"rounds": [{"sha": "x", "began": 100}, {"sha": "y"}]}
        self.assertTrue(fd.is_stale(store, 99))
        self.assertFalse(fd.is_stale(store, 100))
        self.assertFalse(fd.is_stale({"rounds": []}, 1))


class ClearingNeedsCurrentCodeEvidence(JobCase):
    def tracked(self):
        seed(new=[item(), item(path="src/other.py", title="Leak in other module")])

    def statuses(self, review):
        return {f["id"]: f["status"] for f in review["findings"]}

    def test_a_follow_up_without_a_checkout_clears_only_findings_whose_file_is_in_the_diff(self):
        self.tracked()
        text = draft_text(previous=[{"id": "F1", "status": "resolved", "note": "fixed"}, {"id": "F2", "status": "resolved", "note": "fixed?"}])
        review = self.run_job(draft=text, work=False)
        self.assertEqual(self.statuses(review), {"F1": "resolved", "F2": "open"})
        self.assertEqual(fd.load("o/a", 1, "oc_kimi")["findings"][0]["history"][-1]["evidence"], "diff")
        self.assertIn("Seen in the diff only", review["findings_md"])

    def test_a_diff_only_clear_does_not_tick_the_checklist_box(self):
        import checklist
        self.tracked()
        self.run_job(draft=draft_text(previous=[{"id": "F1", "status": "resolved", "note": "fixed"}]), work=False)
        self.assertEqual(checklist.box(fd.load("o/a", 1, "oc_kimi")["findings"][0]), " ")

    def test_a_large_pull_request_follow_up_cannot_clear_a_finding_outside_its_diff(self):
        self.tracked()
        text = draft_text(previous=[{"id": "F2", "status": "resolved", "note": "guess"}])
        with mock.patch.object(reviewer, "BIG_PR_FILES", 1):
            review = self.run_job(draft=text, work=True)
        self.assertEqual(self.statuses(review), {"F1": "open", "F2": "open"})

    def test_with_the_code_checked_out_a_real_fix_is_cleared_for_any_finding(self):
        import checklist
        self.tracked()
        text = draft_text(previous=[{"id": "F1", "status": "resolved", "note": "fixed"}, {"id": "F2", "status": "resolved", "note": "fixed"}])
        review = self.run_job(draft=text, work=True)
        self.assertEqual(self.statuses(review), {"F1": "resolved", "F2": "resolved"})
        second = fd.load("o/a", 1, "oc_kimi")["findings"][1]
        self.assertNotIn("evidence", second["history"][-1])
        self.assertEqual(checklist.box(second), "x")


def two_hunks():
    def hunk(start):
        return f"@@ -{start},2 +{start},40 @@\n" + "".join(f"+line {i} of the change\n" for i in range(40))
    return "diff --git a/src/big.py b/src/big.py\n--- a/src/big.py\n+++ b/src/big.py\n" + hunk(1) + hunk(500)


class EvidenceFollowsTheCodeNotTheFilename(JobCase):
    def seeded(self, line):
        seed(new=[item(path="src/big.py", line=line, title="Missing guard in the loader")])

    def go(self, parts, repair=None, line=3):
        self.seeded(line)

        def claude(prompt, system, name, effort, cwd, **kw):
            if system == fd.REPAIR_SYSTEM:
                return repair or "{}"
            for number, text in parts.items():
                if f"part {number} of 2" in prompt:
                    return text
            return draft_text()
        self.assertEqual(len(diffplan.plan(two_hunks(), 1500, 20, split_big=True)["parts"]), 2)
        with mock.patch.object(reviewer, "OPENCODE_PART_CHARS", 1500):
            review = self.run_job(work=False, diff=two_hunks(), claude=claude)
        return {f["id"]: f["status"] for f in review["findings"]}, fd.load("o/a", 1, "oc_kimi")["findings"][0]

    def fixed(self):
        return draft_text(previous=[{"id": "F1", "status": "resolved", "note": "guarded"}])

    def test_a_part_with_an_unrelated_hunk_of_the_same_file_cannot_clear_the_finding(self):
        statuses, _ = self.go({2: self.fixed()})
        self.assertEqual(statuses, {"F1": "open"})

    def test_nor_can_it_through_the_restated_statuses(self):
        statuses, _ = self.go({2: self.fixed()}, repair=self.fixed())
        self.assertEqual(statuses, {"F1": "open"})

    def test_the_part_that_holds_the_line_clears_it_and_the_clear_is_marked_diff_only(self):
        statuses, stored = self.go({1: self.fixed()})
        self.assertEqual(statuses, {"F1": "resolved"})
        self.assertEqual(stored["history"][-1]["evidence"], "diff")

    def test_the_owning_parts_open_beats_an_unrelated_parts_resolved(self):
        statuses, _ = self.go({1: draft_text(previous=[{"id": "F1", "status": "open", "note": "still"}]), 2: self.fixed()})
        self.assertEqual(statuses, {"F1": "open"})

    def test_a_finding_whose_line_no_hunk_shows_is_not_cleared_by_the_filename(self):
        statuses, _ = self.go({1: self.fixed(), 2: self.fixed()}, line=300)
        self.assertEqual(statuses, {"F1": "open"})

    def test_a_diff_only_review_cannot_clear_a_finding_without_a_line(self):
        statuses, _ = self.go({1: self.fixed(), 2: self.fixed()}, line=None)
        self.assertEqual(statuses, {"F1": "open"})

    def test_a_nearby_line_outside_the_hunk_is_not_evidence(self):
        statuses, _ = self.go({1: self.fixed()}, line=41)
        self.assertEqual(statuses, {"F1": "open"})

    def test_a_single_part_diff_clears_only_findings_whose_line_it_shows(self):
        seed(new=[item(line=3), item(line=90, title="Leak in the cleanup path")])
        text = draft_text(previous=[{"id": "F1", "status": "resolved", "note": "fixed"}, {"id": "F2", "status": "resolved", "note": "fixed?"}])
        review = self.run_job(draft=text, work=False)
        self.assertEqual({f["id"]: f["status"] for f in review["findings"]}, {"F1": "resolved", "F2": "open"})


class RetryAccessEvidence(JobCase):
    def test_diff_only_retries_cannot_clear_unseen_findings(self):
        seed(new=[item(path="src/other.py")])
        for error in (pr.ReviewerStalled("slow"), pr.PrintedToolCall("tool")):
            with self.subTest(error=type(error).__name__):
                calls = []

                def claude(prompt, system, name, effort, cwd, **kw):
                    if system == fd.REPAIR_SYSTEM:
                        return "{}"
                    calls.append(cwd)
                    if len(calls) == 1:
                        raise error
                    return draft_text(previous=[{"id": "F1", "status": "resolved", "note": "fixed"}])

                with mock.patch.object(reviewer, "local_context", return_value=("", False)):
                    review = self.run_job(work=True, claude=claude, settings={"verify": False})
                self.assertEqual([f["status"] for f in review["findings"]], ["open"])
                self.assertEqual(review["repo_access_parts"], [False])
                self.assertFalse(review["repo_access"])
                self.assertIsNone(calls[-1])

    def test_mixed_parts_use_their_own_evidence(self):
        seed(new=[item(path="src/big.py", line=3), item(path="src/big.py", line=300, title="Other bug")])
        attempts = []

        def claude(prompt, system, name, effort, cwd, **kw):
            if system == fd.REPAIR_SYSTEM:
                return "{}"
            part = 1 if "part 1 of 2" in prompt else 2
            attempts.append((part, cwd))
            if part == 2 and cwd is not None:
                raise pr.ReviewerStalled("slow")
            finding = "F1" if part == 1 else "F2"
            return draft_text(previous=[{"id": finding, "status": "resolved", "note": "fixed"}])

        with mock.patch.object(reviewer, "OPENCODE_PART_CHARS", 1500), mock.patch.object(reviewer, "PART_WORKERS", 1), \
                mock.patch.object(reviewer, "local_context", return_value=("", False)):
            review = self.run_job(work=True, diff=two_hunks(), claude=claude, settings={"verify": False})
        self.assertEqual({f["id"]: f["status"] for f in review["findings"]}, {"F1": "resolved", "F2": "open"})
        self.assertEqual(review["repo_access_parts"], [True, False])
        self.assertFalse(review["repo_access"])
        self.assertEqual(len(attempts), 3)


LENIENT = {"check_strictness": "lenient"}


class SuggestionLossIsReported(JobCase):
    def lost(self, review):
        return [n for n in review["context_notes"] if n.startswith("Not used")]

    def many(self, start, count, path="src/big.py"):
        return [{"finding": 1, "path": path, "start_line": i, "end_line": i, "replacement": "x", "note": "n"} for i in range(start, start + count)]

    def test_suggestions_beyond_the_limit_after_combining_the_parts_are_reported(self):
        def claude(prompt, system, name, effort, cwd, **kw):
            return draft_text(suggestion_items=self.many(1, 15) if "part 1 of 2" in prompt else self.many(16, 15))
        with mock.patch.object(reviewer, "OPENCODE_PART_CHARS", 1500):
            review = self.run_job(diff=two_hunks(), claude=claude, settings=LENIENT)
        self.assertEqual(len(review["suggestions"]), suggestions.MAX_ITEMS)
        note = "Not used: 10 code suggestions beyond the limit of 20 for the whole review."
        self.assertEqual(self.lost(review), [note])
        self.assertIn(note, review["text"])

    def test_a_part_that_hits_its_own_limit_or_writes_a_bad_block_says_so(self):
        text = draft_text(suggestion_items=self.many(1, 22, "src/a.py")) + "```" + suggestions.TAG + "\n{nope\n```\n"
        review = self.run_job(draft=text, settings=LENIENT)
        self.assertEqual(len(review["suggestions"]), suggestions.MAX_ITEMS)
        self.assertEqual(self.lost(review), ["Not used: 1 code suggestion block that could not be read.", "Not used: 2 code suggestions beyond the limit of 20."])

    def test_invalid_suggestion_items_are_counted(self):
        bad = [{"path": "../x", "start_line": 1, "end_line": 1, "replacement": ""}, "nope"]
        review = self.run_job(draft=draft_text(suggestion_items=self.many(3, 1, "src/a.py") + bad), settings=LENIENT)
        self.assertEqual(len(review["suggestions"]), 1)
        self.assertEqual(self.lost(review), ["Not used: 2 code suggestions with a path, line range or replacement that cannot be used."])

    def test_a_clean_review_says_nothing(self):
        review = self.run_job(draft=draft_text(suggestion_items=self.many(3, 1, "src/a.py")), settings=LENIENT)
        self.assertEqual((len(review["suggestions"]), self.lost(review)), (1, []))


class IndexAndPreReadCoverage(JobCase):
    ENV = {"LOCAL_MODEL_URL": "http://pc:1/v1", "LOCAL_MODEL_NAME": "m"}

    def local(self, **patches):
        import brain
        import local_model
        import triage
        pr.POST_ROUTES["/review/api/learning"]({"action": "settings", "local_filter": True})
        stack = [mock.patch.dict("os.environ", self.ENV), mock.patch.object(local_model, "status", lambda: {"set": True, "reachable": True, "model": "m", "has_model": True}),
                 mock.patch.object(brain, "earlier_findings", lambda *a, **k: ""), mock.patch.object(triage, "run", lambda *a, **k: "")]
        stack += [mock.patch.object(brain, name, value) for name, value in patches.items()]
        return stack

    def call(self, **patches):
        import contextlib
        with contextlib.ExitStack() as stack:
            for p in self.local(**patches):
                stack.enter_context(p)
            return reviewer.local_context("o/a", 1, "/w", "diff", {"files": [("a.py", 3, 0)], "parts": ["d"], "complete": True})

    def test_related_code_from_the_index_is_reported_as_excerpts_not_full_access(self):
        with mock.patch.object(reviewer, "local_context", lambda *a: ("<related_code>R</related_code>\n", True)):
            review = self.run_job(draft=draft_text([item()]))
        self.assertEqual((review["repo_access"], review["related_code"]), (False, True))
        self.assertIsNone(self.calls[0]["cwd"])

    def test_without_related_code_the_reviewer_keeps_the_checkout_and_reports_it(self):
        review = self.run_job(draft=draft_text([item()]))
        self.assertEqual((review["repo_access"], review["related_code"]), (True, False))

    def test_a_budget_limited_index_does_not_switch_off_the_reviewers_tools(self):
        full = {"files": 5, "chunks": 9, "pending": 0, "skipped": {}, "complete": True}
        limited = dict(full, skipped={"too_big": 2}, complete=False)
        self.assertTrue(self.call(update=lambda *a, **k: full, related_code=lambda *a, **k: "R\n")[1])
        self.assertFalse(self.call(update=lambda *a, **k: limited, related_code=lambda *a, **k: "R\n")[1])

    def test_the_search_runs_while_the_index_is_still_locked_by_this_review(self):
        import brain
        owned = []
        self.call(update=lambda *a, **k: {"files": 1, "chunks": 1, "pending": 0}, related_code=lambda *a, **k: owned.append(brain.locked("o/a")._is_owned()) or "")
        self.assertEqual(owned, [True])


class Triage(unittest.TestCase):
    def reply(self, paths):
        return {"choices": [{"message": {"content": "\n".join(f"{p} | 2 | changed f | check g" for p in paths)}}]}

    def diff(self, *sizes):
        return "".join(f"diff --git a/f{i}.py b/f{i}.py\n--- a/f{i}.py\n+++ b/f{i}.py\n@@ -1 +1 @@\n+{'x' * size}\n" for i, size in enumerate(sizes))

    def run_triage(self, diff, answer):
        import local_model
        import triage
        with mock.patch.object(local_model, "endpoint", lambda: ("http://pc/v1", "m")), mock.patch.object(local_model, "call", answer):
            return triage.run(diff)

    def test_a_complete_pre_read_says_it_read_the_whole_diff(self):
        out = self.run_triage(self.diff(10, 10), lambda *a, **k: self.reply(["f0.py", "f1.py"]))
        self.assertIn("read the whole diff", out)
        self.assertIn("Every file:", out)

    def test_a_cut_file_is_reported(self):
        import triage
        out = self.run_triage(self.diff(10, triage.MAX_FILE_CHARS + 500), lambda *a, **k: self.reply(["f0.py", "f1.py"]))
        self.assertIn("only part of this diff", out)
        self.assertIn("1 file diffs were cut", out)
        self.assertNotIn("read the whole diff", out)
        self.assertNotIn("Every file:", out)

    def test_files_the_model_gave_no_row_for_are_reported(self):
        out = self.run_triage(self.diff(10, 10, 10), lambda *a, **k: self.reply(["f0.py"]))
        self.assertIn("2 of 3 files have no line below", out)

    def test_batches_left_unread_when_time_runs_out_are_reported(self):
        import triage
        clock = mock.Mock(time=mock.Mock(side_effect=itertools.chain([0, 1, 1, 1], itertools.repeat(1000))))
        with mock.patch.object(triage, "MAX_BATCH_CHARS", 100), mock.patch.object(triage, "time", clock):
            out = self.run_triage(self.diff(150, 150), lambda *a, **k: self.reply(["f0.py"]))
        self.assertIn("1 of 2 batches of files were not read", out)


class IndexGenerations(Base):
    def setUp(self):
        super().setUp()
        import brain
        self.brain = brain

    def vectors(self, value, count):
        import array
        return [array.array("f", [value] * self.brain.DIM) for _ in range(count)]

    def chunks(self, text, count):
        return [{"p": "a.py", "s": i, "e": i, "t": text} for i in range(count)]

    def consistent(self):
        files, chunks, vectors = self.brain.load("o/a")
        return {(c["t"], round(v[0])) for c, v in zip(chunks, vectors)}

    def test_a_reader_never_pairs_one_generations_vectors_with_anothers_chunks(self):
        self.brain.save("o/a", {"a.py": "1"}, self.chunks("old", 3), self.vectors(1.0, 3))
        real, calls = self.brain.os.replace, []

        def interrupted(src, dst):
            calls.append(dst)
            if len(calls) > 1:
                raise OSError("interrupted between replacements")
            return real(src, dst)
        with mock.patch.object(self.brain.os, "replace", interrupted):
            try:
                self.brain.save("o/a", {"a.py": "2"}, self.chunks("new", 3), self.vectors(2.0, 3))
            except OSError:
                pass
        self.assertLessEqual(self.consistent(), {("old", 1), ("new", 2)})
        self.assertEqual(len(self.consistent()), 1)

    def test_old_generations_are_cleaned_up_and_the_latest_is_read(self):
        for n in range(4):
            self.brain.save("o/a", {"a.py": str(n)}, self.chunks(f"v{n}", 2), self.vectors(float(n), 2))
        root = self.brain.folder("o/a")
        self.assertLessEqual(len([p for p in root.iterdir() if p.name.startswith("gen-")]), 2)
        self.assertEqual(self.consistent(), {("v3", 3)})

    def test_files_over_the_limits_are_counted_and_the_index_is_not_called_complete(self):
        import tempfile
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        body = "\n".join(f"line number {i} with some text in it" for i in range(120))
        (tmp / "big.py").write_text(body * 40)
        for name in "abc":
            (tmp / f"{name}.py").write_text(body)
        (tmp / "d.py").write_text(body)
        embed = lambda texts, kind: self.vectors(1.0, len(texts))
        with mock.patch.object(self.brain, "embed", embed), mock.patch.object(self.brain, "MAX_FILE_BYTES", 50_000), mock.patch.object(self.brain, "MAX_FILES", 3):
            built = self.brain.update("o/a", tmp)
        self.assertEqual((built["skipped"].get("too_big"), built["skipped"].get("file_limit"), built["complete"]), (1, 1, False))
        self.assertIn("1 files over", self.brain.skipped_text(built["skipped"]))

    def test_which_files_the_limits_keep_does_not_depend_on_the_directory_order(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        for name in ("a.py", "b.py", "c.py", "d.py"):
            (tmp / name).write_text("x = 1\n")
        (tmp / "big.py").write_text("x = 1\n" * 50)
        for order in (["d.py", "big.py", "c.py", "b.py", "a.py"], ["a.py", "b.py", "big.py", "c.py", "d.py"]):
            skipped = {}
            with mock.patch.object(self.brain.os, "walk", lambda root: iter([(str(tmp), [], list(order))])), \
                    mock.patch.object(self.brain, "MAX_FILE_BYTES", 100), mock.patch.object(self.brain, "MAX_FILES", 3):
                kept = [path for path, _ in self.brain.source_files(tmp, skipped)]
            self.assertEqual((kept, skipped), (["a.py", "b.py", "c.py"], {"too_big": 1, "file_limit": 1}))

    def test_a_file_cut_at_the_chunk_limit_is_reported(self):
        import tempfile
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        (tmp / "long.py").write_text("\n".join(f"line number {i} with some text in it" for i in range(400)))
        with mock.patch.object(self.brain, "embed", lambda texts, kind: self.vectors(1.0, len(texts))), mock.patch.object(self.brain, "MAX_CHUNKS_PER_FILE", 2):
            built = self.brain.update("o/a", tmp)
        self.assertEqual((built["skipped"], built["complete"]), ({"cut": 1}, False))

    def test_a_small_repository_is_complete(self):
        import tempfile
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        (tmp / "a.py").write_text("\n".join(f"line number {i} with some text in it" for i in range(20)))
        with mock.patch.object(self.brain, "embed", lambda texts, kind: self.vectors(1.0, len(texts))):
            built = self.brain.update("o/a", tmp)
        self.assertEqual((built["skipped"], built["complete"], built["pending"]), ({}, True, 0))

    def test_related_code_says_when_the_index_was_not_built_from_this_checkout(self):
        self.brain.save("o/a", {"a.py": "1"}, [{"p": "other.py", "s": 1, "e": 3, "t": "other.py\nx = 1\ny = 2\nz = 3\n" * 5}], self.vectors(1.0, 1))
        diff = "diff --git a/n.py b/n.py\n--- a/n.py\n+++ b/n.py\n@@ -0,0 +1 @@\n+" + "x = 1 and y = 2 and z = 3 " * 4 + "\n"
        with mock.patch.object(self.brain, "embed", lambda texts, kind: self.vectors(1.0, len(texts))):
            self.assertNotIn("different branch", self.brain.related_code("o/a", diff))
            self.assertIn("different branch", self.brain.related_code("o/a", diff, fresh=False))


class SnapshotAndDiff(Base):
    def meta(self, head, changed=1):
        return json.dumps({"number": 1, "title": "T", "head": {"sha": head, "ref": "h"}, "base": {"sha": "c" * 40, "ref": "main"}, "changed_files": changed}).encode()

    def test_a_push_between_the_metadata_and_the_diff_discards_the_pair_and_reads_again(self):
        heads = iter([SHA, NEW, NEW, NEW])
        diffs = iter([b"diff of A", b"diff of B"])

        def gh(path, accept=None):
            return next(diffs) if accept and "diff" in accept else self.meta(next(heads))
        with mock.patch.object(pr, "gh", gh):
            meta, diff = reviewer.read_snapshot("o/a", 1)
        self.assertEqual((meta["head"]["sha"], diff), (NEW, "diff of B"))

    def test_a_pull_request_that_keeps_moving_is_not_reviewed_as_one_commit(self):
        shas = iter(("%040x" % n for n in range(100)))

        def gh(path, accept=None):
            return b"diff" if accept and "diff" in accept else self.meta(next(shas))
        with mock.patch.object(pr, "gh", gh), self.assertRaises(RuntimeError):
            reviewer.read_snapshot("o/a", 1)

    def test_a_push_during_the_paginated_fallback_is_caught(self):
        heads = iter([SHA, NEW, NEW, NEW])

        def gh(path, accept=None):
            if accept and "diff" in accept:
                raise urllib.error.HTTPError(path, 406, "too big", {}, None)
            if "/files" in path:
                return json.dumps([{"filename": "a.py", "patch": "@@ -1 +1 @@\n+x"}]).encode()
            return self.meta(next(heads))
        with mock.patch.object(pr, "gh", gh):
            meta, diff = reviewer.read_snapshot("o/a", 1)
        self.assertEqual(meta["head"]["sha"], NEW)
        self.assertIn("a.py", diff)

    def fallback(self, pages, expected):
        def gh(path, accept=None):
            if accept and "diff" in accept:
                raise urllib.error.HTTPError(path, 406, "too big", {}, None)
            page = int(path.rsplit("page=", 1)[1])
            return json.dumps(pages(page)).encode()
        with mock.patch.object(pr, "gh", gh):
            return reviewer.fetch_diff("o/a", 1, expected)

    def test_a_capped_listing_is_reported_incomplete(self):
        pages = lambda page: [{"filename": f"f{page}_{i}.py", "patch": "@@ -1 +1 @@\n+x"} for i in range(100)]
        diff = self.fallback(pages, 3001)
        self.assertEqual(diff.count("diff --git"), 3001)
        plan = diffplan.plan(diff, 10**9, 4)
        self.assertFalse(plan["complete"])
        self.assertEqual(plan["nopatch"], ["1 more file GitHub did not list"])

    def test_a_complete_listing_is_complete(self):
        pages = lambda page: [{"filename": f"f{i}.py", "patch": "@@ -1 +1 @@\n+x"} for i in range(3)]
        self.assertTrue(diffplan.plan(self.fallback(pages, 3), 10**9, 4)["complete"])

    def test_the_fallback_stops_collecting_past_its_size_limit(self):
        pages = lambda page: [{"filename": f"f{page}_{i}.py", "patch": "@@ -1 +1 @@\n+" + "x" * 1000} for i in range(100)]
        with mock.patch.object(reviewer, "MAX_FALLBACK_CHARS", 150_000):
            diff = self.fallback(pages, 3000)
        self.assertLess(len(diff), 400_000)
        self.assertFalse(diffplan.plan(diff, 10**9, 4)["complete"])


class QuotedAndSpacedPaths(unittest.TestCase):
    QUOTED = 'diff --git "a/caf\\303\\251 notes.txt" "b/caf\\303\\251 notes.txt"\n--- "a/caf\\303\\251 notes.txt"\n+++ "b/caf\\303\\251 notes.txt"\n@@ -1 +1 @@\n-a\n+b\n'
    PLAIN = "diff --git a/plain.py b/plain.py\n--- a/plain.py\n+++ b/plain.py\n@@ -1 +1 @@\n-a\n+b\n"

    def test_a_quoted_non_ascii_header_is_read(self):
        self.assertEqual([p for p, _ in diffplan.split_files(self.QUOTED + self.PLAIN)], ["café notes.txt", "plain.py"])

    def test_a_large_mixed_diff_keeps_the_quoted_file_in_a_part_and_the_listing(self):
        diff = self.PLAIN + self.QUOTED + self.PLAIN.replace("plain", "other")
        plan = diffplan.plan(diff, len(self.QUOTED) + 10, 10)
        self.assertEqual({p for p, _, _ in plan["files"]}, {"plain.py", "café notes.txt", "other.py"})
        self.assertIn(self.QUOTED, "".join(plan["parts"]))
        self.assertEqual(plan["uncovered"], [])

    def test_a_diff_of_only_quoted_headers_is_still_split(self):
        diff = self.QUOTED * 3
        plan = diffplan.plan(diff, len(self.QUOTED) + 10, 10)
        self.assertEqual(len(plan["parts"]), 3)

    def test_an_unreadable_header_is_flagged_not_dropped(self):
        plan = diffplan.plan("diff --git garbage\n+x\n" + self.PLAIN, 10**6, 4)
        self.assertEqual(plan["nopatch"], [diffplan.UNREADABLE])
        self.assertFalse(plan["complete"])

    def test_a_finding_and_a_suggestion_on_a_path_with_spaces_are_kept(self):
        block = {"previous": [], "new": [{"path": "src/My File.cs", "line": 3, "severity": "high", "kind": "correctness", "title": "Null deref"}]}
        text = "Review\n```" + fd.TAG + "\n" + json.dumps(block) + "\n```\n"
        self.assertEqual([n["path"] for n in fd.extract(text)[1]["new"]], ["src/My File.cs"])
        self.assertTrue(fd.listed(text))
        valid = suggestions.validate({"path": "src/My File.cs", "start_line": 3, "end_line": 3, "replacement": "x", "note": "n"})
        self.assertEqual(valid["path"], "src/My File.cs")

    def test_paths_that_could_break_markdown_or_leave_the_checkout_are_still_refused(self):
        for path in ("a`b.py", "a<b>.py", "a\nb.py", "../x.py", "/etc/passwd"):
            self.assertIsNone(suggestions.validate({"path": path, "start_line": 1, "end_line": 1, "replacement": "x"}), path)
            block = {"previous": [], "new": [{"path": path, "line": 1, "severity": "low", "kind": "other", "title": "t"}]}
            self.assertEqual(fd.extract("```" + fd.TAG + "\n" + json.dumps(block) + "\n```")[1]["new"], [], path)

    def test_a_high_finding_on_a_spaced_path_is_tracked_and_blocks(self):
        import blocking
        store = seed("sonnet", new=[item(path="src/My File.cs", severity="high", kind="correctness")])
        self.assertEqual(store["findings"][0]["path"], "src/My File.cs")
        self.assertEqual([f["id"] for _, f in blocking.blocking("o/a", 1, "high")], ["F1"])


class ReviewDeadline(JobCase):
    def test_second_pass_effort_follows_thorough_sonnet_and_opus_only(self):
        cases = [(model, effort, None, "high" if model == "sonnet" else effort) for model in ("sonnet", "opus") for effort in ("low", "medium", "high")]
        cases += [("haiku", "high", None, "medium"), ("oc_kimi", "high", "opus", "medium")]
        with mock.patch.dict(pr.OPENCODE_MODELS, self.MODELS), mock.patch.object(pr, "load_settings", lambda: {"verify": True, "claude_cap": 0}), \
                mock.patch.object(reviewer.local_model, "hints", return_value=""):
            for model, effort, audit, expected in cases:
                answer = "Review" + ("\n```" + gr.TAG + "\n" + json.dumps({"score": 8, "confirmed": 0, "dropped": 0, "unverified": 0}) + "\n```" if audit else "")
                with self.subTest(model=model, effort=effort, audit=audit), mock.patch.object(pr, "run_claude", return_value=answer) as run:
                    result = reviewer.review_part("p", "o/a", model, effort, "/w", audit=audit)
                    self.assertTrue(result[2])
                    self.assertEqual([call.args[3] for call in run.call_args_list], [effort, expected])

    def test_the_second_check_gets_the_deadline_and_is_skipped_once_it_has_passed(self):
        calls = []

        def claude(prompt, system, name, effort, cwd, **kw):
            calls.append(kw.get("deadline"))
            return "Review (draft)" if len(calls) == 1 else "Review (checked)"
        with mock.patch.object(pr, "run_claude", claude), mock.patch.object(pr, "load_settings", lambda: {"verify": True, "claude_cap": 0}):
            soon = time.time() + 30
            self.assertEqual(reviewer.review_part("p", "o/a", "sonnet", "medium", "/w", deadline=soon)[2], True)
            self.assertEqual(calls, [soon, soon])
            calls.clear()
            text, draft, verified, grade, access = reviewer.review_part("p", "o/a", "sonnet", "medium", "/w", deadline=time.time() - 1)
            self.assertEqual((len(calls), verified, text), (1, False, "Review (draft)"))

    def test_the_merge_and_the_batched_check_stop_at_the_deadline(self):
        past = time.time() - 1
        with mock.patch.object(pr, "run_claude") as run:
            merged = reviewer.merge(["one", "two"])
            grade = gr.run_check([item(severity="high")], None, DIFF, "sonnet", {"check_min_severity": "low", "claude_cap": 0}, "o/a", deadline=past)
        run.assert_not_called()
        self.assertIn("## Part 2 of 2", merged)
        self.assertIn("time budget", grade["summary"])
        self.assertEqual(grade["items"][0]["verdict"], None)

    def test_the_local_model_stops_predicting_when_the_deadline_passes(self):
        import local_model
        asked = []
        clock = mock.Mock(time=mock.Mock(side_effect=[10, 10, 500, 500]))
        items = [item(title=f"Style point {i}", kind="style", severity="low") for i in range(5)]
        with mock.patch.object(local_model.learning, "settings", lambda: {"local_filter": True}), mock.patch.object(local_model, "endpoint", lambda: ("http://pc/v1", "m")), \
                mock.patch.object(local_model, "predict", lambda repo, it, **kw: asked.append(it["title"]) or "drop"), mock.patch.object(local_model, "time", clock):
            text, named = local_model.hinted_for("o/a", items, deadline=100)
        self.assertEqual((asked, named), (["Style point 0", "Style point 1"], {1, 2}))


class CheckoutOwnership(Base):
    def test_cleanup_leaves_a_live_checkout_alone_and_removes_an_abandoned_one(self):
        import os
        root = pr.DATA / "checkouts"
        live, dead = root / "o__a-1-live", root / "o__a-2-dead"
        for d in (live, dead):
            d.mkdir(parents=True)
            (d / "f.txt").write_text("x")
            os.utime(d, (1, 1))
        pr.ACTIVE_CHECKOUTS.add(live)
        self.addCleanup(pr.ACTIVE_CHECKOUTS.discard, live)
        with mock.patch.object(pr, "verify_checkout_storage"), mock.patch.object(pr, "run_limited", side_effect=pr.subprocess.CalledProcessError(1, "git")), mock.patch.object(pr, "read_secret", lambda n: "t" if n == "github-token" else ""):
            self.assertIsNone(pr.checkout("o/a", 3))
        self.assertTrue(live.exists())
        self.assertFalse(dead.exists())

    def test_a_checkout_that_vanishes_during_cleanup_does_not_fail_the_job(self):
        root = pr.DATA / "checkouts"
        root.mkdir(parents=True)
        (root / "gone").mkdir()
        real = Path.stat

        def stat(self, *a, **k):
            if self.name == "gone":
                raise FileNotFoundError(self)
            return real(self, *a, **k)
        with mock.patch.object(pr, "verify_checkout_storage"), mock.patch.object(Path, "stat", stat), mock.patch.object(pr, "run_limited", side_effect=pr.subprocess.CalledProcessError(1, "git")), \
                mock.patch.object(pr, "read_secret", lambda n: "t" if n == "github-token" else ""):
            self.assertIsNone(pr.checkout("o/a", 3))


class Resp(__import__("io").BytesIO):
    def __init__(self, body, headers):
        super().__init__(body)
        self.headers = headers

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class BoundedMemory(Base):
    def setUp(self):
        super().setUp()
        pr.ETAGS.clear()
        patcher = mock.patch.object(pr, "read_secret", lambda name: "tok" if name == "github-token" else "")
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_an_oversized_response_is_refused_without_reading_it_all(self):
        seen = []

        class Big(Resp):
            def read(self, n=-1):
                seen.append(n)
                return super().read(n)
        with mock.patch.object(pr, "MAX_API_BYTES", 100), mock.patch.object(pr.urllib.request, "urlopen", lambda req, timeout=0: Big(b"x" * 500, {})):
            with self.assertRaisesRegex(ValueError, "more than"):
                pr.gh("/big")
        self.assertEqual(seen, [101])

    def test_the_etag_cache_stays_under_its_byte_budget(self):
        with mock.patch.object(pr, "ETAG_MAX_TOTAL", 10), mock.patch.object(pr.urllib.request, "urlopen", lambda req, timeout=0: Resp(b"1234", {"ETag": '"e"'})):
            for n in range(20):
                pr.gh(f"/r/{n}")
        self.assertLessEqual(sum(len(v[1]) for v in pr.ETAGS.values()), 10)
        self.assertEqual(list(pr.ETAGS)[-1][1], "/r/19")

    def test_a_replaced_entry_is_counted_once(self):
        with mock.patch.object(pr, "ETAG_MAX_TOTAL", 10), mock.patch.object(pr.urllib.request, "urlopen", lambda req, timeout=0: Resp(b"1234", {"ETag": '"e"'})):
            pr.gh("/a")
            pr.gh("/b")
            pr.gh("/a")
        self.assertEqual(len(pr.ETAGS), 2)

    def test_per_commit_caches_are_bounded(self):
        import activity
        import freshness
        cache = {n: n for n in range(50)}
        pr.trim(cache, 10)
        self.assertEqual(list(cache), list(range(40, 50)))
        pr.CHECKS.clear()
        for n in range(pr.CACHE_LIMIT + 50):
            pr.CHECKS[("o/a", f"{n:040x}")] = (0, "x")
            pr.trim(pr.CHECKS)
        self.assertLessEqual(len(pr.CHECKS), pr.CACHE_LIMIT)
        activity.HEADS.clear()
        for n in range(pr.CACHE_LIMIT + 10):
            with mock.patch.object(pr, "gh", lambda path: json.dumps({"commit": {"committer": {"date": "d"}}, "author": {"login": "u"}}).encode()):
                activity.head_commit("o/a", f"{n:040x}")
        self.assertLessEqual(len(activity.HEADS), pr.CACHE_LIMIT)
        freshness.COMPARE.clear()
        with mock.patch.object(pr, "gh", lambda path: json.dumps({"ahead_by": 1, "files": [], "status": "ahead"}).encode()):
            for n in range(pr.CACHE_LIMIT + 10):
                freshness.compare("o/a", "a" * 40, f"{n:040x}")
        self.assertLessEqual(len(freshness.COMPARE), pr.CACHE_LIMIT)
