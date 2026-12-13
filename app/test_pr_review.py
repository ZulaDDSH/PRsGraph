import http.client
import json
import os
import tempfile
import shutil
import subprocess
import threading
import time
import unittest
import urllib.error
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from fixtures import Base

import blocking
import pr_review as pr
from comment_format import slot_marker

ONE_FINDING = "\n```pr-review-findings\n{\"previous\": [], \"new\": [{\"path\": \"f\", \"line\": 1, \"severity\": \"low\", \"kind\": \"other\", \"title\": \"t\"}]}\n```\n"
NO_FINDINGS = "\n```pr-review-findings\n{\"previous\": [], \"new\": []}\n```\n"


class AccessAndQueue(unittest.TestCase):
    def test_star_allows_any_signed_in_user_but_not_blank(self):
        with mock.patch.object(pr, "ALLOWED_USERS", {"*"}):
            self.assertTrue(pr.user_allowed("ZachBacon"))
            self.assertFalse(pr.user_allowed(""))
            self.assertFalse(pr.user_allowed(None))

    def test_only_listed_users_pass(self):
        self.assertTrue(pr.user_allowed("Nomad"))
        self.assertFalse(pr.user_allowed("darkstar"))
        self.assertFalse(pr.user_allowed(None))
        self.assertFalse(pr.user_allowed(""))

    def test_enqueue_rejects_unknown_repo_model_and_number(self):
        for args in (("x/y", 1, "sonnet"), ("o/a", 1, "gpt"), ("o/a", "1", "sonnet")):
            with self.assertRaises(ValueError):
                pr.enqueue(*args)

    def test_review_file_keeps_repo_inside_data_dir(self):
        path = pr.review_file("o/a", 7, "abcdef1234567890")
        self.assertEqual(path.parent.name, "o__a")
        self.assertEqual(path.name, "7-abcdef123456.json")


def pull(number, sha="s%d"):
    return {"number": number, "title": "t", "user": {"login": "u"}, "draft": False, "html_url": "http://x", "head": {"sha": sha % number if "%d" in sha else sha, "ref": "b"},
            "base": {"ref": "main"}, "updated_at": "2026-01-01T00:00:00Z", "labels": [{"name": "bug", "color": "d73a4a", "id": 1}]}


def fake_gh(pulls, runs=None, fail_detail=(), calls=None):
    def gh(path, accept=None):
        if calls is not None:
            calls.append(path)
        if "/check-suites" in path:
            return json.dumps({"total_count": 0}).encode()
        if "/check-runs" in path:
            return json.dumps({"check_runs": runs or []}).encode()
        if "/status?" in path:
            return json.dumps({"statuses": []}).encode()
        if "/actions/runs" in path:
            return json.dumps({"workflow_runs": []}).encode()
        if "/pulls?" in path:
            return json.dumps(pulls).encode()
        number = int(path.rsplit("/", 1)[1])
        if number in fail_detail:
            raise urllib.error.URLError("boom")
        return json.dumps({"additions": number, "deletions": 2, "changed_files": 3, "commits": 4}).encode()
    return gh


class Enrichment(Base):
    def state(self, gh):
        with mock.patch.object(pr, "REPOS", ["o/a"]), mock.patch.object(pr, "gh", gh):
            return pr.enrich(pr.open_prs(force=True))

    def test_checks_outcomes(self):
        run = lambda status, conclusion: {"status": status, "conclusion": conclusion}
        cases = {
            "failure": [run("completed", "success"), run("completed", "timed_out")],
            "pending": [run("completed", "success"), run("in_progress", None)],
            "success": [run("completed", "success"), run("completed", "skipped"), run("completed", "neutral")],
            "none": [],
        }
        for want, runs in cases.items():
            pr.CHECKS.clear()
            self.assertEqual(self.state(fake_gh([pull(1)], runs))[0]["checks"], want)

    def test_checks_request_failure_is_unknown(self):
        def gh(path, accept=None):
            if "/check-runs" in path:
                raise urllib.error.URLError("down")
            return fake_gh([pull(1)])(path)
        self.assertEqual(self.state(gh)[0]["checks"], "unknown")

    def test_pr_shape_and_detail_cached_per_sha(self):
        calls = []
        first = self.state(fake_gh([pull(5)], calls=calls))[0]
        self.assertEqual((first["additions"], first["deletions"], first["changed_files"], first["commits"]), (5, 2, 3, 4))
        self.assertEqual(first["labels"], [{"name": "bug", "color": "d73a4a"}])
        calls.clear()
        self.state(fake_gh([pull(5)], calls=calls))
        self.assertFalse([c for c in calls if "/pulls/5" in c])
        calls.clear()
        self.state(fake_gh([pull(5, "newsha")], calls=calls))
        self.assertTrue([c for c in calls if "/pulls/5" in c])

    def test_checks_are_cached_until_they_expire(self):
        calls = []
        self.state(fake_gh([pull(1)], calls=calls))
        self.state(fake_gh([pull(1)], calls=calls))
        self.assertEqual(len([c for c in calls if "/check-runs" in c]), 1)
        pr.CHECKS[("o/a", "s1")] = (pr.time.time() - pr.CHECKS_CACHE_SECONDS - 1, "pending")
        self.state(fake_gh([pull(1)], calls=calls))
        self.assertEqual(len([c for c in calls if "/check-runs" in c]), 2)

    def test_failed_detail_leaves_other_prs_intact(self):
        out = self.state(fake_gh([pull(1), pull(2)], fail_detail=(1,)))
        self.assertNotIn("additions", out[0])
        self.assertEqual(out[0]["checks"], "none")
        self.assertEqual(out[1]["additions"], 2)

    def test_an_unreadable_findings_store_does_not_hide_other_pull_requests(self):
        bad = pr.findings.path_for("o/a", 1, "sonnet")
        bad.parent.mkdir(parents=True, exist_ok=True)
        bad.write_text("{broken", encoding="utf-8")
        pr.findings.save("o/a", 2, "sonnet", {"findings": [{"id": "F1", "status": "open", "severity": "high", "kind": "correctness"}], "rounds": [], "next": 2})
        reviews = {"sonnet": (None, {"state": "done", "finished": 100, "findings_listed": True})}
        with mock.patch.object(pr, "stored_files", return_value=reviews), mock.patch.object(pr.errorlog, "report") as logged:
            rows = self.state(fake_gh([pull(1), pull(2)]))
        self.assertEqual([r["number"] for r in rows], [1, 2])
        self.assertEqual(rows[0]["review_outcome"], {"open": None, "by_model": {}, "held": 0, "complete": False, "unavailable": True})
        self.assertEqual(rows[1]["review_outcome"]["open"], 1)
        self.assertTrue(logged.called)


class QueueReviewOutcome(Base):
    def test_completed_review_does_not_mean_no_open_findings(self):
        row = {"repo": "o/a", "number": 5, "sha": "s1"}
        reviews = {"sonnet": (None, {"state": "done", "finished": 100, "findings_listed": True})}
        with mock.patch.object(pr, "stored_files", return_value=reviews):
            with mock.patch.object(pr.ready, "tracked", return_value=[("sonnet", {}), ("opus", {})]):
                result = pr.review_fields(row)
                self.assertEqual(result["review"]["state"], "done")
                self.assertEqual(result["review_outcome"],
                                 {"open": 2, "by_model": {"sonnet": 1, "opus": 1}, "held": 0, "complete": True})
            with mock.patch.object(pr.ready, "tracked", return_value=[("opus", {"severity": "low", "kind": "tests"}), ("sonnet", {"severity": "medium", "kind": "docs"})]):
                self.assertEqual(pr.review_fields(row)["review_outcome"],
                                 {"open": 0, "by_model": {}, "held": 0, "advisory": 2, "complete": True})
            with mock.patch.object(pr.ready, "tracked", return_value=[]):
                self.assertEqual(pr.review_fields(row)["review_outcome"],
                                 {"open": 0, "by_model": {}, "held": 0, "complete": True})
                for change in ({"truncated": True}, {"findings_listed": None}, {"findings_listed": False}):
                    saved = reviews["sonnet"][1]
                    with mock.patch.dict(saved, change):
                        self.assertFalse(pr.review_fields(row)["review_outcome"]["complete"])

    def test_no_result_or_conclusion_without_a_review_of_the_current_commit(self):
        row = {"repo": "o/a", "number": 5, "sha": "s1"}
        with mock.patch.object(pr, "stored_files", return_value={}), mock.patch.object(pr, "latest_other", return_value=True), \
                mock.patch.object(pr.ready, "tracked") as tracked:
            result = pr.review_fields(row)
            self.assertEqual(result["review"]["state"], "stale")
            self.assertIsNone(result["review_outcome"])
            tracked.assert_not_called()


class BatchAndPosition(Base):
    def setUp(self):
        super().setUp()
        while not pr.JOBS.empty():
            pr.JOBS.get_nowait()
        for patcher in (mock.patch.object(pr, "REPOS", ["o/a"]), mock.patch.object(pr, "gh", fake_gh([pull(1), pull(2), pull(3)])),
                        mock.patch.object(pr, "configured", lambda: {"github": True, "claude": True})):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_batch_with_bad_item_and_duplicate(self):
        out = pr.enqueue_batch([{"repo": "o/a", "number": 1}, {"repo": "o/a", "number": 99}, {"repo": "o/a", "number": 1}, "junk", {"repo": "o/a", "number": 2}], "sonnet")
        self.assertEqual(out["queued"], [{"repo": "o/a", "number": 1, "sha": "s1"}, {"repo": "o/a", "number": 2, "sha": "s2"}])
        self.assertEqual([s["number"] for s in out["skipped"]], [99, 1, None])
        self.assertEqual(out["skipped"][1]["reason"], "already running")
        self.assertEqual(pr.JOBS.qsize(), 2)

    def test_batch_limits(self):
        with self.assertRaises(ValueError):
            pr.enqueue_batch([{"repo": "o/a", "number": 1}] * 26, "sonnet")
        with self.assertRaises(ValueError):
            pr.enqueue_batch([], "gpt")

    def test_queue_cap_rejects_single_and_skips_in_batch(self):
        with mock.patch.object(pr, "MAX_QUEUE", 2):
            pr.enqueue("o/a", 1, "sonnet")
            pr.enqueue("o/a", 2, "sonnet")
            with self.assertRaises(pr.Busy):
                pr.enqueue("o/a", 3, "sonnet")
            out = pr.enqueue_batch([{"repo": "o/a", "number": 3}], "sonnet")
            self.assertEqual(out["queued"], [])
            self.assertIn("queue is full", out["skipped"][0]["reason"])

    def test_single_enqueue_returns_sha(self):
        self.assertEqual(pr.enqueue("o/a", 3, "opus", "low"), ("s3", True, "low"))

    def test_single_run_reports_a_request_that_was_not_queued_with_the_running_effort(self):
        body = {"repo": "o/a", "number": 1, "model": "sonnet", "effort": "low"}
        self.assertEqual(pr.handle_run(body), (202, {"queued": True, "sha": "s1"}))
        again = pr.handle_run(dict(body, effort="high"))
        self.assertEqual(again, (202, {"queued": False, "sha": "s1", "reason": "already running", "effort": "low"}))
        self.assertEqual(pr.JOBS.qsize(), 1)
        self.assertEqual(pr.handle_run(dict(body, model="opus", effort="high"))[1]["queued"], True)
        batch = pr.handle_run({"items": [{"repo": "o/a", "number": 1}], "model": "sonnet", "effort": "high"})[1]
        self.assertEqual(batch["skipped"], [{"repo": "o/a", "number": 1, "reason": "already running", "effort": "low"}])
        self.assertEqual(batch["skipped"][0]["reason"], again[1]["reason"])

    def test_queue_positions(self):
        pr.enqueue_batch([{"repo": "o/a", "number": n} for n in (1, 2, 3)], "sonnet")
        pos = lambda n: pr.status_of({"repo": "o/a", "number": n, "sha": "s%d" % n})
        self.assertEqual([pos(n)["position"] for n in (1, 2, 3)], [1, 2, 3])
        with pr.RUN_LOCK:
            pr.RUNNING[("o/a", 1, "s1", "sonnet")]["state"] = "running"
            pr.QUEUE.remove(("o/a", 1, "s1", "sonnet"))
        self.assertEqual(pos(1)["state"], "running")
        self.assertNotIn("position", pos(1))
        self.assertEqual([pos(n)["position"] for n in (2, 3)], [1, 2])


