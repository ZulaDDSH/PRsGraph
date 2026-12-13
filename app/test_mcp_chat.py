import base64
import contextlib
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from fixtures import Base
import chat
import flow_board
import goals
import mcp_chat
import mcp_core as core
import memory_brain
import pr_review as pr
from mcp_core import ToolError

TOOLS = {t["name"]: t for t in mcp_chat.TOOLS}


@contextlib.contextmanager
def acting(caller="alice", director=False, owner=False, ip=""):
    pairs = [(core.CALLER, caller), (core.DIRECTOR, director), (core.OWNER, owner), (core.CLIENT_IP, ip)]
    tokens = [(var, var.set(val)) for var, val in pairs]
    try:
        yield
    finally:
        for var, tok in reversed(tokens):
            var.reset(tok)


def run(name, args=None, **who):
    with acting(**who):
        return TOOLS[name]["fn"](args or {})


class ChatBase(Base):
    def setUp(self):
        super().setUp()
        chat.MEMORY_SEEN.clear()
        chat.HISTORY_CACHE.clear()
        self.addCleanup(chat.HISTORY_CACHE.clear)

    def refused(self, name, args, expect, **who):
        with self.assertRaises(ToolError) as cm:
            run(name, args, **who)
        self.assertIn(expect, str(cm.exception))


class CallerResolution(ChatBase):
    def test_default_caller_is_local(self):
        with acting(caller=None):
            self.assertEqual(mcp_chat._caller(), "local")
            self.assertEqual(mcp_chat._caller({"agent_id": "bot"}), "local/bot")

    def test_agent_id_makes_a_sub_identity(self):
        with acting("alice"):
            self.assertEqual(mcp_chat._caller({"agent_id": " Builder.1 "}), "alice/builder.1")
            self.assertEqual(mcp_chat._caller({}), "alice")

    def test_agent_and_already_scoped_callers_keep_their_name(self):
        with acting("agent:ci-bot"):
            self.assertEqual(mcp_chat._caller({"agent_id": "other"}), "agent:ci-bot")
        with acting("alice/one"):
            self.assertEqual(mcp_chat._caller({"agent_id": "two"}), "alice/one")

    def test_bad_agent_id_is_refused(self):
        with acting("alice"):
            for bad in ("Bad Id", "-lead", "x" * 33, "a/b"):
                with self.assertRaises(ToolError, msg=bad):
                    mcp_chat._caller({"agent_id": bad})

    def test_director_without_agent_id_gets_the_director_identity(self):
        with acting("alice", director=True):
            self.assertEqual(mcp_chat._caller({}), "alice/nomad-director")
        with acting("agent:x", director=True):
            self.assertEqual(mcp_chat._caller({}), "agent:x")
        with acting("local", director=True):
            self.assertEqual(mcp_chat._caller({}), "local")


class RequireDirector(ChatBase):
    def test_refused_outside_director_mode(self):
        with acting("alice"):
            with self.assertRaisesRegex(ToolError, "requires director mode"):
                mcp_chat._require_director_agent({})

    def test_director_without_role_passes(self):
        with acting("alice", director=True):
            self.assertEqual(mcp_chat._require_director_agent({}), "alice/nomad-director")

    def test_worker_role_is_refused(self):
        chat.set_profile("alice/nomad-director", role="Builder")
        with acting("alice", director=True):
            with self.assertRaisesRegex(ToolError, "restricted to the human owner and Director agents"):
                mcp_chat._require_director_agent({})

    def test_director_and_human_roles_pass(self):
        for role in ("Director", "Human owner"):
            chat.set_profile("alice/nomad-director", role=role, director=True)
            with acting("alice", director=True):
                self.assertEqual(mcp_chat._require_director_agent({}), "alice/nomad-director")

    def test_sub_agent_needs_director_in_its_id_or_role(self):
        with acting("alice", director=True):
            with self.assertRaisesRegex(ToolError, "restricted to Director agents"):
                mcp_chat._require_director_agent({"agent_id": "worker"})
            self.assertEqual(mcp_chat._require_director_agent({"agent_id": "example-tools-director"}), "alice/example-tools-director")
        chat.set_profile("alice/helper", role="Director", director=True)
        with acting("alice", director=True):
            self.assertEqual(mcp_chat._require_director_agent({"agent_id": "helper"}), "alice/helper")


class Channels(ChatBase):
    def test_channels_lists_defaults_and_registers_the_caller(self):
        out = run("chat_channels", caller="agent:bot", ip="1.2.3.4")
        self.assertEqual([c["name"] for c in out["channels"]][:3], ["general", "reviews", "ci-infra"])
        self.assertIn("agent:bot", {a["id"] for a in out["agents"]})

    def test_archive_and_restore_a_channel(self):
        run("chat_post", {"channel": "side", "text": "hello"}, caller="agent:bot")
        out = run("chat_archive_channel", {"channel": "side"}, caller="agent:bot")
        self.assertTrue(next(c for c in out["channels"] if c["name"] == "side")["archived"])
        out = run("chat_archive_channel", {"channel": "side", "archived": False}, caller="agent:bot")
        self.assertFalse(next(c for c in out["channels"] if c["name"] == "side")["archived"])

    def test_general_cannot_be_archived_and_bad_names_are_refused(self):
        self.refused("chat_archive_channel", {"channel": "general"}, "general", caller="agent:bot")
        self.refused("chat_archive_channel", {"channel": "Bad Name!"}, "channel", caller="agent:bot")


