#!/usr/bin/env bash
# Build a signed release APK for com.ben.telem remotely on ben-comms-hub
# and publish it to the existing private F-Droid repo on XiaServer
# (https://xiaserver.prairiedog-galaxy.ts.net:8792/repo).
#
# Usage:
#   ./build-and-publish.sh [version_code] [version_name]
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BUILD_HOST="${TELEM_BUILD_HOST:-benadmin@100.110.207.124}"
FDROID_HOST="${TELEM_FDROID_HOST:-XiaServer@xiaserver}"
SSH_KEY="${TELEM_SSH_KEY:-$HOME/.ssh/id_ed25519_voxi}"
SSH_OPTS=(-F /dev/null -i "$SSH_KEY" -o BatchMode=yes -o StrictHostKeyChecking=accept-new -o ConnectTimeout=10)
BACKUP_SIGN_DIR="${HOME}/.config/telemetry/android-signing"
LOCAL_APK_DIR="${HOME}/.local/share/telemetry"

VERSION_CODE="${1:-}"
VERSION_NAME="${2:-}"

# Auto-increment versionCode if omitted by inspecting existing telem-mobile APKs on XiaServer.
if [ -z "$VERSION_CODE" ]; then
  EXISTING_COUNT=$(ssh "${SSH_OPTS[@]}" "$FDROID_HOST" \
    "sudo -n -Hu grail bash -ec 'ls /var/lib/grail/fdroid/repo/telem-mobile-*.apk 2>/dev/null | wc -l'" || echo 0)
  VERSION_CODE=$(( ${EXISTING_COUNT:-0} + 1 ))
fi
if [ -z "$VERSION_NAME" ]; then
  VERSION_NAME="1.0.$((VERSION_CODE - 1))"
fi

APK_NAME="telem-mobile-${VERSION_NAME}.apk"
echo "[fdroid] target: com.ben.telem versionCode=${VERSION_CODE} versionName=${VERSION_NAME} (${APK_NAME})"

echo "[build] ensuring persistent release keystore on ${BUILD_HOST}..."
ssh "${SSH_OPTS[@]}" "$BUILD_HOST" 'set -euo pipefail
  sudo mkdir -p /etc/telem-hub/android-signing
  sudo chown -R benadmin:benadmin /etc/telem-hub/android-signing
  chmod 700 /etc/telem-hub/android-signing
  KS=/etc/telem-hub/android-signing/telem-release.jks
  PW=/etc/telem-hub/android-signing/keystore.pass
  if [ ! -f "$KS" ]; then
    python3 -c "import secrets; print(secrets.token_urlsafe(24))" > "$PW"
    chmod 600 "$PW"
    PASS="$(cat "$PW")"
    /usr/lib/jvm/java-17-openjdk-amd64/bin/keytool -genkeypair -v \
      -storetype PKCS12 -keyalg RSA -keysize 4096 -validity 10000 \
      -alias telem -dname "CN=Ben Personal Telemetry" \
      -keystore "$KS" -storepass "$PASS" -keypass "$PASS" >/dev/null
    chmod 600 "$KS"
    echo "[build] created new release keystore at $KS"
  fi
'

# Keep a local 0600 backup of the release signing keystore so upgrades always stay signed with the same key.
mkdir -p "$BACKUP_SIGN_DIR"
chmod 700 "$BACKUP_SIGN_DIR"
if [ ! -f "${BACKUP_SIGN_DIR}/telem-release.jks" ]; then
  scp "${SSH_OPTS[@]}" \
    "${BUILD_HOST}:/etc/telem-hub/android-signing/telem-release.jks" \
    "${BUILD_HOST}:/etc/telem-hub/android-signing/keystore.pass" \
    "${BACKUP_SIGN_DIR}/"
  chmod 600 "${BACKUP_SIGN_DIR}/telem-release.jks" "${BACKUP_SIGN_DIR}/keystore.pass"
fi

