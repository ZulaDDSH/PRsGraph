import calendar
import re
import unittest

import board
import findings as fd
import pr_review as pr
from test_board import BoardBase, Hub, SHA, SHA2, T0

MODEL_WORDS = re.compile(r"(?i)sonnet|opus|haiku|claude|gpt|qwen")

REVIEW_D = """**Ship**, with 2 confirmed minor notes.

1. **[confirmed] `held_target` is now computed but never read.** `modules/gi_restir_di/shaders/di_resample.glsl:972,1015` - the only reader was the deleted condition.

2. **[confirmed] Two statements collapsed onto one line by the edit.** `modules/gi_restir_di/shaders/di_resample.glsl:1016` and `:1067` - it compiles.

### Second check by Sonnet 5.5
2 confirmed, 1 not confirmed and held back.
- **Confirmed**: held_target computed but never read after removal (`modules/gi_restir_di/shaders/di_resample.glsl:1015`). Line 1015 assigns held_target.

_1 suggested change posted on the changed lines._"""
REVIEW_A = "**Ship.** The draft has no new findings, and the checkout supports its claim that both earlier findings are gone."
FIX_NOTE = "2 fixed and ticked (Claude tokens: 5979)"


def utc(y, m, d, hh, mm):
    return calendar.timegm((y, m, d, hh, mm, 0))


class Times(unittest.TestCase):
    def test_standard_time_in_winter(self):
        self.assertEqual(board.when(utc(2026, 11, 26, 18, 32)), "Nov 26, 1:32 PM ET")

    def test_daylight_time_in_summer(self):
        self.assertEqual(board.when(utc(2026, 7, 4, 16, 5)), "Jul 4, 12:05 PM ET")

    def test_midnight_and_the_morning_use_the_twelve_hour_clock(self):
        self.assertEqual(board.when(utc(2026, 7, 4, 4, 0)), "Jul 4, 12:00 AM ET")
        self.assertEqual(board.when(utc(2026, 7, 4, 13, 9)), "Jul 4, 9:09 AM ET")

    def test_the_clock_change_days_switch_at_two_in_the_morning(self):
        self.assertEqual(board.when(utc(2026, 3, 8, 6, 59)), "Mar 8, 1:59 AM ET")
        self.assertEqual(board.when(utc(2026, 3, 8, 7, 0)), "Mar 8, 3:00 AM ET")
        self.assertEqual(board.when(utc(2026, 11, 1, 5, 59)), "Nov 1, 1:59 AM ET")
        self.assertEqual(board.when(utc(2026, 11, 1, 6, 0)), "Nov 1, 1:00 AM ET")

    def test_no_time_is_unknown(self):
        self.assertEqual(board.when(0), "unknown")
        self.assertEqual(board.when(None), "unknown")


class Scrub(unittest.TestCase):
    def test_the_second_check_heading_loses_its_model(self):
        out = board.scrub(REVIEW_D)
        self.assertIn("### Second check\n2 confirmed, 1 not confirmed", out)
        self.assertNotRegex(out, MODEL_WORDS)

    def test_the_token_note_of_the_fix_check_goes(self):
        self.assertEqual(board.scrub("**Fix check** `6cd50fe`: " + FIX_NOTE), "**Fix check** `6cd50fe`: 2 fixed and ticked")

    def test_audit_and_old_review_headings_lose_their_model(self):
        self.assertEqual(board.scrub("### Audit by Opus 5.5\nx"), "### Audit\nx")
        self.assertEqual(board.scrub("## Second check by claude-sonnet-4-5\nx"), "## Second check\nx")
        self.assertEqual(board.scrub("### Review by Sonnet 5.5\nx"), "### Review\nx")

    def test_other_text_is_left_alone(self):
        for text in ("### Review by reviewer A\n_Commit `abc1234`_", "### Review by the team\nx", "Second check by hand in the text", REVIEW_A,
                     "### Automated review (reviewer D)\n### Findings checklist\n### Earlier findings · re-checked and resolved"):
            self.assertEqual(board.scrub(text), text)

    def test_scrubbing_twice_changes_nothing(self):
        once = board.scrub(REVIEW_D + "\n" + FIX_NOTE)
        self.assertEqual(board.scrub(once), once)


