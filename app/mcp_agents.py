"""Per-model MCP credentials: an owner issues a token to one model or agent, which signs in to /review/mcp without anyone's GitHub account."""
import hashlib
import hmac
import json
import secrets
import time

import mcp_core as core
from mcp_core import ToolError

PREFIX = "prr_"
ROLES = ("read", "owner")
NAME_RE = r"^[a-z0-9][a-z0-9-]{1,38}$"
MAX_AGENTS = 50
DAYS, MAX_DAYS = 90, 365
FILE = "mcp-agents.json"


def path():
    return core.host().DATA / FILE


def load():
    try:
        data = json.loads(path().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except ValueError:
        raise ToolError("the agent token file is damaged; fix or remove DATA/" + FILE) from None
    agents = data.get("agents") if isinstance(data, dict) else None
    if not isinstance(agents, dict):
        raise ToolError("the agent token file is damaged; fix or remove DATA/" + FILE)
    return agents


def save(agents):
    core.host().write_json(path(), {"agents": agents})


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def lookup(token):
    """(name, role) of the agent that owns the token, or None. A token is never stored: only its SHA-256, so a stolen file signs nobody in."""
    try:
        agents = load()
    except ToolError:
        return None
    wanted = digest(token)
    found = None
    for name, record in agents.items():
        if isinstance(record, dict) and hmac.compare_digest(str(record.get("hash")), wanted):
            expires = record.get("expires")
            if expires is None or (isinstance(expires, int) and time.time() < expires):
                found = (name, record.get("role") if record.get("role") in ROLES else "read")
    return found


def create(args):
    name, role = args["name"], args.get("role", "read")
    with core.file_lock(path()):
        agents = load()
        if name in agents:
            raise ToolError(f"an agent named {name} exists; revoke it first to issue a new token")
        if len(agents) >= MAX_AGENTS:
            raise ToolError(f"at most {MAX_AGENTS} agent tokens; revoke one first")
        token, created = PREFIX + secrets.token_urlsafe(32), int(time.time())
        expires = created + args.get("days", DAYS) * 86400
        agents[name] = {"hash": digest(token), "role": role, "created": created, "expires": expires, "by": str(core.CALLER.get() or "local")[:40]}
        save(agents)
    return {"name": name, "role": role, "token": token, "expires": expires, "note": "Shown once and not stored: put it in the model's MCP config as Authorization: Bearer <token>. Revoke it with the revoke action of /review/api/agent-tokens, or agent_token_revoke over stdio."}


def listing(args):
    return {"agents": [{"name": n, "role": r.get("role"), "created": r.get("created"), "expires": r.get("expires"), "by": r.get("by")} for n, r in sorted(load().items())]}


def revoke(args):
    with core.file_lock(path()):
        agents = load()
        if args["name"] not in agents:
            raise ToolError("no agent named " + args["name"])
        del agents[args["name"]]
        save(agents)
    return {"revoked": args["name"]}


NAME = {"type": "string", "pattern": NAME_RE, "minLength": 2, "maxLength": 39, "description": "Lower-case name of the model or agent, for example codex-laptop."}
TOOLS = [
    core.tool("agent_token_create", "WRITE: issue an MCP token to one model or agent so it signs in without anyone's GitHub account. role read gets the read-only tools, owner gets every tool. The token is shown once and expires after days.",
              {"name": NAME, "role": {"type": "string", "enum": list(ROLES)},
               "days": {"type": "integer", "minimum": 1, "maximum": MAX_DAYS, "description": f"Days until the token expires, {DAYS} when left out."}}, ("name",), create, write=True, open_world=False, audience="owner"),
    core.tool("agent_token_list", "WRITE (stdio only): list the issued agent tokens: name, role, when and by whom, and when each expires. Tokens themselves are never stored.", {}, (), listing, write=True, open_world=False, audience="owner"),
    core.tool("agent_token_revoke", "WRITE: revoke one agent token; the model it belonged to is signed out at once.", {"name": NAME}, ("name",), revoke, write=True, destructive=True, open_world=False, audience="owner"),
]


def post_route(body):
    """The dashboard's /review/api/agent-tokens: Handler.post requires a settings owner before it calls this."""
    action = body.get("action")
    tool = next((t for t in TOOLS if t["name"] == f"agent_token_{action}"), None)
    if tool is None:
        raise ValueError("action must be create, list or revoke")
    caller = core.CALLER.set(str(body.get("_user") or "").strip().lower())
    try:
        return 200, tool["fn"](core.check(tool["inputSchema"], {k: v for k, v in body.items() if k not in ("action", "_user")}))
    except ToolError as exc:
        return 400, {"error": str(exc)}
    finally:
        core.CALLER.reset(caller)


POST_ROUTES = {"/review/api/agent-tokens": post_route}
