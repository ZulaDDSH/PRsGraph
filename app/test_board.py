import http.client
import json
import re
import threading
import unittest
from http.server import ThreadingHTTPServer
from unittest import mock

import board
import checklist
import findings as fd
import pr_review as pr
from comment_format import MAX_COMMENT, slot_marker
from test_pr_review import Base, stored

SHA = "abcdef1234567890abcdef1234567890abcdef12"
SHA2 = "1234567890abcdef1234567890abcdef12345678"
SHA3 = "9999999aaaaaaa0000009999999aaaaaaa000000"
T0 = 1_800_000_000
URL = "https://github.com/o/a/pull/1#issuecomment-{}"


class Hub:
    """Conversation comments of a pull request that POST adds to and PATCH edits, plus the inline review comments, like GitHub."""

    def __init__(self, comments=(), inline=(), number=1):
        self.number = number
        self.comments = [dict(c, html_url=c.get("html_url") or URL.format(c["id"]), created_at=c.get("created_at") or "2026-01-01T00:00:00Z") for c in comments]
        self.inline = list(inline)
        self.writes = []
        self.calls = []

    def gh(self, path, accept=None):
        if path == "/user":
            return json.dumps({"login": "bot"}).encode()
        if "/issues/" in path and "/comments" in path:
            return json.dumps([dict(c, user={"login": c.get("login", "bot")}) for c in self.comments]).encode()
        if "/pulls/" in path and "/comments" in path:
            return json.dumps(self.inline).encode()
        return json.dumps({"state": "open"}).encode()

    def gh_write(self, method, path, payload, **kw):
        self.writes.append((method, path))
        self.calls.append((method, path, kw))
        if method == "POST" and path.endswith(f"/issues/{self.number}/comments"):
            cid = 100 * self.number + len(self.comments)
            self.comments.append({"id": cid, "body": payload["body"], "html_url": URL.format(cid), "created_at": "2026-01-02T00:00:00Z"})
            return json.dumps({"id": cid, "html_url": URL.format(cid)}).encode()
        if method == "PATCH":
            c = next(c for c in self.comments if c["id"] == int(path.rsplit("/", 1)[1]))
            c["body"] = payload["body"]
            return json.dumps({"id": c["id"], "html_url": c["html_url"]}).encode()
        if method == "DELETE":
            self.comments = [c for c in self.comments if c["id"] != int(path.rsplit("/", 1)[1])]
        return json.dumps({"id": 1, "html_url": ""}).encode()

    def boards(self):
        return [c for c in self.comments if c["body"].startswith(board.MARKER)]

    def patches(self):
        return [w for w in self.writes if w[0] == "PATCH"]

    def deletes(self):
        return [int(w[1].rsplit("/", 1)[1]) for w in self.writes if w[0] == "DELETE"]

    def ids(self):
        return [c["id"] for c in self.comments]


def stub_of(body, url):
    return f"{body.split(chr(10), 1)[0]}\n{board.STUB}{url}\n\n{board.STUB_OPEN}{body}{board.STUB_CLOSE}"


class BoardBase(Base):
    def setUp(self):
        super().setUp()
        for p in (mock.patch.object(pr, "REPOS", ["o/a"]),):
            p.start()
            self.addCleanup(p.stop)
        self.hub = Hub()

    def use(self, hub):
        self.hub = hub
        for p in (mock.patch.object(pr, "gh", hub.gh), mock.patch.object(pr, "gh_write", hub.gh_write)):
            p.start()
            self.addCleanup(p.stop)
        return hub

    def review(self, sha, model="sonnet", text="Fix first.\n\n1. Null check missing in `a.py:3`.", at=T0, **kw):
        pr.save_review("o/a", 1, sha, model, stored(model, at, text=text, **kw))

    def post(self, sha, model="sonnet"):
        return pr.post_review("o/a", 1, sha, model)

    def store(self, model="sonnet", items=()):
        store = {"findings": [], "rounds": [{"sha": SHA, "at": T0, "followup": False, "new": len(items)}], "next": len(items) + 1, "closed": None}
        for n, item in enumerate(items, 1):
            f = {"id": f"F{n}", "path": "a.py", "line": 3, "severity": "high", "kind": "correctness", "title": "Null check missing", "status": "open",
                 "raised": SHA, "history": [{"sha": SHA, "status": "open", "note": "", "at": T0}]}
            f.update(item)
            store["findings"].append(f)
        fd.save("o/a", 1, model, store)

    def body(self):
        return self.hub.boards()[0]["body"]

    def archive(self):
        return next((c["body"] for c in self.hub.comments if c["body"].startswith(board.ARCHIVE_LOG)), "")


