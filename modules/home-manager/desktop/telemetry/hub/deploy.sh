#!/usr/bin/env bash
# Deploy telem-hub to ben-comms-hub (100.110.207.124), generate bearer token if missing,
# expose tailnet-only HTTPS on :8785, and copy the runtime token to ~/.config/telemetry/hub-token.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REMOTE_HOST="${TELEM_HUB_SSH:-benadmin@100.110.207.124}"
SSH_KEY="${TELEM_HUB_SSH_KEY:-$HOME/.ssh/id_ed25519_voxi}"
SSH_OPTS=(-i "$SSH_KEY" -o StrictHostKeyChecking=accept-new -o ConnectTimeout=10)
LOCAL_TOKEN_FILE="${HOME}/.config/telemetry/hub-token"

echo "[deploy] preparing remote directories on ${REMOTE_HOST}..."
ssh "${SSH_OPTS[@]}" "$REMOTE_HOST" '
  sudo mkdir -p /opt/telem-hub /var/lib/telem-hub /etc/telem-hub
  sudo chown -R benadmin:benadmin /opt/telem-hub /var/lib/telem-hub /etc/telem-hub
  sudo chmod 700 /etc/telem-hub
  if [ ! -f /etc/telem-hub/token ]; then
    python3 -c "import secrets; print(secrets.token_urlsafe(32))" > /etc/telem-hub/token
    chmod 600 /etc/telem-hub/token
  fi
'

echo "[deploy] copying hub code and systemd unit..."
scp "${SSH_OPTS[@]}" \
  "${SCRIPT_DIR}/venues.py" \
  "${SCRIPT_DIR}/pk_summary.py" \
  "${SCRIPT_DIR}/wake_guard.py" \
  "${SCRIPT_DIR}/wake_agent_cli.py" \
  "${SCRIPT_DIR}/appeal_judge.py" \
  "${SCRIPT_DIR}/server.py" \
  "${REMOTE_HOST}:/opt/telem-hub/"

scp "${SSH_OPTS[@]}" \
  "${SCRIPT_DIR}/telem-hub.service" \
  "${REMOTE_HOST}:/tmp/telem-hub.service"

echo "[deploy] installing systemd service and Tailscale HTTPS serve on :8785..."
ssh "${SSH_OPTS[@]}" "$REMOTE_HOST" '
  sudo mv /tmp/telem-hub.service /etc/systemd/system/telem-hub.service
  sudo chown root:root /etc/systemd/system/telem-hub.service
  sudo chmod 644 /etc/systemd/system/telem-hub.service
  sudo systemctl daemon-reload
  sudo systemctl enable --now telem-hub.service
  sudo systemctl restart telem-hub.service
  sudo tailscale serve --bg --https=8785 http://127.0.0.1:8785
  sudo tailscale funnel --bg --https=8443 http://127.0.0.1:8786 || true
'

echo "[deploy] syncing runtime token to ${LOCAL_TOKEN_FILE}..."
mkdir -p "$(dirname "$LOCAL_TOKEN_FILE")"
ssh "${SSH_OPTS[@]}" "$REMOTE_HOST" 'cat /etc/telem-hub/token' > "$LOCAL_TOKEN_FILE"
chmod 600 "$LOCAL_TOKEN_FILE"

TOKEN="$(cat "$LOCAL_TOKEN_FILE")"
echo "[deploy] verifying HTTPS health endpoint..."
curl -fsS -H "Authorization: Bearer ${TOKEN}" "https://ben-comms-hub.prairiedog-galaxy.ts.net:8785/api/v1/health"
echo
echo "[deploy] done."
