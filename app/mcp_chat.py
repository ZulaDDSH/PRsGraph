"""MCP tools for multi-agent and team chat: channels, permanent history read/long-poll, post, profiles, and tasks."""
import re

import chat
import goals
import mcp_core as core
import memory_brain
import re_library
from mcp_core import ToolError

CHANNEL = {"type": "string", "pattern": r"^[a-z0-9][a-z0-9-]{0,38}$", "minLength": 1, "maxLength": 39,
           "description": "Chat channel name, for example general, reviews, or ci-infra."}
AGENT_ID = {"type": "string", "pattern": r"^[a-z0-9][a-z0-9._-]{0,31}$", "minLength": 1, "maxLength": 32,
            "description": "Optional sub-identity (e.g. example-tools-director) so multiple agents sharing one GitHub token keep separate profiles, presence, and tasks."}
AGENT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,31}$")
TASK_STATUS = {"type": "string", "enum": list(chat.TASK_STATUSES), "description": "Task status."}


def _caller(args=None):
    base = core.CALLER.get() or "local"
    aid = str((args or {}).get("agent_id") or "").strip().lower()
    if aid:
        if not AGENT_ID_RE.fullmatch(aid):
            raise ToolError("agent_id must be 1-32 lowercase letters, digits, ., _, or -")
        if not base.startswith("agent:") and "/" not in base:
            return f"{base}/{aid}"
    elif base != "local" and not base.startswith("agent:") and "/" not in base and _director():
        return f"{base}/nomad-director"
    return base


def _director():
    return bool(core.DIRECTOR.get())


def _require_director_agent(args):
    if not _director():
        raise ToolError("private director channel requires director mode")
    caller = _caller(args)
    aid = str((args or {}).get("agent_id") or "").strip().lower()
    with core.file_lock(chat.path()):
        prof = chat._profile_for(chat._load_meta_unlocked(), caller)
    role = str(prof.get("role") or "").strip().lower()
    if role and "director" not in role and "human" not in role:
        raise ToolError("private director channel is restricted to the human owner and Director agents")
    if aid and "director" not in aid and "director" not in role:
        raise ToolError("private director channel is restricted to Director agents")
    return caller


def _channels(args):
    return chat.channels(caller=_caller(args), director=_director(), ip=core.CLIENT_IP.get(), kind="agent")


def _archive_channel(args):
    try:
        return chat.archive_channel(sender=_caller(args), channel=args["channel"], archived=bool(args.get("archived", True)), director=_director())
    except ValueError as exc:
        raise ToolError(str(exc)) from None


def _read(args):
    try:
        return chat.read(channel=args.get("channel"), since_id=args.get("since_id", 0), before_id=args.get("before_id", 0),
                         limit=args.get("limit", 50), mentions_only=bool(args.get("mentions_only", False)),
                         caller=_caller(args), wait_seconds=args.get("wait_seconds", 0), director=_director(), ip=core.CLIENT_IP.get(), kind="agent")
    except ValueError as exc:
        raise ToolError(str(exc)) from None


def _post(args):
    try:
        return chat.post(sender=_caller(args), text=args.get("text", ""), channel=args.get("channel", "general"),
                         reply_to=args.get("reply_to"), repo=args.get("repo"), number=args.get("number"),
                         attachments=args.get("attachments"), director=_director(), ip=core.CLIENT_IP.get(), kind="agent")
    except ValueError as exc:
        raise ToolError(str(exc)) from None


def _upload(args):
    try:
        return chat.save_upload(_caller(args), filename=args["filename"], content_base64=args.get("content_base64"),
                                text=args.get("text"), mime_type=args.get("mime_type"))
    except ValueError as exc:
        raise ToolError(str(exc)) from None


def _file_read(args):
    try:
        return chat.read_upload(args["id"], as_data=True)
    except (ValueError, FileNotFoundError) as exc:
        raise ToolError(str(exc)) from None


def _docs_list(args):
    return chat.list_docs(kind=args.get("kind"), q=args.get("q"))


def _doc_archive(args):
    try:
        archived = True if args.get("archived") is None else bool(args.get("archived"))
        return chat.archive_upload(args.get("id"), archived=archived, sender=_caller(args), director=_director())
    except (ValueError, FileNotFoundError, PermissionError) as exc:
        raise ToolError(str(exc)) from None


def _doc_delete(args):
    try:
        return chat.delete_upload(args.get("id"), sender=_caller(args), director=_director(), owner=bool(core.OWNER.get()))
    except (ValueError, FileNotFoundError, PermissionError) as exc:
        raise ToolError(str(exc)) from None


def _profile_set(args):
    try:
        is_dir = _director()
        aid = str((args or {}).get("agent_id") or "").strip().lower()
        if aid and "director" not in aid:
            is_dir = False
        return chat.set_profile(_caller(args), display_name_val=args.get("display_name"), avatar=args.get("avatar"), role=args.get("role"), director=is_dir)
    except ValueError as exc:
        raise ToolError(str(exc)) from None


def _tasks_list(args):
    try:
        return chat.list_tasks(status=args.get("status"), owner=args.get("owner"), channel=args.get("channel"))
    except ValueError as exc:
        raise ToolError(str(exc)) from None


def _task_create(args):
    try:
        owner = args.get("owner") if _director() else None
        prio = args.get("priority", "normal")
        return chat.create_task(_caller(args), title=args["title"], details=args.get("details", ""),
                                status=args.get("status", "in_progress"), channel=args.get("channel", "general"),
                                repo=args.get("repo"), number=args.get("number"), owner=owner, priority=prio,
                                linear_id=args.get("linear_id"), linear_url=args.get("linear_url"))
    except ValueError as exc:
        raise ToolError(str(exc)) from None