class OneComment(BoardBase):
    def test_every_review_edits_the_one_board_and_adds_one_archive_comment(self):
        hub = self.use(Hub())
        self.store("sonnet", [{}])
        self.review(SHA)
        first = self.post(SHA)
        self.review(SHA2, text="Ship. Looks good now.", at=T0 + 100, followup={"since": SHA, "new": []})
        second = self.post(SHA2)
        self.assertEqual(first, second)
        self.assertEqual((len(hub.boards()), len(hub.comments)), (1, 2))
        self.assertEqual([w[0] for w in hub.writes if "/issues/" in w[1]], ["POST", "POST", "PATCH"])
        self.assertEqual(pr.load_review("o/a", 1, SHA2, "sonnet")["posted"]["url"], first)

    def test_layout_status_open_latest_resolved_history(self):
        self.use(Hub())
        self.store("sonnet", [{}, {"title": "Old problem", "status": "resolved", "fixed": {"sha": SHA2, "reason": "guard added", "proof": "a.py:3", "at": T0 + 50}},
                              {"title": "Not a bug", "status": "dismissed", "history": [{"sha": None, "status": "dismissed", "note": "by nomad", "reason": "never happens", "at": T0}]}])
        self.review(SHA, text="Fix first.\n\n1. Null check missing in `a.py:3`.\nUse a guard.\n\n2. Old problem in `a.py`.")
        self.post(SHA)
        self.review(SHA2, text="Ship.", at=T0 + 100, followup={"since": SHA, "new": []})
        self.post(SHA2)
        body = self.body()
        self.assertTrue(body.startswith(board.MARKER))
        order = [body.index(x) for x in ("### Latest review (`1234567`): 1 open finding to fix", "**Commit** `1234567`", "### Open findings", "<summary>Latest reviews (1)</summary>",
                                         "<summary>Resolved (1 fixed, 1 dismissed)</summary>", "Earlier reviews: [archive](")]
        self.assertEqual(order, sorted(order))
        self.assertIn("- **Reviewer A**: Ship.", body)
        self.assertIn("**Findings** 1 open, 1 resolved, 1 dismissed", body)
        self.assertRegex(body, r"\*\*Updated\*\* Jan 15, 3:0\d AM ET\n")
        self.assertNotIn("UTC", body)
        self.assertNotIn("<details open>", body)
        self.assertIn("- [ ] **A-F1** (high) Null check missing (`a.py:3`)", body)
        self.assertEqual(checklist.LINE_RE.findall(body.split("<!-- board:resolved -->")[0]), ["A-F1"])
        self.assertIn("- [x] **A-F2** (high) Old problem (`a.py:3`) - fixed in `1234567`: guard added", body)
        self.assertIn("- **A-F3** (high) Not a bug (`a.py:3`) - dismissed: never happens", body)
        self.assertIn("<details><summary>Reviewer A · 1234567", body)
        self.assertRegex(self.archive(), r"<details><summary>Reviewer A · commit abcdef1 · [^<]*</summary>\n\n### Review by reviewer A\n_Commit `abcdef1`_\n\nFix first\.")
        self.assertNotIn("Fix first.", body)

    def test_finding_details_hold_the_explanation_and_the_inline_thread_link(self):
        inline = [{"id": 7, "user": {"login": "bot"}, "path": "a.py", "line": 3, "original_line": 3, "body": "note\n<!-- pr-review-suggestion:review:A:abcdef123456 -->",
                   "html_url": "https://github.com/o/a/pull/1#discussion_r7"}]
        self.use(Hub(inline=inline))
        self.store("sonnet", [{}])
        self.review(SHA, text="Fix first.\n\n1. **a.py:3** Null check missing. If `x` is None the call crashes.\n   Fix: guard it.\n\n2. Unrelated thing in `b.py`.\n\n### Coverage\nall")
        self.post(SHA)
        body = self.body()
        self.assertIn("<details><summary>Details for A-F1</summary>", body)
        details = body.split("<details><summary>Details for A-F1</summary>")[1].split("</details>")[0]
        self.assertIn("If `x` is None the call crashes.", details)
        self.assertIn("Fix: guard it.", details)
        self.assertNotIn("Unrelated thing", details)
        self.assertNotIn("Coverage", details)
        self.assertIn("Inline suggestion: [thread](https://github.com/o/a/pull/1#discussion_r7)", details)

    def test_text_is_sanitized_like_a_separate_comment(self):
        self.use(Hub())
        self.review(SHA, text="Ship. See [x](http://evil.test) and @someone and <b>bold</b> #12.")
        self.post(SHA)
        body = self.body()
        self.assertNotIn("evil.test", body)
        self.assertNotIn("<b>", body)
        self.assertIn("@\u200bsomeone", body)
        self.assertIn("#\u200b12", body)

    def test_an_unposted_review_is_not_on_the_board_and_a_foreign_board_is_ignored(self):
        hub = self.use(Hub([{"id": 4, "login": "outsider", "body": board.MARKER + "\nfake"}]))
        self.review(SHA, text="Ship. Posted.")
        self.review(SHA2, text="Ship. Not posted.", at=T0 + 5)
        self.post(SHA)
        mine = [c for c in hub.comments if c["id"] != 4]
        self.assertEqual(len(mine), 1)
        self.assertIn("Posted.", mine[0]["body"])
        self.assertNotIn("Not posted.", mine[0]["body"])
        self.assertEqual(next(c for c in hub.comments if c["id"] == 4)["body"], board.MARKER + "\nfake")

    def test_two_boards_from_a_race_adopt_the_oldest(self):
        hub = self.use(Hub([{"id": 9, "body": board.MARKER + "\nolder"}, {"id": 5, "body": board.MARKER + "\nolder still"}]))
        self.review(SHA, text="Ship.")
        self.post(SHA)
        self.assertEqual(len(hub.comments), 2)
        self.assertIn("Ship.", next(c for c in hub.comments if c["id"] == 5)["body"])
        self.assertEqual(next(c for c in hub.comments if c["id"] == 9)["body"], board.MARKER + "\nolder")


class OneCommentOnly(BoardBase):
    def setUp(self):
        super().setUp()
        p = mock.patch.object(pr, "legacy_login", lambda: "nomad")
        p.start()
        self.addCleanup(p.stop)
        self.gate = {"id": 2, "body": pr.gate.MARKER + "\nThis pull request was marked ready for review while:\n\n- CI is failing\n\nIt was moved back to draft."}
        self.old_stub = {"id": 3, "login": "nomad", "body": stub_of("<!-- pr-review:D -->\n### Automated review (reviewer D)\n_Commit `abcdef1`_\n\nOld D review.", URL.format(150))}
        self.human = {"id": 4, "login": "dev", "body": "<!-- pr-review:gate --> quoted by a person"}
        self.plain = {"id": 5, "body": "a note nobody marked"}
        self.plain_old = {"id": 6, "login": "nomad", "body": "personal remark"}

    def crowded(self):
        board_comment = {"id": 1, "body": board.MARKER + "\nold board"}
        return self.use(Hub([board_comment, self.gate, self.old_stub, self.human, self.plain, self.plain_old]))

    def test_only_the_board_remains_of_the_servers_comments_after_a_publish(self):
        hub = self.crowded()
        self.review(SHA2, at=T0 + 9000, text="Ship.")
        with mock.patch.object(pr.errorlog, "warn") as warn:
            self.post(SHA2)
        self.assertEqual(sorted(hub.deletes()), [2, 3])
        self.assertEqual(hub.ids(), [1, 4, 5, 6])
        self.assertEqual(next(c for c in hub.comments if c["id"] == 4)["body"], self.human["body"])
        self.assertEqual(next(c for c in hub.comments if c["id"] == 5)["body"], self.plain["body"])
        self.assertIn("Old D review.", self.body())
        self.assertEqual([(m, p, kw) for m, p, kw in hub.calls if m == "DELETE"],
                         [("DELETE", "/repos/o/a/issues/comments/2", {}), ("DELETE", "/repos/o/a/issues/comments/3", {"as_legacy": True})])
        self.assertEqual(warn.call_args.kwargs["repo"], "o/a")
        self.assertEqual(warn.call_args.kwargs["number"], 1)
        self.assertEqual(warn.call_args.kwargs["message"], "remaining: unmarked")

    def test_no_warning_when_only_the_board_remains(self):
        hub = self.use(Hub([{"id": 1, "body": board.MARKER + "\nold board"}, self.gate, self.old_stub, self.human]))
        self.review(SHA2, at=T0 + 9000, text="Ship.")
        with mock.patch.object(pr.errorlog, "warn") as warn:
            self.post(SHA2)
        self.assertEqual(hub.ids(), [1, 4])
        warn.assert_not_called()

    def test_a_second_board_and_a_command_comment_are_reported(self):
        hub = self.use(Hub([{"id": 1, "body": board.MARKER + "\nold"}, {"id": 2, "body": board.MARKER + "\nsecond"}, {"id": 3, "body": "<!-- pr-review:ask:A -->\nanswer"}]))
        self.review(SHA2, at=T0 + 9000, text="Ship.")
        with mock.patch.object(pr.errorlog, "warn") as warn:
            self.post(SHA2)
        self.assertEqual(hub.deletes(), [])
        self.assertEqual(warn.call_args.kwargs["message"], "remaining: board")

    def test_the_separate_comment_style_keeps_its_review_comments(self):
        pr.update_settings({"comment_style": "separate"})
        hub = self.crowded()
        board.refresh("o/a", 1)
        self.assertEqual((hub.deletes(), hub.ids()), ([], [1, 2, 3, 4, 5, 6]))

    def test_a_second_publish_changes_nothing(self):
        hub = self.crowded()
        self.review(SHA2, at=T0 + 9000, text="Ship.")
        self.post(SHA2)
        snapshot, writes = [dict(c) for c in hub.comments], len(hub.writes)
        board.publish("o/a", 1)
        board.refresh("o/a", 1)
        self.assertEqual((hub.comments, len(hub.writes)), (snapshot, writes))

    def test_the_archive_comment_is_never_removed_or_reported(self):
        hub = self.use(Hub([{"id": 1, "body": board.MARKER + "\nold"}, {"id": 2, "body": board.ARCHIVE_LOG + "\nold"}]))
        self.review(SHA2, at=T0 + 9000, text="Ship.")
        with mock.patch.object(pr.errorlog, "warn") as warn:
            self.post(SHA2)
        self.assertEqual((hub.deletes(), hub.ids()), ([], [1, 2]))
        warn.assert_not_called()


