"""OpenCode calls that have no tools go straight to the Anthropic-compatible Messages endpoint, with thinking disabled, instead of through the CLI.

pr_review.run_cli_model hands them to `complete`. pr_review sets PR to itself when it is loaded (it runs as __main__, so this module cannot import it).
"""
import json
import re
import socket
import threading
import time
import urllib.error
import urllib.request
import uuid

import errorlog
import progress

PR = None
MAX_TOKENS = 16000
USER_AGENT = "curl/8.5.0"
POLL = 0.2
GRACE = 1
MAX_REPLY_CHARS = 4_000_000
USAGE_KEYS = ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
GONE = {}  # {model id: why the provider will never serve it}


class ModelGone(RuntimeError):
    pass


def live(models):
    """`models` ({key: model id}) without the ones the provider has retired."""
    return {key: model_id for key, model_id in models.items() if model_id not in GONE}


def auto(models):
    """The `live` models the server may pick by itself. "contributor" ones are left out: OpenCode trains on what they are sent."""
    return {key: model_id for key, model_id in live(models).items() if "contributor" not in model_id}


def gone_reason(code, body):
    """The provider's message when its answer means the model is retired or not on this plan, else ""."""
    try:
        message = str(json.loads(body)["error"]["message"])
    except (ValueError, KeyError, TypeError):
        message = ""
    if code == 410:
        return message or "OpenCode has retired this model"
    return message if code == 400 and re.match(r"Model \S+ isn.t included in OpenCode", message) else ""


def note_cli_result(stdout, model_id, key):
    """Remember `model_id` as gone when the CLI's result says the provider refused it for good."""
    for line in reversed((stdout or "").strip().splitlines()):
        try:
            data = json.loads(line)
        except ValueError:
            continue
        if isinstance(data, dict) and data.get("is_error"):
            code = data.get("api_error_status")
            reason = gone_reason(code, json.dumps({"error": {"message": str(data.get("result") or "").removeprefix(f"API Error: {code} ")}}))
            if reason:
                GONE[model_id] = scrubbed(reason, key)
        return


def open_stream(req, timeout):
    return urllib.request.urlopen(req, timeout=timeout)


def stop(state):
    state["stop"].set()
    sock = getattr(getattr(getattr(state.get("resp"), "fp", None), "raw", None), "_sock", None)
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except (OSError, AttributeError):
        pass


def consume(raw, state):
    line = raw.decode("utf-8", "replace").strip()
    if not line.startswith("data:"):
        return
    try:
        event = json.loads(line[5:])
    except ValueError:
        return
    if not isinstance(event, dict):
        return
    kind = event.get("type")
    if kind == "content_block_delta":
        delta = event.get("delta") if isinstance(event.get("delta"), dict) else {}
        text = delta.get("text")
        if delta.get("type") == "text_delta" and isinstance(text, str) and text:
            state["size"] += len(text)
            if state["size"] > MAX_REPLY_CHARS:
                raise RuntimeError("OpenCode reply is too long")
            state["text"].append(text)
            if state["trace"] is not None:
                state["trace"].stream("output", text)
    elif kind in ("message_start", "message_delta"):
        holder = event.get("message") if kind == "message_start" and isinstance(event.get("message"), dict) else event
        usage = holder.get("usage") if isinstance(holder.get("usage"), dict) else {}
        for k in USAGE_KEYS:
            v = usage.get(k)
            if isinstance(v, int) and not isinstance(v, bool) and v >= 0:
                state["usage"][k] = max(state["usage"].get(k, 0), v)
        reason = (event.get("delta") or {}).get("stop_reason") if kind == "message_delta" and isinstance(event.get("delta"), dict) else None
        if reason:
            state["reason"] = reason
    elif kind == "message_stop":
        state["done"] = True
    elif kind == "error":
        info = event.get("error") if isinstance(event.get("error"), dict) else {}
        state["failure"] = f"{info.get('type') or 'error'}: {info.get('message') or ''}".strip()
        state["done"] = True


def read_stream(req, timeout, state):
    if state["stop"].is_set():
        return
    try:
        with open_stream(req, timeout) as resp:
            state["resp"] = resp
            while not state["stop"].is_set() and not state["done"]:
                raw = resp.readline(MAX_REPLY_CHARS)
                if not raw:
                    return
                consume(raw, state)
    except BaseException as exc:
        state["error"] = exc


