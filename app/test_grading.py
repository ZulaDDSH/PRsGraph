import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pr_review as pr
import test_pr_review
import opencode_direct as direct
import findings as fd
import grading as gr
from comment_format import sanitize_comment
from test_opencode_direct import Wire, sse
from test_pr_review import Base, NO_FINDINGS

SHA = "a" * 40
DIFF = """diff --git a/src/a.py b/src/a.py
--- a/src/a.py
+++ b/src/a.py
@@ -1,3 +1,4 @@
 def load(user):
-    return db.get(user)
+    row = db.get(user)
+    return row.name
 # end
@@ -20,2 +21,2 @@ def other():
-    pass
+    return 1
"""


def item(path="src/a.py", line=3, severity="high", title="Null deref when row is missing"):
    return {"path": path, "line": line, "severity": severity, "title": title}


class Pieces(unittest.TestCase):
    def test_audit_block_is_extracted_and_validated(self):
        text, grade = gr.extract("Review\n```" + gr.TAG + "\n" + json.dumps({"score": 6, "confirmed": 2, "dropped": 1, "unverified": 0, "reasoning": "odd",
                                                                           "missed": [{"path": "a.py", "line": 4, "title": "Race in cache"}, {"path": "bad`path", "title": "x"}],
                                                                           "summary": "  Missed   one race. "}) + "\n```\n")
        self.assertEqual(text, "Review")
        self.assertEqual(grade, {"score": 6.0, "confirmed": 2, "dropped": 1, "unverified": 0, "missed": [{"path": "a.py", "line": 4, "title": "Race in cache"}],
                                 "reasoning": "adequate", "summary": "Missed one race."})
        self.assertIsNone(gr.extract("```" + gr.TAG + "\n{\"score\": 11}\n```\n")[1])
        combined = gr.combine([grade, dict(grade, score=8.0, reasoning="weak")], "opus")
        self.assertEqual((combined["mode"], combined["score"], combined["dropped"], combined["reasoning"]), ("audit", 7.0, 2, "weak"))

    def test_audit_requires_each_integer_coverage_count_but_not_descriptions(self):
        valid = {"score": 8, "confirmed": 0, "dropped": 0, "unverified": 0}
        def extract(value):
            return gr.extract("Review\n```" + gr.TAG + "\n" + json.dumps(value) + "\n```")[1]
        self.assertIsNotNone(extract(valid))
        self.assertIsNone(extract({"score": 8}))
        for key in ("confirmed", "dropped", "unverified"):
            self.assertEqual(extract(dict(valid, **{key: 1000}))[key], 1000)
            missing = dict(valid)
            del missing[key]
            self.assertIsNone(extract(missing))
            for value in (None, True, False, -1, 1001, 10 ** 100, 1.0, "1", [], {}):
                with self.subTest(key=key, value=value):
                    self.assertIsNone(extract(dict(valid, **{key: value})))

    def test_hunk_and_window(self):
        self.assertIn("+    return row.name", gr.hunk_for(DIFF, "src/a.py", 3))
        self.assertIn("+    return 1", gr.hunk_for(DIFF, "src/a.py", 21))
        self.assertEqual(gr.hunk_for(DIFF, "other.py", 1), "")
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        (tmp / "src").mkdir()
        (tmp / "src" / "a.py").write_text("\n".join(f"line {n}" for n in range(1, 101)))
        window = gr.file_window(tmp, "src/a.py", 50)
        self.assertTrue(window.startswith("   20 line 20") and window.endswith("   80 line 80"))
        outside = tmp.parent / (tmp.name + "-secret.txt")
        outside.write_text("secret")
        self.addCleanup(outside.unlink)
        self.assertEqual(gr.file_window(tmp, "../" + outside.name, 1), "")
        self.assertEqual(gr.file_window(None, "src/a.py", 1), "")

    def test_long_hunk_centers_the_cited_line_and_missing_lines_stay_unavailable(self):
        diff = "diff --git a/src/a.py b/src/a.py\n@@ -1,100 +1,100 @@\n" + "\n".join(f"+line {n}" for n in range(1, 101))
        excerpt = gr.hunk_for(diff, "src/a.py", 90)
        self.assertIn("+line 90", excerpt)
        self.assertLessEqual(len(excerpt.splitlines()), gr.MAX_HUNK_LINES)
        self.assertEqual(gr.hunk_for(diff, "src/a.py", 120), "")
        self.assertEqual(gr.hunk_for(diff, "src/a.py", None), "")
        settings = {"check_min_severity": "high", "claude_cap": 0}
        answer = json.dumps({"verdicts": [{"n": 1, "verdict": "wrong"}]})
        with mock.patch.object(pr, "run_claude", return_value=answer) as checker:
            grade = gr.run_check([item(line=90)], None, diff, "sonnet", settings, "o/a")
        self.assertIn("+line 90", checker.call_args[0][0])
        self.assertEqual(grade["items"][0]["verdict"], "wrong")

    def test_missing_cited_line_cannot_be_rejected(self):
        finding = item(line=200)
        settings = {"check_min_severity": "high", "claude_cap": 0}
        answer = json.dumps({"verdicts": [{"n": 1, "verdict": "wrong", "reason": "not an issue"}]})
        with mock.patch.object(pr, "run_claude", return_value=answer):
            grade = gr.run_check([finding], None, DIFF, "sonnet", settings, "o/a")
        self.assertEqual(grade["items"][0]["verdict"], "unverified")
        self.assertIn("not available", grade["items"][0]["reason"])

    def test_severity_filter_and_budget(self):
        items = [item(severity="low"), item(severity="high"), item(severity="medium")]
        self.assertEqual(gr.check_items(items, "medium"), ([1, 2], [0]))
        self.assertEqual(gr.check_items(items, "high"), ([1], [0, 2]))
        many = [item() for _ in range(gr.MAX_CHECK + 5)]
        self.assertEqual(len(gr.check_items(many, "low")[0]), gr.MAX_CHECK)
        prompt, fitted = gr.check_prompt([item(), item()], None, DIFF, None)
        self.assertEqual(fitted, [0, 1])
        self.assertIn('<finding n="2" severity="high" at="src/a.py:3">', prompt)
        self.assertEqual(gr.check_prompt([item(), item()], None, DIFF, gr.RESERVED_TOKENS + 10)[1], [])

    def test_parse_verdicts(self):
        out = gr.parse_verdicts('Sure.\n{"verdicts": [{"n": 1, "verdict": "wrong", "reason": "row is checked"}, {"n": 9, "verdict": "confirmed"}, '
                                '{"n": 2, "verdict": "maybe"}]}', 2)
        self.assertEqual(out, {0: {"verdict": "wrong", "reason": "row is checked"}})
        self.assertEqual(gr.parse_verdicts("no json", 2), {})

    def test_audit_sampling_is_deterministic(self):
        self.assertFalse(gr.is_audit(SHA, 0))
        self.assertEqual(gr.is_audit("0000000a" + "0" * 32, 5), True)
        self.assertEqual(gr.is_audit("00000001" + "0" * 32, 5), False)

    def test_cli_json_output_and_usage_split(self):
        out = mock.Mock(returncode=0, stdout=json.dumps({"type": "result", "result": "Review text", "is_error": False,
                                                          "usage": {"input_tokens": 100, "output_tokens": 20, "cache_read_input_tokens": 5}}), stderr="")
        pr.usage_begin()
        wire = Wire(sse("Review text", usage={"output_tokens": 20, "cache_read_input_tokens": 5}, first={"input_tokens": 100}))
        with mock.patch.object(pr, "cli_run", lambda *a, **k: out), mock.patch.object(pr, "secret_values", lambda: []), mock.patch.object(direct, "open_stream", wire), \
                mock.patch.object(pr, "OPENCODE_MODELS", {"oc_kimi": "kimi"}), mock.patch.object(pr, "opencode_key", lambda: "oc_sk_x"):
            self.assertEqual(pr.run_claude("p", "s", "sonnet", "low", None), "Review text")
            pr.run_claude("p", "s", "oc_kimi", "low", None)
        self.assertEqual(pr.claude_tokens_used(), 125)
        usage = pr.usage_end()
        self.assertEqual((usage["claude"]["calls"], usage["opencode"]["total"]), (1, 125))
        self.assertIsNone(pr.usage_end())
        bad = mock.Mock(returncode=0, stdout=json.dumps({"result": "rate limited", "is_error": True}), stderr="")
        with mock.patch.object(pr, "cli_run", lambda *a, **k: bad), self.assertRaises(RuntimeError):
            pr.run_claude("p", "s", "sonnet", "low", None)

    def test_section_markdown(self):
        grade = {"mode": "check", "summary": "", "items": [dict(item(), verdict="wrong", reason="row is <b>checked</b>"), dict(item(severity="low"), verdict=None, reason="below the check threshold")]}
        md = gr.section_markdown(grade, sanitize_comment)
        self.assertTrue(md.startswith("### Second check\n- **Wrong**: Null deref"))
        self.assertNotIn("<b>", md)
        self.assertIn("**Not checked**", md)