SHA = "abcdef1234567890"
PR1 = {"repo": "o/a", "number": 1, "sha": SHA}


def stored(model, finished, text="Ship\n", state="done", **extra):
    return dict({"state": state, "model": model, "effort": "high", "text": text, "started": finished - 5, "finished": finished, "truncated": False,
                 "title": "t", "error": None, "posted": None, "post_error": None}, **extra)


def put(model, finished, **kw):
    pr.save_review("o/a", 1, SHA, model, stored(model, finished, **kw))


def posting_gh(comments=(), state="open", writes=None, fail_write=False, review_comments=(), fail_review=False):
    def gh(path, accept=None):
        if path == "/user":
            return json.dumps({"login": "Bot"}).encode()
        if "/pulls/" in path and "/comments" in path:
            return json.dumps([dict(c, user={"login": c.get("login", "bot")}) for c in review_comments]).encode()
        if "/issues/" in path:
            return json.dumps([dict(c, user={"login": c.get("login", "bot")}) for c in comments]).encode()
        return json.dumps({"state": state}).encode()

    def gh_write(method, path, payload):
        if fail_write or (fail_review and path.endswith("/reviews")):
            raise urllib.error.URLError("denied")
        writes.append((method, path, payload))
        return json.dumps({"html_url": "http://c/1", "id": 9}).encode()
    return gh, gh_write


class Settings(Base):
    def test_dashboard_patch_saves_only_changed_keys(self):
        original_effort = pr.load_settings()["default_effort"]
        pr.update_settings({"auto_post": False})
        code, result = pr.handle_settings({"default_effort": "high", "_expected": {"default_effort": original_effort}})
        self.assertEqual(code, 200)
        self.assertEqual(result["default_effort"], "high")
        self.assertFalse(result["auto_post"])

    def test_dashboard_patch_rejects_conflict_without_saving_other_keys(self):
        pr.update_settings({"default_effort": "high", "auto_post": False})
        code, result = pr.handle_settings({"default_effort": "low", "auto_post": True,
                                           "_expected": {"default_effort": "medium", "auto_post": False}})
        self.assertEqual(code, 409)
        self.assertEqual(result["settings"]["default_effort"], "high")
        self.assertFalse(pr.load_settings()["auto_post"])

    def test_settings_never_show_a_key(self):
        secrets = {"github-token": "ghp_secret_token_value_1", "claude-oauth-token": "sk-ant-oat-secret-2", "proxy-secret": "proxy-secret-3"}
        with mock.patch.object(pr, "read_secret", lambda n: secrets.get(n, "")), mock.patch.object(pr, "opencode_key", lambda: "oc_sk_secret_4"), \
                mock.patch.object(pr, "OPENCODE_BASE_URL", "https://user:pass-secret-5@opencode.example:8443/inference/go"):
            out = json.dumps([pr.settings_view(), pr.configured()])
        for value in list(secrets.values()) + ["oc_sk_secret_4", "pass-secret-5", "user:"]:
            self.assertNotIn(value, out)
        self.assertIn('"endpoint": "opencode.example:8443"', out)
        self.assertIn('"key_set": true', out)

    def test_defaults_and_roundtrip(self):
        with mock.patch.object(pr, "read_secret", lambda n: ""), mock.patch.object(pr, "opencode_key", lambda: ""), mock.patch.object(pr, "meta_key", lambda: ""):
            view = pr.settings_view()
        self.assertEqual(view, {"default_model": "sonnet", "default_effort": "medium", "auto_post": True, "verify": True, "auto_review": False, "auto_review_merged": False, "skip_draft_auto_review": False, "high_risk_claude": False, "enforce_draft": False, "auto_commit_suggestions": False, "inline_suggestions": True, "followup_min_severity": "medium", "edit_comment_in_place": False, "comment_style": "board",
                                "opencode_checker": "sonnet", "check_min_severity": "medium", "check_strictness": "strict", "audit_every": 0, "claude_cap": 50000,
                                "ready_status": True, "ready_allows": "none", "default_reviewer": "claude", "opencode_model": "", "meta_model": "ember_1_1", "claude_model": "sonnet", "claude_models": ["sonnet", "opus", "haiku"], "meta_models": ["ember_1_1"], "opencode_models": [],
                                "models": ["sonnet", "opus", "haiku", "ember_1_1"], "efforts": ["low", "medium", "high"], "model_names": {"ember_1_1": "Ember 1.1 (Meta)"}, "checkers": ["sonnet", "opus"], "strictness_options": ["strict", "lenient"],
                                "audit_every_options": [0, 5, 10, 20], "claude_caps": [0, 25000, 50000, 100000, 250000],
                                "providers": {"github": {"token_set": False, "app_set": False}, "claude": {"signed_in": view["providers"]["claude"]["signed_in"], "models": ["sonnet", "opus", "haiku"]},
                                              "meta": {"key_set": False, "endpoint": "api.meta.ai", "models": {"ember_1_1": "muse-ember-1.1"}},
                                              "opencode": {"key_set": False, "endpoint": "opencode.ai", "models": {}}},
                                "repos": {"server": pr.ENV_REPOS, "added": [], "max": 50, "error": "", "errors": {}, "open": {}}})
        self.assertNotIn("oc_sk", json.dumps(view))
        out = pr.update_settings({"default_model": "haiku", "auto_post": False})
        self.assertEqual((out["default_model"], out["default_effort"], out["auto_post"]), ("haiku", "medium", False))
        self.assertEqual(json.loads((pr.DATA / "settings.json").read_text())["default_model"], "haiku")

    def test_bad_values_rejected_and_nothing_saved(self):
        for body in ({"default_model": "gpt"}, {"default_effort": "max"}, {"auto_post": "yes"}, {"other": 1}, {"default_model": "opus", "auto_post": 1}):
            with self.assertRaises(ValueError):
                pr.update_settings(body)
        self.assertFalse((pr.DATA / "settings.json").exists())

    def test_corrupt_file_falls_back_per_key(self):
        (pr.DATA / "settings.json").write_text('{"default_model": "nope", "default_effort": "low"}')
        self.assertEqual((pr.load_settings()["default_model"], pr.load_settings()["default_effort"]), ("sonnet", "low"))

    def test_run_uses_saved_defaults(self):
        pr.update_settings({"default_model": "opus", "default_effort": "high"})
        with mock.patch.object(pr, "REPOS", ["o/a"]), mock.patch.object(pr, "gh", fake_gh([pull(1)])), mock.patch.object(pr, "configured", lambda: {"github": True, "claude": True}):
            pr.enqueue("o/a", 1)
            self.addCleanup(lambda: [pr.JOBS.get_nowait() for _ in range(pr.JOBS.qsize())])
        self.assertEqual(pr.JOBS.get_nowait(), ("o/a", 1, "s1", "opus", "high"))


class StoredReviews(Base):
    def test_models_coexist_and_order_newest_first(self):
        put("sonnet", 100)
        put("opus", 200)
        put("sonnet", 300)
        self.assertEqual([(e["model"], e["finished"]) for e in pr.entries(PR1)], [("sonnet", 300), ("opus", 200)])
        self.assertEqual(pr.load_review("o/a", 1, SHA, "opus")["finished"], 200)
        self.assertEqual(pr.load_review("o/a", 1, SHA)["model"], "sonnet")
        self.assertEqual(pr.review_file("o/a", 1, SHA, "opus").name, "1-abcdef123456-opus.json")

    def test_legacy_file_is_read_as_sonnet(self):
        legacy = {"state": "done", "model": "sonnet", "text": "old", "finished": 50}
        nomodel = {"state": "done", "text": "older", "finished": 40}
        pr.write_json(pr.review_file("o/a", 1, SHA), legacy)
        self.assertEqual(pr.load_review("o/a", 1, SHA, "sonnet")["text"], "old")
        pr.write_json(pr.review_file("o/a", 1, SHA), nomodel)
        self.assertEqual(pr.entries(PR1)[0]["model"], "sonnet")
        put("sonnet", 60, text="new")
        self.assertEqual(pr.load_review("o/a", 1, SHA, "sonnet")["text"], "new")

    def test_summary_and_reviews_list(self):
        put("sonnet", 100)
        put("opus", 200, posted={"url": "u", "at": 1})
        put("haiku", 300, state="failed", error="bad")
        found = pr.entries(PR1)
        self.assertEqual([e["model"] for e in found], ["haiku", "opus", "sonnet"])
        summary = pr.summary_of(PR1, found)
        self.assertEqual((summary["state"], summary["model"], summary["error"], summary["posted"], summary["effort"]), ("failed", "haiku", "bad", None, "high"))
        listed = [pr.brief(e) for e in found]
        self.assertEqual(listed[1]["posted"], {"url": "u", "at": 1})
        self.assertNotIn("error", listed[2])
        self.assertEqual(listed[0]["error"], "bad")

    def test_active_review_is_newest_and_stale_detection(self):
        put("sonnet", 100)
        with pr.RUN_LOCK:
            pr.RUNNING[("o/a", 1, SHA, "opus")] = {"state": "queued", "effort": "low"}
            pr.QUEUE.append(("o/a", 1, SHA, "opus"))
        found = pr.entries(PR1)
        self.assertEqual((found[0]["model"], found[0]["state"], found[0]["position"]), ("opus", "queued", 1))
        self.assertEqual(pr.summary_of(PR1, found)["position"], 1)
        other = dict(PR1, sha="ffffffffffffffff")
        self.assertEqual(pr.status_of(other), {"state": "stale"})
        self.assertEqual(pr.status_of(dict(PR1, number=2)), {"state": "none"})


