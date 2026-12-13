import json
import io
import unittest
from pathlib import Path
from unittest import mock

from test_pr_review import Base  # sets REPOS before pr_review is imported
from test_pipeline import JobCase, SHA, item, draft_text
import grading as gr
import pr_review as pr


def grade(**extra):
    return dict({"mode": "check", "checker": "sonnet", "score": 8.0, "confirmed": 1, "dropped": 0, "unverified": 0, "unchecked": 0, "missed": []}, **extra)


class GradeHistory(Base):
    def setUp(self):
        super().setUp()
        gr.path().unlink(missing_ok=True)

    def test_an_ungraded_rerun_removes_the_score_of_the_review_it_replaced(self):
        gr.record("o/a", 1, SHA, "oc_kimi", grade(), {"claude": {"total": 100}})
        gr.record("o/a", 2, SHA, "oc_kimi", grade(score=6.0), {"claude": {"total": 300}})
        self.assertEqual(gr.summary()["oc_kimi"]["count"], 2)
        gr.record_ungraded("o/a", 1, SHA, "oc_kimi")
        summary = gr.summary()["oc_kimi"]
        self.assertEqual((summary["count"], summary["avg"], summary["claude_tokens_per_review"]), (1, 6.0, 300))

    def test_a_later_graded_run_counts_again_after_an_ungraded_one(self):
        gr.record("o/a", 1, SHA, "oc_kimi", grade())
        gr.record_ungraded("o/a", 1, SHA, "oc_kimi")
        gr.record("o/a", 1, SHA, "oc_kimi", grade(score=9.0))
        self.assertEqual((gr.summary()["oc_kimi"]["count"], gr.summary()["oc_kimi"]["avg"]), (1, 9.0))

    def test_the_summary_shows_how_many_findings_were_settled_and_how_many_were_not(self):
        gr.record("o/a", 1, SHA, "oc_kimi", grade(confirmed=1, unverified=3, unchecked=2))
        summary = gr.summary()["oc_kimi"]
        self.assertEqual((summary["precision"], summary["settled"], summary["unsettled"], summary["unchecked"]), (1.0, 1, 3, 2))

    def test_the_route_says_when_older_records_were_left_out(self):
        with mock.patch.object(gr, "MAX_LINES", 5):
            for n in range(4):
                gr.record("o/a", n, SHA, "oc_kimi", grade())
            self.assertFalse(gr.route("")[1]["window"]["truncated"])
            for _ in range(5):
                gr.record("o/a", 1, SHA, "oc_kimi", grade())
            code, body = gr.route("")
            self.assertEqual((code, body["window"]), (200, {"limit": 5, "truncated": True}))
            self.assertEqual(body["models"]["oc_kimi"]["count"], 1)


