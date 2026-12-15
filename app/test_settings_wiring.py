"""Every setting on the Settings page saves, comes back when the page loads again, and reaches the code it controls.

The settings each have behaviour tests next to the code that reads them (test_grading, test_gate, test_commands, test_review_comments,
test_learning, test_blocking, test_export, test_local_model and test_pr_review). This file adds what those do not cover: the reviewer picks on
the Reviewers tab (which reviewer runs and the model of each), the save-and-reload round trip of every setting through the HTTP routes the page
uses, and a guard that a setting nobody reads cannot be added again without being noticed.
"""
import json
import pathlib
import re
from unittest import mock

import opencode_direct as direct
import pr_review as pr
from test_opencode_direct import Wire
from test_pr_review import Base, ONE_FINDING, fake_gh, pull

OC = {"oc_kimi_k3": "kimi-k3", "oc_glm_5": "glm-5"}
APP = pathlib.Path(__file__).resolve().parent


class OpenCodeListed(Base):
    def setUp(self):
        super().setUp()
        for name, value in (("OPENCODE_MODELS", OC), ("MODELS", pr.CLAUDE_MODELS + tuple(pr.META_MODELS) + tuple(OC))):
            patcher = mock.patch.object(pr, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)


class ConcurrentSettings(Base):
    def test_patch_preserves_other_fields_and_rejects_changed_base(self):
        base = pr.load_settings()
        pr.update_settings({"auto_post": not base["auto_post"]})
        target = "high" if base["default_effort"] != "high" else "low"
        pr.handle_settings({"default_effort": target, "_expected": {"default_effort": base["default_effort"]}})
        self.assertEqual(pr.load_settings()["auto_post"], not base["auto_post"])
        self.assertEqual(pr.load_settings()["default_effort"], target)
        code, out = pr.handle_settings({"default_effort": base["default_effort"], "_expected": {"default_effort": base["default_effort"]}})
        self.assertEqual(code, 409)
        self.assertEqual(out["settings"]["default_effort"], target)
        self.assertEqual(pr.load_settings()["default_effort"], target)

    def test_expected_fields_must_match_patch(self):
        with self.assertRaises(ValueError):
            pr.handle_settings({"auto_post": False, "_expected": {}})