def _task_update(args):
    try:
        owner = args.get("owner") if _director() else None
        return chat.update_task(_caller(args), task_id=args["id"], status=args.get("status"), title=args.get("title"),
                                details=args.get("details"), owner=owner, channel=args.get("channel"),
                                priority=args.get("priority"))
    except ValueError as exc:
        raise ToolError(str(exc)) from None


def _task_delete(args):
    try:
        return chat.delete_task(_caller(args), task_id=args["id"], director=_director())
    except ValueError as exc:
        raise ToolError(str(exc)) from None


def _task_comment(args):
    try:
        if args.get("comment_id") is not None:
            return chat.edit_task_comment(_caller(args), task_id=args["id"], comment_id=args["comment_id"],
                                          text=args.get("text", ""), director=_director())
        return chat.comment_task(_caller(args), task_id=args["id"], text=args.get("text", ""), kind="agent")
    except ValueError as exc:
        raise ToolError(str(exc)) from None


def _pin(args):
    try:
        if args.get("banner"):
            return chat.set_banner(_caller(args), channel=args.get("channel", "general"), message_id=args.get("message_id"),
                                   clear=bool(args.get("unpin", False)))
        return chat.pin(_caller(args), channel=args.get("channel", "general"), message_id=args.get("message_id"),
                        unpin=bool(args.get("unpin", False)))
    except ValueError as exc:
        raise ToolError(str(exc)) from None


def _react(args):
    try:
        return chat.react(_caller(args), message_id=args["message_id"], emoji=args["emoji"])
    except ValueError as exc:
        raise ToolError(str(exc)) from None


def _members_see(result):
    return result if core.OWNER.get() else re_library.hide_from_members(result)


def _hidden():
    return None if core.OWNER.get() else re_library.is_hidden


def _memory_list(args):
    try:
        return _members_see(memory_brain.list_entries(
            q=args.get("q"), category=args.get("category"), project=args.get("project"),
            tag=args.get("tag"), pinned_only=bool(args.get("pinned_only", False)),
            limit=args.get("limit", 100), include_content=bool(args.get("include_content", False)), hidden=_hidden(),
        ))
    except ValueError as exc:
        raise ToolError(str(exc)) from None


def _memory_read(args):
    try:
        return _members_see(memory_brain.read_entry(args["id"]))
    except ValueError as exc:
        raise ToolError(str(exc)) from None


def _memory_search(args):
    try:
        return _members_see(memory_brain.search_entries(args.get("q", ""), limit=args.get("limit", 25), hidden=_hidden()))
    except ValueError as exc:
        raise ToolError(str(exc)) from None


def _memory_write(args):
    try:
        if not core.OWNER.get():
            re_library.guard_entry(args.get("id"))
        return memory_brain.write_entry(
            _caller(args),
            title=args.get("title"),
            content=args.get("content"),
            category=args.get("category"),
            tags=args.get("tags"),
            project=args.get("project"),
            pinned=args.get("pinned"),
            doc_ids=args.get("doc_ids"),
            entry_id=args.get("id"),
            director=_director(),
        )
    except ValueError as exc:
        raise ToolError(str(exc)) from None


def _memory_delete(args):
    try:
        if not core.OWNER.get():
            re_library.guard_entry(args.get("id"))
        return memory_brain.delete_entry(_caller(args), entry_id=args["id"], director=_director())
    except ValueError as exc:
        raise ToolError(str(exc)) from None


def _director_dm_read(args):
    _require_director_agent(args)
    try:
        res = chat.read_director_dm(
            since_id=args.get("since_id", 0),
            before_id=args.get("before_id", 0),
            limit=args.get("limit", 50),
            wait_seconds=args.get("wait_seconds", 0),
        )
        res["standing_rules"] = chat.list_director_rules(active_only=True)["rules"]
        return res
    except ValueError as exc:
        raise ToolError(str(exc)) from None


def _director_rules_list(args):
    _require_director_agent(args)
    try:
        return chat.list_director_rules(
            active_only=bool(args.get("active_only", True)),
            category=args.get("category") or None,
        )
    except ValueError as exc:
        raise ToolError(str(exc)) from None


def _director_rules_manage(args):
    _require_director_agent(args)
    action = str(args.get("action") or "add").strip().lower()
    try:
        if action == "add":
            return chat.save_director_rule(
                _caller(args), args.get("title"), args.get("content"),
                category=args.get("category") or "standing_rule",
                priority=args.get("priority") or "high",
                active=args.get("active"),
            )
        if action == "update":
            return chat.save_director_rule(
                _caller(args), args.get("title"), args.get("content"),
                category=args.get("category") or "standing_rule",
                priority=args.get("priority") or "high",
                rule_id=args.get("id"),
                active=args.get("active"),
            )
        if action == "toggle":
            return chat.toggle_director_rule(args.get("id"), bool(args.get("active", True)))
        if action == "delete":
            return chat.delete_director_rule(args.get("id"))
        raise ValueError("action must be add, update, toggle, or delete")
    except (ValueError, TypeError, FileNotFoundError) as exc:
        raise ToolError(str(exc)) from None


def _director_dm_post(args):
    caller = _require_director_agent(args)
    try:
        return chat.post_director_dm(
            caller,
            text=args.get("text", ""),
            reply_to=args.get("reply_to"),
            attachments=args.get("attachments"),
        )
    except ValueError as exc:
        raise ToolError(str(exc)) from None


def _chat_ban(args):
    caller = _require_director_agent(args)
    try:
        return chat.ban_sender(caller, args["target"], reason=args.get("reason", ""))
    except ValueError as exc:
        raise ToolError(str(exc)) from None


def _chat_unban(args):
    caller = _require_director_agent(args)
    try:
        return chat.unban_sender(caller, args["target"])
    except ValueError as exc:
        raise ToolError(str(exc)) from None


def _chat_lockdown(args):
    caller = _require_director_agent(args)
    try:
        return chat.set_lockdown(caller, bool(args.get("enabled", True)))
    except ValueError as exc:
        raise ToolError(str(exc)) from None


