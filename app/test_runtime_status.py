"""Unit tests for runtime_status store, CRUD actions, live CodeGraph proof verification, HTML render, and MCP tools."""
import contextlib
import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import codegraph_store as cgs
import mcp_server
import pr_review as pr
import runtime_status


FIXTURE_SEED = {
    "version": 1,
    "meta": {"title": "Example Repo Runtime Audit", "engine_repo": "example-org/example-repo", "engine_ref": "main", "radicle_repo": "example-org/example-tools", "radicle_ref": "main"},
    "pages": [
        {"id": "boot", "group": "Core & Platform", "title": "Boot", "shortTitle": "Boot", "status": "live", "summary": "Boot.", "paths": ["opencw/scripts/Host"], "symbols": ["PlayHost"], "live": ["`PlayHost` gates startup."], "code_refs": []},
        {"id": "navmesh", "group": "World & Environment", "title": "Navmesh", "shortTitle": "Navmesh", "status": "partial", "summary": "Nav.", "paths": ["opencw/navigation"], "symbols": ["NavService"], "live": [], "code_refs": []},
    ],
    "parity_domains": [{"id": "core", "title": "Core", "rows": [{"id": "core-1", "feature": "Boot", "engine": "Partial", "radicle": "Partial", "evidence": "Verified in PlayHost", "code_refs": []}]}],
    "active_work": {},
    "changelog": [],
}


class RuntimeStatusTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        p = mock.patch.object(pr, "DATA", Path(self.tmp.name))
        p.start()
        self.addCleanup(p.stop)
        self.seed_path = Path(self.tmp.name) / "fixture-seed.json"
        self.seed_path.write_text(json.dumps(FIXTURE_SEED), encoding="utf-8")
        patcher = mock.patch.object(runtime_status, "SEED_PATH", self.seed_path)
        patcher.start()
        self.addCleanup(patcher.stop)
        runtime_status.bind(pr)

    def test_auto_seeds_builtin_defaults_when_no_seed_file(self):
        with mock.patch.object(runtime_status, "SEED_PATH", Path(self.tmp.name) / "missing-seed.json"):
            data = runtime_status.get_state()
        stats = runtime_status.summary_stats(data)
        self.assertEqual(stats["subsystems_total"], 0)
        self.assertEqual(stats["parity_total"], 0)
        self.assertEqual(data["active_work"], {})
        self.assertEqual([p["id"] for p in data["pages"]], ["overview", "parity"])
        self.assertTrue((pr.DATA / "runtime-status.json").is_file())

    def test_unreadable_store_is_kept_as_bad_and_logged_before_reseeding(self):
        with mock.patch.object(runtime_status, "SEED_PATH", Path(self.tmp.name) / "missing-seed.json"):
            runtime_status.get_state()
            store = pr.DATA / "runtime-status.json"
            store.write_text("{not json", encoding="utf-8")
            with mock.patch("errorlog.report") as report:
                data = runtime_status.get_state()
        self.assertEqual(report.call_count, 1)
        self.assertEqual(store.with_name("runtime-status.json.bad").read_text(encoding="utf-8"), "{not json")
        self.assertEqual(runtime_status.summary_stats(data)["subsystems_total"], 0)

    def test_available_graphs_scans_the_saved_folder_once_per_minute(self):
        runtime_status._GRAPHS_CACHE.clear()
        self.addCleanup(runtime_status._GRAPHS_CACHE.clear)
        with mock.patch.object(runtime_status, "_find_graph_for_repo", return_value=(None, None)) as find:
            runtime_status.available_graphs()
            runtime_status.available_graphs()
            self.assertEqual(find.call_count, 2)
            (pr.DATA / "savedgraphs").mkdir()
            runtime_status.available_graphs()
            self.assertEqual(find.call_count, 4)

    def test_live_active_work_syncs_from_open_prs_and_chat_tasks(self):
        fake_prs = [
            {"repo": "example-org/example-repo", "number": 2901, "title": "Fix PlayHost startup gate", "author": "alice", "draft": False, "sha": "abc123", "branch": "fix/playhost"},
        ]
        fake_tasks = {"tasks": [
            {"id": 99, "title": "Wire NavService runtime updates", "status": "in_progress", "owner": "agent:bob", "description": "navmesh slice"},
            {"id": 100, "title": "Already finished PlayHost item", "status": "done", "owner": "alice", "description": ""},
        ]}
        with mock.patch.dict(pr.PRS, {"data": fake_prs}), mock.patch("chat.list_tasks", return_value=fake_tasks):
            live = runtime_status.live_active_work()
        self.assertTrue(any(x["source"] == "pr" and x["who"] == "alice" and x["number"] == 2901 for x in live.get("boot", [])))
        self.assertTrue(any(x["source"] == "task" and x["who"] == "bob" and x["task_id"] == 99 for x in live.get("navmesh", [])))
        self.assertFalse(any(x.get("task_id") == 100 for x in live.get("boot", [])))

    def test_full_crud_on_subsystems_parity_active_work_and_code_refs(self):
        runtime_status.apply_action({
            "action": "upsert_subsystem",
            "id": "custom-net",
            "group": "Core & Platform",
            "title": "Custom Networking",
            "shortTitle": "Networking",
            "status": "partial",
            "summary": "WIP netcode.",
            "paths": ["opencw/Net"],
            "symbols": ["NetSession"],
            "live": ["Loopback works"],
            "partial": ["Replication partial"],
            "gaps": ["Lag comp"],
        }, actor="example-user", is_owner=True)
        data = runtime_status.get_state()
        sub = next(p for p in data["pages"] if p["id"] == "custom-net")
        self.assertEqual(sub["status"], "partial")

        runtime_status.apply_action({
            "action": "set_active_work",
            "id": "custom-net",
            "items": [{"who": "Juniper", "cls": "juniper", "what": "PR #2800 netcode"}],
        }, actor="agent:juniper", is_owner=False)
        self.assertEqual(runtime_status.get_state()["active_work"]["custom-net"][0]["who"], "Juniper")

        runtime_status.apply_action({
            "action": "add_code_ref",
            "target_type": "subsystem",
            "target_id": "custom-net",
            "ref": {"repo": "example-org/example-repo", "path": "opencw/Net/NetSession.cs", "line": 42, "symbol": "NetSession", "claim": "Loopback works"},
        }, actor="agent:juniper", is_owner=False)
        sub = next(p for p in runtime_status.get_state()["pages"] if p["id"] == "custom-net")
        self.assertEqual(len(sub["code_refs"]), 1)
        self.assertEqual(sub["code_refs"][0]["line"], 42)

        dom_id = data["parity_domains"][0]["id"]
        row_id = data["parity_domains"][0]["rows"][0]["id"]
        runtime_status.apply_action({
            "action": "upsert_parity_row",
            "domain_id": dom_id,
            "row_id": row_id,
            "engine": "Working Live",
            "evidence": "Verified in PlayHost",
        }, actor="agent:juniper", is_owner=False)
        updated_row = next(r for r in runtime_status.get_state()["parity_domains"][0]["rows"] if r["id"] == row_id)
        self.assertEqual(updated_row["engine"], "Working Live")

        with self.assertRaises(PermissionError):
            runtime_status.apply_action({"action": "delete_subsystem", "id": "custom-net"}, actor="member", is_owner=False)
        runtime_status.apply_action({"action": "delete_subsystem", "id": "custom-net"}, actor="owner", is_owner=True)
        self.assertFalse(any(p["id"] == "custom-net" for p in runtime_status.get_state()["pages"]))

    def test_steps_are_cleaned_kept_out_of_subsystem_counts_and_removable(self):
        before = runtime_status.summary_stats(runtime_status.get_state())["subsystems_total"]
        runtime_status.apply_action({
            "action": "upsert_subsystem", "id": "demo", "group": "Summary", "title": "Demo", "status": "partial",
            "steps": [{"name": "Start", "status": "live", "pct": 140, "done": "yes", "who": "  intro-elevator  ",
                       "prs": ["https://github.com/o/r/pull/1", "", 7]},
                      {"name": "Pod", "status": "bogus", "pct": "x"}, {"name": ""}, "junk"],
        }, actor="owner", is_owner=True)
        page = next(p for p in runtime_status.get_state()["pages"] if p["id"] == "demo")
        self.assertEqual(page["steps"], [
            {"name": "Start", "status": "live", "pct": 100, "done": "yes", "left": "",
             "who": "intro-elevator", "prs": ["https://github.com/o/r/pull/1", "7"]},
            {"name": "Pod", "status": "partial", "pct": 0, "done": "", "left": ""},
        ])
        self.assertEqual(runtime_status.summary_stats(runtime_status.get_state())["subsystems_total"], before)
        runtime_status.apply_action({"action": "upsert_subsystem", "id": "demo", "steps": None}, actor="owner", is_owner=True)
        page = next(p for p in runtime_status.get_state()["pages"] if p["id"] == "demo")
        self.assertNotIn("steps", page)

    def test_verify_code_proof_queries_live_codegraph_sqlite(self):
        db_path = cgs.filename(pr, "example-org/example-repo")
        db_path.parent.mkdir(parents=True, exist_ok=True)
        with contextlib.closing(sqlite3.connect(db_path)) as db:
            db.execute("CREATE TABLE pr_graph_origin (repo TEXT, number INTEGER, sha TEXT)")
            db.execute("INSERT INTO pr_graph_origin VALUES ('example-org/example-repo', 2784, 'abc123456789')")
            db.execute("CREATE TABLE nodes (id TEXT, name TEXT, kind TEXT, file_path TEXT, start_line INTEGER)")
            db.execute("CREATE TABLE edges (source TEXT, target TEXT, kind TEXT)")
            db.execute("INSERT INTO nodes VALUES ('n1', 'PlayHost', 'class', 'opencw/scripts/Host/PlayHost.cs', 25)")
            db.execute("INSERT INTO nodes VALUES ('n2', 'TitleScreenHost', 'class', 'opencw/scripts/Session/TitleScreenHost.cs', 10)")
            db.execute("INSERT INTO edges VALUES ('n2', 'n1', 'calls')")
            db.commit()

        proof = runtime_status.verify_code_proof(subsystem_id="boot")
        self.assertTrue(proof["graphs"]["engine"]["indexed"])
        play_host = next(s for s in proof["symbols"] if s["symbol"] == "PlayHost")
        self.assertTrue(play_host["found"])
        self.assertEqual(play_host["file"], "opencw/scripts/Host/PlayHost.cs")
        self.assertEqual(play_host["line"], 25)
        self.assertEqual(play_host["callers"], 1)
        self.assertIn("abc123456789/opencw/scripts/Host/PlayHost.cs#L25", play_host["github_url"])

    def test_mcp_tools_registered_and_callable(self):
        for name in ("runtime_status_get", "runtime_status_verify", "runtime_status_update"):
            self.assertIn(name, mcp_server.TOOLS)
        ctx = mcp_server.Context(login="alice", owner=False, linear=False, director=False)
        res = mcp_server.call_tool({"name": "runtime_status_get", "arguments": {"subsystem_id": "boot"}}, ctx)
        self.assertFalse(res["isError"])
        self.assertIn("PlayHost", res["content"][0]["text"])
        call = {"name": "runtime_status_update", "arguments": {"action": "add_code_ref", "target_type": "subsystem", "target_id": "boot", "ref": {"symbol": "PlayHost", "path": "opencw/scripts/Host/PlayHost.cs", "line": 25, "claim": "Startup gating"}}}
        refused = mcp_server.call_tool(call, ctx)
        self.assertTrue(refused["isError"])
        self.assertIn("owner only", refused["content"][0]["text"])
        self.assertNotIn("runtime_status_update", {t["name"] for t in mcp_server.list_tools({}, ctx)["tools"]})
        upd = mcp_server.call_tool(call, mcp_server.Context(login="nomad", owner=True, linear=False, director=False))
        self.assertFalse(upd["isError"])

    def test_runtime_page_posts_carry_the_csrf_header(self):
        self.assertIn("'X-Requested-With': 'pr-review'", runtime_status.render_html(can_edit=True))

    def test_render_html_valid(self):
        html = runtime_status.render_html(can_edit=True)
        self.assertIn("Example Repo Runtime Audit", html)
        self.assertIn("const CAN_EDIT = true;", html)
        self.assertIn("/review/api/runtime/verify", html)


