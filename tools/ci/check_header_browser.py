import gzip
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

APP = Path("/app") if sys.argv[1:] == ["--serve"] else Path(__file__).resolve().parents[2] / "app"
sys.path.insert(0, str(APP))

PROBE = """<script>
console.log("ci-probe: parsed");
document.addEventListener("DOMContentLoaded", () => console.log("ci-probe: DOMContentLoaded"));
window.addEventListener("load", () => console.log("ci-probe: load"));
window.addEventListener("load", () => {
  const mark = document.querySelector(".identity-mark"), svg = mark && mark.querySelector("svg"), path = svg && svg.querySelector("path");
  const rect = svg && svg.getBoundingClientRect(), shape = path && path.getBBox(), style = path && getComputedStyle(path), outer = mark && getComputedStyle(mark);
  const visible = node => { let opacity = 1; for (let n = node; n; n = n.parentElement) { const s = getComputedStyle(n); if (s.visibility !== "visible" || s.display === "none" || s.filter !== "none") return false; opacity *= Number(s.opacity); } return opacity >= 0.1; };
  const channels = value => (value.match(/[\\d.]+/g) || []).slice(0, 3).map(Number);
  const fill = style ? channels(style.fill) : [], background = outer ? channels(outer.backgroundColor) : [];
  const contrast = fill.length === 3 && background.length === 3 && Math.hypot(...fill.map((v, i) => v - background[i])) > 30;
  const ok = rect && rect.width > 0 && rect.height > 0 && shape && shape.width > 0 && shape.height > 0 && style.fill !== "none" &&
    rect.right > 0 && rect.bottom > 0 && rect.left < innerWidth && rect.top < innerHeight && Number(style.fillOpacity) >= 0.1 && contrast && visible(path);
  document.documentElement.setAttribute("data-ci-icon-debug", JSON.stringify({ rect: rect && [rect.width, rect.height, rect.left, rect.top],
    shape: shape && [shape.width, shape.height], fill: style && style.fill, fillOpacity: style && style.fillOpacity,
    background: outer && outer.backgroundColor, contrast, visible: path && visible(path) }));
  document.documentElement.setAttribute("data-ci-icon-rendered", ok ? "yes" : "no");
  console.log("ci-probe: icon " + (ok ? "yes" : "no"));
});
</script>"""


def browser():
    roots = [os.environ.get("PROGRAMFILES", ""), os.environ.get("PROGRAMFILES(X86)", ""), os.environ.get("LOCALAPPDATA", "")]
    choices = [shutil.which(name) for name in ("msedge", "chrome", "microsoft-edge", "google-chrome", "chromium", "chromium-browser")]
    choices += [str(Path(root) / vendor / "Application" / executable) for root in roots if root
                for vendor, executable in (("Microsoft/Edge", "msedge.exe"), ("Google/Chrome", "chrome.exe"))]
    return next((path for path in choices if path and Path(path).is_file()), None)


def server_for(tmp, host="127.0.0.1", port=0):
    os.environ.update(DATA_DIR=tmp, REPOS="o/a", REVIEW_ISOLATION="off")
    import pr_review as pr

    if pr.PAGE.count("</body>") != 1:
        raise RuntimeError("dashboard body could not be instrumented")
    pr.PAGE = pr.PAGE.replace("</body>", PROBE + "</body>")
    pr.CSP = pr.security_policy(pr.PAGE)
    pr.PAGE_GZ = gzip.compress(pr.PAGE.encode("utf-8"))
    pr.PAGE_TAG = hashlib.sha256(pr.PAGE.encode()).hexdigest()[:32]

    class BrowserHandler(pr.Handler):
        def trusted(self):
            return True

        def get(self):
            if self.path.partition("?")[0] not in ("/review", "/review/"):
                return self.reply(404, {"error": "not found"})
            return super().get()

        def do_POST(self):
            self.reply(405, {"error": "not allowed"})

        def do_DELETE(self):
            self.reply(405, {"error": "not allowed"})

    return ThreadingHTTPServer((host, port), BrowserHandler)


def main():
    if sys.argv[1:] == ["--serve"]:
        with tempfile.TemporaryDirectory(prefix="pr-review-csp-") as tmp:
            server_for(tmp, "0.0.0.0", 8765).serve_forever()
        return
    executable = browser()
    if not executable:
        raise RuntimeError("Microsoft Edge, Google Chrome or Chromium is required for the browser CSP check")
    with tempfile.TemporaryDirectory(prefix="pr-review-csp-") as tmp:
        server = server_for(tmp)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        url = f"http://127.0.0.1:{server.server_port}/review/?demo=1"
        try:
            with urllib.request.urlopen(url, timeout=10) as response:
                policy = response.headers.get("Content-Security-Policy", "")
                directives = [item.strip().lower() for item in policy.split(";") if item.strip()]
                if response.status != 200 or "default-src 'none'" not in directives or any(item.split()[0] == "img-src" and item != "img-src 'self'" for item in directives):
                    raise RuntimeError("the dashboard response did not carry its restrictive CSP")
            result = subprocess.run([executable, "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
                                     "--user-data-dir=" + str(Path(tmp) / "browser"), "--virtual-time-budget=5000", "--dump-dom", url],
                                    capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=45)
            if result.returncode or 'data-ci-icon-rendered="yes"' not in result.stdout:
                raise RuntimeError("the dashboard icon was not rendered under the served CSP: " + result.stderr[-2000:])
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=10)
    print("Dashboard icon rendered under the HTTP response CSP.")


if __name__ == "__main__":
    main()
