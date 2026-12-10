package com.ben.telem

import android.Manifest
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.PackageManager
import android.content.pm.ServiceInfo
import android.location.Location
import android.location.LocationListener
import android.location.LocationManager
import android.net.ConnectivityManager
import android.net.Network
import android.net.NetworkCapabilities
import android.net.NetworkRequest
import android.net.wifi.WifiInfo
import android.net.wifi.WifiManager
import android.os.BatteryManager
import android.os.Build
import android.os.Bundle
import android.os.IBinder
import androidx.core.app.NotificationCompat
import androidx.core.app.ServiceCompat
import androidx.core.content.ContextCompat
import org.json.JSONObject
import java.security.MessageDigest
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

class LocationService : Service(), LocationListener {

    private lateinit var config: ConfigStore
    private lateinit var spool: SpoolDb
    private lateinit var locationManager: LocationManager
    private lateinit var connectivityManager: ConnectivityManager

    private var lastAnchorLoc: Location? = null
    private var lastMovementMs: Long = 0L
    private var movingMode: Boolean = false
    private var lastEnqueuedMs: Long = 0L
    private var lastBssid: String = ""

    private val networkCallback = object : ConnectivityManager.NetworkCallback() {
        override fun onAvailable(network: Network) {
            handleWifiChange()
        }

        override fun onLost(network: Network) {
            handleWifiChange()
        }
    }

