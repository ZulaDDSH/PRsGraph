"""Settings presets (presets.py): every setting is covered, the reviewer fits the server, applying saves both kinds of settings, and no key is ever involved."""
import json
import re
import shutil
import tempfile
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import test_pr_review as tp  # sets REPOS before pr_review is imported; imported as a module so its tests do not run twice
import test_grading as tg
import pr_review as pr
import learning as lr
import presets as ps

OC = {"oc_kimi_k3": "kimi-k3", "oc_glm_5_3": "glm-5.3"}
PICKS = {"default_reviewer": lambda v: v in ("claude", "meta", "opencode"), "claude_model": lambda v: v in pr.CLAUDE_MODELS, "meta_model": lambda v: v in pr.META_MODELS, "opencode_model": lambda v: v in OC, "helper_model": lambda v: v == "" or v in OC}


def servers():
    """The server with and without OpenCode models listed."""
    return (mock.patch.multiple(pr, OPENCODE_MODELS={}, MODELS=pr.CLAUDE_MODELS), mock.patch.multiple(pr, OPENCODE_MODELS=OC, MODELS=pr.CLAUDE_MODELS + tuple(OC)))


def reviewer_of(main):
    """(reviewer, model) from resolved settings, whether the server splits the reviewer picks or keeps one default_model. The OpenCode model
    itself is kept by every preset, so it reads as "kept"."""
    if "default_reviewer" in main:
        return (main["default_reviewer"], main["claude_model"] if main["default_reviewer"] == "claude" else "kept")
    return ("opencode", "kept") if main["default_model"] in OC else ("claude", main["default_model"])


class Coverage(tp.Base):
    def test_every_setting_is_set_by_every_preset_or_kept(self):
        for server in servers():
            with server:
                current, learn_now = pr.load_settings(), lr.settings()
                main_keys = set(current) - set(ps.KEEP) - ({"default_model"} if ps.has_picks(current) else set())
                for p in ps.PRESETS:
                    main, learn = ps.resolve(p, current)
                    self.assertEqual(set(main), main_keys, p["id"])
                    self.assertEqual(set(learn), set(learn_now) - set(ps.KEEP), p["id"])

    def test_preset_values_are_known_and_valid(self):
        self.assertEqual(len(ps.BY_ID), len(ps.PRESETS))
        for p in ps.PRESETS:
            self.assertIn(p["reviewer"], ps.REVIEWERS)
            self.assertIn(p["claude_model"], pr.CLAUDE_MODELS)
            self.assertLessEqual(set(p["settings"]), set(pr.DEFAULTS) - {"default_model"}, p["id"])
            for k, v in p["settings"].items():
                self.assertTrue(pr.SETTING_VALID[k](v), (p["id"], k, v))
            self.assertEqual(set(p["learning"]), set(ps.LEARNING_VALID), p["id"])
            for k, v in p["learning"].items():
                self.assertTrue(ps.LEARNING_VALID[k](v), (p["id"], k, v))
            self.assertTrue(p["summary"].strip())

    def test_kept_settings_are_real_settings(self):
        known = set(pr.DEFAULTS) | set(lr.settings()) | set(PICKS)
        self.assertLessEqual(set(ps.KEEP), known)
        for p in ps.PRESETS:
            self.assertFalse(set(ps.KEEP) & (set(p["settings"]) | set(p["learning"])), p["id"])

    def test_kept_settings_show_their_value_and_skip_an_empty_one(self):
        learn_now = {"publish": True, "local_filter": False, "block": True}
        self.assertEqual(ps.kept({"opencode_model": ""}, learn_now), [{"key": "publish", "why": ps.KEEP["publish"], "value": True},
                                                                        {"key": "local_filter", "why": ps.KEEP["local_filter"], "value": False}])
        self.assertEqual(ps.kept({"opencode_model": "oc_glm_5_3"}, learn_now)[0], {"key": "opencode_model", "why": ps.KEEP["opencode_model"], "value": "oc_glm_5_3"})

    def test_no_preset_or_kept_setting_is_a_key(self):
        for p in ps.PRESETS:
            for k in list(p["settings"]) + list(p["learning"]) + list(ps.KEEP):
                self.assertNotRegex(k, r"key|token|secret|password", k)


