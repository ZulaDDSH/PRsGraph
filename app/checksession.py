"""One Claude Code session for a review's first pass and its second check, so the check continues the reviewer's own context (the files it read are
cache reads) instead of starting again and re-reading them. `SECOND_CHECK_SESSION=0` goes back to two separate runs."""
import contextlib
import os
import shutil
import uuid
from pathlib import Path

ENABLED = os.environ.get("SECOND_CHECK_SESSION", "1") != "0"


@contextlib.contextmanager
def scope(pr, work):
    """A session dict {"id", "box", "used"} for run_claude(session=...). Holds one reviewer sandbox (and so one home) open across the calls; without
    isolation the session file lives in the service home and is deleted afterwards."""
    session = {"id": str(uuid.uuid4()), "used": False}
    with isolation_box(pr, work) as box:
        session["box"] = box
        home = Path(box.home if box else pr.claude_env().get("HOME", "/home/claude"))
        try:
            yield session
        finally:
            if not box:
                for path in (home / ".claude" / "projects").glob(f"*/{session['id']}.jsonl"):
                    path.unlink(missing_ok=True)
                shutil.rmtree(home / ".claude" / "session-env" / session["id"], ignore_errors=True)


def isolation_box(pr, work):
    return pr.isolation.sandbox(work, bool(pr.read_secret("claude-oauth-token")), pr.isolation_layout())
