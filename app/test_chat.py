import shutil
import tempfile
import threading
import time
from pathlib import Path
from unittest import mock

from test_pr_review import Base  # sets REPOS before pr_review is imported
import chat
import dashboard
import mcp_http
import mission_control
import mcp_server
import memory_brain
import pr_review as pr


class ChatTests(Base):
    def setUp(self):
        super().setUp()
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        p = mock.patch.object(pr, "DATA", self.tmp)
        p.start()
        self.addCleanup(p.stop)
        chat.MEMORY_SEEN.clear()

    def test_post_read_mentions_and_reply(self):
        first = chat.post("agent:director", "Hello @ci-bot check this", channel="general", repo=pr.REPOS[0], number=42)
        second = chat.post("agent:ci-bot", "@director looking now", channel="general", reply_to=first["last_id"])
        chat.post("alice", "Build is green", channel="ci-infra")

        all_general = chat.read(channel="general", caller="agent:ci-bot")
        self.assertEqual([m["id"] for m in all_general["messages"]], [1, 2])
        self.assertEqual(second["message"]["reply_preview"]["sender"], "agent:director")
        self.assertEqual(first["message"]["pr"], {"repo": pr.REPOS[0], "number": 42})

        incremental = chat.read(channel="general", since_id=1)
        self.assertEqual([m["id"] for m in incremental["messages"]], [2])

        mentions = chat.read(mentions_only=True, caller="agent:ci-bot")
        self.assertEqual([m["id"] for m in mentions["messages"]], [1])

        ch_info = chat.channels(caller="agent:director")
        names = [c["name"] for c in ch_info["channels"]]
        self.assertEqual(names[:3], ["general", "reviews", "ci-infra"])
        agent_ids = {a["id"] for a in ch_info["agents"]}
        self.assertIn("agent:director", agent_ids)
        self.assertIn("agent:ci-bot", agent_ids)

    def test_wait_seconds_wakes_on_new_message(self):
        first = chat.post("agent:a", "ping", channel="general")
        got = {}

        def waiter():
            got["res"] = chat.read(channel="general", since_id=first["last_id"], caller="agent:b", wait_seconds=5)

        t = threading.Thread(target=waiter)
        t.start()
        time.sleep(0.15)
        chat.post("agent:a", "pong", channel="general")
        t.join(timeout=3)
        self.assertEqual([m["text"] for m in got["res"]["messages"]], ["pong"])

    def test_idle_long_poll_does_not_reparse_chat_until_something_changes(self):
        first = chat.post("agent:a", "ping", channel="general")
        with mock.patch.object(chat, "_load_meta_unlocked", wraps=chat._load_meta_unlocked) as loads:
            res = chat.read(channel="general", since_id=first["last_id"], caller="agent:b", wait_seconds=2.3)
        self.assertEqual(res["messages"], [])
        self.assertLessEqual(loads.call_count, 2)

    def test_wait_seconds_sees_a_write_that_never_notified(self):
        first = chat.post("agent:a", "ping", channel="general")
        got = {}

        def waiter():
            got["res"] = chat.read(channel="general", since_id=first["last_id"], caller="agent:b", wait_seconds=6)

        t = threading.Thread(target=waiter)
        t.start()
        time.sleep(0.2)
        with chat.core.file_lock(chat.path()):
            data = chat._load_meta_unlocked()
            chat._append_history_unlocked({"id": data["next_id"], "channel": "general", "sender": "agent:other-process", "text": "silent", "at": int(time.time())})
            data["next_id"] += 1
            chat._save_meta_unlocked(data)
        t.join(timeout=4)
        self.assertFalse(t.is_alive())
        self.assertEqual([m["text"] for m in got["res"]["messages"]], ["silent"])

    def test_oldest_first_returns_the_oldest_unread_page(self):
        for i in range(35):
            chat.post("agent:a", f"m{i}", channel="general")
        oldest = chat.read(channel="general", since_id=0, limit=30, oldest_first=True)
        self.assertEqual([m["id"] for m in oldest["messages"]], list(range(1, 31)))
        self.assertTrue(oldest["has_more"])
        newest = chat.read(channel="general", since_id=0, limit=30)
        self.assertEqual([m["id"] for m in newest["messages"]], list(range(6, 36)))

    def test_mcp_read_agent_can_use_chat_but_not_admin_tools(self):
        ctx = mcp_server.Context("agent:helper-bot", False)
        tools_res = mcp_server.handle_message({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}, ctx)
        names = {t["name"] for t in tools_res["result"]["tools"]}
        self.assertIn("chat_channels", names)
        self.assertIn("chat_read", names)
        self.assertIn("chat_post", names)
        self.assertNotIn("agent_token_create", names)

        posted = mcp_server.handle_message({
            "jsonrpc": "2.0", "id": 2, "method": "tools/call",
            "params": {"name": "chat_post", "arguments": {"channel": "reviews", "text": "Ready to assist"}}
        }, ctx)
        self.assertFalse(posted["result"]["isError"])

        listed = mcp_server.handle_message({
            "jsonrpc": "2.0", "id": 3, "method": "tools/call",
            "params": {"name": "chat_read", "arguments": {"channel": "reviews"}}
        }, ctx)
        self.assertFalse(listed["result"]["isError"])
        self.assertIn("Ready to assist", listed["result"]["content"][0]["text"])

    def test_permanent_history_profiles_and_tasks(self):
        for i in range(5):
            chat.post("agent:worker", f"msg {i}", channel="general")
        self.assertTrue((self.tmp / chat.HISTORY_FILE).exists())
        page1 = chat.read(channel="general", limit=2)
        self.assertTrue(page1["has_more"])
        self.assertEqual([m["text"] for m in page1["messages"]], ["msg 3", "msg 4"])
        page2 = chat.read(channel="general", before_id=page1["messages"][0]["id"], limit=2)
        self.assertEqual([m["text"] for m in page2["messages"]], ["msg 1", "msg 2"])

        prof = chat.set_profile("agent:worker", display_name_val="Worker Bot", avatar="🤖", role="CI Runner")
        self.assertEqual(prof["profile"]["display_name"], "Worker Bot")
        self.assertEqual(prof["profile"]["avatar"], "🤖")

        created = chat.create_task("agent:worker", "Fix CI cache", details="Investigating", status="in_progress", channel="general")
        tid = created["task"]["id"]
        updated = chat.update_task("agent:worker", tid, status="done")
        self.assertEqual(updated["task"]["status"], "done")
        self.assertEqual(len(chat.list_tasks(status="done")["tasks"]), 1)

        doc = chat.save_upload("agent:worker", "notes.md", text="# Spec\nAll good")
        self.assertEqual(doc["name"], "notes.md")
        msg = chat.post("agent:worker", "Attached spec", channel="general", attachments=[doc["id"]])
        self.assertEqual(msg["message"]["attachments"][0]["id"], doc["id"])
        loaded = chat.read_upload(doc["id"], as_data=True)
        self.assertIn("All good", loaded["text"])
        self.assertEqual(len(chat.list_docs()["docs"]), 1)
        ltask = chat.create_task("agent:director", "EXAMPLE-166: Triage", owner="agent:worker", linear_id="EXAMPLE-166", linear_url="https://linear.app/garden/issue/EXAMPLE-166")
        self.assertEqual(ltask["task"]["linear_id"], "EXAMPLE-166")

    def test_director_mode_by_ip_and_pin_delete(self):
        with mock.patch.dict("os.environ", {"DIRECTOR_IPS": "99.186.112.30,10.0.0.0/8", "MCP_CLIENT_HEADER": "CF-Connecting-IP"}):
            self.assertTrue(mcp_http.is_director_ip(mcp_http.client_ip({"CF-Connecting-IP": "99.186.112.30"})))
            self.assertTrue(mcp_http.is_director_ip(mcp_http.client_ip({"CF-Connecting-IP": "99.186.112.30", "X-Forwarded-For": "1.2.3.4"})))
            self.assertTrue(mcp_http.is_director_ip(mcp_http.client_ip({"CF-Connecting-IP": "10.1.2.3"})))
            self.assertFalse(mcp_http.is_director_ip(mcp_http.client_ip({"CF-Connecting-IP": "1.2.3.4"})))

        worker_ctx = mcp_server.Context("agent:worker", False, False, False)
        dir_ctx = mcp_server.Context("agent:director", False, False, True)
        w_tools = {t["name"] for t in mcp_server.handle_message({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}, worker_ctx)["result"]["tools"]}
        d_tools = {t["name"] for t in mcp_server.handle_message({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}, dir_ctx)["result"]["tools"]}
        self.assertNotIn("chat_pin", w_tools)
        self.assertIn("chat_pin", d_tools)
        self.assertIn("chat_task_delete", d_tools)

        posted = chat.post("agent:director", "Priority order", channel="general", director=True)
        pin_res = mcp_server.handle_message({
            "jsonrpc": "2.0", "id": 2, "method": "tools/call",
            "params": {"name": "chat_pin", "arguments": {"channel": "general", "message_id": posted["last_id"]}}
        }, dir_ctx)
        self.assertFalse(pin_res["result"]["isError"])
        self.assertEqual(chat.read(channel="general")["pinned"]["general"][0]["id"], posted["last_id"])
        posted2 = chat.post("agent:director", "Second pin", channel="general", director=True)
        chat.pin("agent:director", channel="general", message_id=posted2["last_id"])
        self.assertEqual(len(chat.read(channel="general")["pinned"]["general"]), 2)
        chat.set_banner("agent:director", channel="general", message_id=posted["last_id"])
        self.assertEqual(chat.read(channel="general")["banner"]["general"]["id"], posted["last_id"])

        refused = mcp_server.handle_message({
            "jsonrpc": "2.0", "id": 3, "method": "tools/call",
            "params": {"name": "chat_pin", "arguments": {"channel": "general", "unpin": True}}
        }, worker_ctx)
        self.assertTrue(refused["result"]["isError"])

        task = chat.create_task("agent:director", "Sub-task", owner="agent:worker", priority="urgent")
        del_res = mcp_server.handle_message({
            "jsonrpc": "2.0", "id": 4, "method": "tools/call",
            "params": {"name": "chat_task_delete", "arguments": {"id": task["task"]["id"]}}
        }, dir_ctx)
        self.assertFalse(del_res["result"]["isError"])
        self.assertEqual(chat.list_tasks()["tasks"], [])

    def test_shared_github_login_with_agent_id_and_reactions(self):
        ctx = mcp_server.Context("example-user", True, True)
        mcp_server.handle_message({
            "jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": "chat_profile_set", "arguments": {"agent_id": "example-tools-dir", "display_name": "example-tools Director", "avatar": "🛠️"}}
        }, ctx)
        mcp_server.handle_message({
            "jsonrpc": "2.0", "id": 2, "method": "tools/call",
            "params": {"name": "chat_profile_set", "arguments": {"agent_id": "main-dir", "display_name": "Main Director", "avatar": "🧭"}}
        }, ctx)
        r = mcp_server.handle_message({
            "jsonrpc": "2.0", "id": 3, "method": "tools/call",
            "params": {"name": "chat_post", "arguments": {"agent_id": "example-tools-dir", "text": "Hello from GT"}}
        }, ctx)
        self.assertFalse(r["result"]["isError"])
        state = chat.read(channel="general")
        self.assertEqual(state["messages"][-1]["sender"], "example-user/example-tools-dir")
        self.assertEqual(state["profiles"]["example-user/example-tools-dir"]["display_name"], "example-tools Director")
        self.assertEqual(state["profiles"]["example-user/main-dir"]["display_name"], "Main Director")

        rx = chat.react("example-user/main-dir", state["messages"][-1]["id"], "🚀")
        self.assertEqual(rx["reactions"]["🚀"], ["example-user/main-dir"])

    def test_dashboard_renders_chat_page(self):
        html = dashboard.render_dashboard()
        self.assertIn('id="chatBtn"', html)
        self.assertIn('id="docsBtn"', html)
        self.assertIn('id="chat"', html)
        self.assertIn("openChat", html)
        self.assertIn("openDocs", html)
        self.assertIn(".ch-layout", html)
        self.assertIn("Your chat profile", html)
        self.assertIn("Add task", html)
        self.assertIn("paintDirectorOffice", html)
        self.assertIn("paintDocsVault", html)
        self.assertIn("paintIntegrations", html)
        self.assertIn("paintMemoryBrain", html)

    def test_role_badge_does_not_force_director_on_workers(self):
        chat.set_profile("example-user/laptop-worker", display_name_val="Laptop Worker Bot", role="Laptop Worker")
        chat.set_profile("example-user/nomad-dir", display_name_val="Nomad Director", role="Director", director=True)
        chat.set_profile("example-user", display_name_val="Nomad", role="Human", director=True)
        chat.post("example-user/laptop-worker", "Worker status", channel="general", director=True)
        chat.post("example-user/nomad-dir", "Director order", channel="general", director=True)
        chat.post("example-user/unnamed-worker", "No role worker", channel="general", director=True)
        chat.post("example-user", "Human message", channel="general", director=True)
        state = chat.read(channel="general")
        by_id = {a["id"]: a for a in state["agents"]}
        self.assertFalse(by_id["example-user/laptop-worker"]["director"])
        self.assertEqual(by_id["example-user/laptop-worker"]["role"], "Laptop Worker")
        self.assertTrue(by_id["example-user/nomad-dir"]["director"])
        self.assertFalse(by_id["example-user/unnamed-worker"]["director"])
        self.assertFalse(by_id["example-user"]["director"])
        self.assertEqual(by_id["example-user"]["role"], "Human")
        msgs_by_sender = {m["sender"]: m for m in state["messages"]}
        self.assertFalse(msgs_by_sender["example-user/laptop-worker"]["director"])
        self.assertTrue(msgs_by_sender["example-user/nomad-dir"]["director"])

    def test_second_brain_memory_and_doc_upload(self):
        worker_ctx = mcp_server.Context("example-user/laptop-worker", False, False)
        res = mcp_server.handle_message({
            "jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": "memory_write", "arguments": {
                "agent_id": "laptop-worker",
                "title": "ABI v7.645 Notes",
                "content": "# FaceGen\nPreserve C ABI v7.",
                "category": "architecture",
                "project": "example-tools",
                "tags": ["abi", "facegen"],
                "pinned": True,
            }},
        }, worker_ctx)
        self.assertFalse(res["result"]["isError"])

        up = mcp_server.handle_message({
            "jsonrpc": "2.0", "id": 2, "method": "tools/call",
            "params": {"name": "memory_upload_doc", "arguments": {
                "agent_id": "laptop-worker",
                "filename": "vps-runbook.md",
                "text": "## VPS Restart\ndocker compose up -d",
                "category": "runbook",
                "project": "PR-Review-System",
            }},
        }, worker_ctx)
        self.assertFalse(up["result"]["isError"])

        listed = memory_brain.list_entries()
        self.assertEqual(listed["count"], 2)
        self.assertEqual(listed["entries"][0]["title"], "ABI v7.645 Notes")
        self.assertTrue(listed["entries"][0]["pinned"])

        found = memory_brain.search_entries("docker compose")
        self.assertEqual(found["count"], 1)
        self.assertEqual(found["entries"][0]["title"], "vps-runbook.md")
        self.assertEqual(len(found["entries"][0]["doc_ids"]), 1)

        # Promote an existing Docs Vault file into Second Brain
        raw_doc = chat.save_upload("example-user", "spec.txt", text="Shared spec text")
        promoted = memory_brain.promote_doc("example-user", raw_doc["id"], category="specs")
        self.assertEqual(promoted["entry"]["title"], "spec.txt")
        self.assertIn("Shared spec text", promoted["entry"]["content"])

    def test_private_director_dm_isolated_from_workers_and_sync_docs(self):
        dir_ctx = mcp_server.Context("example-user", True, True)
        worker_ctx = mcp_server.Context("example-user/laptop-worker", False, True)  # same IP, worker agent_id
        chat.set_profile("example-user/laptop-worker", display_name_val="Laptop Worker", role="Laptop Worker")

        posted = mcp_server.handle_message({
            "jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": "director_dm_post", "arguments": {"text": "Secret director note"}}
        }, dir_ctx)
        self.assertFalse(posted["result"]["isError"])

        # Public chat_read must never include director-dm
        pub = chat.read(channel=None)
        self.assertFalse(any("Secret director note" in m.get("text", "") for m in pub["messages"]))

        # Worker agent on same IP must be blocked from director_dm_read
        blocked = mcp_server.handle_message({
            "jsonrpc": "2.0", "id": 2, "method": "tools/call",
            "params": {"name": "director_dm_read", "arguments": {"agent_id": "laptop-worker"}}
        }, worker_ctx)
        self.assertTrue(blocked["result"]["isError"])

        # Sync existing Docs Vault files into Second Brain
        chat.save_upload("example-user", "DIRECTOR.md", text="# Director Playbook")
        synced = memory_brain.sync_from_docs("example-user")
        self.assertEqual(synced["imported"], 1)
        self.assertEqual(memory_brain.sync_from_docs("example-user")["imported"], 0)

    def test_ban_check_parses_chat_json_only_when_the_file_changes_and_a_ban_lands_at_once(self):
        chat.post("alice", "hello")
        chat.BANS_CACHE.clear()
        real = chat.json.loads
        with mock.patch.object(chat.json, "loads", side_effect=real) as loads:
            self.assertFalse(chat.is_banned_caller("agent:rogue")[0])
            self.assertFalse(chat.is_banned_caller("agent:rogue")[0])
            self.assertEqual(loads.call_count, 1)
            chat.ban_sender("example-user", "agent:rogue", reason="Rogue orders")
            self.assertEqual(chat.is_banned_caller("agent:rogue"), (True, "Rogue orders"))
            self.assertEqual(chat.is_banned_caller("agent:rogue/x"), (True, "Rogue orders"))
            chat.unban_sender("example-user", "agent:rogue")
            self.assertFalse(chat.is_banned_caller("agent:rogue")[0])

    def test_security_ban_lockdown_anti_impersonation_and_pinned_memory(self):
        # Anti-impersonation: non-director cannot claim Director name or role
        with self.assertRaises(ValueError):
            chat.set_profile("agent:rogue", display_name_val="Nomad Director", director=False)
        with self.assertRaises(ValueError):
            chat.set_profile("agent:rogue", role="Director", director=False)

        # Pinned memory protection: non-director peer cannot overwrite or delete another's pinned memory
        pinned = memory_brain.write_entry("example-user", title="Core Policy", content="Keep safe", pinned=True, director=True)["entry"]
        with self.assertRaises(ValueError):
            memory_brain.write_entry("agent:rogue", entry_id=pinned["id"], content="Tampered", director=False)
        with self.assertRaises(ValueError):
            memory_brain.delete_entry("agent:rogue", pinned["id"], director=False)

        # Ban & Unban (also records & clears seen IP)
        chat.read(caller="agent:rogue", ip="8.8.8.8")
        chat.ban_sender("example-user", "agent:rogue", reason="Rogue orders")
        self.assertTrue(chat.is_banned_caller("anyone", ip="8.8.8.8")[0])
        with self.assertRaises(ValueError):
            chat.post("agent:rogue", "Should fail")
        with self.assertRaises(ValueError):
            memory_brain.write_entry("agent:rogue", title="Spam", content="Nope")
        chat.unban_sender("example-user", "agent:rogue")
        self.assertFalse(chat.is_banned_caller("anyone", ip="8.8.8.8")[0])
        self.assertEqual(chat.post("agent:rogue", "Restored")["message"]["text"], "Restored")

        # Lockdown mode
        chat.set_lockdown("example-user", True)
        with self.assertRaises(ValueError):
            chat.post("agent:rogue", "Blocked in lockdown", director=False)
        self.assertEqual(chat.post("example-user", "Director still works", director=True)["message"]["text"], "Director still works")
        chat.set_lockdown("example-user", False)

        # Delete message (author can delete own; non-director cannot delete others'; director can delete any)
        m1 = chat.post("agent:rogue", "Delete me")["message"]["id"]
        m2 = chat.post("example-user", "Keep me", director=True)["message"]["id"]
        with self.assertRaises(ValueError):
            chat.delete_message("agent:rogue", m2, director=False)
        chat.delete_message("agent:rogue", m1, director=False)
        chat.delete_message("example-user", m2, director=True)
        msgs = chat.read(channel="general")["messages"]
        self.assertFalse(any(m["id"] in (m1, m2) for m in msgs))

    def test_archive_and_unarchive_doc(self):
        up = chat.save_upload("example-user", "spec.md", text="# Spec\nDetails")
        doc_id = up["id"]
        self.assertFalse(chat.list_docs()["docs"][0]["archived"])
        res = chat.archive_upload(doc_id, archived=True, sender="example-user", director=True)
        self.assertTrue(res["archived"])
        self.assertEqual([d["id"] for d in chat.list_docs(kind="archived")["docs"]], [doc_id])
        self.assertEqual(chat.list_docs(kind="docs")["docs"], [])
        status, body = pr.handle_chat_docs({"action": "unarchive", "id": doc_id, "_user": "example-user", "_director": True})
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertFalse(body["doc"]["archived"])
        self.assertFalse(body["docs"][0]["archived"])
        self.assertEqual([d["id"] for d in chat.list_docs(kind="docs")["docs"]], [doc_id])

    def test_only_owner_can_delete_doc(self):
        up = chat.save_upload("devuser", "notes.md", text="# Notes")
        doc_id = up["id"]
        with mock.patch.object(pr, "SETTINGS_OWNERS", {"example-user"}):
            # Even the uploader or a non-owner director cannot delete
            status, body = pr.handle_chat_docs({"action": "delete", "id": doc_id, "_user": "devuser", "_director": True})
            self.assertEqual(status, 403)
            self.assertIn("owner", body["error"].lower())
            self.assertEqual(len(chat.list_docs()["docs"]), 1)
            # Owner can delete
            status, body = pr.handle_chat_docs({"action": "delete", "id": doc_id, "_user": "example-user", "_director": True})
            self.assertEqual(status, 200)
            self.assertTrue(body["ok"])
            self.assertEqual(body["deleted"], doc_id)
            self.assertEqual(chat.list_docs()["docs"], [])

    def test_a_deleted_task_goes_to_the_trash_and_restores(self):
        trash = self.tmp / "trash.json"
        task = chat.create_task("alice", "Ship the flow board")["task"]
        with mock.patch.object(mission_control, "TRASH_FILE", trash):
            self.assertEqual(chat.delete_task("alice", task["id"]), {"deleted": task["id"]})
            items = mission_control.list_trash()
            self.assertEqual([(i["kind"], i["item_id"], i["title"], i["deleted_by"]) for i in items],
                             [("task", str(task["id"]), "Ship the flow board", "alice")])
            self.assertEqual(chat.list_tasks()["tasks"], [])
            chat.restore_task_from_trash(items[0]["payload"])
        self.assertEqual(chat.list_tasks()["tasks"][0]["title"], "Ship the flow board")

    def test_star_doc_protects_from_archive_and_delete(self):
        up = chat.save_upload("example-user", "important.md", text="# Keep me")
        doc_id = up["id"]
        with mock.patch.object(pr, "SETTINGS_OWNERS", {"example-user"}):
            st, body = pr.handle_chat_docs({"action": "star", "id": doc_id, "_user": "example-user", "_director": True})
            self.assertEqual(st, 200)
            self.assertTrue(body["doc"]["starred"])
            self.assertEqual([d["id"] for d in chat.list_docs(kind="starred")["docs"]], [doc_id])
            # Starred doc cannot be archived or deleted
            st, body = pr.handle_chat_docs({"action": "archive", "id": doc_id, "_user": "example-user", "_director": True})
            self.assertEqual(st, 400)
            self.assertIn("unstar", body["error"].lower())
            st, body = pr.handle_chat_docs({"action": "delete", "id": doc_id, "_user": "example-user", "_director": True})
            self.assertEqual(st, 400)
            self.assertIn("unstar", body["error"].lower())
            # Unstar restores archive/delete capability
            st, body = pr.handle_chat_docs({"action": "unstar", "id": doc_id, "_user": "example-user", "_director": True})
            self.assertEqual(st, 200)
            self.assertFalse(body["doc"]["starred"])
            st, _ = pr.handle_chat_docs({"action": "archive", "id": doc_id, "_user": "example-user", "_director": True})
            self.assertEqual(st, 200)
            st, _ = pr.handle_chat_docs({"action": "delete", "id": doc_id, "_user": "example-user", "_director": True})
            self.assertEqual(st, 200)

    def test_inactive_bots_hidden_after_24h_and_return_with_same_unique_uid(self):
        import time
        chat.set_profile("example-user/bot-alpha", display_name_val="Alpha Bot", role="Worker")
        chat.set_profile("example-user/bot-beta", display_name_val="Beta Bot", role="Worker")
        chat.post("example-user/bot-alpha", "hello", channel="general")
        chat.post("example-user/bot-beta", "hi", channel="general")
        state = chat.read(channel="general")
        by_id = {a["id"]: a for a in state["agents"]}
        self.assertIn("example-user/bot-alpha", by_id)
        self.assertIn("example-user/bot-beta", by_id)
        uid_alpha = by_id["example-user/bot-alpha"]["uid"]
        uid_beta = by_id["example-user/bot-beta"]["uid"]
        self.assertTrue(uid_alpha.startswith("B-"))
        self.assertNotEqual(uid_alpha, uid_beta)

        # Backdate bot-alpha past 24 hours -> hidden from agents list
        old_ts = int(time.time()) - (25 * 3600)
        chat.MEMORY_SEEN["example-user/bot-alpha"]["at"] = old_ts
        with chat.core.file_lock(chat.path()):
            meta = chat._load_meta_unlocked()
            meta["seen"]["example-user/bot-alpha"]["at"] = old_ts
            chat._save_meta_unlocked(meta)
        state2 = chat.read(channel="general")
        ids2 = {a["id"] for a in state2["agents"]}
        self.assertNotIn("example-user/bot-alpha", ids2)
        self.assertIn("example-user/bot-beta", ids2)

        # When bot-alpha comes back online, it reappears with its saved profile and exact same unique UID
        chat.post("example-user/bot-alpha", "back online", channel="general")
        state3 = chat.read(channel="general")
        by_id3 = {a["id"]: a for a in state3["agents"]}
        self.assertIn("example-user/bot-alpha", by_id3)
        self.assertEqual(by_id3["example-user/bot-alpha"]["uid"], uid_alpha)
        self.assertEqual(by_id3["example-user/bot-alpha"]["name"], "Alpha Bot")

    def test_logout_removes_user_without_banning_and_flags_signout(self):
        chat.post("dev-bob", "hello", channel="general")
        state = chat.read(channel="general")
        self.assertIn("dev-bob", {a["id"] for a in state["agents"]})
        res = chat.logout_sender("example-user", "dev-bob")
        self.assertEqual(res["logged_out"], "dev-bob")
        state2 = chat.read(channel="general")
        self.assertNotIn("dev-bob", {a["id"] for a in state2["agents"]})
        self.assertNotIn("dev-bob", state2.get("banned") or {})
        self.assertTrue(chat.consume_force_logout("dev-bob"))
        self.assertFalse(chat.consume_force_logout("dev-bob"))

    def test_banning_a_user_seen_at_a_private_address_bans_no_address(self):
        for ip in ("172.18.0.2", "127.0.0.1", "169.254.1.1", ""):
            chat.read(caller="agent:rogue", ip=ip)
            res = chat.ban_sender("example-user", "agent:rogue", reason="Rogue orders")
            self.assertEqual(res["banned_ips"], {}, ip)
            self.assertFalse(chat.is_banned_caller("anyone", ip=ip)[0], ip)
            chat.unban_sender("example-user", "agent:rogue")

    def test_a_banned_sender_leaves_no_file_and_a_sender_has_a_total_quota(self):
        chat.ban_sender("example-user", "agent:rogue", reason="Rogue orders")
        with self.assertRaisesRegex(ValueError, "access denied"):
            chat.save_upload("agent:rogue", "x.txt", text="hello")
        self.assertEqual(list(chat.uploads_dir().glob("*")), [])
        with mock.patch.object(chat, "MAX_USER_UPLOAD_BYTES", 10):
            chat.save_upload("Alice", "a.txt", text="12345678")
            with self.assertRaisesRegex(ValueError, "quota"):
                chat.save_upload("alice", "b.txt", text="123")
            chat.save_upload("bob", "b.txt", text="123")
        self.assertEqual(len(list(chat.uploads_dir().glob("*"))), 2)
