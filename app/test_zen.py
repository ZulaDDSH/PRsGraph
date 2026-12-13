import io
import os
import unittest
import urllib.error
from unittest import mock

from test_pr_review import Base  # sets REPOS before pr_review is imported
import brain
import local_model
import pr_review as pr
import reviewer
import triage
import zen


class OpenCodeZen(Base):
    def setUp(self):
        super().setUp()
        zen.ZEN_DOWN["until"] = 0.0
        zen.GO_DOWN["until"] = 0.0
        zen.EMBED_DOWN["until"] = 0.0

    def test_triage_uses_opencode_zen_when_key_is_set(self):
        diff = "diff --git a/src/a.py b/src/a.py\n--- a/src/a.py\n+++ b/src/a.py\n@@ -1 +1 @@\n-x = 1\n+x = 2\n"
        answer = "src/a.py | 2 | updates x | check callers of x"
        with mock.patch.dict(os.environ, {"OPENCODE_API_KEY": "zen-key", "LOCAL_MODEL_URL": "", "LOCAL_MODEL_NAME": ""}), \
                mock.patch.object(zen, "complete", return_value=answer) as zc, \
                mock.patch.object(local_model, "call", side_effect=AssertionError("should not call local")):
            out = triage.run(diff)
        zc.assert_called_once()
        self.assertEqual(zc.call_args.kwargs["model"], "deepseek-v4.1-flash-free")
        self.assertIn("Look first at:\n- src/a.py: check callers of x", out)

    def test_429_triggers_zen_cooldown_and_falls_back_to_cheap_go_model(self):
        diff = "diff --git a/src/a.py b/src/a.py\n--- a/src/a.py\n+++ b/src/a.py\n@@ -1 +1 @@\n-x = 1\n+x = 2\n"
        err = urllib.error.HTTPError("https://opencode.ai/zen/v1/chat/completions", 429, "Too Many Requests", {}, io.BytesIO(b"Free usage limit reached"))
        with mock.patch.dict(os.environ, {"OPENCODE_API_KEY": "zen-key", "LOCAL_MODEL_URL": "", "LOCAL_MODEL_NAME": ""}), \
                mock.patch.object(pr, "OPENCODE_MODELS", {"oc_kimi": "kimi-k3", "oc_glm_flash": "glm-5-flash"}), \
                mock.patch.object(zen, "call", side_effect=err) as zcall, \
                mock.patch.object(zen, "go_call", return_value={"content": [{"type": "text", "text": "src/a.py | 2 | updates x | check callers of x"}]}) as gcall:
            out1 = triage.run(diff)
            out2 = triage.run(diff)
        self.assertEqual(zcall.call_count, 1)  # 2nd call skips Zen due to cooldown
        self.assertEqual(gcall.call_count, 2)
        self.assertEqual(gcall.call_args.args[0]["model"], "glm-5-flash")
        self.assertIn("Look first at:\n- src/a.py: check callers of x", out1)
        self.assertIn("Look first at:\n- src/a.py: check callers of x", out2)

    def test_triage_skips_expensive_models_on_fallback(self):
        diff = "diff --git a/src/a.py b/src/a.py\n--- a/src/a.py\n+++ b/src/a.py\n@@ -1 +1 @@\n-x = 1\n+x = 2\n"
        with mock.patch.dict(os.environ, {"OPENCODE_API_KEY": "zen-key", "LOCAL_MODEL_URL": "", "LOCAL_MODEL_NAME": ""}), \
                mock.patch.object(pr, "OPENCODE_MODELS", {"oc_pro": "deepseek-v4-pro", "oc_max": "qwen3.8-max"}), \
                mock.patch.object(zen, "complete", return_value=""), \
                mock.patch.object(pr, "run_claude", side_effect=AssertionError("should not call claude")):
            self.assertEqual(triage.run(diff), "")

    def test_local_context_runs_zen_triage_even_when_local_pc_is_off(self):
        plan = {"files": [("src/a.py", 1, 1)], "parts": ["d"], "complete": True}
        with mock.patch.dict(os.environ, {"OPENCODE_API_KEY": "zen-key", "LOCAL_MODEL_URL": "", "LOCAL_MODEL_NAME": ""}), \
                mock.patch.object(triage, "run", return_value="<pre_read>Z</pre_read>\n"):
            text, found = reviewer.local_context("o/a", 1, None, "diff", plan)
        self.assertEqual((text, found), ("<pre_read>Z</pre_read>\n", False))

    def test_run_helper_uses_zen_then_go_fallback_then_default_helper(self):
        with mock.patch.dict(os.environ, {"OPENCODE_API_KEY": "zen-key"}), \
                mock.patch.object(zen, "complete", return_value="zen-reply") as zc, \
                mock.patch.object(pr, "run_claude", side_effect=AssertionError("should not call claude")):
            self.assertEqual(reviewer.run_helper("p", "SYS", "sonnet"), "zen-reply")
        zc.assert_called_once()

        with mock.patch.dict(os.environ, {"OPENCODE_API_KEY": "zen-key", "OPENCODE_TRIAGE_FALLBACK": "glm-5-flash"}), \
                mock.patch.object(zen, "complete", return_value=""), \
                mock.patch.object(zen, "go_complete", return_value="go-reply") as gc, \
                mock.patch.object(pr, "run_claude", side_effect=AssertionError("should not call claude")):
            self.assertEqual(reviewer.run_helper("p", "SYS", "sonnet"), "go-reply")
        gc.assert_called_once()

        with mock.patch.dict(os.environ, {"OPENCODE_API_KEY": "zen-key", "OPENCODE_TRIAGE_FALLBACK": "off"}), \
                mock.patch.object(zen, "complete", return_value=""), \
                mock.patch.object(pr, "run_claude", return_value="fallback-reply") as rc:
            self.assertEqual(reviewer.run_helper("p", "SYS", "sonnet"), "fallback-reply")
        rc.assert_called_once()

        with mock.patch.dict(os.environ, {"OPENCODE_API_KEY": "zen-key", "OPENCODE_TRIAGE_FALLBACK": "off"}), \
                mock.patch.object(zen, "complete", return_value="unformatted chatter"), \
                mock.patch.object(pr, "run_claude", return_value="accepted-reply") as rc2:
            self.assertEqual(reviewer.run_helper("p", "SYS", "sonnet", accept=lambda r: r == "accepted-reply"), "accepted-reply")
        rc2.assert_called_once()

    def test_go_reply_in_a_plain_json_fence_is_accepted_without_calling_claude(self):
        reply = '```json\n{"previous": [], "new": [{"path": "a.py", "line": 3, "severity": "medium", "kind": "other", "title": "Null deref"}]}\n```'
        with mock.patch.dict(os.environ, {"OPENCODE_API_KEY": "zen-key", "OPENCODE_TRIAGE_FALLBACK": "glm-5-flash"}), \
                mock.patch.object(zen, "complete", return_value=""), \
                mock.patch.object(zen, "go_call", return_value={"content": [{"type": "text", "text": reply}]}), \
                mock.patch.dict(zen.GO_DOWN, {"until": 0}), \
                mock.patch.object(pr, "run_claude", side_effect=AssertionError("should not call claude")):
            got = reviewer.run_helper("p", "SYS", "sonnet", accept=reviewer.findings.listed)
        self.assertTrue(reviewer.findings.listed(got))
        with mock.patch.dict(os.environ, {"OPENCODE_API_KEY": "zen-key"}), mock.patch.dict(zen.ZEN_DOWN, {"until": 0}), \
                mock.patch.object(zen, "call", return_value={"choices": [{"message": {"content": reply}}]}):
            self.assertTrue(reviewer.findings.listed(zen.complete("SYS", "p", model="m")))

    def test_coerce_block_retags_only_a_lone_findings_fence(self):
        fd = zen.findings
        body = '{"previous": [], "new": []}'
        self.assertEqual(fd.coerce_block("```json\n" + body + "\n```"), "```" + fd.TAG + "\n" + body + "\n```")
        self.assertEqual(fd.coerce_block("```\n" + body + "\n```"), "```" + fd.TAG + "\n" + body + "\n```")
        for untouched in ("```json\n{\"other\": 1}\n```", "```json\n{not json\n```", "plain chatter", "", "```json\n" + body + "\n```\n```json\n" + body + "\n```",
                          "```" + fd.TAG + "\n" + body + "\n```"):
            self.assertEqual(fd.coerce_block(untouched), untouched)

    def test_brain_embeddings_use_zen_and_cooldown_on_429(self):
        vec = [1.0] * brain.DIM
        err = urllib.error.HTTPError("https://opencode.ai/zen/v1/embeddings", 429, "Too Many Requests", {}, io.BytesIO(b"limit"))
        with mock.patch.dict(os.environ, {"OPENCODE_API_KEY": "zen-key", "OPENCODE_EMBED_MODEL": "bge-m3", "LOCAL_MODEL_URL": "", "LOCAL_MODEL_NAME": ""}), \
                mock.patch.object(zen, "embed_call", return_value={"data": [{"index": 0, "embedding": vec}]}) as ec:
            out = brain.embed(["def foo(): pass"], "code")
        ec.assert_called_once()
        self.assertEqual(ec.call_args.args[0]["model"], "bge-m3")
        self.assertEqual(len(out), 1)

        with mock.patch.dict(os.environ, {"OPENCODE_API_KEY": "zen-key", "OPENCODE_EMBED_MODEL": "bge-m3", "LOCAL_MODEL_URL": "http://pc:11434/v1", "LOCAL_MODEL_NAME": "m"}), \
                mock.patch.object(zen, "embed_call", side_effect=err), \
                mock.patch.object(local_model, "call", return_value={"data": [{"index": 0, "embedding": vec}]}) as lc:
            out2 = brain.embed(["def foo(): pass"], "code")
        lc.assert_called_once()
        self.assertGreater(zen.EMBED_DOWN["until"], 0.0)
        self.assertEqual(len(out2), 1)

    def test_second_check_filter_uses_zen_and_go_fallback_without_local_pc(self):
        pr.POST_ROUTES["/review/api/learning"]({"action": "settings", "local_filter": True})
        item = {"path": "a.py", "line": 1, "severity": "low", "kind": "style", "title": "Rename x", "summary": "s"}
        with mock.patch.dict(os.environ, {"OPENCODE_API_KEY": "zen-key", "LOCAL_MODEL_URL": "", "LOCAL_MODEL_NAME": "", "OPENCODE_TRIAGE_FALLBACK": "glm-5-flash"}), \
                mock.patch.object(zen, "complete", return_value=""), \
                mock.patch.object(zen, "go_complete", return_value="drop"):
            section, named = local_model.hinted_for("o/a", [item])
        self.assertEqual(named, {1})
        self.assertIn("Finding 1 (a.py: Rename x)", section)

    def test_without_any_embeddings_provider_the_code_index_runs_on_keywords(self):
        import pathlib, tempfile
        pr.POST_ROUTES["/review/api/learning"]({"action": "settings", "local_filter": True})
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            (root / "src").mkdir()
            (root / "src" / "changed.py").write_text("def load_save_file(path):\n    return read_save_file(path)\n" * 4, encoding="utf-8")
            (root / "src" / "caller.py").write_text("def open_slot(path):\n    data = read_save_file(path)\n    return load_save_file(data)\n" * 4, encoding="utf-8")
            (root / "src" / "other.py").write_text("class Gallery:\n    def render_thumbnail(self, pixels):\n        return pixels\n" * 4, encoding="utf-8")
            diff = ("diff --git a/src/changed.py b/src/changed.py\n--- a/src/changed.py\n+++ b/src/changed.py\n@@ -0,0 +1 @@\n"
                    "+def load_save_file(path, retries):\n+    return read_save_file(path, retries)  # load the save file again\n+    # read_save_file handles the save path\n")
            plan = {"files": [("src/changed.py", 1, 1)], "parts": [diff], "complete": True}
            with mock.patch.dict(os.environ, {"OPENCODE_API_KEY": "", "LOCAL_MODEL_URL": "", "LOCAL_MODEL_NAME": ""}), \
                    mock.patch.object(triage, "run", return_value=""), \
                    mock.patch.object(pr, "run_claude") as rc:
                self.assertEqual(brain.embed_model(), brain.LEXICAL)
                text, found = reviewer.local_context("o/a", 1, root, diff, plan)
        rc.assert_not_called()
        self.assertIn("src/caller.py", text)
        self.assertNotIn("src/other.py", text)


if __name__ == "__main__":
    unittest.main()