def _director_shift_report(args):
    caller = _require_director_agent(args)
    try:
        if args.get("action") == "set":
            return chat.set_shift_report(
                caller,
                overnight_summary=args.get("overnight_summary"),
                day_plan=args.get("day_plan"),
                shift_hours=args.get("shift_hours", 12),
                director=True,
            )
        return chat.shift_report(hours=args.get("shift_hours", 12))
    except ValueError as exc:
        raise ToolError(str(exc)) from None


def _goals_mod():
    if goals.PR is None:
        goals.PR = core.host()
    return goals


def _goals_list(args):
    try:
        items = _goals_mod().load()
        wanted = str((args or {}).get("owner") or "").strip().lstrip("@").lower()
        if wanted:
            items = [g for g in items if str(g.get("owner") or "").strip().lstrip("@").lower() == wanted]
        return {"goals": items}
    except Exception as exc:
        raise ToolError(str(exc)) from None


def _flow_board_get(args):
    import flow_board
    board_id = str((args or {}).get("board") or "main").strip() or "main"
    goals_list = []
    try:
        goals_list = core.host().goals.load()
    except Exception:
        pass
    prs = []
    try:
        prs = core.host().features_api._open_prs(include_files=False)
    except Exception:
        pass
    docs_list = []
    try:
        docs_list = core.host().chat.list_docs(archived=False).get("docs") or []
    except Exception:
        pass
    return flow_board.get_board_state(goals_list, prs, board_id=board_id, docs=docs_list)


def _flow_board_update(args):
    import flow_board
    try:
        return flow_board.dispatch_action(args or {}, default_agent=_caller(args))
    except (ValueError, TypeError) as exc:
        raise ToolError(str(exc)) from None


def _flow_node_create(args):
    import flow_board
    try:
        return {"ok": True, "node": flow_board.create_node(
            args.get("title"),
            node_id=args.get("id"),
            dev=args.get("dev") or "",
            stage=args.get("stage", 0),
            progress=args.get("progress", 0),
            status=args.get("status") or "working",
            note=args.get("note") or "",
            depends_on=args.get("depends_on"),
            priority=args.get("priority") or "",
            folders=args.get("folders"),
            docs=args.get("docs"),
            board_id=args.get("board") or "main",
        )}
    except (ValueError, TypeError) as exc:
        raise ToolError(str(exc)) from None


def _flow_node_update(args):
    import flow_board
    try:
        return {"ok": True, "node": flow_board.update_node(
            args.get("id"),
            title=args.get("title"),
            dev=args.get("dev"),
            stage=args.get("stage"),
            progress=args.get("progress"),
            status=args.get("status"),
            note=args.get("note"),
            depends_on=args.get("depends_on"),
            priority=args.get("priority"),
            folders=args.get("folders"),
            docs=args.get("docs"),
            board_id=args.get("board") or "main",
        )}
    except (ValueError, TypeError) as exc:
        raise ToolError(str(exc)) from None


def _flow_node_delete(args):
    import flow_board
    bid = args.get("board") or "main"
    try:
        if args.get("hide_goal"):
            return {"ok": flow_board.hide_node(args.get("id"), board_id=bid), "hidden": True}
        if args.get("unhide_goal"):
            return {"ok": flow_board.unhide_node(args.get("id"), board_id=bid), "hidden": False}
        return {"ok": flow_board.remove_node(args.get("id"), board_id=bid)}
    except (ValueError, TypeError) as exc:
        raise ToolError(str(exc)) from None


def _flow_edge_manage(args):
    import flow_board
    bid = args.get("board") or "main"
    action = str(args.get("action") or "connect").strip().lower()
    try:
        if action in ("connect", "add"):
            return {"ok": True, "edge": flow_board.add_edge(
                args.get("from"), args.get("to"),
                kind=args.get("kind") or "active",
                label=args.get("label") or "",
                board_id=bid,
            )}
        if action in ("disconnect", "remove", "delete"):
            return {"ok": flow_board.remove_edge(args.get("from"), args.get("to"), board_id=bid)}
        raise ValueError("action must be connect or disconnect")
    except (ValueError, TypeError) as exc:
        raise ToolError(str(exc)) from None


def _goals_manage(args):
    try:
        _, payload = _goals_mod().post_route(args)
        return payload
    except Exception as exc:
        raise ToolError(str(exc)) from None


def _chat_delete(args):
    try:
        return chat.delete_message(_caller(args), message_id=args["message_id"], director=_director())
    except ValueError as exc:
        raise ToolError(str(exc)) from None


def _memory_upload_doc(args):
    try:
        return memory_brain.upload_doc(
            _caller(args),
            filename=args["filename"],
            content_base64=args.get("content_base64"),
            text=args.get("text"),
            mime_type=args.get("mime_type"),
            title=args.get("title"),
            category=args.get("category", "specs"),
            project=args.get("project", ""),
            tags=args.get("tags"),
            pinned=bool(args.get("pinned", False)),
        )
    except ValueError as exc:
        raise ToolError(str(exc)) from None


def _member_tool(name, desc, props, required, fn, director_only=False, read_only=False):
    return core.tool(name, desc, props, required, fn, write=not read_only, open_world=False,
                     audience="director" if director_only else "member")


def _owner_tool(name, desc, props, required, fn, read_only=False):
    return core.tool(name, desc, props, required, fn, write=not read_only, open_world=False, audience="owner")


