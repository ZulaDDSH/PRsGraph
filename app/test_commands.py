import json
import re
import unittest
from unittest import mock

from test_pr_review import Base  # sets REPOS before pr_review is imported
import blocking
import commands
import pr_review as pr


SHA = "a" * 40
PULL = {"repo": "o/a", "number": 5, "title": "t", "author": "u", "draft": False, "url": "http://x", "sha": SHA, "branch": "b", "base": "main",
        "updated": "2999-01-01T00:00:00Z", "labels": []}


class Commands(Base):
    def setUp(self):
        super().setUp()
        commands.install(pr)
        commands.RUN.clear()
        self.addCleanup(commands.RUN.clear)
        for name, value in (("open_prs", lambda force=False: [PULL]), ("require_configured", lambda model=None: None),
                            ("configured", lambda: {"github": True, "claude": True})):
            patcher = mock.patch.object(pr, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_cmd(self, kind="improve", **kw):
        body = dict(repo="o/a", number=5, kind=kind, model="sonnet", **kw)
        code, out = commands.handle_run(body)
        job = pr.JOBS.get_nowait()
        return code, out, job

    def finish(self, job, text="Title: Add x\n\n### Summary\nDoes x."):
        meta = {"number": 5, "title": "t", "head": {"ref": "b"}, "base": {"ref": "main"}, "changed_files": 1, "additions": 1, "deletions": 0, "body": "old text"}
        gh = lambda path, accept=None: b"diff" if accept else json.dumps(meta).encode()
        with mock.patch.object(pr, "gh", gh), mock.patch.object(pr, "checkout", lambda r, n, s=None: None), mock.patch.object(pr, "ci_summary", lambda r, s: "ci"), \
                mock.patch.object(pr, "run_claude", mock.Mock(return_value=text)) as claude:
            pr.process_job(job)
        return claude

    def test_run_stores_result_and_queues_once(self):
        code, out, job = self.run_cmd("describe")
        self.assertEqual((code, out["queued"], job[0]), (202, True, "cmd"))
        self.assertEqual(commands.handle_run(dict(repo="o/a", number=5, kind="describe", model="sonnet"))[1]["queued"], False)
        self.finish(job)
        code, data = commands.get_command("repo=o/a&n=5&sha=" + SHA + "&kind=describe&model=sonnet")
        self.assertEqual((code, data["state"], data["text"].startswith("Title:")), (200, "done", True))

    def test_question_expected_head_rejects_changed_request_and_worker_head(self):
        with self.assertRaises(pr.Missing):
            self.run_cmd("ask", question="What changed?", expected_sha="b" * 40)
        self.assertFalse(commands.RUN)
        _, _, job = self.run_cmd("ask", question="What changed?", expected_sha=SHA)
        def moved(key, effort, question, on_move):
            on_move("b" * 40)
            self.fail("A pinned question followed another head")
        with mock.patch.object(commands, "generate", side_effect=moved):
            commands.job(job)
        _, result = commands.get_command("repo=o/a&n=5&sha=" + SHA + "&kind=ask&model=sonnet")
        self.assertEqual(result["state"], "skipped")
        self.assertFalse(commands.RUN)
        _, _, job = self.run_cmd("ask", question="What changed?", expected_sha=SHA)
        with mock.patch.object(commands, "generate", return_value=("answer", [], {}, False)), \
                mock.patch.object(pr, "gh", return_value=json.dumps({"state": "open", "head": {"sha": "b" * 40}}).encode()):
            commands.job(job)
        _, result = commands.get_command("repo=o/a&n=5&sha=" + SHA + "&kind=ask&model=sonnet")
        self.assertEqual(result["state"], "skipped")

    def test_closed_pr_commands_are_saved_as_skipped_before_and_after_model_work(self):
        for closes_during in (False, True):
            with self.subTest(closes_during=closes_during):
                _, _, job = self.run_cmd("describe")
                meta = {"number": 5, "state": "open" if closes_during else "closed", "title": "t", "head": {"ref": "b"}, "base": {"ref": "main"}, "changed_files": 1, "additions": 1, "deletions": 0}
                def gh(path, accept=None):
                    return b"diff" if accept else json.dumps(meta).encode()
                def run(*args, **kwargs):
                    meta["state"] = "closed"
                    return "answer"
                with mock.patch.object(pr, "gh", gh), mock.patch.object(pr, "checkout", return_value=None), mock.patch.object(pr, "ci_summary", return_value="ci"), \
                        mock.patch.object(pr, "run_claude", side_effect=run) as model:
                    pr.process_job(job)
                code, data = commands.get_command("repo=o/a&n=5&sha=" + SHA + "&kind=describe&model=sonnet")
                self.assertEqual((code, data["state"]), (200, "skipped"))
                self.assertIn("closed", data["error"])
                self.assertEqual(model.call_count, 1 if closes_during else 0)

    def test_a_replaced_skipped_command_remains_in_history(self):
        import history
        key = ("o/a", 5, SHA, "describe", "sonnet")
        commands.save(key, {"kind": "describe", "model": "sonnet", "state": "skipped", "error": "the pull request is closed", "finished": 123})
        _, _, job = self.run_cmd("describe")
        self.finish(job)
        items, _ = history.listing()
        old = next(i for i in items if i["type"] == "describe" and i["state"] == "skipped")
        self.assertTrue(old["replaced"])
        self.assertIn("closed", history.item_route("id=" + old["id"])[1]["error"])

    def test_ask_needs_a_question_and_it_reaches_the_prompt(self):
        for bad in (None, "  ", "x" * 1001):
            with self.assertRaises(ValueError):
                commands.handle_run(dict(repo="o/a", number=5, kind="ask", model="sonnet", question=bad))
        _, _, job = self.run_cmd("ask", question="why?")
        claude = self.finish(job, "Because.")
        self.assertIn("<question>\nwhy?\n</question>", claude.call_args[0][0])

    def test_command_on_a_large_pr_is_told_which_files_it_cannot_see(self):
        _, _, job = self.run_cmd("describe")
        diff = "".join(f"diff --git a/f{i}.py b/f{i}.py\n--- a/f{i}.py\n+++ b/f{i}.py\n" + "+x = 1\n" * (pr.MAX_DIFF // 28) for i in range(6))
        meta = {"number": 5, "title": "t", "head": {"ref": "b"}, "base": {"ref": "main"}, "changed_files": 6, "additions": 1, "deletions": 0, "body": ""}
        gh = lambda path, accept=None: diff.encode() if accept else json.dumps(meta).encode()
        with mock.patch.object(pr, "gh", gh), mock.patch.object(pr, "checkout", lambda r, n, s=None: None), mock.patch.object(pr, "ci_summary", lambda r, s: "ci"), \
                mock.patch.object(pr, "run_claude", mock.Mock(return_value="Title: x")) as claude:
            pr.process_job(job)
        prompt = claude.call_args[0][0]
        self.assertIn("part 1 of 2: the rest of the diff does not fit here", prompt)
        self.assertNotIn("reviewed separately", prompt)
        self.assertIn("`f5.py`", prompt)

    def test_large_command_records_partial_diff_and_checkout_availability(self):
        import tempfile
        from pathlib import Path
        diff = "".join(f"diff --git a/f{i}.py b/f{i}.py\n--- a/f{i}.py\n+++ b/f{i}.py\n" + "+x = 1\n" * (pr.MAX_DIFF // 28) for i in range(6))
        meta = {"number": 5, "title": "t", "head": {"ref": "b"}, "base": {"ref": "main"}, "changed_files": 6, "additions": 1, "deletions": 0}
        gh = lambda path, accept=None: diff.encode() if accept else json.dumps(meta).encode()
        for work in (False, True):
            with self.subTest(work=work), tempfile.TemporaryDirectory() as root:
                _, _, job = self.run_cmd("describe")
                checkout = Path(root) / "checkout"
                if work:
                    checkout.mkdir()
                with mock.patch.object(pr, "gh", gh), mock.patch.object(pr, "checkout", return_value=checkout if work else None), \
                        mock.patch.object(pr, "ci_summary", return_value="ci"), mock.patch.object(pr, "run_claude", return_value="Description"):
                    pr.process_job(job)
                data = commands.get_command("repo=o/a&n=5&sha=" + SHA + "&kind=describe&model=sonnet")[1]
                self.assertFalse(data["coverage"]["complete"])
                self.assertIn("only part", data["coverage"]["note"])
                self.assertEqual(data["repo_access"], work)

    def test_command_on_a_pr_that_moved_is_stored_under_the_new_head(self):
        _, _, job = self.run_cmd("improve")
        new = "b" * 40
        meta = {"number": 5, "title": "t", "head": {"ref": "b", "sha": new}, "base": {"ref": "main"}, "changed_files": 1, "additions": 1, "deletions": 0, "body": ""}
        seen = []
        gh = lambda path, accept=None: b"diff" if accept else json.dumps(meta).encode()
        with mock.patch.object(pr, "gh", gh), mock.patch.object(pr, "checkout", lambda r, n, s=None: seen.append(s)), \
                mock.patch.object(pr, "ci_summary", lambda r, s: seen.append(s) or "ci"), mock.patch.object(pr, "run_claude", mock.Mock(return_value="Fine.")):
            pr.process_job(job)
        self.assertEqual(seen, [new, new])
        self.assertEqual(commands.get_command("repo=o/a&n=5&sha=" + new + "&kind=improve&model=sonnet")[1]["state"], "done")
        self.assertEqual(commands.get_command("repo=o/a&n=5&sha=" + SHA + "&kind=improve&model=sonnet")[1]["sha"], new)
        self.assertEqual(commands.RUN, {})

    def test_failure_is_stored(self):
        _, _, job = self.run_cmd("improve")
        with mock.patch.object(pr, "gh", side_effect=RuntimeError("boom")):
            pr.process_job(job)
        self.assertEqual(commands.get_command("repo=o/a&n=5&sha=" + SHA + "&kind=improve&model=sonnet")[1]["state"], "failed")
        self.assertEqual(commands.RUN, {})

    def test_older_command_error_is_scrubbed_when_read(self):
        secret = "private-value-123456"
        key = ("o/a", 5, SHA, "improve", "sonnet")
        commands.save(key, {"state": "failed", "error": secret, "post_error": "ghp_" + "a" * 30})
        with mock.patch.object(pr, "secret_values", return_value=[secret]):
            data = commands.get_command("repo=o/a&n=5&sha=" + SHA + "&kind=improve&model=sonnet")[1]
        self.assertNotIn(secret, data["error"])
        self.assertNotIn("ghp_", data["post_error"])

    def test_command_error_is_scrubbed_before_storage(self):
        _, _, job = self.run_cmd("improve")
        secret = "private-value-123456"
        with mock.patch.object(pr, "secret_values", return_value=[secret]), mock.patch.object(pr, "gh", side_effect=RuntimeError(secret + " ghp_" + "a" * 30)):
            pr.process_job(job)
        error = commands.get_command("repo=o/a&n=5&sha=" + SHA + "&kind=improve&model=sonnet")[1]["error"]
        self.assertNotIn(secret, error)
        self.assertNotIn("ghp_", error)

    def test_bad_requests(self):
        for body in (dict(repo="x/y", number=5, kind="improve"), dict(repo="o/a", number=5, kind="rm"), dict(repo="o/a", number=True, kind="improve"),
                     dict(repo="o/a", number=5, kind="improve", model="gpt"), dict(repo="o/a", number=9, kind="improve")):
            with self.assertRaises(ValueError):
                commands.handle_run(body)
        self.assertEqual(commands.get_command("repo=o/a&n=x&kind=improve&model=sonnet")[0], 400)

    def post_with(self, kind, mode="comment", comments=(), body="old text"):
        _, _, job = self.run_cmd(kind, **({"question": "q"} if kind == "ask" else {}))
        self.finish(job, "Title: T\n\nSee https://evil.example/x and @bob")
        writes = []

        def gh(path, accept=None):
            if "/comments" in path:
                return json.dumps(list(comments)).encode()
            if path.endswith("/user"):
                return b'{"login":"Bot"}'
            return json.dumps({"state": "open", "body": body}).encode()

        def gh_write(method, path, payload, **kwargs):
            writes.append((method, path, payload))
            return b'{"html_url":"http://c/1"}'

        with mock.patch.object(pr, "gh", gh), mock.patch.object(pr, "gh_write", gh_write):
            out = commands.handle_post(dict(repo="o/a", number=5, sha=SHA, kind=kind, model="sonnet", mode=mode))
        return out, writes

    def test_improve_keeps_code_suggestions_out_of_the_text_and_posts_them_as_diff_blocks(self):
        _, _, job = self.run_cmd("improve")
        block = "```pr-review-suggestions\n" + json.dumps([{"finding": 1, "path": "a.py", "start_line": 3, "end_line": 3, "replacement": "ok()", "note": "n"}]) + "\n```"
        self.finish(job, "1. Use ok() [verified]\n\n" + block)
        data = commands.get_command("repo=o/a&n=5&sha=" + SHA + "&kind=improve&model=sonnet")[1]
        self.assertEqual((data["text"], data["suggestions"][0]["anchored"]), ("1. Use ok() [verified]", False))
        writes = []
        gh = lambda path, accept=None: b"[]" if "/comments" in path else (b'{"login":"Bot"}' if path.endswith("/user") else b'{"state": "open"}')
        with mock.patch.object(pr, "gh", gh), mock.patch.object(pr, "gh_write", lambda m, p, b, **kw: writes.append((m, p, b)) or b'{"html_url":"http://c/1"}'):
            commands.handle_post(dict(repo="o/a", number=5, sha=SHA, kind="improve", model="sonnet"))
        self.assertEqual([w[1] for w in writes], ["/repos/o/a/issues/5/comments"])
        self.assertIn("```diff\n+ok()\n```", writes[0][2]["body"])

    def test_improve_says_which_suggestions_it_could_not_use(self):
        _, _, job = self.run_cmd("improve")
        good = {"finding": 1, "path": "a.py", "start_line": 3, "end_line": 3, "replacement": "ok()", "note": "n"}
        block = "```pr-review-suggestions\n" + json.dumps([good, "nope"]) + "\n```\n```pr-review-suggestions\n{nope\n```"
        self.finish(job, "1. Use ok() [verified]\n\n" + block)
        data = commands.get_command("repo=o/a&n=5&sha=" + SHA + "&kind=improve&model=sonnet")[1]
        self.assertEqual(data["text"], "1. Use ok() [verified]\n\nNot used: 1 code suggestion block that could not be read.\n\n"
                                       "Not used: 1 code suggestion with a path, line range or replacement that cannot be used.")
        self.assertEqual(len(data["suggestions"]), 1)

    def test_improve_comment_updates_only_own_marked_comment(self):
        marker = "<!-- pr-review:improve:A -->"
        mine = {"id": 7, "user": {"login": "bot"}, "body": marker + "\nold"}
        theirs = {"id": 8, "user": {"login": "eve"}, "body": marker + "\nplanted"}
        _, writes = self.post_with("improve", comments=[theirs, mine])
        self.assertEqual((writes[0][0], writes[0][1]), ("PATCH", "/repos/o/a/issues/comments/7"))
        _, writes = self.post_with("improve", comments=[theirs])
        self.assertEqual(writes[0][0], "POST")
        text = writes[0][2]["body"]
        self.assertNotIn("evil.example", text)
        self.assertNotIn("@bob", text)
        self.assertNotIn("sonnet", text.lower())

    def test_find_comment_selects_latest_matching_comment_after_page_ten(self):
        marker = "<!-- pr-review:improve:A -->"
        items = [{"id": n, "user": {"login": "bot"}, "body": marker if n in (1, 1001) else "unrelated"} for n in range(1, 1002)]
        def gh(path, accept=None):
            page = int(path.rsplit("page=", 1)[1])
            return json.dumps(items[(page - 1) * 100:page * 100]).encode()
        with mock.patch.object(pr, "gh", gh), mock.patch.object(pr, "is_mine", return_value=True):
            self.assertEqual(commands.find_comment("o/a", 5, marker)["id"], 1001)

    def test_ask_always_posts_new_comment_quoting_question(self):
        _, writes = self.post_with("ask", comments=[{"id": 7, "user": {"login": "bot"}, "body": "<!-- pr-review:ask:A -->"}])
        self.assertEqual(writes[0][0], "POST")
        self.assertIn("> q", writes[0][2]["body"])

    def test_a_generated_description_closes_no_issue(self):
        refs = ("#5", "o/b#5", "GH-5", "https://github.com/o/b/issues/5", "[this](https://github.com/o/b/pull/5)", "**gh-5**")
        words = ("close", "Closes", "CLOSED", "fix", "fixes:", "Fixed :", "resolve", "resolves", "resolved")
        text = " and ".join(f"{word} {ref}" for word in words for ref in refs) + " plus fixes\nGH-6"
        merged = commands.description_body("closes GH-1 by its author", text)
        block = merged[merged.index(commands.BLOCK_START):]
        self.assertIsNone(re.search(r"(?i)\b(clos(e|es|ed)|fix(es|ed)?|resolv(e|es|ed))\b\s*:?\s*[\[*(]*(this\]\()?(([\w.-]+/[\w.-]+)?#\d|gh-\d|https://github)", block))
        self.assertIn("closes GH-1 by its author", merged)
        self.assertIn("fix the loop", commands.description_body("", "fix the loop"))

    def test_a_closing_keyword_before_any_link_is_broken(self):
        for link in ("[x [y]](https://github.com/o/r/issues/1)", "[x [y [z]]](https://github.com/o/r/issues/1)", r"[x\]](https://github.com/o/r/issues/1)",
                     "**[x [y]](https://github.com/o/r/pull/1)**", "[x][1]",
                     "~~[x [y]](https://github.com/o/r/issues/1)~~", "[a\nb [c]](https://github.com/o/r/issues/1)"):
            self.assertNotIn("Fixes", commands.description_body("", "Fixes " + link), link)
            self.assertNotIn("Fixes", commands.description_body("", "Fixes:\n" + link), link)
        plain = "this fixes the parser, `fix[0]` and a [guide](https://github.com/o/r)"
        self.assertIn(plain, commands.description_body("", plain))
        code = "```js\nPromise.resolve([1])\nresolved = [1]\n{\"fixed\": [2]}\n- fixes: [3]\nclose([a](b))\n```\nand `resolved = [1]`"
        self.assertIn(code, commands.description_body("", code))
        self.assertNotIn("Fixes", commands.description_body("", "Fixes ([x](https://github.com/o/r/issues/1))"))

    def test_a_closing_keyword_is_broken_after_a_backtick_in_an_address_and_inside_underscores(self):
        for text in ("See https://github.com/o/r` Fixes https://github.com/o/r/issues/1 `", "_Fixes GH-1_", "__Fixes https://github.com/o/r/issues/1__",
                     "_Fixes [x](https://github.com/o/r/issues/1)_", "a_Fixes GH-1"):
            self.assertNotIn("Fixes", commands.description_body("", text), text)
        self.assertIn("prefixes GH-1", commands.description_body("", "prefixes GH-1"))

    def test_generated_text_keeps_code_examples_and_still_strips_markup(self):
        code = "`std::vector<int>` and `@decorator`\n```python\n@app.route('/')\n```\n"
        body = commands.comment_text(("o/a", 5, SHA, "ask", "sonnet"), {"question": "Why `Dict<int>`? <b>x</b> @bob", "text": code + "<img src=x> @amy"})
        self.assertIn("> Why `Dict<int>`? x @\u200bbob", body)
        self.assertIn(code + " @\u200bamy", body)
        self.assertNotIn("<img", body)
        merged = commands.description_body("old", "Title: T\n\n" + code + "[a](http://evil.io) <b>")
        self.assertIn(code, merged)
        self.assertNotIn("evil.io", merged)
        self.assertNotIn("<b>", merged)

    def test_description_block_is_replaced_not_stacked_and_keeps_text(self):
        _, writes = self.post_with("describe", mode="description")
        merged = writes[0][2]["body"]
        self.assertEqual((writes[0][0], merged.startswith("old text")), ("PATCH", True))
        self.assertNotIn("Title:", merged)
        again = commands.description_body(merged, "Title: T\n\nNew")
        self.assertEqual((again.count(commands.BLOCK_START), again.startswith("old text"), "New" in again, "Does" in again), (1, True, True, False))
        with self.assertRaises(ValueError):
            self.post_with("improve", mode="description")

    def test_command_post_error_is_scrubbed_before_storage(self):
        _, _, job = self.run_cmd("describe")
        self.finish(job)
        secret = "private-value-123456"
        with mock.patch.object(pr, "secret_values", return_value=[secret]), \
                mock.patch.object(pr, "gh", return_value=b'{"state":"open"}'), \
                mock.patch.object(pr, "gh_write", side_effect=RuntimeError(secret + " ghp_" + "a" * 30)):
            with self.assertRaises(RuntimeError):
                commands.handle_post(dict(repo="o/a", number=5, sha=SHA, kind="describe", model="sonnet", mode="description"))
        error = commands.get_command("repo=o/a&n=5&sha=" + SHA + "&kind=describe&model=sonnet")[1]["post_error"]
        self.assertNotIn(secret, error)
        self.assertNotIn("ghp_", error)

    def test_post_needs_finished_result(self):
        with self.assertRaises(ValueError):
            commands.handle_post(dict(repo="o/a", number=5, sha=SHA, kind="improve", model="sonnet"))

    def test_queue_full_is_busy(self):
        with mock.patch.object(pr, "MAX_QUEUE", 0):
            with self.assertRaises(pr.Busy):
                commands.handle_run(dict(repo="o/a", number=5, kind="improve", model="sonnet"))


class AutoReview(Base):
    def setUp(self):
        super().setUp()
        commands.install(pr)
        commands.PROMOTED_AT.clear()
        self.addCleanup(commands.PROMOTED_AT.clear)
        patchers = [mock.patch.object(pr, "open_prs", lambda force=False: [PULL, dict(PULL, number=6, draft=True), dict(PULL, number=7, updated="2000-01-01T00:00:00Z")]),
                    mock.patch.object(pr, "configured", lambda: {"github": True, "claude": True}),
                    mock.patch.object(pr, "require_configured", lambda model=None: None)]
        for p in patchers:
            p.start()
            self.addCleanup(p.stop)

    def test_off_by_default_and_clears_cutoff(self):
        self.assertEqual(commands.auto_cycle(), 0)
        self.assertEqual(pr.JOBS.qsize(), 0)

    def test_queues_unreviewed_prs_including_drafts_and_older_backlog_drafts_last(self):
        pr.update_settings({"auto_review": True})
        self.assertEqual(commands.auto_cycle(), 3)
        self.assertEqual([pr.JOBS.get_nowait()[1] for _ in range(3)], [5, 7, 6])
        self.assertEqual(commands.auto_cycle(), 0)

    def test_a_fork_pull_request_by_someone_who_may_not_write_is_never_reviewed_automatically(self):
        pr.update_settings({"auto_review": True})
        rows = [dict(PULL, number=5, fork=True, author="stranger"), dict(PULL, number=6, fork=True, author="maintainer"), dict(PULL, number=7, fork=False, author="stranger")]
        with mock.patch.object(pr, "open_prs", lambda force=False: rows),                 mock.patch.object(blocking, "authorized", lambda repo, login: login == "maintainer"):
            self.assertEqual(commands.auto_cycle(), 2)
        self.assertEqual(sorted(pr.JOBS.get_nowait()[1] for _ in range(2)), [6, 7])

    def test_the_settle_timer_skips_an_outsiders_fork_too(self):
        pr.update_settings({"auto_review": True})
        row = dict(PULL, fork=True, author="stranger", pushed="2000-01-01T00:00:00Z")
        with mock.patch.object(pr, "open_prs", lambda force=False: [row]), mock.patch.object(blocking, "authorized", lambda repo, login: False):
            commands._on_settle_timer("o/a", 5, SHA)
        self.assertEqual(pr.JOBS.qsize(), 0)

    def test_both_listings_say_whether_a_pull_request_comes_from_a_fork(self):
        rest = {"number": 5, "title": "t", "user": {"login": "u"}, "html_url": "x", "head": {"sha": SHA, "ref": "b", "repo": {"full_name": "O/A"}},
                "base": {"ref": "main"}, "updated_at": "t"}
        self.assertFalse(pr.rest_row("o/a", rest)["fork"])
        for head_repo in ({"full_name": "stranger/a"}, None):
            self.assertTrue(pr.rest_row("o/a", dict(rest, head=dict(rest["head"], repo=head_repo)))["fork"], head_repo)
        node = {"number": 5, "title": "t", "url": "x", "headRefOid": SHA, "headRefName": "b", "baseRefName": "main", "updatedAt": "t", "isCrossRepository": True}
        self.assertTrue(pr.pull_row("o/a", node)["fork"])
        self.assertFalse(pr.pull_row("o/a", dict(node, isCrossRepository=False))["fork"])
        self.assertIn(" isCrossRepository ", pr.PULLS_QUERY)
        self.assertEqual(pr.pull_row("o/a", dict(node, author={"__typename": "Bot", "login": "dependabot"}))["author"], "dependabot[bot]")
        self.assertEqual(pr.pull_row("o/a", dict(node, author={"__typename": "User", "login": "dependabot"}))["author"], "dependabot")
        self.assertIn(" author { __typename login } ", pr.PULLS_QUERY)

    def test_skips_prs_already_reviewed(self):
        pr.update_settings({"auto_review": True})
        with mock.patch.object(pr, "load_review", lambda repo, n, sha, model=None: {"state": "done"}), \
                mock.patch.object(commands, "promote_reviewed_draft"):
            self.assertEqual(commands.auto_cycle(), 0)

    def test_a_review_whose_findings_did_not_match_is_run_again_a_few_times(self):
        pr.update_settings({"auto_review": True})
        commands.RETRY.clear()
        self.addCleanup(commands.RETRY.clear)
        done = {"state": "done", "finished": 1, "findings_listed": True}
        cases = {5: dict(done, findings_listed=False), 6: dict(done, truncated=True), 7: dict(done, findings_listed=None)}
        with mock.patch.object(pr, "load_review", lambda repo, n, sha, model=None: cases[n]), mock.patch.object(commands, "promote_reviewed_draft"):
            self.assertEqual(commands.auto_cycle(), 1, "only the unmatched findings list is retried; cut-short and legacy reviews are not")
            self.assertEqual(pr.JOBS.get_nowait()[1], 5)
            pr.RUNNING.clear()
            self.assertEqual(commands.auto_cycle(), 0, "the next try waits for its backoff")
            commands.RETRY[("review", "o/a", 5, SHA)] = (commands.RETRY_MAX, 0)
            self.assertEqual(commands.auto_cycle(), 0, "and stops after RETRY_MAX tries")

    def test_the_director_picks_the_reviewer_by_size_and_keeps_it_for_the_pull_request(self):
        small, big = dict(PULL, number=21), dict(PULL, number=22)
        pr.DETAILS[("o/a", 21, SHA)] = {"additions": 10, "deletions": 5, "changed_files": 2}
        pr.DETAILS[("o/a", 22, SHA)] = {"additions": commands.HEAVY_LINES, "deletions": 0, "changed_files": 3}
        self.assertEqual(commands.director(small, "sonnet", "high"), ("sonnet", "high"))
        self.assertEqual(commands.director(big, "sonnet", "high"), ("opus", commands.HEAVY_EFFORT))
        pr.DETAILS[("o/a", 22, SHA)] = {"additions": 1, "deletions": 0, "changed_files": commands.HEAVY_FILES}
        self.assertEqual(commands.director(big, "sonnet", "high")[0], "opus")
        with mock.patch.object(pr.findings, "stored_models", lambda repo, n: ["opus"]):
            self.assertEqual(commands.director(small, "sonnet", "high"), ("opus", commands.HEAVY_EFFORT), "a pull request keeps the reviewer it has")
        rounds = {"opus": [{"at": 100}], "sonnet": [{"at": 200}]}
        with mock.patch.object(pr.findings, "stored_models", lambda repo, n: ["opus", "sonnet"]), \
                mock.patch.object(pr.findings, "load", lambda repo, n, m: {"findings": [], "rounds": rounds[m]}):
            self.assertEqual(commands.director(big, "sonnet", "high"), ("sonnet", "high"), "with both, the one that reviewed last")
        self.assertEqual(commands.director(small, "haiku", "low"), ("haiku", "low"), "a default outside Opus/Sonnet is left alone")
        with mock.patch.object(pr.findings, "stored_models", side_effect=pr.findings.Unreadable("corrupt")):
            self.assertEqual(commands.director(big, "sonnet", "high")[0], "opus", "an unreadable store falls back to the size")
        self.assertEqual(commands.director(dict(PULL, number=23), "sonnet", "high"), ("sonnet", "high"), "an unknown size counts as small")
        with mock.patch.dict("os.environ", {"AUTO_ESCALATE_OPUS": "0"}):
            self.assertEqual(commands.director(big, "sonnet", "medium"), ("sonnet", "medium"))

    def test_auto_review_queues_with_the_directors_choice(self):
        pr.update_settings({"auto_review": True})
        with mock.patch.object(commands, "director", lambda pull, model, effort: ("opus", "medium")):
            commands.auto_cycle()
        self.assertEqual({tuple(pr.JOBS.get_nowait()[3:5]) for _ in range(pr.JOBS.qsize())}, {("opus", "medium")})

    def test_ready_and_draft_prs_with_failing_ci_are_auto_reviewed_unless_drafts_skipped(self):
        pr.update_settings({"auto_review": True, "skip_draft_auto_review": False})
        with mock.patch.object(pr, "live_prs", return_value=[dict(PULL, number=6, draft=True, checks="failure"), dict(PULL, number=8, checks="failure")]):
            self.assertEqual(commands.auto_cycle(), 2)
            queued = {pr.JOBS.get_nowait()[1] for _ in range(2)}
            self.assertEqual(queued, {6, 8})
        pr.update_settings({"auto_review": True, "skip_draft_auto_review": True})
        with mock.patch.object(pr, "live_prs", return_value=[dict(PULL, number=9, draft=True, checks="failure"), dict(PULL, number=10, checks="failure")]):
            self.assertEqual(commands.auto_cycle(), 1)
            self.assertEqual(pr.JOBS.get_nowait()[1], 10)

    def test_external_coderabbit_review_does_not_suppress_auto_review(self):
        pr.update_settings({"auto_review": True})
        pr.save_review("o/a", 6, SHA, "coderabbit", {"state": "done", "model": "coderabbit", "external": True, "finished": 9999999999})
        self.assertIsNotNone(pr.load_review("o/a", 6, SHA, "coderabbit"))
        self.assertIsNone(pr.load_review("o/a", 6, SHA))
        with mock.patch.object(pr, "live_prs", return_value=[dict(PULL, number=6)]):
            self.assertEqual(commands.auto_cycle(), 1)
            self.assertEqual(pr.JOBS.get_nowait()[1], 6)

    def test_feature_complete_pregate_blocks_stub_pr_and_allows_clean_pr(self):
        pr.update_settings({"auto_review": True})
        stub_diff = "diff --git a/src/cmd.rs b/src/cmd.rs\nnew file mode 100644\n--- /dev/null\n+++ b/src/cmd.rs\n@@ -0,0 +1,1 @@\n+pub fn go() { todo!(); }\n"
        clean_diff = "diff --git a/src/cmd.rs b/src/cmd.rs\nnew file mode 100644\n--- /dev/null\n+++ b/src/cmd.rs\n@@ -0,0 +1,1 @@\n+pub fn go() -> i32 { 1 }\n"
        with mock.patch.dict("os.environ", {"AUTO_REQUIRE_FEATURE_COMPLETE": "1"}), \
                mock.patch.object(pr, "live_prs", return_value=[dict(PULL, number=11), dict(PULL, number=12)]), \
                mock.patch.object(pr, "gh", side_effect=lambda path, accept=None: stub_diff if "/11" in path else clean_diff), \
                mock.patch.object(pr.feature_complete_guard, "publish") as pub:
            self.assertEqual(commands.auto_cycle(), 1)
            self.assertEqual(pr.JOBS.get_nowait()[1], 12)
            pub.assert_called_once()

    def test_a_previously_reviewed_draft_with_a_new_head_is_queued(self):
        pr.update_settings({"auto_review": True})
        pr.save_review("o/a", 6, "b" * 40, "sonnet", {"state": "done", "model": "sonnet", "finished": 1})
        with mock.patch.object(pr, "live_prs", return_value=[dict(PULL, number=6, draft=True, updated="2000-01-01T00:00:00Z")]):
            self.assertEqual(commands.auto_cycle(), 1)
            self.assertEqual(pr.JOBS.get_nowait()[:3], ("o/a", 6, SHA))
            self.assertEqual(commands.auto_cycle(), 0)

    def test_old_draft_with_current_review_is_considered_for_promotion(self):
        pr.update_settings({"auto_review": True})
        pr.save_review("o/a", 6, SHA, "sonnet", {"state": "done", "model": "sonnet", "finished": 1})
        with mock.patch.object(pr, "live_prs", return_value=[dict(PULL, number=6, draft=True, updated="2000-01-01T00:00:00Z")]), \
                mock.patch.object(commands, "promote_reviewed_draft") as promote:
            self.assertEqual(commands.auto_cycle(), 0)
            promote.assert_called_once()

    def test_reviewed_draft_moves_to_ready_only_with_current_clean_evidence(self):
        pull = dict(PULL, draft=True, base_sha="c" * 40)
        meta = {"state": "open", "draft": True, "head": {"sha": SHA, "ref": "b"}, "base": {"sha": "c" * 40, "ref": "main"},
                "node_id": "node", "title": "Ready", "body": "A complete pull request description", "mergeable_state": "clean",
                "additions": 1, "deletions": 1, "changed_files": 1}
        def checks(row):
            pr.CHECKS[("o/a", SHA)] = (1, "success")
        writes = mock.Mock(return_value=json.dumps({"data": {"markPullRequestReadyForReview": {"pullRequest": {"isDraft": False}}}}).encode())
        pr.save_review("o/a", 5, SHA, "sonnet", {"state": "done", "model": "sonnet", "finished": 1, "findings_listed": True,
                                                  "base": "main", "base_sha": "c" * 40})
        with mock.patch.object(pr, "gh", side_effect=lambda path: json.dumps(meta).encode()), mock.patch.object(pr, "fetch_checks", side_effect=checks), \
                mock.patch.object(pr, "gh_write", writes), mock.patch.object(pr, "gh_pages", return_value=[]):
            self.assertTrue(commands.promote_reviewed_draft(pull))
            self.assertEqual(writes.call_count, 1)
            self.assertEqual(writes.call_args.kwargs.get("repo"), "o/a")
            self.assertFalse(commands.promote_reviewed_draft(dict(pull, author="dependabot[bot]")))
            for regressed in ({"risk": "high"}, {"risk": "medium", "blocking_reasons": ["a test was removed"]}):
                with self.subTest(regressed=regressed), mock.patch.object(pr.regression, "load", return_value=regressed):
                    self.assertFalse(commands.promote_reviewed_draft(pull))
            for recorded in ({"risk": "high"}, {"risk": "low", "blocking": ["a test was removed"]}):
                with self.subTest(recorded=recorded), mock.patch.object(pr.regression, "load", return_value=None), \
                        mock.patch.object(pr, "load_review", return_value={"regression": recorded}):
                    self.assertFalse(commands.promote_reviewed_draft(pull))
            with mock.patch.object(pr, "gh_pages", return_value=[{"event": "convert_to_draft", "actor": {"login": "someone"}}]):
                self.assertFalse(commands.promote_reviewed_draft(pull))
            for key, value in (("draft", False), ("state", "closed"), ("mergeable_state", "unknown")):
                with self.subTest(key=key), mock.patch.dict(meta, {key: value}):
                    self.assertFalse(commands.promote_reviewed_draft(pull))
            with mock.patch.dict(meta["head"], {"sha": "d" * 40}):
                self.assertFalse(commands.promote_reviewed_draft(pull))
            with mock.patch.dict(meta["base"], {"sha": "d" * 40}):
                self.assertFalse(commands.promote_reviewed_draft(pull))
            with mock.patch.object(pr.ready, "tracked", return_value=[("sonnet", {"id": "F1", "status": "open", "severity": "high"})]):
                self.assertFalse(commands.promote_reviewed_draft(pull))
            with mock.patch.object(pr, "fetch_checks", side_effect=lambda row: pr.CHECKS.update({("o/a", SHA): (1, "pending")})):
                self.assertFalse(commands.promote_reviewed_draft(pull))
            self.assertEqual(writes.call_count, 1)
            changed = dict(meta, draft=False, head={"sha": "d" * 40, "ref": "b"})
            restored = json.dumps({"data": {"convertPullRequestToDraft": {"pullRequest": {"isDraft": True}}}}).encode()
            with mock.patch.object(pr, "gh", side_effect=[json.dumps(meta).encode(), json.dumps(meta).encode(), json.dumps(changed).encode()]), \
                    mock.patch.object(pr, "gh_write", side_effect=[writes.return_value, restored]) as raced:
                self.assertFalse(commands.promote_reviewed_draft(pull))
                self.assertEqual(raced.call_count, 2)
            with mock.patch.object(pr, "gh", side_effect=[json.dumps(meta).encode(), json.dumps(meta).encode(), OSError("unavailable")]), \
                    mock.patch.object(pr, "gh_write", side_effect=[writes.return_value, restored]) as uncertain:
                with self.assertRaises(OSError):
                    commands.promote_reviewed_draft(pull)
                self.assertEqual(uncertain.call_count, 2)

    def test_a_busy_cycle_still_considers_reviewed_drafts_for_promotion(self):
        pr.update_settings({"auto_review": True})
        pr.save_review("o/a", 9, SHA, "sonnet", {"state": "done", "model": "sonnet", "finished": 1})
        pulls = [dict(PULL, number=n, updated="2000-01-01T00:00:00Z") for n in (1, 2, 3, 4)] + [dict(PULL, number=9, draft=True, updated="2000-01-01T00:00:00Z")]
        with mock.patch.object(pr, "live_prs", return_value=pulls), mock.patch.object(commands, "promote_reviewed_draft") as promote:
            self.assertEqual(commands.auto_cycle(), 4)
            promote.assert_called_once()
            self.assertEqual(promote.call_args[0][0]["number"], 9)

    def test_a_pull_request_whose_ci_is_running_is_queued_for_review_too(self):
        pr.update_settings({"auto_review": True})
        pulls = [dict(PULL, number=1, checks="pending"), dict(PULL, number=2, checks="success")]
        with mock.patch.object(pr, "live_prs", return_value=pulls):
            self.assertEqual(commands.auto_cycle(), 2)
            self.assertEqual(sorted(pr.JOBS.get_nowait()[1] for _ in range(2)), [1, 2])

    def test_cutoff_resets_when_turned_off(self):
        pr.update_settings({"auto_review": True})
        commands.auto_cycle()
        pr.update_settings({"auto_review": False})
        commands.auto_cycle()
        self.assertFalse((pr.DATA / "auto_since").exists())

    def test_unreadable_findings_on_one_draft_does_not_abort_auto_cycle(self):
        pr.update_settings({"auto_review": True})
        pr.save_review("o/a", 6, SHA, "sonnet", {"state": "done", "model": "sonnet", "finished": 1})
        pulls = [dict(PULL, number=6, draft=True, updated="2000-01-01T00:00:00Z"),
                 dict(PULL, number=7, updated="2000-01-01T00:00:00Z")]
        with mock.patch.object(pr, "live_prs", return_value=pulls), \
                mock.patch.object(pr.ready, "tracked", side_effect=pr.findings.Unreadable("corrupt")), \
                mock.patch.object(commands.errorlog, "report") as reported:
            self.assertEqual(commands.auto_cycle(), 1)
            self.assertEqual(pr.JOBS.get_nowait()[1], 7)
            reported.assert_called_once()
            self.assertEqual(reported.call_args[0][:2], ("automation", "Reading stored findings failed"))
            self.assertEqual(reported.call_args.kwargs, {"repo": "o/a", "number": 6})

    def test_skip_draft_auto_review_skips_drafts_but_queues_ready_prs(self):
        pr.update_settings({"auto_review": True, "skip_draft_auto_review": True})
        pulls = [dict(PULL, number=6, draft=True), dict(PULL, number=7, draft=False)]
        with mock.patch.object(pr, "live_prs", return_value=pulls):
            self.assertEqual(commands.auto_cycle(), 1)
            self.assertEqual(pr.JOBS.get_nowait()[1], 7)

    def test_high_risk_claude_escalates_large_or_security_opencode_prs(self):
        oc_model = "oc_deepseek_v4_1_flash"
        pr.update_settings({"high_risk_claude": True})
        small = dict(PULL, number=30, title="Tidy button spacing")
        large = dict(PULL, number=31, title="Refactor terrain")
        sec = dict(PULL, number=32, title="Fix OAuth token refresh")
        pr.DETAILS[("o/a", 30, SHA)] = {"additions": 20, "deletions": 10}
        pr.DETAILS[("o/a", 31, SHA)] = {"additions": 600, "deletions": 250}
        pr.DETAILS[("o/a", 32, SHA)] = {"additions": 15, "deletions": 5}
        with mock.patch.object(pr, "OPENCODE_MODELS", {oc_model: "deepseek-v4.1-flash"}), \
                mock.patch.object(pr, "configured", return_value={"claude": True, "opencode": True}):
            self.assertEqual(commands.director(small, oc_model, "medium"), (oc_model, "medium"))
            self.assertEqual(commands.director(large, oc_model, "medium"), ("sonnet", "high"))
            self.assertEqual(commands.director(sec, oc_model, "medium"), ("sonnet", "high"))
        pr.update_settings({"high_risk_claude": False})
        with mock.patch.object(pr, "OPENCODE_MODELS", {oc_model: "deepseek-v4.1-flash"}), \
                mock.patch.object(pr, "configured", return_value={"claude": True, "opencode": True}):
            self.assertEqual(commands.director(sec, oc_model, "medium"), (oc_model, "medium"))


if __name__ == "__main__":
    unittest.main()
