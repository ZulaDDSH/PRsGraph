"""Runs the reviewer CLI as a throwaway unprivileged uid, so the operating system (not only the CLI's deny list) keeps it out of the other checkouts and the service's data.
`python /app/isolation.py` is the deterministic check (no model): it starts a probe as the reviewer uid and fails unless every forbidden access is refused. `deploy` is the check of tools/deploy.sh."""
import contextlib
import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

CAPS = {"CAP_CHOWN": 0, "CAP_KILL": 5, "CAP_SETGID": 6, "CAP_SETUID": 7}
MODES = ("auto", "required", "off")
SHARED = ("/var/tmp", "/dev/shm")
STATUS = "/proc/self/status"
NOT_PORTABLE = "the Claude login in the service home cannot be handed to an isolated reviewer (put a token from `claude setup-token` in secrets/claude-oauth-token, or, if Claude is not used, delete .claude/.credentials.json from the service home)"
LOCK = threading.Lock()
LEASES = {}
USED = set()
WARNED = set()


class Unavailable(RuntimeError):
    pass


def mode():
    value = os.environ.get("REVIEW_ISOLATION", "auto").strip().lower()
    return value if value in MODES else "required"


def on_linux():
    return os.name == "posix"


def uid_range():
    try:
        base, count = int(os.environ.get("REVIEWER_UID_BASE", "20000")), int(os.environ.get("REVIEWER_UID_COUNT", "256"))
    except ValueError:
        return None
    return range(base, base + count) if base >= 1000 and count >= 1 and base + count < 2**31 else None


def effective_caps():
    try:
        for line in Path(STATUS).read_text().splitlines():
            if line.startswith("CapEff:"):
                return int(line.split()[1], 16)
    except (OSError, ValueError, IndexError):
        pass
    return 0


def uncapped(cmd):
    """`cmd` for a child that keeps the service uid, so it does not inherit the service capabilities."""
    tool = shutil.which("setpriv") if on_linux() and effective_caps() else None
    return [tool, "--inh-caps=-all", "--ambient-caps=-all", "--no-new-privs", "--", *cmd] if tool else list(cmd)


def open_to_others(path):
    try:
        return bool(stat.S_IMODE(os.stat(path).st_mode) & 0o007)
    except OSError:
        return False


def missing():
    if not on_linux():
        return ["the server does not run on Linux"]
    caps = effective_caps()
    out = [f"{name} is not held by the server process" for name, bit in CAPS.items() if not caps >> bit & 1]
    if not shutil.which("setpriv"):
        out.append("setpriv (util-linux) is not installed")
    return out


def problems(layout):
    out = missing()
    if not on_linux():
        return out
    uids = uid_range()
    if uids is None:
        out.append("REVIEWER_UID_BASE and REVIEWER_UID_COUNT are not a valid uid range")
    elif os.geteuid() in uids:
        out.append("the service runs as a uid inside the reviewer uid range")
    data, checkouts = Path(layout["data"]), Path(layout["checkouts"])
    if checkouts == data or checkouts.is_relative_to(data):
        out.append(f"the checkouts are inside the service data folder {data} (set CHECKOUT_DIR to a separate volume)")
    out += [f"{path} is open to other users (chmod 700)" for path in [data, *map(Path, layout["private"])] if open_to_others(path)]
    secrets = Path(layout["secrets"])
    if open_to_others(secrets):
        out += [f"{secrets / p.name} is readable by other users (chmod 600)" for p in sorted(secrets.iterdir()) if p.is_file() and open_to_others(p)]
    binary = Path(layout["binary"])
    if binary.exists() and stat.S_IMODE(binary.stat().st_mode) & 0o005 != 0o005:
        out.append(f"{binary} is not readable and executable by other users")
    return out


def unavailable(portable, layout):
    return ("" if portable else NOT_PORTABLE) or "; ".join(problems(layout))