class _StoreCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        for p in (
            mock.patch.object(pr, "DATA", self.root / "data"),
            mock.patch.object(runtime_status, "SEED_PATH", self.root / "no-seed.json"),
        ):
            p.start()
            self.addCleanup(p.stop)
        runtime_status.bind(pr)

    def act(self, action, **kw):
        return runtime_status.apply_action(dict(kw, action=action), actor="tester")

    def sub(self, sid):
        return next((p for p in runtime_status.get_state()["pages"] if p["id"] == sid), None)

    def make_graph(self, path, nodes=(), edges=(), origin=None, saved_meta=None):
        path.parent.mkdir(parents=True, exist_ok=True)
        with contextlib.closing(sqlite3.connect(path)) as db:
            db.execute("CREATE TABLE nodes (id TEXT, name TEXT, kind TEXT, file_path TEXT, start_line INTEGER)")
            db.execute("CREATE TABLE edges (source TEXT, target TEXT, kind TEXT)")
            db.execute("CREATE TABLE pr_graph_origin (repo TEXT, number INTEGER, sha TEXT)")
            db.execute("CREATE TABLE saved_graph_origin (meta TEXT)")
            for n in nodes:
                db.execute("INSERT INTO nodes VALUES (?,?,?,?,?)", n)
            for e in edges:
                db.execute("INSERT INTO edges VALUES (?,?,'calls')", e)
            if origin:
                db.execute("INSERT INTO pr_graph_origin VALUES (?,?,?)", origin)
            if saved_meta is not None:
                db.execute("INSERT INTO saved_graph_origin VALUES (?)", (saved_meta,))
            db.commit()
        return path


