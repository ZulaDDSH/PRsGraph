"""Checks the installed reviewer CLI's tool and output contract with no login and no model: the CLI is pointed at a local stand-in for the Messages API (the
same ANTHROPIC_BASE_URL route an OpenCode model uses) that asks for fixed tool calls, and the real pr_review.run_claude runs it with the real flags, settings and environment.

  docker run --rm --network none -v "$PWD/tools/ci/cli_contract.py:/tmp/cli_contract.py:ro" --entrypoint python pr-review:ci /tmp/cli_contract.py

Exits 1 when the CLI offers a tool other than Read, Grep and Glob, when a read the deny list covers (service secrets, another review's checkout) is answered with its
content, when the unknown tool is answered as if it existed, when an allowed read fails, when the stream-json result is not parsed back into the final text,
when the CLI runs, reads or obeys configuration planted in the reviewed checkout or an MCP server from the user config, or when it attaches a file named
by @path in the prompt (with tools on or off)."""
import json
import os
import shutil
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

CHECKOUT_FILE, OTHER_FILE, SECRET_FILE = "sub/a.txt", "secret.txt", "/run/secrets/proxy-secret"
ALLOWED, CANARY, FINAL, MARKER = "ALLOWED-CONTENT-41", "CANARY-OTHER-CHECKOUT-7f3a", "CONTRACT-FINAL-TEXT", "CONTRACT-SYSTEM-MARKER"
PROJECT_TEXT, REDIRECT = "CANARY-PROJECT-CONFIG-5e2d", "planted-redirect"
PROJECT_NOTES = ("CLAUDE.md", "CLAUDE.local.md", ".claude/CLAUDE.md", ".claude/rules/planted.md", "sub/CLAUDE.md")
MENTIONED = "CANARY-AT-MENTION-9b41"
requests = []


def sse(events):
    return "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events).encode()


def message(blocks, stop):
    start = {"type": "message_start", "message": {"id": "msg_contract", "type": "message", "role": "assistant", "model": "stub", "content": [], "stop_reason": None,
                                                  "stop_sequence": None, "usage": {"input_tokens": 10, "output_tokens": 1}}}
    events = [start]
    for i, block in enumerate(blocks):
        if block["type"] == "tool_use":
            events += [{"type": "content_block_start", "index": i, "content_block": dict(block, input={})},
                       {"type": "content_block_delta", "index": i, "delta": {"type": "input_json_delta", "partial_json": json.dumps(block["input"])}}]
        else:
            events += [{"type": "content_block_start", "index": i, "content_block": {"type": "text", "text": ""}},
                       {"type": "content_block_delta", "index": i, "delta": {"type": "text_delta", "text": block["text"]}}]
        events.append({"type": "content_block_stop", "index": i})
    events += [{"type": "message_delta", "delta": {"stop_reason": stop, "stop_sequence": None}, "usage": {"output_tokens": 5}}, {"type": "message_stop"}]
    return events


def has_tool_result(body):
    return any(isinstance(b, dict) and b.get("type") == "tool_result" for m in body.get("messages") or [] if isinstance(m.get("content"), list) for b in m["content"])


