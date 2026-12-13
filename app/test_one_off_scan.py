import io
import json
import struct
import sys
import tempfile
import unittest
import urllib.error
import zlib
from pathlib import Path
from unittest import mock

from test_pipeline import NEW, JobCase, draft_text, item  # sets REPOS before pr_review is imported
import findings as fd
import one_off_scan as scan
import pr_review as pr

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import one_off_terms  # noqa: E402

CASES = Path(__file__).parent / "one_off_cases"


def diff(path, *added, removed=(), new_file=False):
    head = f"diff --git a/{path} b/{path}\n--- {'/dev/null' if new_file else 'a/' + path}\n+++ b/{path}\n"
    return head + f"@@ -1,{len(removed) + 1} +1,{len(added) + 1} @@\n" + "".join(f"-{x}\n" for x in removed) + "".join(f"+{x}\n" for x in added) + " end\n"


def values(text, config=None):
    return [h["value"] for h in scan.scan(text, config)]


class Rules(unittest.TestCase):
    def test_record_ids(self):
        self.assertEqual(values(diff("src/a.cpp", "if (id == 0x000BA640) {")), ["0x000BA640"])
        self.assertEqual(values(diff("src/a.cs", 'const string Tv = "0BA640:Fallout4.esm";')), ["0BA640:Fallout4.esm"])
        self.assertEqual(values(diff("src/a.py", 'form = "000BA640"')), ["000BA640"])

    def test_masks_dates_colours_and_comments_are_not_record_ids(self):
        lines = ("a = 0xFFFFFFFF", "b = 0x00FF00FF if x else 0x80000000", "c = 0x7FFFFFFF", 'day = "20261210"', 'colour = "#00AB12CD"',
                 'uuid = "0123abcd-1234"', "d = 1  # was 0x000BA640")
        self.assertEqual(values(diff("src/a.py", *lines)), [])
        self.assertEqual(values(diff("src/a.cpp", "// ref 0x000BA640", " * 0x000BA640", "x = 1; /* 0x000BA640 */")), [])

    def test_allowlisted_ids_do_not_fire(self):
        text = diff("src/a.cpp", "player = 0x00000014;", 'key = "000BA640:Fallout4.esm";')
        self.assertEqual(values(diff("src/a.cpp", "x = 0x000014;"), {"allowIds": ["0x14"]}), [])
        self.assertEqual(values(text, {"allowIds": ["14", "0BA640:Fallout4.esm"]}), [])

    def test_only_added_lines_of_product_code_count(self):
        line = "if (id == 0x000BA640) {"
        for path in ("tests/a.cpp", "src/fixtures/a.cpp", "App.Tests/Spawn.cs", "src/SpawnTests.cs", "app/test_a.py", "ui/a.test.ts",
                     "data/forms.json", "docs/forms.md", "vite.config.ts", "third_party/x.cpp"):
            self.assertEqual(values(diff(path, line)), [], path)
        self.assertEqual(values(diff("src/a.cpp", "ok();", removed=(line,))), [])
        self.assertEqual(values(diff("src/Latest.cs", line)), ["0x000BA640"])
        self.assertEqual(values(diff("tools/gen/a.cpp", line), {"skipPaths": ["tools/gen"]}), [])
        self.assertEqual(values(diff("tools/gen/a.cpp", line), {"skipPaths": ["tools/*"]}), [])

    def test_terms_in_strings_identifiers_and_names(self):
        config = {"terms": ["Nate", "Diamond City"]}
        self.assertEqual(values(diff("src/a.cs", 'var name = "Nate";'), config), ["Nate"])
        self.assertEqual(values(diff("src/a.cs", "class NateIntroController {"), config), ["Nate"])
        self.assertEqual(values(diff("src/a.cs", "void LoadDiamondCity() {", "var diamond_city = 1;"), config), ["Diamond City"])
        self.assertEqual(values(diff("src/NATE_setup.cs", "ok();", new_file=True), config), ["Nate"])
        self.assertEqual(values(diff("src/NateSetup.cs", "ok();"), config), [])
        self.assertEqual(values(diff("src/a.cs", "var native = Senate.Alternate; // Nate"), config), [])
        self.assertEqual(values(diff("src/a.cs", 'var name = "Nate";')), [])

    def test_hashes_colors_and_bit_math_are_not_record_ids(self):
        for line in ("h *= 0x5BD1E995u;", "const uint Magic = 0x444D4C48;", "Hostile: 0xE5533DFF,", "uint Rest = 0x666666;",
                     "v = (v | (v << 8)) & 0x0300F00Fu;", "ex.HResult is unchecked((int)0x80070070)", "key = seed ^ 0x04C1D1;"):
            self.assertEqual(values(diff("src/a.cs", line)), [], line)
        for line in ("if (id == 0x000BA640 || ready)", "uint[] Vendors = [0x1102EE];", "Spawn(0xFE001A2B);"):
            self.assertEqual(len(values(diff("src/a.cs", line))), 1, line)

    def test_hard_coded_world_positions(self):
        for line in ("var p = new Vector3(1024.5f, -512f, 64f);", "RE::NiPoint3 spawn{ 1024.0f, -512.0f, 64.0f };",
                     "actor.position.set(1024.5, -512, 64);", "const at = { x: 1024.5, y: -512, z: 64 };"):
            self.assertEqual(len(values(diff("src/a.cs", line), {"terms": []})), 1, line)
        for line in ("var p = new Vector3(0, 0, 0);", "var up = new Vector3(0f, 1f, 0f);", "var c = new Vector3(0.8f, 0.7f, 0.6f);",
                     "var p = new Vector3(x, y, z);", "var sizes = Math.Max(128, 256, 512);",
                     "var box = new Vector3(64f, 64f, 64f);", "VisibilityAabb = new Aabb(new Vector3(-12, -6, -12), v);"):
            self.assertEqual(values(diff("src/a.cs", line), {"terms": []}), [], line)

    def test_one_hit_per_value_in_a_file_with_the_head_line_number(self):
        hits = scan.scan(diff("src/a.cpp", "ok();", "a(0x000BA640);", "b(0x000BA640);"))
        self.assertEqual([(h["path"], h["line"]) for h in hits], [("src/a.cpp", 2)])

    def test_known_one_off_pull_requests_are_flagged(self):
        cases = sorted(CASES.glob("*.diff"))
        self.assertTrue(cases)
        for case in cases:
            spec = json.loads(case.with_suffix(".json").read_text(encoding="utf-8"))
            self.assertEqual(set(values(case.read_text(encoding="utf-8"), spec["config"])), set(spec["expect"]), case.name)

    def test_config_is_read_at_the_base_commit_and_never_fails_the_review(self):
        def gone(code):
            def gh(path, accept=None):
                raise urllib.error.HTTPError(path, code, "no", {}, io.BytesIO())
            return gh
        with mock.patch.object(pr, "gh", return_value=b'{"terms": ["Nate", 3]}') as gh:
            self.assertEqual(scan.load_config("o/a", "c" * 40), ({"terms": ["Nate"], "allowIds": [], "skipPaths": []}, ""))
        self.assertIn("?ref=" + "c" * 40, gh.call_args[0][0])
        with mock.patch.object(pr, "gh", gone(404)):
            self.assertEqual(scan.load_config("o/a", "c"), ({}, ""))
        for bad in (gone(500), lambda *a, **k: b"{oops"):
            with mock.patch.object(pr, "gh", bad):
                config, note = scan.load_config("o/a", "c")
            self.assertIsNone(config)
            self.assertIn("could not be read", note)


