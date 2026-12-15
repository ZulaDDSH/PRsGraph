"""MCP tools for reading, verifying, and updating the Example Repo Runtime Audit & Fallout 4 Parity Matrix."""
import mcp_core as core
import runtime_status

AGENT_ID = {"type": "string", "maxLength": 64, "description": "Optional caller/agent identity name recorded in the edit changelog."}


def _actor(args):
    return str(args.get("agent_id") or core.CALLER.get() or "mcp-agent").strip()[:64]


def _get(args):
    data = runtime_status.get_state()
    summary = runtime_status.summary_stats(data)
    sub_id = str(args.get("subsystem_id") or "").strip()
    if sub_id:
        page = next((p for p in data.get("pages", []) if p.get("id") == sub_id), None)
        if not page:
            raise core.ToolError(f"subsystem '{sub_id}' not found")
        live_work = runtime_status.live_active_work(data)
        return {
            "meta": data.get("meta"),
            "subsystem": page,
            "active_work": live_work.get(sub_id, []),
            "pinned_work": (data.get("active_work") or {}).get(sub_id, []),
            "graphs": runtime_status.available_graphs(data),
        }

    dom_id = str(args.get("domain_id") or "").strip()
    gap = str(args.get("gap_filter") or "").strip().lower()
    search = str(args.get("search") or "").strip().lower()
    if dom_id or gap or search:
        domains = data.get("parity_domains") or []
        rows = [dict(r, domain_id=d["id"], domain=d["name"]) for d in domains for r in (d.get("rows") or [])]
        if dom_id:
            rows = [r for r in rows if r["domain_id"] == dom_id]
        if gap == "radonly":
            rows = [r for r in rows if r.get("radicle") in ("Partial", "Missing")]
        elif gap == "engonly":
            rows = [r for r in rows if r.get("engine") in ("Partial", "Missing")]
        elif gap == "p0gaps":
            rows = [r for r in rows if r.get("prio") == "P0" and r.get("engine") != "Working Live"]
        elif gap == "radready":
            rows = [r for r in rows if r.get("radicle") == "Full" and r.get("engine") == "Missing"]
        elif gap == "bothmissing":
            rows = [r for r in rows if r.get("radicle") == "Missing" and r.get("engine") == "Missing"]
        if search:
            rows = [r for r in rows if search in f"{r.get('feature','')} {r.get('domain','')} {r.get('evidence','')}".lower()]
        return {
            "summary": summary,
            "count": len(rows),
            "parity_rows": rows[:120],
            "domains": [{"id": d["id"], "name": d["name"], "count": len(d.get("rows") or [])} for d in domains],
        }

    live_work = runtime_status.live_active_work(data)
    subs = [
        {
            "id": p["id"],
            "group": p.get("group"),
            "title": p.get("title"),
            "status": p.get("status"),
            "statusLabel": p.get("statusLabel"),
            "paths": p.get("paths") or [],
            "symbols_count": len(p.get("symbols") or []),
            "code_refs_count": len(p.get("code_refs") or []),
            "active_work": live_work.get(p["id"], []),
        }
        for p in data.get("pages", [])
        if p.get("id") not in ("overview", "parity")
    ]
    return {
        "meta": data.get("meta"),
        "summary": summary,
        "graphs": runtime_status.available_graphs(data),
        "subsystems": subs,
        "parity_domains": [{"id": d["id"], "name": d["name"], "count": len(d.get("rows") or [])} for d in data.get("parity_domains", [])],
        "recent_edits": (data.get("changelog") or [])[:10],
    }


def _verify(args):
    if args.get("sync"):
        max_prs = int(args.get("max_prs") or 150)
        auto_promote = bool(args.get("auto_promote", False))
        return runtime_status.sync_and_verify(max_prs=max(10, min(max_prs, 400)), auto_promote=auto_promote, actor=_actor(args))
    sub_id = str(args.get("subsystem_id") or "").strip()
    par_id = str(args.get("parity_id") or "").strip()
    symbols = args.get("symbols") if isinstance(args.get("symbols"), list) else None
    paths = args.get("paths") if isinstance(args.get("paths"), list) else None
    if not (sub_id or par_id or symbols or paths):
        raise core.ToolError("provide subsystem_id, parity_id, symbols, paths, or sync=true to verify")
    try:
        return runtime_status.verify_code_proof(subsystem_id=sub_id, parity_id=par_id, symbols=symbols, paths=paths)
    except ValueError as exc:
        raise core.ToolError(str(exc)) from exc