class Reviewer(tp.Base):
    def test_without_opencode_models_every_preset_reviews_with_its_claude_model(self):
        with servers()[0]:
            for p in ps.PRESETS:
                self.assertEqual(reviewer_of(ps.resolve(p, pr.load_settings())[0]), ("claude", p["claude_model"]), p["id"])

    def test_with_opencode_models_opencode_presets_use_opencode_and_keep_its_model(self):
        with servers()[1]:
            self.assertEqual(reviewer_of(ps.resolve(ps.BY_ID["strict"], pr.load_settings())[0]), ("claude", "opus"))
            self.assertEqual(reviewer_of(ps.resolve(ps.BY_ID["balanced"], pr.load_settings())[0])[0], "opencode")
            pr.update_settings({"default_model": "oc_glm_5_3"})
            ps.apply("strict")
            self.assertEqual(pr.load_settings()["default_model"], "opus")
            ps.apply("fast")
            self.assertIn(pr.load_settings()["default_model"], OC)
            pr.update_settings({"default_model": "oc_glm_5_3"})
            ps.apply("handsoff")
            self.assertEqual(pr.load_settings()["default_model"], "oc_glm_5_3")

    def test_split_reviewer_picks_are_set_and_the_opencode_model_is_kept(self):
        current = dict(pr.load_settings(), default_reviewer="claude", claude_model="sonnet", opencode_model="oc_glm_5_3")
        with servers()[1], mock.patch.object(pr, "PICK_VALID", PICKS, create=True):
            main, _ = ps.resolve(ps.BY_ID["handsoff"], current)
            self.assertEqual((main["default_reviewer"], main["claude_model"]), ("opencode", "sonnet"))
            self.assertNotIn("default_model", main)
            self.assertNotIn("opencode_model", main)
            main, _ = ps.resolve(ps.BY_ID["strict"], current)
            self.assertEqual((main["default_reviewer"], main["claude_model"]), ("claude", "opus"))
        with servers()[0], mock.patch.object(pr, "PICK_VALID", PICKS, create=True):
            self.assertEqual(ps.resolve(ps.BY_ID["fast"], current)[0]["default_reviewer"], "claude")

    def test_values_the_server_would_refuse_are_left_out(self):
        odd = dict(ps.BY_ID["strict"], settings=dict(ps.BY_ID["strict"]["settings"], audit_every=7, made_up=True), learning={"votes": 99, "block": True})
        with servers()[0]:
            main, learn = ps.resolve(odd, pr.load_settings())
        self.assertNotIn("audit_every", main)
        self.assertNotIn("made_up", main)
        self.assertEqual(learn, {"block": True})


class ViewAndApply(tp.Base):
    def test_a_new_claude_only_server_matches_balanced(self):
        with servers()[0]:
            view = ps.view()
        by_id = {p["id"]: p for p in view["presets"]}
        self.assertEqual(list(by_id), [p["id"] for p in ps.PRESETS])
        self.assertTrue(by_id["balanced"]["matches"])
        self.assertEqual(by_id["balanced"]["changes"], [])
        self.assertFalse(by_id["strict"]["matches"])
        self.assertIn("claude_model" if "default_reviewer" in view["current"]["settings"] else "default_model", by_id["strict"]["changes"])
        self.assertIn("block", by_id["strict"]["changes"])
        cur = view["current"]["settings"]
        self.assertEqual(cur.get("claude_model", cur.get("default_model")), "sonnet")
        self.assertEqual({k["key"] for k in view["keep"]}, {"meta_model", "publish", "local_filter", "share_learning", "auto_commit_suggestions"})

    def test_apply_saves_main_and_learning_settings_and_keeps_the_rest(self):
        lr.save_settings({"publish": True, "local_filter": True})
        with servers()[0]:
            out = ps.apply("strict")
        saved, learned = pr.load_settings(), lr.settings()
        self.assertEqual((saved["default_model"], saved["default_effort"], saved["audit_every"], saved["claude_cap"]), ("opus", "high", 5, 250_000))
        self.assertTrue(saved["auto_review"] and saved["enforce_draft"])
        self.assertEqual(learned, {"approval": True, "votes": 5, "block": True, "block_severity": "medium", "publish": True, "local_filter": True,
                                   "share_learning": False})
        self.assertEqual(out["applied"], "strict")
        self.assertEqual(out["settings_view"]["default_model"], "opus")
        self.assertTrue(next(p for p in out["presets"] if p["id"] == "strict")["matches"])
        with servers()[0]:
            ps.apply("fast")
        self.assertEqual((pr.load_settings()["default_model"], pr.load_settings()["verify"]), ("haiku", False))
        self.assertEqual((lr.settings()["block"], lr.settings()["publish"]), (False, True))

    def test_a_preset_that_already_matches_writes_nothing(self):
        with servers()[0]:
            ps.apply("balanced")
        self.assertFalse((pr.DATA / "settings.json").exists())
        self.assertFalse((pr.DATA / "learnings" / "_settings.json").exists())

    def test_unknown_presets_are_refused_and_nothing_is_saved(self):
        for bad in ("nope", None, ["strict"], {"id": "strict"}, 1):
            with self.assertRaises(ValueError):
                ps.apply(bad)
        with self.assertRaises(ValueError):
            ps.post_route({"id": "strict", "default_model": "opus"})
        self.assertFalse((pr.DATA / "settings.json").exists())