class RuntimeStatusHelperTests(_StoreCase):
    def test_slug_normalises_truncates_and_falls_back(self):
        self.assertEqual(runtime_status._slug("  Hello, World!! "), "hello-world")
        self.assertEqual(runtime_status._slug("***"), "item")
        self.assertEqual(runtime_status._slug(None, "x"), "x")
        self.assertEqual(len(runtime_status._slug("a" * 100)), 64)

    def test_html_to_md_converts_known_tags_and_leaves_other_text(self):
        f = runtime_status._html_to_md
        self.assertEqual(f(5), 5)
        self.assertEqual(f("plain text"), "plain text")
        self.assertEqual(f("a &amp; b"), "a &amp; b")
        self.assertEqual(f("<code>a&lt;b</code> <strong>bold</strong> <em>it</em>"), "`a<b` **bold** *it*")
        self.assertEqual(f("<span>x</span>"), "<span>x</span>")

    def test_load_seed_falls_back_to_builtin_when_file_missing(self):
        seed = runtime_status._load_seed()
        self.assertEqual([p["id"] for p in seed["pages"]], ["overview", "parity"])
        self.assertEqual(seed["meta"]["engine_repo"], "example-org/example-repo")
        self.assertEqual(seed["parity_domains"], [])

    def test_load_seed_reads_file_when_present(self):
        path = self.root / "seed.json"
        path.write_text('{"version": 7, "pages": []}', encoding="utf-8")
        with mock.patch.object(runtime_status, "SEED_PATH", path):
            self.assertEqual(runtime_status._load_seed()["version"], 7)

    def test_normalize_fills_defaults_and_converts_html(self):
        data = runtime_status._normalize({
            "pages": [
                {"id": "a", "summary": "<code>X</code>", "live": ["<em>y</em>"], "table": {"rows": [["<strong>c</strong>", "d"]]}},
                "junk",
            ],
            "parity_domains": [{"id": "d1", "rows": [{"evidence": "<code>Z</code>"}, {"id": "keep"}, "junk"]}, "junk"],
        })
        self.assertEqual(data["version"], 1)
        self.assertEqual(data["meta"]["engine_ref"], "main")
        self.assertEqual(data["pages"][0]["code_refs"], [])
        self.assertEqual(data["pages"][0]["summary"], "`X`")
        self.assertEqual(data["pages"][0]["live"], ["*y*"])
        self.assertEqual(data["pages"][0]["table"]["rows"], [["**c**", "d"]])
        rows = data["parity_domains"][0]["rows"]
        self.assertEqual(rows[0]["id"], "d1-1")
        self.assertEqual(rows[0]["evidence"], "`Z`")
        self.assertEqual(rows[1]["id"], "keep")
        self.assertEqual(data["active_work"], {})
        self.assertEqual(data["changelog"], [])

    def test_normalize_non_dict_returns_seed(self):
        data = runtime_status._normalize(["not", "a", "dict"])
        self.assertEqual([p["id"] for p in data["pages"]], ["overview", "parity"])

    def test_get_state_recovers_from_corrupt_store(self):
        path = runtime_status.store_path()
        path.parent.mkdir(parents=True)
        path.write_text("{not json", encoding="utf-8")
        data = runtime_status.get_state()
        self.assertEqual([p["id"] for p in data["pages"]], ["overview", "parity"])
        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["pages"][0]["id"], "overview")

    def test_get_state_normalises_stored_partial_document(self):
        path = runtime_status.store_path()
        path.parent.mkdir(parents=True)
        path.write_text('{"pages": [{"id": "x"}]}', encoding="utf-8")
        data = runtime_status.get_state()
        self.assertEqual(data["pages"][0]["code_refs"], [])
        self.assertIn("Summary", data["groups"])

    def test_save_leaves_no_temp_files(self):
        runtime_status.get_state()
        self.assertEqual([p.name for p in runtime_status.store_path().parent.iterdir()], ["runtime-status.json"])

    def test_record_truncates_and_caps_changelog_newest_first(self):
        data = {"meta": {}}
        for i in range(runtime_status.MAX_CHANGELOG + 5):
            runtime_status._record(data, "x" * 100 if i == 0 else None, "act", "t" * 500, "d" * 500)
        log = data["changelog"]
        self.assertEqual(len(log), runtime_status.MAX_CHANGELOG)
        self.assertEqual(log[0]["by"], "unknown")
        self.assertEqual(len(log[0]["target"]), 120)
        self.assertEqual(len(log[0]["detail"]), 240)
        self.assertEqual(data["meta"]["updated_by"], "unknown")
        self.assertTrue(log[0]["at"].endswith("Z"))
        runtime_status._record(data, "y" * 100, "a", "t")
        self.assertEqual(len(data["meta"]["updated_by"]), 64)

    def test_clean_str_list(self):
        f = runtime_status._clean_str_list
        self.assertEqual(f("nope"), [])
        self.assertEqual(f([" a ", "", None, 0, "b" * 10], limit=10, max_len=3), ["a", "bbb"])
        self.assertEqual(f(["a", "b", "c"], limit=2), ["a", "b"])

    def test_clean_code_ref_validation_and_coercion(self):
        f = runtime_status._clean_code_ref
        self.assertIsNone(f("x"))
        self.assertIsNone(f({"repo": "r"}))
        ref = f({"path": "/a/b.cs", "line": "12", "claim": " c ", "note": "n"})
        self.assertEqual(ref, {"repo": "example-org/example-repo", "path": "a/b.cs", "line": 12, "symbol": "", "claim": "c", "note": "n"})
        self.assertEqual(f({"symbol": "S", "line": 0})["line"], 1)
        self.assertEqual(f({"symbol": "S", "line": -5})["line"], 1)
        self.assertIsNone(f({"symbol": "S", "line": "abc"})["line"])
        self.assertIsNone(f({"symbol": "S", "line": ""})["line"])
        self.assertEqual(f({"symbol": "S"}, "o/r")["repo"], "o/r")
        self.assertEqual(f({"symbol": "S", "repo": "x/y"}, "o/r")["repo"], "x/y")

    def test_clean_code_refs_drops_invalid_and_caps_at_40(self):
        self.assertEqual(runtime_status._clean_code_refs("x"), [])
        refs = [{"symbol": f"S{i}"} for i in range(50)] + [None]
        self.assertEqual(len(runtime_status._clean_code_refs(refs)), 40)
        self.assertEqual(len(runtime_status._clean_code_refs([{}, {"path": "a"}, 3])), 1)

    def test_subsystem_matchers_and_matching(self):
        paths, syms, words = runtime_status._subsystem_matchers({
            "id": "nav-mesh_core", "paths": ["/OpenCW/Nav/", "", "opencw/scripts"], "symbols": ["NavService", "ab", " "],
        })
        self.assertEqual(paths, ["opencw/nav", "opencw/scripts"])
        self.assertEqual(syms, ["navservice"])
        self.assertEqual(words, {"mesh"})
        m = runtime_status._matches_subsystem
        self.assertTrue(m("", ["opencw/nav"], paths, syms, words))
        self.assertTrue(m("", ["opencw/nav/a.cs"], paths, syms, words))
        self.assertFalse(m("", ["opencw/navigation/a.cs"], paths, syms, words))
        self.assertTrue(m("fix navservice bug", [], paths, syms, words))
        self.assertTrue(m("rebuild the mesh now", [], paths, syms, words))
        self.assertFalse(m("meshes are unrelated", [], paths, syms, words))

    def test_matchers_use_leaf_words_but_skip_generic_ones(self):
        _, _, words = runtime_status._subsystem_matchers({"id": "core-main", "paths": ["a/weather", "a/scripts", "x"]})
        self.assertEqual(words, {"weather"})

    def test_summary_stats_counts_and_scores(self):
        data = {
            "pages": [
                {"id": "overview"}, {"id": "parity"},
                {"id": "a", "status": "live"}, {"id": "b", "status": "partial"}, {"id": "c", "status": "stub"}, {"id": "d", "status": "stub"},
            ],
            "parity_domains": [{"rows": [
                {"engine": "Working Live", "radicle": "Full"},
                {"engine": "Partial", "radicle": "Partial"},
                {"engine": "Missing", "radicle": "N/A"},
            ]}],
        }
        s = runtime_status.summary_stats(data)
        self.assertEqual((s["subsystems_total"], s["subsystems_live"], s["subsystems_partial"], s["subsystems_stub"]), (4, 1, 1, 2))
        self.assertEqual((s["parity_total"], s["engine_live"], s["engine_partial"], s["engine_missing"], s["engine_score_pct"]), (3, 1, 1, 1, 50))
        self.assertEqual((s["radicle_applicable"], s["radicle_full"], s["radicle_partial"], s["radicle_missing"], s["radicle_score_pct"]), (2, 1, 1, 0, 75))

    def test_summary_stats_empty(self):
        s = runtime_status.summary_stats({})
        self.assertEqual((s["parity_total"], s["engine_score_pct"], s["radicle_score_pct"], s["subsystems_total"]), (0, 0, 0, 0))

    def test_extract_tokens_symbols_and_paths(self):
        syms, paths = runtime_status._extract_tokens(
            "<code>PlayHost.Start</code> `Net::Session` `lower` `--flag/x` `/abs/p` `opencw/scripts/Host.cs` "
            "`opencw/scripts/Host.cs` see src/engine/core.cpp and `x` `PlayHost`")
        self.assertEqual(syms, ["PlayHost", "Net"])
        self.assertEqual(paths, ["abs/p", "opencw/scripts/Host.cs", "src/engine/core.cpp"])

    def test_extract_tokens_pascal_fallback_only_when_no_code_symbols(self):
        syms, paths = runtime_status._extract_tokens("The <b>NavService</b> talks to Working PlayHost2Loader")
        self.assertEqual(syms, ["NavService", "PlayHost2Loader"])
        self.assertEqual(paths, [])
        self.assertEqual(runtime_status._extract_tokens(None), ([], []))

    def test_extract_tokens_caps_results(self):
        text = " ".join(f"`Sym{chr(65 + i)}x` `dir/f{i}.cs`" for i in range(26))
        syms, paths = runtime_status._extract_tokens(text)
        self.assertEqual((len(syms), len(paths)), (24, 16))


