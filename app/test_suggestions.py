import json
import unittest

import suggestions as sg
from comment_format import sanitize_comment

DIFF = """diff --git a/src/a.py b/src/a.py
--- a/src/a.py
+++ b/src/a.py
@@ -10,4 +10,5 @@ def f():
     x = 1
-    y = 2
+    y = 3
+    z = y + 1
     return x
@@ -40,2 +41,2 @@ def g():
-    return None
+    return 0
+++ notaheader
diff --git a/old.txt b/old.txt
deleted file mode 100644
--- a/old.txt
+++ /dev/null
@@ -1 +0,0 @@
-gone
"""


def block(items):
    return "```" + sg.TAG + "\n" + json.dumps(items) + "\n```\n"


class Extract(unittest.TestCase):
    def test_block_is_removed_and_items_validated(self):
        good = {"finding": 1, "path": "src/a.py", "start_line": 11, "end_line": 12, "replacement": "    y = 4\n    z = y\n", "note": "Use 4."}
        bad = [{"path": "/etc/passwd", "start_line": 1, "end_line": 1, "replacement": ""},
               {"path": "../x", "start_line": 1, "end_line": 1, "replacement": ""},
               {"path": "a.py", "start_line": 5, "end_line": 4, "replacement": ""},
               {"path": "a.py", "start_line": 1, "end_line": 1, "replacement": "```\nboom"},
               {"path": "a.py", "start_line": True, "end_line": 1, "replacement": ""},
               {"path": "a `b`.py", "start_line": 1, "end_line": 1, "replacement": ""},
               {"path": "a.py", "start_line": 1, "end_line": 1 + sg.MAX_SPAN, "replacement": ""}, "nope"]
        text, items = sg.extract("Fix first\n\n1. bug\n\n" + block([good] + bad))
        self.assertEqual(text, "Fix first\n\n1. bug")
        self.assertEqual(items, [{"path": "src/a.py", "start_line": 11, "end_line": 12, "replacement": "    y = 4\n    z = y", "note": "Use 4.", "finding": 1}])

    def test_malformed_json_and_no_block(self):
        self.assertEqual(sg.extract("x\n```" + sg.TAG + "\n{nope\n```\n"), ("x", []))
        self.assertEqual(sg.extract("plain review"), ("plain review", []))
        many = [{"path": "a.py", "start_line": i, "end_line": i, "replacement": "x"} for i in range(1, 40)]
        self.assertEqual(len(sg.extract(block(many))[1]), sg.MAX_ITEMS)


class Read(unittest.TestCase):
    def test_every_kind_of_loss_is_reported(self):
        many = [{"path": "a.py", "start_line": i, "end_line": i, "replacement": "x"} for i in range(1, 24)]
        text = "x\n" + block(many + ["nope", {"path": "/etc/passwd", "start_line": 1, "end_line": 1, "replacement": ""}]) + "```" + sg.TAG + "\n{nope\n```\n" + \
            "```" + sg.TAG + "\n{\"not\": \"a list\"}\n```\n"
        clean, items, notes = sg.read(text)
        self.assertEqual((clean, len(items)), ("x", sg.MAX_ITEMS))
        self.assertEqual(notes, ["Not used: 2 code suggestion blocks that could not be read.",
                                 "Not used: 2 code suggestions with a path, line range or replacement that cannot be used.",
                                 "Not used: 3 code suggestions beyond the limit of 20."])
        self.assertEqual(sg.extract(text), (clean, items))

    def test_nothing_is_reported_for_a_clean_or_missing_block(self):
        good = {"path": "a.py", "start_line": 1, "end_line": 1, "replacement": "x"}
        self.assertEqual(sg.read(block([good]))[2], [])
        self.assertEqual(sg.read("plain review"), ("plain review", [], []))


