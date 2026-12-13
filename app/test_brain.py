import json
import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from test_pr_review import Base  # sets REPOS before pr_review is imported
import pr_review as pr
import brain
import local_model
import reviewer
import triage

ENV = {"LOCAL_MODEL_URL": "http://pc:11434/v1", "LOCAL_MODEL_NAME": "review-filter"}
CODE_A = "def parse_options(raw):\n    # split the raw record option text into name and value pairs\n" + "".join(f"    value_{i} = raw.get('option_{i}')\n" for i in range(12))
CODE_B = "def render_scene(camera):\n    # draw the mesh with the light and shadow pass\n" + "".join(f"    shade_{i} = camera.light_{i}\n" for i in range(12))


def vector(text):
    """A bag of words hashed into 768 numbers: texts that share words get a high cosine, so retrieval can be tested without a model."""
    v = [0.0] * 768
    for word in re.findall(r"[a-z_]+", text.lower()):
        v[sum(map(ord, word)) % 256] += 1.0
    return v


def fake_call(path, payload=None, timeout=15):
    if path == "/embeddings":
        fake_call.sent += len(payload["input"])
        return {"data": [{"index": i, "embedding": vector(t)} for i, t in enumerate(payload["input"])]}
    return {"choices": [{"message": {"content": fake_call.chat}}]}


fake_call.sent = 0
fake_call.chat = ""


def add_diff(path, code):
    return f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n@@ -0,0 +1 @@\n" + "".join("+" + line + "\n" for line in code.splitlines())


class DiffQueries(unittest.TestCase):
    def test_added_text_that_starts_with_plus_signs_is_still_queried(self):
        code = "++counter_" + "x" * 50
        diff = add_diff("c.cpp", code) + "diff --git a/d.py b/d.py\n--- a/d.py\n+++ b/d.py\n@@ -1 +0,0 @@\n--- removed\n"
        queries, touched = brain.diff_files(diff)
        self.assertEqual(queries, [("c.cpp", code)])
        self.assertEqual(touched, {"c.cpp", "d.py"})
        self.assertEqual(brain.diff_files(add_diff("e.py", "short"))[0], [])