class BoundedReads(Base):
    def lines(self, count):
        path = pr.DATA / "history-test.jsonl"
        path.write_text("".join(json.dumps({"n": n, "pad": "x" * 30}) + "\n" for n in range(count)), encoding="utf-8")
        self.addCleanup(path.unlink)
        return path

    def test_the_tail_is_the_last_lines_whatever_the_block_size(self):
        path = self.lines(200)
        for limit in (1, 7, 199, 200, 500):
            for block in (16, 100, 65536):
                got = [json.loads(line)["n"] for line in pr.tail_lines(path, limit, block)]
                self.assertEqual(got, list(range(max(0, 200 - limit), 200)), (limit, block))

    def test_a_file_without_a_final_newline_and_an_empty_file(self):
        path = pr.DATA / "tail-test.txt"
        self.addCleanup(path.unlink)
        path.write_bytes(b"a\nb\nc")
        self.assertEqual(pr.tail_lines(path, 2, 2), ["b", "c"])
        path.write_bytes(b"")
        self.assertEqual(pr.tail_lines(path, 2), [])

    def test_feedback_cases_never_load_the_whole_file(self):
        path = pr.DATA / "feedback.jsonl"
        path.write_text("".join(json.dumps({"n": n}) + "\n" for n in range(300)), encoding="utf-8")
        self.addCleanup(path.unlink)
        with mock.patch.object(Path, "read_text", side_effect=AssertionError("read the whole file")):
            self.assertEqual([c["n"] for c in pr.feedback_cases(limit=3)], [297, 298, 299])
        self.assertEqual(pr.feedback_cases(limit=0), [])

    def test_a_missing_history_reads_as_empty(self):
        (pr.DATA / "feedback.jsonl").unlink(missing_ok=True)
        gr.path().unlink(missing_ok=True)
        self.assertEqual((pr.feedback_cases(), gr.read()), ([], ([], False)))

    def test_a_newline_free_record_cannot_exceed_the_total_byte_budget(self):
        class Counted(io.BytesIO):
            def read(self, size=-1):
                requested.append(size)
                return super().read(size)

        for block in (7, 1024):
            requested = []
            with mock.patch.object(pr, "TAIL_MAX_BYTES", 128), mock.patch("builtins.open", return_value=Counted(b"x" * 4096)):
                self.assertEqual(pr.tail_lines("unused", 100, block, with_truncation=True), ([], True))
            self.assertTrue(requested)
            self.assertTrue(all(size > 0 for size in requested))
            self.assertLessEqual(sum(requested), 128)

    def test_byte_cut_never_returns_a_json_shaped_fragment_as_a_record(self):
        path = pr.DATA / "tail-cut.jsonl"
        suffix = b'{"fake":true}\n{"n":2}\n'
        path.write_bytes(b"unfinished-record-" * 100 + suffix)
        with mock.patch.object(pr, "TAIL_MAX_BYTES", len(suffix)):
            lines, truncated = pr.tail_lines(path, 100, with_truncation=True)
        self.assertEqual(([json.loads(line) for line in lines], truncated), ([{"n": 2}], True))

    def test_recent_complete_lines_survive_an_oversized_older_record(self):
        path = pr.DATA / "tail-recent.jsonl"
        recent = [json.dumps({"n": n, "text": "é"}, ensure_ascii=False) for n in (1, 2)]
        path.write_bytes(b"x" * 4096 + b"\n" + ("\n".join(recent) + "\n").encode())
        with mock.patch.object(pr, "TAIL_MAX_BYTES", 128):
            self.assertEqual(pr.tail_lines(path, 100, block=13, with_truncation=True), (recent, True))

    def test_grades_and_feedback_report_byte_window_truncation(self):
        entry = {"repo": "o/a", "number": 1, "sha": SHA, "model": "sonnet", "at": 1}
        data = b"x" * 4096 + b"\n" + json.dumps(entry).encode() + b"\n"
        gr.path().write_bytes(data)
        (pr.DATA / "feedback.jsonl").write_bytes(data)
        with mock.patch.object(pr, "TAIL_MAX_BYTES", 256):
            self.assertEqual(gr.read(), ([entry], True))
            self.assertEqual(pr.feedback_cases(with_truncation=True), ([entry], True))
            self.assertTrue(gr.route("")[1]["window"]["truncated"])

    def test_a_short_read_does_not_join_a_partial_record_to_older_bytes(self):
        class Shrinking(io.BytesIO):
            def read(self, size=-1):
                return super().read(max(0, size - 1))

        with mock.patch("builtins.open", return_value=Shrinking(b'{"n":1}\n{"n":2}\n')):
            self.assertEqual(pr.tail_lines("unused", 2, with_truncation=True), ([], True))


class UngradedRerunThroughAJob(JobCase):
    def test_a_graded_run_followed_by_a_run_without_a_check_leaves_no_score(self):
        gr.path().unlink(missing_ok=True)
        answer = json.dumps({"verdicts": [{"n": 1, "verdict": "confirmed"}]})
        first = self.run_job(draft=draft_text([item()]), answer=answer, settings={"check_min_severity": "low"})
        self.assertEqual(first["grade"]["confirmed"], 1)
        self.assertEqual(gr.summary()["oc_kimi"]["count"], 1)
        second = self.run_job(draft=draft_text([item()]), settings={"verify": False})
        self.assertIsNone(second["grade"])
        self.assertNotIn("oc_kimi", gr.summary())


if __name__ == "__main__":
    unittest.main()