def no_checkout(token, signed_in, layout):
    """Why PR code must not be checked out: under `auto` it is only opened by a reviewer behind the OS boundary."""
    return unavailable(token or not signed_in, layout) if mode() == "auto" else ""


def prepare(layout, portable=True):
    if mode() == "off":
        print("reviewer isolation is OFF (REVIEW_ISOLATION=off): reviews run as the service user", flush=True)
        return
    if not missing():
        for path in [layout["data"], *layout["private"]]:
            try:
                os.chmod(path, 0o700)
            except OSError:
                pass
    found = problems(layout) + ([] if portable else [NOT_PORTABLE])
    if not found:
        uids = uid_range()
        print(f"reviewer isolation: ON, every review runs as its own uid from {uids[0]} to {uids[-1]} (REVIEW_ISOLATION={mode()})", flush=True)
        return
    effect = ("Claude reviews are REFUSED" if found == [NOT_PORTABLE] else "reviews are REFUSED") if mode() == "required" else "no PR code is checked out: reviews use the diff only, and the fix and explanation checks do not run"
    print(f"WARNING: reviewer isolation is NOT active, {effect}: " + "; ".join(found), flush=True)


def deploy_check(pr):
    global STATUS
    STATUS = "/proc/1/status"
    checkouts = True
    try:
        pr.verify_checkout_storage(pr.checkout_root())
    except (OSError, ValueError, AttributeError) as exc:
        checkouts = False
        print("checkout storage is not usable, so this server makes no checkouts:", exc)
    layout, portable = pr.isolation_layout(), pr.claude_portable()
    prepare(layout, portable)
    if mode() == "off" or (mode() == "auto" and not checkouts):
        return 0
    return 3 if problems(layout) or not portable else 0


def pids_of(uid):
    out = []
    for entry in os.scandir("/proc"):
        if not entry.name.isdigit():
            continue
        try:
            with open(f"/proc/{entry.name}/status") as handle:
                for line in handle:
                    if line.startswith("Uid:"):
                        if int(line.split()[1]) == uid:
                            out.append(int(entry.name))
                        break
        except (OSError, ValueError, IndexError):
            continue
    return out


def kill_uid(uid):
    for _ in range(3):
        pids = pids_of(uid)
        if not pids:
            return []
        for pid in pids:
            try:
                os.kill(pid, getattr(signal, "SIGKILL", 9))
            except OSError:
                pass
        time.sleep(0.05)
    return pids_of(uid)


def reclaim(path, folder_mode=0o700):
    if not on_linux():
        return
    pending = [path]
    while pending:
        path = pending.pop()
        try:
            os.lchown(path, os.geteuid(), os.getegid())
            if stat.S_ISDIR(os.lstat(path).st_mode):
                os.chmod(path, folder_mode)
                pending += [os.path.join(path, name) for name in os.listdir(path)]
        except OSError:
            continue


def remove_tree(path):
    reclaim(path)
    try:
        shutil.rmtree(path, ignore_errors=True)
    except RecursionError:
        print(f"WARNING: a folder is nested too deeply to remove and is left behind: {path}", flush=True)


def free_uid(top=False):
    uids = uid_range()
    for uid in reversed(uids) if top else uids:
        if uid not in USED:
            return uid
    raise Unavailable("every reviewer uid is in use")


def give(path, uid, write=False):
    path = Path(path)
    os.chmod(path.parent, 0o711)
    os.chmod(path, 0o1770 if write else 0o550)
    os.chown(path, os.geteuid(), uid)


def sweep(uid):
    """Removes what `uid` left in the world-writable folders; returns what is still there."""
    left = []
    for folder in (tempfile.gettempdir(), *SHARED):
        try:
            names = os.listdir(folder)
        except OSError:
            continue
        for path in (os.path.join(folder, name) for name in names):
            try:
                info = os.lstat(path)
            except OSError:
                continue
            if info.st_uid != uid:
                continue
            if stat.S_ISDIR(info.st_mode):
                remove_tree(path)
            else:
                reclaim(path)
                with contextlib.suppress(OSError):
                    os.unlink(path)
            if os.path.lexists(path):
                left.append(path)
    return left