class ReviewerPicks(OpenCodeListed):
    def test_nothing_saved_reviews_with_the_first_opencode_model(self):
        s = pr.load_settings()
        self.assertEqual((s["default_reviewer"], s["opencode_model"], s["claude_model"], s["default_model"]), ("opencode", "oc_kimi_k3", "sonnet", "oc_kimi_k3"))

    def test_settings_saved_before_the_picks_keep_their_model(self):
        (pr.DATA / "settings.json").write_text(json.dumps({"default_model": "opus"}))
        s = pr.load_settings()
        self.assertEqual((s["default_reviewer"], s["claude_model"], s["opencode_model"], s["default_model"]), ("claude", "opus", "oc_kimi_k3", "opus"))
        (pr.DATA / "settings.json").write_text(json.dumps({"default_model": "oc_glm_5"}))
        s = pr.load_settings()
        self.assertEqual((s["default_reviewer"], s["opencode_model"], s["default_model"]), ("opencode", "oc_glm_5", "oc_glm_5"))

    def test_the_picked_opencode_model_is_the_one_reviews_run_with(self):
        view = pr.update_settings({"default_reviewer": "opencode", "opencode_model": "oc_glm_5"})
        self.assertEqual((view["default_model"], view["opencode_models"], view["claude_models"]), ("oc_glm_5", list(OC), ["sonnet", "opus", "haiku"]))
        with mock.patch.object(pr, "REPOS", ["o/a"]), mock.patch.object(pr, "gh", fake_gh([pull(1)])), \
                mock.patch.object(pr, "configured", lambda: {"github": True, "claude": True, "meta": True, "opencode": True}):
            pr.enqueue("o/a", 1)
        self.assertEqual(pr.JOBS.get_nowait(), ("o/a", 1, "s1", "oc_glm_5", "medium"))
        # The CLI is started with that model's OpenCode id, sent to OpenCode with the key from the server.
        seen = {}

        def run(cmd, **kw):
            seen.update(cmd=cmd, env=kw["env"])
            return mock.Mock(returncode=0, stdout=json.dumps({"result": "ok", "usage": {}}), stderr="")
        wire = Wire()
        with mock.patch.object(pr, "opencode_key", lambda: "test-key"), mock.patch.object(pr, "cli_run", run), mock.patch.object(direct, "open_stream", wire):
            pr.run_claude("p", "s", pr.load_settings()["default_model"], "low", "/work/x")
            pr.run_claude("p", "s", pr.load_settings()["default_model"], "low", None)
        self.assertEqual(seen["cmd"][seen["cmd"].index("--model") + 1], "glm-5")
        self.assertEqual(seen["env"]["ANTHROPIC_DEFAULT_SONNET_MODEL"], "glm-5")
        self.assertTrue(seen["env"]["ANTHROPIC_BASE_URL"].endswith("/anthropic"))
        self.assertEqual(wire.body()["model"], "glm-5")
        self.assertEqual(wire.header("authorization"), "Bearer test-key")
        self.assertTrue(wire.requests[0].full_url.endswith("/anthropic/v1/messages"))

    def test_switching_reviewer_keeps_each_reviewers_model(self):
        pr.update_settings({"default_reviewer": "opencode", "opencode_model": "oc_glm_5", "claude_model": "opus"})
        self.assertEqual(pr.update_settings({"default_reviewer": "claude"})["default_model"], "opus")
        out = pr.update_settings({"default_reviewer": "opencode"})
        self.assertEqual((out["default_model"], out["opencode_model"], out["claude_model"]), ("oc_glm_5", "oc_glm_5", "opus"))

    def test_automatic_reviews_use_the_picked_reviewer(self):
        pr.update_settings({"default_reviewer": "opencode", "opencode_model": "oc_glm_5", "auto_review": True})
        self.assertEqual(pr.with_defaults(None, None), ("oc_glm_5", "medium"))

    def test_an_old_page_sending_default_model_still_works(self):
        out = pr.update_settings({"default_model": "oc_glm_5"})
        self.assertEqual((out["default_reviewer"], out["opencode_model"], out["default_model"]), ("opencode", "oc_glm_5", "oc_glm_5"))
        out = pr.update_settings({"default_model": "haiku"})
        self.assertEqual((out["default_reviewer"], out["claude_model"], out["opencode_model"]), ("claude", "haiku", "oc_glm_5"))

    def test_bad_picks_are_refused(self):
        for body in ({"opencode_model": "sonnet"}, {"opencode_model": "gpt"}, {"claude_model": "oc_glm_5"}, {"default_reviewer": "both"}):
            with self.assertRaises(ValueError, msg=body):
                pr.update_settings(body)
        self.assertFalse((pr.DATA / "settings.json").exists())

    def test_a_model_removed_from_the_env_falls_back(self):
        pr.update_settings({"default_reviewer": "opencode", "opencode_model": "oc_glm_5"})
        with mock.patch.object(pr, "OPENCODE_MODELS", {"oc_kimi_k3": "kimi-k3"}):
            self.assertEqual(pr.load_settings()["default_model"], "oc_kimi_k3")
        with mock.patch.object(pr, "OPENCODE_MODELS", {}):
            s = pr.load_settings()
            self.assertEqual((s["default_reviewer"], s["default_model"]), ("claude", "sonnet"))


class NoOpenCodeModels(Base):
    def test_claude_reviews_and_opencode_cannot_be_picked(self):
        with mock.patch.object(pr, "OPENCODE_MODELS", {}):
            s = pr.load_settings()
            self.assertEqual((s["default_reviewer"], s["opencode_model"], s["default_model"]), ("claude", "", "sonnet"))
            with self.assertRaises(ValueError):
                pr.update_settings({"default_reviewer": "opencode"})
            self.assertEqual(pr.settings_view()["opencode_models"], [])


# A value other than the default for every setting on the Settings page, and on the Learning page.
CHANGED = {"default_effort": "high", "auto_post": False, "verify": False, "auto_review": True, "auto_review_merged": True, "skip_draft_auto_review": True, "high_risk_claude": True, "enforce_draft": True, "auto_commit_suggestions": True, "inline_suggestions": False,
           "followup_min_severity": "high", "edit_comment_in_place": True, "comment_style": "separate", "opencode_checker": "opus", "check_min_severity": "low", "check_strictness": "lenient", "audit_every": 10,
           "claude_cap": 100_000, "default_reviewer": "claude", "opencode_model": "oc_glm_5", "helper_model": "oc_glm_5", "meta_model": "ember_1_1", "claude_model": "haiku", "ready_status": False,
           "ready_allows": "low"}
