"""features_api.py: Mission Control, CodeGraph health and blast radius, doc freshness, goal-PR links, goal code wiring and the feature list."""
import json
import shutil
import sqlite3
import tempfile
import time
import uuid
from pathlib import Path
from unittest import mock

import chat
import codegraph_builds
import codegraph_health
import features_api as fa
import goals
import mcp_server
import mission_control
import pr_review as pr
from fixtures import Base

NOW = int(time.time())
FILES = ["core/a.py", "core/b.py", "core/c.py", "ui/app.py", "lib/util.py"]
EDGES = [("core/a.py", "core/b.py"), ("core/b.py", "core/a.py"), ("ui/app.py", "core/a.py"), ("core/a.py", "lib/util.py")]


def make_graph(name="o/a", created=None, files=FILES, edges=EDGES, source="repository", summary=None, gid=None):
    """Write a saved CodeGraph database under the patched DATA folder and return its id."""
    gid = gid or uuid.uuid4().hex
    folder = pr.DATA / "savedgraphs"
    folder.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(folder / (gid + ".db"))
    db.executescript(
        "CREATE TABLE saved_graph_origin(meta TEXT); CREATE TABLE files(path TEXT);"
        "CREATE TABLE nodes(id TEXT, file_path TEXT, name TEXT, kind TEXT); CREATE TABLE edges(source TEXT, target TEXT, kind TEXT);"
    )
    meta = {"name": name, "source": source, "created": created if created is not None else NOW, "files": len(files), "sha": "abc123"}
    db.execute("INSERT INTO saved_graph_origin VALUES(?)", (json.dumps(meta),))
    node = {}
    for i, f in enumerate(files):
        node[f] = f"n{i}"
        db.execute("INSERT INTO files VALUES(?)", (f,))
        db.execute("INSERT INTO nodes VALUES(?,?,?,?)", (node[f], f, f"symbol_{i}_name", "function"))
    for src, dst in edges:
        db.execute("INSERT INTO edges VALUES(?,?,?)", (node[src], node[dst], "calls"))
    if summary is not None:
        db.execute("CREATE TABLE pr_graph_summary(summary TEXT)")
        db.execute("INSERT INTO pr_graph_summary VALUES(?)", (summary if isinstance(summary, str) else json.dumps(summary),))
    db.commit()
    db.close()
    return gid


def goal(gid="g1", title="Core work", **extra):
    return dict({"id": gid, "title": title, "segments": [{"id": "s1", "title": "Seg", "milestones": [{"id": "m1", "title": "Ship it", "done": False}]}]}, **extra)


