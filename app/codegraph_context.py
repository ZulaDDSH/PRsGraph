import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

import progress

CODEGRAPH_LOCK = threading.Lock()
CODEGRAPH_EXTS = re.compile(r"\.(cs|cpp|cc|cxx|c|h|hpp|hh|hxx|ts|tsx|js|jsx|mjs|cjs|py|rs|go|java|kt|swift|rb|php|gd)$", re.I)


def run(pr, command, work, env, timeout, capture=True):
    root = pr.checkout_root()
    with (tempfile.TemporaryFile(dir=work) if capture else open(os.devnull, "wb")) as output:
        proc = subprocess.Popen(command, cwd=work, env=env, stdout=output, stderr=subprocess.DEVNULL, **progress.GROUP)
        started = time.monotonic()
        last_tree = 0.0
        try:
            while True:
                done = proc.poll() is not None
                now = time.monotonic()
                check_tree = done or (now - last_tree >= 10.0)
                why = None
                if now - started > timeout:
                    why = f"timed out after {timeout}s"
                elif capture and os.fstat(output.fileno()).st_size > 65536:
                    why = "output exceeded 64 KB"
                elif shutil.disk_usage(root).free < pr.CHECKOUT_MIN_FREE:
                    why = "low free disk space"
                elif check_tree:
                    last_tree = now
                    if pr.tree_bytes(work) > pr.MAX_CHECKOUT_DISK:
                        why = "checkout disk limit exceeded"
                    elif pr.tree_bytes(root) > pr.CHECKOUT_QUOTA:
                        why = "checkout quota exceeded"
                if why:
                    raise RuntimeError(f"CodeGraph resource limit exceeded ({why})")
                if done:
                    break
                time.sleep(pr.CHECKOUT_POLL)
        finally:
            if proc.poll() is None:
                progress.kill_tree(proc)
                proc.wait()
        if proc.returncode:
            raise RuntimeError("CodeGraph failed")
        if not capture:
            return ""
        output.seek(0)
        return output.read(65536).decode("utf-8", "replace")


def environment(work):
    env = {key: os.environ[key] for key in ("PATH", "LANG", "LC_ALL", "TMPDIR", "SYSTEMROOT", "WINDIR") if key in os.environ}
    env.update({
        "HOME": str(Path(work).parent),
        "DO_NOT_TRACK": "1",
        "CODEGRAPH_TELEMETRY": "0",
        "CODEGRAPH_NO_DAEMON": "1",
        "CODEGRAPH_NO_UPDATE_CHECK": "1",
        "CODEGRAPH_NO_WATCH": "1",
        "CODEGRAPH_NO_PROMPT_HOOK": "1",
    })
    return env


def context(pr, work, files):
    binary = shutil.which("codegraph")
    if not binary or not work or not files or (Path(work) / ".codegraph").exists():
        return "", False
    if not any("." not in os.path.basename(str(p)) or CODEGRAPH_EXTS.search(str(p)) for p in files):
        return "", False
    env = environment(work)
    if not CODEGRAPH_LOCK.acquire(timeout=15):
        return "", False
    try:
        return boxed(pr, work, env, lambda wrap: index(pr, binary, work, env, wrap, files))
    except (OSError, RuntimeError, subprocess.SubprocessError):
        return "", False
    finally:
        CODEGRAPH_LOCK.release()


def build(pr, work, timeout, seed=None):
    """Indexes `work` into its .codegraph folder; raises when that is not possible.
    When `seed` is an existing codegraph.db for the same repo, seeds .codegraph/codegraph.db and runs incremental `codegraph sync`,
    falling back to a full `codegraph init` if sync fails."""
    binary = shutil.which("codegraph")
    if not binary or (Path(work) / ".codegraph").exists():
        raise RuntimeError("CodeGraph is missing, or these files already contain a .codegraph folder.")
    env = environment(work)
    with CODEGRAPH_LOCK:
        if seed and Path(seed).is_file():
            try:
                boxed(pr, work, env, lambda wrap: run(pr, wrap(sync_cmd(binary)), work, env, timeout, capture=False), seed=seed)
                return
            except (OSError, RuntimeError, subprocess.SubprocessError):
                shutil.rmtree(Path(work) / ".codegraph", ignore_errors=True)
        boxed(pr, work, env, lambda wrap: run(pr, wrap(init(binary)), work, env, timeout, capture=False))


def init(binary):
    return [binary, "init", "--yes", "--local-only"]


def sync_cmd(binary):
    return [binary, "sync", "--quiet"]


def boxed(pr, work, env, then, seed=None):
    """CodeGraph parses the PR's code, so under isolation it runs as its own uid, which may add entries to the checkout but not change what is there."""
    before, box = set(os.listdir(work)), None
    try:
        with pr.isolation.sandbox(work, True, pr.isolation_layout(), write=True) as box:
            if box:
                env.update({"HOME": box.home, "TMPDIR": box.home, "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "safe.directory", "GIT_CONFIG_VALUE_0": str(work)})
            if seed:
                cg_dir = Path(work) / ".codegraph"
                cg_dir.mkdir(exist_ok=True)
                cg_db = cg_dir / "codegraph.db"
                shutil.copyfile(seed, cg_db)
                if box:
                    os.chmod(cg_dir, 0o700)
                    os.chown(cg_dir, box.uid, os.getegid())
                    os.chmod(cg_db, 0o600)
                    os.chown(cg_db, box.uid, os.getegid())
            return then(box.wrap if box else pr.isolation.uncapped)
    finally:
        if box:
            for name in set(os.listdir(work)) - before:
                pr.isolation.reclaim(os.path.join(work, name), 0o755)
            pr.strip_links(work)


def index(pr, binary, work, env, wrap, files):
    try:
        run(pr, wrap(init(binary)), work, env, 180, capture=False)
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        pr.errorlog.warn("server", "CodeGraph could not index the checkout; the review continues without it", message=str(exc))
        return "", False
    try:
        query = "Changed files: " + " ".join(str(p)[:250] for p in files[:20])
        result = run(pr, wrap([binary, "explore", "--max-files", "4", query]), work, env, 30)
    except (OSError, RuntimeError, subprocess.SubprocessError):
        result = ""
    text = result.strip()[:6000]
    prompt = "\n\n<codegraph_context>\nHeuristic context from the PR checkout; verify every claim against the source.\n" + text + "\n</codegraph_context>\n" if text else ""
    return prompt, True