LEARNING_CHANGED = {"approval": True, "votes": 5, "block": True, "block_severity": "medium", "publish": True, "local_filter": True, "share_learning": True}


class RoundTrip(OpenCodeListed):
    def test_every_setting_saves_and_comes_back(self):
        self.assertEqual(set(CHANGED) | {"default_model"}, set(pr.DEFAULTS) | set(pr.PICK_VALID), "a setting was added: add it to CHANGED")
        defaults = pr.load_settings()
        for key, value in CHANGED.items():
            if len(SETTING_OPTIONS.get(key, ())) > 1:
                self.assertNotEqual(defaults[key], value, key)
            code, out = pr.handle_settings({key: value, "_user": "nomad"})
            self.assertEqual((code, out[key]), (200, value), key)
        reloaded = pr.settings_view()  # what GET /review/api/settings and the page load return
        for key, value in CHANGED.items():
            self.assertEqual(reloaded[key], value, key)
        self.assertEqual(reloaded["default_model"], "haiku")

    def test_every_learning_setting_saves_and_comes_back(self):
        for key, value in LEARNING_CHANGED.items():
            code, out = pr.POST_ROUTES["/review/api/learning"]({"action": "settings", key: value})
            self.assertEqual((code, out["settings"][key]), (200, value), key)
        code, out = pr.GET_ROUTES["/review/api/learning"]("")
        self.assertEqual({k: out["settings"][k] for k in LEARNING_CHANGED}, LEARNING_CHANGED)

    def test_no_key_in_any_settings_answer(self):
        with mock.patch.object(pr, "opencode_key", lambda: "oc_sk_secretvalue1234567890"), mock.patch.object(pr, "read_secret", lambda n: "ghp_" + "x" * 36 if n == "github-token" else ""):
            text = json.dumps(pr.settings_view()) + json.dumps(pr.handle_settings({"auto_post": False})[1])
        self.assertNotIn("oc_sk_", text)
        self.assertNotIn("ghp_", text)


class EverySettingIsRead(Base):
    def test_each_setting_is_read_by_the_code_it_controls(self):
        # Where each setting takes effect. A setting missing here, or no longer read there, fails this test.
        readers = {"default_model": ["pr_review.py", "commands.py"], "default_effort": ["pr_review.py", "commands.py"], "auto_post": ["pr_review.py"],
                   "verify": ["reviewer.py"], "auto_review": ["commands.py"], "auto_review_merged": ["merged.py"], "skip_draft_auto_review": ["commands.py"], "high_risk_claude": ["commands.py"], "enforce_draft": ["gate.py"], "auto_commit_suggestions": ["autofix.py"], "inline_suggestions": ["pr_review.py"],
                   "followup_min_severity": ["reviewer.py"], "edit_comment_in_place": ["review_comments.py"], "comment_style": ["pr_review.py", "ready.py"], "opencode_checker": ["reviewer.py"],
                   "check_min_severity": ["grading.py"], "check_strictness": ["reviewer.py"], "audit_every": ["reviewer.py"], "claude_cap": ["reviewer.py", "grading.py"],
                   "approval": ["learning.py"], "votes": ["learning.py"], "block": ["blocking.py"], "block_severity": ["blocking.py"],
                   "publish": ["export.py"], "local_filter": ["local_model.py"], "share_learning": ["learning.py"], "ready_status": ["ready.py"], "ready_allows": ["ready.py"]}
        self.assertEqual(set(readers) - {"approval", "votes", "block", "block_severity", "publish", "local_filter", "share_learning"}, set(pr.DEFAULTS) | {"default_model"})
        for key, files in readers.items():
            for name in files:
                self.assertRegex((APP / name).read_text(encoding="utf-8"), r"(\[|\.get\()\"" + re.escape(key) + r"\"[\])]", f"{key} is not read in {name}")