class Posting(Base):
    def setUp(self):
        super().setUp()
        pr.update_settings({"comment_style": "separate"})

    def post(self, model="sonnet", **kw):
        writes = []
        gh, gh_write = posting_gh(writes=writes, **kw)
        with mock.patch.object(pr, "gh", gh), mock.patch.object(pr, "gh_write", gh_write):
            try:
                return pr.post_review("o/a", 1, SHA, model), writes
            except Exception:
                return None, writes

    def test_creates_and_never_edits_an_earlier_comment(self):
        put("sonnet", 100, text="Fix first")
        url, writes = self.post()
        self.assertEqual((url, writes[0][0], writes[0][1]), ("http://c/1", "POST", "/repos/o/a/issues/1/comments"))
        writes2 = []
        gh, gh_write = posting_gh(comments=[{"id": 3, "body": "hi"}, {"id": 7, "body": pr.MARKER + "\nold"}], writes=writes2)
        with mock.patch.object(pr, "gh", gh), mock.patch.object(pr, "gh_write", gh_write):
            pr.post_review("o/a", 1, SHA, "sonnet")
        self.assertEqual([(w[0], w[1]) for w in writes2], [("POST", "/repos/o/a/issues/1/comments")])

    def test_body_format_and_no_attribution(self):
        put("opus", 100, text="Hi @nomad and @ alone, @org/team")
        _, writes = self.post("opus")
        body = writes[0][2]["body"]
        self.assertTrue(body.startswith("<!-- pr-review:B -->\n### Automated review (reviewer B)\n_Commit `abcdef1`_\n\nHi @"))
        self.assertNotIn("@nomad", body)
        self.assertNotIn("@org", body)
        for word in ("claude", "anthropic", "sonnet", "opus", "haiku"):
            self.assertNotIn(word, body.lower())

    def test_sanitize_strips_injection(self):
        out = pr.sanitize_comment("![x](http://e/x.png) <img src=x> [a](http://e/) [ok](https://github.com/o/a) http://evil.io/p see #12 and o/a#3 `x`")
        for bad in ("http://e", "evil.io", "<img", "![", "#12", "o/a#3"):
            self.assertNotIn(bad, out)
        self.assertIn("https://github.com/o/a", out)

    def test_sanitize_catches_www_and_uppercase_links(self):
        for bad in ("WWW.evil.example/login", "HTTP://evil.example/x", "www.evil.example", "[t](HTTPS://evil.example)", "see https://github.com.evil.example/a"):
            out = pr.sanitize_comment(bad)
            self.assertNotIn("evil.example", out, bad)

    def test_foreign_marker_comment_is_never_updated(self):
        writes = []
        spoof = {"id": 5, "body": slot_marker("sonnet") + "\nspoof", "login": "outsider"}
        gh, gh_write = posting_gh(comments=[spoof], writes=writes)
        put("sonnet", 100)
        with mock.patch.object(pr, "gh", gh), mock.patch.object(pr, "gh_write", gh_write):
            pr.post_review("o/a", 1, SHA, "sonnet")
        self.assertEqual((writes[0][0], writes[0][1]), ("POST", "/repos/o/a/issues/1/comments"))

    def test_body_capped(self):
        body = pr.comment_body(SHA, "x" * 100000, "sonnet")
        self.assertEqual(len(body), pr.MAX_COMMENT)
        self.assertTrue(body.endswith(pr.TRUNCATED_NOTE))

    def test_closed_pr_not_posted(self):
        put("sonnet", 100)
        url, writes = self.post(state="closed")
        self.assertEqual((url, writes), (None, []))
        self.assertEqual(pr.load_review("o/a", 1, SHA, "sonnet")["post_error"], "pull request is not open")

    def test_failed_review_never_posted(self):
        put("sonnet", 100, state="failed", error="x")
        url, writes = self.post()
        self.assertEqual((url, writes), (None, []))

    def test_post_failure_recorded_review_kept(self):
        put("sonnet", 100)
        url, _ = self.post(fail_write=True)
        saved = pr.load_review("o/a", 1, SHA, "sonnet")
        self.assertIsNone(url)
        self.assertEqual((saved["state"], saved["posted"]), ("done", None))
        self.assertIn("denied", saved["post_error"])

    def test_each_reviewer_gets_its_own_comment(self):
        put("sonnet", 100, text="A text")
        put("opus", 200, text="B text")
        comments, writes = [], []

        def gh(path, accept=None):
            if path == "/user":
                return json.dumps({"login": "bot"}).encode()
            if "/issues/" in path:
                return json.dumps(comments).encode()
            return json.dumps({"state": "open"}).encode()

        def gh_write(method, path, payload):
            writes.append((method, path))
            if method == "POST":
                comments.append({"id": 10 + len(comments), "body": payload["body"], "user": {"login": "bot"}})
            else:
                next(c for c in comments if c["id"] == int(path.rsplit("/", 1)[1]))["body"] = payload["body"]
            return json.dumps({"html_url": "http://c/" + str(len(writes)), "id": 9}).encode()
        with mock.patch.object(pr, "gh", gh), mock.patch.object(pr, "gh_write", gh_write):
            pr.post_review("o/a", 1, SHA, "sonnet")
            pr.post_review("o/a", 1, SHA, "opus")
            pr.post_review("o/a", 1, SHA, "sonnet")
        self.assertEqual([w[0] for w in writes], ["POST", "POST"])
        self.assertEqual(len(comments), 2)
        self.assertIn("reviewer A", comments[0]["body"])
        self.assertIn("reviewer B", comments[1]["body"])
        self.assertIsNotNone(pr.load_review("o/a", 1, SHA, "sonnet")["posted"])
        self.assertIsNotNone(pr.load_review("o/a", 1, SHA, "opus")["posted"])

    def run_job_stub(self, auto_post):
        pr.update_settings({"auto_post": auto_post})
        writes = []
        gh, gh_write = posting_gh(writes=writes)
        with mock.patch.object(pr, "run_job", lambda *a: put("sonnet", 100)), mock.patch.object(pr, "gh", gh), mock.patch.object(pr, "gh_write", gh_write):
            pr.process_job(("o/a", 1, SHA, "sonnet", "low"))
        return writes

    def test_auto_post_on_and_off(self):
        self.assertEqual(len(self.run_job_stub(True)), 1)
        self.assertIsNotNone(pr.load_review("o/a", 1, SHA, "sonnet")["posted"])
        pr.review_file("o/a", 1, SHA, "sonnet").unlink()
        self.assertEqual(self.run_job_stub(False), [])
        self.assertIsNone(pr.load_review("o/a", 1, SHA, "sonnet")["posted"])
        self.assertEqual(pr.RUNNING, {})

    def test_older_review_errors_are_scrubbed_when_read(self):
        secret = "private-value-123456"
        put("sonnet", 100, state="failed", error=secret, post_error="ghp_" + "a" * 30)
        with mock.patch.object(pr, "secret_values", return_value=[secret]):
            saved = pr.load_review("o/a", 1, SHA, "sonnet")
            self.assertNotIn(secret, saved["error"])
            self.assertNotIn("ghp_", saved["post_error"])

    def test_review_and_post_errors_are_scrubbed_before_storage(self):
        secret = "private-value-123456"
        message = secret + " ghp_" + "a" * 30
        with mock.patch.object(pr, "secret_values", return_value=[secret]), mock.patch.object(pr, "run_job", side_effect=RuntimeError(message)):
            pr.process_job(("o/a", 1, SHA, "opus", "low"))
            error = pr.load_review("o/a", 1, SHA, "opus")["error"]
            self.assertNotIn(secret, error)
            self.assertNotIn("ghp_", error)
            put("sonnet", 100)
            with mock.patch.object(pr, "push_comment", side_effect=RuntimeError(message)):
                with self.assertRaises(RuntimeError):
                    pr.post_review("o/a", 1, SHA, "sonnet")
            error = pr.load_review("o/a", 1, SHA, "sonnet")["post_error"]
            self.assertNotIn(secret, error)
            self.assertNotIn("ghp_", error)

    def test_job_failure_saves_failed_review(self):
        def boom(*a):
            raise RuntimeError("claude failed")
        with mock.patch.object(pr, "run_job", boom):
            pr.process_job(("o/a", 1, SHA, "opus", "low"))
        saved = pr.load_review("o/a", 1, SHA, "opus")
        self.assertEqual((saved["state"], saved["effort"], saved["error"]), ("failed", "low", "claude failed"))

    def test_a_review_that_hits_the_rate_limit_is_queued_again_not_failed(self):
        def limited(*a):
            raise pr.RateLimited("GitHub rate limit reached, calls resume in 6 minutes", time.time() + 5)
        timers = []
        with mock.patch.object(pr, "run_job", limited), mock.patch.object(pr.threading, "Timer", lambda delay, fn: timers.append((delay, fn)) or mock.Mock()):
            pr.process_job(("o/a", 1, SHA, "opus", "low"))
        self.assertIsNone(pr.load_review("o/a", 1, SHA, "opus"))
        self.assertEqual(pr.RUNNING[("o/a", 1, SHA, "opus")]["state"], "queued")
        self.assertIn("timer", pr.RUNNING[("o/a", 1, SHA, "opus")])
        (delay, requeue), = timers
        self.assertGreaterEqual(delay, 30)
        requeue()
        self.assertEqual(pr.RUNNING[("o/a", 1, SHA, "opus")]["state"], "queued")
        self.assertNotIn("timer", pr.RUNNING[("o/a", 1, SHA, "opus")])
        job = pr.JOBS.get_nowait()
        self.assertEqual((tuple(job), job.waits), (("o/a", 1, SHA, "opus", "low"), 1))
        requeue()
        self.assertTrue(pr.JOBS.empty())
        job.waits = pr.RATE_WAITS
        pr.RUNNING.clear()
        pr.QUEUE.clear()
        with mock.patch.object(pr, "run_job", limited):
            pr.process_job(job)
        self.assertEqual(pr.load_review("o/a", 1, SHA, "opus")["state"], "failed")


    def test_a_long_rate_limit_wait_does_not_retry_before_reset(self):
        timers = []
        with mock.patch.object(pr.time, "time", return_value=1000), mock.patch.object(pr.threading, "Timer", lambda delay, fn: timers.append(delay) or mock.Mock()):
            pr.wait_out_rate_limit(("o/a", 1, SHA, "opus", "low"), 1000 + 6 * 3600)
        self.assertEqual(timers, [6 * 3600 + 5])

    def test_transient_worker_failure_retries_twice_then_fails(self):
        job = pr.Job(("o/a", 1, SHA, "sonnet", "low"))
        timers = []
        with mock.patch.object(pr, "run_job", side_effect=pr.remote.WorkerError("the review worker refused the call: HTTP 504")), \
                mock.patch.object(pr.threading, "Timer", lambda delay, fn: timers.append(delay) or mock.Mock()):
            pr.process_job(job)
            pr.RUNNING.clear()
            pr.process_job(job)
        self.assertEqual(timers, [10.0, 10.0])
        self.assertEqual(job.retries, 2)
        self.assertTrue(job.local_only)
        self.assertIsNone(pr.load_review("o/a", 1, SHA, "sonnet"))
        pr.RUNNING.clear()
        with mock.patch.object(pr, "run_job", side_effect=pr.remote.WorkerError("HTTP 504")):
            pr.process_job(job)
        self.assertEqual(pr.load_review("o/a", 1, SHA, "sonnet")["state"], "failed")



NEW = "b" * 40