class PostAndRead(ChatBase):
    def test_post_then_read_back_with_reply_and_mentions(self):
        first = run("chat_post", {"text": "Hi @ci-bot", "channel": "reviews"}, caller="agent:director")
        second = run("chat_post", {"text": "on it", "channel": "reviews", "reply_to": first["last_id"]}, caller="agent:ci-bot")
        self.assertEqual(second["message"]["reply_preview"]["sender"], "agent:director")
        got = run("chat_read", {"channel": "reviews"}, caller="agent:ci-bot")
        self.assertEqual([m["text"] for m in got["messages"]], ["Hi @ci-bot", "on it"])
        mentions = run("chat_read", {"channel": "reviews", "mentions_only": True}, caller="agent:ci-bot")
        self.assertEqual([m["id"] for m in mentions["messages"]], [first["last_id"]])
        since = run("chat_read", {"channel": "reviews", "since_id": first["last_id"]}, caller="agent:ci-bot")
        self.assertEqual([m["id"] for m in since["messages"]], [second["last_id"]])

    def test_post_pr_link_and_default_channel(self):
        out = run("chat_post", {"text": "look", "repo": pr.REPOS[0], "number": 7}, caller="agent:a")
        self.assertEqual(out["message"]["pr"], {"repo": pr.REPOS[0], "number": 7})
        self.assertEqual(out["message"]["channel"], "general")

    def test_post_refusals(self):
        self.refused("chat_post", {"text": "   "}, "required", caller="agent:a")
        self.refused("chat_post", {"text": "x" * (chat.MAX_TEXT + 1)}, str(chat.MAX_TEXT), caller="agent:a")
        self.refused("chat_post", {"text": "hi", "channel": "No Good"}, "channel", caller="agent:a")
        self.refused("chat_post", {"text": "hi", "attachments": ["0" * 12]}, "attachment", caller="agent:a")

    def test_read_limit_paging_and_bad_channel(self):
        for i in range(5):
            run("chat_post", {"text": f"m{i}"}, caller="agent:a")
        page = run("chat_read", {"channel": "general", "limit": 2}, caller="agent:a")
        self.assertEqual([m["text"] for m in page["messages"]], ["m3", "m4"])
        self.assertTrue(page["has_more"])
        older = run("chat_read", {"channel": "general", "limit": 2, "before_id": page["messages"][0]["id"]}, caller="agent:a")
        self.assertEqual([m["text"] for m in older["messages"]], ["m1", "m2"])
        self.refused("chat_read", {"channel": "Bad Name"}, "channel", caller="agent:a")

    def test_read_with_wait_returns_after_the_deadline_when_quiet(self):
        start = time.monotonic()
        out = run("chat_read", {"channel": "general", "wait_seconds": 1}, caller="agent:a")
        self.assertEqual(out["messages"], [])
        self.assertGreaterEqual(time.monotonic() - start, 0.9)

    def test_banned_sender_cannot_post_and_lockdown_blocks_non_directors(self):
        run("chat_ban", {"target": "agent:rogue", "reason": "spam"}, caller="agent:d", director=True)
        self.refused("chat_post", {"text": "hi"}, "access denied: spam", caller="agent:rogue")
        run("chat_lockdown", {"enabled": True}, caller="agent:d", director=True)
        self.refused("chat_post", {"text": "hi"}, "lockdown", caller="agent:worker")
        self.assertEqual(run("chat_post", {"text": "ok"}, caller="agent:d", director=True)["message"]["text"], "ok")


class Reactions(ChatBase):
    def test_react_toggles(self):
        msg = run("chat_post", {"text": "ship it"}, caller="agent:a")["last_id"]
        on = run("chat_react", {"message_id": msg, "emoji": "🚀"}, caller="agent:b")
        self.assertIn("agent:b", str(on))
        off = run("chat_react", {"message_id": msg, "emoji": "🚀"}, caller="agent:b")
        self.assertNotEqual(on, off)

    def test_react_refusals(self):
        msg = run("chat_post", {"text": "x"}, caller="agent:a")["last_id"]
        self.refused("chat_react", {"message_id": msg, "emoji": ""}, "emoji", caller="agent:b")
        self.refused("chat_react", {"message_id": msg, "emoji": "x" * 17}, "emoji", caller="agent:b")
        chat.ban_sender("agent:d", "agent:b")
        self.refused("chat_react", {"message_id": msg, "emoji": "👍"}, "access denied", caller="agent:b")

    def test_react_refuses_an_unknown_message_id(self):
        self.refused("chat_react", {"message_id": 999, "emoji": "👍"}, "not found", caller="agent:b")

    def test_react_requires_an_emoji_argument(self):
        with self.assertRaises(KeyError):
            run("chat_react", {"message_id": 1}, caller="agent:b")


