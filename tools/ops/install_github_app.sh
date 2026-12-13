#!/usr/bin/env bash
# Installs the GitHub App credentials the dashboard uses instead of the personal token (see "GitHub App identity" in the README).
# Usage: install_github_app.sh <app-id> <private-key.pem> [installation-id]
# The key file is read, checked with openssl and copied; nothing is printed except file names. Delete the downloaded .pem afterwards.
set -euo pipefail

SECRETS="${SECRETS:-/opt/pr-review-app/secrets}"
APP_ID="${1:-}"
KEY="${2:-}"
INSTALL_ID="${3:-}"

[[ "$APP_ID" =~ ^[0-9]+$ ]] || { echo "usage: $0 <numeric app id> <private-key.pem> [installation id]"; exit 1; }
[ -r "$KEY" ] || { echo "cannot read $KEY"; exit 1; }
[ -z "$INSTALL_ID" ] || [[ "$INSTALL_ID" =~ ^[0-9]+$ ]] || { echo "installation id must be a number"; exit 1; }
openssl rsa -in "$KEY" -check -noout >/dev/null 2>&1 || { echo "$KEY is not an unencrypted RSA private key"; exit 1; }

sudo -v
put() { printf '%s' "$2" | sudo install -m 600 -o 10001 -g 10001 /dev/stdin "$SECRETS/$1"; }
put github-app-id "$APP_ID"
sudo install -m 600 -o 10001 -g 10001 "$KEY" "$SECRETS/github-app-key"
[ -z "$INSTALL_ID" ] || put github-app-installation-id "$INSTALL_ID"
echo "stored github-app-id, github-app-key${INSTALL_ID:+, github-app-installation-id} in $SECRETS"
echo "Restart the container (docker compose restart pr-review) and look for 'github identity: app <slug> (installation N)' in its log,"
echo "or open /review/api/github-identity as a settings owner."