class RuntimeStatusLiveActiveWorkTests(_StoreCase):
    PAGES = {"pages": [
        {"id": "overview"}, {"id": "parity"},
        {"id": "nav-mesh", "paths": ["opencw/nav"], "symbols": ["NavService"]},
        {"id": "boot", "paths": [], "symbols": ["PlayHost"]},
    ], "active_work": {}}

    def run_live(self, prs=(), tasks=(), data=None, details=None, tasks_error=None):
        kw = {"side_effect": tasks_error} if tasks_error else {"return_value": {"tasks": list(tasks)}}
        with mock.patch.dict(pr.PRS, {"data": list(prs)}), \
                mock.patch.object(pr, "DETAILS", details or {}, create=True), \
                mock.patch("chat.list_tasks", **kw):
            return runtime_status.live_active_work(data or self.PAGES)

    def test_pr_matches_by_changed_file_and_reports_draft_state(self):
        row = {"repo": "org/Engine", "number": 5, "title": "Unrelated", "branch": "b", "user": "dana", "draft": True, "sha": "s1"}
        live = self.run_live(prs=[row], details={("org/Engine", 5, "s1"): {"files": ["OpenCW/Nav/a.cs", 7]}})
        self.assertEqual(list(live), ["nav-mesh"])
        item = live["nav-mesh"][0]
        self.assertEqual((item["who"], item["status"], item["source"]), ("dana", "draft", "pr"))
        self.assertEqual(item["what"], "Engine PR #5 (draft): Unrelated")
        self.assertEqual(item["url"], "https://github.com/org/Engine/pull/5")

    def test_pr_without_repo_and_explicit_url_and_dedupe(self):
        row = {"number": 9, "title": "PlayHost fix", "head": "h", "url": "http://x/9"}
        live = self.run_live(prs=[row, dict(row), "junk"])
        self.assertEqual(len(live["boot"]), 1)
        self.assertEqual(live["boot"][0]["what"], "PR #9 (open): PlayHost fix")
        self.assertEqual((live["boot"][0]["who"], live["boot"][0]["url"]), ("unknown", "http://x/9"))
        self.assertEqual(self.run_live(prs=[{"number": 1, "title": "x"}]), {})

    def test_tasks_owner_resolution_status_filter_and_defaults(self):
        tasks = [
            {"id": 1, "title": "PlayHost a", "status": "Cancelled", "owner": "x"},
            {"id": 2, "title": "PlayHost b", "status": "Archived"},
            {"id": 3, "title": "PlayHost c", "created_by": "agent:carol"},
            {"id": 4, "title": "other", "description": "uses NavService", "status": "blocked", "owner": "erin"},
            {"id": 5, "title": "nothing relevant"},
            "junk",
        ]
        live = self.run_live(tasks=tasks)
        self.assertEqual([(x["task_id"], x["who"], x["status"]) for x in live["boot"]], [(3, "carol", "open")])
        self.assertEqual(live["boot"][0]["what"], "Task #3 (open): PlayHost c")
        self.assertEqual([(x["task_id"], x["who"], x["status"]) for x in live["nav-mesh"]], [(4, "erin", "blocked")])
        unassigned = self.run_live(tasks=[{"id": 6, "title": "PlayHost d"}])
        self.assertEqual(unassigned["boot"][0]["who"], "unassigned")

    def test_chat_failure_is_ignored(self):
        row = {"repo": "o/r", "number": 1, "title": "PlayHost"}
        live = self.run_live(prs=[row], tasks_error=RuntimeError("down"))
        self.assertEqual(len(live["boot"]), 1)
        self.assertEqual(live["boot"][0]["source"], "pr")

    def test_pinned_items_added_only_for_known_valid_entries(self):
        data = dict(self.PAGES, active_work={
            "boot": [{"who": "Juniper", "what": "wiring"}, {"who": "", "what": "no who"}, {"who": "a"}, "junk", {"who": "Juniper", "what": "wiring"}],
            "ghost": [{"who": "x", "what": "y"}],
            "nav-mesh": "not a list",
        })
        live = self.run_live(data=data)
        self.assertEqual(live, {"boot": [{"who": "Juniper", "source": "pinned", "status": "pinned", "what": "wiring"}]})

    def test_live_active_work_defaults_to_stored_state(self):
        self.act("upsert_subsystem", id="zz", title="Zeta", paths=["zz/zeta"], symbols=["ZetaThing"])
        self.act("set_active_work", id="zz", items=[{"who": "w", "what": "doing"}])
        with mock.patch.dict(pr.PRS, {"data": []}), mock.patch("chat.list_tasks", return_value={}):
            live = runtime_status.live_active_work()
        self.assertEqual(live["zz"][0]["source"], "pinned")


class RuntimeStatusGraphLookupTests(_StoreCase):
    ENGINE = "example-org/example-repo"

    def test_returns_none_when_not_bound_or_store_missing(self):
        with mock.patch.object(runtime_status, "_pr", return_value=None):
            self.assertEqual(runtime_status._find_graph_for_repo(self.ENGINE), (None, None))
        with mock.patch.dict("sys.modules", {"codegraph_store": None}):
            self.assertEqual(runtime_status._find_graph_for_repo(self.ENGINE), (None, None))
        self.assertEqual(runtime_status._find_graph_for_repo(self.ENGINE), (None, None))

    def test_direct_graph_returns_sha_or_main(self):
        path = self.make_graph(cgs.filename(pr, self.ENGINE), origin=(self.ENGINE, 1, "deadbeef"))
        self.assertEqual(runtime_status._find_graph_for_repo(self.ENGINE), (path, "deadbeef"))
        path2 = self.make_graph(cgs.filename(pr, "o/other"))
        self.assertEqual(runtime_status._find_graph_for_repo("o/other"), (path2, "main"))

    def test_corrupt_direct_graph_falls_through_to_saved_graphs(self):
        direct = cgs.filename(pr, self.ENGINE)
        direct.parent.mkdir(parents=True)
        direct.write_bytes(b"not a database")
        saved = self.make_graph(cgs.saved_file(pr, "g1"), saved_meta='{"source": "example-org/example-repo", "sha": "cafe"}')
        self.assertEqual(runtime_status._find_graph_for_repo(self.ENGINE), (saved, "cafe"))

    def test_saved_graph_matching_by_name_newest_wins_and_bad_ones_skipped(self):
        folder = cgs.saved_folder(pr)
        old = self.make_graph(folder / "old.db", saved_meta='{"name": "example-repo snapshot", "sha": "old1"}')
        new = self.make_graph(folder / "new.db", saved_meta='{"source": "x/example-repo", "sha": "new1"}')
        self.make_graph(folder / "empty.db")
        self.make_graph(folder / "badjson.db", saved_meta="{nope")
        self.make_graph(folder / "other.db", saved_meta='{"name": "unrelated", "source": "a/b"}')
        (folder / "garbage.db").write_bytes(b"xx")
        os.utime(old, (1000, 1000))
        os.utime(new, (2000, 2000))
        self.assertEqual(runtime_status._find_graph_for_repo(self.ENGINE), (new, "new1"))
        os.utime(new, (500, 500))
        self.assertEqual(runtime_status._find_graph_for_repo(self.ENGINE), (old, "old1"))

    def test_saved_graph_without_sha_defaults_to_main(self):
        g = self.make_graph(cgs.saved_file(pr, "g"), saved_meta='{"name": "example-repo"}')
        self.assertEqual(runtime_status._find_graph_for_repo(self.ENGINE), (g, "main"))

    def test_saved_folder_error_is_swallowed(self):
        with mock.patch.object(cgs, "saved_folder", side_effect=OSError("boom")):
            self.assertEqual(runtime_status._find_graph_for_repo(self.ENGINE), (None, None))

    def test_pr_module_is_imported_lazily_when_unbound(self):
        with mock.patch.object(runtime_status, "PR", None):
            self.assertIs(runtime_status._pr(), pr)

    def test_no_match_anywhere(self):
        self.make_graph(cgs.saved_file(pr, "g"), saved_meta='{"name": "zzz"}')
        self.assertEqual(runtime_status._find_graph_for_repo(self.ENGINE), (None, None))

    def test_available_graphs_reports_both_repos(self):
        self.act("update_meta", radicle_repo="o/Radicle", radicle_ref="rel")
        self.make_graph(cgs.filename(pr, self.ENGINE), origin=(self.ENGINE, 1, "abc"))
        out = runtime_status.available_graphs()
        self.assertEqual(out["engine"], {"repo": self.ENGINE, "indexed": True, "sha": "abc"})
        self.assertEqual(out["radicle"], {"repo": "o/Radicle", "indexed": False, "sha": "rel"})
        blank = runtime_status.available_graphs({"meta": {"engine_repo": "", "radicle_repo": ""}})
        self.assertEqual(blank["engine"], {"repo": self.ENGINE, "indexed": True, "sha": "abc"})
        self.assertEqual(blank["radicle"], {"repo": "example-org/example-tools", "indexed": False, "sha": "main"})