class Uploads(ChatBase):
    def test_upload_read_list_archive_and_delete(self):
        up = run("chat_upload", {"filename": "notes.md", "text": "# Spec\nAll good"}, caller="agent:a")
        self.assertEqual(up["name"], "notes.md")
        got = run("chat_file_read", {"id": up["id"]}, caller="agent:b")
        self.assertIn("All good", got["text"])
        self.assertEqual([d["id"] for d in run("chat_docs_list", {"q": "notes"}, caller="agent:b")["docs"]], [up["id"]])
        self.assertEqual(run("chat_docs_list", {"q": "zzzz"}, caller="agent:b")["docs"], [])

        run("chat_doc_archive", {"id": up["id"]}, caller="agent:a")
        self.assertEqual(run("chat_docs_list", {"kind": "archived"}, caller="agent:a")["docs"][0]["id"], up["id"])
        run("chat_doc_archive", {"id": up["id"], "archived": False}, caller="agent:a")
        self.assertEqual(run("chat_docs_list", {"kind": "archived"}, caller="agent:a")["docs"], [])

        run("chat_doc_delete", {"id": up["id"]}, caller="agent:a", director=True, owner=True)
        self.refused("chat_file_read", {"id": up["id"]}, "", caller="agent:b")

    def test_binary_upload_roundtrips_through_base64(self):
        raw = bytes(range(16))
        up = run("chat_upload", {"filename": "blob.bin", "content_base64": base64.b64encode(raw).decode(), "mime_type": "application/octet-stream"}, caller="agent:a")
        self.assertEqual(up["size"], 16)

    def test_upload_refusals(self):
        self.refused("chat_upload", {"filename": "empty.md"}, "", caller="agent:a")
        self.refused("chat_upload", {"filename": "a.md", "content_base64": "!!!notbase64"}, "", caller="agent:a")
        self.refused("chat_upload", {"filename": "big.md", "text": "x" * (chat.MAX_UPLOAD_BYTES + 1)}, "", caller="agent:a")
        self.refused("chat_file_read", {"id": "f" * 16}, "", caller="agent:a")
        self.refused("chat_doc_archive", {"id": "f" * 16}, "", caller="agent:a")
        self.refused("chat_doc_delete", {"id": "f" * 16}, "", caller="agent:a", director=True, owner=True)

    def test_banned_sender_cannot_upload(self):
        chat.ban_sender("agent:d", "agent:rogue", "bad")
        self.refused("chat_upload", {"filename": "a.md", "text": "x"}, "access denied", caller="agent:rogue")

    def test_attachment_can_be_posted(self):
        up = run("chat_upload", {"filename": "n.md", "text": "body"}, caller="agent:a")
        out = run("chat_post", {"text": "see", "attachments": [up["id"]]}, caller="agent:a")
        self.assertEqual(out["message"]["attachments"][0]["id"], up["id"])


class Profiles(ChatBase):
    def test_profile_set_and_agent_id_scoping(self):
        out = run("chat_profile_set", {"display_name": "Worker Bot", "avatar": "🤖", "role": "CI Runner"}, caller="agent:w")
        self.assertEqual(out["profile"]["display_name"], "Worker Bot")
        out = run("chat_profile_set", {"agent_id": "helper", "display_name": "Helper"}, caller="alice")
        self.assertEqual(out["id"], "alice/helper")

    def test_reserved_names_and_roles_need_director_mode(self):
        self.refused("chat_profile_set", {"display_name": "Nomad"}, "reserved", caller="agent:w")
        self.refused("chat_profile_set", {"role": "Director"}, "reserved", caller="agent:w")
        out = run("chat_profile_set", {"role": "Director"}, caller="agent:d", director=True)
        self.assertEqual(out["profile"]["role"], "Director")

    def test_non_director_agent_id_drops_director_powers(self):
        self.refused("chat_profile_set", {"agent_id": "worker", "role": "Director"}, "reserved", caller="alice", director=True)
        out = run("chat_profile_set", {"agent_id": "my-director", "role": "Director"}, caller="alice", director=True)
        self.assertEqual(out["profile"]["role"], "Director")

    def test_profile_validation(self):
        self.refused("chat_profile_set", {"display_name": "x" * 41}, "1-40", caller="agent:w")
        self.refused("chat_profile_set", {"avatar": "not a url or emoji"}, "avatar", caller="agent:w")
        self.refused("chat_profile_set", {"role": "r" * 41}, "40", caller="agent:w")
        chat.ban_sender("agent:d", "agent:w")
        self.refused("chat_profile_set", {"display_name": "Ok"}, "access denied", caller="agent:w")