# Every option the Settings page and the Learning page offer, per setting. test_every_option_is_offered ties these lists to the server's own
# lists (which the page draws its buttons from) and to the values in the rendered dashboard, so a new option cannot be added without a test here.
BOOL = (False, True)
SETTING_OPTIONS = {"default_reviewer": ("opencode", "meta", "claude"), "opencode_model": tuple(OC), "helper_model": ("",) + tuple(OC), "meta_model": tuple(pr.META_MODELS), "claude_model": ("sonnet", "opus", "haiku"),
                   "default_effort": ("low", "medium", "high"), "verify": BOOL, "opencode_checker": ("sonnet", "opus"), "check_min_severity": ("high", "medium", "low"), "check_strictness": ("strict", "lenient"),
                   "audit_every": (0, 5, 10, 20), "claude_cap": (0, 25_000, 50_000, 100_000, 250_000), "auto_post": BOOL, "inline_suggestions": BOOL,
                   "edit_comment_in_place": BOOL, "comment_style": ("board", "separate"), "followup_min_severity": ("high", "medium", "low"), "auto_review": BOOL, "auto_review_merged": BOOL, "skip_draft_auto_review": BOOL, "high_risk_claude": BOOL, "enforce_draft": BOOL, "auto_commit_suggestions": BOOL,
                   "ready_status": BOOL, "ready_allows": ("none", "low", "medium")}
LEARNING_OPTIONS = {"approval": BOOL, "votes": (2, 3, 4, 5, 6, 8, 10), "block": BOOL, "block_severity": ("high", "medium"), "publish": BOOL, "local_filter": BOOL, "share_learning": BOOL}
PAGE = pr.PAGE


class EveryOptionSaves(OpenCodeListed):
    def test_every_option_is_offered(self):
        import findings
        import grading
        import learning
        self.assertEqual(set(SETTING_OPTIONS) | {"default_model"}, set(pr.DEFAULTS) | set(pr.PICK_VALID))
        self.assertEqual(set(LEARNING_OPTIONS), set(LEARNING_CHANGED))
        view = pr.settings_view()
        self.assertEqual((tuple(view["claude_models"]), tuple(view["opencode_models"]), tuple(view["efforts"])),
                         (SETTING_OPTIONS["claude_model"], SETTING_OPTIONS["opencode_model"], SETTING_OPTIONS["default_effort"]))
        self.assertEqual((tuple(view["checkers"]), tuple(view["audit_every_options"]), tuple(view["claude_caps"])),
                         (SETTING_OPTIONS["opencode_checker"], SETTING_OPTIONS["audit_every"], SETTING_OPTIONS["claude_cap"]))
        self.assertEqual(set(SETTING_OPTIONS["check_min_severity"]), set(findings.SEVERITIES))
        self.assertEqual(SETTING_OPTIONS["opencode_checker"], grading.CHECKERS)
        self.assertEqual(SETTING_OPTIONS["check_strictness"], grading.STRICTNESS)
        self.assertEqual(tuple(view["strictness_options"]), grading.STRICTNESS)
        self.assertEqual(SETTING_OPTIONS["default_reviewer"], pr.REVIEWER_KINDS)
        self.assertEqual(LEARNING_OPTIONS["block_severity"], learning.BLOCK_LEVELS)
        import ready
        self.assertEqual(SETTING_OPTIONS["ready_allows"], ready.ALLOWS)
        self.assertIn('const READY_ALLOWS = ["none", "low", "medium"];', PAGE)
        self.assertIn('const COMMENT_STYLES = ["board", "separate"];', PAGE)
        self.assertEqual(SETTING_OPTIONS["comment_style"], pr.COMMENT_STYLES)
        # The severity buttons and the Learning choices are defined by the frontend.
        self.assertEqual(PAGE.count('["high", "medium", "low"], sevLabel, "check_min_severity"'), 1)
        self.assertEqual(PAGE.count('["high", "medium", "low"], sevLabel, "followup_min_severity"'), 1)
        self.assertIn('lpChoice("Pull requests needed", [2, 3, 4, 5, 6, 8, 10], cfg.votes', PAGE)
        self.assertIn('lpChoice("Findings that block", ["high", "medium"], cfg.block_severity', PAGE)

    def test_each_option_saves_and_comes_back(self):
        for key, values in SETTING_OPTIONS.items():
            for value in values:
                with self.subTest(key=key, value=value):
                    code, out = pr.handle_settings({key: value, "_user": "nomad"})
                    self.assertEqual((code, out[key]), (200, value))
                    self.assertEqual(pr.settings_view()[key], value)
                    self.assertEqual(pr.load_settings()[key], value)

    def test_each_learning_option_saves_and_comes_back(self):
        import learning
        for key, values in LEARNING_OPTIONS.items():
            for value in values:
                with self.subTest(key=key, value=value):
                    code, out = pr.POST_ROUTES["/review/api/learning"]({"action": "settings", key: value})
                    self.assertEqual((code, out["settings"][key]), (200, value))
                    self.assertEqual(pr.GET_ROUTES["/review/api/learning"]("")[1]["settings"][key], value)
                    self.assertEqual(learning.settings()[key], value)