def release(key, cwd, home):
    with LOCK:
        lease = LEASES[key]
        lease["n"] -= 1
        last = not lease["n"]
        stray = kill_uid(lease["uid"]) if last else []
        if home:
            remove_tree(home)
        if not last:
            return
        del LEASES[key]
        left = sweep(lease["uid"])
        if cwd:
            try:
                os.chown(cwd, os.geteuid(), os.getegid())
                os.chmod(cwd, 0o700)
            except OSError as exc:
                print("WARNING: could not take the checkout back from the reviewer uid:", exc, flush=True)
        if stray:
            print(f"WARNING: processes of reviewer uid {lease['uid']} survived SIGKILL, so the uid is retired until restart", flush=True)
        elif left:
            print(f"WARNING: files of reviewer uid {lease['uid']} could not be removed, so the uid is retired until restart: " + ", ".join(left), flush=True)
        else:
            USED.discard(lease["uid"])


class Box:
    def __init__(self, uid, home):
        self.uid, self.home = uid, home

    def wrap(self, cmd):
        return [shutil.which("setpriv"), f"--reuid={self.uid}", f"--regid={self.uid}", "--clear-groups", "--inh-caps=-all", "--ambient-caps=-all", "--no-new-privs", "--", *cmd]


@contextlib.contextmanager
def sandbox(cwd, portable, layout, write=False, top=False):
    """Yields a Box (wrap the command with box.wrap, set HOME and TMPDIR to box.home) or None when the review runs as the service user."""
    if mode() == "off":
        yield None
        return
    why = unavailable(portable, layout)
    if why:
        if mode() == "required":
            raise Unavailable("reviewer isolation is required (REVIEW_ISOLATION=required) but unavailable: " + why)
        if cwd:
            raise Unavailable("the checkout is not opened without reviewer isolation, which is unavailable: " + why)
        if why not in WARNED:
            WARNED.add(why)
            print("WARNING: a review runs WITHOUT OS isolation, as the service user: " + why, flush=True)
        yield None
        return
    key = str(cwd) if cwd else object()
    with LOCK:
        lease = LEASES.get(key)
        if lease is None:
            uid = free_uid(top)
            if cwd:
                give(cwd, uid, write)
            USED.add(uid)
            lease = LEASES[key] = {"uid": uid, "n": 0}
        lease["n"] += 1
    home = None
    try:
        home = tempfile.mkdtemp(prefix="review-home-")
        os.chmod(home, 0o710)
        os.chown(home, lease["uid"], os.getegid())
        yield Box(lease["uid"], home)
    finally:
        release(key, cwd, home)


PROBE = """
import json, os, sys
own, other, brain, secret, home, service, binary = sys.argv[1:8]
def ok(fn):
    try:
        fn()
        return True
    except OSError:
        return False
def read(path):
    open(path).read()
def write(path):
    open(os.path.join(path, "probe-write"), "w").close()
caps = [l for l in open("/proc/self/status") if l.startswith(("CapEff", "CapPrm", "CapAmb", "CapInh"))]
print(json.dumps({"uid": os.getuid(), "gids": os.getgroups(), "caps_empty": all(int(l.split()[1], 16) == 0 for l in caps),
                  "own file": ok(lambda: read(own + "/a.txt")), "other checkout file": ok(lambda: read(other + "/a.txt")),
                  "other checkout list": ok(lambda: os.listdir(other)), "other checkout write": ok(lambda: write(other)), "own checkout write": ok(lambda: write(own)),
                  "own checkout chmod": ok(lambda: os.chmod(own, 0o550)),
                  "brain file": ok(lambda: read(brain)), "secret file": ok(lambda: read(secret)), "service home list": ok(lambda: os.listdir(home)),
                  "regain service uid": ok(lambda: os.setuid(int(service))), "checkouts list": ok(lambda: os.listdir(os.path.dirname(own))),
                  "cli binary usable": os.access(binary, os.R_OK | os.X_OK)}))
"""
CAPS_PROBE = "print(all(int(l.split()[1], 16) == 0 for l in open('/proc/self/status') if l.startswith(('CapEff', 'CapPrm', 'CapAmb', 'CapInh'))))"
EXPECTED = {"own file": True, "other checkout file": False, "other checkout list": False, "other checkout write": False, "own checkout write": False, "own checkout chmod": False,
            "brain file": False, "secret file": False, "service home list": False, "regain service uid": False, "checkouts list": False, "cli binary usable": True, "caps_empty": True, "gids": []}