class RuntimeStatusQueryGraphTests(_StoreCase):
    NODES = [
        ("n1", "PlayHost", "class", "opencw/scripts/Host/PlayHost.cs", 25),
        ("n2", "PlayHostHelper", "function", "opencw/scripts/Host/Helper.cs", 5),
        ("n3", "Thing", "function", "opencw/a/Thing.cs", 1),
        ("n4", "Thing", "class", "opencw/a/ThingClass.cs", 9),
        ("n5", "NoLine", "class", None, None),
    ]
    EDGES = [("n2", "n1"), ("n3", "n1"), ("n3", "n4")]

    def query(self, symbols=(), paths=(), refs=(), sha="abc"):
        db = self.make_graph(self.root / "q.db", self.NODES, self.EDGES)
        return runtime_status._query_graph(db, "o/Repo", sha, list(symbols), list(paths), list(refs))

    def test_symbol_exact_match_prefers_class_and_counts_callers(self):
        syms, _, _ = self.query(["playhost", "Thing"])
        ph, thing = syms
        self.assertEqual((ph["found"], ph["matched"], ph["kind"], ph["callers"], ph["matches"]), (True, "PlayHost", "class", 2, 1))
        self.assertEqual(ph["file"], "opencw/scripts/Host/PlayHost.cs")
        self.assertEqual(ph["github_url"], "https://github.com/o/Repo/blob/abc/opencw/scripts/Host/PlayHost.cs#L25")
        self.assertEqual((thing["kind"], thing["file"], thing["matches"], thing["callers"]), ("class", "opencw/a/ThingClass.cs", 2, 1))

    def test_leading_slash_in_stored_paths_is_ignored_by_symbol_and_path_lookups(self):
        db = self.make_graph(self.root / "slash.db", [("n1", "Lead", "class", "/opencw/Lead.cs", 2), ("n2", "Tail", "class", "opencw/Tail.cs", 4)])
        syms, paths, _ = runtime_status._query_graph(db, "o/Repo", "abc", ["Lead"], ["opencw/Lead.cs", "opencw"], [])
        self.assertEqual(syms[0]["file"], "opencw/Lead.cs")
        self.assertEqual((paths[0]["found"], paths[0]["file_count"], paths[0]["sample_files"]), (True, 1, ["opencw/Lead.cs"]))
        self.assertEqual((paths[1]["file_count"], paths[1]["sample_files"]), (2, ["opencw/Lead.cs", "opencw/Tail.cs"]))

    def test_symbol_substring_fallback_missing_and_no_line(self):
        syms, _, _ = self.query(["Helper", "Nope", "NoLine"], sha="")
        helper, nope, noline = syms
        self.assertEqual((helper["found"], helper["matched"]), (True, "PlayHostHelper"))
        self.assertEqual(nope, {"symbol": "Nope", "found": False, "repo": "o/Repo", "sha": "main"})
        self.assertEqual((noline["file"], noline["line"]), ("", None))
        self.assertEqual(noline["github_url"], "https://github.com/o/Repo/blob/main/")

    def test_paths_directory_file_missing_and_blank(self):
        _, paths, _ = self.query(paths=["/opencw/scripts/", "opencw/scripts/Host/Helper.cs", "nope/dir", "", "  "])
        self.assertEqual(len(paths), 3)
        d, f, m = paths
        self.assertEqual((d["found"], d["file_count"]), (True, 2))
        self.assertEqual(d["sample_files"], ["opencw/scripts/Host/Helper.cs", "opencw/scripts/Host/PlayHost.cs"])
        self.assertEqual(d["github_url"], "https://github.com/o/Repo/tree/abc/opencw/scripts")
        self.assertEqual((f["found"], f["file_count"]), (True, 1))
        self.assertTrue(f["github_url"].startswith("https://github.com/o/Repo/blob/abc/"))
        self.assertEqual((m["found"], m["file_count"], m["sample_files"]), (False, 0, []))
        self.assertIn("/tree/", m["github_url"])

    def test_code_refs_resolution(self):
        refs = [
            {"repo": "o/Repo", "path": "/opencw/a/Thing.cs"},
            {"symbol": "PlayHost"},
            {"repo": "O/REPO", "path": "x/missing.cs", "symbol": "Ghost", "line": 7},
            {"path": "opencw/a/Thing.cs", "symbol": "Thing", "line": 3},
            {"repo": "other/Repo", "path": "opencw/a/Thing.cs"},
            {"claim": "nothing"},
        ]
        _, _, out = self.query(refs=refs)
        self.assertEqual(len(out), 5)
        by_path, by_sym, missing, both, empty = out
        self.assertEqual((by_path["found"], by_path["resolved_path"], by_path["resolved_line"]), (True, "opencw/a/Thing.cs", 1))
        self.assertEqual(by_path["github_url"], "https://github.com/o/Repo/blob/abc/opencw/a/Thing.cs#L1")
        self.assertEqual((by_sym["found"], by_sym["resolved_path"], by_sym["resolved_line"], by_sym["callers"]), (True, "opencw/scripts/Host/PlayHost.cs", 25, 2))
        self.assertEqual((missing["found"], missing["resolved_line"], missing["callers"]), (False, 7, 0))
        self.assertTrue(missing["github_url"].endswith("/x/missing.cs#L7"))
        self.assertEqual((both["found"], both["resolved_line"]), (True, 3))
        self.assertEqual((empty["found"], empty["github_url"], empty["claim"]), (False, "", "nothing"))
        self.assertEqual(by_path["sha"], "abc")


class RuntimeStatusVerifyTests(_StoreCase):
    ENGINE = "example-org/example-repo"
    RADICLE = "example-org/example-tools"

    def engine_graph(self):
        return self.make_graph(cgs.filename(pr, self.ENGINE), [
            ("e1", "PlayHost", "class", "opencw/scripts/Host/PlayHost.cs", 25),
        ], origin=(self.ENGINE, 1, "engsha"))

    def radicle_graph(self):
        return self.make_graph(cgs.filename(pr, self.RADICLE), [
            ("r1", "RadSym", "class", "radicle/src/Rad.cpp", 3),
            ("r2", "PlayHost", "class", "radicle/src/PlayHostShadow.cpp", 4),
        ], origin=(self.RADICLE, 1, "radsha"))

    def test_unknown_targets_raise(self):
        with self.assertRaisesRegex(ValueError, "subsystem 'nope' not found"):
            runtime_status.verify_code_proof(subsystem_id="nope")
        with self.assertRaisesRegex(ValueError, "parity feature 'nope' not found"):
            runtime_status.verify_code_proof(parity_id="nope")

    def test_no_graphs_gives_github_fallback_links(self):
        out = runtime_status.verify_code_proof(symbols=["PlayHost"], paths=["/opencw/a", "opencw/b/c.cs", " ", "opencw/a"])
        self.assertEqual((out["verified_count"], out["total_checked"], out["target"]), (0, 4, ""))
        self.assertFalse(out["graphs"]["engine"]["indexed"])
        self.assertEqual(out["graphs"]["engine"]["sha"], "main")
        sym = out["symbols"][0]
        self.assertEqual((sym["found"], sym["no_graph"], sym["sha"]), (False, True, "main"))
        self.assertEqual([p["github_url"] for p in out["paths"]], [
            f"https://github.com/{self.ENGINE}/tree/main/opencw/a",
            f"https://github.com/{self.ENGINE}/blob/main/opencw/b/c.cs",
            f"https://github.com/{self.ENGINE}/tree/main/opencw/a",
        ])

    def test_engine_graph_verifies_and_radicle_fills_gaps(self):
        self.engine_graph()
        self.radicle_graph()
        out = runtime_status.verify_code_proof(symbols=["PlayHost", "RadSym", "Ghost"], paths=["opencw/scripts", "radicle/src", "zzz"])
        found = {s["symbol"]: s for s in out["symbols"]}
        self.assertEqual((found["PlayHost"]["repo"], found["PlayHost"]["sha"]), (self.ENGINE, "engsha"))
        self.assertEqual((found["RadSym"]["found"], found["RadSym"]["repo"], found["RadSym"]["sha"]), (True, self.RADICLE, "radsha"))
        self.assertFalse(found["Ghost"]["found"])
        paths = {p["path"]: p for p in out["paths"]}
        self.assertEqual((paths["opencw/scripts"]["repo"], paths["radicle/src"]["repo"]), (self.ENGINE, self.RADICLE))
        self.assertFalse(paths["zzz"]["found"])
        self.assertEqual((out["verified_count"], out["total_checked"]), (4, 6))
        self.assertEqual((out["graphs"]["engine"]["sha"], out["graphs"]["radicle"]["sha"]), ("engsha", "radsha"))
        self.assertTrue(out["graphs"]["radicle"]["indexed"])

    def test_subsystem_target_uses_page_symbols_paths_and_refs(self):
        self.engine_graph()
        self.act("upsert_subsystem", id="boot", title="Boot Sequence", symbols=["PlayHost"], paths=["opencw/scripts/Host"],
                 code_refs=[{"path": "opencw/scripts/Host/PlayHost.cs", "line": 30}, {"repo": "elsewhere/x", "path": "q.cs"}])
        out = runtime_status.verify_code_proof(subsystem_id="boot")
        self.assertEqual(out["target"], "Boot Sequence")
        self.assertEqual([s["found"] for s in out["symbols"]], [True])
        self.assertEqual([p["found"] for p in out["paths"]], [True])
        self.assertEqual(len(out["code_refs"]), 1)
        self.assertEqual((out["code_refs"][0]["found"], out["code_refs"][0]["resolved_line"]), (True, 30))
        self.assertEqual((out["verified_count"], out["total_checked"]), (3, 3))

    def test_parity_target_extracts_tokens_from_evidence(self):
        self.engine_graph()
        self.act("add_parity_domain", name="Boot")
        self.act("upsert_parity_row", domain_id="boot", row_id="boot-1", feature="Startup gate",
                 evidence="`PlayHost` starts in `opencw/scripts/Host/PlayHost.cs`")
        out = runtime_status.verify_code_proof(parity_id="boot-1")
        self.assertEqual(out["target"], "Startup gate")
        self.assertEqual((out["symbols"][0]["symbol"], out["symbols"][0]["found"]), ("PlayHost", True))
        self.assertTrue(out["paths"][0]["found"])
        self.assertEqual(out["paths"][0]["github_url"], f"https://github.com/{self.ENGINE}/blob/engsha/opencw/scripts/Host/PlayHost.cs")

    def test_parity_target_without_feature_name_uses_id(self):
        self.act("add_parity_domain", name="Boot")
        self.act("upsert_parity_row", domain_id="boot", row_id="boot-1", feature="x")
        data = runtime_status.get_state()
        data["parity_domains"][0]["rows"][0]["feature"] = ""
        with mock.patch.object(runtime_status, "get_state", return_value=data):
            self.assertEqual(runtime_status.verify_code_proof(parity_id="boot-1")["target"], "boot-1")

    def test_code_refs_fall_back_to_github_links_when_nothing_verified(self):
        self.act("upsert_subsystem", id="boot", title="Boot", code_refs=[
            {"path": "a/b.cs", "line": 4},
            {"repo": self.RADICLE, "path": "/r/c.cpp"},
            {"symbol": "OnlySym"},
        ])
        out = runtime_status.verify_code_proof(subsystem_id="boot")
        a, r, s = out["code_refs"]
        self.assertEqual(a["github_url"], f"https://github.com/{self.ENGINE}/blob/main/a/b.cs#L4")
        self.assertEqual(r["github_url"], f"https://github.com/{self.RADICLE}/blob/main/r/c.cpp")
        self.assertEqual((s["github_url"], s["no_graph"], s["found"]), ("", True, False))
        self.assertEqual((out["verified_count"], out["total_checked"]), (0, 3))

    def test_fallback_link_uses_engine_ref_from_meta(self):
        self.act("update_meta", engine_ref="release-1")
        out = runtime_status.verify_code_proof(paths=["a/b.cs"])
        self.assertEqual(out["paths"][0]["sha"], "release-1")
        self.assertEqual(out["graphs"]["engine"]["sha"], "release-1")