class FeaturesBase(Base):
    def setUp(self):
        super().setUp()
        self.tmp = Path(tempfile.mkdtemp(prefix="features-api-"))
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))
        for patcher in (
            mock.patch.object(mission_control, "AUDIT_FILE", self.tmp / "audit.json"),
            mock.patch.object(mission_control, "TRASH_FILE", self.tmp / "trash.json"),
            mock.patch.object(codegraph_health, "HEALTH_FILE", self.tmp / "health.json"),
            mock.patch.object(pr, "SETTINGS_OWNERS", {"nomad"}),
            mock.patch.object(fa, "PR", pr),
            mock.patch.dict(fa._PR_FILES_CACHE, {}, clear=True),
            mock.patch.dict(fa._KNOWN_FILES_CACHE, {"ts": 0.0, "files": set()}),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def put_goals(self, *items):
        pr.write_json(goals.path(), {"goals": list(items)})

    def settle(self, lock):
        self.assertTrue(lock.acquire(timeout=10))
        lock.release()

    def fake_api(self, files_by_number):
        def api(path, accept, **kw):
            number = int(path.split("/pulls/")[1].split("/")[0])
            return json.dumps([{"filename": f} for f in files_by_number[number]])
        return mock.patch.object(pr, "api", side_effect=api)


class Helpers(FeaturesBase):
    def test_params_takes_first_value_and_keeps_blanks(self):
        self.assertEqual(fa._params("a=1&a=2&b="), {"a": "1", "b": ""})
        self.assertEqual(fa._params(None), {})
        self.assertEqual(fa._params(""), {})

    def test_match_goal_files_keeps_the_dot_of_hidden_folders(self):
        self.assertEqual(fa._match_goal_files([".github/ci.yml", "github/ci.yml"], [".github"]), [".github/ci.yml"])
        self.assertEqual(fa._match_goal_files(["src/a.py"], ["./src/"]), ["src/a.py"])
        self.assertEqual([goals.clean_path(s) for s in (".", "./", "./.", "/.github/", "\\a\\b")], ["", "", "", ".github", "a/b"])

    def test_common_dir_prefix(self):
        self.assertEqual(fa._common_dir_prefix([]), "")
        self.assertEqual(fa._common_dir_prefix(["top.py"]), "")
        self.assertEqual(fa._common_dir_prefix(["a/b/c.py", "a/b/d/e.py"]), "a/b")
        self.assertEqual(fa._common_dir_prefix(["a/x.py", "b/y.py"]), "")
        self.assertEqual(fa._common_dir_prefix(["a/b/c.py"]), "a/b")

    def test_match_goal_files_matches_exact_folder_suffix_and_bare_name(self):
        files = ["Core/A.py", "core/b.py", "ui/core/x.py", "lib/util.py", "util.py"]
        self.assertEqual(fa._match_goal_files(files, ["core/a.py"]), ["Core/A.py"])
        self.assertEqual(fa._match_goal_files(files, ["./core/"]), ["Core/A.py", "core/b.py"])
        self.assertEqual(fa._match_goal_files(files, ["core/x.py"]), ["ui/core/x.py"])
        self.assertEqual(fa._match_goal_files(files, ["util.py"]), ["lib/util.py", "util.py"])
        self.assertEqual(fa._match_goal_files(files, ["lib\\util.py", "", None, "lib"]), ["lib/util.py"])
        self.assertEqual(fa._match_goal_files(files, ["missing/"]), [])

    def test_goal_inferred_paths_from_title_description_and_children(self):
        g = goal(title="Refactor `core/a.py`", description="Move code under opencw/probes/ and see https://example.com/x/y", segments=[
            {"id": "s", "title": "Services/Papyrus cleanup", "milestones": [{"id": "m", "title": "split lib/util.py", "done": False}, "junk"]}, "junk"])
        refs = fa._goal_inferred_paths(g)
        for want in ("core/a.py", "opencw/probes", "Services/Papyrus", "lib/util.py"):
            self.assertIn(want, refs)
        self.assertNotIn("example.com/x/y", refs)
        self.assertEqual(fa._goal_inferred_paths({"title": "nothing to see"}), [])

    def test_goal_inferred_paths_caps_at_twenty(self):
        g = {"title": " ".join(f"dir{i}/file{i}.py" for i in range(40))}
        self.assertEqual(len(fa._goal_inferred_paths(g)), 20)

    def test_mcp_tool_group(self):
        cases = {"codegraph_audit": "Code Graphs", "goals_list": "Goals", "memory_save": "Second Brain Memory", "chat_post": "Chat & Docs Vault",
                 "director_ban": "Chat & Docs Vault", "github_read": "GitHub", "linear_issue": "Linear", "learning_stats": "Learning",
                 "review_pr_status": "PR Reviews", "agent_token_mint": "Agent Tokens & Admin", "ask_model": "Models & Utilities", None: "Models & Utilities"}
        for name, group in cases.items():
            self.assertEqual(fa._mcp_tool_group(name), group, name)


class PrFiles(FeaturesBase):
    def test_pr_files_parses_list_caches_and_skips_nameless_items(self):
        raw = json.dumps([{"filename": "a.py"}, {"filename": ""}, {"nope": 1}, "junk", {"filename": "b/c.py"}]).encode()
        with mock.patch.object(pr, "api", return_value=raw) as api:
            self.assertEqual(fa._pr_files("o/a", 7), ["a.py", "b/c.py"])
            self.assertEqual(fa._pr_files("o/a", "7"), ["a.py", "b/c.py"])
        self.assertEqual(api.call_count, 1)
        self.assertIn("/repos/o/a/pulls/7/files", api.call_args.args[0])
        self.assertEqual(api.call_args.kwargs["repo"], "o/a")

    def test_pr_files_accepts_an_already_parsed_list(self):
        with mock.patch.object(pr, "api", return_value=[{"filename": "x.py"}]):
            self.assertEqual(fa._pr_files("o/a", 1), ["x.py"])

    def test_pr_files_api_failure_gives_empty_list_and_is_cached(self):
        with mock.patch.object(pr, "api", side_effect=RuntimeError("down")) as api:
            self.assertEqual(fa._pr_files("o/a", 2), [])
            self.assertEqual(fa._pr_files("o/a", 2), [])
        self.assertEqual(api.call_count, 1)

    def test_pr_files_non_list_payload_gives_empty(self):
        with mock.patch.object(pr, "api", return_value=json.dumps({"message": "Not Found"})):
            self.assertEqual(fa._pr_files("o/a", 3), [])

    def test_pr_files_refetches_after_ttl(self):
        fa._PR_FILES_CACHE[("o/a", 4)] = (time.time() - fa._PR_FILES_TTL - 5, ["old.py"])
        with mock.patch.object(pr, "api", return_value=[{"filename": "new.py"}]):
            self.assertEqual(fa._pr_files("o/a", 4), ["new.py"])

    def test_pr_files_returns_a_copy_of_the_cache(self):
        fa._PR_FILES_CACHE[("o/a", 5)] = (time.time(), ["a.py"])
        fa._pr_files("o/a", 5).append("evil.py")
        self.assertEqual(fa._pr_files("o/a", 5), ["a.py"])


class OpenPrs(FeaturesBase):
    def rows(self, n):
        return [{"repo": "o/a", "number": i, "title": f"PR {i}"} for i in range(1, n + 1)]

    def test_skips_non_dict_rows_and_leaves_stored_rows_untouched(self):
        stored = [{"repo": "o/a", "number": 1}, "junk", None, {"title": "no repo"}]
        with mock.patch.dict(pr.PRS, {"data": stored}):
            out = fa._open_prs()
        self.assertEqual(out, [{"repo": "o/a", "number": 1}, {"title": "no repo"}])
        self.assertNotIn("files", stored[0])

    def test_attaches_fresh_cached_files_only(self):
        fa._PR_FILES_CACHE[("o/a", 1)] = (time.time(), ["a.py"])
        fa._PR_FILES_CACHE[("o/a", 2)] = (time.time() - fa._PR_FILES_TTL - 1, ["stale.py"])
        with mock.patch.dict(pr.PRS, {"data": self.rows(2)}):
            out = fa._open_prs()
        self.assertEqual(out[0]["files"], ["a.py"])
        self.assertNotIn("files", out[1])

    def test_include_files_warms_cache_in_background_for_at_most_25_prs(self):
        seen = []
        with mock.patch.dict(pr.PRS, {"data": self.rows(30)}), mock.patch.object(fa, "_pr_files", side_effect=lambda r, n: seen.append(n)):
            out = fa._open_prs(include_files=True)
            self.settle(fa._PR_FILES_REFRESHING)
        self.assertEqual(len(out), 30)
        self.assertEqual(sorted(seen), list(range(1, 26)))

    def test_no_second_warm_while_one_is_running(self):
        seen = []
        self.assertTrue(fa._PR_FILES_REFRESHING.acquire(blocking=False))
        try:
            with mock.patch.dict(pr.PRS, {"data": self.rows(3)}), mock.patch.object(fa, "_pr_files", side_effect=lambda r, n: seen.append(n)):
                fa._open_prs(include_files=True)
        finally:
            fa._PR_FILES_REFRESHING.release()
        self.assertEqual(seen, [])

    def test_without_include_files_nothing_is_fetched(self):
        with mock.patch.dict(pr.PRS, {"data": self.rows(3)}), mock.patch.object(fa, "_pr_files") as fetch:
            fa._open_prs()
        fetch.assert_not_called()
        self.assertTrue(fa._PR_FILES_REFRESHING.acquire(blocking=False))
        fa._PR_FILES_REFRESHING.release()


class SavedGraphs(FeaturesBase):
    def test_latest_graph_for_repo_picks_by_id_exact_name_tail_then_newest(self):
        saved = [
            {"id": "new", "name": "o/other", "source": "upload"},
            {"id": "exact", "name": "o/a", "source": "repository"},
            {"id": "tail", "name": "fork/a-thing", "source": "upload"},
        ]
        with mock.patch.object(codegraph_builds, "saved", return_value=saved):
            self.assertEqual(fa._latest_graph_for_repo(graph_id="tail")["id"], "tail")
            self.assertEqual(fa._latest_graph_for_repo(repo=" O/A ")["id"], "exact")
            self.assertEqual(fa._latest_graph_for_repo(repo="x/a-thing")["id"], "tail")
            self.assertEqual(fa._latest_graph_for_repo(repo="x/nomatch")["id"], "new")
            self.assertEqual(fa._latest_graph_for_repo(graph_id="gone")["id"], "new")
            self.assertEqual(fa._latest_graph_for_repo()["id"], "new")

    def test_latest_graph_for_repo_none_when_nothing_saved_or_listing_fails(self):
        self.assertIsNone(fa._latest_graph_for_repo(repo="o/a"))
        with mock.patch.object(codegraph_builds, "saved", side_effect=OSError("disk")):
            self.assertIsNone(fa._latest_graph_for_repo())

    def test_real_saved_graphs_are_found_newest_first(self):
        old = make_graph("o/a", created=NOW - 100)
        new = make_graph("o/b", created=NOW)
        self.assertEqual(fa._latest_graph_for_repo()["id"], new)
        self.assertEqual(fa._latest_graph_for_repo(repo="o/a")["id"], old)

    def test_load_summary_builds_from_nodes_and_edges(self):
        gid = make_graph()
        summary = fa._load_summary(gid)
        self.assertEqual(sorted(summary["files"]), sorted(FILES))
        self.assertIn(("core/a.py", "core/b.py"), {(e[0], e[1]) for e in summary["file_edges"]})

    def test_load_summary_prefers_stored_summary(self):
        stored = {"v": 4, "files": ["only.py"], "file_edges": [], "file_symbols": {}, "file_internal": {}}
        self.assertEqual(fa._load_summary(make_graph(summary=stored))["files"], ["only.py"])

    def test_load_summary_missing_graph_raises(self):
        with self.assertRaises(sqlite3.Error):
            fa._load_summary("f" * 32)

    def test_graph_file_paths_from_summary_then_from_nodes(self):
        self.assertEqual(fa._graph_file_paths(make_graph(summary={"files": ["x.py", "", 3, "y/z.py"]})), ["x.py", "y/z.py"])
        self.assertEqual(sorted(fa._graph_file_paths(make_graph())), sorted(FILES))
        self.assertEqual(sorted(fa._graph_file_paths(make_graph(summary="not json"))), sorted(FILES))
        self.assertEqual(sorted(fa._graph_file_paths(make_graph(summary={"files": []}))), sorted(FILES))


class KnownFiles(FeaturesBase):
    def test_refresh_collects_files_and_releases_the_lock(self):
        make_graph("o/a")
        self.assertTrue(fa._KNOWN_FILES_REFRESHING.acquire(blocking=False))
        known = fa._refresh_known_graph_files()
        self.assertEqual(known, set(FILES))
        self.assertEqual(fa._KNOWN_FILES_CACHE["files"], set(FILES))
        self.assertGreater(fa._KNOWN_FILES_CACHE["ts"], 0)
        self.assertTrue(fa._KNOWN_FILES_REFRESHING.acquire(blocking=False))
        fa._KNOWN_FILES_REFRESHING.release()

    def test_refresh_reads_only_first_graph_per_name_and_at_most_four_names(self):
        saved = [{"id": f"g{i}", "name": f"repo{i % 6}"} for i in range(12)]
        read = []
        self.assertTrue(fa._KNOWN_FILES_REFRESHING.acquire(blocking=False))
        with mock.patch.object(codegraph_builds, "saved", return_value=saved), mock.patch.object(fa, "_graph_file_paths", side_effect=lambda g: read.append(g) or [g + ".py"]):
            known = fa._refresh_known_graph_files()
        self.assertEqual(read, ["g0", "g1", "g2", "g3"])
        self.assertEqual(known, {"g0.py", "g1.py", "g2.py", "g3.py"})

    def test_refresh_skips_unreadable_graph(self):
        self.assertTrue(fa._KNOWN_FILES_REFRESHING.acquire(blocking=False))
        with mock.patch.object(codegraph_builds, "saved", return_value=[{"id": "bad", "name": "x"}, {"id": "ok", "name": "y"}]), \
                mock.patch.object(fa, "_graph_file_paths", side_effect=lambda g: (_ for _ in ()).throw(OSError("x")) if g == "bad" else ["ok.py"]):
            self.assertEqual(fa._refresh_known_graph_files(), {"ok.py"})

    def test_known_files_builds_synchronously_when_cache_is_empty(self):
        make_graph("o/a")
        self.assertEqual(fa._known_graph_files(), set(FILES))

    def test_known_files_empty_while_another_refresh_runs_with_nothing_cached(self):
        make_graph("o/a")
        self.assertTrue(fa._KNOWN_FILES_REFRESHING.acquire(blocking=False))
        try:
            self.assertEqual(fa._known_graph_files(), set())
        finally:
            fa._KNOWN_FILES_REFRESHING.release()

    def test_known_files_returns_fresh_cache_without_reading_graphs(self):
        fa._KNOWN_FILES_CACHE.update(ts=time.time(), files={"cached.py"})
        with mock.patch.object(codegraph_builds, "saved") as saved:
            self.assertEqual(fa._known_graph_files(), {"cached.py"})
        saved.assert_not_called()

    def test_stale_cache_is_served_while_a_background_refresh_runs(self):
        make_graph("o/a")
        fa._KNOWN_FILES_CACHE.update(ts=time.time() - fa._KNOWN_FILES_TTL - 5, files={"stale.py"})
        self.assertEqual(fa._known_graph_files(), {"stale.py"})
        self.settle(fa._KNOWN_FILES_REFRESHING)
        self.assertEqual(fa._KNOWN_FILES_CACHE["files"], set(FILES))

    def test_stale_cache_without_free_refresh_slot_is_still_served(self):
        fa._KNOWN_FILES_CACHE.update(ts=0.0, files={"stale.py"})
        self.assertTrue(fa._KNOWN_FILES_REFRESHING.acquire(blocking=False))
        try:
            self.assertEqual(fa._known_graph_files(), {"stale.py"})
        finally:
            fa._KNOWN_FILES_REFRESHING.release()


class Mission(FeaturesBase):
    def test_activity_tab_lists_audit_newest_first_and_nothing_else(self):
        mission_control.record_audit(actor="alice", source="dashboard", action="first")
        mission_control.record_audit(actor="bob", source="mcp", action="second")
        status, out = fa.get_mission("tab=activity")
        self.assertEqual(status, 200)
        self.assertEqual(list(out), ["audit"])
        self.assertEqual([e["action"] for e in out["audit"]], ["second", "first"])

    def test_trash_tab_lists_trash(self):
        mission_control.trash_item("goal", "g1", "Old goal", goal("g1"), deleted_by="nomad")
        status, out = fa.get_mission("tab=TRASH")
        self.assertEqual(status, 200)
        self.assertEqual(list(out), ["trash"])
        self.assertEqual(out["trash"][0]["item_id"], "g1")

    def test_radar_tab_reports_overlapping_open_prs(self):
        prs = [{"repo": "o/a", "number": n, "title": f"PR {n}", "files": ["core/a.py"]} for n in (1, 2)]
        with mock.patch.dict(pr.PRS, {"data": prs}):
            status, out = fa.get_mission("tab=radar")
        self.assertEqual(status, 200)
        self.assertEqual(list(out), ["radar"])
        self.assertIn("core/a.py", json.dumps(out["radar"]))

    def test_digest_tab_uses_hours_and_survives_bad_hours(self):
        self.put_goals(goal("g1"))
        with mock.patch.object(mission_control, "build_digest", return_value={"ok": True}) as build:
            self.assertEqual(fa.get_mission("tab=digest&hours=48")[1], {"digest": {"ok": True}})
            self.assertEqual(build.call_args.kwargs["hours"], 48)
            fa.get_mission("tab=digest&hours=abc")
            self.assertEqual(build.call_args.kwargs["hours"], 24)
            fa.get_mission("tab=digest&hours=99999")
            self.assertEqual(build.call_args.kwargs["hours"], 720)
            fa.get_mission("tab=digest&hours=-5")
            self.assertEqual(build.call_args.kwargs["hours"], 1)
        self.assertEqual(build.call_args.args[1][0]["id"], "g1")

    def test_digest_includes_latest_graph_health_and_docs(self):
        gid = make_graph("o/a")
        chat.save_upload("nomad", "spec.md", text="hello")
        with mock.patch.object(mission_control, "build_digest", return_value={}) as build:
            fa.get_mission("tab=digest")
        args = build.call_args.args
        self.assertEqual([d["name"] for d in args[3]], ["spec.md"])
        self.assertEqual(args[2], codegraph_health.get_history(repo="o/a", graph_id=gid, limit=10))

    def test_digest_pieces_that_fail_are_left_empty(self):
        with mock.patch.object(mission_control, "build_digest", return_value={}) as build, \
                mock.patch.object(goals, "load", side_effect=OSError), mock.patch.object(chat, "list_docs", side_effect=OSError), \
                mock.patch.object(chat, "shift_report", side_effect=OSError), mock.patch.object(fa, "_latest_graph_for_repo", side_effect=OSError):
            self.assertEqual(fa.get_mission("tab=digest")[0], 200)
        args = build.call_args.args
        self.assertEqual((args[1], args[2], args[3], build.call_args.kwargs["shift"]), ([], {}, [], None))

    def test_all_tab_has_every_section_and_unknown_tab_has_none(self):
        status, out = fa.get_mission("")
        self.assertEqual((status, sorted(out)), (200, ["audit", "digest", "radar", "trash"]))
        self.assertEqual(fa.get_mission("tab=bogus"), (200, {}))


class MissionTrash(FeaturesBase):
    def trash(self, kind, item_id, payload, blob=None):
        return mission_control.trash_item(kind, item_id, "Thing " + item_id, payload, deleted_by="nomad", blob_bytes=blob)["id"]

    def post(self, **body):
        return fa.post_mission_trash(body)

    def audit_actions(self):
        return [e["action"] for e in mission_control.list_audit()]

    def test_missing_unknown_and_unsafe_ids_are_refused(self):
        self.assertEqual(self.post(action="purge", _user="nomad"), (400, {"error": "trash id required"}))
        self.assertEqual(self.post(action="purge", id="tr_nothere", _user="nomad"), (404, {"error": "trash item not found"}))
        self.assertEqual(self.post(action="purge", id="../../etc", _user="nomad")[0], 404)

    def test_unknown_action_is_refused_and_keeps_item(self):
        tid = self.trash("goal", "g1", goal("g1"))
        self.assertEqual(self.post(action="explode", id=tid), (400, {"error": "unknown trash action"}))
        self.assertEqual(self.post(id=tid)[0], 400)
        self.assertEqual(len(mission_control.list_trash()), 1)

    def test_purge_is_owner_only(self):
        tid = self.trash("goal", "g1", goal("g1"))
        for user in ("", "alice", "NoMaD-not"):
            status, out = self.post(action="purge", id=tid, _user=user)
            self.assertEqual((status, out["error"]), (403, pr.owner_refusal()))
        self.assertEqual(len(mission_control.list_trash()), 1)
        self.assertEqual(self.audit_actions(), [])

    def test_purge_by_owner_removes_item_blob_and_records_audit(self):
        tid = self.trash("doc", "d1", {"id": "d1"}, blob=b"bytes")
        status, out = self.post(action=" PURGE ", id=tid, _user="Nomad")
        self.assertEqual((status, out["ok"], out["purged"], out["trash"]), (200, True, tid, []))
        self.assertIsNone(mission_control.get_trash_blob(tid))
        entry = mission_control.list_audit()[0]
        self.assertEqual((entry["action"], entry["actor"], entry["target"], entry["source"]), ("trash_purge", "Nomad", "d1", "dashboard"))

    def test_purge_refused_when_server_has_no_owner(self):
        tid = self.trash("goal", "g1", goal("g1"))
        with mock.patch.object(pr, "SETTINGS_OWNERS", set()):
            status, out = self.post(action="purge", id=tid, _user="nomad")
        self.assertEqual((status, out["error"]), (403, pr.NO_OWNER))

    def test_restore_goal_puts_it_back_unarchived_and_clears_trash(self):
        tid = self.trash("goal", "g1", dict(goal("g1"), archived=True, archived_at=5))
        status, out = self.post(action="restore", id=tid, _user="alice")
        self.assertEqual((status, out["restored"], out["kind"], out["trash"]), (200, "g1", "goal", []))
        saved = goals.load()
        self.assertEqual([g["id"] for g in saved], ["g1"])
        self.assertFalse(saved[0]["archived"])
        self.assertNotIn("archived_at", saved[0])
        self.assertEqual(self.audit_actions(), ["trash_restore"])

    def test_restore_goal_with_taken_id_fails_and_keeps_trash(self):
        self.put_goals(goal("g1"))
        tid = self.trash("goal", "g1", goal("g1", title="Other"))
        status, out = self.post(action="restore", id=tid)
        self.assertEqual((status, out), (400, {"error": "a goal with that id already exists"}))
        self.assertEqual(len(mission_control.list_trash()), 1)
        self.assertEqual(goals.load()[0]["title"], "Core work")
        self.assertEqual(self.audit_actions(), [])

    def test_restore_goal_with_bad_payload_fails(self):
        tid = self.trash("goal", "g1", {"title": "no id"})
        self.assertEqual(self.post(action="restore", id=tid), (400, {"error": "invalid goal trash payload"}))

    def test_restore_task_and_duplicate_task(self):
        tid = self.trash("task", "5", {"id": 5, "title": "Wire it", "status": "todo"})
        status, out = self.post(action="restore", id=tid, _user="alice")
        self.assertEqual((status, out["kind"]), (200, "task"))
        self.assertIn(5, [t["id"] for t in chat.list_tasks()["tasks"]])
        again = self.trash("task", "5", {"id": 5, "title": "Wire it", "status": "todo"})
        self.assertEqual(self.post(action="restore", id=again), (400, {"error": "a task with that id already exists"}))

    def test_restore_doc_brings_file_back_from_blob(self):
        rec = chat.save_upload("nomad", "spec.md", text="# Spec\nbody")
        aid = rec["id"]
        chat.delete_upload(aid, sender="nomad", owner=True)
        self.assertEqual(chat.list_docs()["docs"], [])
        item = mission_control.list_trash("doc")[0]
        status, out = self.post(action="restore", id=item["id"], _user="nomad")
        self.assertEqual((status, out["kind"], out["restored"]), (200, "doc", aid))
        self.assertEqual([d["id"] for d in chat.list_docs()["docs"]], [aid])
        self.assertEqual(chat.read_upload(aid)[1], b"# Spec\nbody")

    def test_restore_doc_with_bad_attachment_id_fails(self):
        tid = self.trash("doc", "d1", {"id": "../bad", "name": "x"})
        self.assertEqual(self.post(action="restore", id=tid), (400, {"error": "invalid attachment id"}))

    def test_restore_codegraph_must_be_rebuilt(self):
        tid = self.trash("codegraph", "cg1", {"id": "cg1"})
        status, out = self.post(action="restore", id=tid)
        self.assertEqual(status, 400)
        self.assertIn("cannot automatically restore codegraph", out["error"])
        self.assertEqual(len(mission_control.list_trash()), 1)


class CodegraphHealth(FeaturesBase):
    def test_no_graph_gives_empty_history(self):
        status, out = fa.get_codegraph_health("repo=o/a")
        self.assertEqual((status, out["snapshots"]), (200, []))

    def test_first_request_records_a_snapshot_from_the_saved_graph(self):
        gid = make_graph("o/a")
        status, out = fa.get_codegraph_health("repo=o/a")
        self.assertEqual(status, 200)
        self.assertEqual(len(out["snapshots"]), 1)
        snap = out["snapshots"][0]
        self.assertEqual((snap["graph_id"], snap["repo"], snap["commit_sha"]), (gid, "o/a", "abc123"))
        self.assertEqual(len(fa.get_codegraph_health("repo=o/a")[1]["snapshots"]), 1)

    def test_lookup_by_graph_id_and_without_any_query(self):
        gid = make_graph("o/a")
        self.assertEqual(fa.get_codegraph_health("graph_id=" + gid)[1]["snapshots"][0]["graph_id"], gid)
        self.assertEqual(len(fa.get_codegraph_health("")[1]["snapshots"]), 1)

    def test_limit_is_clamped_and_bad_limit_uses_default(self):
        gid = make_graph("o/a")
        for i in range(3):
            codegraph_health.record_snapshot(gid, "o/a", "o/a", {"spaghetti_hotspots": [{}] * i}, commit_sha=f"s{i}", ts=NOW + i)
        self.assertEqual(len(fa.get_codegraph_health("repo=o/a&limit=2")[1]["snapshots"]), 2)
        self.assertEqual(len(fa.get_codegraph_health("repo=o/a&limit=0")[1]["snapshots"]), 1)
        self.assertEqual(len(fa.get_codegraph_health("repo=o/a&limit=zzz")[1]["snapshots"]), 3)

    def test_unreadable_graph_leaves_history_empty(self):
        make_graph("o/a")
        with mock.patch.object(fa, "_load_summary", side_effect=sqlite3.OperationalError("locked")):
            self.assertEqual(fa.get_codegraph_health("repo=o/a")[1]["snapshots"], [])


class BlastRadius(FeaturesBase):
    def test_repo_and_number_are_required(self):
        for q in ("", "repo=o/a", "number=3", "repo=o/a&number=0", "repo=o/a&number=-2", "repo=o/a&number=x"):
            self.assertEqual(fa.get_pr_blast_radius(q), (400, {"error": "repo and number are required"}), q)

    def test_no_saved_graph(self):
        status, out = fa.get_pr_blast_radius("repo=o/a&number=3")
        self.assertEqual((status, out["available"]), (200, False))
        self.assertIn("No saved CodeGraph found for o/a", out["reason"])

    def test_changed_files_are_matched_against_the_graph(self):
        gid = make_graph("o/a")
        with self.fake_api({3: ["core/b.py", "unknown/new.py"]}):
            status, out = fa.get_pr_blast_radius("repo=o/a&number=3")
        self.assertEqual(status, 200)
        self.assertTrue(out["available"])
        self.assertEqual((out["repo"], out["number"], out["graph_id"], out["graph_name"]), ("o/a", 3, gid, "o/a"))
        self.assertIn("core/b.py", json.dumps(out))
        self.assertIn("core/a.py", out["direct_callers"])

    def test_github_failure_still_answers_with_no_changed_files(self):
        make_graph("o/a")
        with mock.patch.object(pr, "api", side_effect=OSError("down")):
            status, out = fa.get_pr_blast_radius("repo=o/a&number=3")
        self.assertEqual((status, out["available"]), (200, True))

    def test_analysis_failure_is_reported_as_unavailable(self):
        make_graph("o/a")
        with self.fake_api({3: ["core/a.py"]}), mock.patch.object(fa.codegraph_health, "analyze_pr_blast_radius", side_effect=ValueError("x" * 500)):
            status, out = fa.get_pr_blast_radius("repo=o/a&number=3")
        self.assertEqual((status, out["available"], len(out["reason"])), (200, False, 200))


class DocsFreshness(FeaturesBase):
    def test_no_docs_gives_empty_report(self):
        status, out = fa.get_docs_freshness("")
        self.assertEqual((status, out["docs"]), (200, {}))

    def test_doc_text_is_read_from_the_upload(self):
        make_graph("o/a")
        chat.save_upload("nomad", "spec.md", text="see `core/a.py` and `gone/old.py`")
        out = fa.get_docs_freshness("")[1]
        info = next(iter(out["docs"].values()))
        self.assertEqual(info["missing_refs"], ["gone/old.py"])

    def test_report_covers_stale_fresh_and_pr_touched_docs(self):
        make_graph("o/a")
        stale = chat.save_upload("nomad", "stale.md", text="see `core/a.py` and `gone/old.py`")["id"]
        fresh = chat.save_upload("nomad", "fresh.md", text="see `core/b.py`")["id"]
        texts = {stale: b"see `core/a.py` and `gone/old.py`", fresh: b"see `core/b.py`"}
        fa._PR_FILES_CACHE[("o/a", 9)] = (time.time(), ["core/b.py"])
        with mock.patch.object(chat, "read_upload", side_effect=lambda i: ("text/plain", texts[i], "n")):
            out = fa.get_docs_freshness("")[1]
        self.assertEqual(out["docs"][stale]["status"], "stale")
        self.assertEqual(out["docs"][stale]["missing_refs"], ["gone/old.py"])
        self.assertEqual(out["docs"][fresh]["touched_by_prs"], ["o/a#9"])
        self.assertEqual(sum(out["summary"].values()), 2)

    def test_archived_docs_are_skipped_and_undecodable_bytes_do_not_break_the_scan(self):
        keep = chat.save_upload("nomad", "keep.md", text="x")["id"]
        gone = chat.save_upload("nomad", "gone.md", text="y")["id"]
        chat.archive_upload(gone, archived=True, sender="nomad")
        with mock.patch.object(chat, "read_upload", return_value=("text/plain", b"\xff\xfe `core/a.py`", "n")):
            out = fa.get_docs_freshness("")[1]
        self.assertIn(keep, out["docs"])
        self.assertNotIn(gone, out["docs"])

    def test_image_documents_are_skipped(self):
        img = chat.save_upload("nomad", "shot.png", content_base64="iVBORw0KGgo=", mime_type="image/png")["id"]
        self.assertNotIn(img, fa.get_docs_freshness("")[1]["docs"])

    def test_archived_flag_in_listing_is_honoured(self):
        docs = [{"id": "a1", "name": "old.md", "archived": True}, {"id": "i1", "name": "p.png", "mime": "image/png"}, {"id": "k1", "name": "ok.md"}]
        with mock.patch.object(chat, "list_docs", return_value={"docs": docs}), mock.patch.object(fa.doc_freshness, "scan_all_docs", return_value={"docs": {}, "summary": {}}) as scan:
            fa.get_docs_freshness("")
        self.assertEqual([d["id"] for d in scan.call_args.args[0]], ["k1"])

    def test_listing_failure_gives_empty_report(self):
        with mock.patch.object(chat, "list_docs", side_effect=OSError):
            self.assertEqual(fa.get_docs_freshness("")[1]["docs"], {})


class GoalLinks(FeaturesBase):
    def test_pr_referenced_by_goal_id_is_linked(self):
        self.put_goals(goal("launch"), goal("other"))
        prs = [{"repo": "o/a", "number": 4, "title": "Do work goal:launch", "state": "open"}]
        with mock.patch.dict(pr.PRS, {"data": prs}):
            status, out = fa.get_goals_links("")
        self.assertEqual(status, 200)
        self.assertEqual([p["number"] for p in out["by_goal"]["launch"]], [4])
        self.assertEqual(out["by_goal"]["other"], [])

    def test_pr_linked_through_goal_link_list(self):
        self.put_goals(goal("g1", links=[{"kind": "pr", "id": "o/a#8"}]))
        with mock.patch.dict(pr.PRS, {"data": [{"repo": "o/a", "number": 8, "title": "t"}]}):
            out = fa.get_goals_links("")[1]
        self.assertEqual([p["number"] for p in out["by_goal"]["g1"]], [8])

    def test_unreadable_goals_file_gives_no_links(self):
        goals.path().write_text("{broken", encoding="utf-8")
        with mock.patch.dict(pr.PRS, {"data": [{"repo": "o/a", "number": 1, "title": "goal:g1"}]}):
            status, out = fa.get_goals_links("")
        self.assertEqual((status, out["by_goal"]), (200, {}))


class GoalCode(FeaturesBase):
    def setUp(self):
        super().setUp()
        self.gid = make_graph("o/a")

    def code(self, g, query=None, prs=()):
        self.put_goals(g)
        with mock.patch.dict(pr.PRS, {"data": list(prs)}):
            return fa.get_goal_code(query or "goal=" + g["id"])

    def test_goal_id_is_required_and_must_exist(self):
        self.assertEqual(fa.get_goal_code(""), (400, {"error": "goal id required"}))
        self.assertEqual(self.code(goal("g1"), "goal=nope"), (404, {"error": "goal not found"}))

    def test_no_saved_graphs(self):
        (pr.DATA / "savedgraphs" / (self.gid + ".db")).unlink()
        status, out = self.code(goal("g1"))
        self.assertEqual((status, out["available"], out["graphs"], out["goal_id"]), (200, False, [], "g1"))

    def test_folder_scope_with_cycle_reports_every_file(self):
        status, out = self.code(goal("g1", code_scope={"paths": ["core"]}))
        self.assertEqual(status, 200)
        self.assertTrue(out["available"])
        self.assertEqual((out["graph_id"], out["graph_name"]), (self.gid, "o/a"))
        self.assertEqual((out["matched_count"], out["cycle_count"], out["isolated_count"], out["wired_count"]), (3, 2, 1, 0))
        self.assertEqual((out["external_callers_count"], out["external_callees_count"]), (1, 1))
        self.assertEqual(out["external_caller_files"], ["ui/app.py"])
        self.assertEqual((out["verdict"], out["scope_prefix"], out["scope_folders"], out["default_scope"]), ("has_cycles", "core", ["core"], "core"))
        self.assertEqual([(r["path"], r["status"]) for r in out["files"]], [("core/a.py", "cycle"), ("core/b.py", "cycle"), ("core/c.py", "isolated")])
        a = out["files"][0]
        self.assertEqual((a["callers"], a["external_callers"], a["callees"], a["in_cycle"], a["symbols"]), (2, 1, 2, True, 1))
        self.assertEqual(out["explicit_paths"], ["core"])
        self.assertEqual(out["inferred_paths"], [])
        self.assertEqual(out["graphs"], [{"id": self.gid, "name": "o/a", "source": "repository", "files": len(FILES)}])
        self.assertIn("projection", out)

    def test_isolated_file_is_partially_wired(self):
        out = self.code(goal("g1", code_scope={"paths": ["core/c.py"]}))[1]
        self.assertEqual((out["verdict"], out["isolated_count"], out["cycle_count"]), ("partially_wired", 1, 0))
        self.assertIn("1 of 1", out["verdict_label"])

    def test_file_with_outside_caller_is_wired_clean(self):
        out = self.code(goal("g1", code_scope={"paths": ["lib/util.py"]}))[1]
        self.assertEqual((out["verdict"], out["wired_count"], out["external_callers_count"]), ("wired_clean", 1, 1))
        self.assertEqual(out["scope_folders"], ["lib"])

    def test_wired_files_without_outside_callers_are_partially_wired(self):
        out = self.code(goal("g1", code_scope={"paths": ["ui/app.py"]}))[1]
        self.assertEqual((out["verdict"], out["wired_count"], out["external_callers_count"]), ("partially_wired", 1, 0))
        self.assertIn("0 external callers", out["verdict_label"])

    def test_unmatched_paths(self):
        out = self.code(goal("g1", code_scope={"paths": ["nope/missing.py"]}))[1]
        self.assertEqual((out["verdict"], out["matched_count"], out["files"], out["default_scope"]), ("unmatched", 0, [], ""))

    def test_file_path_scope_uses_parent_folder(self):
        out = self.code(goal("g1", code_scope={"paths": ["core/a.py", "ui\\app.py", "./", "core/a.py"]}))[1]
        self.assertEqual(out["scope_folders"], ["core", "ui"])
        self.assertEqual(out["default_scope"], "core")

    def test_edges_without_a_target_are_ignored(self):
        summary = {"files": FILES, "file_symbols": {"core/a.py": 3}, "file_internal": {}, "file_edges": [["core/a.py"], "x", ("ui/app.py", "core/a.py", "calls", 1)]}
        self.put_goals(goal("g1", code_scope={"paths": ["core/a.py"]}))
        with mock.patch.object(fa, "_load_summary", return_value=summary), mock.patch.object(fa.codegraph_store, "audit_from_summary", return_value={}):
            out = fa.get_goal_code("goal=g1")[1]
        self.assertEqual((out["files"][0]["callers"], out["files"][0]["callees"], out["files"][0]["symbols"]), (1, 0, 3))

    def test_paths_are_inferred_from_goal_text_when_none_are_set(self):
        out = self.code(goal("g1", title="Clean up core/b.py"))[1]
        self.assertIn("core/b.py", out["inferred_paths"])
        self.assertEqual([r["path"] for r in out["files"]], ["core/b.py"])
        self.assertEqual(out["scope_folders"], ["core"])

    def test_files_of_linked_prs_are_used_as_scope(self):
        g = goal("g1", links=[{"kind": "pr", "id": "o/a#7"}], title="Plain title")
        with self.fake_api({7: ["ui/app.py", "core/c.py"]}):
            out = self.code(g, prs=[{"repo": "o/a", "number": 7, "title": "x"}])[1]
        self.assertEqual(out["pr_files"], ["ui/app.py", "core/c.py"])
        self.assertEqual(out["inferred_paths"], [])
        self.assertEqual(sorted(r["path"] for r in out["files"]), ["core/c.py", "ui/app.py"])

    def test_graph_choice_by_query_scope_title_and_default(self):
        other = make_graph("o/zeta", created=NOW + 50)
        scoped = {"paths": ["core"]}
        self.assertEqual(self.code(goal("g1", code_scope=scoped), "goal=g1&graph=" + self.gid)[1]["graph_id"], self.gid)
        self.assertEqual(self.code(goal("g1", code_scope=scoped), "goal=g1&graph=o/a")[1]["graph_id"], self.gid)
        self.assertEqual(self.code(goal("g1", code_scope=dict(scoped, graph=self.gid)))[1]["graph_id"], self.gid)
        self.assertEqual(self.code(goal("g1", title="Work on a things", code_scope=scoped))[1]["graph_id"], self.gid)
        self.assertEqual(self.code(goal("g1", title="Mmm", code_scope=scoped))[1]["graph_id"], other)
        self.assertEqual(self.code(goal("g1", code_scope=scoped), "goal=g1&graph=missing")[1]["graph_id"], other)

    def test_unreadable_graph_is_reported_unavailable(self):
        self.put_goals(goal("g1"))
        with mock.patch.object(fa, "_load_summary", side_effect=sqlite3.OperationalError("disk I/O error")):
            status, out = fa.get_goal_code("goal=g1")
        self.assertEqual((status, out["available"], out["reason"], out["goal_id"]), (200, False, "disk I/O error", "g1"))
        self.assertEqual(len(out["graphs"]), 1)

    def test_unreadable_goals_file_means_goal_not_found(self):
        goals.path().write_text("[]", encoding="utf-8")
        self.assertEqual(fa.get_goal_code("goal=g1"), (404, {"error": "goal not found"}))

    def test_more_than_eighty_matches_are_trimmed_but_counted(self):
        files = [f"big/f{i:03}.py" for i in range(90)]
        gid = make_graph("o/big", files=files, edges=[(files[1], files[0])], created=NOW + 10)
        out = self.code(goal("g1", code_scope={"paths": ["big"], "graph": gid}))[1]
        self.assertEqual((out["matched_count"], len(out["files"])), (90, 80))

    def test_scope_folders_from_matches_are_limited_to_six(self):
        files = [f"d{i}/f.py" for i in range(9)]
        gid = make_graph("o/many", files=files, edges=[], created=NOW + 10)
        out = self.code(goal("g1", code_scope={"paths": ["f.py"], "graph": gid}))[1]
        self.assertEqual(out["matched_count"], 9)
        self.assertEqual(out["scope_folders"], [f"d{i}" for i in range(6)])
        self.assertEqual(out["default_scope"], "d0")


class BlueprintDraft(FeaturesBase):
    def draft(self, body, *items, prs=()):
        self.put_goals(*items)
        with mock.patch.dict(pr.PRS, {"data": list(prs)}):
            return fa.post_goal_blueprint_draft(body)

    def test_goal_id_is_required_and_must_exist(self):
        self.assertEqual(fa.post_goal_blueprint_draft(None), (400, {"error": "goal id required"}))
        self.assertEqual(fa.post_goal_blueprint_draft({"goal": "  "}), (400, {"error": "goal id required"}))
        self.assertEqual(self.draft({"goal": "nope"}, goal("g1")), (404, {"error": "goal not found"}))

    def test_draft_is_built_from_goal_text(self):
        status, out = self.draft({"goal": " g1 "}, goal("g1", title="Rework core/a.py"))
        self.assertEqual((status, out["ok"], out["goal_id"]), (200, True, "g1"))
        self.assertIn("core/a.py", json.dumps(out["draft"]))

    def test_linked_docs_and_pr_files_feed_the_draft(self):
        g = goal("g1", links=[{"kind": "doc", "id": "d1"}, {"kind": "doc", "id": "d2"}, {"kind": "pr", "id": "o/a#7"}, {"kind": "url", "id": "https://x.y"}])
        docs = {"d1": b"Spec mentions lib/util.py", "d2": b"\xff\xfe"}
        with mock.patch.object(chat, "read_upload", side_effect=lambda i: ("text/plain", docs[i], "n")), self.fake_api({7: ["ui/app.py"]}), \
                mock.patch.object(fa.goal_projection, "draft_blueprint", return_value={"stub": 1}) as build:
            status, out = self.draft({"goal": "g1"}, g, prs=[{"repo": "o/a", "number": 7, "title": "t"}])
        self.assertEqual((status, out["draft"]), (200, {"stub": 1}))
        self.assertEqual(build.call_args.kwargs["pr_files"], ["ui/app.py"])
        self.assertEqual(len(build.call_args.kwargs["linked_docs_text"]), 2)
        self.assertIn("lib/util.py", build.call_args.kwargs["linked_docs_text"][0])

    def test_linked_doc_text_is_read_from_the_upload(self):
        doc = chat.save_upload("nomad", "spec.md", text="Spec mentions lib/util.py")["id"]
        with mock.patch.object(fa.goal_projection, "draft_blueprint", return_value={}) as build:
            self.draft({"goal": "g1"}, goal("g1", links=[{"kind": "doc", "id": doc}]))
        self.assertEqual(build.call_args.kwargs["linked_docs_text"], ["Spec mentions lib/util.py"])


class Features(FeaturesBase):
    def test_lists_platform_features_and_every_mcp_tool(self):
        status, out = fa.get_features("")
        self.assertEqual(status, 200)
        self.assertEqual(out["platform_features"], fa.PLATFORM_FEATURES)
        self.assertEqual(out["total_mcp_tools"], len(mcp_server.TOOLS))
        names = [t["name"] for t in out["mcp_tools"]]
        self.assertEqual(names, sorted(mcp_server.TOOLS))
        self.assertTrue(all({"name", "group", "access", "description", "params"} <= set(t) for t in out["mcp_tools"]))

    def test_platform_features_are_complete(self):
        ids = [f["id"] for f in fa.PLATFORM_FEATURES]
        self.assertEqual(len(ids), len(set(ids)))
        for f in fa.PLATFORM_FEATURES:
            self.assertTrue(f["title"] and f["summary"] and f["items"])

    def test_access_levels_groups_and_params(self):
        tools = {
            "codegraph_a": {"audience": "member", "annotations": {"readOnlyHint": True}, "description": "read"},
            "goals_b": {"audience": "member", "annotations": {"readOnlyHint": False}, "inputSchema": {"properties": {"x": {}, "y": {}}, "required": ["y"]}},
            "director_c": {"audience": "director", "description": None},
            "other_d": {"audience": "owner"},
            "other_e": {},
        }
        with mock.patch.object(mcp_server, "TOOLS", tools):
            out = fa.get_features("")[1]
        by = {t["name"]: t for t in out["mcp_tools"]}
        self.assertEqual([by[n]["access"] for n in tools], ["read", "member", "director", "owner", "owner"])
        self.assertEqual(by["codegraph_a"]["group"], "Code Graphs")
        self.assertEqual(by["goals_b"]["params"], [{"name": "x", "required": False}, {"name": "y", "required": True}])
        self.assertEqual(by["director_c"]["description"], "")
        self.assertEqual(out["total_mcp_tools"], 5)

    def test_broken_tool_table_gives_no_tools_but_still_the_features(self):
        with mock.patch.object(mcp_server, "TOOLS", {"bad": None}):
            out = fa.get_features("")[1]
        self.assertEqual((out["mcp_tools"], out["total_mcp_tools"]), ([], 0))
        self.assertTrue(out["platform_features"])


class Routes(FeaturesBase):
    def test_every_route_points_at_a_callable(self):
        for table in (fa.ROUTES, fa.POST_ROUTES):
            for path, handler in table.items():
                self.assertTrue(path.startswith("/review/api/"), path)
                self.assertTrue(callable(handler))

    def test_routes_are_registered_with_the_server(self):
        for path, handler in fa.ROUTES.items():
            self.assertIs(pr.GET_ROUTES[path], handler)
        for path, handler in fa.POST_ROUTES.items():
            self.assertIs(pr.POST_ROUTES[path], handler)

    def test_trash_post_route_is_owner_gated_by_the_handler(self):
        tid = mission_control.trash_item("goal", "g1", "G", goal("g1"))["id"]
        status, out = fa.POST_ROUTES["/review/api/mission/trash"]({"action": "purge", "id": tid, "_user": "mallory"})
        self.assertEqual(status, 403)


if __name__ == "__main__":
    import unittest
    unittest.main()
