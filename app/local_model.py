"""Optional local model: a small model fine-tuned on this team's finding outcomes (tools/train), running on another computer behind an
OpenAI-compatible endpoint such as Ollama or vLLM. Off unless the "local_filter" learning setting is on and the server has both
LOCAL_MODEL_URL (for example http://192.168.1.50:11434/v1) and LOCAL_MODEL_NAME in its environment. No key is used or stored.

Its role is a pre-filter in the second check. For every draft finding it predicts what the team would do, in the exact question format of the
training data (export.question). Findings it expects the team to leave unfixed are named to the second check as a hint, which drops one only when
the code or past feedback agrees. Security, correctness and high-severity findings are never sent to it, so it cannot suppress them.
"""
import json
import os
import time
import urllib.request

import export
import findings
import learning
import errorlog
import progress
import opencode_direct
import zen

TIMEOUT = 45
COOLDOWN_SECONDS = 300
DOWN = {"until": 0.0}
MAX_FINDINGS = 15
PING_SECONDS = 60
PING = {}


def endpoint():
    url = os.environ.get("LOCAL_MODEL_URL", "").strip().rstrip("/")
    name = os.environ.get("LOCAL_MODEL_NAME", "").strip()
    return (url, name) if url.startswith(("http://", "https://")) and name else (None, None)


def call(path, payload=None, timeout=TIMEOUT):
    trace = progress.current()
    if trace is not None and trace.cancelled:
        raise RuntimeError("the review was cancelled")
    url, _ = endpoint()
    if not url:
        raise RuntimeError("local model endpoint is not set")
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url + path, data=data, method="POST" if data else "GET", headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read())


def status():
    """What Settings shows: whether the endpoint is set and answered in the last minute. Never the address itself."""
    url, name = endpoint()
    if not url:
        return {"set": False, "reachable": None, "model": None, "has_model": None}
    if time.time() - PING.get("at", 0) > PING_SECONDS:
        try:
            ids = [m.get("id") for m in call("/models", timeout=5).get("data") or []]
            PING.update(at=time.time(), reachable=True, has_model=name in ids or any(str(i).startswith(name + ":") for i in ids))
        except Exception:
            PING.update(at=time.time(), reachable=False, has_model=False)
    return {"set": True, "reachable": PING["reachable"], "model": name, "has_model": PING["has_model"]}


def has_zen_filter():
    return bool(zen.api_key() and (zen.triage_model() or zen.fallback_model()))


def opencode_filter_model():
    """Return configured OpenCode model key when OpenCode is enabled, so OpenCode handles pre-filtering instead of a local GPU."""
    pr = getattr(learning, "PR", None)
    if not pr:
        return None
    try:
        if pr.configured().get("opencode"):
            oc = pr.load_settings().get("opencode_model")
            if oc and oc in opencode_direct.auto(pr.OPENCODE_MODELS):
                return oc
    except Exception:
        pass
    return None


def predict(repo, item, timeout=TIMEOUT):
    """"drop" when the model expects the team to leave the finding unfixed, "keep" otherwise, None when it did not answer."""
    answer = ""
    if has_zen_filter():
        question = export.question(repo, item)
        t = min(TIMEOUT, timeout)
        answer = zen.complete(export.SYSTEM, question, model=zen.triage_model(), max_tokens=8, temperature=0, timeout=t)
        if not answer and zen.fallback_model():
            answer = zen.go_complete(export.SYSTEM, question, model=zen.fallback_model(), max_tokens=8, timeout=t)
    if not answer:
        oc = opencode_filter_model()
        if oc:
            pr = getattr(learning, "PR", None)
            if pr and hasattr(pr, "opencode_direct"):
                try:
                    answer = pr.opencode_direct.complete(export.question(repo, item), export.SYSTEM, oc, timeout=min(TIMEOUT, timeout), max_tokens=8) or ""
                except Exception:
                    answer = ""
    if not answer and endpoint()[0]:
        _, name = endpoint()
        out = call("/chat/completions", {"model": name, "temperature": 0, "max_tokens": 8, "messages": [
            {"role": "system", "content": export.SYSTEM}, {"role": "user", "content": export.question(repo, item)}]}, timeout=min(TIMEOUT, timeout))
        answer = str(((out.get("choices") or [{}])[0].get("message") or {}).get("content") or "")
    answer = answer.strip().lower()
    return "drop" if answer.startswith("drop") else "keep" if answer.startswith("keep") else None


def hints(repo, draft, deadline=None):
    """The <local_model> part of the second-check prompt, or "" when the filter is off, unset, unreachable or predicts nothing to drop."""
    if not learning.settings()["local_filter"] or (not endpoint()[0] and not has_zen_filter() and not opencode_filter_model()):
        return ""
    _, block = findings.extract(draft or "")
    return hinted_for(repo, block["new"], "Draft finding", deadline)[0]


def hints_for(repo, items, noun="Finding"):
    """The <local_model> section for numbered findings (1 = items[0]). Used by the Claude second check (draft findings) and by the check of an
    OpenCode review (grading.run_check), so the setting works for both reviewers. "" when the filter is off or predicts nothing to drop."""
    return hinted_for(repo, items, noun)[0]


def hinted_for(repo, items, noun="Finding", deadline=None):
    """(the <local_model> section, the numbers of the findings it names). Stops asking once the review `deadline` has passed."""
    if not learning.settings()["local_filter"] or (not endpoint()[0] and not has_zen_filter() and not opencode_filter_model()) or (DOWN["until"] and time.time() < DOWN["until"]):
        return "", set()
    lines, named, asked, skipped = [], set(), 0, 0
    for n, item in enumerate(items, 1):
        if learning.protected(item):
            continue
        if asked >= MAX_FINDINGS:
            skipped += 1
            continue
        remaining = deadline - time.time() if deadline is not None else TIMEOUT
        if remaining <= 0:
            break
        asked += 1
        try:
            guess = predict(repo, item, timeout=min(TIMEOUT, remaining))
        except Exception as exc:
            if remaining < TIMEOUT and (isinstance(exc, TimeoutError) or isinstance(getattr(exc, "reason", None), TimeoutError)):
                return "", set()
            DOWN["until"] = time.time() + COOLDOWN_SECONDS
            errorlog.warn("local", "Local model filter failed", exc, repo=repo)
            return "", set()
        if guess == "drop":
            named.add(n)
            lines.append(f"{noun} {n} ({item['path']}: {item['title']})")
    if not lines:
        return "", set()
    return ("\n<local_model>\nA small model, trained on past finding outcomes from every repository this server reviews and running on the local model PC, predicts the team would leave these findings "
            "unfixed. It is one more hint, not proof: drop one only if the code or the past feedback agrees.\n"
            + (f"It was asked about the first {MAX_FINDINGS} eligible findings only; {skipped} more were not asked.\n" if skipped else "") + "\n".join(lines) + "\n</local_model>\n"), named