class DraftNotice(BoardBase):
    NOTE = {"o/a#1": {"sha": SHA, "reasons": ["CI is failing", "it has merge conflicts"], "at": T0 + 50}}

    def moved(self, notes=NOTE):
        pr.write_json(pr.gate.state_file(), {"ready": [], "done": {}, "seen": {}, "draft_moves": notes})

    def test_the_status_block_says_why_the_gate_moved_it_back(self):
        self.use(Hub())
        self.moved()
        self.store("sonnet", [{}])
        self.review(SHA)
        self.post(SHA)
        status = self.body().split("\n\n")[1]
        self.assertTrue(status.startswith("### Latest review (`abcdef1`): Moved back to draft\nMoved back to draft: CI is failing; it has merge conflicts. Fix these and mark it ready again.\n**Commit**"), status)
        self.assertIn("**Findings** 1 open", status)

    def test_the_line_goes_when_the_pull_request_is_ready_again(self):
        hub = self.use(Hub())
        self.moved()
        self.store("sonnet", [{}])
        self.review(SHA)
        self.post(SHA)
        self.moved({})
        self.assertIsNone(pr.gate.draft_note("o/a", 1))
        board.refresh("o/a", 1)
        self.assertNotIn("Moved back to draft", self.body())
        self.assertIn("### Latest review (`abcdef1`): 1 open finding to fix", self.body())
        self.assertEqual(len(hub.comments), 1)

    def test_a_pull_request_with_no_review_gets_a_board_with_the_notice_and_the_old_gate_comment_goes(self):
        gate_note = {"id": 7, "body": pr.gate.MARKER + "\nThis pull request was marked ready for review while:\n\n- CI is failing"}
        hub = self.use(Hub([gate_note]))
        self.moved()
        url = board.refresh("o/a", 1, create=True)
        self.assertEqual(url, hub.boards()[0]["html_url"])
        self.assertEqual((hub.deletes(), hub.ids()), ([7], [hub.boards()[0]["id"]]))
        self.assertIn("Moved back to draft: CI is failing; it has merge conflicts.", self.body())
        self.assertRegex(self.body(), r"\*\*Updated\*\* [A-Z][a-z]{2} \d+, ")

    def test_without_the_create_flag_a_pull_request_with_no_board_gets_none(self):
        hub = self.use(Hub())
        self.moved()
        self.assertIsNone(board.refresh("o/a", 1))
        self.assertEqual(hub.writes, [])

    def test_the_gate_comment_alone_is_still_cleaned_by_the_migration(self):
        hub = self.use(Hub([{"id": 7, "body": pr.gate.MARKER + "\nnotice"}]))
        self.moved()
        out = board.migrate_all([{"repo": "o/a", "number": 1}])
        self.assertEqual(out["tidied"], [{"repo": "o/a", "number": 1, "gate": 1, "review": 0, "stub": 0}])
        self.assertEqual(len(hub.boards()), 1)


class Dedupe(BoardBase):
    def test_the_same_issue_from_two_reviewers_is_listed_once_with_both_tags(self):
        self.use(Hub())
        self.store("sonnet", [{"title": "Null check  missing", "severity": "medium"}, {"title": "Only A", "severity": "low", "kind": "style"}])
        self.store("opus", [{"title": "null check missing", "severity": "high"}])
        self.review(SHA, "sonnet")
        self.review(SHA, "opus", text="Fix first. B's review.", at=T0 + 1)
        self.post(SHA, "sonnet")
        self.post(SHA, "opus")
        body = self.body()
        lines = [l for l in body.split("<!-- /board:open -->")[0].splitlines() if l.startswith("- [")]
        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[0].startswith("- [ ] **B-F1** (high) null check missing (`a.py:3`) _(also **A-F1**)_"), lines[0])
        self.assertTrue(lines[1].startswith("- [ ] **A-F2** (low) Only A"))
        self.assertIn("**Findings** 2 open", body)
        self.assertIn("Open findings group matching reviewer reports: 3 individual reports.", body)

    def test_a_finding_resolved_for_one_reviewer_and_open_for_another_is_in_both_lists(self):
        self.use(Hub())
        self.store("sonnet", [{"status": "resolved", "fixed": {"sha": SHA, "reason": "ok", "at": T0}}])
        self.store("opus", [{}])
        self.review(SHA, "sonnet")
        self.post(SHA, "sonnet")
        body = self.body()
        self.assertIn("- [ ] **B-F1**", body)
        self.assertIn("- [x] **A-F1**", body)


