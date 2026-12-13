"""Live progress of a review: the stage it is in, what the model is doing right now and how long each stage took.

pr_review.process_job opens a Trace for each review job (`begin`) and keeps it on the job's RUNNING entry, so it moves with the job when the
pull request gets new commits. reviewer.job names each stage with `step`. pr_review.run_claude runs the CLI with `--output-format stream-json`
through `run_cli`, which hands every line to `listener`: files the model reads, searches it runs, its text and thinking as they stream, and
the tokens each call used. GET /review/api/progress serves the trace while the job runs; the finished trace is stored with the review as
`progress`, so the stages stay viewable afterwards. Every text that leaves this module goes through errorlog.scrub, with the server's secret
values read once per trace. Each feed line is scrubbed whole when it is read, so a key split across two streamed chunks is still caught.
Progress must never break a review: listener errors are swallowed and a missing trace makes every call here a no-op.
"""
import collections
import json
import os
import re
import signal
import subprocess
import threading
import time
import urllib.parse

import errorlog

PR = None
CURRENT = threading.local()
MAX_EVENTS = 400           # feed lines kept per trace (the oldest are dropped first)
MAX_LINE = 6000            # characters in one feed line; a longer stream continues on a new line
MAX_STORED = 60_000        # feed characters stored with the review
OVERLAP, CONTEXT = 2000, 32
MAX_DETAIL = 300
STREAM_GRACE = 5           # seconds a killed CLI's output may stay open (a descendant that left the process group) before run_cli stops reading
CLI_LINE_MAX = 16_000_000  # characters of one CLI output line
CLI_EVENTS_KEPT, CLI_EVENT_MAX = 20, 65_536  # rate-limit event lines kept, and the longest one kept
CLI_PLAIN_MAX = 8000       # characters of non-JSON CLI output kept (the newest)
CLI_ERR_MAX = 65_536       # characters of the CLI's stderr kept (the newest)
GROUP = {"start_new_session": True} if os.name == "posix" else {}
KINDS = ("step", "output", "thinking", "tool", "note", "warn")


def kill_tree(proc):
    """Kill the process and everything it started: its own session on POSIX (Popen(**GROUP)), its process tree through taskkill on Windows."""
    try:
        if os.name == "posix":
            os.killpg(proc.pid, signal.SIGKILL)
        else:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        proc.kill()
    except OSError:
        pass


