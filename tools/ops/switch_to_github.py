import pathlib
import shutil
import sys

client_id = sys.argv[1]
secret = sys.stdin.read().strip()
if not secret or not client_id:
    sys.exit("client id and secret are required")

env = pathlib.Path("/opt/forgejo/oauth2-proxy.env")
shutil.copy2(env, "/opt/forgejo/oauth2-proxy.env.bak-pre-github")
drop = {"PROVIDER", "OIDC_ISSUER_URL", "CLIENT_ID", "CLIENT_SECRET", "SCOPE", "OIDC_GROUPS_CLAIM", "ALLOWED_GROUPS",
        "INSECURE_OIDC_ALLOW_UNVERIFIED_EMAIL", "GITHUB_ORG", "GITHUB_TEAM"}
keep = [line for line in env.read_text().splitlines() if line.strip() and line.split("=", 1)[0].removeprefix("OAUTH2_PROXY_") not in drop]
keep += [
    "OAUTH2_PROXY_PROVIDER=github",
    "OAUTH2_PROXY_CLIENT_ID=" + client_id,
    "OAUTH2_PROXY_CLIENT_SECRET=" + secret,
    "OAUTH2_PROXY_GITHUB_ORG=example-org",
    "OAUTH2_PROXY_GITHUB_TEAM=dev-team",
    "OAUTH2_PROXY_SCOPE=user:email read:org",
]
env.write_text("\n".join(keep) + "\n")
env.chmod(0o600)
print("env rewritten; kept", len(keep) - 6, "existing settings; backup oauth2-proxy.env.bak-pre-github")
