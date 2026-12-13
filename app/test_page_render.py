"""Checks the dashboard page itself: every Settings and Learning page renders in demo mode without a stray "null", with its own address and tabs."""
import base64
import glob
import hashlib
import io
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pr_review
import dashboard
from dashboard import render_dashboard

ROOT = Path(__file__).resolve().parent.parent
PAGE = render_dashboard()
# The self-hosted runner has no node on PATH, but ships its own (the same one tools/ci/checks.py uses).
NODE = shutil.which("node") or next(iter(sorted(glob.glob("/home/runner/externals/node*/bin/node"))), None)


class PageSource(unittest.TestCase):
    def test_dashboard_assembles_the_local_frontend(self):
        self.assertNotIn("<!-- include:", PAGE)
        for element in ("dashboard", "tbl", "htbl", "drawer", "settings", "learning", "logs", "ready", "live"):
            self.assertEqual(PAGE.count(f'id="{element}"'), 1, element)
        self.assertIn(":root{color-scheme:", PAGE)
        self.assertIn("function init()", PAGE)

    def test_only_the_pages_own_inline_scripts_may_run(self):
        handler = pr_review.Handler.__new__(pr_review.Handler)
        handler.wfile = io.BytesIO()
        with mock.patch.multiple(handler, create=True, send_response=mock.DEFAULT, send_header=mock.DEFAULT, end_headers=mock.DEFAULT) as sent:
            handler.reply(200, pr_review.PAGE, "text/html")
        policy = dict(c.args for c in sent["send_header"].call_args_list)["Content-Security-Policy"]
        allowed = next(part for part in policy.split("; ") if part.startswith("script-src "))
        self.assertNotIn("unsafe", allowed)
        served = handler.wfile.getvalue().decode("utf-8")
        scripts = re.findall(r"<script>(.*?)</script>", served, re.S)
        self.assertEqual(len(re.findall(r"<script\b", served, re.I)), len(scripts))
        for body in scripts:
            self.assertIn("'sha256-" + base64.b64encode(hashlib.sha256(body.encode("utf-8")).digest()).decode() + "'", allowed)
        self.assertIsNone(re.search(r"<[a-zA-Z][^<>]*\son[a-z]+\s*=|javascript:", served), "an inline handler would be blocked by the policy")

    def test_the_codegraph_page_insights_and_what_if_are_one_module(self):
        scripts = ROOT / "app" / "frontend" / "scripts"
        for name in ("codegraph-page", "codegraph-insights", "codegraph-whatif"):
            self.assertFalse((scripts / f"{name}.js").exists(), name)
        for entry in ("const CG = {", "const CG_INSIGHTS = (() => {", "const CG_WHATIF = (() => {", "function graphViewer("):
            self.assertEqual(PAGE.count(entry), 1, entry)

    def test_office_destructive_actions_ask_first_and_banned_users_get_unban(self):
        for prompt in ("Log out ${a.name}?", "Ban ${a.name}?", "It moves to the trash and can be restored from there.",
                       "Permanently delete training example", "Clear the Deputy activity log?"):
            self.assertEqual(PAGE.count(prompt), 1, prompt)
        self.assertIn('text: isBanned ? "Unban" : "Ban"', PAGE)
        self.assertIn('{ action: "unban", target: a.id }', PAGE)

    def test_codegraph_insights_fetch_uses_the_shared_call_with_its_timeout(self):
        self.assertNotIn("const resp = await fetch(url);", PAGE)
        self.assertEqual(PAGE.count("const res = await call(url);"), 1)

    def test_header_uses_the_bundled_garden_icon(self):
        mark = re.search(r'<span class="identity-mark" aria-hidden="true">(<svg\b.*?</svg>)</span>', PAGE, re.S)
        self.assertIsNotNone(mark)
        icon = ROOT / "app" / "frontend" / "assets" / "garden-icon.svg"
        self.assertEqual(mark[1], icon.read_text(encoding="utf-8").strip())
        self.assertIn('fill="url(#garden-mark-gradient)"', mark[1])
        self.assertNotIn("data:", mark[1])

    def test_missing_or_invalid_dashboard_include_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            template = Path(tmp) / "page.html"
            template.write_text("<!-- include: views/missing.html -->\n", encoding="utf-8")
            with self.assertRaises(FileNotFoundError):
                render_dashboard(template)
            template.write_text("<!-- include: ../outside.html -->\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Invalid dashboard include"):
                render_dashboard(template)

    def test_children_are_set_through_put(self):
        # replaceChildren shows a skipped (null) child as the text "null"; put() drops it. Only put() itself may call replaceChildren.
        calls = [m.start() for m in re.finditer(r"\.replaceChildren\(", PAGE)]
        inside = PAGE.index("function put(node, ...kids)")
        self.assertEqual(len(calls), 1, "use put(node, ...) instead of node.replaceChildren(...)")
        self.assertGreater(calls[0], inside)

    def test_settings_and_learning_have_no_vertical_menu_or_cards(self):
        self.assertNotIn('class: "spnav"', PAGE)
        self.assertNotIn('class: "spcard"', PAGE)
        self.assertNotIn("max-width:1200px", PAGE)
        self.assertIn('tabStrip("Settings sections"', PAGE)
        self.assertIn('tabStrip("Learning sections"', PAGE)


    def test_graph_is_drawn_without_loading_a_library(self):
        # The knowledge graph is plain SVG drawn by the page's own script: nothing is fetched from a CDN.
        self.assertNotIn("<script src", PAGE)
        self.assertIn('id: "brain", title: "Second Brain"', PAGE)

    def test_page_loads_no_image_the_content_security_policy_would_block(self):
        # The server's policy is default-src 'none' with img-src 'self' only (for chat uploads it serves itself), so a data: image, icon link or CSS url() to a file would be blocked: icons are inline SVG.
        policy = dashboard.security_policy(PAGE).split("; ")
        self.assertIn("default-src 'none'", policy)
        self.assertEqual([part for part in policy if part.startswith("img-src")], ["img-src 'self'"])
        for needle in ("<img", "data:image", "blob:", 'rel="icon"', "createElement(\"img\")", "new Image("):
            self.assertNotIn(needle, PAGE)
        self.assertEqual(re.findall(r"url\((?!#)[^)]*\)", PAGE), [])

    def test_server_work_is_never_described_as_the_viewers(self):
        # Reviews, keys and plans live on the server, which every developer shares; the page must not talk as if they ran on the viewer's computer.
        sources = PAGE + (ROOT / "app" / "presets.py").read_text() + (ROOT / "app" / "errorlog.py").read_text()
        for phrase in ("your claude", "your opencode", "your computer", "your own computer", "on this computer", "local computer",
                       "your github account", "your repositories"):
            self.assertNotIn(phrase, sources.lower())