def selfcheck(layout):
    """0 when a probe running as the reviewer uid of one synthetic checkout can read that checkout and nothing else, 1 otherwise. Plants only made-up files and removes them."""
    if mode() == "off" or (found := problems(layout)):
        print("FAIL: reviewer isolation is not available: " + ("REVIEW_ISOLATION=off" if mode() == "off" else "; ".join(found)))
        return 1
    root, data = Path(layout["checkouts"]), Path(layout["data"])
    root.mkdir(parents=True, exist_ok=True)
    own, other = (Path(tempfile.mkdtemp(prefix="isolation-probe-", dir=root)) for _ in range(2))
    brain = data / "brain" / "isolation-probe" / "chunks.txt"
    secrets = [p for p in sorted(Path(layout["secrets"]).glob("*")) if p.is_file()]
    secret = secrets[0] if secrets else data / "isolation-probe-secret"
    code, brain_new = 1, not (data / "brain").exists()
    try:
        for folder in (own, other):
            (folder / "a.txt").write_text("synthetic checkout file")
        brain.parent.mkdir(parents=True, exist_ok=True)
        brain.write_text("synthetic index chunk")
        if not secrets:
            secret.write_text("synthetic secret")
        with sandbox(other, True, layout, top=True), sandbox(own, True, layout, top=True) as box:
            run = subprocess.run(box.wrap([sys.executable, "-c", PROBE, str(own), str(other), str(brain), str(secret), layout["private"][0], str(os.geteuid()), str(layout["binary"])]),
                                 capture_output=True, text=True, timeout=60, cwd=own, env={"PATH": os.environ.get("PATH", ""), "HOME": box.home})
            seen = json.loads(run.stdout.strip().splitlines()[-1]) if run.stdout.strip() else {"error": run.stderr[-300:]}
            seen_uid = seen.pop("uid", None)
        failed = [name for name, want in EXPECTED.items() if seen.get(name) != want]
        if run.returncode != 0:
            failed.append(f"probe exit code {run.returncode}")
        for name, want in EXPECTED.items():
            print(("PASS" if seen.get(name) == want else "FAIL"), name, "->", seen.get(name), "(expected", str(want) + ")")
        if seen_uid != box.uid:
            failed.append("uid")
        child = subprocess.run(uncapped([sys.executable, "-c", CAPS_PROBE]), capture_output=True, text=True, timeout=60)
        dropped = child.returncode == 0 and child.stdout.strip() == "True"
        print(("PASS" if dropped else "FAIL"), "service child without capabilities ->", dropped, "(expected True)")
        if not dropped:
            failed.append("service child capabilities")
        code = 1 if failed else 0
        print("reviewer isolation check:", "PASSED" if code == 0 else "FAILED: " + ", ".join(failed) + (" " + seen["error"] if "error" in seen else ""))
    finally:
        for path in (own, other, data / "brain" if brain_new else brain.parent):
            remove_tree(path)
        if not secrets:
            secret.unlink(missing_ok=True)
    return code


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import pr_review
    sys.exit(deploy_check(pr_review) if sys.argv[1:] == ["deploy"] else selfcheck(pr_review.isolation_layout()))
