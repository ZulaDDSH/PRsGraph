import glob
import json
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from test_mcp_server import Env, call, data  # first: its fixtures set REPOS before pr_review is imported

import mcp_review
import oneoff_audit
import pr_review as pr

TV = "0BA640:Fallout4.esm"
PRODUCT = f'''// "A comment" is not code
const string Key = "{TV}";
if (id == "{TV}") Play();
Name = "Nate";
Log("started");
'''


def tree(root):
    for path, body in {"src/Tv.cs": PRODUCT, "src/TvTests.cs": 'var x = "InATestFile";', "src/Tests/Case.cs": 'var x = "InATestFolder";',
                       "src/app.js": "const who = 'Nora';", "data/records.json": '{"id": "InADataFile"}'}.items():
        target = Path(root) / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body, encoding="utf-8")
    return Path(root)


def model(prompt, system, name, effort, cwd):
    """Picks every literal naming the TV or a character, then confirms each place except a comparison."""
    if system == oneoff_audit.PICK_SYSTEM:
        return json.dumps({"pick": [int(n) for n, text in re.findall(r"^(\d+)\. (\".*?\")", prompt, re.M) if json.loads(text) in (TV, "Nate", "Nora")]})
    items = re.findall(r'<item n="(\d+)" at="([^"]+)">\nliteral: (.*)', prompt)
    return json.dumps({"verdicts": [{"n": int(n), "verdict": "wrong" if json.loads(text) == "Nora" else "confirmed", "reason": "one case"} for n, _, text in items]})


NODE = shutil.which("node") or next(iter(sorted(glob.glob("/home/runner/externals/node*/bin/node"))), None)
PAGE = r"""
const timers = new Map(); let ids = 0;
globalThis.setTimeout = fn => (timers.set(++ids, fn), ids);
globalThis.clearTimeout = id => timers.delete(id);
const DEMO = false, CG = { root: { hidden: false } }, document = { hidden: false };
const s = v => String(v ?? ""), graphWhy = e => e.message, toast = () => {};
function el(tag, props, ...kids) {
  return { text: props?.text ?? "", kids: kids.filter(Boolean), value: "", replaceChildren(...k) { this.kids = k; }, prepend(...k) { this.kids.unshift(...k); } };
}
const put = (node, ...kids) => (node.replaceChildren(...kids.filter(Boolean)), node);
const shown = node => [node.text, ...node.kids.map(k => typeof k === "string" ? k : shown(k))].join(" ");
const report = { repo: "o/a", scope: "", status: "running", literals: 9, read: 4, picked: 1, places: 2, checked: 1, findings: [] };
let down = false;
async function call() { if (down) throw new Error("network blip"); return { ok: true, body: { report } }; }
async function postJson() { throw new Error("Another one-off audit is running"); }
"""
SCENARIO = r"""
(async () => {
  oneOffCard();
  const { repo, out } = OA.parts, seen = {};
  const note = name => { seen[name] = { text: shown(out), timers: timers.size }; };
  repo.value = "o/a";
  await loadOneOffAudit();
  down = true;
  await loadOneOffAudit(); note("blip");
  await loadOneOffAudit(); note("again");
  await runOneOffAudit(); note("busy");
  repo.value = "o/b";
  await loadOneOffAudit(); note("other");
  seen.repeats = oneOffSummary({ ...report, status: "done", read: 9, places: 40, checked: 3 });
  const full = { ...report, status: "done", read: 9, places: 5, checked: 5, failed: 0, unverified: 0, bigFiles: 0, longLines: 0 };
  seen.clean = oneOffSummary(full);
  seen.failures = oneOffSummary({ ...full, checked: 1, failed: 2 });
  seen.unsure = oneOffSummary({ ...full, checked: 2, unverified: 3 });
  seen.skipped = oneOffSummary({ ...full, bigFiles: 1, longLines: 2 });
  seen.partial = oneOffSummary({ ...full, checked: 2, unanswered: 3 });
  console.log(JSON.stringify(seen));
})();
"""


def literals_of(files):
    with tempfile.TemporaryDirectory() as folder:
        for name, body in files.items():
            (Path(folder) / name).write_text(body, encoding="utf-8")
        return oneoff_audit.literals(Path(folder), "")


