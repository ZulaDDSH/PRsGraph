#!/bin/sh
# Deploy origin/main's app/ to the review server: back up, copy, restart, check the logs and that every file matches. Usage: tools/deploy.sh [label]
set -eu
LABEL="${1:-manual}"
KEY="${DEPLOY_KEY:-$HOME/.ssh/id_ed25519}"
HOST="${DEPLOY_HOST:-user@your-server.example.com}"
DIR="${DEPLOY_DIR:-/opt/pr-review-app}"
git fetch -q origin
SRC=$(mktemp -d)
trap 'rm -rf "$SRC"' EXIT
git archive origin/main app | tar -x -C "$SRC"
STAMP=$(date +%Y%m%d-%H%M%S)
# runs on the server, with the app tarball on stdin
REMOTE=$(cat <<'EOF'
set -eu
cd "$DIR"
exec 9<app
flock -n 9 || { echo "another deploy is running; nothing was changed" >&2; exit 1; }
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
mkdir "$work/new"
tar xzf - -C "$work/new"
new="$work/new/app"
[ -f "$new/pr_review.py" ] || { echo "the upload has no app; nothing was changed" >&2; exit 1; }
if [ -f "$new/isolation.py" ] && [ "$SKIP_CHECK" != 1 ]; then
  rc=0
  tar -C "$new" -cf - . | sudo -n docker exec -i -u 10001:10001 pr-review sh -c 'd=$(mktemp -d) || exit 1; tar -xf - -C "$d" && python "$d/isolation.py" deploy; r=$?; rm -rf "$d"; exit $r' || rc=$?
  case $rc in
    0) ;;
    3) echo "reviewer isolation is not ready on this server, so the new code would review from the diff only or refuse reviews; nothing was changed. Do the steps under 'Reviewer isolation' in README.md, or set DEPLOY_SKIP_ISOLATION_CHECK=1 to deploy anyway." >&2; exit 1 ;;
    *) echo "the reviewer isolation check could not run (exit $rc); nothing was changed. Check that the pr-review container is up and that this login may run 'sudo -n docker exec', or set DEPLOY_SKIP_ISOLATION_CHECK=1 to deploy without it." >&2; exit 1 ;;
  esac
fi
sudo -n tar czf "app-backup-$NAME.tgz" app
(cd "$new" && find . -type f) | while read -r f; do mkdir -p "app/$(dirname "$f")"; cp "$new/$f" "app/$f"; done
(cd app && find . -type f ! -name 'test_*' ! -path '*/__pycache__/*') | while read -r f; do [ -f "$new/$f" ] || rm -f "app/$f"; done
sudo -n docker compose restart pr-review >/dev/null 2>&1 || { echo "restart failed; the new files are in place but not running" >&2; exit 1; }
sleep 15
echo traceback lines: $(sudo -n docker logs --tail 40 pr-review 2>&1 | grep -ci traceback)
(cd "$new" && find . -type f -exec sha256sum {} + | sort -k2) > "$work/new.sum"
(cd app && find . -type f ! -name 'test_*' ! -path '*/__pycache__/*' -exec sha256sum {} + | sort -k2) > "$work/live.sum"
diff "$work/new.sum" "$work/live.sum" >/dev/null && echo all files match || echo FILES DIFFER
sudo -n docker ps --filter 'name=^pr-review$' --format '{{.Status}}'
EOF
)
tar -C "$SRC" --exclude=__pycache__ --exclude='test_*.py' -czf - app |
  ssh -i "$KEY" "$HOST" "DIR='$DIR' NAME='$STAMP-$LABEL' SKIP_CHECK='${DEPLOY_SKIP_ISOLATION_CHECK:-0}'
$REMOTE"