class Rounds(unittest.TestCase):
    HIT = {"path": "src/a.cpp", "line": 3, "value": "0x000BA640"}

    def review(self, store, sha, hits, new=(), previous=(), terms=()):
        new, previous, index = list(new), list(previous), scan.term_index(terms)
        new += [scan.finding(h) for h in scan.uncovered(hits, new, previous, store["findings"], index)]
        return fd.apply(store, {"previous": previous, "new": new}, sha, "high", terms=index)[0]

    def test_a_standing_hit_is_reported_once_and_reopens_when_wrongly_marked_fixed(self):
        store = self.review({"findings": [], "rounds": [], "next": 1}, "a" * 40, [self.HIT])
        self.assertEqual([(f["status"], f["severity"]) for f in store["findings"]], [("open", "medium")])
        store = self.review(store, "b" * 40, [dict(self.HIT, line=60)])
        self.assertEqual(len(store["findings"]), 1)
        store = self.review(store, "c" * 40, [self.HIT], previous=[{"id": "F1", "status": "resolved", "note": ""}])
        self.assertEqual([f["status"] for f in store["findings"]], ["open"])

    def test_a_dismissed_hit_stays_dismissed_and_does_not_hide_another_value(self):
        store = self.review({"findings": [], "rounds": [], "next": 1}, "a" * 40, [self.HIT])
        store["findings"][0]["status"] = "dismissed"
        store = self.review(store, "b" * 40, [self.HIT])
        self.assertEqual([f["status"] for f in store["findings"]], ["dismissed"])
        store = self.review(store, "c" * 40, [self.HIT, {"path": "src/a.cpp", "line": 4, "value": "0x0004D1C6"}])
        self.assertEqual([f["status"] for f in store["findings"]], ["dismissed", "open"])

    def test_a_reviewer_finding_on_the_same_line_replaces_the_hit_and_still_holds(self):
        theirs = item(path="src/a.cpp", line=3, severity="low", title="One-off fix: only the intro quest works")
        self.assertEqual(scan.uncovered([self.HIT], [theirs], [], []), [])
        self.assertEqual(theirs["severity"], "medium")
        for other in (item(path="src/a.cpp", line=3, title="Null deref"), item(path="src/a.cpp", line=4, title="One-off fix: another thing"),
                      dict(theirs, hold="disproved")):
            self.assertEqual(scan.uncovered([self.HIT], [other], [], []), [self.HIT], other["title"])