class FixesForReviewAccuracy(Base):
    def test_open_prs_reads_every_page_and_skips_a_failing_repo(self):
        calls = []

        def gh(path, accept=None):
            calls.append(path)
            if path.startswith("/repos/o/b/"):
                raise urllib.error.HTTPError(path, 404, "Not Found", {}, None)
            page = 2 if "page=2" in path else 1
            return json.dumps([pull(n) for n in (range(1, 101) if page == 1 else range(101, 104))]).encode()
        with mock.patch.object(pr, "gh", gh):
            prs = pr.open_prs(force=True)
        self.assertEqual(len(prs), 103)
        self.assertEqual(len([c for c in calls if c.startswith("/repos/o/a/")]), 4)
        self.assertIn("o/b", pr.repo_errors())
        self.assertNotIn("o/a", pr.repo_errors())

    def test_open_prs_raises_when_every_repo_fails(self):
        def gh(path, accept=None):
            raise urllib.error.URLError("down")
        with mock.patch.object(pr, "gh", gh), self.assertRaises(urllib.error.URLError):
            pr.open_prs(force=True)

    def test_bare_token_prefixes_do_not_discard_a_review(self):
        with mock.patch.object(pr, "secret_values", lambda: []):
            self.assertFalse(pr.leaks_secret("The filter misses keys that start with `sk-ant-` or `github_pat_`."))
            self.assertTrue(pr.leaks_secret("key sk-ant-api03-" + "x" * 30))
            self.assertTrue(pr.leaks_secret("github_pat_" + "A" * 22 + "_" + "b" * 20))

    def moved_job(self, meta_sha, already_queued=False):
        seen = {}

        def gh(path, accept=None):
            if accept and "diff" in accept:
                return b"diff --git a/x b/x\n"
            return json.dumps({"number": 1, "title": "T", "body": "", "head": {"ref": "h", "sha": meta_sha}, "base": {"ref": "main"},
                               "changed_files": 1, "additions": 1, "deletions": 0}).encode()

        def checkout(repo, number, sha=None):
            seen["checkout"] = sha
            return None

        def ci(repo, sha):
            seen["ci"] = sha
            return "ci"
        pr.update_settings({"auto_post": False})
        if already_queued:
            pr.RUNNING[("o/a", 1, NEW, "sonnet")] = {"state": "queued", "effort": "low"}
        with mock.patch.object(pr, "gh", gh), mock.patch.object(pr, "checkout", checkout), mock.patch.object(pr, "ci_summary", ci), \
                mock.patch.object(pr, "run_claude", lambda *a, **k: "Ship"):
            pr.process_job(("o/a", 1, SHA, "sonnet", "low"))
        return seen

    def test_review_of_a_pr_that_moved_while_queued_is_stored_under_the_new_head(self):
        seen = self.moved_job(NEW)
        self.assertEqual((seen["checkout"], seen["ci"]), (NEW, NEW))
        self.assertEqual(pr.load_review("o/a", 1, NEW, "sonnet")["state"], "done")
        self.assertIsNone(pr.load_review("o/a", 1, SHA, "sonnet"))
        self.assertEqual(pr.RUNNING, {})

    def test_review_is_skipped_when_the_new_head_is_already_queued(self):
        seen = self.moved_job(NEW, already_queued=True)
        self.assertEqual(seen, {})
        self.assertIsNone(pr.load_review("o/a", 1, NEW, "sonnet"))
        self.assertIsNone(pr.load_review("o/a", 1, SHA, "sonnet"))
        self.assertEqual(list(pr.RUNNING), [("o/a", 1, NEW, "sonnet")])

    def test_review_of_an_unchanged_pr_keeps_its_commit(self):
        seen = self.moved_job(SHA)
        self.assertEqual(seen["ci"], SHA)
        self.assertEqual(pr.load_review("o/a", 1, SHA, "sonnet")["state"], "done")

    def git_checkout(self, sha, fail_fetch_by_id=False, head=None):
        calls = []

        def run(cmd, **kw):
            calls.append(cmd[1:])
            if fail_fetch_by_id and cmd[1] == "fetch" and cmd[-1] == sha:
                raise subprocess.CalledProcessError(128, cmd)
            return mock.Mock(returncode=0, stdout=(head or sha or "") + "\n", stderr="")
        with mock.patch.object(pr, "verify_checkout_storage"), mock.patch.object(pr, "run_limited", run), mock.patch.object(pr, "read_secret", lambda name: "tok" if name == "github-token" else ""):
            return pr.checkout("o/a", 7, sha), calls

    def test_checkout_fetches_the_exact_commit(self):
        dest, calls = self.git_checkout(NEW)
        self.assertIsNotNone(dest)
        self.assertEqual(calls[1][-1], NEW)
        self.assertIn(["rev-parse", "FETCH_HEAD"], calls)

    def test_checkout_falls_back_to_the_pr_head_and_refuses_a_different_commit(self):
        dest, calls = self.git_checkout(NEW, fail_fetch_by_id=True)
        self.assertIsNotNone(dest)
        self.assertEqual(calls[2][-1], "pull/7/head")
        shutil.rmtree(dest)
        dest, _ = self.git_checkout(NEW, fail_fetch_by_id=True, head="c" * 40)
        self.assertIsNone(dest)
        self.assertEqual(list((pr.DATA / "checkouts").iterdir()), [])

    def test_checkout_without_a_commit_and_bad_commit_ids(self):
        dest, calls = self.git_checkout(None, head=NEW)
        self.assertEqual(calls[1][-1], "pull/7/head")
        self.assertEqual(pr.CHECKOUT_SHAS.pop(dest), NEW, "the fetched commit is recorded for the remote worker")
        with self.assertRaises(ValueError):
            pr.checkout("o/a", 7, "--upload-pack=x")

    def test_leftover_checkouts_are_cleared(self):
        (pr.DATA / "checkouts" / "o__b-3-1").mkdir(parents=True)
        with mock.patch.object(pr, "verify_checkout_storage"):
            pr.clear_checkouts()
        self.assertEqual(list((pr.DATA / "checkouts").iterdir()), [])