class Collecting(unittest.TestCase):
    def test_a_short_or_long_string_does_not_hide_the_next_one(self):
        found = literals_of({"a.cs": 'if (lang == "en" && actor.Name == "Nate") Play();\n'
                                     'var a = x ?? ""; if (n == "Nora") Play();\n'
                                     'Log("' + "long " * 18 + '", "Piper");\n',
                             "b.py": "if k == 'a' or name == 'Dogmeat':\n"})
        self.assertEqual(sorted(found), ["Dogmeat", "Nate", "Nora", "Piper"])

    def test_comment_marks_are_read_per_language(self):
        found = literals_of({"a.h": '#define COMPANION_NAME "Piper"\n#define TV_FORM 0x000BA640\n*out = "Codsworth";\n'
                                    '// "InAComment"\n * "InABlockComment"\nint x; // "Trailing"\n',
                             "b.py": '# "InAPythonComment"\n', "c.lua": '-- "InALuaComment"\n'})
        self.assertEqual(sorted(found), ["0x000BA640", "Codsworth", "Piper"])

    def test_hex_ids_with_a_c_suffix_are_collected(self):
        found = literals_of({"a.cpp": "a = 0x000BA640u;\nb = 0x000BA640UL;\nc = 0x21B3B;\n"})
        self.assertEqual(found, {"0x000BA640": [("a.cpp", 1), ("a.cpp", 2)], "0x21B3B": [("a.cpp", 3)]})

    def test_c_sharp_strings_inside_interpolation_and_after_a_verbatim_path_are_found(self):
        found = literals_of({"a.cs": 'Log($"sex {(female ? "SEX: NORA" : "SEX: NATE")}");\n'
                                     'string[] words = [@"\\lamps\\", "lantern"];\n'
                                     'if (on) { Say($"hello"); }\n'})
        self.assertLessEqual({"SEX: NORA", "SEX: NATE", "lantern"}, set(found))
        self.assertEqual(found["hello"], [("a.cs", 3)])

    def test_an_apostrophe_or_backtick_that_is_not_a_quote_hides_nothing(self):
        values = oneoff_audit.values
        self.assertEqual(values("if (ms > 10'000 && actor.name == \"Nate\" && id < 100'000) {", "a.cpp"), ["Nate"])
        self.assertEqual(values("fn pick<'a>(r: &R) -> bool { r.id == 0x000BA640 && r.name == \"Piper\" && check::<'a>() }", "a.rs"),
                         ["Piper", "0x000BA640"])
        self.assertEqual(values("""if (c == '"' || c == '\\'') name = "Nora"; // it's "InAComment\"""", "a.cpp"), ["Nora"])
        self.assertEqual(values('x = ` + y; name == "Nate"; z = `;', "a.java"), ["Nate"])
        self.assertEqual(values('Say("Mama Murphy\'s chair");', "a.cpp"), ["Mama Murphy's chair"])
        self.assertEqual(values("""f('"', "Nate");""", "a.cs"), ["Nate"])
        self.assertEqual(values('s := `raw " text`; n := "Nate"', "a.go"), ['raw " text', "Nate"])

    def test_single_quoted_names_are_kept_where_they_are_not_a_separator_or_lifetime(self):
        values = oneoff_audit.values
        self.assertEqual(values("if (sig == 'NPC_') return;", "a.cpp"), ["NPC_"])
        self.assertEqual(values("case 'DNAM': case 'FULL':", "a.cpp"), ["DNAM", "FULL"])
        for name in ("a.cs", "a.go", "a.java", "a.cpp"):
            self.assertEqual(values("  WHERE name = 'Nate' AND state = 'ACTIVE'", name), ["Nate", "ACTIVE"], name)
        self.assertEqual(values("  <actor name='Nate'/>", "a.kt"), ["Nate"])

    def test_a_value_repeated_on_one_line_is_one_place(self):
        found = literals_of({"a.js": 'x = `${a ? "Nora" : "Nora"} ${b === \'Nora\'} and a long enough tail to pass the length limit of a value`;\n'})
        self.assertEqual(found, {"Nora": [("a.js", 1)]})

    def test_strings_inside_a_template_are_found(self):
        line = 'const msg = `Welcome back, ${isNora ? "Nora" : "Nate"}! You have ${count} unread messages in your inbox and more`;'
        self.assertEqual(oneoff_audit.values(line, "a.ts"), ["Nora", "Nate"])
        line = "const msg = `Don't greet ${isNora ? 'Nora' : 'Nate'} twice, however many unread messages are in the inbox today`;"
        self.assertEqual(oneoff_audit.values(line, "a.js"), ["Nora", "Nate"])

    def test_c_sharp_interpolation_holes(self):
        values = oneoff_audit.values
        self.assertEqual(values('var url = $"{(secure ? "https://" : "http://")}{host}"; if (name == "Nate") Play();', "a.cs"),
                         ["Nate", "https://", "http://"])
        self.assertEqual(values('Log($"{(a ? new Foo { Name = "Nora" }.Name : "Nate")}");', "a.cs"), ["Nora", "Nate"])
        self.assertEqual(values('Log($"{(a ? new Foo { A = new B { C = "Nora" } }.Name : "Nate")}");', "a.cs"), ["Nora", "Nate"])
        self.assertEqual(values('F(@"a ""b"" c:\\", "Nate", "Piper");', "a.cs")[1:], ["Nate", "Piper"])

    def test_typed_hex_suffixes_and_php_hash_comments(self):
        self.assertEqual(oneoff_audit.values("let a = [0x000BA640u32, 0x000BA641i64, 0x000BA642_usize];", "a.rs"),
                         ["0x000BA640", "0x000BA641", "0x000BA642"])
        self.assertEqual(oneoff_audit.values('$x = "a#Nate"; # "InAComment"', "a.php"), ["a#Nate"])
        self.assertEqual(oneoff_audit.values("<div style=color:#fff><?= $x == 'Nate' ?></div>", "a.php"), ["Nate"])
        for line in ('# "InAComment"', 'f();# "InAComment"', 'if (x) {# "InAComment"', '}# "InAComment"', 'f(# "InAComment"', 'f()# "InAComment"'):
            self.assertEqual(oneoff_audit.values(line, "a.php"), [], line)

    def test_a_write_through_a_pointer_is_code_not_a_comment(self):
        self.assertEqual(oneoff_audit.values('    * out = "Codsworth";', "a.cpp"), ["Codsworth"])
        self.assertEqual(oneoff_audit.values(' * Returns "InAComment" when unset.', "a.cpp"), [])
        for ext in ("c", "cc", "cpp", "cxx", "h", "hh", "hpp", "inl", "rs", "go", "cs"):
            self.assertEqual(oneoff_audit.values(' * name = "Codsworth";', "a." + ext), ["Codsworth"], ext)
        for ext in ("java", "js", "ts", "php", "kt"):
            self.assertEqual(oneoff_audit.values(' * name = "InAComment";', "a." + ext), [], ext)