class Job(JobCase):
    DIFF = diff("src/a.py", "if quest == 0x000BA640:")

    def open_findings(self):
        return [f for f in fd.load("o/a", 1, "oc_kimi")["findings"] if f["status"] == "open"]

    def test_the_hit_holds_the_pull_request_when_the_reviewer_says_ship(self):
        review = self.run_job(draft="Ship.\n\n" + draft_text(), diff=self.DIFF)
        self.assertEqual([f["title"] for f in self.open_findings()], ["One-off fix: 0x000BA640 named in a.py"])
        self.assertTrue(review["text"].startswith("Fix first."), review["text"])
        self.assertIn("One-off fixes found by the code scan", review["text"])
        self.assertIn("<one_off_hits>\n- src/a.py:1 0x000BA640", self.calls[0]["prompt"])

    def test_the_strict_check_rejecting_the_reviewer_cannot_drop_the_hit(self):
        mine = item(path="src/a.py", line=1, title="One-off fix: 0x000BA640 singles out a quest", kind="maintainability")
        wrong = json.dumps({"verdicts": [{"n": 1, "verdict": "wrong", "reason": "no"}]})
        self.run_job(draft=draft_text(new=[mine]), answer=wrong, diff=self.DIFF, settings={"check_strictness": "strict"})
        self.assertEqual([f["title"] for f in self.open_findings()], ["One-off fix: 0x000BA640 named in a.py"])


def model_item(title, line=3, path="src/a.cpp", severity="medium", kind="maintainability"):
    return item(path=path, line=line, severity=severity, title=title, kind=kind)


