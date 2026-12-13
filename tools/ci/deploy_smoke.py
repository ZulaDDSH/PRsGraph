#!/usr/bin/env python3
"""Pre-deploy / post-deploy self-regression smoke checker for PR-Review-System.

Usage:
  python3 tools/ci/deploy_smoke.py [--url http://127.0.0.1:8091]
"""
import argparse
import compileall
import json
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def check_python_compile():
    ok = compileall.compile_dir(str(ROOT / "app"), quiet=1)
    if not ok:
        raise RuntimeError("Python compileall failed in app/")
    print("[ok] python compileall (app/)")


def check_frontend_js():
    node = shutil.which("node")
    if not node:
        print("[skip] node not found; skipping JS syntax check")
        return
    js_files = sorted((ROOT / "app" / "frontend" / "scripts").glob("*.js"))
    for f in js_files:
        res = subprocess.run([node, "--check", str(f)], capture_output=True, text=True)
        if res.returncode != 0:
            raise RuntimeError(f"JS syntax error in {f.name}: {res.stderr.strip()}")
    print(f"[ok] node --check ({len(js_files)} frontend scripts)")


def check_self_regression_suite():
    res = subprocess.run(
        [sys.executable, "-m", "unittest", "test_self_regression"],
        cwd=str(ROOT / "app"),
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        raise RuntimeError(f"test_self_regression failed:\n{res.stdout}\n{res.stderr}")
    print("[ok] app/test_self_regression.py")


def check_live_url(base_url):
    url = base_url.rstrip("/") + "/review/api/state"
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as resp:
        if resp.status not in (200, 401, 403):
            raise RuntimeError(f"Unexpected HTTP status {resp.status} from {url}")
        if resp.status == 200:
            data = json.loads(resp.read().decode("utf-8"))
            if not isinstance(data, dict):
                raise RuntimeError("Unexpected non-dict JSON from /review/api/state")
    print(f"[ok] live endpoint reachable: {url} (HTTP {resp.status})")


def main():
    parser = argparse.ArgumentParser(description="PR-Review-System deploy smoke checker")
    parser.add_argument("--url", default="", help="Optional live base URL to probe")
    args = parser.parse_args()
    check_python_compile()
    check_frontend_js()
    check_self_regression_suite()
    if args.url:
        check_live_url(args.url)
    print("ALL DEPLOY SMOKE CHECKS PASSED")


if __name__ == "__main__":
    main()