@unittest.skipUnless(NODE, "node is not installed")
class PageRender(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        run = subprocess.run([NODE, str(ROOT / "tools" / "ci" / "page_render.js"), sys.executable], capture_output=True, text=True, encoding="utf-8", timeout=240)
        cls.report = json.loads(run.stdout or '{"ok": false, "failures": ["no output"]}')
        cls.stderr = run.stderr

    def test_every_page_renders_cleanly(self):
        self.assertTrue(self.report["ok"], "\n".join(self.report["failures"]) + self.stderr[-2000:])

    def test_settings_opens_on_its_first_section(self):
        page = self.report["pages"]["#settings"]
        self.assertEqual(page["address"], "#settings/presets")
        self.assertEqual(page["current"], ["Presets"])
        for name in ("Presets", "Providers and keys", "Repositories", "Reviewers", "Second check", "Reviewer quality", "Posting to GitHub", "Follow-up reviews", "Automation",
                     "Ready to merge", "Learning", "Reviewer notes"):
            self.assertIn(name, page["tabs"])

    def test_each_section_has_its_own_page_of_rows(self):
        for sub, title in (("providers", "Providers and keys"), ("repos", "Repositories"), ("reviewers", "Reviewers"), ("check", "Second check"), ("quality", "Reviewer quality"),
                           ("posting", "Posting to GitHub"), ("followup", "Follow-up reviews"), ("automation", "Automation"), ("ready", "Ready to merge"),
                           ("notes", "Reviewer notes")):
            page = self.report["pages"]["#settings/" + sub]
            self.assertEqual(page["title"], "Settings")
            self.assertEqual(page["section"], title)
            self.assertEqual(page["current"], [title])
            self.assertEqual(page["cards"], 0)
        for sub in ("providers", "repos", "reviewers", "check", "posting", "followup", "automation", "ready", "notes"):
            self.assertGreater(self.report["pages"]["#settings/" + sub]["rows"], 0, sub)

    def test_usage_is_a_menu_beside_the_theme_button_not_a_settings_tab(self):
        usage = self.report["pages"]["usage"]
        self.assertFalse(usage["tab"])
        self.assertTrue(usage["opened"])
        self.assertEqual(usage["expanded"], "true")
        self.assertEqual(usage["meters"], 9)
        self.assertEqual(usage["left"][:3], ["62% left", "39% left", "76% left"])
        self.assertTrue(usage["refresh"])
        self.assertTrue(usage["resets"])
        self.assertEqual(usage["cards"], 3)
        self.assertTrue(usage["closedAgain"])

    def test_ready_to_merge_page_lists_ready_and_not_ready_pull_requests(self):
        rd = self.report["pages"]["ready"]
        self.assertEqual((rd["opened"]["address"], rd["page"]["title"], rd["page"]["pressed"]), ("#ready", "Ready to merge", "true"))
        self.assertEqual(rd["page"]["ready"], ["example-org/example-tools#412", "example-org/example-repo#1030"])
        self.assertEqual(rd["page"]["marked"], 2)
        self.assertIn("2 open findings (A-F1, B-F2).", rd["page"]["reasons"])
        self.assertEqual(rd["page"]["merge_buttons"], 0)
        self.assertEqual(rd["page"]["notices"], [])
        self.assertIn("1 allowed finding open", rd["allows_low"]["chips"])
        self.assertTrue(any("switched off" in c for c in rd["allows_low"]["notices"]))
        self.assertEqual(rd["back"], {"address": "", "page_hidden": True, "pressed": "false", "list_shown": True})

    def test_live_review_page_shows_stages_and_output(self):
        live = self.report["pages"]["live"]
        running = live["running"]
        self.assertEqual(running["chip"], "Running")
        self.assertEqual(running["running"], 1)
        self.assertEqual(running["stages"][:3], ["Reading the pull request", "Fetching the diff", "Reading CI results"])
        self.assertIn("Elapsed", running["stats"])
        self.assertEqual(len(live["finished"]["stages"]), 9)
        self.assertEqual(live["queued"]["stats"][:2], ["Status", "Place in queue"])
        self.assertFalse(live["queued"]["stages_shown"])
        self.assertTrue(any(c.startswith("The review failed.") for c in live["failed"]["callouts"]))
        self.assertEqual(live["from_run_cell"]["address"], "#run/example-org/example-tools/398/opus")
        self.assertEqual(live["back"], {"address": "", "page_hidden": True, "list_shown": True})

    def test_run_cell_shows_the_stage_not_running(self):
        cells = {c["key"].split("#")[1]: c for c in self.report["pages"]["live"]["run_cells"]}
        self.assertTrue(cells["398"]["clock"])
        # The demo run moves on with the clock (the review stage ends 70 seconds in), so a slow runner can reach a later stage.
        self.assertRegex(cells["398"]["text"], r"^(Review by Opus 5\.5|Second check|Saving findings)")
        self.assertTrue(cells["395"]["text"].startswith("Queued, 1 of"))

    def test_learning_parts_have_their_own_pages(self):
        pages = [h for h in self.report["pages"] if h.startswith("#learning/")]
        self.assertGreaterEqual(len(pages), 5)
        for h in pages:
            self.assertEqual(len(self.report["pages"][h]["current"]), 1, h)

    def test_reviewers_tab_has_an_opencode_model_dropdown(self):
        page = self.report["pages"]["#settings/reviewers"]
        self.assertEqual(page["labels"], ["Reviewer", "OpenCode model", "Meta model", "Claude model", "Review depth"])
        self.assertEqual(page["selects"][0]["label"], "OpenCode model")
        self.assertGreater(len(page["selects"][0]["options"]), 1)

    def test_learning_opens_on_the_second_brain_and_the_graph_is_its_reviewer_map(self):
        self.assertEqual(self.report["pages"]["#learning"]["current"], ["Second Brain"])
        self.assertEqual(self.report["pages"]["#learning/graph"]["current"], ["Second Brain"])
        g = self.report["pages"]["graph"]
        self.assertGreaterEqual(g["dots"], 40)
        self.assertEqual(g["types"], ["center", "file", "hub", "kind", "lesson", "outcome", "pr", "repo", "reviewer", "rule"])
        self.assertGreaterEqual(g["hubs"], 8)
        self.assertEqual(g["empty_hubs"], [])
        self.assertEqual(g["overlaps"], [])
        self.assertFalse(g["page_select"])
        self.assertTrue(g["glow"])
        self.assertTrue(g["summary"][0].startswith("It has reviewed 6 pull requests across 2 repositories"))
        self.assertEqual(g["panel_empty"], "What it has learned so far")
        self.assertTrue(g["panel_read"])
        self.assertEqual(g["bad_positions"], 0)
        # Every label is written out in full, and the map opens big enough to read at a desktop size.
        self.assertEqual(g["cut"], [])
        self.assertTrue(g["hub_names"] and all(g["hub_names"]), g["hub_names"])
        self.assertGreaterEqual(g["fit"], 0.8)

    def test_learning_is_shared_across_repositories_with_an_optional_scope(self):
        g = self.report["pages"]["graph"]
        self.assertEqual(g["scopes"][0], "")
        self.assertTrue(g["one"]["scope"].startswith("repo:"))
        self.assertTrue(g["one"]["l4"])  # learned in both repositories
        self.assertFalse(g["one"]["l2"])  # learned in the other repository only

    def test_graph_side_panel_explains_a_lesson_and_can_undo_it(self):
        g = self.report["pages"]["graph"]
        self.assertEqual(g["picked"], "lesson:L4")
        self.assertEqual(g["panel_lesson"], "What it learned")
        self.assertIn("Missing docstring on public function", g["lesson_text"])
        self.assertIn("Undo", g["lesson_buttons"])
        self.assertGreater(g["evidence"], 0)
        self.assertEqual(g["after_undo"]["status"], "disabled")
        self.assertIn("faint", g["after_undo"]["cls"])
        self.assertTrue(g["after_undo"]["kept"])
        self.assertEqual(g["after_turn_on"], "active")

    def test_graph_keyboard_filters_search_and_empty_state(self):
        g = self.report["pages"]["graph"]
        self.assertEqual(g["keyboard"], {"picked": "kind:security", "head": "Security findings"})
        self.assertEqual(g["escape"], "")
        self.assertTrue(g["links_hidden"])
        self.assertEqual(g["hub"]["head"], "Lessons")

    def test_graph_side_panel_lists_dots_with_their_colours(self):
        # A browser refuses Object.assign(style, "background:...") and the panel crashed; the harness DOM now refuses it too.
        g = self.report["pages"]["graph"]
        groups = g["panel_groups"]
        self.assertGreaterEqual(groups["items"], 8)
        self.assertEqual(len(groups["colours"]), groups["items"])
        self.assertTrue(all(groups["colours"]), groups["colours"])
        self.assertGreater(g["hub"]["items"], 0)
        self.assertEqual(len(g["hub"]["colours"]), g["hub"]["items"])
        self.assertTrue(all(g["hub"]["colours"]), g["hub"]["colours"])
        self.assertRegex(g["search"], r"^\d+ match")
        self.assertEqual(g["scopes"][0], "")
        empty = g["empty"]
        self.assertTrue(empty["canvas"])
        self.assertGreaterEqual(empty["hubs"], 8)
        self.assertEqual(empty["overlaps"], [])
        self.assertTrue(empty["first"].startswith("Nothing reviewed yet"))

    def test_back_on_learning_returns_to_where_it_was_opened(self):
        self.assertEqual(self.report["pages"]["learning-back-from-settings"], {"address": "#settings/automation", "settings_open": True, "learning_open": False})
        self.assertEqual(self.report["pages"]["learning-back-from-list"], {"address": "", "settings_open": False, "learning_open": False})

    def test_every_option_of_every_setting_is_picked_and_saved_on_the_page(self):
        from test_settings_wiring import LEARNING_OPTIONS, SETTING_OPTIONS
        tried = {}
        for row in self.report["pages"]["options"]:
            self.assertTrue(row["ok"], row)
            tried.setdefault(row["key"], set()).add(row["value"])
        self.assertEqual(set(tried), set(SETTING_OPTIONS) | set(LEARNING_OPTIONS))
        for key, values in dict(SETTING_OPTIONS, **LEARNING_OPTIONS).items():
            if key != "opencode_model":  # the demo lists its own OpenCode models
                self.assertEqual(tried[key], {str(v).lower() if isinstance(v, bool) else str(v) for v in values}, key)
        self.assertGreaterEqual(len(tried["opencode_model"]), 3)

    def test_no_key_on_the_providers_page(self):
        text = self.report["pages"]["#settings/providers"]["text"]
        self.assertNotRegex(text, r"oc_sk_|sk-ant-|github_pat_|ghp_")

    def test_presets_page_lists_each_preset_as_a_row(self):
        page = self.report["pages"]["#settings/presets"]
        self.assertEqual((page["section"], page["current"], page["cards"]), ("Presets", ["Presets"], 0))
        self.assertEqual(page["rows"], 4)
        self.assertNotRegex(page["text"], r"oc_sk_|sk-ant-|github_pat_|ghp_")


    def test_repositories_can_be_added_and_removed_on_their_settings_page(self):
        rp = self.report["pages"]["repos_flow"]
        self.assertEqual(rp["rows"][0], "Add a repository")
        self.assertEqual(rp["remove_buttons"], len(rp["before"]))
        self.assertTrue(rp["bad_name_error"])
        self.assertIn("example-org/example-engine-ci", rp["after_add"])
        self.assertNotIn("example-org/example-engine-ci", rp["after_remove"])
        self.assertNotRegex(self.report["pages"]["#settings/repos"]["text"], r"oc_sk_|sk-ant-|github_pat_|ghp_")

    def test_logs_list_errors_newest_first_with_traces_closed(self):
        page = self.report["pages"]["#logs"]
        self.assertEqual(page["title"], "Logs")
        self.assertGreater(page["entries"], 0)
        self.assertGreater(page["traces"], 0)
        self.assertEqual(page["open_traces"], 0)
        self.assertEqual(page["times"], sorted(page["times"], reverse=True))
        self.assertEqual(page["cards"], 0)
        self.assertNotRegex(page["text"], r"oc_sk_|sk-ant-|github_pat_|ghp_")

    def test_each_log_source_has_its_own_tab(self):
        tabs = [h for h in self.report["pages"] if h.startswith("#logs/")]
        self.assertGreaterEqual(len(tabs), 7)
        for h in tabs:
            page = self.report["pages"][h]
            self.assertEqual(len(page["current"]), 1, h)
            self.assertEqual(len(set(page["sources"])), min(1, page["entries"]), h)

    def test_logs_resolve_moves_an_entry_between_open_and_resolved(self):
        lr = self.report["pages"]["logs_resolve"]
        self.assertEqual(lr["status"], "open")
        self.assertEqual([re.sub(r"\d+$", "", b["label"]) for b in lr["seg"]], ["Open", "Resolved", "All"])
        self.assertEqual(lr["seg"][0]["label"], f"Open{len(lr['open'])}")  # the counts count only what each list shows
        self.assertEqual([b["on"] for b in lr["seg"]], [True, False, False])
        self.assertNotIn("resolved", [r["status"] for r in lr["open"]])
        self.assertEqual({r["button"] for r in lr["open"]}, {"Resolve"})
        back = [r for r in lr["open"] if r["status"] == "reopened"]
        self.assertEqual(len(back), 1)
        self.assertIn("Came back after example-user resolved it", back[0]["text"])
        self.assertNotIn(lr["resolved_id"], [r["id"] for r in lr["open_after"]])
        self.assertEqual(len(lr["open_after"]), len(lr["open"]) - 1)
        self.assertIn(lr["resolved_id"], [r["id"] for r in lr["resolved"]])
        self.assertEqual({r["button"] for r in lr["resolved"]}, {"Reopen"})
        self.assertTrue(all("Resolved by example-user" in r["text"] for r in lr["resolved"]))
        self.assertNotIn(lr["resolved_id"], [r["id"] for r in lr["resolved_after_reopen"]])
        self.assertEqual(len(lr["all"]), len(lr["open"]) + len(lr["resolved"]) - 1)
        self.assertEqual(len(lr["open_end"]), len(lr["open"]))
        self.assertGreater(lr["warnings"], 0)

    def test_logs_back_returns_where_you_came_from(self):
        back = self.report["pages"]["back_from_logs"]
        self.assertEqual(back["to_settings"], "#settings/posting")
        self.assertEqual(back["to_list"], "")
        self.assertTrue(back["logs_hidden_after_settings"])
        self.assertTrue(back["logs_hidden_after_list"])
        self.assertTrue(back["list_shown"])
    def test_settings_are_hidden_from_anyone_but_the_owner(self):
        hidden = self.report["pages"]["settings_hidden"]
        self.assertTrue(hidden["button_hidden"])
        self.assertTrue(hidden["button_back_for_owner"])
        self.assertEqual(set(hidden["pages"]), {"settings", "presets", "repos", "reviewers", "posting", "automation", "notes"})
        for sub, page in hidden["pages"].items():
            self.assertEqual(page["address"], "", sub)
            self.assertTrue(page["hidden"], sub)
            self.assertTrue(page["list_shown"], sub)

    def test_settings_button_starts_hidden(self):
        # Nobody sees it flash before the server says who they are.
        self.assertIn('id="settingsBtn" type="button" aria-pressed="false" aria-controls="settings" hidden>', PAGE)

    def test_learning_switches_are_read_only_for_anyone_but_the_owner(self):
        ro = self.report["pages"]["learning_read_only"]
        self.assertEqual(set(ro), {"outcomes"})
        for sub, page in ro.items():
            self.assertTrue(page["says_owner_only"], sub)
            self.assertEqual(page["live_controls"], 0, sub)


if __name__ == "__main__":
    unittest.main()