class Trace:
    def __init__(self, model, effort, secrets=()):
        self.lock = threading.Lock()
        self.model, self.effort = model, effort
        self.started, self.finished, self.state, self.error = time.time(), None, "running", None
        self.steps, self.events, self.ver, self.seq, self.dropped = [], [], 0, 0, 0
        self.stats = {"tokens": 0, "calls": 0, "tool_calls": 0, "files": 0, "thinking_tokens": 0}
        self.files, self.open_line, self.secrets = set(), None, [s for s in secrets if s]
        self.cancelled, self.committed, self.procs, self.calls = False, False, set(), set()

    # Changes. Each bumps `ver`, and every event carries the `ver` of its last change, so the page asks only for what changed (`after`).
    def _bump(self):
        self.ver += 1
        return self.ver

    def _add(self, kind, text, **extra):
        self.seq += 1
        event = dict(extra, seq=self.seq, v=self._bump(), at=time.time(), kind=kind, text=self.clip(text, MAX_LINE))
        self.events.append(event)
        if len(self.events) > MAX_EVENTS:
            self.dropped += len(self.events) - MAX_EVENTS
            del self.events[:len(self.events) - MAX_EVENTS]
        return event

    def step(self, name, detail="", who=None):
        with self.lock:
            now = time.time()
            self._close_step(now, "done")
            self.open_line = None
            self.steps.append({"name": str(name)[:120], "detail": self.clip(detail, MAX_DETAIL), "who": who, "started": now, "finished": None,
                               "state": "running", "tokens": 0})
            self._add("step", name, who=who)

    def _close_step(self, now, state):
        if self.steps and self.steps[-1]["finished"] is None:
            self.steps[-1].update(finished=now, state=state)
            self._bump()

    def detail(self, text):
        with self.lock:
            if self.steps:
                self.steps[-1]["detail"] = self.clip(text, MAX_DETAIL)
                self._bump()

    def event(self, kind, text, **extra):
        with self.lock:
            self.open_line = None
            self._add(kind, text, **extra)

    def stream(self, kind, text):
        """Append streamed text to the line being written, or start a new one."""
        if not text:
            return
        with self.lock:
            line = self.open_line
            if line is not None and (line["kind"] != kind or line not in self.events[-3:]):
                line = None
            if line is not None:
                text = line["text"] + text
            while len(text) > MAX_LINE:
                cut = self._cut(text)
                if not cut:
                    text = self.scrub(text)
                    if len(text) <= MAX_LINE:
                        break
                    cut = MAX_LINE
                self._write(line, kind, text[:cut])
                line, text = None, text[cut:]
            self.open_line = self._write(line, kind, text)

    def _write(self, line, kind, text):
        if line is None:
            return self._add(kind, text)
        line["text"], line["v"] = text, self._bump()
        return line

    def _cut(self, text):
        limit = min(MAX_LINE, len(text) - CONTEXT)
        cut = max(text.rfind(" ", 0, limit), text.rfind("\n", 0, limit)) + 1
        if cut < limit - OVERLAP:
            cut = min(MAX_LINE, len(text) - OVERLAP)

        def cuts():
            yield cut
            shapes = [p for p, _ in errorlog.PATTERNS] + [re.compile(re.escape(v)) for v in self.secrets]
            starts = {m.start() for p in shapes for m in p.finditer(text[:cut + MAX_LINE])}
            yield from sorted((s for s in starts if 0 < s < cut), reverse=True)[:11]

        for at in cuts():
            head, tail = text[:at], text[at:at + MAX_LINE]
            if self.scrub(head) + self.scrub(tail) == self.scrub(head + tail):
                return at
        return 0

    def end_line(self):
        with self.lock:
            self.open_line = None

    def thinking(self, estimate):
        """Models that do not show their thinking only report its size; keep one line that counts it."""
        with self.lock:
            line = self.open_line
            text = f"Thinking (about {int(estimate):,} tokens so far)"
            if line is not None and line["kind"] == "thinking" and line.get("estimate") is not None:
                line.update(text=text, estimate=int(estimate), v=self._bump())
            else:
                self.open_line = self._add("thinking", text, estimate=int(estimate))
            self.stats["thinking_tokens"] = max(self.stats["thinking_tokens"], int(estimate))

    def tool(self, text, path=None):
        with self.lock:
            self.open_line = None
            self.stats["tool_calls"] += 1
            if path:
                self.files.add(path)
                self.stats["files"] = len(self.files)
            self._add("tool", text, path=path)

    def usage(self, tokens):
        with self.lock:
            self.stats["calls"] += 1
            self.stats["tokens"] += tokens
            if self.steps:
                self.steps[-1]["tokens"] += tokens
            self._bump()

    def commit(self):
        """The point of no return: False when the review was already cancelled, else cancel() refuses from now on (the result is being saved
        and posted)."""
        with self.lock:
            if self.cancelled:
                return False
            self.committed = True
            return True

    def cancel(self):
        """Mark this review cancelled, kill every CLI process it has running and stop its direct API calls (opencode_direct). False when the review already committed its result."""
        with self.lock:
            if self.committed:
                return False
            self.cancelled = True
            procs, calls = list(self.procs), list(self.calls)
        for proc in procs:
            kill_tree(proc)
        for abort in calls:
            abort()
        return True

    def finish(self, state="done", error=None):
        with self.lock:
            now = time.time()
            self._close_step(now, "failed" if state == "failed" else "done")
            self.finished, self.state, self.error = now, state, (self.scrub(str(error))[-400:] if error else None)
            self.open_line = None
            self._bump()

    # Reading.
    def scrub(self, text):
        return errorlog.scrub(text, self.secrets) if text else text

    def clip(self, text, limit):
        text = str(text or "")
        return self.scrub(text)[:limit] if len(text) > limit else text

    def snapshot(self, after=0, stored=False):
        with self.lock:
            events = [dict(e) for e in self.events if e["v"] > after]
            steps = [dict(s) for s in self.steps]
            out = {"model": self.model, "effort": self.effort, "state": self.state, "started": self.started, "finished": self.finished,
                   "error": self.error, "ver": self.ver, "dropped": self.dropped, "stats": dict(self.stats), "files": sorted(self.files)[:200]}
        for e in events:
            e["text"] = self.scrub(e["text"])
            if stored:
                e.pop("v", None)
            if e.get("path"):
                e["path"] = self.scrub(e["path"])
        for s in steps:
            s["detail"] = self.scrub(s["detail"])
        out["error"] = self.scrub(out["error"])
        out["files"] = [self.scrub(f) for f in out["files"]]
        if stored:
            events = keep_recent(events)
        out.update(steps=steps, events=events)
        return out