class Index(Base):
    def setUp(self):
        super().setUp()
        fake_call.sent = 0
        for patcher in (mock.patch.object(local_model, "call", fake_call), mock.patch.object(local_model, "endpoint", lambda: ("http://pc:11434/v1", "m"))):
            patcher.start()
            self.addCleanup(patcher.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "a.py").write_text(CODE_A)
        (self.root / "b.py").write_text(CODE_B)
        (self.root / "node_modules").mkdir()
        (self.root / "node_modules" / "skip.py").write_text(CODE_A)
        (self.root / "image.png").write_bytes(b"\0\1\2")

    def test_index_covers_source_files_only_and_skips_unchanged_ones(self):
        first = brain.update("o/a", self.root)
        self.assertEqual((first["files"], first["pending"]), (2, 0))
        sent = fake_call.sent
        self.assertGreater(sent, 0)
        brain.update("o/a", self.root)
        self.assertEqual(fake_call.sent, sent)

    def test_a_changed_file_is_embedded_again_and_a_deleted_one_is_dropped(self):
        brain.update("o/a", self.root)
        sent = fake_call.sent
        (self.root / "a.py").write_text(CODE_A + "    extra = raw.get('more')\n")
        (self.root / "b.py").unlink()
        out = brain.update("o/a", self.root)
        self.assertEqual(out["files"], 1)
        self.assertGreater(fake_call.sent, sent)
        self.assertEqual({c["p"] for c in brain.load("o/a")[1]}, {"a.py"})

    def test_an_unchanged_checkout_does_not_write_a_new_generation(self):
        brain.update("o/a", self.root)
        gen = brain.current_gen(brain.folder("o/a"))
        brain.update("o/a", self.root)
        self.assertEqual(brain.current_gen(brain.folder("o/a")), gen)

    def test_the_index_is_read_from_disk_once_per_generation(self):
        brain.update("o/a", self.root)
        root = brain.folder("o/a")
        first = brain.load("o/a")
        (root / brain.current_gen(root) / "vectors.bin").write_bytes(b"")
        self.assertIs(brain.load("o/a")[1], first[1])

    def test_a_zero_budget_keeps_the_work_for_next_time(self):
        out = brain.update("o/a", self.root, budget=0)
        self.assertEqual((out["files"], out["pending"]), (0, 2))
        self.assertEqual(brain.update("o/a", self.root)["pending"], 0)

    def test_two_reviews_of_one_repository_update_its_index_one_at_a_time(self):
        import threading
        inside, most, guard = [0], [0], threading.Lock()

        def slow(repo, root, budget=150):
            with guard:
                inside[0] += 1
                most[0] = max(most[0], inside[0])
            threading.Event().wait(0.05)
            with guard:
                inside[0] -= 1

        with mock.patch.object(brain, "_update", slow):
            threads = [threading.Thread(target=brain.update, args=("o/a", self.root)) for _ in range(3)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        self.assertEqual(most[0], 1)

    def test_related_code_finds_similar_code_in_files_the_diff_does_not_touch(self):
        brain.update("o/a", self.root)
        diff = add_diff("new.py", CODE_A.replace("parse_options", "parse_record_options"))
        out = brain.related_code("o/a", diff)
        self.assertIn("a.py:1-", out)
        self.assertNotIn("b.py", out)
        self.assertIn("<related_code>", out)

    def test_related_code_leaves_out_the_files_the_pull_request_changes(self):
        brain.update("o/a", self.root)
        self.assertEqual(brain.related_code("o/a", add_diff("a.py", CODE_A + "    more = 1\n")), "")

    def test_no_index_means_no_section(self):
        self.assertEqual(brain.related_code("o/a", add_diff("new.py", CODE_A)), "")

    def test_a_different_embeddings_model_ignores_the_old_index(self):
        brain.update("o/a", self.root)
        with mock.patch.dict(os.environ, {"LOCAL_EMBED_MODEL": "other-model"}):
            self.assertEqual(brain.load("o/a")[1], [])

    def test_earlier_findings_in_the_same_files_but_not_the_same_pull_request(self):
        folder = pr.DATA / "findings" / "o__a"
        folder.mkdir(parents=True)
        finding = {"path": "a.py", "line": 7, "severity": "medium", "title": "Option parser drops empty values", "status": "resolved"}
        (folder / "4-sonnet.json").write_text(json.dumps({"findings": [finding, dict(finding, path="z.py", title="elsewhere")]}))
        (folder / "5-sonnet.json").write_text(json.dumps({"findings": [dict(finding, title="same pull request")]}))
        out = brain.earlier_findings("o/a", {"a.py"}, 5)
        self.assertIn("#4 a.py:7 [medium] Option parser drops empty values (resolved)", out)
        self.assertNotIn("elsewhere", out)
        self.assertNotIn("same pull request", out)
        self.assertEqual(brain.earlier_findings("o/a", {"q.py"}, 5), "")


class Triage(Base):
    ANSWER = "src/a.py | 3 | adds a retry loop | check the loop ends\nsrc/b.md | 0 | docs only | nothing\nnot/in/diff.py | 3 | x | y\nsome chatter"

    def test_parse_keeps_only_lines_for_files_in_the_diff(self):
        rows = triage.parse(self.ANSWER, {"src/a.py", "src/b.md"})
        self.assertEqual(rows, {"src/a.py": (3, "adds a retry loop", "check the loop ends"), "src/b.md": (0, "docs only", "nothing")})

    def test_batches_keep_each_call_small(self):
        blocks = [(f"f{i}.py", "x" * 5000) for i in range(7)]
        sizes = [len(g) for g in triage.batches(blocks)]
        self.assertEqual(sum(sizes), 7)
        self.assertTrue(all(s * 5000 <= triage.MAX_BATCH_CHARS for s in sizes))

    def test_run_builds_the_section_with_the_risky_files_first(self):
        diff = add_diff("src/a.py", CODE_A) + add_diff("src/b.md", "# docs only\n" + "text " * 20)
        fake_call.chat = self.ANSWER
        with mock.patch.dict(os.environ, ENV), mock.patch.object(local_model, "call", fake_call):
            out = triage.run(diff)
        self.assertIn("<pre_read>", out)
        self.assertIn("Look first at:\n- src/a.py: check the loop ends", out)
        self.assertIn("- src/b.md (risk 0): docs only", out)
        self.assertNotIn("not/in/diff.py", out)

    def test_a_quoted_path_is_a_file_of_the_diff_and_its_missing_row_is_disclosed(self):
        quoted = add_diff("x", CODE_B).replace("a/x", r'"a/caf\303\251.py"').replace("b/x", r'"b/caf\303\251.py"')
        diff = quoted + add_diff("src/a.py", CODE_A)
        self.assertEqual([p for p, _ in triage.file_blocks(diff)], ["café.py", "src/a.py"])
        fake_call.chat = "src/a.py | 3 | adds a retry loop | check the loop ends"
        with mock.patch.dict(os.environ, ENV), mock.patch.object(local_model, "call", fake_call):
            out = triage.run(diff)
        self.assertIn("1 of 2 files have no line below", out)
        self.assertNotIn("read the whole diff", out)

    def test_run_is_empty_when_the_model_is_not_set_or_says_nothing_usable(self):
        with mock.patch.dict(os.environ, {"LOCAL_MODEL_URL": "", "LOCAL_MODEL_NAME": ""}):
            self.assertEqual(triage.run(add_diff("a.py", CODE_A)), "")
        fake_call.chat = "I cannot help."
        with mock.patch.dict(os.environ, ENV), mock.patch.object(local_model, "call", fake_call):
            self.assertEqual(triage.run(add_diff("a.py", CODE_A)), "")


class LocalContext(Base):
    PLAN = {"files": [("a.py", 3, 0)], "parts": ["d"], "complete": True}

    def on(self):
        pr.POST_ROUTES["/review/api/learning"]({"action": "settings", "local_filter": True})
        for patcher in (mock.patch.dict(os.environ, ENV), mock.patch.object(local_model, "status", lambda: {"set": True, "reachable": True, "model": "m", "has_model": True})):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_off_when_the_local_model_is_off_or_unreachable(self):
        with mock.patch.dict(os.environ, ENV):
            self.assertEqual(reviewer.local_context("o/a", 1, "/w", "diff", self.PLAN), ("", False))
        self.on()
        with mock.patch.object(local_model, "status", lambda: {"set": True, "reachable": False, "model": "m", "has_model": False}):
            self.assertEqual(reviewer.local_context("o/a", 1, "/w", "diff", self.PLAN), ("", False))

    def test_sections_are_joined_and_found_is_true_when_the_index_has_related_code(self):
        self.on()
        with mock.patch.object(brain, "update", lambda *a, **k: {"files": 5, "chunks": 9, "pending": 0}), mock.patch.object(brain, "related_code", lambda *a, **k: "<related_code>R</related_code>\n"), \
                mock.patch.object(brain, "earlier_findings", lambda *a, **k: "<earlier_findings>E</earlier_findings>\n"), mock.patch.object(triage, "run", lambda *a, **k: "<pre_read>T</pre_read>\n"):
            text, found = reviewer.local_context("o/a", 1, "/w", "diff", self.PLAN)
        self.assertTrue(found)
        for part in ("<related_code>", "<earlier_findings>", "<pre_read>"):
            self.assertIn(part, text)

    def test_each_step_can_fail_without_failing_the_review(self):
        self.on()
        boom = mock.Mock(side_effect=OSError("tunnel down"))
        with mock.patch.object(brain, "update", boom), mock.patch.object(brain, "related_code", boom), mock.patch.object(brain, "earlier_findings", boom), mock.patch.object(triage, "run", boom):
            self.assertEqual(reviewer.local_context("o/a", 1, "/w", "diff", self.PLAN), ("", False))

    def test_without_a_checkout_it_still_searches_the_saved_index(self):
        self.on()
        update = mock.Mock()
        with mock.patch.object(brain, "update", update), mock.patch.object(brain, "related_code", lambda *a, **k: "R\n"), mock.patch.object(brain, "earlier_findings", lambda *a, **k: ""), \
                mock.patch.object(triage, "run", lambda *a, **k: ""):
            self.assertEqual(reviewer.local_context("o/a", 1, None, "diff", self.PLAN), ("R"+chr(10), True))
        update.assert_not_called()


class EmbeddingAnswers(Index):
    def answer(self, mutate):
        def call(path, payload=None, timeout=15):
            rows = [{"index": i, "embedding": vector(t)} for i, t in enumerate(payload["input"])]
            return {"data": mutate(rows)}
        return mock.patch.object(local_model, "call", call)

    def test_rows_out_of_order_are_put_back_in_request_order(self):
        with self.answer(lambda rows: rows[::-1]):
            out = brain.embed(["alpha one", "beta two two"], "search_document")
        self.assertEqual([list(v)[:3] for v in out], [list(v)[:3] for v in brain.embed(["alpha one", "beta two two"], "search_document")])
        self.assertNotEqual(list(out[0]), list(out[1]))

    def test_a_repeated_and_a_missing_index_are_refused(self):
        with self.answer(lambda rows: [rows[0], dict(rows[0])]), self.assertRaises(ValueError):
            brain.embed(["alpha one", "beta two two"], "search_document")

    def test_out_of_order_response_with_missing_or_invalid_index_is_refused(self):
        for index in (None, True, "1", []):
            def mutate(rows):
                missing = dict(rows[1])
                if index is None:
                    del missing["index"]
                else:
                    missing["index"] = index
                return [missing, rows[0]]
            with self.subTest(index=index), self.answer(mutate), self.assertRaises(ValueError):
                brain.embed(["alpha one", "beta two two"], "search_document")

    def test_a_missing_row_an_extra_row_and_a_short_vector_are_refused(self):
        for mutate in (lambda rows: rows[:1], lambda rows: rows + [dict(rows[0], index=2)], lambda rows: [rows[0], dict(rows[1], embedding=rows[1]["embedding"][:10])],
                       lambda rows: [rows[0], dict(rows[1], embedding=["x"] * 300)], lambda rows: [rows[0], dict(rows[1], embedding=[float("nan")] * 300)]):
            with self.answer(mutate), self.assertRaises(ValueError):
                brain.embed(["alpha one", "beta two two"], "search_document")

    def test_a_malformed_answer_leaves_the_previous_index_in_place(self):
        brain.update("o/a", self.root)
        before = brain.load("o/a")
        (self.root / "a.py").write_text(CODE_A + "    extra = raw.get('more')\n")
        with self.answer(lambda rows: rows[:-1]), self.assertRaises(ValueError):
            brain.update("o/a", self.root)
        after = brain.load("o/a")
        self.assertEqual((before[0], before[1]), (after[0], after[1]))
        self.assertEqual([list(v) for v in before[2]], [list(v) for v in after[2]])


class ComposeEnvironment(unittest.TestCase):
    def test_the_custom_embedding_and_triage_model_names_reach_the_container(self):
        root = Path(__file__).resolve().parent.parent
        compose = (root / "docker-compose.yml").read_text(encoding="utf-8")
        example = (root / ".env.example").read_text(encoding="utf-8")
        for name in ("LOCAL_EMBED_MODEL", "LOCAL_TRIAGE_MODEL"):
            self.assertRegex(compose, rf"(?m)^\s+{name}: \$\{{{name}:-\}}$")
            self.assertIn(name + "=", example)


if __name__ == "__main__":
    unittest.main()