class Jobs(Base):
    MODELS = {"oc_kimi": "kimi-k3"}

    def run_opencode(self, answer, settings=None, sha=SHA):
        calls = []
        draft = "Fix first.\n1. Null deref.\n2. Off by one.\n3. Nit.\n```" + fd.TAG + "\n" + json.dumps({"previous": [], "new": [
            item(), item(line=21, severity="medium", title="Off by one in loop"), item(line=22, severity="low", title="Rename variable")]}) + "\n```\n"

        def fake_gh(path, accept=None):
            if accept and "diff" in accept:
                return DIFF.encode()
            return json.dumps({"number": 1, "title": "T", "body": "B", "head": {"ref": "h"}, "base": {"ref": "main"}, "changed_files": 1, "additions": 3, "deletions": 2}).encode()

        def fake_claude(prompt, system, model, effort, cwd, **kw):
            calls.append({"model": model, "cwd": cwd, "system": system, "prompt": prompt, **kw})
            pr.usage_add(model, {"input_tokens": 1000 if model in self.MODELS else 300, "output_tokens": 100})
            if model in self.MODELS:
                return draft
            return answer
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        (tmp / "src").mkdir()
        (tmp / "src" / "a.py").write_text("def load(user):\n    row = db.get(user)\n    return row.name\n")
        pr.update_settings(dict({"verify": True, "check_strictness": "lenient"}, **(settings or {})))
        with mock.patch.object(pr, "OPENCODE_MODELS", self.MODELS), mock.patch.object(pr, "gh", fake_gh), mock.patch.object(pr, "ci_summary", lambda *a: "ci"), \
                mock.patch.object(pr, "run_claude", fake_claude), mock.patch.object(pr, "checkout", lambda *a: tmp), mock.patch.object(pr, "MODELS", pr.MODELS + ("oc_kimi",)):
            pr.run_job("o/a", 1, sha, "oc_kimi", "medium")
            review = pr.load_review("o/a", 1, sha, "oc_kimi")
        return review, calls

    def test_opencode_review_gets_a_cheap_batched_check(self):
        answer = json.dumps({"verdicts": [{"n": 1, "verdict": "confirmed", "reason": "row can be None"}, {"n": 2, "verdict": "wrong", "reason": "range is right"}]})
        review, calls = self.run_opencode(answer)
        self.assertEqual([(c["model"], c["cwd"] is None) for c in calls], [("oc_kimi", False), ("sonnet", False)])
        check = calls[1]
        self.assertIn("You check findings", check["system"])
        self.assertIn("    3     return row.name", check["prompt"])
        self.assertNotIn("Rename variable", check["prompt"])
        grade = review["grade"]
        self.assertEqual((grade["mode"], grade["checker"], grade["confirmed"], grade["dropped"], grade["unchecked"], grade["score"]), ("check", "sonnet", 1, 1, 1, 5.0))
        self.assertEqual([f["title"] for f in review["findings"]], ["Null deref when row is missing", "Rename variable"])
        self.assertIn("### Second check\n- **Confirmed**: Null deref", review["text"])
        self.assertIn("- **Wrong**: Off by one in loop (`src/a.py:21`). range is right", review["text"])
        self.assertFalse(review["verified"])
        self.assertEqual((review["usage"]["opencode"]["total"], review["usage"]["claude"]["total"]), (1100, 400))
        summary = gr.summary()["oc_kimi"]
        self.assertEqual((summary["count"], summary["avg"], summary["precision"], summary["claude_tokens_per_review"]), (1, 5.0, 0.5, 400))
        code, body = pr.GET_ROUTES["/review/api/grades"]("")
        self.assertEqual((code, body["models"]["oc_kimi"]["count"]), (200, 1))

    def test_learning_hints_reach_the_opencode_check(self):
        # The local model and past dismissals used to reach only the Claude reviewer's second check, so "Use the local model in the second
        # check" did nothing for OpenCode reviews. Now the OpenCode check gets them too and may leave a finding out as passed over.
        import local_model as lm
        pr.POST_ROUTES["/review/api/learning"]({"action": "settings", "local_filter": True})
        answer = json.dumps({"verdicts": [{"n": 1, "verdict": "passed_over"}, {"n": 2, "verdict": "passed_over", "reason": "the team keeps these loops"}]})
        with mock.patch.object(lm, "endpoint", lambda: ("http://pc:11434/v1", "review-filter")), mock.patch.object(lm, "predict", lambda repo, it, **kw: "drop"):
            review, calls = self.run_opencode(answer)
        check = calls[1]
        self.assertIn("<local_model>", check["prompt"])
        self.assertIn("Finding 2 (src/a.py: Off by one in loop)", check["prompt"])
        self.assertNotIn("Finding 1 (", check["prompt"].split("<local_model>")[1].split("</local_model>")[0])  # high severity is never sent
        self.assertIn("passed_over", check["system"])
        grade = review["grade"]
        self.assertEqual((grade["passed_over"], grade["dropped"], grade["unverified"], grade["unchecked"]), (1, 0, 1, 1))
        self.assertEqual([f["title"] for f in review["findings"]], ["Null deref when row is missing", "Rename variable"])
        self.assertIn("- **Left out (the team usually leaves this unfixed)**: Off by one in loop", review["text"])

    def test_passed_over_is_ignored_without_learning_hints(self):
        answer = json.dumps({"verdicts": [{"n": 2, "verdict": "passed_over"}]})
        review, calls = self.run_opencode(answer)
        self.assertNotIn("<local_model>", calls[1]["prompt"])
        self.assertNotIn("passed_over", calls[1]["system"])
        self.assertEqual(review["grade"]["passed_over"], 0)
        self.assertIn("Off by one in loop", [f["title"] for f in review["findings"]])

    def test_opus_checker_and_threshold_settings(self):
        review, calls = self.run_opencode(json.dumps({"verdicts": [{"n": 1, "verdict": "confirmed"}]}), {"opencode_checker": "opus", "check_min_severity": "high"})
        self.assertEqual(calls[1]["model"], "opus")
        self.assertEqual(review["grade"]["unchecked"], 2)

    def test_token_cap_skips_the_check(self):
        with mock.patch.object(gr, "RESERVED_TOKENS", 30000):
            review, calls = self.run_opencode("{}", {"claude_cap": 25000})
        self.assertEqual(len(calls), 1)
        self.assertIn("token cap", review["grade"]["summary"])
        self.assertFalse(review["verified"])

    def test_sampled_audit_uses_tools_and_grades(self):
        audit_sha = "0000000a" + "0" * 32
        answer = "Fix first (checked).\n```" + gr.TAG + "\n" + json.dumps({"score": 4, "confirmed": 1, "dropped": 1, "unverified": 1, "reasoning": "weak",
                                                                         "missed": [{"path": "src/a.py", "line": 2, "title": "SQL injection"}], "summary": "Missed SQLi."}) + "\n```\n" + NO_FINDINGS
        review, calls = self.run_opencode(answer, {"audit_every": 5, "claude_cap": 250_000}, sha=audit_sha)
        self.assertEqual([(c["model"], c["cwd"] is not None) for c in calls], [("oc_kimi", True), ("sonnet", True)])
        self.assertIn("This is an audit", calls[1]["system"])
        self.assertEqual(calls[1]["max_turns"], gr.AUDIT_TURNS)
        self.assertEqual((review["grade"]["mode"], review["grade"]["score"], len(review["grade"]["missed"])), ("audit", 4.0, 1))
        self.assertEqual(gr.summary()["oc_kimi"]["missed_per_audit"], 1.0)

    def test_a_partly_audited_review_is_not_counted_as_an_audit(self):
        grade = {"mode": "audit", "checker": "sonnet", "score": 4.0, "confirmed": 1, "dropped": 0, "unverified": 0, "missed": [{"title": "SQLi"}] * 3}
        gr.record("o/a", 1, "a" * 40, "oc_kimi", dict(grade, unaudited_parts=1))
        gr.record("o/a", 2, "b" * 40, "oc_kimi", dict(grade, unaudited_parts=0))
        summary = gr.summary()["oc_kimi"]
        self.assertEqual((summary["count"], summary["audits"], summary["missed_per_audit"]), (2, 1, 3.0))

    def test_claude_reviews_keep_the_same_model_check(self):
        calls = []

        def fake_claude(prompt, system, model, effort, cwd, **kw):
            calls.append(model)
            return "Fix first" + test_pr_review.ONE_FINDING
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        pr.update_settings({"verify": True, "opencode_checker": "opus"})
        with mock.patch.object(pr, "gh", lambda p, accept=None: DIFF.encode() if accept and "diff" in accept else json.dumps({"number": 1, "title": "T", "body": "", "head": {"ref": "h"}, "base": {"ref": "m"}, "changed_files": 1, "additions": 1, "deletions": 0}).encode()), \
                mock.patch.object(pr, "ci_summary", lambda *a: "ci"), mock.patch.object(pr, "run_claude", fake_claude), mock.patch.object(pr, "checkout", lambda *a: tmp):
            pr.run_job("o/a", 1, SHA, "haiku", "low")
        self.assertEqual(calls, ["haiku", "haiku"])
        self.assertIsNone(pr.load_review("o/a", 1, SHA, "haiku")["grade"])

    def test_settings_validation(self):
        for body in ({"opencode_checker": "haiku"}, {"audit_every": 3}, {"claude_cap": 1}, {"check_min_severity": "none"}):
            with self.assertRaises(ValueError):
                pr.update_settings(body)
        self.assertEqual(pr.update_settings({"audit_every": 10, "claude_cap": 0})["audit_every"], 10)