def keep_recent(events, limit=MAX_STORED):
    """The newest feed lines that fit in `limit` characters, plus every stage marker, so the stored timeline is always whole."""
    total, keep = 0, []
    for e in reversed(events):
        size = len(e.get("text") or "")
        if e["kind"] == "step" or total + size <= limit:
            keep.append(e)
            total += 0 if e["kind"] == "step" else size
    return list(reversed(keep))


# The trace of the job this thread is running. Every helper is a no-op without one (commands, tests, the second-check module on its own).
def begin(model, effort):
    try:
        secrets = PR.secret_values() if PR else []
    except Exception:
        secrets = []
    CURRENT.trace = Trace(model, effort, secrets)
    return CURRENT.trace


def current():
    return getattr(CURRENT, "trace", None)


def end(state="done", error=None):
    trace, CURRENT.trace = current(), None
    if trace is not None and trace.finished is None:
        trace.finish(state, error)
    return trace


def step(name, detail="", who=None):
    trace = current()
    if trace is not None:
        trace.step(name, detail, who)


def detail(text):
    trace = current()
    if trace is not None:
        trace.detail(text)


def note(text, kind="note"):
    trace = current()
    if trace is not None:
        trace.event(kind, text)


def stored():
    """The trace as it is saved with the review (scrubbed, feed capped), or None."""
    trace = current()
    return trace.snapshot(stored=True) if trace is not None else None


# The Claude Code CLI's stream-json output.
def relative(path, root):
    path = str(path or "")
    if root and path.startswith(root):
        return path[len(root):] or "."
    return path


def describe_tool(name, args, root, scrub=errorlog.scrub):
    """(feed text, file path or None) for one tool call. Only the read-only tools run here, so these three cover every call."""
    args = args if isinstance(args, dict) else {}
    if name == "Read":
        path = relative(args.get("file_path"), root)
        span = ""
        if isinstance(args.get("offset"), int):
            end = args["offset"] + args["limit"] if isinstance(args.get("limit"), int) else None
            span = f", lines {args['offset']}" + (f" to {end}" if end else " on")
        return f"Reading {path}{span}", path
    if name == "Grep":
        where = relative(args.get("path"), root) if args.get("path") else ""
        glob = args.get("glob") or args.get("type") or ""
        return f'Searching for "{scrub(str(args.get("pattern") or ""))[:200]}"' + (f" in {where}" if where else "") + (f" ({glob})" if glob else ""), None
    if name == "Glob":
        where = relative(args.get("path"), root) if args.get("path") else ""
        return f"Listing files matching {scrub(str(args.get('pattern') or ''))[:200]}" + (f" in {where}" if where else ""), None
    return f"Using {scrub(str(name or 'a tool'))[:60]}", None


def usage_total(usage):
    if not isinstance(usage, dict):
        return 0
    return sum(v for k in ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
               for v in (usage.get(k),) if isinstance(v, int) and not isinstance(v, bool) and v >= 0)