class Http(Base):
    def setUp(self):
        super().setUp()
        for patcher in (mock.patch.object(pr, "read_secret", lambda name: "sek" if name == "proxy-secret" else ""), mock.patch.object(pr, "REPOS", ["o/a"])):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), pr.Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def call(self, method, path, body=None, headers=None):
        base = {"X-Review-Proxy": "sek", "X-Auth-Request-Preferred-Username": "nomad", "X-Requested-With": "pr-review"}
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1])
        conn.request(method, path, json.dumps(body) if body is not None else None, dict(base, **(headers or {})))
        resp = conn.getresponse()
        raw = resp.read()
        try:
            return resp.status, json.loads(raw)
        except ValueError:
            return resp.status, raw

    def test_settings_get_post_and_gates(self):
        self.assertEqual(self.call("GET", "/review/api/settings")[1]["default_model"], "sonnet")
        code, out = self.call("POST", "/review/api/settings", {"default_effort": "high"})
        self.assertEqual((code, out["default_effort"]), (200, "high"))
        self.assertEqual(self.call("POST", "/review/api/settings", {"default_effort": "max"})[0], 400)
        self.assertEqual(self.call("POST", "/review/api/settings", {"auto_post": False}, {"X-Requested-With": ""})[0], 400)
        self.assertEqual(self.call("POST", "/review/api/settings", {"auto_post": False}, {"X-Review-Proxy": "bad"})[0], 403)
        self.assertEqual(self.call("POST", "/review/api/settings", {"auto_post": False}, {"X-Auth-Request-Preferred-Username": "eve"})[0], 403)
        self.assertTrue(pr.load_settings()["auto_post"])

    def test_the_flow_board_is_owner_only_on_the_page_and_its_api(self):
        with mock.patch.object(pr, "ALLOWED_USERS", {"*"}), mock.patch.object(pr, "SETTINGS_OWNERS", {"example-user"}), \
                mock.patch.object(pr.features_api, "_open_prs", return_value=[]):
            dev = {"X-Auth-Request-Preferred-Username": "somedev"}
            owner = {"X-Auth-Request-Preferred-Username": "example-user"}
            for path in ("/review/flow", "/review/api/flow"):
                self.assertEqual(self.call("GET", path, headers=dev), (403, {"error": pr.OWNER_ONLY}), path)
            self.assertEqual(self.call("POST", "/review/api/flow", {"action": "clear_pulses"}, dev), (403, {"error": pr.OWNER_ONLY}))
            for who in (dev, owner):
                self.assertEqual(self.call("POST", "/review/flow", {"action": "clear_pulses"}, who)[0], 400, who)
            self.assertEqual(self.call("GET", "/review/flow", headers=owner)[0], 200)
            self.assertEqual(self.call("GET", "/review/api/flow", headers=owner)[0], 200)
            self.assertEqual(self.call("POST", "/review/api/flow", {"action": "clear_pulses"}, owner)[0], 200)

    def test_a_part_of_the_report_that_fails_is_logged_and_the_report_still_answers(self):
        with mock.patch.object(pr, "ALLOWED_USERS", {"*"}), mock.patch.object(pr, "SETTINGS_OWNERS", {"example-user"}), \
                mock.patch.object(pr.features_api, "_open_prs", return_value=[]), \
                mock.patch.object(pr.goals, "load", side_effect=RuntimeError("goals broke")), mock.patch.object(pr.errorlog, "warn") as warn:
            code, _ = self.call("GET", "/review/api/flow", headers={"X-Auth-Request-Preferred-Username": "example-user"})
        self.assertEqual(code, 200)
        self.assertEqual([c.args[1] for c in warn.call_args_list], ["Loading goals for the report failed"])
        self.assertEqual(str(warn.call_args.args[2]), "goals broke")

    def test_two_sync_clicks_at_once_relist_github_once(self):
        calls, gate = [], threading.Event()

        def relist(force=False):
            calls.append(force)
            gate.wait(5)
            pr.PRS.update(at=time.time(), data=[{"repo": "o/a", "number": 1}])
            return pr.PRS["data"]
        pr.SYNC["at"] = 0.0
        with mock.patch.object(pr, "open_prs", relist):
            results = []
            threads = [threading.Thread(target=lambda: results.append(pr.synced_prs())) for _ in range(2)]
            for t in threads:
                t.start()
            time.sleep(0.2)
            gate.set()
            for t in threads:
                t.join(5)
            results.append(pr.synced_prs())
        self.assertEqual(calls, [True])
        self.assertEqual(results, [[{"repo": "o/a", "number": 1}]] * 3)

    def test_a_web_caller_cannot_name_itself_an_agent(self):
        sent = {"repo": "o/a", "number": 1, "model": "sonnet", "id": "F1", "action": "teach", "reason": "x", "agent": "someone"}
        stranger = {"X-Auth-Request-Preferred-Username": "stranger"}
        with mock.patch.object(pr, "ALLOWED_USERS", {"*"}), mock.patch.object(pr, "SETTINGS_OWNERS", {"example-user"}),                 mock.patch.object(blocking, "authorized", return_value=False):
            code, out = self.call("POST", "/review/api/disprove", sent, stranger)
            self.assertEqual(code, 400)
            self.assertIn("only people who may explain findings", out["error"])
            seen = []
            with mock.patch.dict(pr.POST_ROUTES, {"/review/api/bundle": lambda body: (seen.append(dict(body)) or (200, {}))}):
                self.assertEqual(self.call("POST", "/review/api/bundle", {"repo": "o/a", "agent": "x"}, stranger)[0], 200)
            self.assertEqual(len(seen), 1)
            self.assertNotIn("agent", seen[0])
            self.assertEqual(seen[0]["_user"], "stranger")

    def test_only_settings_owners_change_settings(self):
        with mock.patch.object(pr, "ALLOWED_USERS", {"*"}), mock.patch.object(pr, "SETTINGS_OWNERS", {"example-user"}):
            dev = {"X-Auth-Request-Preferred-Username": "somedev"}
            # A non-owner is refused on every route that changes Settings, whatever the request body claims.
            for path, body in (("/review/api/settings", {"auto_post": False}), ("/review/api/settings", {"auto_post": False, "_user": "example-user"}),
                               ("/review/api/notes", {"repo": "global", "text": "x"}), ("/review/api/presets", {"id": "strict"})):
                code, out = self.call("POST", path, body, dev)
                self.assertEqual((code, out["error"]), (403, pr.OWNER_ONLY), path)
            self.assertTrue(pr.load_settings()["auto_post"])
            self.assertEqual(pr.load_notes("global"), "")
            # The owner's login, in any case, may.
            owner = {"X-Auth-Request-Preferred-Username": "example-user"}
            self.assertTrue(self.call("GET", "/review/api/settings", headers=owner)[1]["can_edit"])
            code, out = self.call("POST", "/review/api/settings", {"auto_post": False}, owner)
            self.assertEqual((code, out["auto_post"], out["can_edit"]), (200, False, True))
            self.assertEqual(self.call("POST", "/review/api/notes", {"repo": "global", "text": "be kind", "_expected": ""}, owner)[0], 200)
            self.assertEqual(self.call("POST", "/review/api/presets", {"id": "strict"}, owner)[0], 200)
            # Everything else stays open to the team: a non-owner can still rate a review.
            self.assertEqual(self.call("POST", "/review/api/feedback", {"repo": "o/a", "number": 1, "sha": SHA, "model": "sonnet", "rating": "good", "note": ""}, dev)[0], 200)

    def test_the_permission_tables_come_from_one_policy(self):
        for path in (*pr.OWNER_ROUTES, *pr.OWNER_READS, *pr.BODY_LIMITS, *pr.OWNER_ACTIONS):
            self.assertIn(path, pr.ROUTE_POLICY, path)
        self.assertEqual(len(pr.OWNER_ROUTES), len(set(pr.OWNER_ROUTES)))
        self.assertEqual(len(pr.OWNER_READS), len(set(pr.OWNER_READS)))
        self.assertEqual([p for p in pr.OWNER_ROUTES if p not in pr.POST_ROUTES], [], "an owner write has no POST handler")
        self.assertEqual(sorted(set(pr.ROUTE_POLICY) - set(pr.GET_ROUTES) - set(pr.POST_ROUTES) - {"/review/flow"}), [], "a policy names a path with no handler")

    def test_only_settings_owners_flip_the_learning_switches(self):
        with mock.patch.object(pr, "ALLOWED_USERS", {"*"}), mock.patch.object(pr, "SETTINGS_OWNERS", {"example-user"}):
            dev, owner = {"X-Auth-Request-Preferred-Username": "somedev"}, {"X-Auth-Request-Preferred-Username": "example-user"}
            before = pr.learning.settings()
            # Merge block, publishing, local model, approval and votes are settings: a non-owner is refused, and so is "Commit now".
            for body in ({"action": "settings", "block": True}, {"action": "settings", "publish": True}, {"action": "settings", "local_filter": True},
                         {"action": "settings", "votes": 5, "_user": "example-user"}, {"repo": "o/a", "action": "publish"}):
                code, out = self.call("POST", "/review/api/learning", body, dev)
                self.assertEqual((code, out["error"]), (403, pr.OWNER_ONLY), body)
            self.assertEqual(pr.learning.settings(), before)
            with mock.patch.object(blocking, "authorized", lambda repo, login: True):
                self.assertEqual(self.call("POST", "/review/api/learning", {"repo": "o/a", "action": "add", "text": "Prefer small functions."}, dev)[0], 200)
            code, out = self.call("POST", "/review/api/learning", {"action": "settings", "block": True}, owner)
            self.assertEqual((code, out["settings"]["block"]), (200, True))

    def test_settings_are_hidden_from_anyone_but_the_owner(self):
        with mock.patch.object(pr, "ALLOWED_USERS", {"*"}), mock.patch.object(pr, "SETTINGS_OWNERS", {"example-user"}), \
                mock.patch.object(pr, "open_prs", lambda force=False: []):
            dev, owner = {"X-Auth-Request-Preferred-Username": "somedev"}, {"X-Auth-Request-Preferred-Username": "example-user"}
            # The routes only the Settings page reads show the server's configuration: a non-owner is refused them.
            for path in ("/review/api/settings", "/review/api/notes", "/review/api/presets", "/review/api/grades", "/review/api/usage"):
                code, out = self.call("GET", path, headers=dev)
                self.assertEqual((code, out["error"]), (403, pr.OWNER_ONLY), path)
                if path != "/review/api/usage":  # the owner's usage reading would ask the providers; test_usage covers it
                    self.assertEqual(self.call("GET", path, headers=owner)[0], 200, path)
            # The dashboard's state gives a non-owner only what running a review needs, and says they cannot see Settings.
            view = self.call("GET", "/review/api/state", headers=dev)[1]["settings"]
            self.assertEqual(set(view), set(pr.PUBLIC_SETTINGS) | {"can_edit", "owner_only", "owner_set"})
            self.assertEqual((view["can_edit"], view["owner_set"]), (False, True))
            for key in ("providers", "repos", "auto_post", "claude_cap", "opencode_models"):
                self.assertNotIn(key, view)
            full = self.call("GET", "/review/api/state", headers=owner)[1]["settings"]
            self.assertTrue(full["can_edit"])
            self.assertIn("providers", full)
            self.assertIn("repos", full)
            # A login header that is missing or blank is nobody.
            self.assertFalse(pr.settings_for(None)["can_edit"])
            self.assertFalse(pr.settings_for("")["can_edit"])

    def test_settings_locked_for_everyone_when_no_owner_is_set(self):
        # A server whose .env forgot SETTINGS_OWNERS fails closed: nobody sees or changes Settings, and the refusal says what to set.
        with mock.patch.object(pr, "ALLOWED_USERS", {"*"}), mock.patch.object(pr, "SETTINGS_OWNERS", set()):
            for user in ("anyone", "example-user", "", None):
                self.assertFalse(pr.can_change_settings(user))
            code, out = self.call("POST", "/review/api/settings", {"auto_post": False})
            self.assertEqual((code, out["error"]), (403, pr.NO_OWNER))
            self.assertIn("SETTINGS_OWNERS", pr.NO_OWNER)
            self.assertEqual(self.call("GET", "/review/api/settings")[0], 403)
            self.assertEqual(self.call("POST", "/review/api/learning", {"action": "settings", "block": True})[0], 403)
            view = pr.settings_for("nomad")
            self.assertEqual((view["can_edit"], view["owner_set"]), (False, False))
            self.assertNotIn("providers", view)
            self.assertTrue(pr.load_settings()["auto_post"])
        with mock.patch.object(pr, "SETTINGS_OWNERS", {"example-user"}):
            self.assertFalse(pr.can_change_settings(None))
            self.assertFalse(pr.can_change_settings(""))
            self.assertTrue(pr.can_change_settings(" example-user "))

    def test_review_endpoint_model_param_and_manual_post(self):
        put("sonnet", 100, text="a")
        put("opus", 200, text="b")
        self.assertEqual(self.call("GET", f"/review/api/review?repo=o%2Fa&n=1&sha={SHA}&model=sonnet")[1]["text"], "a")
        self.assertEqual(self.call("GET", f"/review/api/review?repo=o%2fa&n=1&sha={SHA}&model=sonnet")[1]["text"], "a")
        self.assertEqual(self.call("GET", f"/review/api/review?repo=o%2Fa&n=1&sha={SHA}")[1]["text"], "b")
        self.assertEqual(self.call("GET", f"/review/api/review?repo=o%2Fa&n=1&sha={SHA}&model=gpt")[0], 400)
        self.assertEqual(self.call("GET", f"/review/api/review?repo=o%2fa&n=1&sha={SHA}&model=")[0], 400)
        self.assertEqual(self.call("GET", f"/review/api/review?repo=o%2Fa&n=1&sha={SHA}&model=haiku")[0], 404)
        writes = []
        gh, gh_write = posting_gh(writes=writes)
        with mock.patch.object(pr, "gh", gh), mock.patch.object(pr, "gh_write", gh_write):
            code, out = self.call("POST", "/review/api/post", {"repo": "o/a", "number": 1, "sha": SHA, "model": "sonnet"})
            self.assertEqual((code, out), (200, {"url": "http://c/1"}))
            self.assertEqual(self.call("POST", "/review/api/post", {"repo": "o/a", "number": 1, "sha": SHA, "model": "haiku"})[0], 400)
            self.assertEqual(self.call("POST", "/review/api/post", {"repo": "x/y", "number": 1, "sha": SHA, "model": "sonnet"})[0], 400)
            self.assertEqual(self.call("POST", "/review/api/post", {"repo": "o/a", "number": 1, "sha": "../x", "model": "sonnet"})[0], 400)
            self.assertEqual(self.call("POST", "/review/api/post", {"repo": "o/a", "number": 1, "sha": SHA, "model": "sonnet"}, {"X-Requested-With": ""})[0], 400)
        self.assertEqual(len(writes), 1)

    def test_hook_rejects_bad_content_length_and_closes_when_body_skipped(self):
        def run_hook(headers, enabled=True):
            h = pr.Handler.__new__(pr.Handler)
            h.headers = headers
            h.rfile, h.connection = mock.Mock(), mock.Mock()
            h.close_connection = False
            replies = []
            h.reply = lambda code, payload: replies.append((code, payload))
            with mock.patch.object(pr.webhook, "enabled", lambda: enabled), \
                    mock.patch.object(pr.webhook, "receive", return_value=(413, {"error": "too large"})) as recv:
                h.hook()
            return h, replies[0], recv

        for bad in ("abc", "-5"):
            h, reply, recv = run_hook({"Content-Length": bad})
            self.assertEqual(reply, (400, {"error": "bad Content-Length"}))
            self.assertTrue(h.close_connection)
            h.rfile.read.assert_not_called()
            recv.assert_not_called()

        h, _, recv = run_hook({"Content-Length": str(pr.webhook.MAX_BODY + 1)}, enabled=True)
        self.assertTrue(h.close_connection)
        h.rfile.read.assert_not_called()
        recv.assert_called_once()

        h, _, recv = run_hook({"Content-Length": "12"}, enabled=False)
        self.assertTrue(h.close_connection)
        h.rfile.read.assert_not_called()
        recv.assert_called_once()


