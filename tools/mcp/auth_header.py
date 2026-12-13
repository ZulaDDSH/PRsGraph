"""Prints the Authorization header for the PR review MCP server as JSON, using the GitHub token of the signed-in `gh` CLI.
Used as the `headersHelper` of .mcp.json: the token is asked for at each connection and is never stored in a file."""
import json
import os
import shutil
import subprocess
import sys
import urllib.parse

SERVER = ("https", "review.example.com")


def header(run=subprocess.run, which=shutil.which, env=os.environ):
    url = env.get("CLAUDE_CODE_MCP_SERVER_URL", "")
    if url and urllib.parse.urlsplit(url)[:2] != SERVER:
        raise SystemExit(f"refusing to send the GitHub token to {url}: this helper only signs in to {SERVER[0]}://{SERVER[1]}")
    gh = which("gh")
    if not gh:
        raise SystemExit("the GitHub CLI (gh) is not installed: install it from https://cli.github.com and run `gh auth login`")
    done = run([gh, "auth", "token"], capture_output=True, text=True, timeout=20)
    token = (done.stdout or "").strip()
    if done.returncode != 0 or not token:
        raise SystemExit("`gh auth token` gave no token: run `gh auth login` (and `gh auth refresh -s read:org` if the server answers 403)")
    return {"Authorization": "Bearer " + token}


if __name__ == "__main__":
    sys.stdout.write(json.dumps(header()))