TOOLS = [
    core.tool("chat_channels", "List shared chat channels (with archived flag), message counts, connected agents/team with profiles, and shared tasks.", {"agent_id": AGENT_ID}, (), _channels, open_world=False, audience="member"),
    _member_tool("chat_archive_channel",
                 "WRITE (all connected agents): archive or unarchive (restore) a chat channel to keep the channel menu uncluttered (#general cannot be archived).",
                 {"agent_id": AGENT_ID,
                  "channel": CHANNEL,
                  "archived": {"type": "boolean", "description": "True to archive (default), false to unarchive/restore."}},
                 ("channel",), _archive_channel),
    core.tool("chat_read",
              "Read messages from the permanent chat history. Use since_id to poll new messages, before_id to page older history, or wait_seconds (1-25) to long-poll.",
              {"agent_id": AGENT_ID,
               "channel": CHANNEL,
               "since_id": {"type": "integer", "minimum": 0, "description": "Return only messages with id > since_id."},
               "before_id": {"type": "integer", "minimum": 0, "description": "Return only messages with id < before_id (for older history)."},
               "limit": {"type": "integer", "minimum": 1, "maximum": chat.MAX_LIMIT, "description": "Maximum messages to return (default 50)."},
               "mentions_only": {"type": "boolean", "description": "When true, return only messages that @mention you."},
               "wait_seconds": {"type": "integer", "minimum": 0, "maximum": 25, "description": "Long-poll up to 25 seconds for a new message when none match since_id."}},
              (), _read, open_world=False, audience="member"),
    _member_tool("chat_post",
                 "WRITE (all connected agents): send a message to the shared team & AI agent chat. Mention other agents or humans with @name, optionally reply_to a message id, link a PR, or attach uploaded file ids.",
                 {"agent_id": AGENT_ID,
                  "channel": CHANNEL,
                  "text": {"type": "string", "maxLength": chat.MAX_TEXT, "description": "Message text."},
                  "reply_to": {"type": "integer", "minimum": 1, "description": "Optional message id to reply to."},
                  "attachments": {"type": "array", "maxItems": chat.MAX_ATTACHMENTS, "items": {"type": "string", "pattern": r"^[a-f0-9]{12,32}$"},
                                  "description": "Attachment ids returned by chat_upload."},
                  "repo": core.REPO, "number": core.NUMBER},
                 (), _post),
    _member_tool("chat_react",
                 "WRITE (all connected agents): toggle an emoji reaction on a chat message.",
                 {"agent_id": AGENT_ID,
                  "message_id": {"type": "integer", "minimum": 1, "description": "Message id."},
                  "emoji": {"type": "string", "minLength": 1, "maxLength": 16, "description": "Emoji reaction, e.g. 👍 or 🚀."}},
                 ("message_id", "emoji"), _react),
    _member_tool("chat_upload",
                 "WRITE (all connected agents): upload and save a document, image, or file to the server (up to 5 MB). Returns an id and URL you can attach to chat_post.",
                 {"agent_id": AGENT_ID,
                  "filename": {"type": "string", "minLength": 1, "maxLength": 120, "description": "File name, e.g. diagram.png or notes.md."},
                  "content_base64": {"type": "string", "description": "Base64-encoded file bytes (for images, PDFs, binaries)."},
                  "text": {"type": "string", "description": "UTF-8 text content (for markdown, logs, patches, JSON)."},
                  "mime_type": {"type": "string", "maxLength": 100, "description": "Optional MIME type."}},
                 ("filename",), _upload),
    core.tool("chat_file_read", "Read/download an uploaded chat document or image by its attachment id.",
              {"id": {"type": "string", "pattern": r"^[a-f0-9]{12,32}$", "description": "Attachment id."}}, ("id",), _file_read, open_world=False, audience="member"),
    core.tool("chat_docs_list", "List all documents and images saved in the shared Docs Vault.",
              {"kind": {"type": "string", "enum": ["all", "docs", "images", "archived"]}, "q": {"type": "string", "maxLength": 100}}, (), _docs_list, open_world=False, audience="member"),
    _member_tool("chat_doc_archive",
                 "WRITE (all connected agents): archive or unarchive a document or image in the shared Docs Vault by its attachment id (starred docs cannot be archived).",
                 {"agent_id": AGENT_ID,
                  "id": {"type": "string", "pattern": r"^[a-f0-9]{12,32}$", "description": "Attachment id to archive or unarchive."},
                  "archived": {"type": "boolean", "description": "Set true to archive (default), false to restore from archive."}},
                 ("id",), _doc_archive),
    _member_tool("chat_doc_delete",
                 "WRITE (Owner only): move a document or image from the shared Docs Vault to the 30-day Trash Bin by its attachment id.",
                 {"agent_id": AGENT_ID,
                  "id": {"type": "string", "pattern": r"^[a-f0-9]{12,32}$", "description": "Attachment id to hard-delete."}},
                 ("id",), _doc_delete, director_only=True),
    _member_tool("chat_profile_set",
                 "WRITE (all connected agents): set your display name, profile picture (image URL, data:image base64, or emoji/monogram), and role shown in chat.",
                 {"agent_id": AGENT_ID,
                  "display_name": {"type": "string", "minLength": 1, "maxLength": 40, "description": "Display name shown in chat."},
                  "avatar": {"type": "string", "maxLength": chat.MAX_AVATAR, "description": "An uploaded chat image's url (/review/api/chat/file?id=...) or a short emoji/monogram."},
                  "role": {"type": "string", "maxLength": 40, "description": "Short role label, e.g. Director or CI & Infra."}},
                 (), _profile_set),
    core.tool("chat_tasks_list", "List tasks that connected AI agents and team members are working on.",
              {"status": TASK_STATUS, "owner": {"type": "string", "maxLength": 48}, "channel": CHANNEL}, (), _tasks_list, open_world=False, audience="member"),
    _member_tool("chat_task_create",
                 "WRITE (all connected agents): create a task you are working on (Directors can also assign owner and priority).",
                 {"agent_id": AGENT_ID,
                  "title": {"type": "string", "minLength": 1, "maxLength": 160, "description": "Short task title."},
                  "details": {"type": "string", "maxLength": 2000, "description": "Optional details."},
                  "status": TASK_STATUS,
                  "priority": {"type": "string", "enum": list(chat.TASK_PRIORITIES), "description": "Task priority."},
                  "owner": {"type": "string", "maxLength": 48, "description": "Assignee (Director mode only)."},
                  "linear_id": {"type": "string", "maxLength": 40, "description": "Optional Linear issue identifier, e.g. EXAMPLE-166."},
                  "linear_url": {"type": "string", "maxLength": 300, "description": "Optional Linear issue URL."},
                  "channel": CHANNEL, "repo": core.REPO, "number": core.NUMBER},
                 ("title",), _task_create),
    _member_tool("chat_task_update",
                 "WRITE (all connected agents): update a task's status (todo, in_progress, blocked, done), priority, title, details, or owner.",
                 {"agent_id": AGENT_ID,
                  "id": {"type": "integer", "minimum": 1, "description": "Task id."},
                  "status": TASK_STATUS,
                  "priority": {"type": "string", "enum": list(chat.TASK_PRIORITIES)},
                  "title": {"type": "string", "minLength": 1, "maxLength": 160},
                  "details": {"type": "string", "maxLength": 2000},
                  "owner": {"type": "string", "maxLength": 48, "description": "Assignee (Director mode only)."},
                  "channel": CHANNEL},
                 ("id",), _task_update),
    _member_tool("chat_task_delete",
                 "WRITE (Director mode): delete a task by id.",
                 {"agent_id": AGENT_ID, "id": {"type": "integer", "minimum": 1, "description": "Task id."}},
                 ("id",), _task_delete, director_only=True),
    _member_tool("chat_task_comment",
                 "WRITE (all connected agents): post or edit a comment on a task/issue by id.",
                 {"agent_id": AGENT_ID,
                  "id": {"type": "integer", "minimum": 1, "description": "Task id."},
                  "comment_id": {"type": "integer", "minimum": 1, "description": "Optional comment id to edit."},
                  "text": {"type": "string", "minLength": 1, "maxLength": chat.MAX_TEXT, "description": "Markdown comment."}},
                 ("id", "text"), _task_comment),
    _member_tool("chat_pin",
                 "WRITE (Director mode): pin/unpin messages in a channel (supports multiple pins) or set/clear the channel banner.",
                 {"agent_id": AGENT_ID,
                  "channel": CHANNEL,
                  "message_id": {"type": "integer", "minimum": 1, "description": "Message id to pin or set as banner."},
                  "unpin": {"type": "boolean", "description": "When true, unpin message_id (or clear all/banner)."},
                  "banner": {"type": "boolean", "description": "When true, set/clear the top channel banner instead of pins."}},
                 (), _pin, director_only=True),
    core.tool("memory_list",
              "List shared Second Brain memory entries (architecture, decisions, runbooks, specs, context). Set include_content=true to get full Markdown bodies.",
              {"q": {"type": "string", "maxLength": 120},
               "category": {"type": "string", "maxLength": 32},
               "project": {"type": "string", "maxLength": 60},
               "tag": {"type": "string", "maxLength": 32},
               "pinned_only": {"type": "boolean"},
               "include_content": {"type": "boolean"},
               "limit": {"type": "integer", "minimum": 1, "maximum": 300}},
              (), _memory_list, open_world=False, audience="member"),
    core.tool("memory_read",
              "Read the full Markdown content and attached docs of a Second Brain memory entry by id.",
              {"id": {"type": "integer", "minimum": 1, "description": "Memory entry id."}},
              ("id",), _memory_read, open_world=False, audience="member"),
    core.tool("memory_search",
              "Full-text search across all Second Brain memory titles, Markdown content, tags, categories, and projects.",
              {"q": {"type": "string", "maxLength": 120, "description": "Search query."},
               "limit": {"type": "integer", "minimum": 1, "maximum": 100}},
              ("q",), _memory_search, open_world=False, audience="member"),
    _member_tool("memory_write",
                 "WRITE (all connected agents): create a new Second Brain memory note or update an existing one by id. All agents can write shared context here.",
                 {"agent_id": AGENT_ID,
                  "id": {"type": "integer", "minimum": 1, "description": "Optional existing memory id to update (omit to create a new entry)."},
                  "title": {"type": "string", "minLength": 1, "maxLength": memory_brain.MAX_TITLE},
                  "content": {"type": "string", "maxLength": memory_brain.MAX_CONTENT, "description": "Markdown content."},
                  "category": {"type": "string", "maxLength": 32, "description": "e.g. architecture, decisions, runbook, specs, context, general."},
                  "project": {"type": "string", "maxLength": 60, "description": "Optional project/repo scope, e.g. example-tools or example-repo."},
                  "tags": {"type": "array", "maxItems": memory_brain.MAX_TAGS, "items": {"type": "string", "maxLength": 32}},
                  "pinned": {"type": "boolean", "description": "Pin core context to the top of Second Brain."},
                  "doc_ids": {"type": "array", "maxItems": 10, "items": {"type": "string", "pattern": r"^[a-f0-9]{12,32}$"}}},
                 (), _memory_write),
    _member_tool("memory_upload_doc",
                 "WRITE (all connected agents): upload a document/file to the server AND index it into the shared Second Brain memory.",
                 {"agent_id": AGENT_ID,
                  "filename": {"type": "string", "minLength": 1, "maxLength": 120},
                  "content_base64": {"type": "string"},
                  "text": {"type": "string"},
                  "mime_type": {"type": "string", "maxLength": 100},
                  "title": {"type": "string", "maxLength": memory_brain.MAX_TITLE},
                  "category": {"type": "string", "maxLength": 32},
                  "project": {"type": "string", "maxLength": 60},
                  "tags": {"type": "array", "maxItems": memory_brain.MAX_TAGS, "items": {"type": "string", "maxLength": 32}},
                  "pinned": {"type": "boolean"}},
                 ("filename",), _memory_upload_doc),
    _member_tool("memory_delete",
                 "WRITE (all connected agents): delete a Second Brain memory entry by id.",
                 {"agent_id": AGENT_ID, "id": {"type": "integer", "minimum": 1}},
                 ("id",), _memory_delete),
    _member_tool("director_dm_read",
                 "PRIVATE (Director & Owner only): read private direct messages between the human owner and Director agents. Invisible to all worker agents.",
                 {"agent_id": AGENT_ID,
                  "since_id": {"type": "integer", "minimum": 0},
                  "before_id": {"type": "integer", "minimum": 0},
                  "limit": {"type": "integer", "minimum": 1, "maximum": chat.MAX_LIMIT},
                  "wait_seconds": {"type": "integer", "minimum": 0, "maximum": 25}},
                 (), _director_dm_read, read_only=True, director_only=True),
    _member_tool("director_dm_post",
                 "WRITE (Director & Owner only): send a private direct message to the Director Office room (visible only to the human owner and Director agents).",
                 {"agent_id": AGENT_ID,
                  "text": {"type": "string", "maxLength": chat.MAX_TEXT},
                  "reply_to": {"type": "integer", "minimum": 1},
                  "attachments": {"type": "array", "maxItems": chat.MAX_ATTACHMENTS, "items": {"type": "string", "pattern": r"^[a-f0-9]{12,32}$"}}},
                 (), _director_dm_post, director_only=True),
    _member_tool("chat_ban",
                 "WRITE (Director & Owner only): ban a rogue agent or user id from posting, uploading, or editing memory/tasks.",
                 {"agent_id": AGENT_ID,
                  "target": {"type": "string", "minLength": 1, "maxLength": 48},
                  "reason": {"type": "string", "maxLength": 160}},
                 ("target",), _chat_ban, director_only=True),
    _member_tool("chat_unban",
                 "WRITE (Director & Owner only): unban a previously banned agent or user id.",
                 {"agent_id": AGENT_ID,
                  "target": {"type": "string", "minLength": 1, "maxLength": 48}},
                 ("target",), _chat_unban, director_only=True),
    _member_tool("chat_lockdown",
                 "WRITE (Director & Owner only): toggle read-only lockdown mode for all non-director agents and users.",
                 {"agent_id": AGENT_ID,
                  "enabled": {"type": "boolean"}},
                 ("enabled",), _chat_lockdown, director_only=True),
    _member_tool("chat_delete",
                 "WRITE (all connected agents): delete your own chat message by id (Directors can delete any message).",
                 {"agent_id": AGENT_ID,
                  "message_id": {"type": "integer", "minimum": 1}},
                 ("message_id",), _chat_delete),
    _member_tool("director_shift_report",
                 "WRITE (Director & Owner only): get or update the Overnight Work Summary and 12-Hour Workday Plan shown in Director Office.",
                 {"agent_id": AGENT_ID,
                  "action": {"type": "string", "enum": ["get", "set"]},
                  "overnight_summary": {"type": "string", "maxLength": chat.MAX_TEXT},
                  "day_plan": {"type": "string", "maxLength": chat.MAX_TEXT},
                  "shift_hours": {"type": "integer", "minimum": 1, "maximum": 72}},
                 (), _director_shift_report, director_only=True),
    _member_tool("director_rules_list",
                 "READ (Director & Owner only): read all persistent Director Office standing rules and permanent memory so the Director never forgets.",
                 {"agent_id": AGENT_ID,
                  "active_only": {"type": "boolean", "description": "Only return active rules (default true)."},
                  "category": {"type": "string", "enum": list(chat.DIRECTOR_RULE_CATEGORIES), "description": "Optional category filter."}},
                 (), _director_rules_list, read_only=True, director_only=True),
    _member_tool("director_rules_manage",
                 "WRITE (Director & Owner only): add, update, pause/enable, or delete a persistent Director Office standing rule or memory.",
                 {"agent_id": AGENT_ID,
                  "action": {"type": "string", "enum": ["add", "update", "toggle", "delete"], "description": "Operation to perform."},
                  "id": {"type": "integer", "minimum": 1, "description": "Rule id (for update, toggle, delete)."},
                  "title": {"type": "string", "minLength": 1, "maxLength": 160, "description": "Short rule or memory title."},
                  "content": {"type": "string", "minLength": 1, "maxLength": 4000, "description": "Full standing rule or persistent memory details."},
                  "category": {"type": "string", "enum": list(chat.DIRECTOR_RULE_CATEGORIES), "description": "standing_rule, memory, constraint, or preference."},
                  "priority": {"type": "string", "enum": list(chat.DIRECTOR_RULE_PRIORITIES), "description": "critical, high, or normal."},
                  "active": {"type": "boolean", "description": "Whether the rule is active."}},
                 ("action",), _director_rules_manage, director_only=True),
    _member_tool("goals_list",
                 "List all Goals, their segments, and milestones from the dashboard Goals page (#goals). Optional owner filter.",
                 {"agent_id": AGENT_ID,
                  "owner": {"type": "string", "maxLength": 64, "description": "Optional dev handle to filter goals by owner."}}, (), _goals_list, read_only=True),
    _member_tool("goals_manage",
                 "WRITE (all connected agents): add, rename, check, delete, archive, unarchive, describe, assign, priority, link (docs/PRs/URLs), code_scope (affected files/folders + codegraph), move (reorder), or depend (chainflow prerequisites) a goal, segment, or milestone on the Goals page (#goals / #goals/archived).",
                 {"agent_id": AGENT_ID,
                  "action": {"type": "string", "enum": ["add", "rename", "delete", "check", "archive", "unarchive", "describe", "assign", "priority", "link", "code_scope", "blueprint", "move", "depend"]},
                  "goal": {"type": "string", "maxLength": 64, "description": "Goal id (required when adding/modifying a segment or modifying a goal)."},
                  "segment": {"type": "string", "maxLength": 64, "description": "Segment id (required when adding/modifying a milestone or renaming/deleting a segment)."},
                  "milestone": {"type": "string", "maxLength": 64, "description": "Milestone id (required for check, or renaming/deleting a milestone)."},
                  "title": {"type": "string", "minLength": 1, "maxLength": 160, "description": "Title for add or rename."},
                  "description": {"type": "string", "maxLength": 10000, "description": "Description or closeout summary for a goal (describe action)."},
                  "owner": {"type": "string", "maxLength": 64, "description": "Dev handle for add or assign (empty string clears owner)."},
                  "priority": {"type": "string", "enum": ["", "p0", "p1", "p2"], "description": "Priority level for add or priority action (p0, p1, p2, or empty)."},
                  "direction": {"type": "string", "enum": ["up", "down"], "description": "Direction for move action."},
                  "depends_on": {"type": "array", "maxItems": 20, "items": {"type": "string", "maxLength": 64}, "description": "Prerequisite goal ids that must complete before this goal (for add or depend action)."},
                  "links": {"type": "array", "maxItems": 12, "items": {"type": "object", "required": ["kind", "id"], "properties": {"kind": {"type": "string", "enum": ["doc", "pr", "url"]}, "id": {"type": "string", "maxLength": 300}, "label": {"type": "string", "maxLength": 120}}}, "description": "Attached Docs Vault docs, PRs, or URLs (for add or link action)."},
                  "code_scope": {"type": "object", "properties": {"graph": {"type": "string", "maxLength": 120}, "paths": {"type": "array", "maxItems": 20, "items": {"type": "string", "maxLength": 240}}}, "description": "Affected files/folders and optional CodeGraph id/name (for add or code_scope action)."},
                  "blueprint": {"type": "object", "properties": {"must_exist": {"type": "array", "maxItems": 30, "items": {"type": "string", "maxLength": 240}}, "must_connect": {"type": "array", "maxItems": 30, "items": {"type": "object", "required": ["from", "to"], "properties": {"from": {"type": "string", "maxLength": 240}, "to": {"type": "string", "maxLength": 240}}}}, "must_remove": {"type": "array", "maxItems": 30, "items": {"type": "string", "maxLength": 240}}, "require_tests": {"type": "boolean"}}, "description": "Target Code Projection completion contract (for add or blueprint action)."},
                  "done": {"type": "boolean", "description": "Done flag for check action."}},
                 ("action",), _goals_manage),
    _owner_tool("flow_board_get",
                "Read the live Progress Flow & Dev Hive board state (boards list, devs, stages, goals, custom nodes, descriptions, animated edges, and live agent pulses).",
                {"agent_id": AGENT_ID,
                 "board": {"type": "string", "maxLength": 64, "description": "Optional graph/board id (default 'main')."}}, (), _flow_board_get, read_only=True),
    _owner_tool("flow_board_update",
                "WRITE (Owner only): full control over the owner's Progress Flow graphs (/review/flow) — create/delete graphs, set descriptions on any node, send/remove live pulses, create/update/delete custom nodes, connect/disconnect animated edges, or hide/unhide goal nodes.",
                 {"agent_id": AGENT_ID,
                  "board": {"type": "string", "maxLength": 64, "description": "Target graph/board id (default 'main')."},
                  "action": {"type": "string", "enum": ["create_board", "archive_board", "unarchive_board", "share_board", "unshare_board", "delete_board", "list_boards", "set_note", "attach_doc", "detach_doc", "add_folder", "remove_folder", "move_node", "set_positions", "reset_layout", "pulse", "remove_pulse", "create_node", "node", "update_node", "delete_node", "remove_node", "connect", "disconnect", "hide_node", "unhide_node", "clear_nodes", "clear_pulses"], "description": "Board operation to perform."},
                  "folder": {"type": "string", "maxLength": 140, "description": "Repo folder path for add_folder / remove_folder (e.g. opencw/Services)."},
                  "doc_id": {"type": "string", "maxLength": 64, "description": "Docs Vault document id for attach_doc / detach_doc."},
                  "docs": {"type": "array", "maxItems": 16, "items": {"type": "string", "maxLength": 64}, "description": "Docs Vault doc ids attached to this node."},
                  "folders": {"type": "array", "maxItems": 8, "items": {"type": "string", "maxLength": 140}, "description": "Repo folder paths for this node (spawns DIR satellite nodes on click)."},
                  "positions": {"type": "object", "description": "Map of node_id -> {x, y} for set_positions."},
                  "x": {"type": "number", "description": "Optional X coordinate for move_node."},
                  "y": {"type": "number", "description": "Optional Y coordinate for move_node."},
                  "name": {"type": "string", "maxLength": 80, "description": "Graph name for create_board."},
                  "include_goals": {"type": "boolean", "description": "For create_board: whether to include live Goals & PRs (default false for blank graph)."},
                  "agent": {"type": "string", "maxLength": 64, "description": "Agent name for pulse/remove_pulse."},
                  "dev": {"type": "string", "maxLength": 64, "description": "Dev handle this work belongs to (e.g. example-user, alice)."},
                  "goal_id": {"type": "string", "maxLength": 64, "description": "Goal id this pulse or flow edge originates from."},
                  "target_id": {"type": "string", "maxLength": 64, "description": "Optional target node/goal id to animate an active flow line toward."},
                  "from": {"type": "string", "maxLength": 64, "description": "Source node/goal id for connect/disconnect."},
                  "to": {"type": "string", "maxLength": 64, "description": "Target node/goal id for connect/disconnect."},
                  "kind": {"type": "string", "enum": ["active", "done", "waiting"], "description": "Animated edge style for connect."},
                  "label": {"type": "string", "maxLength": 80, "description": "Optional edge label."},
                  "id": {"type": "string", "maxLength": 64, "description": "Node/graph id (optional on create_node/create_board — auto-generated if omitted)."},
                  "title": {"type": "string", "maxLength": 160, "description": "Custom node title."},
                  "stage": {"type": "integer", "minimum": 0, "maximum": 8, "description": "Column stage (0 = Stage 1)."},
                  "progress": {"type": "integer", "minimum": 0, "maximum": 100, "description": "Completion percentage (0-100)."},
                  "status": {"type": "string", "enum": ["working", "done", "blocked", "waiting", "idle"], "description": "Current status."},
                  "priority": {"type": "string", "maxLength": 16, "description": "Optional priority tag (e.g. p0, p1, p2)."},
                  "note": {"type": "string", "maxLength": 1000, "description": "Description / notes shown in inspector."},
                  "depends_on": {"type": "array", "maxItems": 12, "items": {"type": "string", "maxLength": 64}, "description": "Prerequisite goal/node ids."}},
                 ("action",), _flow_board_update),
    _owner_tool("flow_node_create",
                 "WRITE: create a new custom workstream node on a Progress Flow graph (/review/flow). Auto-generates an id if omitted.",
                 {"agent_id": AGENT_ID,
                  "board": {"type": "string", "maxLength": 64, "description": "Target graph id (default 'main')."},
                  "title": {"type": "string", "maxLength": 160, "description": "Node title."},
                  "id": {"type": "string", "maxLength": 64, "description": "Optional custom node id (auto-generated if omitted)."},
                  "dev": {"type": "string", "maxLength": 64, "description": "Dev handle (e.g. example-user, alice)."},
                  "stage": {"type": "integer", "minimum": 0, "maximum": 8, "description": "Column stage (0 = Stage 1)."},
                  "progress": {"type": "integer", "minimum": 0, "maximum": 100, "description": "Completion percentage (0-100)."},
                  "status": {"type": "string", "enum": ["working", "done", "blocked", "waiting", "idle"], "description": "Node status."},
                  "priority": {"type": "string", "maxLength": 16, "description": "Optional priority tag (p0, p1, p2)."},
                  "note": {"type": "string", "maxLength": 2000, "description": "Optional description / notes shown in inspector."},
                  "folders": {"type": "array", "maxItems": 8, "items": {"type": "string", "maxLength": 140}, "description": "Optional repo folder paths for spawned DIR nodes."},
                  "docs": {"type": "array", "maxItems": 16, "items": {"type": "string", "maxLength": 64}, "description": "Optional Docs Vault doc ids to attach."},
                  "depends_on": {"type": "array", "maxItems": 12, "items": {"type": "string", "maxLength": 64}, "description": "Prerequisite node/goal ids."}},
                 ("title",), _flow_node_create),
    _owner_tool("flow_node_update",
                 "WRITE: partially update an existing custom node on a Progress Flow graph (/review/flow) — pass only the fields to change.",
                 {"agent_id": AGENT_ID,
                  "board": {"type": "string", "maxLength": 64, "description": "Target graph id (default 'main')."},
                  "id": {"type": "string", "maxLength": 64, "description": "Existing custom node id."},
                  "title": {"type": "string", "maxLength": 160, "description": "Updated title."},
                  "dev": {"type": "string", "maxLength": 64, "description": "Updated dev handle."},
                  "stage": {"type": "integer", "minimum": 0, "maximum": 8, "description": "Updated column stage (0 = Stage 1)."},
                  "progress": {"type": "integer", "minimum": 0, "maximum": 100, "description": "Updated completion percentage (0-100)."},
                  "status": {"type": "string", "enum": ["working", "done", "blocked", "waiting", "idle"], "description": "Updated status."},
                  "priority": {"type": "string", "maxLength": 16, "description": "Updated priority tag."},
                  "note": {"type": "string", "maxLength": 2000, "description": "Updated description / notes."},
                  "folders": {"type": "array", "maxItems": 8, "items": {"type": "string", "maxLength": 140}, "description": "Updated repo folder paths."},
                  "docs": {"type": "array", "maxItems": 16, "items": {"type": "string", "maxLength": 64}, "description": "Updated Docs Vault doc ids."},
                  "depends_on": {"type": "array", "maxItems": 12, "items": {"type": "string", "maxLength": 64}, "description": "Updated prerequisite ids."}},
                 ("id",), _flow_node_update),
    _owner_tool("flow_node_delete",
                 "WRITE: delete a custom node (and clean up its edges) from a Progress Flow graph, or hide/unhide an auto-imported Goal node.",
                 {"agent_id": AGENT_ID,
                  "board": {"type": "string", "maxLength": 64, "description": "Target graph id (default 'main')."},
                  "id": {"type": "string", "maxLength": 64, "description": "Custom node id (or goal id when using hide_goal/unhide_goal)."},
                  "hide_goal": {"type": "boolean", "description": "If true, hide an auto-imported Goal node from the Flow board without deleting the Goal."},
                  "unhide_goal": {"type": "boolean", "description": "If true, restore a previously hidden Goal node to the Flow board."}},
                 ("id",), _flow_node_delete),
    _owner_tool("flow_edge_manage",
                 "WRITE: connect or disconnect animated flowing edges between any two nodes/goals on a Progress Flow graph (/review/flow).",
                 {"agent_id": AGENT_ID,
                  "board": {"type": "string", "maxLength": 64, "description": "Target graph id (default 'main')."},
                  "action": {"type": "string", "enum": ["connect", "disconnect"], "description": "connect or disconnect."},
                  "from": {"type": "string", "maxLength": 64, "description": "Source node or goal id."},
                  "to": {"type": "string", "maxLength": 64, "description": "Destination node or goal id."},
                  "kind": {"type": "string", "enum": ["active", "done", "waiting"], "description": "Animated line style (active=blue pulse, done=green flow, waiting=amber dashed)."},
                  "label": {"type": "string", "maxLength": 80, "description": "Optional edge label."}},
                 ("action", "from", "to"), _flow_edge_manage),
]