class ReviewFindings(unittest.TestCase):
    HIT = Rounds.HIT
    OTHER = {"path": "src/a.cpp", "line": 5, "value": "0x0004D1C6"}
    review = Rounds.review

    def dismissed(self, title=None, line=3, path="src/a.cpp", hit=None):
        new = [model_item(title, line=line, path=path)] if title else []
        store = self.review({"findings": [], "rounds": [], "next": 1}, "a" * 40, [hit] if hit else [], new=new)
        self.assertEqual(len(store["findings"]), 1)
        store["findings"][0]["status"] = "dismissed"
        return store

    def statuses(self, store):
        return [f["status"] for f in store["findings"]]

    def test_a_file_name_cannot_break_out_of_the_comment(self):
        name = "src/a`@octocat [click](http://evil.example) `.py"
        hits = scan.scan(diff(name, "x = 0x000BA640"))
        hits += scan.scan(diff("src/" + "<b>/" * 150 + "a.py", "x = 0x000BA640"))
        hits += scan.scan(diff("src/a.py", 'form = "000BA640:a`@octocat<b>.esm"'))
        hits += scan.scan(diff("src/a.py", "na_te = 1"), {"terms": ["Na`<te>"]})
        self.assertEqual(len(hits), 4)
        for hit in hits:
            for text in (hit["path"], hit["value"], scan.finding(hit)["title"]):
                self.assertNotRegex(text, r"[`<>\x00-\x1f\x7f]")
            self.assertLessEqual(len(hit["path"]), 400)

    def test_a_dismissed_or_tracked_hit_is_not_raised_again_by_the_reviewer(self):
        again = model_item("One-off fix: 0x000BA640 singles out the intro quest")
        store = self.review(self.dismissed(hit=self.HIT), "b" * 40, [self.HIT], new=[again])
        self.assertEqual(self.statuses(store), ["dismissed"])
        store = self.review({"findings": [], "rounds": [], "next": 1}, "a" * 40, [self.HIT])
        store = self.review(store, "b" * 40, [self.HIT], new=[dict(again, line=40)])
        self.assertEqual(self.statuses(store), ["open"])
        for worse in (dict(again, severity="high"), dict(again, kind="security")):
            store = self.review(self.dismissed(hit=self.HIT), "b" * 40, [self.HIT], new=[worse])
            self.assertEqual(self.statuses(store), ["dismissed", "open"])
        both = model_item("One-off fix: 0x000BA640 and 0x0004D1C6 single out quests", line=5)
        store = self.review(self.dismissed(hit=self.HIT), "b" * 40, [self.HIT, self.OTHER], new=[both])
        self.assertEqual([f["title"] for f in store["findings"] if f["status"] == "open"], ["One-off fix: 0x0004D1C6 named in a.cpp"])

    def test_very_long_lines_are_only_checked_for_record_ids(self):
        for line, value in (("x(0x000BA640);", "0x000BA640"), ('f = "0BA640:Fallout4.esm";', "0BA640:Fallout4.esm"), ('f = "000BA640";', "000BA640")):
            self.assertEqual(values(diff("src/a.cpp", line + " " * 2000)), [value], line)
        text = "var Nora = new Vector3(1024.5f, -512f, 64f);"
        self.assertEqual(len(values(diff("src/a.cs", text.ljust(2000)), {"terms": ["Nora"]})), 2)
        self.assertEqual(values(diff("src/a.cs", text.ljust(2001)), {"terms": ["Nora"]}), [])

    def test_code_after_a_closing_block_comment_is_scanned(self):
        for line in ("*/ if (id == 0x000BA640) {", " * done */ Use(0x000BA640);"):
            self.assertEqual(values(diff("src/a.cpp", line)), ["0x000BA640"], line)
        self.assertEqual(values(diff("src/a.cpp", " * 0x000BA640", " */", " * 0x000BA640 */", " */ // 0x000BA640", "// */ 0x000BA640")), [])

    def test_a_dismissed_record_does_not_swallow_a_different_one(self):
        store = self.dismissed("One-off fix: 0x000BA640 singles out a quest")
        new = model_item("One-off fix: 0x0004D1C6 singles out a quest", line=5)
        store = self.review(store, "b" * 40, [self.OTHER], new=[new])
        self.assertEqual(self.statuses(store), ["dismissed", "open"])
        same = model_item("One-off fix: 000BA640 still singles out a quest", line=4)
        self.assertTrue(fd.duplicate(same, store["findings"][0]))

    def test_the_scan_backs_up_a_value_whose_reviewer_finding_is_suppressed(self):
        for old, line in (("One-off fix: 0x000BA640 singles out the intro quest", 3), ("One-off fix: singles out the intro quest", 30)):
            store = self.dismissed(old, line=line)
            new = model_item("One-off fix: singles out the intro quest" if line == 3 else "One-off fix: 0x0004D1C6 singles out the intro quest", line=line)
            hit = dict(self.OTHER, line=line if line == 3 else 44)
            if line == 30:
                new["line"] = 36
            store = self.review(store, "b" * 40, [hit], new=[new])
            self.assertEqual([f["title"] for f in store["findings"] if f["status"] == "open"], ["One-off fix: 0x0004D1C6 named in a.cpp"], old)

    def test_a_dismissal_without_the_value_survives_a_small_line_shift(self):
        store = self.dismissed("One-off fix: only the intro quest works")
        store = self.review(store, "b" * 40, [dict(self.HIT, line=3 + fd.NEAR)])
        self.assertEqual(self.statuses(store), ["dismissed"])
        store = self.review(store, "c" * 40, [dict(self.HIT, line=4 + fd.NEAR)])
        self.assertEqual(self.statuses(store), ["dismissed", "open"])
        store = self.dismissed("One-off fix: 0x000BA640 singles out a quest")
        store = self.review(store, "b" * 40, [self.OTHER])
        self.assertEqual(self.statuses(store), ["dismissed", "open"])
        store = self.dismissed("One-off fix: Nora used as the default spouse name", line=10)
        store = self.review(store, "b" * 40, [dict(self.HIT, line=10, value="Nora"), dict(self.HIT, line=14)], terms=("Nora",))
        self.assertEqual([f["title"] for f in store["findings"] if f["status"] == "open"], ["One-off fix: 0x000BA640 named in a.cpp"])

    def test_a_scan_dismissal_covers_only_its_exact_value(self):
        for dismissed, other, path in (("0x000BA640", "Nora", "src/Nora.cs"), ("Diamond City", "City", "src/a.cs")):
            store = self.dismissed(hit={"path": path, "line": 3, "value": dismissed})
            store = self.review(store, "b" * 40, [{"path": path, "line": 3, "value": other}])
            self.assertEqual(self.statuses(store), ["dismissed", "open"], other)
        theirs = model_item("One-off fix: quest 0x000BA640 named in the intro branch", line=9)
        self.assertEqual(scan.uncovered([self.HIT], [theirs], [], []), [])

    def test_code_after_an_inline_block_comment_is_scanned(self):
        self.assertEqual(values(diff("src/a.cpp", "/* intro */ if (id == 0x000BA640)")), ["0x000BA640"])
        self.assertEqual(values(diff("src/a.cpp", "/* intro 0x000BA640", " * 0x000BA640", " */", "/** 0x000BA640 */", "/*0x000BA640*/")), [])

    def test_only_words_before_the_numbers_rule_out_a_position(self):
        config = {"terms": []}
        self.assertEqual(len(values(diff("src/a.cs", "Spawn(new Vector3(1024.5f, -512f, 64f), rotation);"), config)), 1)
        for line in ("RE::NiPoint3 extent{ 128f, 64f, 32f };", "rotation = new Vector3(90f, 45f, 30f);", "var size = new { x = 128, y = 64, z = 32 };"):
            self.assertEqual(values(diff("src/a.cs", line), config), [], line)

    def test_line_numbers_survive_other_line_break_characters(self):
        hits = scan.scan(diff("src/a.cpp", "a();\x0c", "b(\"\u2028\");\r", "c(0x000BA640);\r"))
        self.assertEqual([(h["line"], h["value"]) for h in hits], [(3, "0x000BA640")])

    def test_without_a_config_file_only_record_ids_are_flagged(self):
        text = diff("src/a.cs", "var p = new Vector3(1024.5f, -512f, 64f);", "Use(0x000BA640);")
        self.assertEqual(values(text, {}), ["0x000BA640"])
        with mock.patch.object(pr, "gh", return_value=b"{}"):
            config = scan.load_config("o/a", "c")[0]
        self.assertEqual(len(values(text, config)), 2)