class Migration(BoardBase):
    def legacy(self, cid, letter, sha7, text, extra=""):
        return {"id": cid, "body": f"<!-- pr-review:{letter} -->\n### Automated review (reviewer {letter})\n_Commit `{sha7}`_\n\n{text}{extra}",
                "created_at": f"2026-01-0{cid % 9 + 1}T10:00:00Z"}

    def test_old_review_comments_are_folded_into_history_and_removed(self):
        old = [self.legacy(1, "A", "abcdef1", "Fix first.\n\n1. Old A problem in `a.py:3`.", "\n\n### Findings checklist\n- [ ] **A-F1** (high) Old A problem (`a.py:3`)"),
               self.legacy(2, "B", "abcdef1", "Ship. B says fine."),
               {"id": 3, "body": pr.MARKER + "\nvery old review without a commit line"}]
        originals = {c["id"]: c["body"] for c in old}
        hub = self.use(Hub(old))
        self.store("sonnet", [{"title": "Old A problem"}])
        self.review(SHA2, text="Ship. New review.", at=T0 + 9000, followup={"since": SHA, "new": []})
        self.post(SHA2)
        boards = hub.boards()
        self.assertEqual(len(boards), 1)
        body = boards[0]["body"]
        for cid, text in originals.items():
            self.assertIn(board.scrub(text), body + self.archive())
        self.assertEqual(body.count("<details><summary>Reviewer"), 3)
        self.assertEqual(self.archive().count("<details><summary>Reviewer"), 1)
        self.assertIn("<details><summary>Latest reviews (3)</summary>", body)
        self.assertIn("Earlier reviews: [archive](", body)
        self.assertNotIn("<details open>", body)
        self.assertEqual(hub.deletes(), [1, 2, 3])
        self.assertEqual(len(hub.ids()), 2)

    def test_the_latest_block_of_an_old_comment_does_not_repeat_its_checklist_but_the_saved_text_keeps_it(self):
        old = self.legacy(1, "A", "abcdef1", "Fix first. One.", "\n\n### Findings checklist\n_hint_\n- [ ] **A-F1** (high) Null check missing (`a.py:3`)\n\n### Blocks merging\n- x")
        hub = self.use(Hub([old]))
        self.store("sonnet", [{}])
        out = board.preview("o/a", 1)["body"]
        self.assertEqual(out.count("- [ ] **A-F1**"), 1)
        self.assertIn("The checklist of this review is replaced by the open findings above", out)
        self.assertIn("### Blocks merging", out)
        self.assertIn("### Findings checklist", next(iter(board.gather("o/a", 1)["live"].values()))["body"])
        self.assertEqual(hub.writes, [])

    def test_running_it_twice_changes_nothing(self):
        hub = self.use(Hub([self.legacy(1, "A", "abcdef1", "Fix first. One.")]))
        self.store("sonnet", [{}])
        self.review(SHA2, at=T0 + 9000, text="Ship.")
        self.post(SHA2)
        snapshot = [dict(c) for c in hub.comments]
        before = len(hub.writes)
        board.publish("o/a", 1)
        board.refresh("o/a", 1)
        self.assertEqual(len(hub.writes), before)
        self.assertEqual(hub.comments, snapshot)
        self.assertEqual(len(hub.boards()), 1)

    def test_a_comment_that_is_already_a_stub_is_folded_as_its_original_and_removed(self):
        original = self.legacy(1, "A", "abcdef1", "Fix first. One.")["body"]
        hub = self.use(Hub([{"id": 1, "body": stub_of(original, URL.format(150))}]))
        self.review(SHA2, at=T0 + 9000, text="Ship.")
        self.post(SHA2)
        self.assertEqual(hub.deletes(), [1])
        self.assertIn("Fix first. One.", self.archive())
        self.assertNotIn("Superseded", self.body() + self.archive())

    def test_the_board_is_written_before_any_old_comment_is_touched(self):
        hub = self.use(Hub([self.legacy(1, "A", "abcdef1", "Fix first. One.")]))
        self.review(SHA2, at=T0 + 9000, text="Ship.")
        self.post(SHA2)
        kinds = [(m, p.rsplit("/", 1)[-1]) for m, p in hub.writes if "/issues/" in p]
        self.assertEqual(kinds[0], ("POST", "comments"))
        self.assertEqual(kinds[-1], ("DELETE", "1"))
        self.assertEqual([k for k, _ in kinds if k == "DELETE"], ["DELETE"])

    def test_a_failed_removal_does_not_fail_the_post_and_is_retried(self):
        hub = self.use(Hub([self.legacy(1, "A", "abcdef1", "Fix first. One.")]))
        self.review(SHA2, at=T0 + 9000, text="Ship.")
        real = hub.gh_write

        def flaky(method, path, payload, **kw):
            if method == "DELETE":
                raise OSError("boom")
            return real(method, path, payload, **kw)
        with mock.patch.object(pr, "gh_write", flaky):
            self.post(SHA2)
        self.assertIn(1, hub.ids())
        self.assertTrue(pr.load_review("o/a", 1, SHA2, "sonnet")["posted"]["url"])
        board.publish("o/a", 1)
        self.assertNotIn(1, hub.ids())
        self.assertIn("Fix first. One.", self.archive())
        self.assertNotIn("Fix first. One.", self.body())

    def test_the_removed_comments_text_stays_on_the_board_in_later_publishes(self):
        hub = self.use(Hub([self.legacy(1, "A", "abcdef1", "Old review text only the comment has.")]))
        self.review(SHA2, at=T0 + 9000, text="Ship.")
        self.post(SHA2)
        self.assertEqual(hub.deletes(), [1])
        self.review(SHA3, at=T0 + 9100, text="Ship again.", followup={"since": SHA2, "new": []})
        self.post(SHA3)
        board.refresh("o/a", 1)
        self.assertIn("Old review text only the comment has.", self.archive())
        self.assertNotIn("Old review text only the comment has.", self.body())
        self.assertEqual(self.archive().count("<details><summary>Reviewer"), 2)
        self.assertEqual(self.body().count("<details><summary>Reviewer"), 1)

    def test_a_comment_whose_text_could_not_be_saved_is_kept_but_the_gate_notice_goes(self):
        gate_note = {"id": 2, "body": pr.gate.MARKER + "\nThis pull request was marked ready for review while:\n\n- CI is failing"}
        hub = self.use(Hub([self.legacy(1, "A", "abcdef1", "Fix first. One."), gate_note]))
        self.review(SHA2, at=T0 + 9000, text="Ship.")
        real = pr.write_json

        def no_folded(path, data):
            if "folded" in str(path):
                raise OSError("disk full")
            return real(path, data)
        with mock.patch.object(pr, "write_json", no_folded):
            self.post(SHA2)
        self.assertEqual(hub.deletes(), [2])
        self.assertIn(1, hub.ids())
        board.publish("o/a", 1)
        self.assertEqual(hub.deletes(), [2, 1])

    def test_nothing_is_removed_when_the_board_could_not_be_written(self):
        gate_note = {"id": 2, "body": pr.gate.MARKER + "\nnotice"}
        hub = self.use(Hub([self.legacy(1, "A", "abcdef1", "Fix first. One."), gate_note]))
        self.review(SHA2, at=T0 + 9000, text="Ship.")
        real = hub.gh_write

        def refuse(method, path, payload, **kw):
            if method in ("POST", "PATCH"):
                raise OSError("boom")
            return real(method, path, payload, **kw)
        with mock.patch.object(pr, "gh_write", refuse):
            with self.assertRaises(OSError):
                self.post(SHA2)
        self.assertEqual((hub.deletes(), hub.ids()), ([], [1, 2]))

    def test_a_review_comment_too_long_for_an_archive_comment_is_kept(self):
        hub = self.use(Hub([self.legacy(1, "A", "abcdef1", "x" * (board.FOLD_MAX + 10))]))
        self.review(SHA2, at=T0 + 9000, text="Ship.")
        with mock.patch.object(board.errorlog, "warn") as warn:
            self.post(SHA2)
        self.assertEqual(hub.deletes(), [])
        warn.assert_not_called()

    def test_preview_writes_nothing_and_lists_what_would_be_removed(self):
        hub = self.use(Hub([self.legacy(1, "A", "abcdef1", "Fix first. One."), self.legacy(2, "B", "abcdef1", "Ship.")]))
        self.store("sonnet", [{}])
        out = board.preview("o/a", 1)
        self.assertEqual(hub.writes, [])
        self.assertEqual([(s["id"], s["kind"]) for s in out["tidy"]], [(1, "review"), (2, "review")])
        self.assertIsNone(out["board"])
        self.assertIn("Fix first. One.", out["body"])
        self.assertIn("- [ ] **A-F1**", out["body"])
        self.assertEqual(out["archives"], [])


