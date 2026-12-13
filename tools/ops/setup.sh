#!/usr/bin/env bash
set -uo pipefail

SECRETS="${SECRETS:-/opt/pr-review-app/secrets}"
CLAUDE="${CLAUDE:-$HOME/.local/bin/claude}"
IFS=', ' read -ra repos <<<"${REPOS:-}"
unsaved=0
CHECKS=(
  "Pull requests: Read|1|pulls?per_page=1"
  "Contents: Read (diff download)|1|contents"
  "Issues: Read|0|issues?per_page=1"
  "Actions: Read (CI results)|0|actions/runs?per_page=1"
)

say() { printf '\n== %s\n' "$*"; }
have() { sudo test -s "$SECRETS/$1"; }
store() {
  local new="$SECRETS/.$1.new"
  if printf '%s' "$2" | sudo install -m 600 -o 10001 -g 10001 /dev/stdin "$new" && sudo mv -f "$new" "$SECRETS/$1" && have "$1"; then return 0; fi
  sudo rm -f "$new"
  echo "Could not write $SECRETS/$1: check that the folder exists, is writable and the disk is not full. The previous file, if any, is unchanged." >&2
  return 1
}
save() {
  until store "$1" "$2"; do
    read -rp "Try saving again? [Y/n] " a; [[ "$a" =~ ^[Nn] ]] && { unsaved=1; return 1; }
  done
  return 0
}
ask_replace() { have "$1" || return 0; read -rp "$1 is already set. Replace it? [y/N] " a; [[ "$a" =~ ^[Yy] ]]; }

sudo -v || exit 1
[ -x "$CLAUDE" ] || { echo "claude not found at $CLAUDE"; exit 1; }
[[ "$CLAUDE" == */* ]] && CLAUDE="$(realpath -s "$CLAUDE")"

say "1/3 Claude sign-in for the dashboard"
if ask_replace claude-oauth-token; then
  echo "Next, Claude prints a sign-in link. Open it, sign in, paste the code back here."
  echo "It then prints a long token. Copy it, you will paste it at the next prompt."
  read -rp "Press Enter to start " _
  (cd / && "$CLAUDE" setup-token)
  while true; do
    read -rsp $'\nPaste the token it printed (hidden): ' tok; echo
    tok="$(printf '%s' "$tok" | tr -d '[:space:]')"
    [ -n "$tok" ] || { echo "Nothing pasted."; continue; }
    tmp="$(mktemp -d)"
    out="$(cd "$tmp" && HOME="$tmp" CLAUDE_CODE_OAUTH_TOKEN="$tok" timeout 90 "$CLAUDE" -p "reply with the single word ok" --model haiku --setting-sources user --strict-mcp-config 2>&1)"; rc=$?
    rm -rf "$tmp"
    out="${out:0:300}"
    reply="$(printf '%s' "$out" | tr -d '[:space:][:punct:]' | tr '[:upper:]' '[:lower:]')"
    if [ "$rc" = 0 ] && [ "$reply" = ok ]; then
      if save claude-oauth-token "$tok"; then echo "Claude token works and is saved."; else echo "Claude token works but was NOT saved."; fi
      break
    fi
    echo "That token did not work: $out"
    read -rp "Try pasting again? [Y/n] " a; [[ "$a" =~ ^[Nn] ]] && break
  done
  unset tok
fi

say "2/3 GitHub token"
if ask_replace github-token; then
  while [ "${#repos[@]}" = 0 ]; do
    read -rp "Repositories the dashboard reviews (owner/name, separated by spaces or commas): " line || exit 1
    IFS=', ' read -ra repos <<<"$line"
  done
  for r in "${repos[@]}"; do [[ "$r" =~ ^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$ ]] || { echo "Not a repository name (owner/name): $r"; exit 1; }; done
  echo "Create it at https://github.com/settings/personal-access-tokens/new"
  echo "  Resource owner: the owner of those repositories. Repositories: only those."
  echo "  Required: Pull requests = Read and write, Contents = Read, Metadata = Read."
  echo "  Used by the default settings: Issues = Read and write, Commit statuses = Read and write, Actions = Read."
  echo "  Optional: Contents = Read and write, only to commit the learning data. The organisation may need to approve the token."
  while true; do
    read -rsp $'\nPaste the GitHub token (hidden): ' gt; echo
    gt="$(printf '%s' "$gt" | tr -d '[:space:]')"
    [ -n "$gt" ] || { echo "Nothing pasted."; continue; }
    ok=1
    for r in "${repos[@]}"; do
      for check in "${CHECKS[@]}"; do
        IFS='|' read -r label required path <<<"$check"
        code="$(curl -s -o /dev/null -w '%{http_code}' -H @- -H "Accept: application/vnd.github+json" "https://api.github.com/repos/$r/$path" <<<"Authorization: Bearer $gt")"
        echo "  $r, $label: HTTP $code"
        [ "$code" = 200 ] && continue
        if [ "$required" = 1 ]; then ok=0; else echo "  Warning: that permission is missing, so the feature that uses it will fail."; fi
      done
    done
    if [ "$ok" = 1 ]; then
      echo "Writing cannot be checked without changing something: on the token page, confirm that Pull requests, Issues and Commit statuses are Read and write."
      if save github-token "$gt"; then echo "GitHub token passed the read checks and is saved."; else echo "GitHub token passed the read checks but was NOT saved."; fi
      break
    fi
    echo "That token is missing a required permission on one of the repositories (401 = bad token, 403 = permission missing, 404 = repository not included or not approved)."
    read -rp "Try pasting again? [Y/n] " a; [[ "$a" =~ ^[Nn] ]] && break
  done
  unset gt
fi

say "3/3 Checking the dashboard service"
docker exec -u 10001 pr-review python -c '
import os, urllib.request
with open("/run/secrets/proxy-secret") as f:
    headers = {"X-Review-Proxy": f.read().strip(), "X-Auth-Request-Preferred-Username": "nomad"}
url = "http://127.0.0.1:" + os.environ.get("PORT", "8091") + "/review/api/state?refresh=1"
direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))
print(direct.open(urllib.request.Request(url, headers=headers), timeout=120).read().decode())
' | python3 -c '
import json, sys
d = json.load(sys.stdin)
print("tokens set:", d.get("configured"))
print("open pull requests:", len(d.get("prs", [])))
if d.get("error"):
    print("note:", d["error"])
'
echo
echo "Dashboard: https://review.example.com/review/"
[ "$unsaved" = 0 ] || { echo "A token could not be saved: fix the problem above and run this script again."; exit 1; }
