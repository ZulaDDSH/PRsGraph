"""Assemble the dashboard from repository-owned frontend files at startup."""

import base64
import hashlib
import re
import sys
from pathlib import Path

TEMPLATE = Path(__file__).with_name("page.html")
INCLUDE = re.compile(r"^<!-- include: (.+) -->\n", re.MULTILINE)
PART = re.compile(r"(?:views/[\w-]+\.html|styles/[\w-]+\.css|scripts/[\w-]+\.js)", re.ASCII)
SCRIPT = re.compile(r"<script>(.*?)</script>", re.S)


def render_dashboard(template=TEMPLATE):
    frontend = template.parent / "frontend"

    def include(match):
        name = match[1]
        if not PART.fullmatch(name):
            raise ValueError(f"Invalid dashboard include: {name}")
        return (frontend / name).read_text(encoding="utf-8")

    page = INCLUDE.sub(include, template.read_text(encoding="utf-8"))
    if "{{garden_icon}}" in page:
        icon = (frontend / "assets" / "garden-icon.svg").read_text(encoding="utf-8")
        page = page.replace("{{garden_icon}}", icon.strip())
    return page


def security_policy(page):
    hashes = " ".join("'sha256-" + base64.b64encode(hashlib.sha256(body.encode("utf-8")).digest()).decode() + "'" for body in SCRIPT.findall(page))
    return f"default-src 'none'; script-src 'self' {hashes}; style-src 'unsafe-inline'; img-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"


if __name__ == "__main__":
    template = Path(sys.argv[1]) if len(sys.argv) > 1 else TEMPLATE
    sys.stdout.buffer.write(render_dashboard(template).encode("utf-8"))