def listener(trace, cwd):
    """A function that takes one stream-json line and records what it says on `trace`."""
    root = str(cwd).rstrip("/") + "/" if cwd else None
    streamed, msg = set(), {"id": None}   # message ids whose text already arrived as partial chunks; the message being streamed

    def on_line(line):
        try:
            ev = json.loads(line)
        except ValueError:
            return
        if not isinstance(ev, dict):
            return
        kind = ev.get("type")
        if kind == "stream_event":
            e = ev.get("event") if isinstance(ev.get("event"), dict) else {}
            if e.get("type") == "message_start":
                msg["id"] = (e.get("message") or {}).get("id") if isinstance(e.get("message"), dict) else None
                trace.end_line()
            elif e.get("type") == "content_block_start":
                trace.end_line()
            elif e.get("type") == "content_block_delta":
                d = e.get("delta") if isinstance(e.get("delta"), dict) else {}
                text = d.get("text") if d.get("type") == "text_delta" else d.get("thinking") if d.get("type") == "thinking_delta" else None
                if isinstance(text, str) and text:
                    streamed.add(msg["id"])
                    trace.stream("output" if d.get("type") == "text_delta" else "thinking", text)
        elif kind == "system" and ev.get("subtype") == "thinking_tokens" and isinstance(ev.get("estimated_tokens"), int):
            trace.thinking(ev["estimated_tokens"])
        elif kind == "assistant":
            trace.end_line()
            body = ev.get("message") if isinstance(ev.get("message"), dict) else {}
            seen = body.get("id") in streamed
            for block in body.get("content") or []:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "tool_use":
                    trace.tool(*describe_tool(block.get("name"), block.get("input"), root, trace.scrub))
                elif block.get("type") == "text" and not seen and isinstance(block.get("text"), str) and block["text"].strip():
                    trace.event("output", block["text"])
                elif block.get("type") == "thinking" and not seen and isinstance(block.get("thinking"), str) and block["thinking"].strip():
                    trace.event("thinking", block["thinking"])
        elif kind == "user":
            body = ev.get("message") if isinstance(ev.get("message"), dict) else {}
            for block in body.get("content") or []:
                if isinstance(block, dict) and block.get("type") == "tool_result" and block.get("is_error"):
                    body = block.get("content")
                    text = body if isinstance(body, str) else " ".join(b.get("text", "") for b in body if isinstance(b, dict)) if isinstance(body, list) else ""
                    trace.event("warn", "The tool refused: " + (trace.clip(text.strip(), 300) or "no reason given"))
        elif kind == "result":
            trace.end_line()
            trace.usage(usage_total(ev.get("usage")))
    return on_line


def read_lines(pipe):
    """The lines of a text pipe, one at a time, rejecting lines longer than CLI_LINE_MAX."""
    while True:
        chunk = pipe.readline(CLI_LINE_MAX + 1)
        if not chunk:
            return
        if len(chunk) > CLI_LINE_MAX and not chunk.endswith("\n"):
            raise ValueError("Reviewer output exceeded the maximum line length")
        yield chunk


def run_cli(cmd, input, timeout, cwd, env, on_line=None):
    """subprocess.run for the CLI that hands each stdout line to `on_line` as it arrives. Returns a CompletedProcess whose stdout keeps only
    the last result line, the last CLI_EVENTS_KEPT rate-limit events and the newest CLI_PLAIN_MAX characters of non-JSON output, and whose stderr
    keeps its newest CLI_ERR_MAX characters, so a noisy CLI cannot fill memory. The CLI runs in its own process group: a timeout or a
    cancel kills its descendants too, and reading its output stops STREAM_GRACE seconds after the CLI exits or is killed even if a descendant kept the pipe open."""
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=cwd, env=env, **GROUP)
    err, killed, failed = [], [], []
    events, plain, final = collections.deque(maxlen=CLI_EVENTS_KEPT), [""], []
    trace = current()
    if trace is not None:
        with trace.lock:
            trace.procs.add(proc)
        if trace.cancelled:
            kill_tree(proc)

    def feed():
        try:
            proc.stdin.write(input)
            proc.stdin.close()
        except OSError:
            pass

    def kill():
        killed.append(True)
        kill_tree(proc)

    def read():
        try:
            for line in read_lines(proc.stdout):
                line = line.strip()
                if not line:
                    continue
                try:
                    data = json.loads(line)
                except ValueError:
                    data = None
                if not isinstance(data, dict):
                    plain[0] = (plain[0] + "\n" + line)[-CLI_PLAIN_MAX:]
                elif data.get("type") == "result" or "result" in data:
                    final[:] = [line]
                elif data.get("type") == "rate_limit_event" and len(line) <= CLI_EVENT_MAX:
                    events.append(line)
                if on_line is not None:
                    try:
                        on_line(line)
                    except Exception as exc:  # progress must never break a review
                        print("progress listener failed", errorlog.scrub(str(exc))[:200], flush=True)
        except Exception as exc:
            failed.append(exc)

    def drain():
        tail = ""
        for chunk in iter(lambda: proc.stderr.readline(65_536), ""):
            tail = (tail + chunk)[-CLI_ERR_MAX:]
            err[:] = [tail]

    reader = threading.Thread(target=read, daemon=True)
    helpers = [threading.Thread(target=drain, daemon=True), threading.Thread(target=feed, daemon=True)]
    for t in helpers + [reader]:
        t.start()
    timer = threading.Timer(timeout, kill)
    timer.daemon = True
    timer.start()
    try:
        stop = None
        while reader.is_alive():
            reader.join(0.2)
            if stop is None and (killed or proc.poll() is not None or (trace is not None and trace.cancelled)):
                stop = time.monotonic() + STREAM_GRACE
            if stop is not None and time.monotonic() > stop:
                break
    finally:
        timer.cancel()
        if trace is not None:
            with trace.lock:
                trace.procs.discard(proc)
        if proc.poll() is None or reader.is_alive() or failed:
            kill_tree(proc)
        proc.wait()
    for t in helpers:
        t.join(STREAM_GRACE)
    for t, pipe in ((reader, proc.stdout), (helpers[0], proc.stderr)):
        if not t.is_alive():
            try:
                pipe.close()
            except OSError:
                pass
    if failed:
        raise failed[0]
    if killed:
        raise subprocess.TimeoutExpired(cmd, timeout)
    return subprocess.CompletedProcess(cmd, proc.returncode, "\n".join(list(events) + ([plain[0].strip()] if plain[0].strip() else []) + final), "".join(err))


