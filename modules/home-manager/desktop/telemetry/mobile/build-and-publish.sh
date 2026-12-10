#!/usr/bin/env bash
# Build telem-mobile APK remotely on ben-comms-hub (keeping laptop responsive),
# publish to /var/lib/telem-hub/telem-mobile.apk (served over Tailscale at /apk),
# and copy locally to ~/.local/share/telemetry/telem-mobile.apk.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REMOTE_HOST="${TELEM_HUB_SSH:-benadmin@100.110.207.124}"
SSH_KEY="${TELEM_HUB_SSH_KEY:-$HOME/.ssh/id_ed25519_voxi}"
SSH_OPTS=(-i "$SSH_KEY" -o StrictHostKeyChecking=accept-new -o ConnectTimeout=10)
LOCAL_OUT="${HOME}/.local/share/telemetry/telem-mobile.apk"

echo "[apk] syncing mobile source to ${REMOTE_HOST}:~/telem-mobile-build..."
ssh "${SSH_OPTS[@]}" "$REMOTE_HOST" 'mkdir -p ~/telem-mobile-build'
tar -C "$SCRIPT_DIR" --exclude='.gradle' --exclude='app/build' -cf - . \
  | ssh "${SSH_OPTS[@]}" "$REMOTE_HOST" 'rm -rf ~/telem-mobile-build/* && tar -C ~/telem-mobile-build -xf -'

echo "[apk] building debug APK on ${REMOTE_HOST}..."
ssh "${SSH_OPTS[@]}" "$REMOTE_HOST" 'set -euo pipefail
  export ANDROID_HOME=$HOME/android-sdk
  export JAVA_HOME=/usr/lib/jvm/java-17-openjdk-amd64
  cd ~/telem-mobile-build
  ~/tools/gradle-8.10.2/bin/gradle --no-daemon assembleDebug
  cp app/build/outputs/apk/debug/app-debug.apk /var/lib/telem-hub/telem-mobile.apk
  ls -lh /var/lib/telem-hub/telem-mobile.apk
'

mkdir -p "$(dirname "$LOCAL_OUT")"
scp "${SSH_OPTS[@]}" "${REMOTE_HOST}:/var/lib/telem-hub/telem-mobile.apk" "$LOCAL_OUT"
echo "[apk] saved locally: ${LOCAL_OUT}"
echo "[apk] Tailscale download page: https://ben-comms-hub.prairiedog-galaxy.ts.net:8785/apk?token=<your-hub-token>"