class Anchor(unittest.TestCase):
    def test_changed_lines_that_look_like_file_headers_are_hunk_lines(self):
        diff = ("diff --git a/c.py b/c.py\n--- a/c.py\n+++ b/c.py\n@@ -1,3 +1,3 @@\n a\n--- a/removed\n+++ b/added\n z\n"
                "diff --git a/d.py b/d.py\n--- a/d.py\n+++ b/d.py\n@@ -1 +1 @@\n-x\n+y\n")
        lines = sg.right_lines(diff)
        self.assertEqual(lines["c.py"], {1: (1, "a"), 2: (1, "++ b/added"), 3: (1, "z")})
        self.assertEqual(lines["d.py"], {1: (2, "y")})

    def test_right_lines_follow_hunks(self):
        lines = sg.right_lines(DIFF)
        self.assertEqual(sorted(lines["src/a.py"]), [10, 11, 12, 13, 41, 42])
        self.assertEqual(lines["src/a.py"][12], (1, "    z = y + 1"))
        self.assertEqual(lines["src/a.py"][42], (2, "++ notaheader"))
        self.assertNotIn("old.txt", lines)

    def test_anchor_needs_all_lines_in_one_hunk(self):
        item = lambda a, b, path="src/a.py": {"path": path, "start_line": a, "end_line": b, "replacement": "r", "note": "", "finding": None}
        out = sg.anchor([item(11, 12), item(13, 41), item(100, 100), item(1, 1, "other.py")], DIFF)
        self.assertEqual([(o["anchored"], o["original"]) for o in out],
                         [(True, "    y = 3\n    z = y + 1"), (False, None), (False, None), (False, None)])
        self.assertEqual(sg.anchor([item(13, 13)], DIFF)[0]["original"], "    return x")


