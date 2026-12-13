"""MCP tools for the mounted Reverse-Engineering (RE) Library (/re-docs):
full-text search, function/class/record/RVA catalog, and safe document reader."""
import mcp_core as core
from mcp_core import ToolError
import re_library


def tool_re_stats(_args):
    return re_library.stats()


def tool_re_search(args):
    q = str(args.get("query") or "").strip()
    if not q:
        raise ToolError("query is required")
    return re_library.search(
        q,
        category=str(args.get("category") or "").strip(),
        kind=str(args.get("kind") or "").strip(),
        limit=int(args.get("limit") or 20),
    )


def tool_re_symbols(args):
    return re_library.list_symbols(
        kind=str(args.get("kind") or "").strip(),
        category=str(args.get("category") or "").strip(),
        query=str(args.get("query") or "").strip(),
        limit=int(args.get("limit") or 60),
        offset=int(args.get("offset") or 0),
    )


def tool_re_read_doc(args):
    rel_path = str(args.get("path") or "").strip()
    if not rel_path:
        raise ToolError("path is required")
    try:
        return re_library.read_doc(
            rel_path,
            max_chars=int(args.get("max_chars") or 16000),
            offset=int(args.get("offset") or 0),
        )
    except (ValueError, FileNotFoundError) as exc:
        raise ToolError(str(exc)) from None


TOOLS = [
    core.tool(
        "re_stats",
        "Overview of the indexed Reverse-Engineering (RE) Library (/re-docs): total indexed docs, extracted functions/classes/records/RVAs, categories, and background indexing progress. Read-only.",
        {},
        (),
        tool_re_stats,
        open_world=False,
        audience="owner",
    ),
    core.tool(
        "re_search",
        "Full-text FTS5 search and symbol lookup across the entire 2.4 GB Reverse-Engineering (RE) Library (/re-docs): Ghidra decompiles, RVAs, struct layouts, record formats, Creation Kit, Papyrus, Previs, Landscape, and Navmesh notes. Read-only.",
        {
            "query": {"type": "string", "maxLength": 200, "description": "Search terms, function name (e.g. FUN_1418802d0), class (TESObjectCELL), record tag (LAND, NAVM), or topic."},
            "category": {"type": "string", "maxLength": 120, "description": "Optional top-level folder filter (e.g. '06 - Runtime and Engine', '02 - Landscape and Terrain')."},
            "kind": {"type": "string", "enum": ["all", "doc", "function", "class", "record", "address"], "description": "Optional filter: all (default), doc, function, class, record, or address."},
            "limit": {"type": "integer", "minimum": 1, "maximum": 100, "description": "Max results per section (default 20)."},
        },
        ("query",),
        tool_re_search,
        open_world=False,
        audience="owner",
    ),
    core.tool(
        "re_symbols",
        "Browse or filter the Reverse-Engineering (RE) Library catalog of extracted functions (FUN_*, C++ methods), classes/structs (TES*, BS*, Ni*, RE::*), Bethesda record tags (LAND, NAVM, CELL, etc.), and RVAs (0x14...). Read-only.",
        {
            "kind": {"type": "string", "enum": ["all", "function", "class", "record", "address"], "description": "Symbol kind filter (default all)."},
            "category": {"type": "string", "maxLength": 120, "description": "Optional category/folder filter."},
            "query": {"type": "string", "maxLength": 120, "description": "Optional substring filter on symbol name, address, or context."},
            "limit": {"type": "integer", "minimum": 1, "maximum": 200, "description": "Max rows (default 60)."},
            "offset": {"type": "integer", "minimum": 0, "description": "Pagination offset (default 0)."},
        },
        (),
        tool_re_symbols,
        open_world=False,
        audience="owner",
    ),
    core.tool(
        "re_read_doc",
        "Read a Reverse-Engineering (RE) Library document by its relative path (from re_search or re_symbols) along with its extracted functions, classes, records, and RVAs. Read-only.",
        {
            "path": {"type": "string", "maxLength": 300, "description": "Relative path inside /re-docs (e.g. '02 - Landscape and Terrain/2026-09-26 - 41-LAND-LAYOUT.md')."},
            "offset": {"type": "integer", "minimum": 0, "description": "Character offset for reading long documents (default 0)."},
            "max_chars": {"type": "integer", "minimum": 500, "maximum": 100000, "description": "Max characters to return (default 16000)."},
        },
        ("path",),
        tool_re_read_doc,
        open_world=False,
        audience="owner",
    ),
]