# The page.
def find_running(repo, number, sha, model):
    with PR.RUN_LOCK:
        run = PR.RUNNING.get((repo, number, sha, model))
        if run is None:
            return None, None
        if run.get("state") == "queued":
            key = (repo, number, sha, model)
            order = PR.queue_order()
            pos = order.index(key) + 1 if key in order else None
            busy = [{"repo": k[0], "number": k[1], "model": k[3]} for k, r in PR.RUNNING.items() if r.get("state") == "running"]
            ahead = [dict({"repo": k[0], "number": k[1], "model": k[-1]}, **({"command": k[3]} if len(k) == 5 else {})) for k in order[:max(0, (pos or 1) - 1)]]
            return {"state": "queued", "model": model, "effort": run.get("effort"), "position": pos, "total": len(order), "running": busy,
                    "ahead": ahead[:20], "queued_at": run.get("queued_at")}, None
        return None, run.get("progress")


def live_summary(trace):
    """A few fields for the row on the pull request list: the stage, its detail and when it started."""
    if trace is None:
        return None
    with trace.lock:
        if not trace.steps:
            return {"step": "Starting", "detail": "", "since": trace.started, "started": trace.started}
        s = trace.steps[-1]
        last = next((e for e in reversed(trace.events) if e["kind"] in ("tool", "output", "thinking")), None)
        doing = ""
        if last is not None:
            doing = last["text"] if last["kind"] == "tool" else ("Writing" if last["kind"] == "output" else "Thinking")
        return {"step": s["name"], "detail": trace.scrub(s["detail"]), "since": s["started"], "started": trace.started,
                "doing": trace.scrub(doing)[:160], "tokens": trace.stats["tokens"], "files": trace.stats["files"]}


def route(query):
    params = {k: v[-1] for k, v in urllib.parse.parse_qs(query, keep_blank_values=True).items()}
    repo, sha, model, n = params.get("repo", ""), params.get("sha", ""), params.get("model", ""), params.get("n", "")
    after = params.get("after", "0")
    if repo not in PR.REPOS or not (n.isascii() and n.isdigit()) or not (sha.isascii() and sha.isalnum()) or model not in PR.MODELS \
            or not (after.isascii() and after.isdigit()):
        return 400, {"error": "bad request"}
    queued, trace = find_running(repo, int(n), sha, model)
    if queued:
        return 200, dict(queued, live=True, now=time.time())
    if trace is not None:
        snap = trace.snapshot(int(after))
        del snap["files"]
        return 200, dict(snap, live=True, now=time.time())
    review = PR.load_review(repo, int(n), sha, model)
    if not review:
        return 404, {"error": "no review for that commit and model"}
    saved = review.get("progress")
    if not isinstance(saved, dict):
        return 200, {"live": False, "state": review.get("state"), "model": model, "effort": review.get("effort"), "started": review.get("started"),
                     "finished": review.get("finished"), "error": review.get("error"), "steps": [], "events": [], "missing": True, "now": time.time()}
    return 200, dict(saved, live=False, state=review.get("state") or saved.get("state"), now=time.time())


ROUTES = {"/review/api/progress": route}