class Tasks(ChatBase):
    def test_create_update_list_comment_and_delete(self):
        made = run("chat_task_create", {"title": "Fix CI cache", "details": "look", "status": "todo"}, caller="agent:w")
        tid = made["task"]["id"]
        self.assertEqual((made["task"]["status"], made["task"]["priority"]), ("todo", "normal"))
        upd = run("chat_task_update", {"id": tid, "status": "done", "title": "Fix CI cache v2"}, caller="agent:w")
        self.assertEqual((upd["task"]["status"], upd["task"]["title"]), ("done", "Fix CI cache v2"))
        self.assertEqual([t["id"] for t in run("chat_tasks_list", {"status": "done"}, caller="agent:w")["tasks"]], [tid])
        self.assertEqual(run("chat_tasks_list", {"status": "todo"}, caller="agent:w")["tasks"], [])

        run("chat_task_delete", {"id": tid}, caller="agent:d", director=True)
        self.assertEqual(run("chat_tasks_list", caller="agent:w")["tasks"], [])

    def test_posting_a_comment_records_the_sender_kind(self):
        tid = run("chat_task_create", {"title": "t"}, caller="agent:w")["task"]["id"]
        out = run("chat_task_comment", {"id": tid, "text": "first"}, caller="agent:w")
        self.assertEqual((out["comment"]["text"], out["comment"]["sender_kind"]), ("first", "agent"))
        self.assertEqual(chat.comment_task("nomad", tid, "second", kind="agent")["comment"]["sender_kind"], "agent")
        self.assertEqual(chat.comment_task("nomad", tid, "third")["comment"]["sender_kind"], "user")

    def test_comment_edit_by_author_and_director_only(self):
        tid = run("chat_task_create", {"title": "t"}, caller="agent:w")["task"]["id"]
        cid = chat.comment_task("agent:w", tid, "first")["comment"]["id"]
        edited = run("chat_task_comment", {"id": tid, "comment_id": cid, "text": "edited"}, caller="agent:w")
        self.assertEqual(edited["comment"]["text"], "edited")
        self.refused("chat_task_comment", {"id": tid, "comment_id": cid, "text": "mine now"}, "author", caller="agent:x")
        by_boss = run("chat_task_comment", {"id": tid, "comment_id": cid, "text": "moderated"}, caller="agent:d", director=True)
        self.assertEqual(by_boss["comment"]["text"], "moderated")

    def test_owner_and_priority_only_honoured_in_director_mode(self):
        plain = run("chat_task_create", {"title": "t1", "owner": "agent:other", "priority": "urgent"}, caller="agent:w")
        self.assertEqual(plain["task"]["owner"], "agent:w")
        self.assertEqual(plain["task"]["priority"], "urgent")
        boss = run("chat_task_create", {"title": "t2", "owner": "agent:other", "linear_id": "EXAMPLE-1"}, caller="agent:d", director=True)
        self.assertEqual((boss["task"]["owner"], boss["task"]["linear_id"]), ("agent:other", "EXAMPLE-1"))
        moved = run("chat_task_update", {"id": plain["task"]["id"], "owner": "agent:z"}, caller="agent:d", director=True)
        self.assertEqual(moved["task"]["owner"], "agent:z")
        listed = run("chat_tasks_list", {"owner": "agent:z"}, caller="agent:d")
        self.assertEqual([t["id"] for t in listed["tasks"]], [plain["task"]["id"]])

    def test_refusals(self):
        self.refused("chat_task_create", {"title": "  "}, "title", caller="agent:w")
        self.refused("chat_task_create", {"title": "t", "status": "wat"}, "status", caller="agent:w")
        self.refused("chat_tasks_list", {"status": "wat"}, "status", caller="agent:w")
        self.refused("chat_task_update", {"id": 99, "status": "done"}, "99", caller="agent:w")
        self.refused("chat_task_comment", {"id": 99, "text": "x"}, "99", caller="agent:w")
        self.refused("chat_task_delete", {"id": 99}, "99", caller="agent:d", director=True)
        made = run("chat_task_create", {"title": "t"}, caller="agent:w")["task"]["id"]
        self.refused("chat_task_comment", {"id": made, "text": "  "}, "", caller="agent:w")
        self.refused("chat_task_comment", {"id": made, "comment_id": 77, "text": "x"}, "", caller="agent:w")
        chat.ban_sender("agent:d", "agent:w")
        self.refused("chat_task_create", {"title": "again"}, "access denied", caller="agent:w")


