"""Optional OpenCode Zen helper calls with HTTP 429 cooldown and cheap OpenCode Go fallback."""
import json
import os
import time
import urllib.error
import urllib.request
import uuid

import errorlog
import findings
import opencode_direct
import progress

PR = None
DEFAULT_URL = "https://opencode.ai/zen/v1"
DEFAULT_GO_URL = "https://opencode.ai/inference/go"
DEFAULT_MODEL = "deepseek-v4.1-flash-free"
DEFAULT_EMBED_MODEL = ""
USER_AGENT = "curl/8.5.0"
OFF_VALUES = ("0", "false", "off", "no", "none")
CHEAP_HINTS = ("deepseek", "flash", "minimax", "qwen3-coder")
EXPENSIVE_HINTS = ("pro", "max", "ultra", "opus", "sonnet")
COOLDOWN_SECONDS = 1800
ZEN_DOWN = {"until": 0.0}
GO_DOWN = {"until": 0.0}
EMBED_DOWN = {"until": 0.0}


def base_url():
    return (os.environ.get("OPENCODE_ZEN_URL", DEFAULT_URL).strip() or DEFAULT_URL).rstrip("/")


def go_base_url():
    if PR is not None and getattr(PR, "OPENCODE_BASE_URL", ""):
        return PR.OPENCODE_BASE_URL.strip().rstrip("/")
    return (os.environ.get("OPENCODE_BASE_URL", DEFAULT_GO_URL).strip() or DEFAULT_GO_URL).rstrip("/")


def api_key():
    if PR is not None:
        return PR.opencode_key()
    return os.environ.get("OPENCODE_API_KEY", "").strip()


def triage_model():
    raw = os.environ.get("OPENCODE_TRIAGE_MODEL", DEFAULT_MODEL).strip()
    return "" if raw.lower() in OFF_VALUES else (raw or DEFAULT_MODEL)


def embed_model():
    raw = os.environ.get("OPENCODE_EMBED_MODEL", DEFAULT_EMBED_MODEL).strip()
    return "" if raw.lower() in OFF_VALUES else (raw or DEFAULT_EMBED_MODEL)


def helpers_enabled():
    return os.environ.get("OPENCODE_ZEN_HELPERS", "1").strip().lower() not in OFF_VALUES


def helper_model():
    if not helpers_enabled():
        return ""
    raw = os.environ.get("OPENCODE_ZEN_HELPER_MODEL", "").strip()
    if raw.lower() in OFF_VALUES:
        return ""
    return raw or triage_model()


def fallback_model():
    raw = os.environ.get("OPENCODE_TRIAGE_FALLBACK", "").strip()
    if raw.lower() in OFF_VALUES:
        return ""
    if raw:
        return raw
    models = [m for m in opencode_direct.auto(getattr(PR, "OPENCODE_MODELS", None) or {}).values() if not any(x in m.lower() for x in EXPENSIVE_HINTS)]
    for hint in CHEAP_HINTS:
        for mid in models:
            if hint in mid.lower():
                return mid
    return ""


def call(body, timeout=45):
    req = urllib.request.Request(
        base_url() + "/chat/completions",
        data=json.dumps(body).encode("utf-8"),
        method="POST",
        headers={"Authorization": f"Bearer {api_key()}", "Content-Type": "application/json", "User-Agent": USER_AGENT},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read())


def go_call(body, timeout=45):
    req = urllib.request.Request(
        go_base_url() + "/anthropic/v1/messages",
        data=json.dumps(body).encode("utf-8"),
        method="POST",
        headers={
            "Authorization": f"Bearer {api_key()}",
            "x-opencode-session": "ses_" + uuid.uuid4().hex,
            "anthropic-version": "2023-06-01",
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read())


def complete(system, user, model=None, max_tokens=900, temperature=0.1, timeout=45):
    trace = progress.current()
    if trace is not None and trace.cancelled:
        raise RuntimeError("the review was cancelled")
    chosen = model or triage_model()
    if not api_key() or not chosen or time.time() < ZEN_DOWN["until"]:
        return ""
    body = {
        "model": chosen,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
    }
    try:
        out = call(body, timeout=timeout)
        text = ((out.get("choices") or [{}])[0].get("message") or {}).get("content")
        return findings.coerce_block(text) if isinstance(text, str) else ""
    except urllib.error.HTTPError as exc:
        if exc.code == 429:
            ZEN_DOWN["until"] = time.time() + COOLDOWN_SECONDS
        errorlog.warn("zen", "OpenCode Zen helper call failed", exc, model=chosen)
        return ""
    except (urllib.error.URLError, OSError, ValueError, TypeError) as exc:
        errorlog.warn("zen", "OpenCode Zen helper call failed", exc, model=chosen)
        return ""


def go_complete(system, user, model=None, max_tokens=900, timeout=45):
    trace = progress.current()
    if trace is not None and trace.cancelled:
        raise RuntimeError("the review was cancelled")
    chosen = model or fallback_model()
    if not api_key() or not chosen or time.time() < GO_DOWN["until"]:
        return ""
    body = {
        "model": chosen,
        "max_tokens": max_tokens,
        "stream": False,
        "thinking": {"type": "disabled"},
        "system": system,
        "messages": [{"role": "user", "content": user}],
    }
    try:
        out = go_call(body, timeout=timeout)
        parts = [b.get("text", "") for b in (out.get("content") or []) if isinstance(b, dict) and b.get("type") == "text"]
        return findings.coerce_block("".join(parts).strip())
    except urllib.error.HTTPError as exc:
        if exc.code == 429:
            GO_DOWN["until"] = time.time() + COOLDOWN_SECONDS
        errorlog.warn("zen", "OpenCode Go fallback call failed", opencode_direct.http_failure(exc, api_key(), chosen), model=chosen)
        return ""
    except (urllib.error.URLError, OSError, ValueError, TypeError) as exc:
        errorlog.warn("zen", "OpenCode Go fallback call failed", exc, model=chosen)
        return ""


def embed_call(body, timeout=120):
    req = urllib.request.Request(
        base_url() + "/embeddings",
        data=json.dumps(body).encode("utf-8"),
        method="POST",
        headers={"Authorization": f"Bearer {api_key()}", "Content-Type": "application/json", "User-Agent": USER_AGENT},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read())


def embed(texts, model=None, timeout=120):
    trace = progress.current()
    if trace is not None and trace.cancelled:
        raise RuntimeError("the review was cancelled")
    chosen = model or embed_model()
    if not api_key() or not chosen or time.time() < EMBED_DOWN["until"]:
        return None
    try:
        out = embed_call({"model": chosen, "input": texts}, timeout=timeout)
        rows = out.get("data") if isinstance(out, dict) else None
        return rows if isinstance(rows, list) else None
    except urllib.error.HTTPError as exc:
        EMBED_DOWN["until"] = time.time() + COOLDOWN_SECONDS
        errorlog.warn("zen", "OpenCode Zen embeddings call failed", exc, model=chosen)
        return None
    except (urllib.error.URLError, OSError, ValueError, TypeError) as exc:
        errorlog.warn("zen", "OpenCode Zen embeddings call failed", exc, model=chosen)
        return None