class Size(BoardBase):
    def big(self, n, size, letter="A", sizes=None):
        return [dict(id=10 + i, body=f"<!-- pr-review:{letter} -->\n### Automated review (reviewer {letter})\n_Commit `{i + 1:07x}`_\n\nReview {i}. " + "x" * (sizes[i] if sizes else size),
                     created_at=f"2026-01-{i + 1:02d}T10:00:00Z") for i in range(n)]

    def preview_with(self, sizes):
        self.use(Hub(self.big(len(sizes), 0, sizes=sizes)))
        return board.preview("o/a", 1)["body"]

    def test_just_under_the_limit_keeps_the_latest_review_in_full(self):
        base = len(self.preview_with([100]))
        body = self.preview_with([100 + board.LIMIT - base - 1])
        self.assertEqual(len(body), board.LIMIT - 1)
        self.assertNotIn("(the full review is in the archive comment)", body)
        self.assertEqual(body.count("<details"), 2)

    def test_exactly_at_the_limit_still_fits(self):
        base = len(self.preview_with([100]))
        body = self.preview_with([100 + board.LIMIT - base])
        self.assertEqual(len(body), board.LIMIT)
        self.assertNotIn("(the full review is in the archive comment)", body)

    def test_older_reviews_go_to_the_one_archive_comment_and_the_oldest_keep_only_their_summary_when_it_is_full(self):
        self.use(Hub(self.big(1, 0, sizes=[10])))
        self.assertEqual(board.preview("o/a", 1)["archives"], [], "the latest review stays on the board")
        hub = self.use(Hub(self.big(3, 0, sizes=[30000, 30000, 10])))
        self.assertEqual(len(board.preview("o/a", 1)["archives"]), 2)
        board.publish("o/a", 1)
        body = self.body()
        archives = [c for c in hub.comments if c["body"].startswith(board.ARCHIVE_LOG)]
        self.assertEqual(len(archives), 1)
        self.assertLessEqual(len(body), board.LIMIT)
        self.assertLessEqual(len(archives[0]["body"]), MAX_COMMENT)
        self.assertIn(f"Earlier reviews: [archive]({archives[0]['html_url']})", body)
        self.assertIn("Review 1. ", archives[0]["body"])
        self.assertEqual(archives[0]["body"].count("x" * 30000), 1)
        self.assertIn("commit 0000001", archives[0]["body"])
        self.assertIn("Review 2. ", body)
        self.assertNotIn("Review 1. ", body)
        self.assertEqual(sorted(hub.deletes()), [10, 11, 12])
        self.assertEqual(len(hub.comments), 2)

    def test_a_latest_review_too_long_for_the_board_is_linked_and_kept_in_the_archive(self):
        base = len(self.preview_with([100]))
        hub = self.use(Hub(self.big(1, 0, sizes=[100 + board.LIMIT - base + 1])))
        self.assertEqual(len(board.preview("o/a", 1)["archives"]), 1)
        board.publish("o/a", 1)
        archive = next(c for c in hub.comments if c["body"].startswith(board.ARCHIVE_LOG))
        self.assertLessEqual(len(self.body()), board.LIMIT)
        self.assertIn("(the full review is in the archive comment)", self.body())
        self.assertIn(archive["html_url"], self.body())
        self.assertIn("Review 0. ", archive["body"])

    def test_a_long_history_goes_to_the_archive_and_the_board_keeps_status_and_open_list(self):
        self.use(Hub(self.big(8, 20000)))
        self.store("sonnet", [{"title": f"Finding {n}", "line": n} for n in range(1, 6)])
        shown = board.preview("o/a", 1)
        out = shown["body"]
        self.assertLessEqual(len(out), board.LIMIT)
        self.assertIn("**Commit** `0000008`", out)
        for n in range(1, 6):
            self.assertIn(f"- [ ] **A-F{n}** (high) Finding {n}", out)
        self.assertEqual(len(shown["archives"]), 7)
        self.assertIn("Earlier reviews: [archive](", out)
        self.assertEqual(out.count("<details><summary>Reviewer"), 1)
        self.assertIn("Review 7. ", out)

    def test_resolved_lines_shrink_before_the_latest_review_is_linked(self):
        self.use(Hub(self.big(1, 100)))
        rows = [{"title": f"Done {n}", "line": n, "status": "resolved", "fixed": {"sha": SHA, "reason": "r" * 300, "at": T0}} for n in range(1, 200)]
        self.store("sonnet", rows)
        ctx = board.gather("o/a", 1)
        full = board.render(ctx, {"rd": 0, "details": True, "latest": []})
        body, st = board.fit(ctx)
        self.assertGreater(len(full), board.LIMIT)
        self.assertEqual((st["rd"], st["latest"]), (1, []))
        self.assertLessEqual(len(body), board.LIMIT)
        self.assertIn("- [x] **A-F1** (high) Done 1 (`a.py:1`)\n", body)

    def test_one_line_degrades_all_the_way_and_nothing_silent_is_lost(self):
        self.use(Hub(self.big(1, 100)))
        rows = [{"title": f"Done {n} " + "t" * 200, "line": n, "status": "resolved", "fixed": {"sha": SHA, "reason": "r", "at": T0}} for n in range(1, 400)]
        self.store("sonnet", rows + [{"title": "Still open", "line": 1}])
        body, st = board.fit(board.gather("o/a", 1))
        self.assertLessEqual(len(body), board.LIMIT)
        self.assertEqual(st["rd"], 2)
        self.assertIn("Resolved: A-F1, A-F2", body)
        self.assertIn("- [ ] **A-F400** (high) Still open", body)
        self.assertIn("**Findings** 1 open, 399 resolved", body)

    def test_reviews_made_under_the_board_go_to_the_one_archive_comment(self):
        hub = self.use(Hub())
        self.store("sonnet", [{}])
        for i, sha in enumerate((SHA, SHA2, SHA3)):
            self.review(sha, text=f"Fix first. Review number {i}. " + "y" * 25000, at=T0 + i * 100)
            self.post(sha)
        body = self.body()
        self.assertLessEqual(len(body), board.LIMIT)
        archives = [c for c in hub.comments if c["body"].startswith(board.ARCHIVE_LOG)]
        self.assertEqual(len(archives), 1)
        self.assertIn("Review number 0. ", archives[0]["body"])
        self.assertLess(archives[0]["body"].index("Review number 1. "), archives[0]["body"].index("Review number 0. "))
        self.assertIn(archives[0]["html_url"], body)
        self.assertNotIn("Review number 0. ", body)
        self.assertIn("Review number 2. ", body)
        before = len(hub.comments)
        board.publish("o/a", 1)
        self.assertEqual(len(hub.comments), before)
        self.assertEqual(len(hub.boards()), 1)

    def test_a_review_longer_than_a_comment_is_archived_within_the_limit(self):
        hub = self.use(Hub())
        self.store("sonnet", [{}])
        self.review(SHA, text="Fix first. " + "a" * 70000)
        self.post(SHA)
        self.assertTrue(hub.comments)
        for c in hub.comments:
            self.assertLessEqual(len(c["body"]), MAX_COMMENT)
        self.assertEqual(len([c for c in hub.comments if c["body"].startswith(board.ARCHIVE_LOG)]), 1)

    def test_the_hard_limit_is_a_visible_truncation_never_a_silent_cut(self):
        self.use(Hub(self.big(1, 100)))
        self.store("sonnet", [{"title": f"Open {n} " + "t" * 150, "line": n} for n in range(1, 500)])
        body, st = board.fit(board.gather("o/a", 1))
        self.assertLessEqual(len(body), board.LIMIT)
        self.assertTrue(body.endswith("_(review truncated)_"))
        self.assertTrue(body.startswith(board.MARKER))