class ReviewFindingsJob(JobCase):
    IDS = [f"0x000BA6{n:02X}" for n in range(16, 16 + scan.MAX_HITS + 5)]

    def tracked(self):
        return fd.load("o/a", 1, "oc_kimi")["findings"]

    def test_hits_beyond_the_limit_are_counted_not_added_each_round(self):
        many = diff("src/a.py", *(f"use({x})" for x in self.IDS))
        review = self.run_job(draft=draft_text(), diff=many)
        self.assertEqual(len(self.tracked()), scan.MAX_HITS)
        self.assertIn("5 more hard-coded values", review["text"].split("### Coverage", 1)[-1])
        again = self.run_job(draft=draft_text(), diff=many, sha=NEW)
        self.assertEqual(len(self.tracked()), scan.MAX_HITS)
        self.assertIn("5 more hard-coded values", again["text"].split("### Coverage", 1)[-1])

    def test_a_hit_past_the_limit_is_raised_once_there_is_room(self):
        many = diff("src/a.py", *(f"use({x})" for x in self.IDS[:scan.MAX_HITS + 1]))
        self.run_job(draft=draft_text(), diff=many)
        store = fd.load("o/a", 1, "oc_kimi")
        for finding in store["findings"]:
            finding["status"] = "dismissed"
        fd.save("o/a", 1, "oc_kimi", store)
        review = self.run_job(draft="Ship.\n\n" + draft_text(), diff=many, sha=NEW)
        self.assertEqual([f["title"] for f in self.tracked() if f["status"] == "open"], [f"One-off fix: {self.IDS[scan.MAX_HITS]} named in a.py"])
        self.assertTrue(review["text"].startswith("Fix first."), review["text"])

    def test_a_cleared_finding_does_not_hold_a_slot(self):
        many = diff("src/a.py", *(f"use({x})" for x in self.IDS[:scan.MAX_HITS + 1]))
        self.run_job(draft=draft_text(), diff=many)
        store = fd.load("o/a", 1, "oc_kimi")
        for finding in store["findings"]:
            finding["explained"] = {"by": "owner", "reason": "intended", "accepted": True}
        fd.save("o/a", 1, "oc_kimi", store)
        self.run_job(draft=draft_text(), diff=many, sha=NEW)
        self.assertEqual(len(self.tracked()), scan.MAX_HITS + 1)

    def test_a_value_wrongly_marked_fixed_is_not_pushed_out_by_a_newer_one(self):
        first = self.IDS[:scan.MAX_HITS]
        self.run_job(draft=draft_text(), diff=diff("src/a.py", *(f"use({x})" for x in first)))
        fixed = draft_text(previous=[{"id": "F1", "status": "resolved", "note": ""}])
        review = self.run_job(draft=fixed, diff=diff("src/a.py", *(f"use({x})" for x in [self.IDS[scan.MAX_HITS], *first])), sha=NEW)
        self.assertEqual([f["status"] for f in self.tracked() if f["id"] == "F1"], ["open"])
        self.assertEqual(len(self.tracked()), scan.MAX_HITS)
        self.assertIn("1 more hard-coded value", review["text"])

    def test_long_lines_are_counted_under_coverage(self):
        text = diff("src/a.py", "use(0x000BA640)" + " " * 2000, "ok()" + " " * 2000)
        review = self.run_job(draft=draft_text(), diff=text)
        self.assertEqual(len(self.tracked()), 1)
        self.assertIn("2 added lines over 2000 characters", review["text"])

    def test_a_dismissed_hit_is_left_out_of_the_hints(self):
        text = diff("src/a.py", "if quest == 0x000BA640:", "if quest == 0x0004D1C6:")
        self.run_job(draft=draft_text(), diff=text)
        store = fd.load("o/a", 1, "oc_kimi")
        store["findings"][0]["status"] = "dismissed"
        fd.save("o/a", 1, "oc_kimi", store)
        self.calls.clear()
        self.run_job(draft=draft_text(), diff=text, sha=NEW)
        prompt = self.calls[0]["prompt"]
        hinted = prompt.split("<one_off_hits>", 1)[-1].split("</one_off_hits>", 1)[0] if "<one_off_hits>" in prompt else ""
        self.assertNotIn("0x000BA640", hinted)

    def test_a_config_that_cannot_be_read_skips_the_scan_and_says_so(self):
        text = diff("src/a.py", "if quest == 0x000BA640:")

        def gh(path, accept=None):
            if "/contents/.pr-review/one-off.json" in path:
                raise urllib.error.HTTPError(path, 500, "no", {}, io.BytesIO())
            return text.encode() if accept and "diff" in accept else json.dumps(self.meta()).encode()
        review = self.run_job(draft=draft_text(), diff=text, gh=gh)
        self.assertEqual(self.tracked(), [])
        self.assertIn("could not be read", review["text"])


