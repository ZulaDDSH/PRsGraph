"""The Goals page (goals.py): goals, segments and milestones are added, ticked, renamed and deleted, bad requests change nothing, and a file that cannot be read is never replaced."""
import threading
from http.server import ThreadingHTTPServer
from unittest import mock

import test_pr_review as tp  # sets REPOS before pr_review is imported; imported as a module so its tests do not run twice
import pr_review as pr
import goals as gl


def post(**body):
    return gl.post_route(body)[1]["goals"]


def tree():
    """One goal with one segment holding one milestone, and the ids that name each of them."""
    goal = post(action="add", title="Ship 1.0")[0]["id"]
    segment = post(action="add", goal=goal, title="Beta")[0]["segments"][0]["id"]
    milestone = post(action="add", goal=goal, segment=segment, title="Invite testers")[0]["segments"][0]["milestones"][0]["id"]
    return {"goal": goal, "segment": segment, "milestone": milestone}


class Goals(tp.Base):
    def stored(self):
        return gl.get_route("")[1]["goals"]

    def test_add_check_rename_and_delete_are_saved(self):
        self.assertEqual(self.stored(), [])
        ids = tree()
        saved = self.stored()[0]
        self.assertEqual((saved["title"], saved["segments"][0]["title"], saved["segments"][0]["milestones"][0]["done"]), ("Ship 1.0", "Beta", False))
        post(action="check", done=True, **ids)
        self.assertTrue(self.stored()[0]["segments"][0]["milestones"][0]["done"])
        post(action="check", done=False, **ids)
        self.assertFalse(self.stored()[0]["segments"][0]["milestones"][0]["done"])
        post(action="rename", goal=ids["goal"], segment=ids["segment"], title="  Public beta ")
        self.assertEqual(self.stored()[0]["segments"][0]["title"], "Public beta")
        post(action="delete", **ids)
        self.assertEqual(self.stored()[0]["segments"][0]["milestones"], [])
        post(action="delete", goal=ids["goal"], segment=ids["segment"])
        self.assertEqual(self.stored()[0]["segments"], [])
        post(action="delete", goal=ids["goal"])
        self.assertEqual(self.stored(), [])

    def test_archive_and_unarchive_goals(self):
        ids = tree()
        out = post(action="archive", goal=ids["goal"])
        self.assertTrue(out[0]["archived"])
        self.assertIsInstance(out[0]["archived_at"], int)
        # Archiving frees up an active goal slot under LIMITS[0]
        with mock.patch.object(gl, "LIMITS", (1, 1, 1)):
            second = post(action="add", title="Next goal")
            self.assertEqual(len(second), 2)
            with self.assertRaises(ValueError):
                post(action="unarchive", goal=ids["goal"])
        restored = post(action="unarchive", goal=ids["goal"])
        self.assertFalse(restored[0]["archived"])
        self.assertNotIn("archived_at", restored[0])
        # Bad archive/unarchive depths are rejected
        for body in ({"action": "archive"}, {"action": "unarchive"}, {"action": "archive", "goal": ids["goal"], "segment": ids["segment"]}):
            with self.assertRaises(ValueError, msg=body):
                gl.post_route(body)

    def test_describe_goal_saves_and_clears_description(self):
        ids = tree()
        out = post(action="describe", goal=ids["goal"], description="  Closeout: shipped cleanly.  ")
        self.assertEqual(out[0]["description"], "Closeout: shipped cleanly.")
        cleared = post(action="describe", goal=ids["goal"], description="   ")
        self.assertNotIn("description", cleared[0])
        for body in ({"action": "describe"}, {"action": "describe", "goal": ids["goal"]},
                     {"action": "describe", "goal": ids["goal"], "description": 123},
                     {"action": "describe", "goal": ids["goal"], "description": "x" * (gl.MAX_DESCRIPTION + 1)},
                     {"action": "describe", "goal": ids["goal"], "segment": ids["segment"], "description": "nope"}):
            with self.assertRaises(ValueError, msg=body):
                gl.post_route(body)

    def test_assign_and_add_owner_on_goal(self):
        added = post(action="add", title="Lighting", owner=" @dev-alex ")
        self.assertEqual(added[0]["owner"], "dev-alex")
        gid = added[0]["id"]
        reassigned = post(action="assign", goal=gid, owner="@dev-carol")
        self.assertEqual(reassigned[0]["owner"], "dev-carol")
        cleared = post(action="assign", goal=gid, owner="   ")
        self.assertNotIn("owner", cleared[0])
        for body in ({"action": "assign"}, {"action": "assign", "goal": gid},
                     {"action": "assign", "goal": gid, "owner": 123},
                     {"action": "assign", "goal": gid, "owner": "x" * (gl.MAX_OWNER + 1)}):
            with self.assertRaises(ValueError, msg=body):
                gl.post_route(body)

    def test_goal_dependency_chain_and_cycle_rejection(self):
        g1 = post(action="add", title="Phase 1")[0]["id"]
        g2 = post(action="add", title="Phase 2", depends_on=[g1])[1]["id"]
        g3 = post(action="add", title="Phase 3")[2]["id"]
        out = post(action="depend", goal=g3, depends_on=[g2])
        self.assertEqual(out[1]["depends_on"], [g1])
        self.assertEqual(out[2]["depends_on"], [g2])
        # Self-dependency and circular chain (g1 -> g3 -> g2 -> g1) are rejected
        with self.assertRaises(ValueError):
            post(action="depend", goal=g1, depends_on=[g1])
        with self.assertRaises(ValueError):
            post(action="depend", goal=g1, depends_on=[g3])
        # Deleting a prerequisite cleans up dangling references
        after_del = post(action="delete", goal=g1)
        self.assertNotIn("depends_on", after_del[0])
        # Clearing depends_on removes the field
        cleared = post(action="depend", goal=g3, depends_on=[])
        self.assertNotIn("depends_on", cleared[1])

    def test_priority_links_move_and_updated_at(self):
        g1 = post(action="add", title="First", priority="p1")[0]["id"]
        g2 = post(action="add", title="Second")[1]["id"]
        self.assertIsInstance(self.stored()[0]["updated_at"], int)
        self.assertEqual(self.stored()[0]["priority"], "p1")
        # Priority update & clear
        out = post(action="priority", goal=g2, priority="p0")
        self.assertEqual(out[1]["priority"], "p0")
        out = post(action="priority", goal=g2, priority="")
        self.assertNotIn("priority", out[1])
        # Links attach & validate
        out = post(action="link", goal=g1, links=[{"kind": "doc", "id": "abc123def456", "label": "Spec"}, {"kind": "pr", "id": "o/a#42", "label": "PR #42"}])
        self.assertEqual(len(out[0]["links"]), 2)
        with self.assertRaises(ValueError):
            post(action="link", goal=g1, links=[{"kind": "url", "id": "javascript:alert(1)", "label": "bad"}])
        # Move up reorders active goals
        reordered = post(action="move", goal=g2, direction="up")
        self.assertEqual([g["id"] for g in reordered], [g2, g1])

    def test_bad_requests_change_nothing(self):
        ids = tree()
        before = self.stored()
        goal = ids["goal"]
        for body in ({}, {"action": "add"}, {"action": "add", "title": "  "}, {"action": "add", "title": 7}, {"action": "add", "title": "x" * (gl.MAX_TITLE + 1)},
                     dict(ids, action="add", title="deeper"), {"action": "add", "segment": ids["segment"], "title": "orphan"},
                     {"action": "delete"}, {"action": "rename", "title": "x"}, {"action": "check", "goal": goal, "done": True},
                     dict(ids, action="check", done="yes"), {"action": "drop", "goal": goal}):
            with self.assertRaises(ValueError, msg=body):
                gl.post_route(body)
        for body in ({"action": "delete", "goal": "nope"}, {"action": "delete", "goal": goal, "segment": "nope"}, dict(ids, action="check", done=True, milestone="nope")):
            with self.assertRaises(pr.Missing, msg=body):
                gl.post_route(body)
        self.assertEqual(self.stored(), before)

    def test_each_level_has_a_limit(self):
        with mock.patch.object(gl, "LIMITS", (1, 1, 1)):
            ids = tree()
            for body in ({}, {"goal": ids["goal"]}, {"goal": ids["goal"], "segment": ids["segment"]}):
                with self.assertRaises(ValueError):
                    post(action="add", title="one too many", **body)

    def test_an_unreadable_file_is_reported_and_never_replaced(self):
        goal = '{"goals": [{"id": "a", "title": "A", "segments": %s}]}'
        for broken in ("{not json", '{"goals": {}}', "[]", "{}", '{"goals": [{}]}', '{"goals": [7]}', '{"goals": [{"id": "a", "title": "A"}]}', '{"goals": [{"title": "A", "segments": []}]}', goal % "{}",
                       goal % '[{"id": "s", "milestones": []}]', goal % '[{"id": "s", "title": "S", "milestones": [{"id": "m", "title": "M", "done": 1}]}]'):
            gl.path().parent.mkdir(parents=True, exist_ok=True)
            gl.path().write_text(broken, encoding="utf-8")
            with mock.patch.object(pr.errorlog, "report") as report:
                self.assertEqual(gl.get_route(""), (409, {"error": gl.UNREADABLE}), broken)
                with self.assertRaises(pr.Missing):
                    post(action="add", title="x")
            self.assertEqual(report.call_count, 2, broken)
            self.assertEqual(gl.path().read_text(encoding="utf-8"), broken)

    def test_a_failed_write_is_reported_and_changes_nothing(self):
        tree()
        before = self.stored()
        with mock.patch.object(pr, "write_json", side_effect=OSError(28, "No space left on device")), mock.patch.object(pr.errorlog, "report") as report:
            with self.assertRaisesRegex(pr.Missing, gl.UNSAVED):
                post(action="add", title="x")
        self.assertEqual(report.call_args.args[0], "server")
        self.assertEqual(self.stored(), before)

    def test_two_saves_at_once_keep_both(self):
        real, loaded, release = gl.load, threading.Event(), threading.Event()

        def held():
            saved = real()
            if threading.current_thread().name == "first":
                loaded.set()
                release.wait(5)
            return saved

        with mock.patch.object(gl, "load", held):
            first, second = (threading.Thread(target=post, kwargs={"action": "add", "title": name}, name=name) for name in ("first", "second"))
            first.start()
            self.assertTrue(loaded.wait(5))
            second.start()
            second.join(0.5)  # without the lock it saves here, and the first save then writes over it
            release.set()
            first.join(5)
            second.join(5)
        self.assertEqual([g["title"] for g in self.stored()], ["first", "second"])

    def test_the_page_carries_the_pill_style_and_the_tab(self):
        for part in (".gl-pill{", 'id="goalsBtn"', 'id="goals"'):
            self.assertIn(part, pr.PAGE)