class Context(Base):
    def test_leak_guard(self):
        self.assertTrue(pr.leaks_secret("token github_pat_" + "A" * 30))
        self.assertTrue(pr.leaks_secret("x ghp_" + "b" * 25))
        with mock.patch.object(pr, "read_secret", lambda n: "topsecretvalue123" if n == "proxy-secret" else ""):
            self.assertTrue(pr.leaks_secret("see topsecretvalue123 here"))
        self.assertFalse(pr.leaks_secret("Fix first. Looks fine."))

    def test_strip_links_removes_symlinks_and_counts_bytes(self):
        import tempfile, os
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "a.txt").write_text("hello")
            try:
                os.symlink("/etc/passwd", Path(d) / "evil")
            except (OSError, NotImplementedError):
                self.skipTest("symlinks unavailable")
            self.assertEqual(pr.strip_links(d), 5)
            self.assertFalse((Path(d) / "evil").is_symlink() or (Path(d) / "evil").exists())

    def test_notes_roundtrip_and_prompt(self):
        with mock.patch.object(pr, "REPOS", ["o/a"]):
            pr.save_notes("global", "Prefer small fixes.")
            for scope in ("o/a", "x/y"):
                with self.assertRaises(ValueError):
                    pr.save_notes(scope, "no")
            with self.assertRaises(ValueError):
                pr.save_notes("global", "x" * (pr.NOTES_MAX + 1))
            system = pr.system_with_notes("BASE", "o/a")
        # One set of notes for every repository, configured or not.
        self.assertTrue(system.endswith("trusted:\nPrefer small fixes."))
        self.assertEqual(pr.system_with_notes("BASE", "o/none"), system)
        self.assertEqual(pr.all_notes(), {"global": "Prefer small fixes.", "scope": "all", "max": pr.NOTES_MAX})

    def test_notes_kept_per_repository_move_into_the_shared_notes(self):
        folder = pr.DATA / "notes"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "global.md").write_text("Prefer small fixes.\n", encoding="utf-8")
        (folder / "o__a.md").write_text("Loader takes a file path only.\n", encoding="utf-8")
        (folder / "p__b.md").write_text("  \n", encoding="utf-8")
        self.assertEqual(pr.load_notes(), "Prefer small fixes.\n\nFrom o/a:\nLoader takes a file path only.\n")
        self.assertEqual(sorted(p.name for p in folder.iterdir()), ["global.md", "o__a.md.migrated", "p__b.md.migrated"])
        # The old text is kept, and moving runs once.
        self.assertEqual((folder / "o__a.md.migrated").read_text(encoding="utf-8"), "Loader takes a file path only.\n")
        self.assertEqual(pr.load_notes().count("Loader"), 1)
        self.assertIn("From o/a:\nLoader takes a file path only.", pr.system_with_notes("BASE", "p/b"))

    def test_ci_summary(self):
        def gh(path, accept=None):
            if "check-suites" in path:
                return json.dumps({"total_count": 0}).encode()
            if "check-runs" in path:
                return json.dumps({"check_runs": [{"name": "build", "status": "completed", "conclusion": "success"}, {"name": "tests", "status": "in_progress", "conclusion": None}]}).encode()
            raise urllib.error.URLError("denied")
        with mock.patch.object(pr, "gh", gh):
            self.assertEqual(pr.ci_summary("o/a", SHA), "tests: in_progress\nbuild: success\n(could not read statuses, workflow runs, so results from there are missing)")
        with mock.patch.object(pr, "gh", lambda *a, **k: (_ for _ in ()).throw(urllib.error.URLError("x"))):
            self.assertIn("could not read statuses, check runs, workflow runs", pr.ci_summary("o/a", SHA))

    def job(self, work, verify=True, fail_verify=False, found=ONE_FINDING):
        import tempfile
        calls = []

        def fake_gh(path, accept=None):
            if path == "/repos/o/a":
                return b'{"default_branch": "main"}'
            if "/contents/" in path:
                raise urllib.error.HTTPError(path, 404, "nf", {}, None)
            if accept and "diff" in accept:
                return b"diff --git a/f b/f"
            return json.dumps({"number": 1, "title": "T", "body": "B", "head": {"ref": "h"}, "base": {"ref": "main"}, "changed_files": 1, "additions": 1, "deletions": 0}).encode()

        def fake_claude(prompt, system, model, effort, cwd, **kw):
            calls.append((system[:20], effort, cwd))
            if "skeptical" in system:
                if fail_verify:
                    raise RuntimeError("boom")
                return "Fix first (checked)" + found
            return "Fix first (draft)" + found
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        pr.update_settings({"verify": verify})
        with mock.patch.object(pr, "gh", fake_gh), mock.patch.object(pr, "ci_summary", lambda *a: "ci"), mock.patch.object(pr, "run_claude", fake_claude),                 mock.patch.object(pr, "checkout", lambda *a: tmp if work else None):
            pr.run_job("o/a", 1, SHA, "sonnet", "high")
        return pr.load_review("o/a", 1, SHA, "sonnet"), calls, tmp

    def test_job_verifies_with_checkout(self):
        review, calls, tmp = self.job(True)
        self.assertTrue(review["text"].startswith("Fix first (checked)"))
        self.assertEqual((review["draft"], review["verified"], review["repo_access"], review["findings_listed"]), ("Fix first (draft)", True, True, False))
        self.assertEqual([c[1] for c in calls], ["high", "high"])
        self.assertFalse(tmp.exists())

    def test_job_without_checkout_or_with_verify_off_is_single_pass(self):
        review, calls, _ = self.job(False)
        self.assertTrue(review["text"].startswith("Fix first (draft)"))
        self.assertEqual((review["verified"], review["repo_access"], review["findings_listed"], len(calls)), (False, False, False, 1))
        pr.review_file("o/a", 1, SHA, "sonnet").unlink()
        review, calls, _ = self.job(True, verify=False)
        self.assertEqual((review["verified"], len(calls)), (False, 1))

    def test_a_draft_without_new_findings_skips_the_second_check(self):
        review, calls, _ = self.job(True, found=NO_FINDINGS)
        self.assertTrue(review["text"].startswith("Fix first (draft)"))
        self.assertIn("could not be matched to the findings list", review["text"])
        self.assertEqual((review["verified"], review["findings_listed"], len(calls)), (False, False, 1))

    def test_previous_finding_decisions_still_receive_a_second_check(self):
        found = '\n```pr-review-findings\n{"previous": [{"id": "F1", "status": "resolved", "note": "fixed"}], "new": []}\n```\n'
        review, calls, _ = self.job(True, found=found)
        self.assertTrue(review["verified"])
        self.assertEqual([c[1] for c in calls], ["high", "high"])

    def test_failed_verifier_keeps_draft(self):
        review, _, _ = self.job(True, fail_verify=True)
        self.assertTrue(review["text"].startswith("Fix first (draft)"))
        self.assertEqual((review["verified"], review["findings_listed"]), (False, False))

    def test_run_claude_tool_flags(self):
        seen = []

        def fake_run(cmd, **kw):
            seen.append((cmd, kw["cwd"]))
            return mock.Mock(returncode=0, stdout='{"type": "result", "result": "ok"}', stderr="")
        with mock.patch.object(pr, "cli_run", fake_run), mock.patch.object(pr, "secret_values", lambda: []):
            pr.run_claude("p", "s", "sonnet", "low", Path("/w"))
            pr.run_claude("p", "s", "sonnet", "low", None)
        with_tools, without = seen[0][0], seen[1][0]
        self.assertEqual(with_tools[with_tools.index("--tools") + 1], "Read,Grep,Glob")
        self.assertEqual(without[without.index("--tools") + 1], "")
        self.assertNotIn("Bash", " ".join(with_tools))
        for cmd in (with_tools, without):  # the checkout's own settings, hooks, MCP servers and CLAUDE.md must never load
            self.assertIn("--strict-mcp-config", cmd)
            self.assertEqual(cmd[cmd.index("--setting-sources") + 1], "user")
        self.assertIn("Read(//run/secrets/**)", with_tools[with_tools.index("--settings") + 1])
        self.assertEqual(seen[1][1], "/tmp")

    def test_cli_failure_scrubs_before_truncation(self):
        secret = "private-value-123456"
        out = mock.Mock(returncode=1, stdout="", stderr="x" * 390 + secret + " ghp_" + "a" * 30)
        with mock.patch.object(pr, "secret_values", return_value=[secret]), mock.patch.object(pr, "cli_run", return_value=out):
            with self.assertRaises(RuntimeError) as caught:
                pr.run_claude("p", "s", "sonnet", "low", None)
        self.assertNotIn(secret, str(caught.exception))
        self.assertNotIn("ghp_", str(caught.exception))
        self.assertNotIn(secret[-10:], str(caught.exception))

    def test_secret_in_output_discards_review(self):
        out = mock.Mock(returncode=0, stdout=json.dumps({"type": "result", "result": "token github_pat_" + "Z" * 30}), stderr="")
        with mock.patch.object(pr, "cli_run", lambda *a, **k: out):
            with self.assertRaises(RuntimeError):
                pr.run_claude("p", "s", "sonnet", "low", None)