class OneRule(unittest.TestCase):
    HIT = Rounds.HIT
    TERMS = ("Nora", "Piper", "Fallout")
    SPOUSE = "One-off fix: Nora used as the default spouse name"
    review = Rounds.review
    dismissed = ReviewFindings.dismissed
    statuses = ReviewFindings.statuses

    def opened(self, store):
        return [f["title"] for f in store["findings"] if f["status"] == "open"]

    def test_a_dismissed_name_never_hides_another_name(self):
        for line in (10, 17):
            store = self.review(self.dismissed(self.SPOUSE, line=10), "b" * 40, [dict(self.HIT, line=line, value="Piper")], terms=self.TERMS)
            self.assertEqual(self.opened(store), ["One-off fix: Piper named in a.cpp"], line)

    def test_a_dismissed_name_never_hides_a_record_id_on_its_line(self):
        store = self.review(self.dismissed(self.SPOUSE), "b" * 40, [self.HIT], terms=self.TERMS)
        self.assertEqual(self.opened(store), ["One-off fix: 0x000BA640 named in a.cpp"])

    def test_a_dismissed_record_does_not_come_back_under_another_spelling(self):
        for spelled in ("0BA640", "form 000BA640", "0xBA640", "0x000BA640u", "0BA640:Fallout4.esm"):
            again = model_item(f"One-off fix: {spelled} singles out the intro TV")
            store = self.review(self.dismissed(hit=self.HIT), "b" * 40, [self.HIT], new=[again], terms=self.TERMS)
            self.assertEqual(self.statuses(store), ["dismissed"], spelled)

    def test_a_file_name_in_a_title_is_not_a_value(self):
        store = self.dismissed("One-off fix: 0x000BA640 hard-coded in Nora.cs", path="src/Nora.cs")
        store = self.review(store, "b" * 40, [{"path": "src/Nora.cs", "line": 40, "value": "Nora"}], terms=self.TERMS)
        self.assertEqual(self.opened(store), ["One-off fix: Nora named in Nora.cs"])
        piper = model_item("One-off fix: Piper singled out in Nora.cs", path="src/Nora.cs", line=40)
        store = self.review(self.dismissed(hit={"path": "src/Nora.cs", "line": 1, "value": "Nora"}), "b" * 40, [], new=[piper], terms=self.TERMS)
        self.assertEqual(self.opened(store), [piper["title"]])

    def test_every_hit_the_scan_raises_ends_up_open(self):
        titles = ("One-off fix: companion named Nora", "One-off fix: only the companion works", "One-off fix: 0x000BA640 singles out the companion",
                  "One-off fix: Piper named in the companion code", "One-off fix: Nora named in Companion.cs")
        index = scan.term_index(self.TERMS)
        for title in titles:
            for value in ("Piper", "Nora", "0x000BA640", "0x0004D1C6", "position (1024.5, -512, 64)"):
                for line in (3, 9, 30):
                    store = self.dismissed(title, path="src/Companion.cs")
                    hit = {"path": "src/Companion.cs", "line": line, "value": value}
                    raised = [scan.finding(h)["title"] for h in scan.uncovered([hit], [], [], store["findings"], index)]
                    store = self.review(store, "b" * 40, [hit], terms=self.TERMS)
                    self.assertEqual(self.opened(store), raised, (title, value, line))
        store = self.review(self.dismissed("One-off fix: companion named Nora", path="src/Companion.cs"), "b" * 40,
                            [{"path": "src/Companion.cs", "line": 3, "value": "Piper"}], terms=self.TERMS)
        self.assertEqual(self.opened(store), ["One-off fix: Piper named in Companion.cs"])

    def test_two_reviewer_findings_about_different_names_stay_apart(self):
        piper = model_item("One-off fix: Piper singles out a quest")
        store = self.review(self.dismissed("One-off fix: Nora singles out a quest"), "b" * 40, [], new=[piper], terms=self.TERMS)
        self.assertEqual(self.opened(store), [piper["title"]])

    def test_a_dismissed_position_keeps_its_dismissal_and_hides_nothing_else(self):
        spot = dict(self.HIT, value="position (123456, -512, 64)")
        store = self.review(self.dismissed(hit=spot), "b" * 40, [dict(spot, line=40)])
        self.assertEqual(self.statuses(store), ["dismissed"])
        store = self.review(store, "c" * 40, [dict(self.HIT, line=4), dict(spot, value="position (2048, -512, 64)", line=4)])
        self.assertEqual(self.statuses(store), ["dismissed", "open", "open"])