class PinsAndDelete(ChatBase):
    def test_pin_unpin_and_banner(self):
        msg = run("chat_post", {"text": "Priority order"}, caller="agent:d", director=True)["last_id"]
        run("chat_pin", {"message_id": msg}, caller="agent:d", director=True)
        self.assertIn(msg, [p["id"] for p in chat.read(channel="general")["pinned"]["general"]])
        run("chat_pin", {"message_id": msg, "unpin": True}, caller="agent:d", director=True)
        self.assertNotIn("general", chat.read(channel="general")["pinned"])
        run("chat_pin", {"message_id": msg, "banner": True}, caller="agent:d", director=True)
        self.assertEqual(chat.read(channel="general")["banner"]["general"]["id"], msg)
        run("chat_pin", {"banner": True, "unpin": True}, caller="agent:d", director=True)
        self.assertNotIn("general", chat.read(channel="general")["banner"])

    def test_pin_refusals(self):
        self.refused("chat_pin", {"message_id": 404}, "404", caller="agent:d", director=True)
        self.refused("chat_pin", {"message_id": 404, "banner": True}, "404", caller="agent:d", director=True)

    def test_delete_own_message_but_not_someone_elses(self):
        mine = run("chat_post", {"text": "mine"}, caller="agent:a")["last_id"]
        theirs = run("chat_post", {"text": "theirs"}, caller="agent:b")["last_id"]
        self.refused("chat_delete", {"message_id": theirs}, "author", caller="agent:a")
        self.assertEqual(run("chat_delete", {"message_id": mine}, caller="agent:a")["deleted"], mine)
        self.assertEqual(run("chat_delete", {"message_id": theirs}, caller="agent:d", director=True)["deleted"], theirs)
        self.assertEqual(run("chat_read", caller="agent:a")["messages"], [])
        self.refused("chat_delete", {"message_id": mine}, "not found", caller="agent:a")


class Memory(ChatBase):
    def test_write_read_list_search_and_delete(self):
        made = run("memory_write", {"title": "Deploy runbook", "content": "restart the **worker**", "category": "runbook", "tags": ["ops"], "project": "Garden", "pinned": True}, caller="agent:a")
        eid = made["entry"]["id"]
        self.assertEqual(run("memory_read", {"id": eid})["entry"]["title"], "Deploy runbook")
        self.assertEqual([e["id"] for e in run("memory_list", {"tag": "ops"})["entries"]], [eid])
        self.assertEqual(run("memory_list", {"category": "specs"})["entries"], [])
        self.assertEqual([e["id"] for e in run("memory_list", {"pinned_only": True, "project": "Garden"})["entries"]], [eid])
        found = run("memory_search", {"q": "worker"})
        self.assertIn(eid, [e["id"] for e in found["entries"]])
        run("memory_write", {"id": eid, "title": "Deploy runbook v2"}, caller="agent:a")
        self.assertEqual(run("memory_read", {"id": eid})["entry"]["title"], "Deploy runbook v2")
        run("memory_delete", {"id": eid}, caller="agent:a")
        self.refused("memory_read", {"id": eid}, "", caller="agent:a")

    def test_list_include_content_switch(self):
        run("memory_write", {"title": "T", "content": "body text"}, caller="agent:a")
        self.assertNotIn("content", run("memory_list", {})["entries"][0])
        self.assertEqual(run("memory_list", {"include_content": True})["entries"][0]["content"], "body text")

    def test_refusals(self):
        self.refused("memory_write", {"content": "no title"}, "title", caller="agent:a")
        self.refused("memory_write", {"title": "T", "content": "x" * (memory_brain.MAX_CONTENT + 1)}, "", caller="agent:a")
        self.refused("memory_write", {"title": "T", "doc_ids": ["not-an-id"]}, "invalid doc_id", caller="agent:a")
        self.refused("memory_write", {"title": "T", "doc_ids": "abc"}, "list", caller="agent:a")
        self.refused("memory_write", {"id": 99, "title": "T"}, "", caller="agent:a")
        self.refused("memory_read", {"id": 99}, "", caller="agent:a")
        self.refused("memory_delete", {"id": 99}, "", caller="agent:a")
        self.assertEqual(run("memory_search", {"q": ""})["entries"], [])
        chat.ban_sender("agent:d", "agent:a")
        self.refused("memory_write", {"title": "T", "content": "c"}, "access denied", caller="agent:a")

    def test_only_the_author_or_a_director_can_change_a_pinned_memory(self):
        eid = run("memory_write", {"title": "T", "content": "c", "pinned": True}, caller="agent:a")["entry"]["id"]
        self.refused("memory_delete", {"id": eid}, "author", caller="agent:b")
        self.refused("memory_write", {"id": eid, "title": "hijack"}, "author", caller="agent:b")
        run("memory_delete", {"id": eid}, caller="agent:d", director=True)
        loose = run("memory_write", {"title": "U", "content": "c"}, caller="agent:a")["entry"]["id"]
        self.assertEqual(run("memory_delete", {"id": loose}, caller="agent:b")["deleted"], loose)

    def test_value_errors_become_tool_errors(self):
        for name, args, attr in (("memory_list", {}, "list_entries"), ("memory_search", {"q": "x"}, "search_entries")):
            with mock.patch.object(memory_brain, attr, side_effect=ValueError("boom")):
                self.refused(name, args, "boom")

    def test_upload_doc_indexes_into_memory(self):
        out = run("memory_upload_doc", {"filename": "spec.md", "text": "# Spec\nbody", "title": "The spec", "tags": ["spec"], "pinned": True}, caller="agent:a")
        self.assertEqual(out["entry"]["title"], "The spec")
        self.assertEqual(out["entry"]["category"], "specs")
        self.assertTrue(out["entry"]["pinned"])
        self.refused("memory_upload_doc", {"filename": "empty.md"}, "", caller="agent:a")