class Render(unittest.TestCase):
    def test_invisible_and_direction_changing_characters_are_refused_in_a_replacement(self):
        def check(text):
            return sg.validate({"path": "a.py", "start_line": 1, "replacement": text})
        for code in (0x202E, 0x2066, 0x200F, 0x061C, 0x200B, 0x2060, 0xFEFF):
            self.assertIsNone(check("x = 1" + chr(code)), hex(code))
        for code in (0x200C, 0x200D):
            self.assertIsNone(check("is" + chr(code) + "Admin = 1"), hex(code))
            self.assertIsNotNone(check("x = '" + chr(0x1F469) + chr(code) + chr(0x1F4BB) + "'"), hex(code))

    def test_every_kind_of_unseen_character_is_refused(self):
        for code in (0x206A, 0x206F, 0xAD, 0x34F, 0x115F, 0x1160, 0x3164, 0xFFA0, 0x180B, 0x180E, 0x2028, 0x2029, 0x85, 0xD, 0x1B, 0x9B, 0, 0x7F,
                     0xE0000, 0xE0001, 0xE0041, 0xE007F, 0xFE00, 0xFE0F, 0xE0100, 0xFFF9, 0x1D173, 0xD800,
                     0x2065, 0xFFF0, 0xFFF8, 0x16FE4):
            self.assertIsNone(sg.validate({"path": "a.py", "start_line": 2, "replacement": "x = 1" + chr(code) + "2"}), hex(code))
        self.assertIsNone(sg.validate({"path": "a.py", "start_line": 2, "replacement": "x = '\u00e9\u200c\u200c\u00e9'"}))
        self.assertIsNone(sg.validate({"path": "a.py", "start_line": 2, "replacement": "x = '\u00e9\ufe0f\ufe0f'"}))

    def test_ordinary_code_emoji_persian_text_and_windows_line_ends_are_kept(self):
        for text in ("\tif x:\n\t\ty = 1", "a = '\U0001F469\u200d\U0001F4BB \u2764\ufe0f 1\ufe0f\u20e3 \U0001F3F3\ufe0f\u200d\U0001F308'",
                     "t = '\u0645\u06cc\u200c\u0634\u0648\u062f'"):
            self.assertEqual(sg.validate({"path": "a.py", "start_line": 2, "replacement": text})["replacement"], text)
        windows = sg.validate({"path": "a.py", "start_line": 2, "replacement": "a = 1\r\nb = 2\r\n"})
        self.assertEqual(windows["replacement"], "a = 1\nb = 2")

    def test_a_byte_order_mark_stays_only_where_the_file_already_has_one(self):
        item = sg.validate({"path": "a.py", "start_line": 1, "replacement": "\ufeffx = 2"})
        self.assertIsNotNone(item)
        self.assertIsNone(sg.validate({"path": "a.py", "start_line": 2, "replacement": "\ufeffx = 2"}))
        for first, expected in (("\ufeffx = 1", "\ufeffx = 2"), ("x = 1", "x = 2")):
            diff = "diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -0,0 +1 @@\n+" + first + "\n"
            self.assertEqual(sg.anchor([item], diff)[0]["replacement"], expected)
        self.assertEqual(sg.anchor([item], "")[0]["replacement"], "x = 2")

    def test_replacement_preserves_trailing_blank_lines_and_blank_only_changes(self):
        for raw, lines in (("x", ["x"]), ("x\n", ["x"]), ("x\n\n", ["x", ""]),
                           ("x\n\n\n", ["x", "", ""]), ("", []), ("\n", [""]), ("\n\n", ["", ""])):
            with self.subTest(raw=raw):
                item = sg.validate({"path": "a.py", "start_line": 1, "replacement": raw})
                self.assertEqual(sg.replacement_lines(item["replacement"]), lines)
                body = sg.review_comment(item, sanitize_comment)["body"]
                self.assertIn("```suggestion\n" + "".join(line + "\n" for line in lines) + "```", body)
                fallback = sg.fallback_markdown([dict(item, original="old")], sanitize_comment)
                self.assertIn("```diff\n" + "\n".join(["-old"] + ["+" + line for line in lines]) + "\n```", fallback)

    def test_review_comment_single_and_multi_line(self):
        one = sg.review_comment({"path": "p.py", "start_line": 5, "end_line": 5, "replacement": "a = 1", "note": "see @bob"}, sanitize_comment)
        self.assertEqual(one["body"], "see @​bob\n\n```suggestion\na = 1\n```\n\n" + sg.FIXED_OPEN)
        self.assertEqual((one["path"], one["line"], one["side"]), ("p.py", 5, "RIGHT"))
        self.assertNotIn("start_line", one)
        multi = sg.review_comment({"path": "p.py", "start_line": 5, "end_line": 7, "replacement": "", "note": ""}, sanitize_comment)
        self.assertEqual((multi["start_line"], multi["start_side"], multi["line"]), (5, "RIGHT", 7))
        self.assertTrue(multi["body"].endswith("```suggestion\n```\n\n" + sg.FIXED_OPEN))

    def test_fallback_is_a_diff_block_and_code_is_not_sanitized(self):
        md = sg.fallback_markdown([{"path": "p.ts", "start_line": 3, "end_line": 4, "replacement": "const a: List<T> = [] // @x #1",
                                    "note": "Visit https://evil.example", "original": "let a\nlet b"}], sanitize_comment)
        self.assertIn("### Suggested changes", md)
        self.assertIn("`p.ts` line 3-4: Visit [link removed]", md)
        self.assertIn("```diff\n-let a\n-let b\n+const a: List<T> = [] // @x #1\n```", md)
        self.assertEqual(sg.fallback_markdown([], sanitize_comment), "")

    def test_fence_grows_past_backticks_in_original(self):
        md = sg.fallback_markdown([{"path": "r.md", "start_line": 1, "end_line": 1, "replacement": "x", "note": "", "original": "```code```"}], sanitize_comment)
        self.assertIn("````diff\n-```code```\n+x\n````", md)


if __name__ == "__main__":
    unittest.main()