    override fun onCreate() {
        super.onCreate()
        config = ConfigStore(this)
        spool = SpoolDb(this)
        locationManager = getSystemService(Context.LOCATION_SERVICE) as LocationManager
        connectivityManager = getSystemService(Context.CONNECTIVITY_SERVICE) as ConnectivityManager
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (!config.locationEnabled || !hasLocationPermission(this)) {
            stopSelf()
            return START_NOT_STICKY
        }

        ensureChannel()
        val notif = buildNotification("Tracking venue & commute")
        try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                ServiceCompat.startForeground(this, NOTIF_ID, notif, ServiceInfo.FOREGROUND_SERVICE_TYPE_LOCATION)
            } else {
                startForeground(NOTIF_ID, notif)
            }
        } catch (_: Throwable) {
            stopSelf()
            return START_NOT_STICKY
        }

        registerLocationListeners(moving = false)
        registerWifiCallback()
        captureBestLastKnown()
        return START_STICKY
    }

    override fun onDestroy() {
        try {
            locationManager.removeUpdates(this)
        } catch (_: Throwable) {
        }
        try {
            connectivityManager.unregisterNetworkCallback(networkCallback)
        } catch (_: Throwable) {
        }
        spool.close()
        super.onDestroy()
    }

    override fun onBind(intent: Intent?): IBinder? = null

    private fun registerWifiCallback() {
        try {
            val req = NetworkRequest.Builder()
                .addTransportType(NetworkCapabilities.TRANSPORT_WIFI)
                .build()
            connectivityManager.registerNetworkCallback(req, networkCallback)
        } catch (_: Throwable) {
        }
    }

    private fun registerLocationListeners(moving: Boolean) {
        movingMode = moving
        try {
            locationManager.removeUpdates(this)
        } catch (_: Throwable) {
        }
        val gpsTimeMs = if (moving) 20_000L else 600_000L
        val gpsDistM = if (moving) 25f else 80f
        try {
            if (locationManager.isProviderEnabled(LocationManager.PASSIVE_PROVIDER)) {
                locationManager.requestLocationUpdates(LocationManager.PASSIVE_PROVIDER, 30_000L, 25f, this)
            }
            if (locationManager.isProviderEnabled(LocationManager.NETWORK_PROVIDER)) {
                locationManager.requestLocationUpdates(LocationManager.NETWORK_PROVIDER, 180_000L, 60f, this)
            }
            if (locationManager.isProviderEnabled(LocationManager.GPS_PROVIDER)) {
                locationManager.requestLocationUpdates(LocationManager.GPS_PROVIDER, gpsTimeMs, gpsDistM, this)
            }
        } catch (_: SecurityException) {
            stopSelf()
        } catch (_: Throwable) {
        }
    }

    private fun captureBestLastKnown() {
        val best = bestLastKnownLocation(this) ?: return
        recordPing(best)
    }

    private fun handleWifiChange() {
        val (ssid, bssid) = readWifiInfo(this)
        if (bssid != lastBssid) {
            lastBssid = bssid
            val loc = bestLastKnownLocation(this)
            recordPing(loc, forcedWifiSsid = ssid, forcedWifiBssid = bssid)
        }
    }

    override fun onLocationChanged(location: Location) {
        val now = System.currentTimeMillis()
        val anchor = lastAnchorLoc
        if (anchor == null) {
            lastAnchorLoc = location
            lastMovementMs = now
            recordPing(location)
            return
        }

        val dist = anchor.distanceTo(location)
        val speed = if (location.hasSpeed()) location.speed else 0f
        if (dist >= 75f || speed >= 1.3f) {
            lastAnchorLoc = location
            lastMovementMs = now
            if (!movingMode) {
                registerLocationListeners(moving = true)
            }
            recordPing(location)
        } else {
            // Stationary: drop back to low-battery GPS mode after 5m without movement.
            if (movingMode && (now - lastMovementMs) > 300_000L) {
                registerLocationListeners(moving = false)
            }
            if ((now - lastEnqueuedMs) >= 300_000L) {
                recordPing(location)
            }
        }
    }

    @Deprecated("Deprecated in API 29")
    override fun onStatusChanged(provider: String?, status: Int, extras: Bundle?) = Unit
    override fun onProviderEnabled(provider: String) = Unit
    override fun onProviderDisabled(provider: String) = Unit

    private fun recordPing(
        loc: Location?,
        forcedWifiSsid: String? = null,
        forcedWifiBssid: String? = null
    ) {
        val (wifiSsid, wifiBssid) = if (forcedWifiSsid != null || forcedWifiBssid != null) {
            Pair(forcedWifiSsid ?: "", forcedWifiBssid ?: "")
        } else {
            readWifiInfo(this)
        }
        if (loc == null && wifiBssid.isBlank() && wifiSsid.isBlank()) return

        val nowMs = System.currentTimeMillis()
        lastEnqueuedMs = nowMs
        val tsSec = (loc?.time?.takeIf { it > 1_600_000_000_000L } ?: nowMs) / 1000.0
        val (battPct, charging) = readBattery(this)
        val deviceId = config.deviceId
        val latStr = loc?.latitude?.let { "%.5f".format(Locale.US, it) } ?: ""
        val lonStr = loc?.longitude?.let { "%.5f".format(Locale.US, it) } ?: ""
        val uid = sha1Hex("$deviceId|${tsSec.toLong()}|$latStr|$lonStr|$wifiBssid")

        val obj = JSONObject().apply {
            put("ping_uid", uid)
            put("ts", tsSec)
            if (loc != null) {
                put("lat", loc.latitude)
                put("lon", loc.longitude)
                if (loc.hasAccuracy()) put("accuracy_m", loc.accuracy.toDouble())
                if (loc.hasSpeed()) put("speed_mps", loc.speed.toDouble())
                if (loc.hasAltitude()) put("altitude_m", loc.altitude)
                put("provider", loc.provider ?: "android")
            } else {
                put("provider", "wifi")
            }
            if (wifiSsid.isNotBlank()) put("wifi_ssid", wifiSsid)
            if (wifiBssid.isNotBlank()) put("wifi_bssid", wifiBssid)
            if (battPct >= 0) put("battery_pct", battPct)
            put("charging", charging)
            put("activity_hint", if (movingMode) "moving" else "still")
        }
        spool.enqueueLocationPing(uid, obj)

        val tFmt = SimpleDateFormat("h:mm a", Locale.getDefault()).format(Date(nowMs))
        val modeTxt = if (movingMode) "moving" else "still"
        val wifiTxt = if (wifiSsid.isNotBlank()) " | Wi-Fi: $wifiSsid" else ""
        config.lastLocationSummary = "$tFmt ($modeTxt) $latStr, $lonStr$wifiTxt"
    }

    private fun ensureChannel() {
        val nm = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        val ch = NotificationChannel(CHANNEL_ID, "Location & Commute Tracking", NotificationManager.IMPORTANCE_MIN).apply {
            description = "Silent persistent notification while personal venue tracking is enabled"
            setShowBadge(false)
        }
        nm.createNotificationChannel(ch)
    }

    private fun buildNotification(text: String): Notification {
        val pi = PendingIntent.getActivity(
            this,
            0,
            Intent(this, MainActivity::class.java),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )
        return NotificationCompat.Builder(this, CHANNEL_ID)
            .setSmallIcon(R.drawable.ic_telem)
            .setContentTitle("Telem")
            .setContentText(text)
            .setOngoing(true)
            .setSilent(true)
            .setPriority(NotificationCompat.PRIORITY_MIN)
            .setContentIntent(pi)
            .build()
    }

    companion object {
        private const val CHANNEL_ID = "telem_location_channel"
        private const val NOTIF_ID = 4401

        fun hasLocationPermission(context: Context): Boolean {
            return ContextCompat.checkSelfPermission(context, Manifest.permission.ACCESS_FINE_LOCATION) ==
                PackageManager.PERMISSION_GRANTED
        }

        fun hasBackgroundLocationPermission(context: Context): Boolean {
            if (Build.VERSION.SDK_INT < Build.VERSION_CODES.Q) return true
            return ContextCompat.checkSelfPermission(context, Manifest.permission.ACCESS_BACKGROUND_LOCATION) ==
                PackageManager.PERMISSION_GRANTED
        }

        fun startOrStop(context: Context, config: ConfigStore) {
            val intent = Intent(context, LocationService::class.java)
            if (config.locationEnabled && hasLocationPermission(context)) {
                ContextCompat.startForegroundService(context, intent)
            } else {
                context.stopService(intent)
            }
        }

        fun bestLastKnownLocation(context: Context): Location? {
            if (!hasLocationPermission(context)) return null
            val lm = context.getSystemService(Context.LOCATION_SERVICE) as LocationManager
            val providers = listOf(
                LocationManager.GPS_PROVIDER,
                LocationManager.NETWORK_PROVIDER,
                LocationManager.PASSIVE_PROVIDER
            )
            var best: Location? = null
            for (p in providers) {
                try {
                    val l = lm.getLastKnownLocation(p) ?: continue
                    if (best == null || l.time > best.time) best = l
                } catch (_: Throwable) {
                }
            }
            return best
        }

        fun readWifiInfo(context: Context): Pair<String, String> {
            return try {
                val cm = context.getSystemService(Context.CONNECTIVITY_SERVICE) as ConnectivityManager
                var info: WifiInfo? = null
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
                    val caps = cm.getNetworkCapabilities(cm.activeNetwork)
                    info = caps?.transportInfo as? WifiInfo
                }
                if (info == null) {
                    @Suppress("DEPRECATION")
                    val wm = context.applicationContext.getSystemService(Context.WIFI_SERVICE) as WifiManager
                    @Suppress("DEPRECATION")
                    info = wm.connectionInfo
                }
                val rawSsid = info?.ssid?.trim()?.removeSurrounding("\"") ?: ""
                val ssid = if (rawSsid.equals("<unknown ssid>", ignoreCase = true)) "" else rawSsid
                val rawBssid = info?.bssid?.trim()?.lowercase(Locale.US) ?: ""
                val bssid = if (rawBssid in setOf("02:00:00:00:00:00", "00:00:00:00:00:00")) "" else rawBssid
                Pair(ssid, bssid)
            } catch (_: Throwable) {
                Pair("", "")
            }
        }

        fun readBattery(context: Context): Pair<Int, Boolean> {
            return try {
                val st = context.registerReceiver(null, IntentFilter(Intent.ACTION_BATTERY_CHANGED))
                val level = st?.getIntExtra(BatteryManager.EXTRA_LEVEL, -1) ?: -1
                val scale = st?.getIntExtra(BatteryManager.EXTRA_SCALE, 100) ?: 100
                val status = st?.getIntExtra(BatteryManager.EXTRA_STATUS, -1) ?: -1
                val pct = if (level >= 0 && scale > 0) (level * 100) / scale else -1
                val charging = status == BatteryManager.BATTERY_STATUS_CHARGING ||
                    status == BatteryManager.BATTERY_STATUS_FULL
                Pair(pct, charging)
            } catch (_: Throwable) {
                Pair(-1, false)
            }
        }

        private fun sha1Hex(s: String): String {
            val md = MessageDigest.getInstance("SHA-1")
            return md.digest(s.toByteArray()).joinToString("") { "%02x".format(it) }.take(28)
        }
    }
}
