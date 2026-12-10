# Telem Mobile (`com.ben.telem`)

Single zero-GMS Kotlin APK for Android (works on both GrapheneOS and stock Pixel Android) tracking:
- **App usage + screen unlocks** (`UsageStatsManager.queryEvents()`, near-zero battery, survives Doze and profile pauses)
- **Adaptive GPS + Wi-Fi SSID/BSSID** (`LocationManager` + `ConnectivityManager`, zero Play Services)
- **Offline SQLite spooling** so paused Work Profile or offline flights never lose events
- **Quick markers** (`meds`, `caffeine`, `cafe`, `walk`) synced into `aw-watcher-markers`

## Install via XiaServer F-Droid repo

The signed release APK is published to your existing private F-Droid repository on XiaServer:
`https://xiaserver.prairiedog-galaxy.ts.net:8792/repo`

1. **Personal profile:** Open Droid-ify / F-Droid, refresh the **Graphide private** repo, search for **Telem** (`com.ben.telem`), and install.
2. **Work profile:** Either install **Telem** from Droid-ify / F-Droid inside your Work profile (using the same `xiaserver:8792/repo` entry) or clone it into your Work profile via Shelter/Insular.

## Setup per profile

1. **Personal profile:**
   - Set Hub URL to the public write-only Funnel endpoint (`https://ben-comms-hub.prairiedog-galaxy.ts.net:8443`) so Personal syncs over Mullvad VPN without Personal Tailscale.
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

## Publishing updates

Run from `nixUltra` (compiles a signed release APK on `ben-comms-hub` with the persistent release keystore and publishes via `grail-fdroid-publish` on `xiaserver`):

```bash
./build-and-publish.sh
```

The release signing keystore lives at `/etc/telem-hub/android-signing/telem-release.jks` on `ben-comms-hub` with a `0600` backup in `~/.config/telemetry/android-signing/` so F-Droid updates always upgrade in place.

## Fallback: OwnTracks HTTP mode

If you ever prefer OwnTracks for GPS on Personal profile:
- Toggle **GPS, Wi-Fi Venue & Commute** OFF in `Telem` (Personal).
- In OwnTracks, set Mode = HTTP, URL = `https://ben-comms-hub.prairiedog-galaxy.ts.net:8785/api/v1/owntracks`, Auth = ON, Username = `ben`, Password = `<hub-token>`.