class PresetsHttp(tp.Base):
    """Over HTTP, through the same server setup as test_pr_review.Http (not a subclass, so its own tests do not run again here)."""
    def setUp(self):
        super().setUp()
        for patcher in (mock.patch.object(pr, "read_secret", lambda name: "sek" if name == "proxy-secret" else ""), mock.patch.object(pr, "REPOS", ["o/a"])):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), pr.Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    call = tp.Http.call

    def test_get_and_apply_over_http(self):
        code, out = self.call("GET", "/review/api/presets")
        self.assertEqual(code, 200)
        self.assertEqual([p["id"] for p in out["presets"]], [p["id"] for p in ps.PRESETS])
        code, out = self.call("POST", "/review/api/presets", {"id": "fast"})
        self.assertEqual((code, out["applied"]), (200, "fast"))
        self.assertEqual(pr.load_settings()["default_effort"], "low")

    def test_gates_and_bad_bodies(self):
        self.assertEqual(self.call("POST", "/review/api/presets", {"id": "strict"}, {"X-Requested-With": ""})[0], 400)
        self.assertEqual(self.call("POST", "/review/api/presets", {"id": "strict"}, {"X-Auth-Request-Preferred-Username": "eve"})[0], 403)
        self.assertEqual(self.call("POST", "/review/api/presets", {"id": "strict", "claude_cap": 0})[0], 400)
        self.assertEqual(self.call("POST", "/review/api/presets", {"id": "max"})[0], 400)
        self.assertEqual(pr.load_settings()["default_effort"], "medium")

    def test_no_key_reaches_the_presets_answer(self):
        secrets = {"proxy-secret": "sek", "github-token": "ghp_presetTestToken0123456789", "opencode-api-key": "oc_sk_presetTestKey0123456789"}
        with mock.patch.object(pr, "read_secret", lambda name: secrets.get(name, "")):
            raw = json.dumps([self.call("GET", "/review/api/presets")[1], self.call("POST", "/review/api/presets", {"id": "strict"})[1]])
        for value in ("ghp_presetTestToken0123456789", "oc_sk_presetTestKey0123456789"):
            self.assertNotIn(value, raw)


class Disclosure(tp.Base):
    def notes(self, preset_id):
        return next(p for p in ps.view()["presets"] if p["id"] == preset_id)["notes"]

    def test_strict_says_that_no_full_audit_runs_with_claude(self):
        for server in servers():
            with server:
                notes = self.notes("strict")
            self.assertEqual(len(notes), 1)
            self.assertIn("1 in 5", notes[0])
            self.assertIn("only run on OpenCode reviews", notes[0])

    def test_handsoff_without_opencode_models_discloses_the_fallback_and_the_missing_audit(self):
        with servers()[0]:
            notes = self.notes("handsoff")
        self.assertEqual(len(notes), 2)
        self.assertIn("no OpenCode models", notes[0])
        self.assertIn("Claude Sonnet 5.5", notes[0])
        self.assertIn("1 in 20", notes[1])
        with servers()[1]:
            self.assertEqual(len(self.notes("handsoff")), 1)
            self.assertIn("token cap", self.notes("handsoff")[0])

    def test_presets_that_run_as_described_have_nothing_to_disclose(self):
        with servers()[1]:
            self.assertEqual([self.notes(i) for i in ("balanced", "fast")], [[], []])
        with servers()[0]:
            self.assertEqual(len(self.notes("balanced")), 1)
            self.assertIn("Claude Sonnet 5.5", self.notes("balanced")[0])

    def test_a_commit_the_sampler_picks_still_gets_no_audit_from_a_claude_reviewer(self):
        sha = "0000000a" + "0" * 32
        self.assertTrue(tg.gr.is_audit(sha, ps.BY_ID["strict"]["settings"]["audit_every"]))
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        calls = []

        def fake_claude(prompt, system, model, effort, cwd, **kw):
            calls.append(model)
            return "Fix first" + tp.ONE_FINDING

        def gh(path, accept=None):
            return tg.DIFF.encode() if accept and "diff" in accept else json.dumps({"number": 1, "title": "T", "body": "", "head": {"ref": "h"}, "base": {"ref": "m"},
                                                                                   "changed_files": 1, "additions": 1, "deletions": 0}).encode()
        with servers()[0]:
            ps.apply("strict")
            with mock.patch.object(pr, "gh", gh), mock.patch.object(pr, "ci_summary", lambda *a: "ci"), mock.patch.object(pr, "run_claude", fake_claude), \
                    mock.patch.object(pr, "checkout", lambda *a: tmp):
                pr.run_job("o/a", 1, sha, "opus", "high")
        self.assertEqual(calls, ["opus", "opus"])
        self.assertIsNone(pr.load_review("o/a", 1, sha, "opus")["grade"])