class LaterReview(unittest.TestCase):
    HIT = Rounds.HIT
    TERMS = OneRule.TERMS
    review = Rounds.review
    dismissed = ReviewFindings.dismissed
    opened = OneRule.opened
    EMPTY = {"findings": [], "rounds": [], "next": 1}

    def test_two_reviewers_dismissing_one_value_still_leave_the_other_holding(self):
        nora = scan.finding(dict(self.HIT, line=1, value="Nora"))
        piper = scan.finding(dict(self.HIT, line=2, value="Piper"))
        for first in (nora, model_item("Null check missing on lookup", line=1)):
            stores = {}
            for at, model in enumerate(("opus", "sonnet"), 1):
                stores[model] = fd.apply(dict(self.EMPTY, findings=[], rounds=[]), {"previous": [], "new": [dict(first), dict(piper)]},
                                         "a" * 40, "medium", now=at)[0]
                stores[model]["findings"][0]["status"] = "dismissed"
            repeated = fd.repeats(stores)
            holding = [(m, f["title"]) for m, s in stores.items() for f in s["findings"] if f["status"] == "open" and (m, f["id"]) not in repeated]
            self.assertEqual(holding, [("opus", piper["title"])], first["title"])

    def test_the_cap_keeps_the_hit_of_a_reviewer_finding_marked_resolved(self):
        full = [dict(scan.finding(dict(self.HIT, value=f"0x000BA7{n:02X}")), id=f"F{n}", status="open") for n in range(scan.MAX_HITS)]
        for title in ("One-off fix: only the intro quest works", "One-off fix: 000BA640 singles out the intro quest"):
            theirs = dict(model_item(title), id="F99", status="open")
            hits = [dict(self.HIT, line=60, value="0x0004D1C6"), self.HIT]
            self.assertEqual(scan.capped(hits, full + [theirs], [{"id": "F99", "status": "resolved"}]), [self.HIT], title)

    def test_a_long_line_reads_bare_numbers_as_numbers(self):
        numbers = "const a = [" + "0.01234567," * 200 + "];"
        self.assertEqual(values(diff("src/a.js", numbers)), [])
        for before in ('f("000BA640"); ', "/* don't */ f('000BA640'); ", 'f("a\\"b", "000BA640"); '):
            self.assertEqual(values(diff("src/a.js", before + numbers)), ["000BA640"], before)

    def test_a_file_stem_in_a_title_is_not_a_value(self):
        path = "src/NoraSetup.cpp"
        store = self.dismissed("One-off fix: Piper branch in NoraSetup", path=path)
        store = self.review(store, "b" * 40, [{"path": path, "line": 300, "value": "Nora"}], terms=self.TERMS)
        self.assertEqual(self.opened(store), ["One-off fix: Nora named in NoraSetup.cpp"])
        store = self.dismissed("One-off fix: Nora is hard-coded", path="src/Nora.cpp")
        store = self.review(store, "b" * 40, [{"path": "src/Nora.cpp", "line": 300, "value": "Nora"}], terms=self.TERMS)
        self.assertEqual(self.opened(store), [])

    def test_a_file_stem_that_is_part_of_a_longer_term_stays_in_the_title(self):
        theirs = model_item("One-off fix: Diamond City is hard-coded", path="src/City.cpp")
        self.assertEqual(scan.named(theirs, scan.term_index(["Diamond City"])), {"diamondcity"})
        theirs = model_item("One-off fix: Piper branch in NoraSetup", path="src/NoraSetup.cpp")
        self.assertEqual(scan.named(theirs, scan.term_index(["Nora", "Piper", "Nora Setup Room"])), {"piper"})

    def test_an_ordinary_bug_next_to_a_one_off_is_not_folded_into_it(self):
        nora = scan.finding(dict(self.HIT, line=1, value="Nora"))
        stores = {}
        for at, (model, new) in enumerate((("opus", [nora, model_item("Null check missing on lookup", line=3)]), ("sonnet", [])), 1):
            stores[model] = fd.apply(dict(self.EMPTY, findings=[], rounds=[]), {"previous": [], "new": new}, "a" * 40, "medium", now=at)[0]
        self.assertEqual(len(stores["opus"]["findings"]), 2)
        self.assertEqual(fd.repeats(stores), {})

    def test_a_position_is_the_same_however_its_numbers_are_written(self):
        spot = dict(self.HIT, line=40, value="position (1024.0, 2048.0, 64.0)")
        for title in ("One-off fix: position (1024.0f, 2048.0f, 64.0f) spawns the dog", "One-off fix: spawns at Position (1024, 2048, 64)"):
            self.assertEqual(self.opened(self.review(self.dismissed(title), "b" * 40, [spot])), [], title)
        self.assertEqual(scan.named(model_item("One-off fix: spawn position (Sanctuary only)")), set())
        self.assertEqual(len(scan.named(model_item("One-off fix: spawns at position (1024, 2048, 64)", path="src/Position.cpp"))), 1)

    def test_a_title_that_says_one_off_hard_coded_covers_the_hit(self):
        for title in ("One-off hard-coded Nate fallback name", "**One-off hardcoded** Nate fallback", "[bug] One-off hard coded Nate name"):
            theirs = model_item(title, line=20, severity="low")
            store = self.review(dict(self.EMPTY, findings=[], rounds=[]), "a" * 40, [dict(self.HIT, value="Nate")], new=[theirs], terms=("Nate",))
            self.assertEqual([(f["title"], f["severity"]) for f in store["findings"]], [(title, "medium")])
        for title in ("One-off script leaves temp files", "One-off migration hard-codes a path"):
            self.assertFalse(scan.is_one_off(model_item(title)), title)

    def test_a_write_through_a_pointer_is_not_a_comment_line(self):
        self.assertEqual(values(diff("src/a.cpp", "* out = 0x000BA640;")), ["0x000BA640"])
        self.assertEqual(values(diff("src/a.cpp", " * id = 0x000BA640 is the TV", " * see 0x000BA640;", " * id == 0x000BA640;")), [])
        for path in ("src/A.java", "src/a.ts"):
            self.assertEqual(values(diff(path, " * out = 0x000BA640;")), [], path)