class Settings(BoardBase):
    def test_board_is_the_default_and_separate_posts_a_comment_per_review(self):
        self.assertEqual(pr.load_settings()["comment_style"], "board")
        with self.assertRaises(ValueError):
            pr.update_settings({"comment_style": "one"})
        pr.update_settings({"comment_style": "separate"})
        hub = self.use(Hub())
        self.review(SHA, "sonnet")
        self.review(SHA, "opus")
        self.post(SHA, "sonnet")
        self.post(SHA, "opus")
        self.assertEqual(len(hub.comments), 2)
        self.assertTrue(hub.comments[0]["body"].startswith(slot_marker("sonnet")))
        self.assertEqual(hub.boards(), [])

    def test_edit_in_place_still_works_for_separate_comments(self):
        pr.update_settings({"comment_style": "separate", "edit_comment_in_place": True})
        hub = self.use(Hub())
        self.review(SHA)
        self.post(SHA)
        self.review(SHA2, text="Newer", followup={"since": SHA, "new": []})
        self.post(SHA2)
        self.assertEqual(len(hub.comments), 1)
        self.assertIn("Newer", hub.comments[0]["body"])


class Boxes(BoardBase):
    def test_sync_updates_the_boxes_of_the_board(self):
        hub = self.use(Hub())
        self.store("sonnet", [{}])
        self.review(SHA)
        self.post(SHA)
        self.assertIn("- [ ] **A-F1**", self.body())
        store = fd.load("o/a", 1, "sonnet")
        store["findings"][0].update(status="resolved", fixed={"sha": SHA2, "reason": "guard added", "at": T0 + 10})
        fd.save("o/a", 1, "sonnet", store)
        with mock.patch.object(pr, "configured", lambda: {"github": True, "claude": True, "opencode": False}):
            self.assertTrue(checklist.sync("o/a", 1, "sonnet"))
        self.assertIn("- [x] **A-F1**", self.body())
        self.assertNotIn("- [ ] **A-F1**", self.body())
        self.assertEqual(len(hub.boards()), 1)

    def test_dismissing_a_finding_moves_it_to_the_dismissed_list(self):
        self.use(Hub())
        self.store("sonnet", [{}])
        self.review(SHA)
        self.post(SHA)
        with mock.patch.object(pr, "REPOS", ["o/a"]), mock.patch.object(pr, "configured", lambda: {"github": True, "claude": True, "opencode": False}), \
                mock.patch.object(pr.ready, "soon"):
            pr.handle_finding({"repo": "o/a", "number": 1, "model": "sonnet", "id": "F1", "status": "dismissed", "reason": "not real", "_user": "nomad"})
        body = self.body()
        self.assertIn("**Findings** 0 open, 0 resolved, 1 dismissed", body)
        self.assertIn("- **A-F1** (high) Null check missing (`a.py:3`) - dismissed: not real", body)

    def test_a_person_unticking_a_ticked_box_reopens_the_finding(self):
        hub = self.use(Hub())
        self.store("sonnet", [{"status": "resolved", "fixed": {"sha": SHA, "reason": "ok", "at": T0}}])
        self.review(SHA)
        self.post(SHA)
        self.assertIn("<!-- board-ticked: A-F1 -->", self.body())
        hub.boards()[0]["body"] = self.body().replace("- [x] **A-F1**", "- [ ] **A-F1**")
        board.publish("o/a", 1)
        self.assertEqual(fd.load("o/a", 1, "sonnet")["findings"][0]["status"], "open")
        self.assertNotIn("fixed", fd.load("o/a", 1, "sonnet")["findings"][0])
        self.assertIn("- [ ] **A-F1**", self.body())
        self.assertIn("**Findings** 1 open, 0 resolved", self.body())

    def test_a_person_ticking_an_open_box_changes_nothing(self):
        hub = self.use(Hub())
        self.store("sonnet", [{}])
        self.review(SHA)
        self.post(SHA)
        hub.boards()[0]["body"] = self.body().replace("- [ ] **A-F1**", "- [x] **A-F1**")
        board.publish("o/a", 1)
        self.assertEqual(fd.load("o/a", 1, "sonnet")["findings"][0]["status"], "open")
        self.assertIn("- [ ] **A-F1**", self.body())

    def test_a_box_the_server_ticked_but_has_not_written_yet_is_not_taken_for_an_untick(self):
        self.use(Hub())
        self.store("sonnet", [{}])
        self.review(SHA)
        self.post(SHA)
        store = fd.load("o/a", 1, "sonnet")
        store["findings"][0].update(status="resolved", fixed={"sha": SHA, "reason": "ok", "at": T0})
        fd.save("o/a", 1, "sonnet", store)
        board.publish("o/a", 1)
        self.assertEqual(fd.load("o/a", 1, "sonnet")["findings"][0]["status"], "resolved")
        self.assertIn("- [x] **A-F1**", self.body())

    def test_a_reviewers_own_resolved_does_not_tick_the_box(self):
        self.use(Hub())
        self.store("sonnet", [{"status": "resolved"}])
        self.review(SHA)
        self.post(SHA)
        body = self.body()
        self.assertIn("- [ ] **A-F1** (high) Null check missing (`a.py:3`) _Awaiting confirmation._", body)
        self.assertIn("**Findings** 1 open, 0 resolved", body)