if __name__ == "__main__":
    unittest.main()


class ToolCallInsteadOfReview(unittest.TestCase):
    def test_a_reply_that_is_only_a_printed_tool_call_is_not_a_review(self):
        text = '<\uff5cDSML\uff5c calls>\n<\uff5cDSML\uff5c invoke name="Glob">\n</\uff5cDSML\uff5c invoke>\n</\uff5cDSML\uff5c calls>'
        with mock.patch.object(direct, "open_stream", Wire(sse(text))), mock.patch.object(pr, "secret_values", lambda: []), \
                mock.patch.object(pr, "OPENCODE_MODELS", {"oc_ds": "ds"}), mock.patch.object(pr, "opencode_key", lambda: "oc_sk_x"), \
                self.assertRaises(pr.ReviewerStalled):
            pr.run_claude("p", "s", "oc_ds", "low", None)

    def test_ordinary_reviews_that_mention_tools_still_pass(self):
        ok = mock.Mock(returncode=0, stdout=json.dumps({"type": "result", "result": "Use the Glob tool to find it. A < b | c > d.", "is_error": False, "usage": {}}), stderr="")
        wire = Wire(sse("Use the Glob tool to find it. A < b | c > d."))
        with mock.patch.object(pr, "cli_run", lambda *a, **k: ok), mock.patch.object(pr, "secret_values", lambda: []), mock.patch.object(direct, "open_stream", wire), \
                mock.patch.object(pr, "OPENCODE_MODELS", {"oc_ds": "ds"}), mock.patch.object(pr, "opencode_key", lambda: "oc_sk_x"):
            self.assertIn("Glob", pr.run_claude("p", "s", "oc_ds", "low", None))

    def reply(self, text, model):
        out = mock.Mock(returncode=0, stdout=json.dumps({"type": "result", "result": text, "is_error": False, "usage": {}}), stderr="")
        with mock.patch.object(pr, "cli_run", lambda *a, **k: out), mock.patch.object(pr, "secret_values", lambda: []), mock.patch.object(direct, "open_stream", Wire(sse(text))), \
                mock.patch.object(pr, "OPENCODE_MODELS", {"oc_ds": "ds"}), mock.patch.object(pr, "opencode_key", lambda: "oc_sk_x"):
            return pr.run_claude("p", "s", model, "low", None)

    def test_a_review_that_quotes_or_explains_the_marker_is_kept_on_every_provider_path(self):
        fenced = ("## Review\n\nThe parser in `decode.py` treats a reply as a tool call when it sees the marker. Example of what it must not confuse:\n\n"
                  "```\n<|tool_call\n{\"name\": \"Glob\"}\n```\n\nThe check at line 40 matches anywhere in the text, so a review like this one would be thrown away. "
                  "Match only a reply that starts with the markup.\n")
        prose = "Ask: the marker `<\uff5cDSML\uff5c calls>` is how DeepSeek prints a tool call the CLI did not run. Treat a reply that begins with it as stalled, never one that merely mentions it."
        starts_with_marker = "<\uff5cDSML\uff5c calls> identifies a printed tool-call marker. The parser should not treat this explanation as an invocation."
        starts_with_tool_marker = "<|tool_call is the marker that starts a tool-call payload; it is not a call by itself when explained in prose."
        for model in ("sonnet", "oc_ds"):
            for text in (fenced, prose, starts_with_marker, starts_with_tool_marker):
                with self.subTest(model=model, text=text[:20]):
                    self.assertEqual(self.reply(text, model), text.strip())

    def test_a_bare_or_nearly_bare_tool_call_is_still_stalled_on_every_provider_path(self):
        call = '<\uff5cDSML\uff5c calls>\n<\uff5cDSML\uff5c invoke name="Glob">\n</\uff5cDSML\uff5c invoke>\n</\uff5cDSML\uff5c calls>'
        for model in ("sonnet", "oc_ds"):
            for text in (call, "\n  " + call, "Let me look at the files.\n" + call, "<|tool_call\n{\"name\": \"Read\"}", "<|tool_call|>{\"name\": \"Read\"}", "<|tool_call", "<\uff5cDSML\uff5c calls>"):
                with self.subTest(model=model, text=text[:20]), self.assertRaises(pr.ReviewerStalled):
                    self.reply(text, model)