echo "[build] syncing mobile source to ${BUILD_HOST}:~/telem-mobile-build..."
ssh "${SSH_OPTS[@]}" "$BUILD_HOST" 'mkdir -p ~/telem-mobile-build'
tar -C "$SCRIPT_DIR" --exclude='.gradle' --exclude='app/build' --exclude='fdroid' -cf - . \
  | ssh "${SSH_OPTS[@]}" "$BUILD_HOST" 'rm -rf ~/telem-mobile-build/* && tar -C ~/telem-mobile-build -xf -'

echo "[build] compiling signed release APK on ${BUILD_HOST}..."
ssh "${SSH_OPTS[@]}" "$BUILD_HOST" "bash -se" <<EOF
set -euo pipefail
export ANDROID_HOME=\$HOME/android-sdk
export JAVA_HOME=/usr/lib/jvm/java-17-openjdk-amd64
export TELEM_VERSION_CODE="${VERSION_CODE}"
export TELEM_VERSION_NAME="${VERSION_NAME}"
export TELEM_KEYSTORE_PATH="/etc/telem-hub/android-signing/telem-release.jks"
export TELEM_KEYSTORE_PASSWORD="\$(cat /etc/telem-hub/android-signing/keystore.pass)"
export TELEM_KEY_ALIAS="telem"
export TELEM_KEY_PASSWORD="\$TELEM_KEYSTORE_PASSWORD"
cd ~/telem-mobile-build
~/tools/gradle-8.10.2/bin/gradle --no-daemon assembleRelease
ls -lh app/build/outputs/apk/release/app-release.apk
EOF

mkdir -p "$LOCAL_APK_DIR"
LOCAL_APK="${LOCAL_APK_DIR}/${APK_NAME}"
scp "${SSH_OPTS[@]}" "${BUILD_HOST}:~/telem-mobile-build/app/build/outputs/apk/release/app-release.apk" "$LOCAL_APK"

echo "[fdroid] staging ${APK_NAME} + metadata to ${FDROID_HOST} and running grail-fdroid-publish..."
STAGING=$(mktemp -d)
trap 'rm -rf "$STAGING"' EXIT
cp "$LOCAL_APK" "${STAGING}/${APK_NAME}"
cp "${SCRIPT_DIR}/fdroid/com.ben.telem.yml" "${STAGING}/com.ben.telem.yml"
cp -R "${SCRIPT_DIR}/fdroid/com.ben.telem" "${STAGING}/localized"

DEST="/var/lib/grail/telem-release/${VERSION_NAME}"
tar -C "$STAGING" -cf - . \
  | ssh "${SSH_OPTS[@]}" "$FDROID_HOST" "sudo -n -Hu grail bash -ec 'umask 077; mkdir -p ${DEST}; tar -C ${DEST} -xf -'"

ssh "${SSH_OPTS[@]}" "$FDROID_HOST" "sudo -n -Hu grail bash -ec '
  cd /var/lib/grail/fdroid
  install -m 600 ${DEST}/com.ben.telem.yml metadata/com.ben.telem.yml
  mkdir -p metadata/com.ben.telem
  cp -R ${DEST}/localized/. metadata/com.ben.telem/
  grail-fdroid-publish ${DEST}/${APK_NAME}
'"

echo "[fdroid] verifying com.ben.telem in /var/lib/grail/fdroid/repo/index-v2.json..."
ssh "${SSH_OPTS[@]}" "$FDROID_HOST" "sudo -n -Hu grail cat /var/lib/grail/fdroid/repo/index-v2.json" | python3 -c '
import json, sys
idx = json.load(sys.stdin)
pkg = idx["packages"].get("com.ben.telem")
assert pkg is not None, "com.ben.telem missing from index-v2.json"
meta = pkg.get("metadata", {})
vers = {k[:12]: (v["manifest"]["versionName"], v["manifest"]["versionCode"], v["file"]["name"]) for k, v in pkg["versions"].items()}
print("Published com.ben.telem:", meta.get("name"), "| versions:", vers)
'
echo "[fdroid] done. Refresh your XiaServer F-Droid repo in Droid-ify/F-Droid to install Telem."
