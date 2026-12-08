#!/usr/bin/env bash
# Copy the production config to the server and (re)start the stack.
# Usage, from the repo root: deploy/deploy.sh <server-ip>
set -euo pipefail

HOST="${1:?usage: deploy/deploy.sh <server-ip>}"
ENV_FILE="deploy/.env.production"
[ -f "$ENV_FILE" ] || { echo "Missing $ENV_FILE: copy deploy/.env.production.example and fill it in." >&2; exit 1; }
[ -f semgrep_rules/default.yml ] || { echo "Missing semgrep_rules/default.yml (see CLAUDE.md)." >&2; exit 1; }
KEY_FILE="deploy/github-app.pem"
[ -f "$KEY_FILE" ] || { echo "Missing $KEY_FILE: the GitHub App's private key." >&2; exit 1; }

REMOTE="ubuntu@$HOST"
SSH_OPTS=(-o StrictHostKeyChecking=accept-new)

echo "Waiting for first-boot setup (Docker, swap) to finish..."
ssh "${SSH_OPTS[@]}" "$REMOTE" 'cloud-init status --wait >/dev/null && mkdir -p /opt/reviewer/semgrep_rules'

scp "${SSH_OPTS[@]}" deploy/docker-compose.prod.yml "$REMOTE:/opt/reviewer/docker-compose.yml"
scp "${SSH_OPTS[@]}" deploy/Caddyfile "$REMOTE:/opt/reviewer/Caddyfile"
scp "${SSH_OPTS[@]}" semgrep_rules/default.yml "$REMOTE:/opt/reviewer/semgrep_rules/default.yml"
scp "${SSH_OPTS[@]}" "$ENV_FILE" "$REMOTE:/opt/reviewer/.env"
# Via /tmp: the installed key is owned by the container user, so a second scp could not overwrite it.
scp "${SSH_OPTS[@]}" "$KEY_FILE" "$REMOTE:/tmp/github-app.pem"

ssh "${SSH_OPTS[@]}" "$REMOTE" \
  'chmod 600 /opt/reviewer/.env && sudo install -o 10001 -g 10001 -m 400 /tmp/github-app.pem /opt/reviewer/github-app.pem && rm /tmp/github-app.pem && cd /opt/reviewer && docker compose pull && docker compose up -d && docker compose ps'