class OpenCode(unittest.TestCase):
    MODELS = {"oc_kimi_k3": "kimi-k3", "oc_glm_5_3": "glm-5.3"}

    def test_model_list_is_parsed_into_safe_keys(self):
        found = pr.opencode_models(" opencode-go/kimi-k3, glm-5.3,,kimi-k3, bad model, ../x ")
        self.assertEqual(found, self.MODELS)
        self.assertEqual(pr.opencode_models(""), {})
        for key in found:
            self.assertRegex(key, r"^\w+$")

    def test_ids_that_collapse_to_one_key_keep_separate_identities(self):
        both = pr.opencode_models("model-a,model.a")
        self.assertEqual(sorted(both.values()), ["model-a", "model.a"])
        self.assertEqual(both["oc_model_a"], "model-a")
        self.assertEqual(pr.opencode_models("model.a,model-a")["oc_model_a"], "model.a")
        moved = pr.opencode_models("model.a", {"oc_model_a": "model-a"})
        self.assertEqual(list(moved.values()), ["model.a"])
        self.assertNotIn("oc_model_a", moved)
        self.assertEqual(pr.opencode_models("model-a", {"oc_model_a": "model-a"}), {"oc_model_a": "model-a"})

    def test_a_hash_suffix_collision_never_reuses_an_earlier_model_key(self):
        known = {"oc_model_a": "model-a", "oc_model_a_12345678": "model_a"}
        with mock.patch.object(pr.hashlib, "sha1", return_value=mock.Mock(hexdigest=lambda: "12345678" * 5)):
            self.assertEqual(pr.opencode_models("model.a", known), {})

    def test_reviewer_identities_survive_restarts_with_a_changed_list(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "reviewers.json"
            first = pr.resolve_reviewers("kimi-k3,glm-5.3", path)
            self.assertEqual(first[1], {"oc_kimi_k3": "D", "oc_glm_5_3": "E"})
            second = pr.resolve_reviewers("glm-5.3,deepseek-v4", path)
            self.assertEqual(second[1], {"oc_kimi_k3": "D", "oc_glm_5_3": "E", "oc_deepseek_v4": "F"})
            self.assertEqual(list(second[0]), ["oc_glm_5_3", "oc_deepseek_v4"])
            self.assertEqual(second[2]["oc_kimi_k3"], "kimi-k3", "a removed model keeps its id")
            pr.resolve_reviewers("model-a", path)
            third = pr.resolve_reviewers("model.a", path)
            self.assertEqual(len(third[0]), 1)
            self.assertNotIn("oc_model_a", third[0])
            self.assertEqual(third[2]["oc_model_a"], "model-a")
            self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["letters"], third[1])

    def test_a_damaged_identity_file_is_never_replaced_and_hands_out_no_identity(self):
        damaged_values = ("{not json", "[]", '"text"', '{}',
                          '{"models":null,"letters":{"oc_old":"D"}}',
                          '{"models":{"oc_old":"old-id"},"letters":null}',
                          '{"models":{"oc_old":17},"letters":{"oc_old":"D"}}',
                          '{"models":{"oc_old":"old-id"},"letters":{"oc_old":17}}',
                          '{"models":{"oc_old":"old-id"},"letters":{}}',
                          '{"models":{"oc_a":"a","oc_b":"b"},"letters":{"oc_a":"D","oc_b":"D"}}',
                          '{"models":{"oc_old":"old-id"},"letters":{"oc_old":"A"}}',
                          '{"models":{"oc__":"old-id"},"letters":{"oc__":"D"}}',
                          '{"models":{"oc_old":"bad model"},"letters":{"oc_old":"D"}}',
                          '{"models":{"oc_old":"old-id","oc_old":"other"},"letters":{"oc_old":"D"}}')
        for damaged in damaged_values:
            with tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / "reviewers.json"
                path.write_text(damaged, encoding="utf-8")
                self.assertEqual(pr.resolve_reviewers("kimi-k3,model.a", path), ({}, {}, {}))
                self.assertEqual(path.read_text(encoding="utf-8"), damaged)

    def test_a_repaired_identity_file_gives_the_saved_identities_back(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "reviewers.json"
            pr.resolve_reviewers("glm-5.3,kimi-k3", path)
            saved = path.read_text(encoding="utf-8")
            path.write_text("{not json", encoding="utf-8")
            self.assertEqual(pr.resolve_reviewers("kimi-k3", path)[1], {})
            path.write_text(saved, encoding="utf-8")
            self.assertEqual(pr.resolve_reviewers("kimi-k3", path)[1], {"oc_glm_5_3": "D", "oc_kimi_k3": "E"})

    def test_exhausted_historical_letters_keep_models_without_a_letter(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "reviewers.json"
            models = {f"oc_m{i}": f"m{i}" for i in range(len(pr.REVIEWER_LETTERS) + 1)}
            letters = {f"oc_m{i}": letter for i, letter in enumerate(pr.REVIEWER_LETTERS)}
            path.write_text(json.dumps({"models": models, "letters": letters}), encoding="utf-8")
            active, saved_letters, saved_models = pr.resolve_reviewers(f"m{len(letters)}", path)
            self.assertEqual(active, {f"oc_m{len(letters)}": f"m{len(letters)}"})
            self.assertEqual((saved_letters, saved_models), (letters, models))

    def test_missing_data_directory_is_created_before_enabling_reviewers(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "new" / "reviewers.json"
            models, letters, _ = pr.resolve_reviewers("kimi-k3", path)
            self.assertEqual((models, letters), ({"oc_kimi_k3": "kimi-k3"}, {"oc_kimi_k3": "D"}))
            self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["models"], models)

    def test_a_failed_identity_write_disables_reviewers_until_it_succeeds(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "reviewers.json"
            with mock.patch.object(Path, "write_text", side_effect=OSError("disk full")):
                models, letters, ids = pr.resolve_reviewers("model-a", path)
            self.assertEqual((models, letters, ids), ({}, {}, {}))
            self.assertFalse(path.exists())
            changed, _, _ = pr.resolve_reviewers("model.a", path)
            self.assertEqual(changed, {"oc_model_a": "model.a"})
            later, _, _ = pr.resolve_reviewers("model-a", path)
            self.assertNotIn("oc_model_a", later)

    def test_a_failed_replacement_preserves_the_existing_identity_file(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "reviewers.json"
            pr.resolve_reviewers("model-a", path)
            before = path.read_text(encoding="utf-8")
            with mock.patch.object(Path, "replace", side_effect=OSError("denied")):
                models, _, ids = pr.resolve_reviewers("model-a,model.b", path)
            self.assertEqual(models, {})
            self.assertEqual(ids, json.loads(before)["models"])
            self.assertEqual(path.read_text(encoding="utf-8"), before)
            self.assertFalse(path.with_name(path.name + ".tmp").exists())

    def test_a_removed_model_is_labelled_with_its_own_id(self):
        with mock.patch.object(pr, "KNOWN_MODEL_IDS", {"oc_old": "old-model"}):
            self.assertEqual(pr.reviewer.label("oc_old"), "old-model")

    def run_with(self, model, key="oc_sk_test_key_123456"):
        seen = []

        def fake_run(cmd, **kw):
            seen.append((cmd, kw["env"]))
            return mock.Mock(returncode=0, stdout='{"type": "result", "result": "ok"}', stderr="")
        with mock.patch.object(pr, "OPENCODE_MODELS", self.MODELS), mock.patch.object(pr, "opencode_key", lambda: key), \
                mock.patch.object(pr, "read_secret", lambda n: "claude-token" if n == "claude-oauth-token" else ""), \
                mock.patch.object(pr, "cli_run", fake_run), mock.patch.object(pr, "secret_values", lambda: []):
            pr.run_claude("p", "s", model, "low", Path("/w"))
        return seen[0]

    def test_opencode_model_goes_to_opencode_with_its_key(self):
        cmd, env = self.run_with("oc_glm_5_3")
        self.assertEqual(cmd[cmd.index("--model") + 1], "glm-5.3")
        self.assertEqual(env["ANTHROPIC_BASE_URL"], pr.OPENCODE_BASE_URL + "/anthropic")
        self.assertEqual(env["ANTHROPIC_AUTH_TOKEN"], "oc_sk_test_key_123456")
        self.assertEqual(env["ANTHROPIC_DEFAULT_HAIKU_MODEL"], "glm-5.3")
        self.assertRegex(env["ANTHROPIC_CUSTOM_HEADERS"], r"^x-opencode-session: ses_[0-9a-f]{32}$")
        self.assertNotIn("CLAUDE_CODE_OAUTH_TOKEN", env)
        self.assertEqual(cmd[cmd.index("--tools") + 1], "Read,Grep,Glob")

    def test_claude_model_keeps_claude_login_and_no_opencode_settings(self):
        cmd, env = self.run_with("sonnet")
        self.assertEqual(cmd[cmd.index("--model") + 1], "sonnet")
        self.assertEqual(env["CLAUDE_CODE_OAUTH_TOKEN"], "claude-token")
        self.assertFalse(any(k.startswith("ANTHROPIC_") for k in env))

    def test_missing_key_fails_the_run(self):
        with self.assertRaises(RuntimeError):
            self.run_with("oc_kimi_k3", key="")

    def test_key_is_treated_as_a_secret(self):
        with mock.patch.object(pr, "read_secret", lambda n: "oc-key-value-123456" if n == "opencode-api-key" else ""):
            self.assertTrue(pr.leaks_secret("see oc-key-value-123456"))
        self.assertTrue(pr.leaks_secret("oc_sk_1a2b3c4d5e6f_xyz"))

    def test_configured_and_require_configured_per_provider(self):
        with mock.patch.object(pr, "OPENCODE_MODELS", self.MODELS), mock.patch.object(pr, "opencode_key", lambda: "k"), \
                mock.patch.object(pr, "meta_key", lambda: ""), \
                mock.patch.object(pr, "read_secret", lambda n: "gh" if n == "github-token" else ""), \
                mock.patch.dict(os.environ, {"HOME": "/nonexistent"}):
            self.assertEqual(pr.configured(), {"github": True, "claude": False, "meta": False, "opencode": True})
            pr.require_configured("oc_kimi_k3")
            with self.assertRaises(pr.Missing):
                pr.require_configured("sonnet")
            with self.assertRaises(pr.Missing):
                pr.require_configured("ember_1_1")
        with mock.patch.object(pr, "OPENCODE_MODELS", {}), mock.patch.object(pr, "opencode_key", lambda: "k"):
            self.assertFalse(pr.configured()["opencode"])

    def test_names_for_the_dashboard(self):
        with mock.patch.object(pr, "OPENCODE_MODELS", self.MODELS):
            self.assertEqual(pr.model_names(), {"ember_1_1": "Ember 1.1 (Meta)", "oc_kimi_k3": "kimi-k3 (OpenCode)", "oc_glm_5_3": "glm-5.3 (OpenCode)"})

    def test_meta_ember_env_secret_slot_and_usage(self):
        with mock.patch.object(pr, "meta_key", lambda: "meta-direct-key-123456"), \
                mock.patch.object(pr, "read_secret", lambda n: "gh" if n == "github-token" else ""), \
                mock.patch.dict(os.environ, {"HOME": "/nonexistent"}):
            env = pr.claude_env("ember_1_1")
            self.assertEqual(env["ANTHROPIC_BASE_URL"], pr.META_BASE_URL)
            self.assertEqual(env["ANTHROPIC_AUTH_TOKEN"], "meta-direct-key-123456")
            self.assertEqual(env["ANTHROPIC_DEFAULT_SONNET_MODEL"], "muse-ember-1.1")
            self.assertTrue(pr.configured()["meta"])
            pr.require_configured("ember_1_1")
            self.assertTrue(pr.leaks_secret("leaked meta-direct-key-123456 here"))
        self.assertFalse(pr.uses_claude_slot(("o/a", 1, "a" * 40, "ember_1_1", "medium")))
        pr.usage_begin()
        pr.usage_add("ember_1_1", {"input_tokens": 120, "output_tokens": 30})
        acc = pr.usage_end()
        self.assertEqual((acc["meta"]["calls"], acc["meta"]["total"], acc["claude"]["total"], acc["opencode"]["total"]), (1, 150, 0, 0))
        with mock.patch.object(pr, "meta_key", lambda: ""):
            with self.assertRaises(RuntimeError):
                pr.claude_env("ember_1_1")


SUGG = [{"path": "src/a.py", "start_line": 11, "end_line": 12, "replacement": "    y = 4", "note": "Off by one.", "finding": 1, "anchored": True,
         "original": "    y = 3\n    z = y + 1"},
        {"path": "src/b.py", "start_line": 3, "end_line": 3, "replacement": "ok()", "note": "Outside the diff.", "finding": 2, "anchored": False, "original": None}]


class Suggestions(Base):
    def post(self, **kw):
        writes = []
        gh, gh_write = posting_gh(writes=writes, **kw)
        with mock.patch.object(pr, "gh", gh), mock.patch.object(pr, "gh_write", gh_write):
            return pr.post_review("o/a", 1, SHA, "sonnet"), writes

    def test_anchored_go_inline_and_the_rest_into_the_comment(self):
        put("sonnet", 100, text="Fix first", suggestions=SUGG)
        _, writes = self.post()
        (m1, p1, review), (m2, p2, comment) = writes
        self.assertEqual((m1, p1, review["event"], review["commit_id"]), ("POST", "/repos/o/a/pulls/1/reviews", "COMMENT", SHA))
        self.assertEqual(len(review["comments"]), 1)
        c = review["comments"][0]
        self.assertEqual((c["path"], c["start_line"], c["line"], c["side"]), ("src/a.py", 11, 12, "RIGHT"))
        self.assertIn("```suggestion\n    y = 4\n```", c["body"])
        self.assertIn(pr.suggestion_marker("review", "sonnet", SHA), c["body"])
        self.assertNotIn("sonnet", (review["body"] + c["body"]).lower().replace(pr.suggestion_marker("review", "sonnet", SHA).lower(), ""))
        self.assertEqual((m2, p2), ("POST", "/repos/o/a/issues/1/comments"))
        self.assertIn("_1 suggested change posted on the changed lines._", comment["body"])
        self.assertIn("```diff\n+ok()\n```", comment["body"])
        self.assertNotIn("y = 4", comment["body"])

    def test_setting_off_puts_everything_in_the_comment(self):
        pr.update_settings({"inline_suggestions": False})
        put("sonnet", 100, text="Fix first", suggestions=SUGG)
        _, writes = self.post()
        self.assertEqual([w[1] for w in writes], ["/repos/o/a/issues/1/comments"])
        self.assertIn("```diff\n-    y = 3\n-    z = y + 1\n+    y = 4\n```", writes[0][2]["body"])

    def test_failed_inline_review_falls_back_to_the_comment(self):
        put("sonnet", 100, text="Fix first", suggestions=SUGG)
        url, writes = self.post(fail_review=True)
        self.assertEqual((url, [w[1] for w in writes]), ("http://c/1", ["/repos/o/a/issues/1/comments"]))
        self.assertIn("+    y = 4", writes[0][2]["body"])
        self.assertNotIn("posted on the changed lines", writes[0][2]["body"])

    def test_rerun_on_same_commit_replaces_only_own_marked_comments(self):
        marker = pr.suggestion_marker("review", "sonnet", SHA)
        old = [{"id": 1, "body": "x\n" + marker}, {"id": 2, "body": "x\n" + marker, "login": "eve"}, {"id": 3, "body": "other"}]
        put("sonnet", 100, text="Fix first", suggestions=SUGG)
        _, writes = self.post(review_comments=old)
        self.assertEqual([(w[0], w[1]) for w in writes][:2], [("POST", "/repos/o/a/pulls/1/reviews"), ("DELETE", "/repos/o/a/pulls/comments/1")])
        self.assertEqual([w[0] for w in writes].count("DELETE"), 1)

    def test_job_stores_anchored_suggestions_and_strips_the_block(self):
        diff = "diff --git a/src/a.py b/src/a.py\n--- a/src/a.py\n+++ b/src/a.py\n@@ -1,1 +1,2 @@\n x = 1\n+y = 2\n"
        block = "```pr-review-suggestions\n" + json.dumps([{"finding": 1, "path": "src/a.py", "start_line": 2, "end_line": 2, "replacement": "y = 3", "note": "n"}]) + "\n```"

        def fake_gh(path, accept=None):
            if path == "/repos/o/a":
                return b'{"default_branch": "main"}'
            if "/contents/" in path:
                raise urllib.error.HTTPError(path, 404, "nf", {}, None)
            if accept and "diff" in accept:
                return diff.encode()
            return json.dumps({"number": 1, "title": "T", "body": "B", "head": {"ref": "h"}, "base": {"ref": "main"}, "changed_files": 1, "additions": 1, "deletions": 0}).encode()
        pr.update_settings({"verify": False})
        with mock.patch.object(pr, "gh", fake_gh), mock.patch.object(pr, "ci_summary", lambda *a: "ci"), mock.patch.object(pr, "checkout", lambda *a: None), \
                mock.patch.object(pr, "run_claude", lambda *a, **k: "Fix first\n\n1. y is wrong\n\n" + block):
            pr.run_job("o/a", 1, SHA, "sonnet", "high")
        review = pr.load_review("o/a", 1, SHA, "sonnet")
        self.assertTrue(review["text"].startswith("Fix first\n\n1. y is wrong"))
        self.assertFalse(review["findings_listed"])
        self.assertEqual([(s["path"], s["anchored"], s["original"], s["replacement"]) for s in review["suggestions"]], [("src/a.py", True, "y = 2", "y = 3")])

    def test_prompts_ask_for_the_block(self):
        from prompts import SYSTEM, VERIFY_SYSTEM
        import commands
        self.assertIn("pr-review-suggestions", SYSTEM)
        self.assertIn("pr-review-suggestions", VERIFY_SYSTEM)
        self.assertIn("pr-review-suggestions", commands.TASKS["improve"])


class FeedbackHttp(Http):
    def test_feedback_notes_and_gates(self):
        body = {"repo": "o/a", "number": 1, "sha": SHA, "model": "sonnet", "rating": "wrong", "note": "Loader takes a file path only.", "teach": True}
        self.assertEqual(self.call("POST", "/review/api/feedback", body)[0], 200)
        cases = self.call("GET", "/review/api/feedback")[1]["cases"]
        self.assertEqual((cases[0]["user"], cases[0]["rating"]), ("nomad", "wrong"))
        lessons = self.call("GET", "/review/api/learning")[1]["lessons"]
        self.assertEqual((lessons[0]["text"], lessons[0]["source"], lessons[0]["status"], lessons[0]["created_by"]),
                         ("Loader takes a file path only.", "teach", "active", "nomad"))
        for bad in (dict(body, rating="meh"), dict(body, repo="x/y"), dict(body, note="x" * 3000), dict(body, sha="../x"), dict(body, note=5)):
            self.assertEqual(self.call("POST", "/review/api/feedback", bad)[0], 400)
        self.assertEqual(self.call("POST", "/review/api/feedback", body, {"X-Requested-With": ""})[0], 400)

    def test_notes_post_and_client_cannot_spoof_user(self):
        self.assertEqual(self.call("POST", "/review/api/notes", {"repo": "global", "text": "hi", "_expected": "", "_user": "evil"})[0], 200)
        self.call("POST", "/review/api/feedback", {"repo": "o/a", "number": 1, "sha": SHA, "model": "sonnet", "rating": "good", "note": "", "_user": "evil"})
        self.assertEqual(self.call("GET", "/review/api/feedback")[1]["cases"][-1]["user"], "nomad")
        self.assertEqual(self.call("POST", "/review/api/notes", {"repo": "x/y", "text": "no", "_expected": "hi"})[0], 400)
        self.assertEqual(self.call("POST", "/review/api/notes", {"text": "for every repository", "_expected": "hi"})[0], 200)
        self.assertEqual(self.call("GET", "/review/api/notes")[1]["global"], "for every repository")

    def test_two_owners_cannot_overwrite_notes_from_the_same_baseline(self):
        with mock.patch.object(pr, "ALLOWED_USERS", {"*"}), mock.patch.object(pr, "SETTINGS_OWNERS", {"alice", "bob"}):
            alice = {"X-Auth-Request-Preferred-Username": "alice"}
            bob = {"X-Auth-Request-Preferred-Username": "bob"}
            baseline = self.call("GET", "/review/api/notes", headers=alice)[1]["global"]
            self.assertEqual(self.call("GET", "/review/api/notes", headers=bob)[1]["global"], baseline)
            self.assertEqual(self.call("POST", "/review/api/notes", {"text": "Alice", "_expected": baseline}, alice)[0], 200)
            code, body = self.call("POST", "/review/api/notes", {"text": "Bob draft", "_expected": baseline}, bob)
            self.assertEqual(code, 409)
            self.assertIn("draft was not saved", body["error"])
            self.assertEqual(pr.load_notes(), "Alice")
            self.assertEqual(self.call("POST", "/review/api/notes", {"text": "legacy"}, bob)[0], 409)
            self.assertEqual(pr.load_notes(), "Alice")
            self.assertEqual(self.call("POST", "/review/api/notes", {"text": "Combined", "_expected": "Alice"}, bob)[0], 200)


class CodeGraphContext(unittest.TestCase):
    def test_cleanup_only_removes_old_owned_staging_files(self):
        import codegraph_store
        with tempfile.TemporaryDirectory() as folder:
            old = Path(folder, "graph-staging-abcdefgh.db")
            current = Path(folder, "graph-staging-ijklmnop.db")
            kept = Path(folder, "someone-elses.db")
            for p in (old, current, kept): p.write_text("data")
            os.utime(old, (1, 1))
            os.utime(kept, (1, 1))
            codegraph_store.cleanup_staging(Path(folder), time.time())
            self.assertFalse(old.exists())
            self.assertTrue(current.exists())
            self.assertTrue(kept.exists())

    def test_complete_graph_is_saved_per_repository_and_never_replaced_by_older_run(self):
        import codegraph_store
        import sqlite3
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            work = root / "checkout"
            (work / ".codegraph").mkdir(parents=True)
            with sqlite3.connect(work / ".codegraph" / "codegraph.db") as db:
                db.executescript("CREATE TABLE nodes (id TEXT, name TEXT, file_path TEXT, kind TEXT, start_line INTEGER); CREATE TABLE files (path TEXT); CREATE TABLE edges (source TEXT, target TEXT, kind TEXT); INSERT INTO nodes VALUES ('a','A','src/a.py','function',3),('b','B','other/b.py','enum',4); INSERT INTO files VALUES ('src/a.py'),('other/b.py'),('empty.py'); INSERT INTO edges VALUES ('a','b','calls');")
                db.executemany("INSERT INTO nodes VALUES (?,?,?,?,?)", [(f"extra{i}", f"Match{i}", "src/a.py", "enum", i) for i in range(35)])
            db.close()
            with mock.patch.object(pr, "DATA", root), mock.patch.object(pr, "REPOS", ["o/a"]), mock.patch.object(pr, "tree_bytes", return_value=0):
                self.assertTrue(codegraph_store.publish(pr, "o/a", 8, "a" * 40, 200, work))
                self.assertFalse(codegraph_store.publish(pr, "o/a", 7, "b" * 40, 100, work))
                status, graph = codegraph_store.get_route("repo=o%2Fa")
                self.assertEqual(status, 200)
                self.assertEqual((graph["number"], graph["sha"]), (8, "a" * 40))
                self.assertEqual({n["name"] for n in graph["nodes"]}, {"src", "other", "empty.py"})
                self.assertEqual(graph["links"][0]["count"], 1)
                status, scoped = codegraph_store.get_route("repo=o%2Fa&scope=src")
                self.assertEqual(status, 200)
                self.assertEqual({n["id"] for n in scoped["nodes"]}, {"file:src/a.py", "outside:other/b.py"})
                self.assertEqual(codegraph_store.get_route("repo=o%2Fa&search=B")[1]["results"][0]["kind"], "enum")
                self.assertTrue(codegraph_store.get_route("repo=o%2Fa&search=Match")[1]["hasMore"])
                self.assertEqual(len(codegraph_store.get_route("repo=o%2Fa&search=Match&offset=30")[1]["results"]), 5)
                status, focused = codegraph_store.get_route("repo=o%2Fa&symbol=a")
                self.assertEqual(status, 200)
                self.assertEqual({n["id"] for n in focused["nodes"]}, {"symbol:a", "symbol:b"})
                self.assertEqual(focused["links"][0]["target"], "symbol:b")
                # Every symbol box says what kind of symbol it is, which is what colors it.
                for centre in ("a", "b"):
                    nodes = codegraph_store.get_route("repo=o%2Fa&symbol=" + centre)[1]["nodes"]
                    self.assertEqual({n["id"]: n["type"] for n in nodes}, {"symbol:a": "function", "symbol:b": "enum"}, centre)
                inside = codegraph_store.get_route("repo=o%2Fa&file=src%2Fa.py")[1]["nodes"]
                self.assertEqual({(n["kind"], n.get("type")) for n in inside}, {("symbol", "function"), ("symbol", "enum"), ("outside", None)})
                self.assertEqual(codegraph_store.get_route("repo=other%2Frepo")[0], 400)

    def test_oversized_graph_area_returns_an_explicit_error(self):
        import codegraph_store
        import sqlite3
        with sqlite3.connect(":memory:") as db:
            db.executescript("CREATE TABLE nodes (id TEXT, name TEXT, file_path TEXT, kind TEXT); CREATE TABLE files (path TEXT); CREATE TABLE edges (source TEXT, target TEXT, kind TEXT);")
            db.executemany("INSERT INTO nodes VALUES (?,?,?,?)", [(str(i), str(i), f"{i}.py", "function") for i in range(1001)])
            with self.assertRaisesRegex(RuntimeError, "too large"):
                codegraph_store.overview(db, "", "")

    def test_indexer_is_stopped_when_checkout_quota_is_exceeded(self):
        import codegraph_context
        proc = mock.Mock(returncode=None)
        proc.poll.return_value = None
        with tempfile.TemporaryDirectory() as work, mock.patch.object(codegraph_context.subprocess, "Popen", return_value=proc), \
                mock.patch.object(codegraph_context.progress, "kill_tree") as kill, \
                mock.patch.object(pr, "checkout_root", return_value=Path(work)), \
                mock.patch.object(pr, "tree_bytes", return_value=pr.MAX_CHECKOUT_DISK + 1):
            with self.assertRaises(RuntimeError):
                codegraph_context.run(pr, ["codegraph"], work, {}, 90)
            kill.assert_called_once_with(proc)

    def test_context_uses_the_review_checkout_with_telemetry_disabled(self):
        import codegraph_context
        with tempfile.TemporaryDirectory() as work, mock.patch.dict(os.environ, {"OPENCODE_API_KEY": "secret"}), \
                mock.patch.object(codegraph_context.shutil, "which", return_value="/bin/codegraph"), \
                mock.patch.object(codegraph_context, "run", side_effect=["", "related code"]) as run:
            result = codegraph_context.context(pr, work, ["src/changed.py"])
        self.assertIn("related code", result[0])
        self.assertTrue(result[1])
        self.assertEqual(run.call_count, 2)
        for call in run.call_args_list:
            self.assertEqual(call.args[2], work)
            self.assertEqual(call.args[3]["DO_NOT_TRACK"], "1")
            self.assertEqual(call.args[3]["CODEGRAPH_TELEMETRY"], "0")
            self.assertNotIn("OPENCODE_API_KEY", call.args[3])
        self.assertIn("src/changed.py", run.call_args_list[1].args[1][-1])

    def test_missing_tool_existing_graph_and_timeout_leave_review_unchanged(self):
        import codegraph_context
        with tempfile.TemporaryDirectory() as work:
            with mock.patch.object(codegraph_context.shutil, "which", return_value=None):
                self.assertEqual(codegraph_context.context(pr, work, ["x"]), ("", False))
            with mock.patch.object(codegraph_context.shutil, "which", return_value="codegraph"), \
                    mock.patch.object(codegraph_context, "run", side_effect=RuntimeError("limit")):
                self.assertEqual(codegraph_context.context(pr, work, ["x"]), ("", False))
            Path(work, ".codegraph").mkdir()
            with mock.patch.object(codegraph_context.shutil, "which", return_value="codegraph"), \
                    mock.patch.object(codegraph_context, "run") as run:
                self.assertEqual(codegraph_context.context(pr, work, ["x"]), ("", False))
                run.assert_not_called()

    def test_explore_failure_keeps_the_successfully_built_graph(self):
        import codegraph_context
        with tempfile.TemporaryDirectory() as work, mock.patch.object(codegraph_context.shutil, "which", return_value="codegraph"), \
                mock.patch.object(codegraph_context, "run", side_effect=["", RuntimeError("explore failed")]):
            self.assertEqual(codegraph_context.context(pr, work, ["x"]), ("", True))


if __name__ == "__main__":
    unittest.main()