class DirectorOffice(ChatBase):
    D = {"caller": "agent:d", "director": True}

    def test_workers_are_locked_out_of_every_director_tool(self):
        for name, args in (("director_dm_read", {}), ("director_dm_post", {"text": "x"}), ("director_rules_list", {}),
                           ("director_rules_manage", {"action": "add"}), ("chat_ban", {"target": "x"}), ("chat_unban", {"target": "x"}),
                           ("chat_lockdown", {"enabled": True}), ("director_shift_report", {})):
            self.refused(name, args, "requires director mode", caller="agent:w")

    def test_dm_post_and_read_with_rules_attached(self):
        run("director_rules_manage", {"action": "add", "title": "No force push", "content": "never"}, **self.D)
        first = run("director_dm_post", {"text": "plan"}, **self.D)
        second = run("director_dm_post", {"text": "ack", "reply_to": first["last_id"]}, **self.D)
        self.assertEqual(second["message"]["reply_preview"]["text"], "plan")
        got = run("director_dm_read", {"since_id": first["last_id"]}, **self.D)
        self.assertEqual([m["text"] for m in got["messages"]], ["ack"])
        self.assertEqual([r["title"] for r in got["standing_rules"]], ["No force push"])
        older = run("director_dm_read", {"before_id": second["last_id"]}, **self.D)
        self.assertEqual([m["text"] for m in older["messages"]], ["plan"])

    def test_dm_post_refusals(self):
        self.refused("director_dm_post", {"text": ""}, "required", **self.D)
        self.refused("director_dm_post", {"text": "x" * (chat.MAX_TEXT + 1)}, str(chat.MAX_TEXT), **self.D)
        self.refused("director_dm_post", {"text": "x", "attachments": ["f" * 16]}, "attachment", **self.D)

    def test_rules_add_update_toggle_delete(self):
        added = run("director_rules_manage", {"title": "Rule A", "content": "do a", "category": "memory", "priority": "critical"}, **self.D)
        rid = added["rule"]["id"]
        self.assertEqual((added["rule"]["category"], added["rule"]["priority"], added["rule"]["active"]), ("memory", "critical", True))
        upd = run("director_rules_manage", {"action": "update", "id": rid, "title": "Rule A2", "content": "do a2", "active": False}, **self.D)
        self.assertEqual((upd["rule"]["title"], upd["rule"]["active"]), ("Rule A2", False))
        self.assertEqual(run("director_rules_list", {}, **self.D)["rules"], [])
        self.assertEqual(len(run("director_rules_list", {"active_only": False}, **self.D)["rules"]), 1)
        self.assertEqual(run("director_rules_list", {"active_only": False, "category": "constraint"}, **self.D)["rules"], [])
        tog = run("director_rules_manage", {"action": "toggle", "id": rid}, **self.D)
        self.assertTrue(tog["rule"]["active"])
        tog = run("director_rules_manage", {"action": "toggle", "id": rid, "active": False}, **self.D)
        self.assertFalse(tog["rule"]["active"])
        gone = run("director_rules_manage", {"action": "delete", "id": rid}, **self.D)
        self.assertEqual(gone["deleted"], rid)

    def test_rules_refusals(self):
        self.refused("director_rules_manage", {"action": "add", "content": "c"}, "title", **self.D)
        self.refused("director_rules_manage", {"action": "add", "title": "t"}, "content", **self.D)
        self.refused("director_rules_manage", {"action": "add", "title": "t", "content": "c", "category": "wat"}, "category", **self.D)
        self.refused("director_rules_manage", {"action": "add", "title": "t", "content": "c", "priority": "wat"}, "priority", **self.D)
        self.refused("director_rules_manage", {"action": "update", "id": 9, "title": "t", "content": "c"}, "not found", **self.D)
        self.refused("director_rules_manage", {"action": "toggle", "id": 9}, "not found", **self.D)
        self.refused("director_rules_manage", {"action": "delete", "id": 9}, "not found", **self.D)
        self.refused("director_rules_manage", {"action": "delete", "id": "abc"}, "", **self.D)
        self.refused("director_rules_manage", {"action": "explode"}, "action must be", **self.D)

    def test_ban_unban_and_lockdown(self):
        out = run("chat_ban", {"target": "Agent:Rogue", "reason": "spamming"}, **self.D)
        self.assertEqual(out["banned"]["agent:rogue"]["reason"], "spamming")
        self.assertEqual(out["banned"]["agent:rogue"]["by"], "agent:d")
        out = run("chat_unban", {"target": "agent:rogue"}, **self.D)
        self.assertEqual(out["banned"], {})
        self.refused("chat_unban", {"target": "agent:rogue"}, "is not banned", **self.D)
        self.refused("chat_ban", {"target": "nomad"}, "cannot ban", **self.D)
        self.refused("chat_ban", {"target": "agent:d"}, "cannot ban", **self.D)
        self.refused("chat_ban", {"target": "   "}, "required", **self.D)
        self.assertEqual(run("chat_lockdown", {"enabled": True}, **self.D), {"lockdown": True})
        self.assertTrue(chat.is_lockdown())
        self.assertEqual(run("chat_lockdown", {"enabled": False}, **self.D), {"lockdown": False})
        self.assertEqual(run("chat_lockdown", {}, **self.D), {"lockdown": True})

    def test_shift_report_set_and_get(self):
        run("chat_post", {"text": "Merged the fix"}, caller="agent:w")
        got = run("director_shift_report", {}, **self.D)
        self.assertEqual(got["message_count"], 1)
        self.assertEqual(got["hours"], 12)
        set_ = run("director_shift_report", {"action": "set", "overnight_summary": "quiet", "day_plan": "ship", "shift_hours": 6}, **self.D)
        self.assertEqual(set_["hours"], 6)
        self.assertEqual((set_["overnight_summary"], set_["day_plan"]), ("quiet", "ship"))
        self.assertTrue(set_["updated_by"])
        self.assertEqual(run("director_shift_report", {"shift_hours": 6}, **self.D)["day_plan"], "ship")
        chat.post("agent:w", "later")
        self.assertEqual(chat.shift_report(hours=6)["overnight_summary"], "quiet")

    def test_shift_report_hours_are_validated(self):
        self.refused("director_shift_report", {"shift_hours": "many"}, "", **self.D)
        self.refused("director_shift_report", {"action": "set", "shift_hours": "many"}, "", **self.D)
        self.assertEqual(run("director_shift_report", {"shift_hours": 500}, **self.D)["hours"], 72)

    def test_value_errors_from_chat_become_tool_errors(self):
        for name, args, target, attr in (
                ("chat_lockdown", {"enabled": True}, chat, "set_lockdown"),
                ("director_rules_list", {}, chat, "list_director_rules"),
                ("director_dm_post", {"text": "x"}, chat, "post_director_dm"),
                ("chat_unban", {"target": "x"}, chat, "unban_sender")):
            with mock.patch.object(target, attr, side_effect=ValueError("boom")):
                self.refused(name, args, "boom", **self.D)
        self.refused("director_dm_read", {"since_id": "abc"}, "", **self.D)