class EveryOptionTakesEffect(OpenCodeListed):
    """Each option changes what its code does: one subTest per option, through the code path the setting's hint describes."""

    def cli_args(self, model, effort="medium"):
        seen = {}

        def run(cmd, **kw):
            seen.update(cmd=cmd)
            return mock.Mock(returncode=0, stdout=json.dumps({"result": "ok", "usage": {}}), stderr="")
        with mock.patch.object(pr, "opencode_key", lambda: "test-key"), mock.patch.object(pr, "meta_key", lambda: "meta-test-key"), mock.patch.object(pr, "cli_run", run):
            pr.run_claude("p", "s", model, effort, "/work/x")
        cmd = seen["cmd"]
        return cmd[cmd.index("--model") + 1], cmd[cmd.index("--effort") + 1]

    def queued(self):
        with mock.patch.object(pr, "REPOS", ["o/a"]), mock.patch.object(pr, "gh", fake_gh([pull(1)])), \
                mock.patch.object(pr, "configured", lambda: {"github": True, "claude": True, "meta": True, "opencode": True}):
            pr.enqueue("o/a", 1)
        job = pr.JOBS.get_nowait()
        with pr.RUN_LOCK:
            pr.RUNNING.clear()
            pr.QUEUE.clear()
        return job

    def test_reviewer_and_each_model(self):
        for kind, key, models in (("opencode", "opencode_model", OC), ("meta", "meta_model", tuple(pr.META_MODELS)), ("claude", "claude_model", ("sonnet", "opus", "haiku"))):
            for model in models:
                with self.subTest(reviewer=kind, model=model):
                    pr.update_settings({"default_reviewer": kind, key: model})
                    self.assertEqual(self.queued()[3], model)  # Review button, batch and command runs
                    self.assertEqual(pr.with_defaults(None, None)[0], model)  # automatic reviews
                    self.assertEqual(self.cli_args(model)[0], OC.get(model) or pr.META_MODELS.get(model, model))

    def test_each_review_depth(self):
        for effort in ("low", "medium", "high"):
            with self.subTest(effort=effort):
                pr.update_settings({"default_effort": effort})
                self.assertEqual(self.queued()[4], effort)
                self.assertEqual(pr.with_defaults(None, None)[1], effort)
                self.assertEqual(self.cli_args("sonnet", effort)[1], effort)

    def test_auto_post_on_and_off(self):
        for on in BOOL:
            with self.subTest(auto_post=on):
                pr.update_settings({"auto_post": on})
                with mock.patch.object(pr, "run_job"), mock.patch.object(pr, "post_review") as post:
                    pr.process_job(("o/a", 1, "s1", "sonnet", "medium"))
                self.assertEqual(post.called, on)

    def test_inline_suggestions_on_and_off(self):
        item = {"anchored": True, "path": "a.py", "line": 2, "start_line": 2, "side": "RIGHT", "old": "x = 1", "new": "x = 2", "title": "Fix x"}
        for on in BOOL:
            with self.subTest(inline_suggestions=on):
                pr.update_settings({"inline_suggestions": on})
                with mock.patch.object(pr, "suggestion_ids", lambda *a: []), mock.patch.object(pr, "gh_write") as write, \
                        mock.patch.object(pr.suggestions, "review_comment", lambda i, s: {"path": i["path"], "line": i["line"], "body": "x"}):
                    inline, err = pr.post_suggestions("o/a", 1, "s" * 40, "sonnet", [item])
                self.assertEqual((write.called, inline), (on, [item] if on else []))

    def test_edit_comment_in_place_on_and_off(self):
        import review_comments as rc
        old = [{"id": 7, "url": "https://github.com/o/a/pull/1#issuecomment-7", "body": "old", "sha": "aaaaaaa"}]
        for on in BOOL:
            with self.subTest(edit_comment_in_place=on):
                pr.update_settings({"edit_comment_in_place": on})
                with mock.patch.object(rc, "own_comments", lambda *a: old), \
                        mock.patch.object(pr, "gh_write", return_value=json.dumps({"html_url": "https://github.com/o/a/pull/1#issuecomment-8"})) as write:
                    rc.push("o/a", 1, "b" * 40, "sonnet", lambda ctx: "new review")
                method, path = write.call_args[0][:2]
                self.assertEqual((method, path), ("PATCH", "/repos/o/a/issues/comments/7") if on else ("POST", "/repos/o/a/issues/1/comments"))

    def test_followup_severity_each_level(self):
        import findings
        result = {"previous": [], "new": [{"path": "a.py", "line": n, "severity": sev, "kind": "other", "title": f"Problem {sev} {n}"}
                                          for n, sev in enumerate(("high", "medium", "low"), 1)]}
        expect = {"high": ["high"], "medium": ["high", "medium"], "low": ["high", "medium", "low"]}
        for level in ("high", "medium", "low"):
            with self.subTest(followup_min_severity=level):
                pr.update_settings({"followup_min_severity": level})
                min_severity = pr.load_settings()["followup_min_severity"]
                self.assertIn("report only severity " + ", ".join(findings.SEVERITIES[findings.SEVERITIES.index(level):]),
                              findings.followup_instructions(min_severity))
                store, _ = findings.apply(findings.load("o/a", 1, "sonnet"), {"previous": [], "new": []}, "c" * 40, min_severity)  # first review
                store, _ = findings.apply(store, result, "d" * 40, min_severity)  # follow-up on a new commit
                self.assertEqual(sorted(f["severity"] for f in store["findings"]), sorted(expect[level]))

    def test_auto_review_on_and_off(self):
        import commands
        commands.install(pr)
        for on in BOOL:
            with self.subTest(auto_review=on):
                pr.update_settings({"auto_review": on})
                p = {"repo": "o/a", "number": 1, "sha": "s1", "draft": False, "author": "dev", "updated": "2999-01-01T00:00:00Z"}
                with mock.patch.object(pr, "configured", lambda: {"github": True, "claude": True, "opencode": True}), \
                        mock.patch.object(pr, "open_prs", lambda force=False: [p]), mock.patch.object(pr, "load_review", lambda *a: None), \
                        mock.patch.object(pr, "queue_pr", return_value=("s1", True)) as queue:
                    queued = commands.auto_cycle()
                self.assertEqual((queued, queue.called), (1, True) if on else (0, False))

    def test_enforce_draft_on_and_off(self):
        import gate
        for on in BOOL:
            with self.subTest(enforce_draft=on):
                pr.update_settings({"enforce_draft": on})
                with mock.patch.object(pr, "configured", lambda: {"github": True}), mock.patch.object(pr, "open_prs", return_value=[]) as prs:
                    gate.enforce_cycle()
                self.assertEqual(prs.called, on)

    def test_ready_to_merge_options(self):
        import findings
        import ready
        from test_learning import A, tracked
        pr.update_settings({"comment_style": "separate"})
        row = {"repo": "o/a", "number": 1, "sha": A, "draft": False}
        pr.save_review("o/a", 1, A, "sonnet", {"state": "done", "finished": 5, "truncated": False, "findings_listed": True})
        tracked("o/a", 1, [{"path": "a.py", "line": 1, "severity": "low", "kind": "style", "title": "Rename x"}])
        for allows, state in (("none", "ready"), ("low", "ready"), ("medium", "ready")):
            with self.subTest(ready_allows=allows):
                pr.update_settings({"ready_allows": allows})
                self.assertEqual(ready.evaluate(row, pr.load_settings()["ready_allows"])["state"], state)
        store = findings.load("o/a", 1, "sonnet")
        store["findings"][0]["severity"] = "medium"
        findings.save("o/a", 1, "sonnet", store)
        for allows, state in (("none", "not_ready"), ("low", "not_ready"), ("medium", "ready")):
            with self.subTest(medium_with=allows):
                pr.update_settings({"ready_allows": allows})
                self.assertEqual(ready.evaluate(row, pr.load_settings()["ready_allows"])["state"], state)
        pr.update_settings({"ready_allows": "low"})
        store["findings"][0]["status"] = "resolved"
        findings.save("o/a", 1, "sonnet", store)
        for on in BOOL:
            with self.subTest(ready_status=on):
                pr.update_settings({"ready_status": on})
                (pr.DATA / "ready.json").unlink(missing_ok=True)
                with mock.patch.object(pr, "configured", lambda: {"github": True}), mock.patch.object(pr, "open_prs", lambda force=False: [row]), \
                        mock.patch.object(pr, "gh_write") as write:
                    ready.cycle()
                self.assertEqual(write.called, on)

    def test_each_learning_option(self):
        import blocking
        import export
        import learning
        import local_model
        # Ask before a lesson switches on, and how many pull requests it needs.
        def candidate(n):
            return {"source": "learned", "status": "candidate", "evidence": [{"signal": "ignored", "pr": i} for i in range(n)]}
        for approval in BOOL:
            with self.subTest(approval=approval):
                learning.save_settings({"approval": approval, "votes": 3})
                item = candidate(3)
                learning.refresh_status(item)
                self.assertEqual(item["status"], "candidate" if approval else "active")
        for votes in LEARNING_OPTIONS["votes"]:
            with self.subTest(votes=votes):
                learning.save_settings({"approval": False, "votes": votes})
                short, enough = candidate(votes - 1), candidate(votes)
                learning.refresh_status(short)
                learning.refresh_status(enough)
                self.assertEqual((short["status"], enough["status"]), ("candidate", "active"))
        # Merge block and its level.
        medium = {"status": "open", "severity": "medium"}
        for block, level, blocks_medium in ((False, "high", False), (True, "high", False), (True, "medium", True), (False, "medium", False)):
            with self.subTest(block=block, block_severity=level):
                learning.save_settings({"block": block, "block_severity": level})
                self.assertEqual(blocking.threshold(), level if block else None)
                self.assertEqual(blocking.blocks(medium, blocking.threshold()), blocks_medium)
        # Commit the learning data to the repository.
        for publish in BOOL:
            with self.subTest(publish=publish):
                learning.save_settings({"publish": publish})
                with mock.patch.object(export, "build", return_value={}), mock.patch.object(export, "write_local"), \
                        mock.patch.object(export, "publish", return_value={"state": "opened", "url": "u"}) as pub:
                    export.run()
                self.assertEqual(pub.called, publish)
        # Use the local model in the second check.
        for local in BOOL:
            with self.subTest(local_filter=local):
                learning.save_settings({"local_filter": local})
                with mock.patch.object(local_model, "endpoint", lambda: ("http://pc:11434/v1", "m")), mock.patch.object(local_model, "predict", lambda r, i, **kw: "drop"):
                    section = local_model.hints_for("o/a", [{"path": "a.py", "severity": "low", "kind": "style", "title": "Rename x"}])
                self.assertEqual("<local_model>" in section, local)
        # Use what one repository taught in the others.
        learned = {"source": "learned", "status": "active", "paths": [], "evidence": [{"signal": "ignored", "repo": "o/a", "pr": 1}], "origins": ["o/a"]}
        for share in BOOL:
            with self.subTest(share_learning=share):
                learning.save_settings({"share_learning": share})
                cfg = learning.settings()
                self.assertEqual((learning.in_scope(learned, "o/a", cfg), learning.in_scope(learned, "o/b", cfg)), (True, share))


