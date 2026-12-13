"""Remote review worker: runs the Claude CLI calls of the review server's remote slots (app/remote.py) on another machine.

Notes for this module are in docs/code-notes/pr-review.md (Remote review worker). Run it with `python /app/worker.py`.
"""
import hmac
import json
import os
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import errorlog
import pr_review as PR

PORT = int(os.environ.get("WORKER_PORT", "8092"))
SLOTS = threading.BoundedSemaphore(max(1, int(os.environ.get("WORKER_SLOTS", "12"))))
MAX_BODY = 8_000_000
MAX_TURNS = 60
MAX_TIMEOUT = 3600


def check(body):
    """The call, validated; ValueError for anything the server would never send."""
    if not isinstance(body, dict):
        raise ValueError("expected a JSON object")
    ok = (body.get("repo") in PR.REPOS and isinstance(body.get("number"), int) and not isinstance(body.get("number"), bool)
          and isinstance(body.get("sha"), str) and re.fullmatch(r"[0-9a-f]{40,64}", body["sha"]) is not None
          and body.get("model") in PR.CLAUDE_MODELS and body.get("effort") in PR.EFFORTS
          and isinstance(body.get("turns"), int) and 1 <= body["turns"] <= MAX_TURNS
          and isinstance(body.get("timeout"), int) and 1 <= body["timeout"] <= MAX_TIMEOUT
          and isinstance(body.get("prompt"), str) and isinstance(body.get("system"), str)
          and isinstance(body.get("checkout"), bool) and isinstance(body.get("token", ""), str)
          and isinstance(body.get("claude_token", ""), str))
    if not ok:
        raise ValueError("bad request")
    return body


def run(body):
    body = check(body)
    work = None
    if body["checkout"]:
        work = PR.checkout(body["repo"], body["number"], body["sha"], token=body.get("token") or None)
        if work is None:
            raise RuntimeError("the worker could not check out the pull request")
    env = None
    if body.get("claude_token"):
        env = PR.claude_env()
        env["CLAUDE_CODE_OAUTH_TOKEN"] = body["claude_token"]
    try:
        with SLOTS:
            out = PR.cli_execute(body["prompt"], body["system"], body["model"], body["effort"], work, body["turns"], body["timeout"], env=env)
    finally:
        if work is not None:
            PR.isolation.remove_tree(work)
            PR.ACTIVE_CHECKOUTS.discard(work)
    return {"returncode": out.returncode, "stdout": out.stdout or "", "stderr": (out.stderr or "")[-4000:]}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        return

    def reply(self, code, payload):
        data = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def trusted(self):
        want = PR.read_secret("worker-secret")
        if not want or not hmac.compare_digest(self.headers.get("X-Worker-Secret", ""), want):
            self.reply(403, {"error": "forbidden"})
            return False
        return True

    def do_GET(self):
        if not self.trusted():
            return
        if self.path != "/health":
            return self.reply(404, {"error": "not found"})
        why = PR.checkout_refusal()
        self.reply(200, {"ok": False, "why": why} if why else {"ok": True})

    def do_POST(self):
        if not self.trusted():
            return
        if self.path != "/run":
            return self.reply(404, {"error": "not found"})
        length = int(self.headers.get("Content-Length", "0") or 0)
        if not 0 < length <= MAX_BODY:
            return self.reply(413, {"error": "too large"})
        try:
            self.reply(200, run(json.loads(self.rfile.read(length))))
        except ValueError as exc:
            self.reply(400, {"error": str(exc)})
        except PR.ReviewerStalled as exc:
            self.reply(504, {"error": errorlog.scrub(str(exc))})
        except Exception as exc:
            errorlog.report("server", "Remote worker call failed", exc)
            self.reply(500, {"error": errorlog.scrub(str(exc))[:300]})


def main():
    errorlog.install()
    PR.clear_checkouts()
    PR.isolation.prepare(PR.isolation_layout(), PR.claude_portable())
    print("pr-review worker listening on", PORT, flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