@unittest.skipUnless(NODE, "node is not installed")
class Page(unittest.TestCase):
    def test_a_failed_request_keeps_the_report_and_goes_on_polling(self):
        script = (Path(__file__).parent / "frontend/scripts/oneoff-audit.js").read_text(encoding="utf-8")
        run = subprocess.run([NODE, "-"], input=PAGE + script + SCENARIO, capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(run.returncode, 0, run.stderr)
        seen = json.loads(run.stdout)
        self.assertIn("2 calls to Claude failed", seen["failures"])
        self.assertNotIn("size limit", seen["failures"])
        self.assertIn("could not judge 3 places", seen["unsure"])
        self.assertIn("not complete", seen["unsure"])
        self.assertNotIn("size limit", seen["unsure"])
        self.assertIn("Skipped 1 files and 2 lines that are too large", seen["skipped"])
        self.assertIn("not complete", seen["skipped"])
        self.assertNotIn("size limit", seen["skipped"])
        self.assertNotIn("not complete", seen["clean"])
        self.assertIn("did not answer for 3 places", seen["partial"])
        self.assertIn("not complete", seen["partial"])
        self.assertNotIn("size limit", seen["partial"])
        for name, why in (("blip", "network blip"), ("again", "network blip"), ("busy", "Another one-off audit is running")):
            self.assertIn(why, seen[name]["text"], name)
            self.assertIn("Read 4 of 9", seen[name]["text"], name)
            self.assertEqual(seen[name]["timers"], 1, name)
        self.assertNotIn("Read 4 of 9", seen["other"]["text"])
        self.assertIn("checked 3 of 40", seen["repeats"])
        self.assertIn("Only a few places are checked for each value", seen["repeats"])


class Audit(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = tree(folder.name)

    def run_audit(self, run_claude, scope=""):
        report, saved = {"repo": "o/a", "scope": scope}, []
        with mock.patch.object(oneoff_audit, "PR", SimpleNamespace(run_claude=run_claude)), mock.patch.object(oneoff_audit.errorlog, "warn"):
            oneoff_audit.audit(self.root, report, lambda r: saved.append(r["read"]))
        return report

    def test_only_product_code_literals_are_collected(self):
        found = oneoff_audit.literals(self.root, "")
        self.assertEqual(sorted(found), sorted([TV, "Nate", "Nora", "started"]))
        self.assertEqual(found[TV], [("src/Tv.cs", 2), ("src/Tv.cs", 3)])

    def test_a_folder_outside_the_repository_is_refused(self):
        for scope in ("..", "src/../..", "missing"):
            with self.assertRaises(ValueError, msg=scope):
                oneoff_audit.literals(self.root, scope)

    def test_confirmed_places_are_listed_with_their_coverage(self):
        report = self.run_audit(model)
        self.assertEqual([(f["path"], f["line"], f["value"]) for f in report["findings"]],
                         [("src/Tv.cs", 2, TV), ("src/Tv.cs", 3, TV), ("src/Tv.cs", 4, "Nate")])
        self.assertEqual((report["literals"], report["read"], report["picked"], report["places"], report["checked"], report["failed"]), (4, 4, 3, 4, 4, 0))

    def test_what_the_plain_scan_flags_is_checked_before_what_only_the_model_picked(self):
        (self.root / ".pr-review").mkdir()
        (self.root / ".pr-review/one-off.json").write_text('{"terms": ["Nora"]}', encoding="utf-8")
        with mock.patch.object(oneoff_audit, "MAX_PLACES", 3):
            report = self.run_audit(model)
        self.assertEqual((report["places"], report["checked"]), (4, 3))
        self.assertEqual([(f["value"], f["line"]) for f in report["findings"]], [(TV, 2), (TV, 3)])

    def test_places_left_out_by_the_per_value_limit_are_counted(self):
        (self.root / "src/Many.cs").write_text('Name = "Nate";\n' * 40, encoding="utf-8")
        report = self.run_audit(model, "src/Many.cs")
        self.assertEqual((report["places"], report["checked"]), (40, 3))

    def test_a_huge_neighbouring_line_is_cut_before_it_is_sent(self):
        cited = "var pad = 0; " * 40 + 'Name = "Nate";'
        (self.root / "src/Wide.cs").write_text("x" * 50_000 + "\n" + cited + "\n", encoding="utf-8")
        prompts = []

        def spy(prompt, system, *rest):
            prompts.append(prompt)
            return model(prompt, system, *rest)
        self.run_audit(spy, "src/Wide.cs")
        self.assertIn(cited, prompts[-1])
        self.assertLess(max(map(len, prompts[-1].splitlines())), len(cited) + 10)

    def test_a_skipped_batch_shows_as_not_read(self):
        def flaky(prompt, system, *rest):
            if not flaky.failed:
                flaky.failed = True
                return "no json here"
            return model(prompt, system, *rest)
        flaky.failed = False
        with mock.patch.object(oneoff_audit, "PICK_BATCH", 2):
            report = self.run_audit(flaky)
        self.assertEqual((report["read"], report["literals"], report["failed"]), (2, 4, 1))

    def test_unverified_places_are_not_counted_as_checked(self):
        def unsure(prompt, system, *rest):
            if system == oneoff_audit.PICK_SYSTEM:
                return model(prompt, system, *rest)
            return json.dumps({"verdicts": [{"n": int(n), "verdict": "unverified", "reason": "?"} for n in re.findall(r'<item n="(\d+)"', prompt)]})
        report = self.run_audit(unsure)
        self.assertEqual((report["places"], report["checked"], report["unverified"], report["findings"]), (4, 0, 4, []))

    def test_places_the_model_left_out_of_its_answer_are_counted(self):
        def first_only(prompt, system, *rest):
            if system == oneoff_audit.PICK_SYSTEM:
                return model(prompt, system, *rest)
            return json.dumps({"verdicts": [{"n": 1, "verdict": "wrong", "reason": "no"}]})
        report = self.run_audit(first_only)
        self.assertEqual((report["places"], report["checked"], report["unanswered"], report["failed"]), (4, 1, 3, 0))

    def test_picks_that_are_not_item_numbers_are_a_failed_call(self):
        for answer in ('{"pick": ["1", "2", "3"]}', '{"pick": "1"}', '{"pick": {"1": true}}', '{"pick": null}', '{"pick": [99]}'):
            with self.assertRaises(ValueError, msg=answer):
                oneoff_audit.parse_picks(answer, 3)
        self.assertEqual(oneoff_audit.parse_picks('{"pick": []}', 3), [])
        self.assertEqual(oneoff_audit.parse_picks('{"pick": [2, "1", 2, 99]}', 3), [2])
        with self.assertRaises(RuntimeError):
            self.run_audit(lambda *a: '{"pick": ["1", "2", "3"]}')

    def test_a_folder_where_everything_was_too_large_says_so(self):
        (self.root / "big").mkdir()
        (self.root / "big/Huge.cs").write_text("x" * (oneoff_audit.MAX_FILE_BYTES + 1), encoding="utf-8")
        (self.root / "wide").mkdir()
        (self.root / "wide/Wide.cs").write_text("x" * 2001 + "\n" + "y" * 2001 + "\n", encoding="utf-8")
        for scope, said in (("big", "1 files and 0 lines"), ("wide", "0 files and 2 lines")):
            with self.assertRaisesRegex(oneoff_audit.NothingToAudit, said):
                self.run_audit(model, scope)
        with self.assertRaises(oneoff_audit.NothingToAudit) as empty:
            self.run_audit(model, "data")
        self.assertEqual(str(empty.exception), oneoff_audit.NOTHING_FOUND)

    def test_a_short_run_where_every_call_fails_is_not_done(self):
        with self.assertRaises(RuntimeError):
            self.run_audit(mock.Mock(side_effect=RuntimeError("quota")))

    def test_a_run_where_every_check_fails_is_not_done(self):
        def picks_only(prompt, system, *rest):
            if system == oneoff_audit.PICK_SYSTEM:
                return model(prompt, system, *rest)
            return "no json here"
        with self.assertRaises(RuntimeError):
            self.run_audit(picks_only)

    def test_files_and_lines_too_large_to_read_are_counted(self):
        (self.root / "src/Huge.cs").write_text('Name = "Hidden";\n' + "x" * oneoff_audit.MAX_FILE_BYTES, encoding="utf-8")
        (self.root / "src/Wide.cs").write_text("x" * 2001 + "\nshort\n" + "y" * 2001 + "\n", encoding="utf-8")
        report = self.run_audit(model)
        self.assertEqual((report["bigFiles"], report["longLines"], report["literals"]), (1, 2, 4))

    def test_repeated_failures_stop_the_audit_instead_of_reporting_nothing_found(self):
        with mock.patch.object(oneoff_audit, "PICK_BATCH", 1), self.assertRaises(RuntimeError):
            self.run_audit(mock.Mock(side_effect=RuntimeError("quota")))


class Routes(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        for target, name, value in ((pr, "DATA", Path(folder.name)), (pr, "REPOS", ["o/a"]), (pr, "checkout_refusal", lambda: "")):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.addCleanup(oneoff_audit.RUNNING.clear)

    def test_only_the_owner_reaches_it_and_reviewers_cannot_read_the_reports(self):
        path = "/review/api/oneoff-audit"
        self.assertIn(path, pr.OWNER_ROUTES)
        self.assertIn(path, pr.OWNER_READS)
        self.assertIs(pr.GET_ROUTES[path], oneoff_audit.get_route)
        self.assertIs(pr.POST_ROUTES[path], oneoff_audit.post_route)
        self.assertIn("work/oneoff-audit/**", pr.STATE_DENY)

    def test_unknown_repositories_are_refused(self):
        self.assertEqual(oneoff_audit.get_route("repo=o/other")[0], 400)
        with self.assertRaises(ValueError):
            oneoff_audit.post_route({"repo": "o/other"})

    def test_one_audit_runs_at_a_time_and_a_lost_one_reads_as_failed(self):
        with mock.patch.object(oneoff_audit.threading, "Thread") as thread:
            code, body = oneoff_audit.post_route({"repo": "o/a", "scope": " ./src/ "})
            with self.assertRaises(pr.Busy):
                oneoff_audit.post_route({"repo": "o/a"})
        thread.assert_called_once()
        self.assertEqual((code, body["report"]["status"], body["report"]["scope"]), (200, "running", "src"))
        oneoff_audit.RUNNING.clear()
        self.assertEqual(oneoff_audit.get_route("repo=o/a")[1]["report"]["status"], "failed")

    def finished_run(self, scope, answer=model):
        with tempfile.TemporaryDirectory() as folder:
            with mock.patch.object(oneoff_audit.codegraph_builds, "check_out", return_value=tree(folder)), \
                    mock.patch.object(oneoff_audit.codegraph_builds, "release"), mock.patch.object(pr, "run_claude", answer), \
                    mock.patch.object(oneoff_audit.errorlog, "warn"), mock.patch.object(oneoff_audit.errorlog, "report") as logged:
                oneoff_audit.run({"repo": "o/a", "scope": scope, "status": "running"})
        return oneoff_audit.load("o/a"), logged

    def test_a_bad_model_answer_is_logged_not_shown_as_a_folder_problem(self):
        with mock.patch.object(oneoff_audit, "PICK_BATCH", 1):
            report, logged = self.finished_run("", lambda *a: "no json here")
        self.assertEqual((report["status"], report["error"]), ("failed", "The audit failed. See Logs."))
        logged.assert_called_once()

    def test_a_bad_folder_is_explained_and_not_logged(self):
        report, logged = self.finished_run("missing")
        self.assertEqual((report["status"], report["error"]), ("failed", "That folder is not in the repository."))
        logged.assert_not_called()

    def test_a_folder_without_code_does_not_read_as_clean(self):
        report, logged = self.finished_run("data")
        self.assertEqual(report["status"], "failed")
        self.assertIn("No code", report["error"])
        logged.assert_not_called()

    def test_a_run_that_finishes_while_being_read_is_not_called_stopped(self):
        def read_text(**kwargs):
            oneoff_audit.RUNNING.clear()
            return json.dumps({"repo": "o/a", "status": "running"})
        oneoff_audit.RUNNING.add("o/a")
        with mock.patch.object(oneoff_audit, "report_file", return_value=SimpleNamespace(read_text=read_text)):
            self.assertEqual(oneoff_audit.load("o/a")["status"], "running")

    def test_a_run_checks_out_audits_and_releases(self):
        with tempfile.TemporaryDirectory() as folder:
            work = tree(folder)
            with mock.patch.object(oneoff_audit.codegraph_builds, "check_out", return_value=work), \
                    mock.patch.object(oneoff_audit.codegraph_builds, "release") as release, mock.patch.object(pr, "run_claude", model):
                oneoff_audit.RUNNING.add("o/a")
                oneoff_audit.run({"repo": "o/a", "scope": "src", "status": "running"})
        release.assert_called_once_with(work)
        report = oneoff_audit.load("o/a")
        self.assertEqual((report["status"], len(report["findings"])), ("done", 3))
        self.assertEqual(oneoff_audit.RUNNING, set())


class Mcp(Env):
    def test_the_tool_starts_an_audit_or_reads_the_last_one(self):
        with mock.patch.object(mcp_review, "api", return_value={"report": {"status": "running"}}) as api:
            data(call("codegraph_oneoff_audit", {"repo": "o/a", "start": True, "scope": "src"}))
            api.assert_called_with("POST", "/review/api/oneoff-audit", {"repo": "o/a", "scope": "src"})
            self.assertEqual(data(call("codegraph_oneoff_audit", {"repo": "o/a"}))["report"]["status"], "running")
            api.assert_called_with("GET", "/review/api/oneoff-audit?repo=o%2Fa")


if __name__ == "__main__":
    unittest.main()