def scrubbed(text, key, limit=300):
    return errorlog.scrub(text, errorlog.secret_values() + [key])[:limit].strip()


def http_failure(exc, key, model_id):
    try:
        body = exc.read(2000).decode("utf-8", "replace") if exc.fp else ""
    except Exception:
        body = ""
    why = "OpenCode rate limit reached" if exc.code == 429 else "OpenCode is overloaded or down" if exc.code >= 500 else "OpenCode refused the call"
    wait = (getattr(exc, "headers", None) or {}).get("Retry-After") if exc.code == 429 else None
    text = scrubbed(f"{why} (HTTP {exc.code}){f', retry after {wait} seconds' if wait else ''}: {' '.join(body.split())}", key, 400).rstrip(": ")
    reason = gone_reason(exc.code, body)
    if not reason:
        return RuntimeError(text)
    GONE[model_id] = scrubbed(reason, key)
    return ModelGone(text)


def timed_out(exc):
    return isinstance(exc, TimeoutError) or (isinstance(exc, urllib.error.URLError) and isinstance(exc.reason, TimeoutError))


def complete(prompt, system, model, timeout, max_tokens=MAX_TOKENS):
    key = PR.opencode_key()
    if not key:
        raise RuntimeError("OpenCode API key is not set on the server (secrets/opencode-api-key)")
    body = {"model": PR.OPENCODE_MODELS[model], "max_tokens": max_tokens, "stream": True, "thinking": {"type": "disabled"}, "system": system,
            "messages": [{"role": "user", "content": prompt}]}
    headers = {"Authorization": "Bearer " + key, "x-opencode-session": "ses_" + uuid.uuid4().hex, "anthropic-version": "2023-06-01",
               "content-type": "application/json", "accept": "text/event-stream", "User-Agent": USER_AGENT}
    req = urllib.request.Request(PR.OPENCODE_BASE_URL + "/anthropic/v1/messages", data=json.dumps(body).encode(), headers=headers, method="POST")
    trace = progress.current()
    state = {"stop": threading.Event(), "text": [], "usage": {}, "size": 0, "done": False, "failure": None, "reason": None, "error": None, "resp": None,
             "trace": trace}
    worker = threading.Thread(target=read_stream, args=(req, timeout, state), daemon=True)
    abort = lambda: stop(state)
    if trace is not None:
        with trace.lock:
            trace.calls.add(abort)
        if trace.cancelled:
            abort()
    worker.start()
    end = time.monotonic() + timeout
    try:
        while worker.is_alive() and time.monotonic() < end and not (trace is not None and trace.cancelled):
            worker.join(POLL)
    finally:
        finished = not worker.is_alive()
        if not finished:
            abort()
        if trace is not None:
            with trace.lock:
                trace.calls.discard(abort)
    cancelled = trace is not None and trace.cancelled and not state["done"]
    if not finished:
        worker.join(GRACE)
    if cancelled:
        raise RuntimeError("the review was cancelled")
    if not finished:
        raise PR.ReviewerStalled(f"the reviewer did not finish within {timeout} seconds")
    exc = state["error"]
    if exc is not None:
        if isinstance(exc, urllib.error.HTTPError):
            raise http_failure(exc, key, body["model"]) from None
        if timed_out(exc):
            raise PR.ReviewerStalled(f"the reviewer did not finish within {timeout} seconds") from None
        raise RuntimeError(scrubbed(f"OpenCode call failed: {type(exc).__name__}: {exc}", key)) from None
    if trace is not None:
        trace.end_line()
        trace.usage(progress.usage_total(state["usage"]))
    if state["failure"]:
        raise RuntimeError(scrubbed("OpenCode error: " + state["failure"], key))
    if not state["done"]:
        raise RuntimeError("OpenCode closed the stream before the reply was complete")
    PR.usage_add(model, state["usage"])
    text = "".join(state["text"]).strip()
    if not text:
        raise RuntimeError("OpenCode returned an empty result" + (f" (stop reason: {state['reason']})" if state["reason"] else ""))
    if PR.leaks_secret(text):
        raise RuntimeError("review discarded: it contained something that looks like a secret")
    if PR.printed_tool_call(text):
        raise PR.PrintedToolCall("the reviewer ended on a tool call instead of writing the review")
    return text
