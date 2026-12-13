import json
import unittest
from unittest import mock

from test_pr_review import Base  # sets REPOS before pr_review is imported
import commands
import gate
import pr_review as pr

PULL = {"repo": "o/a", "number": 5, "title": "Add x", "author": "u", "draft": False, "url": "http://x", "sha": "a" * 40, "branch": "feature", "base": "main",
        "updated": "2999-01-01T00:00:00Z", "labels": []}


def ready(**kw):
    return dict({"draft": False, "title": "Add x", "branch": "feature", "checks": "success", "open_tasks": 0, "empty_body": False, "conflicts": False}, **kw)


class Reasons(unittest.TestCase):
    def test_ready_and_draft_have_no_reasons(self):
        self.assertEqual(gate.reasons(ready()), [])
        self.assertEqual(gate.reasons(ready(draft=True, checks="failure", open_tasks=3)), [])

    def test_each_problem_is_reported(self):
        self.assertEqual(gate.reasons(ready(checks="failure")), ["CI is failing"])
        self.assertEqual(gate.reasons(ready(open_tasks=1)), ["1 task item in the description is not ticked"])
        self.assertEqual(gate.reasons(ready(open_tasks=2))[0][:6], "2 task")
        self.assertEqual(gate.reasons(ready(conflicts=True)), ["it has merge conflicts"])
        self.assertEqual(gate.reasons(ready(empty_body=True)), ["the description is empty"])
        self.assertEqual(len(gate.reasons(ready(checks="failure", conflicts=True))), 2)

    def test_wip_titles_and_branches(self):
        for title in ("WIP: x", "[WIP] x", "(wip) x", "Draft - x", "DO NOT MERGE x", "wip"):
            self.assertTrue(gate.reasons(ready(title=title)), title)
        for title in ("Add wipe command", "Fix draft handling", "Draft handling for imports", "Swipe left"):
            self.assertEqual(gate.reasons(ready(title=title)), [], title)
        self.assertTrue(gate.reasons(ready(branch="user/wip/loader")))
        self.assertEqual(gate.reasons(ready(branch="wipe-cache")), [])

    def test_facts_from_pull_request(self):
        f = gate.facts({"body": "Does x.\n\n- [x] done\n- [ ] not done\n  * [ ] nested\n", "mergeable_state": "dirty"})
        self.assertEqual(f, {"open_tasks": 2, "empty_body": False, "conflicts": True})
        self.assertTrue(gate.facts({})["empty_body"])
        self.assertFalse(gate.facts({"body": "x" * 30, "mergeable_state": "unknown"})["conflicts"])

    def test_only_visible_unchecked_tasks_count(self):
        pad = "Does x and y.\n"
        self.assertEqual(gate.facts({"body": pad + "- [ ] real task\n"})["open_tasks"], 1)
        self.assertEqual(gate.facts({"body": pad + "```md\n- [ ] example task\n```\n- [x] done\n"})["open_tasks"], 0)
        self.assertEqual(gate.facts({"body": pad + "~~~\n- [ ] example task\n~~~\n- [ ] real task\n"})["open_tasks"], 1)
        self.assertEqual(gate.facts({"body": pad + "<!--\n- [ ] hidden task\n-->\n- [x] done\n"})["open_tasks"], 0)
        self.assertEqual(gate.facts({"body": pad + "<!-- - [ ] hidden --> text\n- [ ] real task\n"})["open_tasks"], 1)
        self.assertEqual(gate.facts({"body": pad + "```\n- [ ] a fence that never closes\n"})["open_tasks"], 0)

    def test_fences_require_matching_character_length_and_clean_closing_line(self):
        for marker in ("````", "~~~~~"):
            body = marker + "markdown\n- [ ] example\n" + marker[:3] + "\n- [ ] still example\n"
            body += marker + " not a closer\n- [ ] still fenced\n" + marker + "\n- [ ] real\n"
            self.assertEqual(gate.open_tasks(body), 1)
        self.assertEqual(gate.open_tasks("```\n~~~\n- [ ] hidden\n````\n- [ ] real"), 1)

    def test_indented_examples_are_ignored_but_nested_tasks_remain_visible(self):
        self.assertEqual(gate.open_tasks("Description.\n\n    - [ ] code\n\t- [ ] tab code\n- [ ] real"), 1)
        self.assertEqual(gate.open_tasks("- parent\n    - [ ] nested\n        - [ ] deeper\n\n        code\n- [x] done"), 2)
        self.assertEqual(gate.open_tasks("1. parent\n   - [ ] nested\n\n         - [ ] code\n- [ ] root"), 2)
        self.assertEqual(gate.open_tasks("- parent\n  ````md\n  - [ ] example\n  ```\n  - [ ] still example\n  ````\n  - [ ] real"), 1)

    def test_comments_and_code_blocks_do_not_change_each_others_state(self):
        cases = ["<!--\n````\n- [ ] hidden\n-->\n- [ ] real",
                 "````\n<!--\n```\n- [ ] example\n````\n- [ ] real",
                 "```html <!--\n- [ ] example\n```\n- [ ] real",
                 "    <!--\n    - [ ] code\n- [ ] real",
                 "<!-- ``` -->\n- [ ] real"]
        for body in cases:
            with self.subTest(body=body):
                self.assertEqual(gate.open_tasks(body), 1)

    def test_inline_code_comment_delimiters_do_not_hide_real_tasks(self):
        cases = ["Use `<!--` literally.\n- [ ] real",
                 "Use ``a ` <!-- --> b`` literally.\n- [ ] real",
                 "Use ``a\n` <!-- -->\nb`` literally.\n- [ ] real",
                 "`<!--` and `-->` are examples.\n<!-- hidden task\n- [ ] hidden\n-->\n- [ ] real",
                 "- [ ] real with `<!--` in its text\n- [x] done",
                 "An unmatched ` is literal.\n- [ ] real"]
        for body in cases:
            with self.subTest(body=body):
                self.assertEqual(gate.open_tasks(body), 1)
        self.assertEqual(gate.open_tasks("Example `first\n- [ ] inside span\nlast`\n- [ ] real"), 1)
        self.assertEqual(gate.open_tasks("<!-- ` -->\n- [ ] real\n`"), 1)

    def test_many_inline_spans_use_one_bounded_index_without_suffix_scans(self):
        line = "Literal `<!--` and ``a ` b``. " * 2000
        lines = [line, "- [ ] real", "", "unmatched `", "", "- [ ] second"]
        ends = gate.code_span_ends(lines)
        runs = list(gate.BACKTICKS.finditer(line))
        self.assertLessEqual(len(ends), len(runs))
        self.assertEqual(ends[0, runs[0].start()], (0, runs[1].end()))
        self.assertNotIn((3, len("unmatched ")), ends)
        with mock.patch.object(gate, "code_span_ends", wraps=gate.code_span_ends) as index:
            self.assertEqual(gate.open_tasks("\n".join(lines)), 2)
        index.assert_called_once_with(lines)

    def test_inline_backticks_cannot_consume_a_following_fence(self):
        example = "Use ``` as an example\n```markdown\n- [ ] example\n```\n"
        self.assertEqual(gate.open_tasks(example), 0)
        self.assertEqual(gate.open_tasks(example + "- [ ] real"), 1)
        nested = "- Use ``` as an example\n  ```markdown\n  - [ ] example\n  ```\n  - [ ] real"
        self.assertEqual(gate.open_tasks(nested), 1)

    def test_escaped_backticks_do_not_pair_across_a_hidden_task(self):
        for slashes in (1, 3, 101):
            body = "Use ` as a literal.\n<!-- hidden " + "\\" * slashes + "`\n- [ ] hidden task\n-->\n"
            with self.subTest(slashes=slashes):
                self.assertEqual(gate.open_tasks(body), 0)
                self.assertEqual(gate.open_tasks(body + "- [ ] real"), 1)
                self.assertEqual(gate.code_span_ends(body.splitlines()), {})
        line = "Use `code " + "\\" * 2 + "` normally"
        self.assertEqual(gate.code_span_ends([line])[(0, 4)], (0, line.rindex("`") + 1))

    def test_escaped_first_tick_leaves_a_multitick_delimiter(self):
        body = "Use \\```<!-- literal comment opener`` here.\n- [ ] real"
        ends = gate.code_span_ends(body.splitlines())
        self.assertEqual(ends[(0, len("Use \\`"))], (0, body.index("`` here") + 2))
        self.assertEqual(gate.open_tasks(body), 1)
        self.assertEqual(gate.open_tasks("Use \\```first\n<!-- example\nlast`` here.\n- [ ] real"), 1)


