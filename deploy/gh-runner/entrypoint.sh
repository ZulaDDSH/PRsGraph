#!/bin/bash
# Registers once (RUNNER_URL + RUNNER_TOKEN), keeps the registration in /state, then runs jobs.
# The saved registration is the three files in KEEP; .runner is written last, so it only exists next to the other two.
# RUNNER_REREGISTER=1 with a fresh RUNNER_TOKEN replaces a complete saved registration.
set -e
cd "${RUNNER_HOME:-/home/runner}"
STATE="${STATE_DIR:-/state}"
KEEP=".credentials .credentials_rsaparams .runner"

missing() {
  local f out=""
  for f in $KEEP; do [ -s "$STATE/$f" ] || out="$out $f"; done
  echo "${out# }"
}

save() {
  local f
  rm -f "$STATE"/.*.new "$STATE/.runner"
  for f in $KEEP; do
    cp -p "$f" "$STATE/$f.new" && mv -f "$STATE/$f.new" "$STATE/$f" || {
      rm -f "$STATE/$f.new"
      echo "pr-review-gh-runner: could not save $f to $STATE (disk full or not writable?). The registration is not saved; fix this and restart with a fresh RUNNER_TOKEN." >&2
      return 1
    }
  done
}

register() {
  : "${RUNNER_URL:?set RUNNER_URL}" "${RUNNER_TOKEN:?set RUNNER_TOKEN}"
  rm -f $KEEP
  ./config.sh --unattended --url "$RUNNER_URL" --token "$RUNNER_TOKEN" --name "${RUNNER_NAME:-pr-review-vps}" \
    --labels "${RUNNER_LABELS:-pr-review-vps}" --work /home/runner/_work --replace
  save
}

gone="$(missing)"
if [ "${RUNNER_REREGISTER:-}" = 1 ]; then
  register
elif [ -z "$gone" ]; then
  for f in $KEEP; do cp -p "$STATE/$f" "$f"; done
elif [ "$gone" = "$KEEP" ] || [ -n "${RUNNER_TOKEN:-}" ]; then
  [ "$gone" = "$KEEP" ] || echo "pr-review-gh-runner: the saved registration in $STATE is incomplete (missing: $gone); registering again." >&2
  register
else
  echo "pr-review-gh-runner: the saved registration in $STATE is incomplete (missing: $gone). Put RUNNER_URL and a fresh RUNNER_TOKEN in .env and restart the container to register again." >&2
  exit 1
fi
unset RUNNER_TOKEN
exec ./run.sh