class GoalsHttp(tp.Base):
    """Over HTTP, through the same server setup as test_pr_review.Http (not a subclass, so its own tests do not run again here)."""
    def setUp(self):
        super().setUp()
        for patcher in (mock.patch.object(pr, "read_secret", lambda name: "sek" if name == "proxy-secret" else ""), mock.patch.object(pr, "SETTINGS_OWNERS", {"boss"}),
                        mock.patch.object(pr, "ALLOWED_USERS", {"*"})):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), pr.Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    call = tp.Http.call

    def test_any_signed_in_user_reads_and_changes_goals(self):
        someone = {"X-Auth-Request-Preferred-Username": "dev"}
        code, out = self.call("POST", "/review/api/goals", {"action": "add", "title": "Ship"}, someone)
        self.assertEqual((code, out["goals"][0]["title"]), (200, "Ship"))
        self.assertEqual(self.call("GET", "/review/api/goals", headers=someone), (200, out))

    def test_gates_and_errors(self):
        add = {"action": "add", "title": "Ship"}
        self.assertEqual(self.call("POST", "/review/api/goals", add, {"X-Requested-With": ""})[0], 400)
        self.assertEqual(self.call("POST", "/review/api/goals", add, {"X-Review-Proxy": "wrong"})[0], 403)
        self.assertEqual(self.call("POST", "/review/api/goals", {"action": "add"})[0], 400)
        self.assertEqual(self.call("POST", "/review/api/goals", {"action": "delete", "goal": "gone"}), (409, {"error": gl.GONE}))
        self.assertEqual(self.call("GET", "/review/api/goals"), (200, {"goals": []}))