def _update(args):
    try:
        updated = runtime_status.apply_action(args, actor=_actor(args), is_owner=bool(core.OWNER.get()))
    except PermissionError as exc:
        raise core.ToolError(str(exc)) from exc
    except (ValueError, TypeError) as exc:
        raise core.ToolError(str(exc)) from exc
    return {
        "ok": True,
        "meta": updated.get("meta"),
        "summary": runtime_status.summary_stats(updated),
        "recent_edits": (updated.get("changelog") or [])[:5],
    }


def _member_tool(name, desc, props, required, fn, read_only=False, audience="member"):
    return core.tool(name, desc, props, required, fn, write=not read_only, open_world=False, audience=audience)


TOOLS = [
    _member_tool(
        "runtime_status_get",
        "Read the live Example Repo Runtime Audit (23 subsystems) & Fallout 4 Parity Matrix (98 features) at /review/runtime. Filter by subsystem_id, domain_id, gap_filter, or search.",
        {
            "agent_id": AGENT_ID,
            "subsystem_id": {"type": "string", "maxLength": 64, "description": "Optional subsystem id (e.g. boot, save, papyrus, worldspace, combat) to inspect in full."},
            "domain_id": {"type": "string", "maxLength": 64, "description": "Optional parity domain id to list its features."},
            "gap_filter": {"type": "string", "enum": ["all", "radonly", "engonly", "p0gaps", "radready", "bothmissing"], "description": "Optional parity gap filter."},
            "search": {"type": "string", "maxLength": 120, "description": "Optional keyword search across parity features and evidence."},
        },
        (),
        _get,
        read_only=True,
    ),
    _member_tool(
        "runtime_status_verify",
        "WRITE (when sync=true): verify claimed symbols, directory paths, and explicit code_refs on a runtime subsystem or parity feature directly against the live indexed CodeGraphs, or set sync=true to pull recent merged PRs and verify all parity rows in real time.",
        {
            "agent_id": AGENT_ID,
            "sync": {"type": "boolean", "description": "When true, syncs recent merged PRs from GitHub and verifies all parity rows against live CodeGraphs."},
            "max_prs": {"type": "integer", "minimum": 10, "maximum": 400, "description": "Max recent merged PRs to scan when sync=true (default 150)."},
            "auto_promote": {"type": "boolean", "description": "When sync=true, optionally promote Missing rows with merged PRs to Partial (default false; never auto-promotes to Working Live)."},
            "subsystem_id": {"type": "string", "maxLength": 64, "description": "Subsystem id to verify against live CodeGraphs."},
            "parity_id": {"type": "string", "maxLength": 64, "description": "Parity feature row id to verify against live CodeGraphs."},
            "symbols": {"type": "array", "maxItems": 30, "items": {"type": "string", "maxLength": 120}, "description": "Optional ad-hoc symbol names to verify."},
            "paths": {"type": "array", "maxItems": 20, "items": {"type": "string", "maxLength": 240}, "description": "Optional ad-hoc repo paths to verify."},
        },
        (),
        _verify,
        read_only=False,
    ),
    _member_tool(
        "runtime_status_update",
        "WRITE (owner only): update the live Example Repo Runtime Audit & FO4 Parity Matrix (/review/runtime) — edit audit meta, create/update subsystems, set active_work, create/update parity feature rows, or attach/remove exact file:line code_refs proof.",
        {
            "agent_id": AGENT_ID,
            "action": {
                "type": "string",
                "enum": [
                    "update_meta", "upsert_subsystem", "delete_subsystem",
                    "set_active_work", "upsert_parity_row", "delete_parity_row",
                    "add_parity_domain", "rename_parity_domain", "delete_parity_domain",
                    "manage_group", "add_code_ref", "remove_code_ref",
                ],
                "description": "Operation to perform on /review/runtime.",
            },
            "id": {"type": "string", "maxLength": 64, "description": "Subsystem or domain id."},
            "group": {"type": "string", "maxLength": 80},
            "title": {"type": "string", "maxLength": 160},
            "shortTitle": {"type": "string", "maxLength": 80},
            "status": {"type": "string", "enum": ["live", "partial", "stub", "info"]},
            "statusLabel": {"type": "string", "maxLength": 60},
            "fileCount": {"type": "string", "maxLength": 160},
            "summary": {"type": "string", "maxLength": 1200},
            "paths": {"type": "array", "maxItems": 30, "items": {"type": "string", "maxLength": 220}},
            "symbols": {"type": "array", "maxItems": 60, "items": {"type": "string", "maxLength": 120}},
            "live": {"type": "array", "maxItems": 40, "items": {"type": "string", "maxLength": 1200}},
            "partial": {"type": "array", "maxItems": 40, "items": {"type": "string", "maxLength": 1200}},
            "gaps": {"type": "array", "maxItems": 40, "items": {"type": "string", "maxLength": 1200}},
            "steps": {"type": "array", "maxItems": 30, "description": "Progress steps shown as bars on the page; an empty list hides them.", "items": {"type": "object", "properties": {"name": {"type": "string", "maxLength": 120}, "status": {"type": "string", "enum": ["live", "partial", "stub"]}, "pct": {"type": "integer", "minimum": 0, "maximum": 100}, "done": {"type": "string", "maxLength": 600}, "left": {"type": "string", "maxLength": 600}, "who": {"type": "string", "maxLength": 40, "description": "Who is working on the step now; empty when idle."}, "prs": {"type": "array", "maxItems": 8, "items": {"type": "string", "maxLength": 160}, "description": "PR links (full URLs) backing the step."}}}},
            "items": {"type": "array", "maxItems": 12, "items": {"type": "object", "properties": {"who": {"type": "string", "maxLength": 40}, "cls": {"type": "string", "maxLength": 20}, "what": {"type": "string", "maxLength": 400}}}},
            "domain_id": {"type": "string", "maxLength": 64},
            "row_id": {"type": "string", "maxLength": 64},
            "feature": {"type": "string", "maxLength": 160},
            "prio": {"type": "string", "enum": ["P0", "P1", "P2"]},
            "radicle": {"type": "string", "enum": ["Full", "Partial", "Missing", "N/A"]},
            "engine": {"type": "string", "enum": ["Working Live", "Partial", "Missing"]},
            "evidence": {"type": "string", "maxLength": 1500},
            "name": {"type": "string", "maxLength": 120},
            "new_name": {"type": "string", "maxLength": 80},
            "op": {"type": "string", "enum": ["add", "rename", "delete"]},
            "labels": {"type": "object", "properties": {"live": {"type": "string", "maxLength": 80}, "partial": {"type": "string", "maxLength": 80}, "gaps": {"type": "string", "maxLength": 80}, "proof": {"type": "string", "maxLength": 80}}},
            "target_type": {"type": "string", "enum": ["subsystem", "parity"]},
            "target_id": {"type": "string", "maxLength": 64},
            "index": {"type": "integer", "minimum": 0, "maximum": 100},
            "ref": {"type": "object", "properties": {"repo": {"type": "string", "maxLength": 120}, "path": {"type": "string", "maxLength": 260}, "line": {"type": "integer", "minimum": 1}, "symbol": {"type": "string", "maxLength": 140}, "claim": {"type": "string", "maxLength": 240}, "note": {"type": "string", "maxLength": 300}}},
            "code_refs": {"type": "array", "maxItems": 40, "items": {"type": "object", "properties": {"repo": {"type": "string", "maxLength": 120}, "path": {"type": "string", "maxLength": 260}, "line": {"type": "integer", "minimum": 1}, "symbol": {"type": "string", "maxLength": 140}, "claim": {"type": "string", "maxLength": 240}, "note": {"type": "string", "maxLength": 300}}}},
            "engine_repo": {"type": "string", "maxLength": 160},
            "engine_ref": {"type": "string", "maxLength": 160},
            "engine_pr": {"type": "string", "maxLength": 160},
            "radicle_repo": {"type": "string", "maxLength": 160},
            "radicle_ref": {"type": "string", "maxLength": 160},
            "radicle_pr": {"type": "string", "maxLength": 160},
            "radicle_abi": {"type": "string", "maxLength": 160},
        },
        ("action",),
        _update,
        audience="owner",
    ),
]