class CSharpStrings(unittest.TestCase):
    def test_a_string_inside_an_interpolation_and_one_after_a_verbatim_path(self):
        for line in ('Log($"{(x ? "000BA640" : "")}");', 'Load(@"\\lamps\\", "000BA640");', 'Load($@"{root}\\lamps\\", "000BA640");',
                     'Load(@$"{root}\\", "000BA640");', 'Log($@"{(x ? "000BA640" : "")}");'):
            self.assertEqual(values(diff("src/a.cs", line)), ["000BA640"], line)

    def test_comments_and_other_languages_are_read_as_before(self):
        self.assertEqual(values(diff("src/a.cs", 'var s = @"say ""//"" "; // 0x000BA640', 'var t = $"{{0}} {n:F2} //"; // 0x0004D1C6')), [])
        self.assertEqual(scan.split_line('Log($"{(x ? "Nora" : "Nate")} //"); // end', "a.cs")[1], ['{(x ? "Nora" : "Nate")} //', "Nora", "Nate"])
        self.assertEqual(scan.split_line('a = @"x\\"y"; // z', "a.h")[1], ['x\\"y'])


def record(kind, fields, flags=0):
    data = b"".join(k + struct.pack("<H", len(v)) + v for k, v in fields)
    if flags & 0x00040000:
        data = struct.pack("<I", len(data)) + zlib.compress(data)
    return kind + struct.pack("<IIIII", len(data), flags, 0, 0, 0) + data


class Terms(unittest.TestCase):
    def test_the_word_list_holds_quests_places_and_unique_people_and_items(self):
        def named(kind, editor, name, *more, flags=0):
            return record(kind, [(b"EDID", editor + b"\0"), (b"FULL", name + b"\0"), *more], flags)
        unique, many = (b"ACBS", struct.pack("<I", 0x20)), (b"ACBS", struct.pack("<I", 0))
        body = (named(b"QUST", b"MQ101", b"War Never Changes") + named(b"NPC_", b"SpouseFemale", b"Nora", unique, flags=0x00040000)
                + named(b"NPC_", b"EncRaider01", b"Gunner", many) + named(b"WEAP", b"LaserGun", b"Laser Pistol")
                + named(b"WEAP", b"UniqueCryolator", b"Cryolator") + named(b"CELL", b"Test", b"The Vault"))
        group = b"GRUP" + struct.pack("<I", 24 + len(body)) + bytes(16) + body
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "a.esm").write_bytes(record(b"TES4", []) + group)
            words = one_off_terms.pick(*one_off_terms.from_plugin(Path(folder), "a.esm"))
        self.assertEqual(words, ["Cryolator", "MQ101", "Nora", "SpouseFemale", "UniqueCryolator", "War Never Changes"])

    def test_names_that_read_as_ordinary_code_are_left_out(self):
        everyday = ["REParent", "Arena", "Marker Cell", "Out of Time", "MS16", "Min01", "Deathclaw", "Mr. Handy", "SentryBot"]
        self.assertEqual(one_off_terms.pick(everyday + ["MS07bGrasshopper", "Dogmeat"], []), ["Dogmeat", "MS07bGrasshopper"])


del JobCase

if __name__ == "__main__":
    unittest.main()
