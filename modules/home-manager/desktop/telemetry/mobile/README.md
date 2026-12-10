# Telem Mobile (`com.ben.telem`)

Single zero-GMS Kotlin APK for Android (works on both GrapheneOS and stock Pixel Android) tracking:
- **App usage + screen unlocks** (`UsageStatsManager.queryEvents()`, near-zero battery, survives Doze and profile pauses)
- **Adaptive GPS + Wi-Fi SSID/BSSID** (`LocationManager` + `ConnectivityManager`, zero Play Services)
- **Offline SQLite spooling** so paused Work Profile or offline flights never lose events
- **Quick markers** (`meds`, `caffeine`, `cafe`, `walk`) synced into `aw-watcher-markers`

## Install in both Personal and Work profiles

### Option A: Zero-USB Tailscale browser download
1. Print your authenticated download link on `nixUltra`:
   ```bash
   echo "https://ben-comms-hub.prairiedog-galaxy.ts.net:8785/apk?token=$(cat ~/.config/telemetry/hub-token)"
   ```
2. Open that URL in your **Personal** browser and install `telem-mobile.apk`.
3. Open that URL in your **Work** browser (or clone the app into Work via Shelter/Insular) and install `telem-mobile.apk`.

### Option B: ADB
```bash
# Personal profile (user 0)
adb install -r --user 0 ~/.local/share/telemetry/telem-mobile.apk
# Work profile (find user id with `adb shell pm list users`, usually 10)
adb install -r --user 10 ~/.local/share/telemetry/telem-mobile.apk
```

## Setup per profile

1. **Personal profile:**
   - Hub URL is pre-filled (`https://ben-comms-hub.prairiedog-galaxy.ts.net:8785`).
   - Paste Bearer Token from `~/.config/telemetry/hub-token`.
   - Profile badge shows `PERSONAL PROFILE`.
   - Keep both **App Usage** and **GPS, Wi-Fi Venue & Commute** ON.
   - Tap **Grant** on Usage Access, Notifications, Precise Location, Background Location ("Allow all the time"), and Unrestricted Battery.
   - Tap **Save & Test**, then **Sync Now**.

2. **Work profile:**
   - Paste the same Bearer Token.
   - Profile badge auto-detects `WORK PROFILE` (tap badge to toggle if needed).
   - Keep **App Usage** ON and **GPS, Wi-Fi Venue & Commute** OFF (Personal profile already captures physical location).
   - Tap **Grant** on Usage Access and Unrestricted Battery.
   - Tap **Save & Test**, then **Sync Now**.

## Fallback: OwnTracks HTTP mode

If you ever prefer OwnTracks for GPS on Personal profile:
- Toggle **GPS, Wi-Fi Venue & Commute** OFF in `Telem` (Personal).
- In OwnTracks, set Mode = HTTP, URL = `https://ben-comms-hub.prairiedog-galaxy.ts.net:8785/api/v1/owntracks`, Auth = ON, Username = `ben`, Password = `<hub-token>`.
