"""Repository checks that run in CI next to pyflakes and the unit tests. Run from the repository root: python3 tools/ci/checks.py
The size cap only warns; secrets and page script syntax fail the build."""
import configparser
import glob
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
MAX_LINES = 2500
FORK_GUARD = "head.repo.full_name == github.repository"
SECRETS = (
    ("GitHub token", re.compile(r"gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,}")),
    ("Anthropic key", re.compile(r"sk-ant-[A-Za-z0-9_-]{20,}")),
    ("private key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("AWS key id", re.compile(r"AKIA[0-9A-Z]{16}")),
)


def size_cap(root=ROOT, limit=MAX_LINES):
    """Source files over the line limit (Python sources only; test files are exempt)."""
    bad = []
    for path in sorted(pathlib.Path(root).glob("app/*.py")) + sorted(pathlib.Path(root).glob("tools/**/*.py")):
        if path.name.startswith("test_"):
            continue
        n = len(path.read_text(encoding="utf-8").splitlines())
        if n > limit:
            bad.append(f"{path.relative_to(root).as_posix()} has {n} lines, the limit is {limit}")
    return bad


def tracked_files(root=ROOT):
    out = subprocess.run(["git", "ls-files", "-z"], cwd=root, capture_output=True, check=True).stdout
    return [pathlib.Path(root) / p for p in out.decode().split("\0") if p]


def secrets(root=ROOT, files=None):
    """Token-shaped strings in tracked files. The examples in the repo use obvious placeholders, which do not match."""
    bad = []
    for path in files if files is not None else tracked_files(root):
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for kind, pattern in SECRETS:
            for match in pattern.finditer(text):
                bad.append(f"{path.relative_to(root).as_posix()}:{text.count(chr(10), 0, match.start()) + 1}: looks like a secret ({kind})")
    return bad


def workflows(root=ROOT):
    """Workflow jobs that can run on the persistent self-hosted runner for a pull request, but do not skip pull requests from forks (their code
    would run as the runner user, with the runner's reusable credentials and shared work volume), and any pull_request_target trigger there."""
    bad = []
    for path in sorted(pathlib.Path(root).glob(".github/workflows/*.y*ml")):
        text = path.read_text(encoding="utf-8")
        name = path.relative_to(root).as_posix()
        head, _, jobs = text.partition("\njobs:")
        if "pull_request" not in head:
            continue
        for block in re.split(r"\n(?=  [\w-]+:[ \t\r]*\n)", jobs):
            job = block.strip().split(":", 1)[0]
            runs_on = re.search(r"^    runs-on:(.*(?:\r?\n {6}-.*)*)", block, re.M)
            if not runs_on or "self-hosted" not in runs_on.group(1):
                continue
            if "pull_request_target" in head:
                bad.append(f"{name}: job {job} runs on a self-hosted runner and the workflow uses pull_request_target")
            elif not re.search(r"^    if:.*" + re.escape(FORK_GUARD), block, re.M):
                bad.append(f"{name}: job {job} runs on a self-hosted runner without the fork guard (if: {FORK_GUARD})")
    return bad


def pinned_actions(root=ROOT):
    """Actions from another repository must be named by commit: a tag can be moved to other code that then runs on the self-hosted runners."""
    bad, folder = [], pathlib.Path(root)
    for path in sorted([*folder.glob(".github/workflows/*.y*ml"), *folder.glob(".github/actions/**/*.y*ml")]):
        text = re.sub(r"(?m)^[ \t]*#.*", "", path.read_text(encoding="utf-8"))
        for _, used in re.findall(r"""(?m)(?:^[ \t]*(?:-[ \t]+)*|[\[{,][ \t]*)(["']?)uses\1[ \t]*:\s*["']?([^\s"'#,{}\[\]]+)""", text):
            if not used.startswith("./") and not re.search(r"@(?:[0-9a-f]{40}|sha256:[0-9a-f]{64})$", used):
                bad.append(f"{path.relative_to(root).as_posix()}: {used} is not pinned to a commit")
    return bad


def claude_pin(root=ROOT):
    """The Claude Code version the image installs: claude-code.version holds one x.y.z, and the Dockerfile installs exactly that version and
    checks it."""
    root = pathlib.Path(root)
    try:
        version = (root / "claude-code.version").read_text(encoding="utf-8").strip()
        dockerfile = (root / "Dockerfile").read_text(encoding="utf-8")
    except OSError as exc:
        return [f"{exc.filename}: {exc.strerror}"]
    bad = [] if re.fullmatch(r"\d+\.\d+\.\d+", version) else [f"claude-code.version must hold one x.y.z version, not {version[:30]!r}"]
    if not re.search(r'install\.sh \| bash -s "\$version"', dockerfile) or "claude --version" not in dockerfile:
        bad.append("Dockerfile must install Claude Code with the pinned version and check the installed version")
    return bad


CONTEXTS = (".", "deploy/gh-runner")


def docker_context(root=ROOT, contexts=CONTEXTS):
    """Build contexts that send more than the Dockerfile and what it copies: each .dockerignore must start with `*` and may only re-include
    the Dockerfile and the sources of its COPY and ADD lines, so .env files, secrets and .git never reach the builder."""
    root, bad = pathlib.Path(root), []
    for context in contexts:
        folder, name = root / context, f"{context}/.dockerignore".removeprefix("./")
        try:
            rules = [line.strip() for line in (folder / ".dockerignore").read_text(encoding="utf-8").splitlines()]
            dockerfile = (folder / "Dockerfile").read_text(encoding="utf-8")
        except OSError as exc:
            bad.append(f"{exc.filename}: {exc.strerror}")
            continue
        rules = [r for r in rules if r and not r.startswith("#")]
        if not rules or rules[0] != "*":
            bad.append(f"{name} must start with * so that only listed files are sent")
        copied = {"Dockerfile", ".dockerignore"}
        for line in dockerfile.splitlines():
            words = [w for w in line.split() if not w.startswith("--")]
            if words and words[0].upper() in ("COPY", "ADD") and "--from" not in line:
                copied.update(w.strip("/").split("/")[0] for w in words[1:-1])
        allowed = {r[1:].strip("/") for r in rules if r.startswith("!")}
        bad += [f"{name} re-includes {w}, which the Dockerfile does not copy" for w in sorted(allowed - copied)]
        bad += [f"{name} does not re-include {w}, which the Dockerfile copies" for w in sorted(copied - allowed - {".dockerignore"})]
    return bad


TUNED = ("REVIEW_WORKERS", "CLAUDE_SLOTS", "REVIEW_PART_WORKERS", "OPENCODE_CALLS", "OPENCODE_EXPLORE_TIMEOUT")


def compose_env(root=ROOT, names=TUNED):
    """The server settings an operator tunes in `.env` reach the container: the compose file passes each one through with the default the server uses."""
    root, bad = pathlib.Path(root), []
    try:
        compose = (root / "docker-compose.yml").read_text(encoding="utf-8")
        source = "\n".join(path.read_text(encoding="utf-8") for path in sorted(root.glob("app/*.py")) if not path.name.startswith("test_"))
    except OSError as exc:
        return [f"{exc.filename}: {exc.strerror}"]
    for name in names:
        server = re.search(r"environ\.get\(\"" + name + r"\", \"(\d+)\"\)", source)
        passed = re.search(r"^\s+" + name + r": \$\{" + name + r":-(\d+)\}\s*$", compose, re.M)
        if not server:
            bad.append(f"{name} is not read by the server (update TUNED in tools/ci/checks.py)")
        elif not passed:
            bad.append(f"docker-compose.yml does not pass {name} through as ${{{name}:-{server.group(1)}}}")
        elif passed.group(1) != server.group(1):
            bad.append(f"docker-compose.yml defaults {name} to {passed.group(1)}, the server to {server.group(1)}")
    return bad


def coverage_scope(root=ROOT):
    """The coverage settings measure the whole application folder (`source`), so a module no test imports is reported at 0% instead of missing."""
    config = configparser.ConfigParser()
    config.read(pathlib.Path(root) / ".coveragerc", encoding="utf-8")
    bad = [] if config.get("run", "source", fallback="").strip() else [".coveragerc [run] must set source so that unimported modules are reported"]
    workflow = (pathlib.Path(root) / ".github" / "workflows" / "test.yml").read_text(encoding="utf-8")
    if "working-directory: app" not in workflow or "--rcfile=../.coveragerc" not in workflow:
        bad.append("test.yml must run coverage from app/ with --rcfile=../.coveragerc (source is relative to that folder)")
    return bad


def find_node():
    return shutil.which("node") or next(iter(sorted(glob.glob("/home/runner/externals/node*/bin/node"))), None)


def js_syntax(root=ROOT):
    """Syntax errors in the assembled dashboard scripts."""
    template = pathlib.Path(root) / "app" / "page.html"
    rendered = subprocess.run([sys.executable, str(ROOT / "app" / "dashboard.py"), str(template)], capture_output=True)
    if rendered.returncode:
        detail = rendered.stderr.decode("utf-8", errors="replace").strip().splitlines()
        return ["could not assemble app/page.html: " + (detail[-1] if detail else "unknown error")]
    page = rendered.stdout.decode("utf-8")
    node = find_node()
    if not node:
        return ["node was not found, cannot check app/page.html"]
    bad = []
    with tempfile.TemporaryDirectory() as tmp:
        for i, body in enumerate(re.findall(r"<script>(.*?)</script>", page, re.S)):
            path = pathlib.Path(tmp) / f"script{i}.js"
            path.write_text(body, encoding="utf-8")
            run = subprocess.run([node, "--check", str(path)], capture_output=True, text=True)
            if run.returncode:
                bad.append(f"app/page.html script {i}: " + run.stderr.strip().splitlines()[-1][:200])
    return bad


def main():
    failed = 0
    for name, check, blocking in (("size cap", size_cap, False), ("secrets", secrets, True), ("workflow trust", workflows, True), ("pinned actions", pinned_actions, True), ("Claude Code pin", claude_pin, True),
                                    ("Docker contexts", docker_context, True), ("compose environment", compose_env, True), ("coverage scope", coverage_scope, True), ("page script syntax", js_syntax, True)):
        problems = check()
        print(("FAIL " if problems and blocking else "WARN " if problems else "ok   ") + name)
        for p in problems:
            print("   ", p)
        failed += bool(problems) and blocking
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