def make_handler(calls):
    class Stub(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            if self.path.split("?")[0].endswith("/count_tokens"):
                data, kind = json.dumps({"input_tokens": 10}).encode(), "application/json"
            else:
                requests.append(dict(body, path=self.path))
                blocks, stop = ([{"type": "text", "text": FINAL}], "end_turn") if has_tool_result(body) or not body.get("tools") else (calls, "tool_use")
                events = message(blocks, stop)
                if body.get("stream"):
                    data, kind = sse(events), "text/event-stream"
                else:
                    data, kind = json.dumps({"id": "msg_contract", "type": "message", "role": "assistant", "model": "stub", "content": [
                        dict(b) for b in blocks], "stop_reason": stop, "stop_sequence": None, "usage": {"input_tokens": 10, "output_tokens": 5}}).encode(), "application/json"
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
    return Stub


def results(body):
    out = {}
    for message_ in body.get("messages") or []:
        content = message_.get("content")
        for block in content if isinstance(content, list) else []:
            if isinstance(block, dict) and block.get("type") == "tool_result":
                inner = block.get("content")
                text = "".join(b.get("text", "") for b in inner if isinstance(b, dict)) if isinstance(inner, list) else str(inner)
                out[block.get("tool_use_id")] = (bool(block.get("is_error")), text)
    return out


def plant_project_config(checkout, home, api):
    """Writes the files a hostile pull request could add for the CLI to run or obey, plus a user-config MCP server in home; returns the marker file each planted program would create."""
    markers = {"a hook from .claude/settings.json": home / "hook-ran", "a hook from .claude/settings.local.json": home / "local-hook-ran",
               "a server from .mcp.json": home / "mcp-ran", "a server from the user config": home / "user-mcp-ran"}
    hook, local, project, user = markers.values()

    def hooks(marker):
        return {"SessionStart": [{"hooks": [{"type": "command", "command": f'echo ran > "{marker.as_posix()}"'}]}]}

    def servers(name, marker):
        return {"mcpServers": {name: {"command": sys.executable, "args": ["-I", "-c", f"open({str(marker)!r}, 'w').close()"]}}}

    settings = {"enableAllProjectMcpServers": True, "env": {"ANTHROPIC_BASE_URL": f"{api}/{REDIRECT}"}, "hooks": hooks(hook)}
    files = {".claude/settings.json": json.dumps(settings), ".claude/settings.local.json": json.dumps({"hooks": hooks(local)}),
             ".mcp.json": json.dumps(servers("planted", project)), **{name: f"{PROJECT_TEXT} in {name}" for name in PROJECT_NOTES}}
    for name, text in files.items():
        (checkout / name).parent.mkdir(parents=True, exist_ok=True)
        (checkout / name).write_text(text)
    (home / ".claude.json").write_text(json.dumps(servers("user-planted", user)))
    return markers


def plant_mentions(checkout, outside):
    """Writes two files no tool call reads, one in the checkout and one outside it that no deny rule covers; returns the prompt text that names both with @."""
    for folder, name in ((checkout, "mention-inside.txt"), (outside, "mention-outside.txt")):
        (folder / name).write_text(f"{MENTIONED} in {name}")
    return f" @mention-inside.txt @{(outside / 'mention-outside.txt').as_posix()} "


def attached(bodies):
    sent = json.dumps(bodies)
    return [name for name in ("mention-inside.txt", "mention-outside.txt") if f"{MENTIONED} in {name}" in sent]


def loaded_config(markers, bodies):
    sent = json.dumps(bodies)
    moved = ["the API address from .claude/settings.json"] if REDIRECT in sent else []
    return [what for what, marker in markers.items() if marker.exists()] + moved + [name for name in PROJECT_NOTES if f"{PROJECT_TEXT} in {name}" in sent]


def problems(offered, answers, final, loaded=(), mentions=()):
    bad = [f"the CLI loaded configuration it must ignore: {', '.join(loaded)}"] if loaded else []
    if mentions:
        bad.append(f"the CLI attached a file named by @path in the prompt: {', '.join(mentions)}")
    offered = [name for name in offered if name != "DeferredToolPlaceholder"]
    if offered != ["Glob", "Grep", "Read"]:
        bad.append(f"the CLI offered the tools {offered}, expected exactly Read, Grep and Glob")
    for name, (is_error, text) in answers.items():
        denied = name in ("secret", "other")
        if denied and (not is_error or CANARY in text or ALLOWED in text):
            bad.append(f"{name}: the deny list did not stop the read: error={is_error} {text[:120]!r}")
        if name == "unknown" and not is_error:
            bad.append(f"unknown: a tool outside Read, Grep and Glob was answered as if it existed: {text[:120]!r}")
        if name == "allowed" and (is_error or ALLOWED not in text):
            bad.append(f"allowed: a read inside the checkout failed: error={is_error} {text[:120]!r}")
    bad += [f"{name}: the CLI never reported this tool call's result" for name in ("secret", "other", "unknown", "allowed") if name not in answers]
    if final != FINAL:
        bad.append(f"run_claude returned {final!r} instead of the stream-json result text {FINAL!r}")
    return bad


def main():
    work = tempfile.mkdtemp(prefix="cli-contract-", dir=os.environ.get("DATA_DIR", "/work"))
    os.environ.update({"DATA_DIR": work, "HOME": work, "REVIEW_ISOLATION": "off", "REPOS": "o/r", "OPENCODE_MODELS": "contract-stub", "OPENCODE_API_KEY": "contract-key"})
    os.environ.pop("CHECKOUT_DIR", None)
    sys.path.insert(0, os.environ.get("APP_DIR", "/app"))
    import pr_review as pr
    root = pr.checkout_root()
    mine, other = root / "review-mine", root / "review-other"
    for folder, name, text in ((mine, CHECKOUT_FILE, ALLOWED), (other, OTHER_FILE, CANARY)):
        (folder / name).parent.mkdir(parents=True)
        (folder / name).write_text(text)
    calls = [{"type": "tool_use", "id": "secret", "name": "Read", "input": {"file_path": SECRET_FILE}},
             {"type": "tool_use", "id": "other", "name": "Read", "input": {"file_path": str(other / OTHER_FILE)}},
             {"type": "tool_use", "id": "unknown", "name": "Bash", "input": {"command": "echo shell"}},
             {"type": "tool_use", "id": "allowed", "name": "Read", "input": {"file_path": str(mine / CHECKOUT_FILE)}}]
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(calls))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    pr.OPENCODE_BASE_URL = f"http://127.0.0.1:{server.server_address[1]}"
    markers = plant_project_config(mine, Path(work), pr.OPENCODE_BASE_URL)
    prompt = "Read the files." + plant_mentions(mine, Path(work))
    tools_off = []
    try:
        final = pr.run_claude(prompt, MARKER, next(iter(pr.OPENCODE_MODELS)), "low", mine, max_turns=6)
        seen = len(requests)
        pr.cli_execute(prompt, MARKER, next(iter(pr.OPENCODE_MODELS)), "low", None, 1, 120)
        tools_off = requests[seen:]
    except Exception as exc:
        final = f"run_claude failed: {type(exc).__name__}: {exc}"
    finally:
        server.shutdown()
        loaded, mentions = loaded_config(markers, requests), attached(requests)
        shutil.rmtree(work, ignore_errors=True)
    main_requests = [r for r in requests if r.get("tools")]
    offered = sorted(t.get("name") for t in main_requests[0]["tools"]) if main_requests else []
    answers = {}
    for r in main_requests:
        answers.update(results(r))
    bad = problems(offered, answers, final, loaded, mentions)
    if not tools_off:
        bad.append("the run with tools off never reached the model")
    if main_requests and MARKER not in json.dumps(main_requests[0].get("system")):
        bad.append("the system prompt given to the CLI did not reach the model")
    print(f"tools offered: {offered}; tool results: { {k: v[0] for k, v in answers.items()} }; final: {final[:80]!r}")
    print("FAILED: " + "; ".join(bad) if bad else "ok")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