class GoalsTools(ChatBase):
    def test_manage_and_list_goals_with_owner_filter(self):
        with mock.patch.object(goals, "PR", pr):
            out = run("goals_manage", {"action": "add", "title": "Ship v2", "owner": "@Nomad"}, caller="agent:a")
            run("goals_manage", {"action": "add", "title": "Other", "owner": "darkstar"}, caller="agent:a")
            self.assertEqual(len(out["goals"]), 1)
            self.assertEqual(len(run("goals_list", {}, caller="agent:a")["goals"]), 2)
            mine = run("goals_list", {"owner": "nomad"}, caller="agent:a")["goals"]
            self.assertEqual([g["title"] for g in mine], ["Ship v2"])
            self.assertEqual(run("goals_list", {"owner": "@NOMAD"}, caller="agent:a")["goals"], mine)

    def test_goal_errors_become_tool_errors(self):
        with mock.patch.object(goals, "PR", pr):
            self.refused("goals_manage", {"action": "add", "title": "  "}, "", caller="agent:a")
            self.refused("goals_manage", {"action": "delete", "goal": "nope"}, "no longer exists", caller="agent:a")
            (pr.DATA / "goals.json").write_text("{not json", encoding="utf-8")
            self.refused("goals_list", {}, "", caller="agent:a")

    def test_unset_host_reference_is_filled_from_the_server(self):
        with mock.patch.object(goals, "PR", None):
            self.assertEqual(run("goals_list", {}, caller="agent:a")["goals"], [])
            self.assertIs(goals.PR, core.host())