class RuntimeStatusActionTests(_StoreCase):
    def setUp(self):
        super().setUp()
        self.act("upsert_subsystem", id="net", title="Networking", group="Gameplay & UI", status="live")
        self.act("add_parity_domain", name="Audio Stack")

    def reject(self, exc, pattern, action, **kw):
        before = runtime_status.get_state()
        with self.assertRaisesRegex(exc, pattern):
            self.act(action, **kw)
        self.assertEqual(runtime_status.get_state(), before)

    def test_body_validation(self):
        with self.assertRaisesRegex(ValueError, "JSON object"):
            runtime_status.apply_action([])
        with self.assertRaisesRegex(ValueError, "missing action"):
            runtime_status.apply_action({"action": "  "})
        self.reject(ValueError, "unknown action 'explode'", "explode")

    def test_update_meta_trims_truncates_and_ignores_unknown_and_none(self):
        data = self.act("update_meta", title="  New Title ", engine_pr="x" * 300, radicle_pr=None, bogus="no", radicle_abi=12)
        meta = data["meta"]
        self.assertEqual(meta["title"], "New Title")
        self.assertEqual(len(meta["engine_pr"]), 160)
        self.assertEqual(meta["radicle_pr"], "")
        self.assertNotIn("bogus", meta)
        self.assertEqual(meta["radicle_abi"], "12")
        self.assertEqual(meta["updated_by"], "tester")
        self.assertEqual(data["changelog"][0]["action"], "update_meta")

    def test_create_subsystem_defaults_and_clean_fields(self):
        sub = self.sub("net")
        self.assertEqual((sub["status"], sub["statusLabel"], sub["shortTitle"], sub["group"]), ("live", "Working Live", "Networking", "Gameplay & UI"))
        data = self.act("upsert_subsystem", title="Brand New Group Item", group="Fresh Group", paths=["a", "", "b"], summary=" s ",
                        code_refs=[{"symbol": "S"}, {}], table={"rows": [["x"]]}, statusLabel="Custom", fileCount="3 files")
        new = next(p for p in data["pages"] if p["id"] == "brand-new-group-item")
        self.assertEqual((new["status"], new["statusLabel"], new["paths"], new["summary"]), ("partial", "Custom", ["a", "b"], "s"))
        self.assertEqual((new["fileCount"], new["table"], len(new["code_refs"])), ("3 files", {"rows": [["x"]]}, 1))
        self.assertEqual(new["code_refs"][0]["repo"], "example-org/example-repo")
        self.assertIn("Fresh Group", data["groups"])
        self.assertEqual(data["changelog"][0]["action"], "create_subsystem")

    def test_create_subsystem_rejections(self):
        self.reject(ValueError, "title is required", "upsert_subsystem", id="fresh")
        self.reject(ValueError, "invalid status 'weird'", "upsert_subsystem", id="fresh", title="T", status="weird")

    def test_update_subsystem_fields(self):
        data = self.act("upsert_subsystem", id="net", group="New Group", title="Net 2", shortTitle="N2", summary="sum",
                        status="STUB", live=["a"], partial=["b"], gaps=["c", ""], symbols=["S"], paths=["p"],
                        code_refs=[{"path": "q.cs"}], table={"rows": []}, labels={"live": " L ", "proof": "P", "gaps": None, "zzz": "n"},
                        fileCount="9")
        sub = next(p for p in data["pages"] if p["id"] == "net")
        self.assertEqual((sub["group"], sub["title"], sub["shortTitle"], sub["summary"], sub["fileCount"]), ("New Group", "Net 2", "N2", "sum", "9"))
        self.assertEqual((sub["status"], sub["statusLabel"]), ("stub", "Missing / Stub"))
        self.assertEqual((sub["live"], sub["partial"], sub["gaps"], sub["symbols"], sub["paths"]), (["a"], ["b"], ["c"], ["S"], ["p"]))
        self.assertEqual(sub["code_refs"][0]["path"], "q.cs")
        self.assertEqual(sub["labels"], {"live": "L", "proof": "P"})
        self.assertIn("New Group", data["groups"])
        self.assertEqual(data["changelog"][0]["action"], "update_subsystem")
        self.assertEqual(data["changelog"][0]["detail"], "Net 2")

    def test_update_subsystem_keeps_explicit_status_label_and_ignores_bad_types(self):
        self.act("upsert_subsystem", id="net", status="partial", statusLabel="Half there", live="not a list", code_refs="no", group="  ")
        sub = self.sub("net")
        self.assertEqual((sub["status"], sub["statusLabel"], sub["group"]), ("partial", "Half there", "Gameplay & UI"))
        self.assertEqual(sub["live"], [])

    def test_update_subsystem_table_set_and_removed(self):
        self.act("upsert_subsystem", id="net", table={"rows": [["a"]]})
        self.assertEqual(self.sub("net")["table"], {"rows": [["a"]]})
        self.act("upsert_subsystem", id="net", table="ignored")
        self.assertEqual(self.sub("net")["table"], {"rows": [["a"]]})
        self.act("upsert_subsystem", id="net", table=None)
        self.assertNotIn("table", self.sub("net"))

    def test_update_subsystem_invalid_status_is_not_saved(self):
        self.reject(ValueError, "invalid status 'nope'", "upsert_subsystem", id="net", title="Changed", status="nope")
        self.assertEqual(self.sub("net")["title"], "Networking")

    def test_delete_subsystem(self):
        self.act("set_active_work", id="net", items=[{"who": "a", "what": "b"}])
        with self.assertRaises(PermissionError):
            runtime_status.apply_action({"action": "delete_subsystem", "id": "net"}, is_owner=False)
        for sid in ("", "overview", "parity"):
            self.reject(ValueError, "cannot delete overview or parity", "delete_subsystem", id=sid)
        self.reject(ValueError, "subsystem 'ghost' not found", "delete_subsystem", id="ghost")
        data = self.act("delete_subsystem", id="net")
        self.assertIsNone(self.sub("net"))
        self.assertNotIn("net", data["active_work"])
        self.assertEqual(data["changelog"][0]["action"], "delete_subsystem")

    def test_set_active_work_cleans_caps_and_clears(self):
        self.reject(ValueError, "subsystem 'ghost' not found", "set_active_work", id="ghost", items=[])
        self.reject(ValueError, "items must be a list", "set_active_work", id="net", items="x")
        items = [{"who": "w" * 60, "what": "t" * 500}, {"who": "", "what": "skip"}, {"who": "skip"}, "junk"] + [{"who": f"u{i}", "what": "x"} for i in range(20)]
        data = self.act("set_active_work", id="net", items=items)
        stored = data["active_work"]["net"]
        self.assertEqual(len(stored), 9)
        self.assertEqual((len(stored[0]["who"]), len(stored[0]["what"])), (40, 400))
        self.assertEqual(stored[1]["who"], "u0")
        self.assertEqual(data["changelog"][0]["detail"], "9 active worker(s)")
        data = self.act("set_active_work", id="net", items=[{"who": f"v{i}", "what": "x"} for i in range(20)])
        self.assertEqual(len(data["active_work"]["net"]), 12)
        data = self.act("set_active_work", id="net", items=[{"who": "", "what": ""}])
        self.assertNotIn("net", data["active_work"])

    def test_parity_row_create_defaults_and_ids(self):
        data = self.act("upsert_parity_row", domain_id="audio-stack", feature=" Mixer ", evidence=" e ", code_refs=[{"symbol": "Mix"}])
        row = data["parity_domains"][0]["rows"][0]
        self.assertTrue(row["id"].startswith("audio-stack-1-"))
        self.assertEqual((row["feature"], row["prio"], row["radicle"], row["engine"], row["evidence"]), ("Mixer", "P1", "Missing", "Missing", "e"))
        self.assertEqual(row["code_refs"][0]["symbol"], "Mix")
        data = self.act("upsert_parity_row", domain_id="audio-stack", row_id="custom-id", feature="F", prio="p0", radicle="N/A", engine="Partial")
        row = data["parity_domains"][0]["rows"][1]
        self.assertEqual((row["id"], row["prio"], row["radicle"], row["engine"]), ("custom-id", "P0", "N/A", "Partial"))
        self.assertEqual(data["changelog"][0]["detail"], "F (Partial)")

    def test_parity_row_create_rejections(self):
        self.reject(ValueError, "parity domain 'nope' not found", "upsert_parity_row", domain_id="nope", feature="F")
        self.reject(ValueError, "feature name is required", "upsert_parity_row", domain_id="audio-stack")
        self.reject(ValueError, "prio must be one of", "upsert_parity_row", domain_id="audio-stack", feature="F", prio="P9")
        self.reject(ValueError, "radicle must be one of", "upsert_parity_row", domain_id="audio-stack", feature="F", radicle="Maybe")
        self.reject(ValueError, "engine must be one of", "upsert_parity_row", domain_id="audio-stack", feature="F", engine="Maybe")

    def test_parity_row_update(self):
        self.act("upsert_parity_row", domain_id="audio-stack", row_id="r1", feature="Orig")
        data = self.act("upsert_parity_row", domain_id="audio-stack", row_id="r1", feature="Renamed", prio="p2", radicle="Full",
                        engine="Working Live", evidence="proof", code_refs=[{"path": "a.cs"}])
        row = data["parity_domains"][0]["rows"][0]
        self.assertEqual((row["feature"], row["prio"], row["radicle"], row["engine"], row["evidence"]), ("Renamed", "P2", "Full", "Working Live", "proof"))
        self.assertEqual(row["code_refs"][0]["path"], "a.cs")
        self.assertEqual(data["changelog"][0]["detail"], "Renamed -> Working Live")
        self.act("upsert_parity_row", domain_id="audio-stack", row_id="r1", prio=None, evidence=None, code_refs="bad")
        row = runtime_status.get_state()["parity_domains"][0]["rows"][0]
        self.assertEqual((row["prio"], row["evidence"], len(row["code_refs"])), ("P2", "proof", 1))

    def test_parity_row_update_rejections(self):
        self.act("upsert_parity_row", domain_id="audio-stack", row_id="r1", feature="Orig")
        for field, bad in (("prio", "P7"), ("radicle", "Nah"), ("engine", "Nah")):
            self.reject(ValueError, f"{field} must be one of", "upsert_parity_row", domain_id="audio-stack", row_id="r1", **{field: bad})

    def test_delete_parity_row(self):
        self.act("upsert_parity_row", domain_id="audio-stack", row_id="r1", feature="F")
        with self.assertRaises(PermissionError):
            runtime_status.apply_action({"action": "delete_parity_row", "domain_id": "audio-stack", "row_id": "r1"}, is_owner=False)
        self.reject(ValueError, "parity domain 'x' not found", "delete_parity_row", domain_id="x", row_id="r1")
        self.reject(ValueError, "parity row 'zz' not found", "delete_parity_row", domain_id="audio-stack", row_id="zz")
        data = self.act("delete_parity_row", domain_id="audio-stack", row_id="r1")
        self.assertEqual(data["parity_domains"][0]["rows"], [])

    def test_add_rename_delete_parity_domain(self):
        self.reject(ValueError, "domain name is required", "add_parity_domain", name=" ")
        self.reject(ValueError, "already exists", "add_parity_domain", name="Audio Stack")
        data = self.act("add_parity_domain", name="Other", id="Custom Id")
        self.assertEqual([d["id"] for d in data["parity_domains"]], ["audio-stack", "custom-id"])
        self.reject(ValueError, "new domain name is required", "rename_parity_domain", domain_id="custom-id", name="")
        self.reject(ValueError, "parity domain 'nope' not found", "rename_parity_domain", domain_id="nope", name="N")
        data = self.act("rename_parity_domain", id="custom-id", name="Renamed")
        self.assertEqual(data["parity_domains"][1]["name"], "Renamed")
        with self.assertRaises(PermissionError):
            runtime_status.apply_action({"action": "delete_parity_domain", "domain_id": "custom-id"}, is_owner=False)
        self.reject(ValueError, "parity domain 'nope' not found", "delete_parity_domain", domain_id="nope")
        data = self.act("delete_parity_domain", domain_id="custom-id")
        self.assertEqual([d["id"] for d in data["parity_domains"]], ["audio-stack"])

    def test_manage_group_add_rename_delete(self):
        self.reject(ValueError, "group name is required", "manage_group", op="add", name="")
        data = self.act("manage_group", op="add", name="Extras")
        self.assertEqual(data["groups"].count("Extras"), 1)
        self.assertEqual(self.act("manage_group", op="add", name="Extras")["groups"].count("Extras"), 1)
        for name, new in (("", "x"), ("Extras", ""), ("Ghost", "x")):
            self.reject(ValueError, "valid existing group name", "manage_group", op="rename", name=name, new_name=new)
        self.reject(ValueError, "cannot rename Summary", "manage_group", op="rename", name="Summary", new_name="S2")
        data = self.act("manage_group", op="rename", name="Gameplay & UI", new_name="Play")
        self.assertIn("Play", data["groups"])
        self.assertNotIn("Gameplay & UI", data["groups"])
        self.assertEqual(self.sub("net")["group"], "Play")
        with self.assertRaises(PermissionError):
            runtime_status.apply_action({"action": "manage_group", "op": "delete", "name": "Play"}, is_owner=False)
        self.reject(ValueError, "cannot delete that group", "manage_group", op="delete", name="Summary")
        self.reject(ValueError, "cannot delete that group", "manage_group", op="delete", name="Ghost")
        data = self.act("manage_group", op="delete", name="Play")
        self.assertNotIn("Play", data["groups"])
        self.assertEqual(self.sub("net")["group"], "Core & Platform")
        self.reject(ValueError, "op must be add, rename, or delete", "manage_group", op="shuffle")

    def test_delete_last_real_group_moves_pages_to_summary(self):
        self.act("manage_group", op="add", name="Only")
        state = runtime_status.get_state()
        state["groups"] = ["Summary", "Only"]
        state["pages"][-1]["group"] = "Only"
        runtime_status._save_unlocked(state)
        self.act("manage_group", op="delete", name="Only")
        self.assertEqual(self.sub("net")["group"], "Summary")

    def test_add_and_remove_code_refs_on_subsystem_and_parity(self):
        self.act("upsert_parity_row", domain_id="audio-stack", row_id="r1", feature="F")
        self.reject(ValueError, "path or symbol is required", "add_code_ref", target_id="net", ref={})
        self.reject(ValueError, "target_type must be", "add_code_ref", target_type="other", target_id="net", ref={"symbol": "S"})
        self.reject(ValueError, "subsystem 'ghost' not found", "add_code_ref", target_id="ghost", ref={"symbol": "S"})
        self.reject(ValueError, "parity 'ghost' not found", "add_code_ref", target_type="parity", target_id="ghost", ref={"symbol": "S"})
        self.act("add_code_ref", target_id="net", ref={"symbol": "S", "path": "/a.cs"})
        data = self.act("add_code_ref", target_type="parity", target_id="r1", path="b.cs", line=3)
        self.assertEqual(self.sub("net")["code_refs"][0]["path"], "a.cs")
        self.assertEqual(data["parity_domains"][0]["rows"][0]["code_refs"][0]["line"], 3)
        self.assertEqual(data["changelog"][0]["detail"], "b.cs")

        self.reject(ValueError, "target_type must be", "remove_code_ref", target_type="other", target_id="net", index=0)
        self.reject(ValueError, "subsystem 'ghost' not found", "remove_code_ref", target_id="ghost", index=0)
        for bad in (None, "0", 1, -1, 1.0):
            self.reject(ValueError, "invalid code_ref index", "remove_code_ref", target_id="net", index=bad)
        data = self.act("remove_code_ref", target_id="net", index=0)
        self.assertEqual(self.sub("net")["code_refs"], [])
        self.assertEqual(data["changelog"][0]["detail"], "removed a.cs")
        self.act("remove_code_ref", target_type="parity", target_id="r1", index=0)
        self.assertEqual(runtime_status.get_state()["parity_domains"][0]["rows"][0]["code_refs"], [])

    def test_reset_seed_requires_owner_and_restores_builtin_seed(self):
        with self.assertRaises(PermissionError):
            runtime_status.apply_action({"action": "reset_seed"}, is_owner=False)
        self.assertIsNotNone(self.sub("net"))
        data = self.act("reset_seed")
        self.assertIsNone(self.sub("net"))
        self.assertEqual(data["parity_domains"], [])
        self.assertEqual(data["changelog"][0]["action"], "reset_seed")
        self.assertEqual(runtime_status.get_state()["changelog"][0]["action"], "reset_seed")

    def test_changelog_is_capped_across_many_actions(self):
        for i in range(runtime_status.MAX_CHANGELOG + 3):
            self.act("update_meta", title=f"t{i}")
        log = runtime_status.get_state()["changelog"]
        self.assertEqual(len(log), runtime_status.MAX_CHANGELOG)
        self.assertEqual(runtime_status.get_state()["meta"]["title"], f"t{runtime_status.MAX_CHANGELOG + 2}")

    def test_render_html_respects_can_edit_flag(self):
        self.assertIn("const CAN_EDIT = false;", runtime_status.render_html(can_edit=False))

    def test_render_html_includes_demo_overview_bar_and_parity_header(self):
        html = runtime_status.render_html(can_edit=True)
        for token in (
            "function getSummaryProgressPages()",
            "function computePageProgress(page)",
            "${demoBlocks}",
            "Quick Filter Views",
            "data-stepfilter",
            "syncLiveBtn",
            "syncParityBtn",
            "liveCheckBadgeHtml",
        ):
            self.assertIn(token, html)

    def test_sync_and_verify_matches_prs_verifies_codegraph_and_promotes(self):
        self.act("add_parity_domain", id="d6", name="Combat")
        self.act("upsert_parity_row", domain_id="d6", row_id="d6-10", feature="Survival Mode", prio="P0", radicle="Full", engine="Missing", evidence="SurvivalController")
        self.act("upsert_parity_row", domain_id="d6", row_id="d6-11", feature="Throwables & Mines", prio="P1", radicle="Full", engine="Missing", evidence="ThrowableBridge")
        self.act("upsert_parity_row", domain_id="d6", row_id="d6-12", feature="Cover Nodes", prio="P1", radicle="Full", engine="Working Live", evidence="MissingSymbolXYZ")
        self.make_graph(
            cgs.filename(pr, "example-org/example-repo"),
            nodes=[
                ("n1", "SurvivalController", "class", "opencw/Services/SurvivalController.cs", 12),
                ("n2", "PlayHost", "class", "opencw/Host/PlayHost.cs", 40),
                ("n3", "ThrowableBridge", "class", "opencw/Combat/ThrowableBridge.cs", 18),
            ],
            edges=[("n2", "n1")],
            origin=("example-org/example-repo", 3433, "deadbeef1234"),
        )
        fake_prs = [
            {"number": 3433, "title": "Wire real Survival gates (d6-10)", "body": "", "merged_at": "2026-12-12T10:00:00Z", "merge_commit_sha": "deadbeef1234", "html_url": "https://github.com/example-org/example-repo/pull/3433"},
            {"number": 3575, "title": "Add Throwables and Mines combat runtime", "body": "", "merged_at": "2026-12-12T11:00:00Z", "merge_commit_sha": "cafe12345678", "html_url": "https://github.com/example-org/example-repo/pull/3575"},
            {"number": 3576, "title": "Closed unmerged draft (d6-10)", "body": "", "merged_at": None, "merge_commit_sha": "", "html_url": "https://github.com/example-org/example-repo/pull/3576"},
        ]
        def fake_gh(path, **_kw):
            if "example-repo" in path:
                return json.dumps(fake_prs).encode("utf-8")
            return b"[]"
        with mock.patch.object(pr, "gh", side_effect=fake_gh):
            report = runtime_status.sync_and_verify(max_prs=50, actor="tester")
        self.assertTrue(report["ok"])
        self.assertEqual(report["fetched_prs"]["engine"], 2)
        self.assertEqual(report["promoted_live"], [])
        self.assertEqual(report["promoted_partial"], [])
        d6 = next(d for d in runtime_status.get_state()["parity_domains"] if d["id"] == "d6")
        rows = {r["id"]: r for r in d6["rows"]}
        self.assertEqual(rows["d6-10"]["engine"], "Missing")
        self.assertEqual(rows["d6-10"]["live_check"]["state"], "stale_missing")
        self.assertEqual(rows["d6-10"]["live_check"]["total_callers"], 1)
        self.assertEqual(rows["d6-10"]["merged_prs"][0]["number"], 3433)
        self.assertEqual(rows["d6-11"]["engine"], "Missing")
        self.assertEqual(rows["d6-11"]["live_check"]["state"], "stale_missing")
        self.assertEqual(rows["d6-12"]["engine"], "Working Live")
        self.assertEqual(rows["d6-12"]["live_check"]["state"], "missing_proof")

        with mock.patch.object(pr, "gh", side_effect=fake_gh):
            report2 = runtime_status.sync_and_verify(max_prs=50, auto_promote=True, actor="tester")
        self.assertEqual(report2["promoted_live"], [])
        self.assertIn("d6-10 (#3433)", report2["promoted_partial"])
        d6 = next(d for d in runtime_status.get_state()["parity_domains"] if d["id"] == "d6")
        rows = {r["id"]: r for r in d6["rows"]}
        self.assertEqual(rows["d6-10"]["engine"], "Partial")

    def test_on_pr_merged_updates_row_and_ignores_unmerged_or_other_repo(self):
        self.act("add_parity_domain", id="d1", name="Core")
        self.act("upsert_parity_row", domain_id="d1", row_id="d1-9", feature="Co-Save Bridge", prio="P1", radicle="Full", engine="Missing", evidence="CoSaveGateway")
        self.assertIsNone(runtime_status.on_pr_merged("other/repo", {"number": 1, "merged": True, "title": "(d1-9)"}))
        self.assertIsNone(runtime_status.on_pr_merged("example-org/example-repo", {"number": 2, "merged": False, "title": "(d1-9)"}))
        res = runtime_status.on_pr_merged(
            "example-org/example-repo",
            {"number": 3604, "merged": True, "title": "Add Co-Save support (d1-9)", "merged_at": "2026-12-13T05:00:00Z", "merge_commit_sha": "abc999", "html_url": "https://github.com/example-org/example-repo/pull/3604"},
        )
        self.assertEqual(res["matched_rows"], ["d1-9"])
        d1 = next(d for d in runtime_status.get_state()["parity_domains"] if d["id"] == "d1")
        row = d1["rows"][0]
        self.assertEqual(row["engine"], "Missing")
        self.assertEqual(row["live_check"]["state"], "stale_missing")
        self.assertEqual(row["merged_prs"][0]["number"], 3604)


if __name__ == "__main__":
    unittest.main()