if __name__ == "__main__":
    unittest.main()


class Hubs:
    """Several pull requests of o/a at once: each request goes to the Hub of its number (a comment edit to the Hub that holds the comment), and a number mapped to an exception raises it."""

    def __init__(self, by_number):
        self.by_number = by_number

    def pick(self, path):
        found = re.search(r"/(?:issues|pulls)/(\d+)", path)
        if found:
            hub = self.by_number[int(found.group(1))]
        else:
            cid = int(path.rsplit("/", 1)[1])
            hub = next(h for h in self.by_number.values() if isinstance(h, Hub) and any(c["id"] == cid for c in h.comments))
        if isinstance(hub, Exception):
            raise hub
        return hub

    def gh(self, path, accept=None):
        return self.pick(path).gh(path, accept) if "/pulls/" in path or "/issues/" in path else Hub().gh(path, accept)

    def gh_write(self, method, path, payload):
        return self.pick(path).gh_write(method, path, payload)


def old_comment(cid, letter, text="Fix first. One."):
    return {"id": cid, "body": f"<!-- pr-review:{letter} -->\n### Automated review (reviewer {letter})\n_Commit `abcdef1`_\n\n{text}",
            "created_at": f"2026-01-0{cid % 9 + 1}T10:00:00Z"}


class MigrateAll(BoardBase):
    def use_many(self, by_number):
        hubs = Hubs(by_number)
        for p in (mock.patch.object(pr, "gh", hubs.gh), mock.patch.object(pr, "gh_write", hubs.gh_write)):
            p.start()
            self.addCleanup(p.stop)
        return hubs

    def refs(self, *numbers):
        return [{"repo": "o/a", "number": n} for n in numbers]

    def test_a_pull_request_with_only_old_review_comments_gets_its_board_without_a_new_review(self):
        old = [old_comment(1, "A"), old_comment(2, "B", "Ship."), old_comment(3, "A", "Fix first. Again.")]
        originals = {c["id"]: c["body"] for c in old}
        hub = self.use(Hub(old))
        out = board.migrate_all(self.refs(1))
        self.assertEqual((out["failed"], out["skipped"], out["stopped"]), ([], [], None))
        self.assertEqual([m["number"] for m in out["migrated"]], [1])
        self.assertEqual(len(hub.boards()), 1)
        self.assertEqual(out["migrated"][0]["url"], hub.boards()[0]["html_url"])
        self.assertEqual(out["tidied"], [{"repo": "o/a", "number": 1, "gate": 0, "review": 3, "stub": 0}])
        for cid, text in originals.items():
            self.assertIn(text, self.body() + self.archive())
        self.assertEqual(len(hub.ids()), 2)

    def test_running_it_again_changes_nothing(self):
        hub = self.use(Hub([old_comment(1, "A"), old_comment(2, "B", "Ship.")]))
        first = board.migrate_all(self.refs(1))
        writes, comments = len(hub.writes), [dict(c) for c in hub.comments]
        again = board.migrate_all(self.refs(1))
        self.assertEqual((len(hub.writes), hub.comments), (writes, comments))
        self.assertEqual((again["migrated"], again["failed"], again["skipped"], again["stopped"]), (first["migrated"], [], [], None))
        self.assertEqual(([t["review"] for t in first["tidied"]], again["tidied"]), ([2], []))

    def test_it_counts_what_it_removed_per_kind_and_leaves_people_and_unmarked_comments(self):
        stub = {"id": 3, "body": stub_of(old_comment(3, "B")["body"], URL.format(150))}
        gate_note = {"id": 4, "body": pr.gate.MARKER + "\nThis pull request was marked ready for review while:\n\n- CI is failing"}
        keep = [{"id": 5, "login": "dev", "body": "<!-- pr-review:A --> pasted by a person"}, {"id": 6, "body": "just a note"}]
        hub = self.use(Hub([old_comment(1, "A"), old_comment(2, "A", "Again."), stub, gate_note] + keep))
        out = board.migrate_all(self.refs(1))
        self.assertEqual(out["tidied"], [{"repo": "o/a", "number": 1, "gate": 1, "review": 2, "stub": 1}])
        self.assertEqual(sorted(hub.deletes()), [1, 2, 3, 4])
        self.assertEqual(hub.ids()[:2], [5, 6])
        self.assertEqual(len(hub.ids()), 4)

    def test_pull_requests_without_review_comments_are_skipped_and_nothing_is_written_for_them(self):
        other = dict(old_comment(5, "A"), login="somebody")
        hubs = self.use_many({1: Hub([old_comment(1, "A")]), 2: Hub(number=2), 3: Hub([other], number=3)})
        out = board.migrate_all(self.refs(1, 2, 3))
        self.assertEqual(([m["number"] for m in out["migrated"]], out["skipped"]), ([1], self.refs(2, 3)))
        self.assertEqual([len(hubs.by_number[n].writes) for n in (2, 3)], [0, 0])

    def test_a_pull_request_with_findings_but_no_review_comment_of_ours_gets_no_board(self):
        hub = self.use(Hub())
        self.store("sonnet", [{}])
        out = board.migrate_all(self.refs(1))
        self.assertEqual((out["migrated"], out["skipped"], hub.writes), ([], self.refs(1), []))

    def test_one_failing_pull_request_is_named_and_the_others_still_migrate(self):
        hubs = self.use_many({1: Hub([old_comment(1, "A")]), 2: Hub([old_comment(2, "A")], number=2), 3: Hub([old_comment(3, "A")], number=3)})
        real = hubs.by_number[2].gh_write

        def broken(method, path, payload):
            raise ValueError("GitHub refused: token ghp_" + "a" * 30)
        hubs.by_number[2].gh_write = broken
        out = board.migrate_all(self.refs(1, 2, 3))
        self.assertEqual([m["number"] for m in out["migrated"]], [1, 3])
        self.assertEqual([f["number"] for f in out["failed"]], [2])
        self.assertNotIn("ghp_" + "a" * 30, out["failed"][0]["error"])
        hubs.by_number[2].gh_write = real
        self.assertEqual([m["number"] for m in board.migrate_all(self.refs(2))["migrated"]], [2])

    def test_a_rate_limit_stops_the_run_and_reads_nothing_more(self):
        hubs = self.use_many({1: Hub([old_comment(1, "A")]), 2: pr.RateLimited("GitHub rate limit reached, calls resume in 30 minutes"),
                              3: Hub([old_comment(3, "A")], number=3)})
        calls = []
        real = hubs.pick

        def spy(path):
            calls.append(path)
            return real(path)
        hubs.pick = spy
        out = board.migrate_all(self.refs(1, 2, 3))
        self.assertEqual(([m["number"] for m in out["migrated"]], out["failed"], out["skipped"]), ([1], [], []))
        self.assertIn("resume in 30 minutes", out["stopped"])
        self.assertFalse([p for p in calls if "/issues/3/" in p])
        self.assertEqual(len(hubs.by_number[3].boards()), 0)