class EverySecondCheckOption(Base):
    """The Second check tab, one subTest per option, through a whole OpenCode review (test_grading's harness: three findings, high, medium, low)."""
    import test_grading as _tg
    MODELS = _tg.Jobs.MODELS
    run_opencode = _tg.Jobs.run_opencode
    CONFIRM_ALL = json.dumps({"verdicts": [{"n": n, "verdict": "confirmed"} for n in (1, 2, 3)]})

    def claude_review_calls(self, verify):
        import shutil
        import tempfile
        calls = []
        tmp = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        pr.update_settings({"verify": verify})
        meta = json.dumps({"number": 1, "title": "T", "body": "", "head": {"ref": "h"}, "base": {"ref": "m"}, "changed_files": 1, "additions": 1, "deletions": 0})
        with mock.patch.object(pr, "gh", lambda p, accept=None: self._tg.DIFF.encode() if accept and "diff" in accept else meta.encode()), \
                mock.patch.object(pr, "ci_summary", lambda *a: "ci"), mock.patch.object(pr, "checkout", lambda *a: tmp), \
                mock.patch.object(pr, "run_claude", lambda prompt, system, model, effort, cwd, **kw: calls.append(model) or "Fix first" + ONE_FINDING):
            pr.run_job("o/a", 1, self._tg.SHA, "opus", "medium")
        return calls

    def test_second_check_on_and_off(self):
        for verify in (False, True):
            with self.subTest(verify=verify, reviewer="opencode"):
                review, calls = self.run_opencode(self.CONFIRM_ALL, {"verify": verify})
                self.assertEqual([c["model"] for c in calls], ["oc_kimi", "sonnet"] if verify else ["oc_kimi"])
                self.assertEqual(review["grade"] is not None, verify)
            with self.subTest(verify=verify, reviewer="claude"):
                self.assertEqual(self.claude_review_calls(verify), ["opus", "opus"] if verify else ["opus"])

    def test_each_checker_model(self):
        for checker in ("sonnet", "opus"):
            with self.subTest(opencode_checker=checker):
                review, calls = self.run_opencode(self.CONFIRM_ALL, {"opencode_checker": checker})
                self.assertEqual((calls[1]["model"], review["grade"]["checker"]), (checker, checker))

    def test_each_findings_to_check_level(self):
        for level, checked in (("high", ["Null deref"]), ("medium", ["Null deref", "Off by one"]), ("low", ["Null deref", "Off by one", "Rename variable"])):
            with self.subTest(check_min_severity=level):
                review, calls = self.run_opencode(self.CONFIRM_ALL, {"check_min_severity": level})
                for title in ("Null deref", "Off by one", "Rename variable"):
                    self.assertEqual(title in calls[1]["prompt"], title in checked, title)
                self.assertEqual((review["grade"]["confirmed"], review["grade"]["unchecked"]), (len(checked), 3 - len(checked)))

    def test_each_full_audit_rate(self):
        audit = "Checked.\n```" + self._tg.gr.TAG + "\n" + json.dumps({"score": 7, "confirmed": 1, "dropped": 0, "unverified": 0, "reasoning": "ok", "missed": [],
                                                                        "summary": "Fine."}) + "\n```\n"
        for every in (0, 5, 10, 20):
            for sha_number in sorted({1, every or 1}):
                sha = format(sha_number, "08x") + "0" * 32
                sampled = bool(every) and sha_number % every == 0
                with self.subTest(audit_every=every, commit=sha[:8]):
                    review, calls = self.run_opencode(audit if sampled else self.CONFIRM_ALL, {"audit_every": every, "claude_cap": 250_000}, sha=sha)
                    self.assertEqual(review["grade"]["mode"], "audit" if sampled else "check")
                    check = next(c for c in calls if c["model"] not in self.MODELS)
                    self.assertEqual(check.get("max_turns"), self._tg.gr.AUDIT_TURNS if sampled else 8)

    def test_each_token_cap(self):
        gr = self._tg.gr
        for cap in (0, 25_000, 50_000, 100_000, 250_000):
            with self.subTest(claude_cap=cap):
                budgets, real = [], gr.check_prompt

                def spy(items, work, diff, budget_tokens):
                    budgets.append(budget_tokens)
                    return real(items, work, diff, budget_tokens)
                with mock.patch.object(gr, "check_prompt", spy):
                    review, calls = self.run_opencode(self.CONFIRM_ALL, {"claude_cap": cap, "check_min_severity": "low"})
                self.assertEqual(budgets, [None if cap == 0 else cap])  # the OpenCode draft spends no Claude tokens
                self.assertEqual(review["grade"]["confirmed"], 3)
        # A cap the check would pass skips it; no cap never does.
        with mock.patch.object(gr, "RESERVED_TOKENS", 30_000):
            for cap, runs in ((0, True), (25_000, False), (50_000, True)):
                with self.subTest(claude_cap=cap, reserved=30_000):
                    review, calls = self.run_opencode(self.CONFIRM_ALL, {"claude_cap": cap})
                    self.assertEqual(len(calls), 2 if runs else 1)