class Recoverable(tp.Base):
    def setUp(self):
        super().setUp()
        pr.update_settings({"verify": True})
        lr.save_settings({"publish": True})
        self.before = (ps.snapshot(), pr.load_settings(), lr.settings())

    def unchanged(self):
        self.assertEqual((ps.snapshot(), pr.load_settings(), lr.settings()), self.before)
        self.assertFalse((pr.DATA / ps.PENDING).exists())

    def test_a_failure_between_the_main_and_learning_writes_restores_the_main_settings(self):
        with servers()[0], mock.patch.object(lr, "save_settings", side_effect=OSError("disk full")), self.assertRaises(OSError):
            ps.apply("strict")
        self.unchanged()
        self.assertFalse(pr.load_settings()["auto_review"])

    def test_a_failure_after_the_learning_settings_write_restores_both(self):
        with servers()[0], mock.patch.object(lr, "save", side_effect=OSError("disk full")), self.assertRaises(OSError):
            ps.apply("strict")
        self.unchanged()
        self.assertFalse(lr.settings()["block"])

    def test_learning_settings_are_put_back_when_the_lessons_cannot_be_saved(self):
        with mock.patch.object(lr, "save", side_effect=OSError("disk full")), self.assertRaises(OSError):
            lr.save_settings({"approval": True, "block": True})
        self.assertEqual(lr.settings(), self.before[2])

    def test_an_apply_that_never_finished_is_undone_at_startup(self):
        pr.write_json(pr.DATA / ps.PENDING, {"files": ps.snapshot()})
        pr.update_settings({"auto_review": True, "enforce_draft": True})
        self.assertTrue(pr.load_settings()["auto_review"])
        self.assertTrue(ps.recover())
        self.assertEqual((pr.load_settings(), lr.settings()), self.before[1:])
        self.assertFalse((pr.DATA / ps.PENDING).exists())
        self.assertFalse(ps.recover())

    def test_failed_lesson_reconciliation_keeps_the_recovery_journal_for_restart(self):
        journal = pr.DATA / ps.PENDING
        pr.write_json(journal, {"files": ps.snapshot()})
        pr.update_settings({"auto_review": True})
        with mock.patch.object(lr, "save_settings", side_effect=OSError("disk full")):
            self.assertFalse(ps.recover())
        self.assertTrue(journal.exists())
        self.assertFalse(pr.load_settings()["auto_review"])
        self.assertTrue(ps.recover())
        self.assertEqual((pr.load_settings(), lr.settings()), self.before[1:])
        self.assertFalse(journal.exists())

    def test_a_finished_apply_leaves_nothing_pending(self):
        with servers()[0]:
            ps.apply("strict")
        self.assertTrue(pr.load_settings()["auto_review"] and lr.settings()["block"])
        self.assertFalse((pr.DATA / ps.PENDING).exists())


class DemoCopy(tp.Base):
    def test_the_demo_presets_match_the_server(self):
        page = pr.PAGE
        demo = json.loads(re.search(r"const DEMO_PRESETS = (\[\n.*?\n\]);\n", page, re.S).group(1))
        want = [{k: p[k] for k in ("id", "title", "summary", "reviewer", "claude_model", "settings", "learning")} for p in ps.PRESETS]
        self.assertEqual(demo, want)
        self.assertEqual(json.loads(re.search(r"const DEMO_PRESET_KEEP = (\{.*?\});\n", page).group(1)), ps.KEEP)