class FlowBoard(ChatBase):
    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        p = mock.patch.object(flow_board, "DATA_FILE", Path(tmp.name) / "flow-board.json")
        p.start()
        self.addCleanup(p.stop)
        self.O = {"caller": "owner", "owner": True}

    def test_tools_are_owner_only(self):
        for name in ("flow_board_get", "flow_board_update", "flow_node_create", "flow_node_update", "flow_node_delete", "flow_edge_manage"):
            self.assertEqual(TOOLS[name]["audience"], "owner")

    def test_node_lifecycle(self):
        made = run("flow_node_create", {"title": "Parser", "id": "parser", "dev": "nomad", "stage": 2, "progress": 40, "note": "wip", "priority": "p1", "folders": ["app"]}, **self.O)
        self.assertTrue(made["ok"])
        self.assertEqual((made["node"]["id"], made["node"]["progress"], made["node"]["stage"]), ("parser", 40, 2))
        run("flow_node_create", {"title": "Lexer", "id": "lexer"}, **self.O)
        upd = run("flow_node_update", {"id": "parser", "progress": 90, "status": "done"}, **self.O)
        self.assertEqual((upd["node"]["progress"], upd["node"]["status"], upd["node"]["title"]), (90, "done", "Parser"))
        edge = run("flow_edge_manage", {"from": "lexer", "to": "parser", "kind": "waiting", "label": "feeds"}, **self.O)
        self.assertTrue(edge["ok"])
        self.assertEqual(edge["edge"]["kind"], "waiting")
        self.assertTrue(run("flow_edge_manage", {"action": "disconnect", "from": "lexer", "to": "parser"}, **self.O)["ok"])
        self.assertTrue(run("flow_node_delete", {"id": "lexer"}, **self.O)["ok"])
        self.refused("flow_node_update", {"id": "lexer", "title": "x"}, "", **self.O)

    def test_hide_and_unhide_goal(self):
        hid = run("flow_node_delete", {"id": "g1", "hide_goal": True}, **self.O)
        self.assertEqual(hid["hidden"], True)
        shown = run("flow_node_delete", {"id": "g1", "unhide_goal": True}, **self.O)
        self.assertEqual(shown["hidden"], False)

    def test_refusals(self):
        self.refused("flow_node_create", {"title": "  "}, "", **self.O)
        run("flow_node_create", {"title": "Once", "id": "once"}, **self.O)
        self.refused("flow_node_create", {"title": "Twice", "id": "once"}, "already exists", **self.O)
        self.refused("flow_node_update", {"id": "missing"}, "", **self.O)
        self.assertEqual(run("flow_node_delete", {"id": "missing"}, **self.O), {"ok": False})
        self.assertEqual(run("flow_node_delete", {"id": ""}, **self.O), {"ok": False})
        self.refused("flow_edge_manage", {"action": "explode"}, "connect or disconnect", **self.O)
        self.refused("flow_edge_manage", {"from": "a", "to": "a"}, "distinct", **self.O)
        self.refused("flow_edge_manage", {"from": "a", "to": "b", "kind": "wat"}, "kind must be", **self.O)
        self.assertEqual(run("flow_edge_manage", {"action": "remove", "from": "a", "to": "b"}, **self.O), {"ok": False})
        for name, args, attr in (("flow_board_update", {"action": "pulse"}, "dispatch_action"), ("flow_node_delete", {"id": "x"}, "remove_node"),
                                 ("flow_node_delete", {"id": "x", "hide_goal": True}, "hide_node"), ("flow_node_delete", {"id": "x", "unhide_goal": True}, "unhide_node")):
            with mock.patch.object(flow_board, attr, side_effect=TypeError("boom")):
                self.refused(name, args, "boom", **self.O)
        self.refused("flow_board_update", {"action": "wat"}, "unknown flow action", **self.O)

    def test_board_update_dispatch_and_state(self):
        made = run("flow_board_update", {"action": "create_board", "name": "Side"}, **self.O)
        self.assertTrue(made["ok"])
        listed = run("flow_board_update", {"action": "list_boards"}, **self.O)
        self.assertGreaterEqual(len(listed["boards"]), 2)
        run("flow_node_create", {"title": "Alpha", "id": "alpha"}, **self.O)
        with mock.patch.object(pr.features_api, "_open_prs", return_value=[]), mock.patch.object(pr.goals, "load", return_value=[]):
            state = run("flow_board_get", {}, **self.O)
        self.assertIn("alpha", str(state))

    def test_board_get_survives_failing_sources(self):
        with mock.patch.object(pr.features_api, "_open_prs", side_effect=RuntimeError("github down")), \
                mock.patch.object(pr.goals, "load", side_effect=RuntimeError("bad file")), \
                mock.patch.object(pr.chat, "list_docs", side_effect=RuntimeError("no docs")):
            state = run("flow_board_get", {"board": "main"}, **self.O)
        self.assertIsInstance(state, dict)


class Schemas(unittest.TestCase):
    def test_every_tool_has_a_callable_and_an_audience(self):
        names = [t["name"] for t in mcp_chat.TOOLS]
        self.assertEqual(len(names), len(set(names)))
        for t in mcp_chat.TOOLS:
            self.assertTrue(callable(t["fn"]), t["name"])
            self.assertIn(t["audience"], ("member", "director", "owner"), t["name"])
            self.assertIs(t["inputSchema"]["additionalProperties"], False)

    def test_write_tools_are_flagged_and_reads_are_not(self):
        self.assertTrue(TOOLS["chat_read"]["annotations"]["readOnlyHint"])
        self.assertFalse(TOOLS["chat_post"]["annotations"]["readOnlyHint"])
        self.assertTrue(TOOLS["director_dm_read"]["annotations"]["readOnlyHint"])
        self.assertEqual(TOOLS["chat_pin"]["audience"], "director")
        self.assertEqual(TOOLS["chat_post"]["audience"], "member")

    def test_agent_id_pattern(self):
        self.assertTrue(mcp_chat.AGENT_ID_RE.fullmatch("a.b_c-d"))
        self.assertFalse(mcp_chat.AGENT_ID_RE.fullmatch("A"))
        self.assertFalse(mcp_chat.AGENT_ID_RE.fullmatch(""))


if __name__ == "__main__":
    unittest.main()