class Enforce(Base):
    def setUp(self):
        super().setUp()
        gate.PR = pr
        self.prs = [dict(PULL)]
        self.meta = {"body": "x" * 30, "node_id": "N1", "mergeable_state": "clean", "draft": False, "title": PULL["title"],
                     "state": "open", "head": {"sha": PULL["sha"], "ref": PULL["branch"]}}
        self.writes = []
        self.ci = "success"
        self.refreshed = []
        self.events = []
        self.graphql = {"data": {"convertPullRequestToDraft": {"pullRequest": {"isDraft": True}}}}

        def fetch_checks(p):
            pr.CHECKS[(p["repo"], p["sha"])] = (0, self.ci)

        def gh_write(method, path, payload, **kwargs):
            self.writes.append((method, path, payload))
            return json.dumps(self.graphql if path == "/graphql" else {}).encode()

        for name, value in (("open_prs", lambda force=False: self.prs), ("configured", lambda: {"github": True, "claude": True}), ("fetch_checks", fetch_checks),
                            ("gh", lambda path, accept=None: json.dumps(self.events if "/events" in path else self.meta).encode()), ("gh_write", gh_write)):
            patcher = mock.patch.object(pr, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = mock.patch.object(pr.board, "refresh", lambda repo, number, create=False: self.refreshed.append((repo, number, create)))
        patcher.start()
        self.addCleanup(patcher.stop)
        pr.update_settings({"enforce_draft": True})

    def reviewed_draft(self, reviewed_base="c" * 40):
        commands.install(pr)
        pr.pacing.SEEN.clear()
        draft = dict(PULL, draft=True, base_sha="c" * 40)
        self.meta.update(draft=True, base={"sha": "c" * 40, "ref": "main"}, additions=1, deletions=1, changed_files=1)
        self.graphql = {"data": {"markPullRequestReadyForReview": {"pullRequest": {"isDraft": False}}}}
        pr.save_review("o/a", 5, PULL["sha"], "sonnet", {"state": "done", "model": "sonnet", "finished": 1, "findings_listed": True,
                                                          "base": "main", "base_sha": reviewed_base})
        return draft

    def test_a_draft_reviewed_by_hand_with_nothing_open_is_marked_ready_once(self):
        self.prs = [self.reviewed_draft()]
        gate.enforce_cycle()
        gate.enforce_cycle()
        self.assertEqual([w[2]["query"].count("markPullRequestReadyForReview") > 0 for w in self.writes], [True])
        self.meta["draft"] = False  # GitHub now says it is ready, though the cached list can still say draft
        pr.pacing.SEEN.clear()
        gate.enforce_cycle()
        self.assertEqual(len(self.writes), 1)

    def test_a_review_of_another_base_does_not_mark_a_draft_ready(self):
        self.prs = [self.reviewed_draft(reviewed_base="e" * 40)]
        gate.enforce_cycle()
        gate.enforce_cycle()
        self.assertEqual(self.writes, [])

    def test_a_pull_request_someone_made_a_draft_again_stays_a_draft(self):
        self.prs = [self.reviewed_draft()]
        self.events = [{"event": "convert_to_draft", "actor": {"login": "someone"}}]
        gate.enforce_cycle()
        gate.enforce_cycle()
        self.assertEqual(self.writes, [])

    def test_only_a_move_the_gate_still_tracks_does_not_count_as_made_by_hand(self):
        self.assertFalse(gate.drafted_by_hand("o/a", 5))
        self.events = [{"event": "convert_to_draft", "actor": {"login": "review[bot]"}}]
        with mock.patch.object(pr, "is_mine", lambda login: login == "review[bot]"):
            self.assertTrue(gate.drafted_by_hand("o/a", 5))
            pr.write_json(gate.state_file(), {"draft_moves": {"o/a#5": {}}})
            self.assertFalse(gate.drafted_by_hand("o/a", 5))
            self.events.append({"event": "convert_to_draft", "actor": {"login": "someone"}})
            self.assertTrue(gate.drafted_by_hand("o/a", 5))

    def test_marking_it_ready_again_by_hand_is_still_checked_by_the_gate(self):
        draft = self.reviewed_draft()
        self.prs = [dict(draft, draft=False)]
        gate.enforce_cycle()
        self.prs = [draft]
        self.events = [{"event": "convert_to_draft", "actor": {"login": "someone"}}]
        gate.enforce_cycle()
        self.prs = [dict(draft, draft=False)]
        self.meta.update(draft=False, body="Work left.\n- [ ] finish")
        self.graphql = {"data": {"convertPullRequestToDraft": {"pullRequest": {"isDraft": True}}}}
        self.assertEqual(gate.enforce_cycle(), 1)

    def test_off_does_nothing_and_forgets_state(self):
        pr.update_settings({"enforce_draft": False})
        self.assertEqual(gate.enforce_cycle(), 0)
        self.assertFalse(gate.state_file().exists())

    def test_code_examples_do_not_convert_a_newly_ready_pr_to_draft(self):
        self.prs = []
        gate.enforce_cycle()
        self.prs = [dict(PULL)]
        self.meta["body"] = "Examples for the documentation.\n\n````markdown\n```\n- [ ] example\n````\n\n    - [ ] indented example"
        self.assertEqual(gate.enforce_cycle(), 0)
        self.assertEqual(self.writes, [])

    def test_a_real_nested_task_still_converts_a_newly_ready_pr_to_draft(self):
        self.prs = []
        gate.enforce_cycle()
        self.prs = [dict(PULL)]
        self.meta["body"] = "Work needed before review.\n\n- parent\n    - [ ] real nested task"
        self.assertEqual(gate.enforce_cycle(), 1)
        self.assertEqual([write[1] for write in self.writes], ["/graphql"])

    def test_inline_comment_example_does_not_hide_a_task_from_enforcement(self):
        self.prs = []
        gate.enforce_cycle()
        self.prs = [dict(PULL)]
        self.meta["body"] = "Document the literal `<!--` delimiter.\n- [ ] finish implementation"
        self.assertEqual(gate.enforce_cycle(), 1)
        self.assertEqual([write[1] for write in self.writes], ["/graphql"])

    def test_unmatched_prose_backticks_do_not_expose_fenced_example_tasks(self):
        self.prs = []
        gate.enforce_cycle()
        self.prs = [dict(PULL)]
        self.meta["body"] = "Use ``` as an example\n```markdown\n- [ ] example\n```\n"
        self.assertEqual(gate.enforce_cycle(), 0)
        self.assertEqual(self.writes, [])

    def test_first_cycle_only_records_what_is_already_ready(self):
        self.ci = "failure"
        self.assertEqual(gate.enforce_cycle(), 0)
        self.assertEqual(self.writes, [])
        self.assertEqual(json.loads(gate.state_file().read_text())["ready"], ["o/a#5"])

    def test_newly_ready_pr_that_fails_goes_back_to_draft_once_and_says_so_on_the_board_not_in_a_comment(self):
        self.prs = []
        gate.enforce_cycle()
        self.prs, self.ci = [dict(PULL)], "failure"
        self.assertEqual(gate.enforce_cycle(), 1)
        self.assertEqual([w[1] for w in self.writes], ["/graphql"])
        self.assertEqual(self.writes[0][2]["variables"], {"id": "N1"})
        self.assertEqual(self.refreshed, [("o/a", 5, True)])
        note = gate.draft_note("o/a", 5)
        self.assertEqual((note["reasons"], note["at"] > 0), (["CI is failing"], True))
        draft = dict(PULL, draft=True)
        self.assertEqual(gate.draft_details([draft])[0]["draft_reasons"], ["CI is failing"])
        self.prs = []
        gate.enforce_cycle()
        self.prs = [dict(PULL)]
        self.assertEqual((gate.enforce_cycle(), len(self.writes)), (0, 1))

    def test_the_board_is_only_made_in_the_board_comment_style(self):
        pr.update_settings({"comment_style": "separate"})
        self.prs = []
        gate.enforce_cycle()
        self.prs, self.ci = [dict(PULL)], "failure"
        gate.enforce_cycle()
        self.assertEqual(self.refreshed, [("o/a", 5, False)])

    def test_the_board_is_refreshed_when_the_pull_request_leaves_draft(self):
        self.prs = []
        gate.enforce_cycle()
        self.prs, self.ci = [dict(PULL)], "failure"
        gate.enforce_cycle()
        self.prs = [dict(PULL, draft=True)]
        gate.enforce_cycle()
        self.assertEqual(self.refreshed, [("o/a", 5, True)])
        self.prs, self.ci = [dict(PULL)], "success"
        gate.enforce_cycle()
        self.assertEqual(self.refreshed, [("o/a", 5, True), ("o/a", 5, False)])
        self.assertIsNone(gate.draft_note("o/a", 5))
        gate.enforce_cycle()
        self.assertEqual(len(self.refreshed), 2)

    def test_a_draft_the_gate_made_goes_back_to_ready_once_its_reasons_clear(self):
        self.prs = []
        gate.enforce_cycle()
        self.prs, self.ci = [dict(PULL)], "failure"
        gate.enforce_cycle()
        self.prs, self.meta["draft"], self.ci = [dict(PULL, draft=True)], True, "pending"
        gate.enforce_cycle()
        self.assertEqual(len(self.writes), 1)
        self.ci, self.graphql = "success", {"data": {"markPullRequestReadyForReview": {"pullRequest": {"isDraft": False}}}}
        gate.enforce_cycle()
        self.assertEqual(len(self.writes), 2)
        self.assertIn("markPullRequestReadyForReview", self.writes[-1][2]["query"])
        self.assertIsNone(gate.draft_note("o/a", 5))
        self.assertEqual(self.refreshed[-1], ("o/a", 5, False))
        self.prs, self.meta["draft"] = [dict(PULL)], False
        gate.enforce_cycle()
        self.assertEqual(len(self.writes), 2)

    def test_a_draft_the_gate_did_not_make_stays_a_draft(self):
        self.prs = []
        gate.enforce_cycle()
        self.prs, self.meta["draft"] = [dict(PULL, draft=True)], True
        gate.enforce_cycle()
        self.assertEqual(self.writes, [])

    def test_ready_again_but_failing_again_keeps_the_note_with_the_new_reasons(self):
        self.prs = []
        gate.enforce_cycle()
        self.prs, self.ci = [dict(PULL)], "failure"
        gate.enforce_cycle()
        self.prs = [dict(PULL, draft=True)]
        gate.enforce_cycle()
        self.prs, self.meta = [dict(PULL, sha="b" * 40)], dict(self.meta, body="", head=dict(self.meta["head"], sha="b" * 40))
        self.assertEqual(gate.enforce_cycle(), 1)
        self.assertEqual(gate.draft_note("o/a", 5)["reasons"], ["CI is failing", "the description is empty"])
        self.assertNotIn(("o/a", 5, False), self.refreshed)

    def test_the_reasons_outlive_a_push_to_the_draft_and_go_when_it_is_ready_again(self):
        self.prs = []
        gate.enforce_cycle()
        self.prs, self.ci = [dict(PULL)], "failure"
        gate.enforce_cycle()
        pushed = dict(PULL, draft=True, sha="b" * 40)
        self.prs = [pushed]
        gate.enforce_cycle()
        self.assertEqual(gate.draft_details([pushed])[0]["draft_reasons"], ["CI is failing"])
        self.prs, self.ci = [dict(pushed, draft=False)], "success"
        self.meta["head"]["sha"] = "b" * 40
        self.assertEqual(gate.enforce_cycle(), 0)
        self.assertEqual(gate.draft_details([pushed])[0]["draft_reasons"], [])

    def test_draft_move_reasons_survive_push_and_enforcement_toggle(self):
        self.prs = []
        gate.enforce_cycle()
        self.prs, self.ci = [dict(PULL)], "failure"
        self.assertEqual(gate.enforce_cycle(), 1)
        pushed = dict(PULL, draft=True, sha="b" * 40)
        self.prs = [pushed]
        gate.enforce_cycle()
        pr.update_settings({"enforce_draft": False})
        self.assertEqual(gate.enforce_cycle(), 0)
        self.assertEqual(gate.draft_details([pushed])[0]["draft_reasons"], ["CI is failing"])
        pr.update_settings({"enforce_draft": True})
        with mock.patch.dict(pr.PRS, {"limited": {"o/a"}}):
            self.prs = []
            self.assertEqual(gate.enforce_cycle(), 0)
            self.assertEqual(gate.draft_details([pushed])[0]["draft_reasons"], ["CI is failing"])
        self.prs = [pushed]
        self.assertEqual(gate.enforce_cycle(), 0)
        self.assertEqual(gate.draft_details([pushed])[0]["draft_reasons"], ["CI is failing"])
        self.assertEqual(len(self.writes), 1)

    def test_new_commit_is_checked_again(self):
        self.prs, self.ci = [], "failure"
        gate.enforce_cycle()
        self.prs = [dict(PULL)]
        gate.enforce_cycle()
        self.prs = []
        gate.enforce_cycle()
        self.prs = [dict(PULL, sha="b" * 40)]
        self.meta["head"]["sha"] = "b" * 40
        self.assertEqual(gate.enforce_cycle(), 1)

    def test_ready_pr_whose_ci_fails_later_goes_back_to_draft(self):
        gate.enforce_cycle()
        self.assertEqual(gate.enforce_cycle(), 0)
        pr.CHECKS[(PULL["repo"], PULL["sha"])] = (0, "failure")
        self.ci = "failure"
        self.assertEqual(gate.enforce_cycle(), 1)
        self.assertEqual(gate.enforce_cycle(), 0)

    def test_ready_pr_that_passes_and_bot_prs_are_left_alone(self):
        self.prs = []
        gate.enforce_cycle()
        self.prs = [dict(PULL), dict(PULL, number=6, author="dependabot[bot]", title="WIP")]
        self.assertEqual((gate.enforce_cycle(), self.writes), (0, []))

    def test_failed_conversion_is_retried_and_not_recorded(self):
        self.prs = []
        gate.enforce_cycle()
        self.prs, self.ci = [dict(PULL)], "failure"
        self.graphql = {"errors": [{"message": "no"}]}
        self.assertEqual(gate.enforce_cycle(), 0)
        self.graphql = {"data": {"convertPullRequestToDraft": {"pullRequest": {"isDraft": True}}}}
        self.assertEqual(gate.enforce_cycle(), 1)

    def test_one_detail_error_does_not_block_later_pull_requests(self):
        self.prs = []
        gate.enforce_cycle()
        self.prs, self.ci = [dict(PULL), dict(PULL, number=6, sha="b" * 40)], "failure"
        def gh(path, accept=None):
            if path.endswith("/pulls/5"):
                raise OSError("transient detail failure")
            return json.dumps(dict(self.meta, head=dict(self.meta["head"], sha="b" * 40))).encode()

        with mock.patch.object(pr, "gh", gh):
            self.assertEqual(gate.enforce_cycle(), 1)
        self.assertEqual([w[1] for w in self.writes], ["/graphql"])
        self.assertEqual(self.refreshed, [("o/a", 6, True)])

    def test_changed_head_between_reads_skips_conversion_and_retries(self):
        self.prs = []
        gate.enforce_cycle()
        self.prs, self.ci = [dict(PULL)], "failure"
        reads = 0

        def gh(path, accept=None):
            nonlocal reads
            if path.endswith("/pulls/5"):
                reads += 1
                meta = dict(self.meta)
                meta["head"] = dict(self.meta["head"], sha="b" * 40) if reads == 2 else self.meta["head"]
                return json.dumps(meta).encode()
            return json.dumps({}).encode()

        with mock.patch.object(pr, "gh", gh):
            self.assertEqual(gate.enforce_cycle(), 0)
        self.assertEqual(self.writes, [])
        self.assertEqual(json.loads(gate.state_file().read_text())["ready"], [])
        with mock.patch.object(pr, "gh", lambda path, accept=None: json.dumps(self.meta).encode()):
            self.assertEqual(gate.enforce_cycle(), 1)

    def test_description_edit_with_same_facts_skips_conversion_and_retries(self):
        self.prs = []
        gate.enforce_cycle()
        self.prs, self.ci = [dict(PULL)], "failure"
        reads = 0

        def gh(path, accept=None):
            nonlocal reads
            if path.endswith("/pulls/5"):
                reads += 1
                meta = dict(self.meta, body="y" * 30) if reads == 2 else self.meta
                return json.dumps(meta).encode()
            return json.dumps({}).encode()

        with mock.patch.object(pr, "gh", gh):
            self.assertEqual(gate.enforce_cycle(), 0)
        self.assertEqual(self.writes, [])
        self.assertEqual(json.loads(gate.state_file().read_text())["ready"], [])
        with mock.patch.object(pr, "gh", lambda path, accept=None: json.dumps(self.meta).encode()):
            self.assertEqual(gate.enforce_cycle(), 1)

    def events_gh(self, events):
        def gh(path, accept=None):
            if "/issues/5/events" in path:
                if isinstance(events, Exception):
                    raise events
                return json.dumps(events).encode()
            return json.dumps(self.meta).encode()
        return gh

    def test_a_pull_request_marked_ready_again_between_polls_is_checked_again(self):
        self.ci = "failure"
        self.prs = [dict(PULL, updated="2026-11-25T10:00:00Z")]
        gate.enforce_cycle()
        events = [{"event": "ready_for_review", "created_at": "2026-11-25T09:00:00Z"}]
        with mock.patch.object(pr, "gh", self.events_gh(events)):
            self.prs = [dict(PULL, updated="2026-11-25T10:05:00Z")]
            self.assertEqual((gate.enforce_cycle(), self.writes), (0, []), "a comment is not a new ready transition")
            events += [{"event": "convert_to_draft", "created_at": "2026-11-25T10:10:00Z"}, {"event": "ready_for_review", "created_at": "2026-11-25T10:11:00Z"}]
            self.prs = [dict(PULL, updated="2026-11-25T10:11:00Z")]
            self.assertEqual(gate.enforce_cycle(), 1)
        self.assertEqual([w[1] for w in self.writes], ["/graphql"])

    def test_an_unreadable_event_list_is_retried_next_cycle(self):
        self.ci = "failure"
        self.prs = [dict(PULL, updated="2026-11-25T10:00:00Z")]
        gate.enforce_cycle()
        self.prs = [dict(PULL, updated="2026-11-25T10:11:00Z")]
        with mock.patch.object(pr, "gh", self.events_gh(OSError("events down"))):
            self.assertEqual(gate.enforce_cycle(), 0)
        again = [{"event": "ready_for_review", "created_at": "2026-11-25T10:11:00Z"}]
        with mock.patch.object(pr, "gh", self.events_gh(again)):
            self.assertEqual(gate.enforce_cycle(), 1)

    def test_closed_pr_skips_conversion(self):
        self.prs = []
        gate.enforce_cycle()
        self.prs, self.ci = [dict(PULL)], "failure"
        reads = 0

        def gh(path, accept=None):
            nonlocal reads
            if path.endswith("/pulls/5"):
                reads += 1
                return json.dumps(dict(self.meta, state="closed") if reads == 2 else self.meta).encode()
            return json.dumps({}).encode()

        with mock.patch.object(pr, "gh", gh):
            self.assertEqual(gate.enforce_cycle(), 0)
        self.assertEqual(self.writes, [])
        self.assertEqual(json.loads(gate.state_file().read_text())["ready"], [])

    def test_a_refused_conversion_is_tried_once_per_commit(self):
        self.prs = []
        gate.enforce_cycle()
        self.prs, self.ci = [dict(PULL)], "failure"
        self.graphql = {"errors": [{"type": "FORBIDDEN", "message": "Resource not accessible by personal access token"}]}
        self.assertEqual(gate.enforce_cycle(), 0)
        self.assertEqual(len(self.writes), 1)
        self.prs = []
        gate.enforce_cycle()
        self.prs = [dict(PULL)]
        self.assertEqual((gate.enforce_cycle(), len(self.writes)), (0, 1))
        self.prs = []
        gate.enforce_cycle()
        self.prs = [dict(PULL, sha="b" * 40)]
        self.meta["head"]["sha"] = "b" * 40
        gate.enforce_cycle()
        self.assertEqual(len(self.writes), 2)

    def test_prs_past_the_per_cycle_cap_are_checked_next_cycle(self):
        self.prs = []
        gate.enforce_cycle()
        self.prs, self.ci = [dict(PULL, number=n) for n in range(1, 9)], "failure"
        self.assertEqual(gate.enforce_cycle(), gate.PER_CYCLE)
        self.assertEqual(gate.enforce_cycle(), 8 - gate.PER_CYCLE)

    def test_pending_ci_is_checked_again_until_it_finishes(self):
        self.prs = []
        gate.enforce_cycle()
        self.prs, self.ci = [dict(PULL)], "pending"
        self.assertEqual(gate.enforce_cycle(), 0)
        self.ci = "failure"
        self.assertEqual(gate.enforce_cycle(), 1)

    def test_passing_pr_is_not_checked_again(self):
        self.prs = []
        gate.enforce_cycle()
        self.prs = [dict(PULL)]
        gate.enforce_cycle()
        self.ci = "failure"
        self.assertEqual(gate.enforce_cycle(), 0)

    def test_unknown_merge_state_is_checked_again(self):
        self.prs = []
        gate.enforce_cycle()
        self.prs, self.meta = [dict(PULL)], dict(self.meta, mergeable_state="unknown")
        self.assertEqual(gate.enforce_cycle(), 0)
        self.meta = dict(self.meta, mergeable_state="dirty")
        self.assertEqual(gate.enforce_cycle(), 1)
        self.assertEqual(gate.draft_note("o/a", 5)["reasons"], ["it has merge conflicts"])

    def test_repo_that_fails_to_load_keeps_its_known_prs(self):
        self.prs = []
        gate.enforce_cycle()
        self.prs = [dict(PULL)]
        gate.enforce_cycle()
        self.prs = []
        with mock.patch.dict(pr.PRS, {"errors": {"o/a": "HTTP Error 502"}}):
            gate.enforce_cycle()
        self.prs, self.ci = [dict(PULL)], "failure"
        self.assertEqual((gate.enforce_cycle(), self.writes), (0, []))

    def test_first_cycle_waits_until_every_repo_loads(self):
        with mock.patch.dict(pr.PRS, {"errors": {"o/b": "HTTP Error 404"}}):
            gate.enforce_cycle()
        self.assertFalse(gate.state_file().exists())


class Status(Base):
    def test_status_for(self):
        self.assertEqual(gate.status_for(ready(draft=True))[0], "pending")
        self.assertEqual(gate.status_for(dict(ready(), not_ready=[])), ("success", "Ready for review"))
        state, text = gate.status_for(dict(ready(), not_ready=["CI is failing", "it has merge conflicts"]))
        self.assertEqual((state, text), ("failure", "Not ready: CI is failing; it has merge conflicts"))
        self.assertLessEqual(len(gate.status_for(dict(ready(), not_ready=["x" * 300]))[1]), 140)

    def test_missing_details_and_ci_are_pending(self):
        row = dict(ready(), not_ready=[])
        self.assertEqual(gate.status_for(dict(row, detail_unknown=True, not_ready=["stale unchecked task"]))[0], "pending")
        self.assertEqual(gate.status_for(dict(row, checks="unknown"))[0], "pending")
        with mock.patch.object(pr, "gh", side_effect=OSError("unavailable")):
            pr.fetch_detail(PULL)
            pr.fetch_checks(PULL)
        self.assertTrue(pr.DETAILS[(PULL["repo"], PULL["number"], PULL["sha"])]["detail_unknown"])
        self.assertEqual(pr.CHECKS[(PULL["repo"], PULL["sha"])][1], "unknown")

    def test_shared_ready_status_uses_most_restrictive_pr_in_either_order(self):
        gate.PR = pr
        failed = dict(PULL, number=5, not_ready=["CI is failing"])
        clean = dict(PULL, number=6, not_ready=[])
        for rows in ([failed, clean], [clean, failed]):
            gate.PUBLISHED.clear()
            posts = []
            with mock.patch.object(pr, "configured", return_value={"github": True}), \
                    mock.patch.object(pr, "open_prs", return_value=rows), mock.patch.object(pr, "enrich", side_effect=lambda x: x), \
                    mock.patch.object(pr, "gh_write", side_effect=lambda m, path, payload, **kw: posts.append(payload) or b"{}"), \
                    mock.patch.object(gate.freshness, "mark_outdated"):
                gate.publish_cycle()
                status = [item for item in posts if item["context"] == gate.STATUS]
                self.assertEqual([item["state"] for item in status], ["pending"])
                posts.clear()
                pr.open_prs.return_value = [clean]
                gate.publish_cycle()
                self.assertEqual([item["state"] for item in posts if item["context"] == gate.STATUS], ["success"])

    def test_commit_statuses_become_runs_and_skip_our_own(self):
        items = [{"context": "public-ci/native-ci", "state": "success"}, {"context": "public-ci/web", "state": "pending"}, {"context": "x", "state": "error"},
                 {"context": gate.STATUS, "state": "failure"}]
        runs = gate.runs_from("statuses", items)
        self.assertEqual([r["name"] for r in runs], ["public-ci/native-ci", "public-ci/web", "x"])
        self.assertEqual(pr.checks_state(runs), "failure")
        self.assertEqual(pr.checks_state(runs[:2]), "pending")
        self.assertEqual(pr.checks_state(runs[:1]), "success")
        self.assertEqual(gate.runs_from("check_runs", [1]), [1])

    def test_an_export_waiting_for_a_base_merge_commit_is_not_running_ci(self):
        wait = {"context": "public-ci/export", "state": "pending", "description": "waiting for a merge commit on the current base; earlier public results are for an older base"}
        passed = {"context": "public-ci/setup-ci", "state": "success", "description": "passed"}
        building = {"context": "public-ci/ui-tests", "state": "pending", "description": "Building on GitHub-hosted runners"}
        self.assertEqual(pr.checks_state(gate.runs_from("statuses", [passed, wait])), "unknown")
        self.assertEqual(pr.checks_state(gate.runs_from("statuses", [wait])), "unknown")
        self.assertEqual(pr.checks_state(gate.runs_from("statuses", [passed, wait, building])), "pending")
        self.assertEqual(pr.checks_state(gate.runs_from("statuses", [wait, {"context": "x", "state": "failure", "description": ""}])), "failure")
        self.assertEqual(pr.checks_state(gate.runs_from("statuses", [passed, dict(wait, description="Building on GitHub-hosted runners")])), "pending")
        self.assertEqual(pr.checks_state(gate.runs_from("statuses", [passed, dict(wait, state="success")])), "success")

    def test_an_export_conflicting_with_base_is_not_a_ci_failure(self):
        conflict = {"context": "public-ci/export", "state": "failure", "description": "conflicts with the base: no merge commit"}
        passed = {"context": "public-ci/setup-ci", "state": "success", "description": "passed"}
        real_fail = {"context": "public-ci/opencw-game-compile", "state": "failure", "description": "failed"}
        runs = gate.runs_from("statuses", [passed, conflict])
        self.assertEqual(pr.checks_state(runs), "unknown")
        self.assertEqual(pr.checks_unknown_reason(runs), "base_conflict")
        self.assertEqual(pr.checks_state(gate.runs_from("statuses", [conflict])), "unknown")
        self.assertEqual(pr.checks_state(gate.runs_from("statuses", [passed, conflict, real_fail])), "failure")
        self.assertEqual(pr.checks_state(gate.runs_from("statuses", [passed, dict(conflict, description="export failed")])), "failure")
        verdict = pr.ready.evaluate(dict(PULL, checks="unknown", checks_reason="base_conflict", conflicts=True), "none")
        self.assertEqual(verdict["state"], "not_ready")
        self.assertIn("merge conflicts", verdict["why"])

    def test_a_cancelled_check_is_not_a_failure(self):
        ok, cancelled = {"status": "completed", "conclusion": "success"}, {"status": "completed", "conclusion": "cancelled"}
        self.assertEqual(pr.checks_state([ok, cancelled]), "success")
        self.assertEqual(pr.checks_state([cancelled]), "unknown")
        self.assertEqual(pr.checks_state([cancelled, {"status": "completed", "conclusion": "failure"}]), "failure")
        self.assertEqual(pr.checks_state([cancelled, {"status": "in_progress", "conclusion": None}]), "pending")

    def test_checks_combine_statuses_and_check_runs(self):
        def gh(path, accept=None):
            if "/check-suites" in path:
                return json.dumps({"total_count": 0}).encode()
            if "/status" in path:
                return json.dumps({"statuses": [{"context": "public-ci/a", "state": "success"}, {"context": "pr-review/reviewed", "state": "pending"}]}).encode()
            if "/check-runs" in path:
                return json.dumps({"check_runs": [{"name": "tests", "status": "completed", "conclusion": "failure"}]}).encode()
            return json.dumps({"workflow_runs": []}).encode()
        with mock.patch.object(pr, "gh", gh):
            pr.fetch_checks(PULL)
            self.assertEqual(pr.CHECKS[(PULL["repo"], PULL["sha"])][1], "failure")
            self.assertIn("tests: failure", pr.ci_summary("o/a", PULL["sha"]))
            self.assertNotIn("pr-review/reviewed", pr.ci_summary("o/a", PULL["sha"]))

    def test_publish_posts_once_per_change_and_stops_without_permission(self):
        gate.PR = pr
        gate.PUBLISHED.clear()
        self.addCleanup(gate.PUBLISHED.clear)
        posts, rows = [], [dict(PULL, not_ready=[], draft=False), dict(PULL, number=6, sha="b" * 40, draft=True, not_ready=[])]
        for name, value in (("open_prs", lambda force=False: rows), ("enrich", lambda prs: prs), ("configured", lambda: {"github": True, "claude": True}),
                            ("gh_write", lambda m, path, payload, **kw: posts.append((path, payload["state"])) or b"{}")):
            patcher = mock.patch.object(pr, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.assertEqual(gate.publish_cycle(), 3)
        self.assertEqual(sorted(p[1] for p in posts), ["pending", "pending", "success"])
        self.assertEqual(gate.publish_cycle(), 0)
        rows[0]["not_ready"] = ["CI is failing"]
        self.assertEqual((gate.publish_cycle(), posts[-1][1]), (1, "pending"))
        gate.PUBLISHED.clear()
        import io, urllib.error
        err = urllib.error.HTTPError("u", 403, "Forbidden", {}, io.BytesIO(b""))
        with mock.patch.object(pr, "gh_write", mock.Mock(side_effect=err)) as w:
            self.assertEqual(gate.publish_cycle(), 0)
            self.assertEqual(w.call_count, 1)

    def publish(self, rows, gh_write):
        gate.PR = pr
        gate.PUBLISHED.clear()
        self.addCleanup(gate.PUBLISHED.clear)
        self.outdated = []
        for patcher in (mock.patch.object(pr, "open_prs", lambda force=False: rows), mock.patch.object(pr, "enrich", lambda prs: prs),
                        mock.patch.object(pr, "configured", lambda: {"github": True, "claude": True}), mock.patch.object(pr, "gh_write", gh_write),
                        mock.patch.object(gate.freshness, "mark_outdated", lambda row: self.outdated.append(row["number"])),
                        mock.patch.object(gate.errorlog, "report")):
            patcher.start()
            self.addCleanup(patcher.stop)
        return gate.publish_cycle()

    def test_a_forbidden_repository_does_not_stop_the_others_or_the_outdated_marking(self):
        import io, urllib.error
        rows = [dict(PULL, number=5, not_ready=[]), dict(PULL, number=6, sha="b" * 40, not_ready=[]), dict(PULL, repo="o/b", number=7, sha="c" * 40, not_ready=[])]
        posts = []

        def gh_write(method, path, payload, **kwargs):
            if "/repos/o/a/" in path:
                raise urllib.error.HTTPError(path, 403, "Forbidden", {}, io.BytesIO(b""))
            posts.append((path, payload["context"]))
            return b"{}"
        self.assertEqual(self.publish(rows, gh_write), 2)
        self.assertEqual(posts, [("/repos/o/b/statuses/" + "c" * 40, gate.STATUS), ("/repos/o/b/statuses/" + "c" * 40, gate.freshness.STATUS)])
        self.assertEqual(self.outdated, [5, 6, 7])

    def test_a_timeout_on_one_write_does_not_end_the_cycle_and_is_retried(self):
        rows = [dict(PULL, number=5, not_ready=[]), dict(PULL, number=6, sha="b" * 40, not_ready=[])]
        calls, slow = [], [True]

        def gh_write(method, path, payload, **kwargs):
            calls.append((path, payload["context"]))
            if slow[0]:
                slow[0] = False
                raise TimeoutError("timed out")
            return b"{}"
        self.assertEqual(self.publish(rows, gh_write), 3)
        self.assertEqual(self.outdated, [5, 6])
        self.assertEqual(len(calls), 4)
        calls.clear()
        self.assertEqual(gate.publish_cycle(), 1)
        self.assertEqual(calls, [(f"/repos/o/a/statuses/{'a' * 40}", gate.STATUS)])

    def test_a_rate_limit_ends_the_cycle(self):
        rows = [dict(PULL, number=5, not_ready=[]), dict(PULL, number=6, sha="b" * 40, not_ready=[])]
        write = mock.Mock(side_effect=pr.RateLimited("later"))
        self.assertEqual(self.publish(rows, write), 0)
        self.assertEqual((write.call_count, self.outdated), (1, []))


class Enrich(Base):
    def test_not_ready_reasons_reach_the_state(self):
        meta = {"additions": 1, "deletions": 0, "changed_files": 1, "commits": 1, "body": "- [ ] todo item here", "mergeable_state": "clean"}
        with mock.patch.object(pr, "gh", lambda path, accept=None: json.dumps({"check_runs": []} if "check-runs" in path else meta).encode()):
            rows = pr.enrich([dict(PULL), dict(PULL, number=6, draft=True)])
        self.assertEqual(rows[0]["not_ready"], ["1 task item in the description is not ticked"])
        self.assertEqual(rows[1]["not_ready"], [])

    def test_a_description_or_base_change_at_the_same_head_is_not_hidden_by_the_cache(self):
        meta = {"additions": 1, "deletions": 0, "changed_files": 1, "commits": 1, "body": "All done here, nothing left to tick", "mergeable_state": "clean"}
        with mock.patch.object(pr, "gh", lambda path, accept=None: json.dumps({"check_runs": []} if "check-runs" in path else meta).encode()):
            self.assertEqual(pr.enrich([dict(PULL)])[0]["not_ready"], [])
            meta["body"] = "All done here\n- [ ] still to do"
            self.assertEqual(pr.enrich([dict(PULL)])[0]["not_ready"], [], "unchanged metadata keeps using the cache")
            edited = dict(PULL, updated="2999-01-02T00:00:00Z")
            self.assertEqual(pr.enrich([edited])[0]["not_ready"], ["1 task item in the description is not ticked"])
            meta["body"], meta["mergeable_state"] = "All done here, nothing left to tick", "dirty"
            self.assertEqual(pr.enrich([dict(edited, base="develop")])[0]["not_ready"], ["it has merge conflicts"])
            meta["mergeable_state"] = "clean"
            self.assertEqual(pr.enrich([dict(edited, base="develop", base_sha="f" * 40)])[0]["not_ready"], [])


if __name__ == "__main__":
    unittest.main()


class SizeLimit(Base):
    ENV = {"SIZE_LIMITS": "O/A:40:1500, other/x:5:10"}

    def test_limits_are_per_repository_and_ignore_case(self):
        with mock.patch.dict("os.environ", self.ENV):
            self.assertEqual(gate.limits("o/a"), (40, 1500))
            self.assertEqual(gate.limits("other/x"), (5, 10))
            self.assertIsNone(gate.limits("o/b"))
        with mock.patch.dict("os.environ", {"SIZE_LIMITS": "o/a:x:5,o/a"}):
            self.assertIsNone(gate.limits("o/a"))

    def test_over_the_limit_is_not_ready(self):
        with mock.patch.dict("os.environ", self.ENV):
            big = ready(repo="o/a", changed_files=170, additions=9674, deletions=272)
            self.assertIn("too large", gate.reasons(big)[0])
            self.assertEqual(gate.reasons(ready(repo="o/a", changed_files=40, additions=1000, deletions=500)), [])
            self.assertTrue(gate.reasons(ready(repo="o/a", changed_files=3, additions=1500, deletions=1)))
            self.assertEqual(gate.reasons(ready(repo="o/a")), [])
            self.assertEqual(gate.reasons(ready(repo="o/b", changed_files=900, additions=99999)), [])
            self.assertEqual(gate.reasons(dict(big, draft=True)), [])

    def test_no_review_is_queued_for_an_oversized_pull_request(self):
        row = dict(PULL, repo="o/a")
        with mock.patch.dict("os.environ", self.ENV), mock.patch.object(pr, "DETAILS", {("o/a", 5, row["sha"]): {"changed_files": 170, "additions": 9674, "deletions": 272}}):
            with self.assertRaisesRegex(ValueError, "too large"):
                pr.queue_pr("o/a", 5, "sonnet", "medium", [row])
            self.assertFalse(pr.QUEUE)

    def test_a_pull_request_within_the_limit_is_queued(self):
        row = dict(PULL, repo="o/a")
        with mock.patch.dict("os.environ", self.ENV), mock.patch.object(pr, "DETAILS", {("o/a", 5, row["sha"]): {"changed_files": 3, "additions": 10, "deletions": 1}}):
            self.assertEqual(pr.queue_pr("o/a", 5, "sonnet", "medium", [row])[1], True)
