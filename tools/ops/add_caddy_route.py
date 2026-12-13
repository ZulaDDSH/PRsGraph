import pathlib
import sys

caddy = pathlib.Path("/opt/forgejo/Caddyfile")
secret = pathlib.Path("/opt/pr-review-app/secrets/proxy-secret").read_text().strip()
text = caddy.read_text()
if "pr-review:8091" in text:
    sys.exit("route already present")
# route keeps this order: drop any login header the browser sent, then let oauth2-proxy set the real one. The dashboard decides who
# may see and change Settings from this header (SETTINGS_OWNERS), so it must never come from the browser.
block = (
    "\thandle /review* {\n"
    "\t\troute {\n"
    "\t\t\trequest_header -X-Auth-Request-Preferred-Username\n"
    "\t\t\tforward_auth oauth2-proxy:4180 {\n"
    "\t\t\t\turi /oauth2/auth\n"
    "\t\t\t\tcopy_headers X-Auth-Request-Preferred-Username\n"
    "\t\t\t\t@unauth status 401\n"
    "\t\t\t\thandle_response @unauth {\n"
    "\t\t\t\t\tredir * /oauth2/sign_in?rd={scheme}://{host}{uri} 302\n"
    "\t\t\t\t}\n"
    "\t\t\t}\n"
    "\t\t\treverse_proxy pr-review:8091 {\n"
    "\t\t\t\theader_up X-Review-Proxy " + secret + "\n"
    "\t\t\t}\n"
    "\t\t}\n"
    "\t}\n"
)
marker = "\thandle /oauth2/* {\n"
site = text.index("review.example.com {")
pos = text.index(marker, site)
caddy.write_text(text[:pos] + block + text[pos:])
print("route added before", marker.strip())