class RateLimitedPosting(BoardBase):
    def test_a_rate_limited_post_writes_nothing_keeps_the_old_comments_and_posts_later(self):
        old = old_comment(1, "A")
        hub = self.use(Hub([old]))
        self.store("sonnet", [{}])
        self.review(SHA2, text="Ship. New review.", at=T0 + 9000)
        real = hub.gh_write

        def limited(method, path, payload):
            raise pr.RateLimited("GitHub rate limit reached, calls resume in 5 minutes")
        with mock.patch.object(pr, "gh_write", limited):
            with self.assertRaises(pr.RateLimited):
                self.post(SHA2)
        self.assertEqual(hub.comments[0]["body"], old["body"])
        self.assertEqual(hub.boards(), [])
        self.assertIsNone(pr.load_review("o/a", 1, SHA2, "sonnet").get("posted"))
        self.assertIn("rate limit", pr.load_review("o/a", 1, SHA2, "sonnet")["post_error"])
        with mock.patch.object(pr, "gh_write", real):
            url = self.post(SHA2)
        self.assertEqual(url, hub.boards()[0]["html_url"])
        self.assertNotIn(1, hub.ids())

    def test_a_rate_limited_read_stops_preview_and_refresh_quietly(self):
        hub = self.use(Hub([old_comment(1, "A")]))

        def limited(path, accept=None):
            raise pr.RateLimited("later")
        with mock.patch.object(pr, "gh", limited):
            with self.assertRaises(pr.RateLimited):
                board.preview("o/a", 1)
            self.assertIsNone(board.refresh("o/a", 1))
        self.assertEqual(hub.writes, [])

    def test_a_rate_limit_during_the_removals_leaves_the_board_and_is_finished_later(self):
        hub = self.use(Hub([old_comment(1, "A"), old_comment(2, "B", "Ship.")]))
        real = hub.gh_write

        def limited_delete(method, path, payload, **kw):
            if method == "DELETE":
                raise pr.RateLimited("later")
            return real(method, path, payload, **kw)
        with mock.patch.object(pr, "gh_write", limited_delete):
            url = board.publish("o/a", 1)
        self.assertEqual(url, hub.boards()[0]["html_url"])
        self.assertEqual(hub.ids()[:2], [1, 2])
        board.publish("o/a", 1)
        self.assertEqual(hub.ids(), [hub.boards()[0]["id"]])

    def test_syncing_the_boxes_never_edits_a_stub(self):
        stub = stub_of(old_comment(1, "A", "Fix first.\n\n### Findings checklist\n- [ ] **A-F1** (high) Null check missing (`a.py:3`)")["body"], URL.format(150))
        hub = self.use(Hub([{"id": 1, "body": stub}]))
        self.store("sonnet", [{}])
        store = fd.load("o/a", 1, "sonnet")
        store["findings"][0].update(status="resolved", fixed={"sha": SHA2, "reason": "guard added", "at": T0 + 10})
        fd.save("o/a", 1, "sonnet", store)
        real = hub.gh_write

        def keep(method, path, payload, **kw):
            if method == "DELETE":
                raise OSError("denied")
            return real(method, path, payload, **kw)
        with mock.patch.object(pr, "configured", lambda: {"github": True, "claude": True, "opencode": False}), mock.patch.object(pr, "gh_write", keep):
            self.assertTrue(checklist.sync("o/a", 1, "sonnet"))
        self.assertEqual(next(c for c in hub.comments if c["id"] == 1)["body"], stub)
        self.assertEqual([p for _, p in hub.patches() if p.endswith("/1")], [])


class MigrateRoute(BoardBase):
    def setUp(self):
        super().setUp()
        for p in (mock.patch.object(pr, "read_secret", lambda name: "sek" if name == "proxy-secret" else ""), mock.patch.object(pr, "ALLOWED_USERS", {"*"}),
                  mock.patch.object(pr, "SETTINGS_OWNERS", {"nomad"}), mock.patch.object(pr, "configured", lambda: {"github": True, "claude": True, "opencode": False}),
                  mock.patch.object(pr, "live_prs", lambda force=True: [{"repo": "o/a", "number": 1}])):
            p.start()
            self.addCleanup(p.stop)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), pr.Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def call(self, user):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1], timeout=30)
        conn.request("POST", "/review/api/migrate-boards", b"{}", {"X-Review-Proxy": "sek", "X-Auth-Request-Preferred-Username": user, "X-Requested-With": "pr-review"})
        resp = conn.getresponse()
        return resp.status, json.loads(resp.read())

    def test_only_the_owner_can_run_it_and_it_returns_what_it_did(self):
        hub = self.use(Hub([old_comment(1, "A")]))
        code, out = self.call("someone")
        self.assertEqual((code, hub.writes), (403, []))
        code, out = self.call("nomad")
        self.assertEqual(code, 200)
        self.assertEqual([m["number"] for m in out["migrated"]], [1])
        self.assertEqual(len(hub.boards()), 1)

    def test_it_is_refused_while_reviews_are_posted_as_separate_comments(self):
        hub = self.use(Hub([old_comment(1, "A")]))
        pr.update_settings({"comment_style": "separate"})
        code, out = self.call("nomad")
        self.assertEqual(code, 400)
        self.assertIn("comment per review", out["error"])
        self.assertEqual(hub.writes, [])