class Pr51(BoardBase):
    def fixed(self, n, sha):
        return {"id": f"F{n}", "title": ("Handler leaks memory", "Parser overflows buffer")[n - 1], "status": "resolved", "fixed": {"sha": sha, "reason": "gone", "at": T0 + 50}}

    def setup_pr51(self):
        self.use(Hub())
        self.store("sonnet", [self.fixed(1, SHA2), self.fixed(2, SHA2)])
        self.store("opus", [self.fixed(1, SHA2)])
        self.review(SHA, "opus", text=REVIEW_D, at=T0)
        self.post(SHA, "opus")
        self.review(SHA2, "sonnet", text=REVIEW_A, at=T0 + 9000)
        pr.write_json(pr.fixcheck.state_path("o/a", 1), {"sha": SHA2, "at": T0 + 9000, "note": FIX_NOTE, "counts": {}, "tries": {}, "done": True, "passes": []})
        self.post(SHA2, "sonnet")
        return self.body()

    def test_a_ready_board_opens_with_one_short_status_block(self):
        body = self.setup_pr51()
        top = body.split("<!-- board:open -->")[0]
        self.assertIn("### Latest review (`1234567`): Ready to merge", top)
        self.assertIn("**Commit** `1234567`", top)
        self.assertIn("**Findings** 0 open, 3 resolved, 0 dismissed", top)
        self.assertIn("- **Reviewer A**: Ship.", top)
        self.assertIn("- **Reviewer B** (on `abcdef1`): Ship, with 2 confirmed minor notes.", top)
        self.assertIn("**Fix check** `1234567`: 2 fixed and ticked\n", top)
        self.assertLessEqual(len(top.splitlines()), 12)

    def test_everything_after_the_open_list_is_collapsed_and_names_no_model(self):
        body = self.setup_pr51()
        self.assertNotRegex(body, MODEL_WORDS)
        self.assertNotIn("UTC", body)
        self.assertNotIn("<details open>", body)
        rest = body.split("<!-- /board:open -->")[1]
        self.assertTrue(rest.strip().startswith("<details><summary>Latest reviews (2)</summary>"))
        self.assertEqual(re.sub(r"(?s)<details>.*?</details>", "", rest).count("###"), 0)
        self.assertIn("### Second check\n2 confirmed", body)

    def test_not_ready_while_a_finding_is_open_or_a_verdict_is_not_ship(self):
        self.use(Hub())
        self.store("sonnet", [{}, {"title": "Another", "line": 4}])
        self.review(SHA, text="Fix first.\n\n1. Null check missing in `a.py:3`.")
        self.post(SHA)
        self.assertIn("### Latest review (`abcdef1`): 2 open findings to fix", self.body())
        self.store("sonnet", [{}])
        board.publish("o/a", 1)
        self.assertIn("### Latest review (`abcdef1`): 1 open finding to fix", self.body())
        self.store("sonnet", [self.fixed(1, SHA)])
        board.publish("o/a", 1)
        self.assertIn("### Latest review (`abcdef1`): No open findings", self.body())

    def test_an_old_stored_review_is_scrubbed_when_the_board_is_rebuilt(self):
        self.use(Hub([{"id": 1, "body": "<!-- pr-review:B -->\n### Automated review (reviewer B)\n_Commit `abcdef1`_\n\n" + REVIEW_D + "\n\n(Claude tokens: 12)"}]))
        self.store("sonnet", [{}])
        self.review(SHA2, text="Ship.", at=T0 + 9000)
        self.post(SHA2)
        self.assertNotRegex(self.body(), MODEL_WORDS)
        self.assertIn("### Second check\n2 confirmed", self.body())

    def test_rendering_twice_gives_the_same_comment_and_never_nests(self):
        body = self.setup_pr51()
        ctx = board.gather("o/a", 1)
        self.assertEqual(board.fit(ctx)[0], board.fit(ctx)[0])
        self.assertEqual(board.preview("o/a", 1)["body"], body)
        writes = len(self.hub.writes)
        board.publish("o/a", 1)
        board.publish("o/a", 1)
        self.assertEqual(len(self.hub.writes), writes)
        for tag in ("<!-- pr-review:board -->", "<!-- board:open -->", "<!-- board:resolved -->", "### Latest review (", "Latest reviews ("):
            self.assertEqual(body.count(tag), 1, tag)
        self.assertEqual(body.count("<details"), body.count("</details>"))

    def test_the_new_format_is_read_back_for_ticks_and_the_resolved_block(self):
        body = self.setup_pr51()
        self.assertEqual(sorted(board.TICKED_RE.search(body).group(1).split()), ["A-F1", "A-F2", "B-F1"])
        resolved = board.RESOLVED_RE.search(body).group(1)
        self.assertEqual(board.UNTICKED_RE.findall(resolved), [])
        self.assertEqual(resolved.count("- [x] **"), 3)
        self.hub.boards()[0]["body"] = body.replace("- [x] **A-F2**", "- [ ] **A-F2**")
        board.publish("o/a", 1)
        self.assertEqual(fd.load("o/a", 1, "sonnet")["findings"][1]["status"], "open")
        self.assertEqual(fd.load("o/a", 1, "sonnet")["findings"][0]["status"], "resolved")
        self.assertIn("### Latest review (`1234567`): 1 open finding to fix", self.body())

    def test_the_open_block_keeps_its_markers_and_heading(self):
        self.use(Hub())
        self.store("sonnet", [{}])
        self.review(SHA)
        self.post(SHA)
        self.assertIn("<!-- board:open -->\n### Open findings\n- [ ] **A-F1**", self.body())


if __name__ == "__main__":
    unittest.main()
