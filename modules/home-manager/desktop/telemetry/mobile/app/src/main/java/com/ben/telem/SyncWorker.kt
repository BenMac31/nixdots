package com.ben.telem

import android.content.Context
import androidx.work.Constraints
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.NetworkType
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.Worker
import androidx.work.WorkerParameters
import org.json.JSONObject
import java.security.MessageDigest
import java.util.Locale
import java.util.concurrent.TimeUnit

class SyncWorker(context: Context, params: WorkerParameters) : Worker(context, params) {

    override fun doWork(): Result {
        val config = ConfigStore(applicationContext)
        val spool = SpoolDb(applicationContext)
        return try {
            UsageCollector.collect(applicationContext, config, spool)

            // Snapshot current Wi-Fi/last-known GPS during periodic sync when location is enabled.
            if (config.locationEnabled && LocationService.hasLocationPermission(applicationContext)) {
                val loc = LocationService.bestLastKnownLocation(applicationContext)
                val (ssid, bssid) = LocationService.readWifiInfo(applicationContext)
                if (loc != null || bssid.isNotBlank()) {
                    val nowSec = System.currentTimeMillis() / 1000.0
                    val latStr = loc?.latitude?.let { "%.5f".format(Locale.US, it) } ?: ""
                    val lonStr = loc?.longitude?.let { "%.5f".format(Locale.US, it) } ?: ""
                    val uid = sha1Hex("${config.deviceId}|${nowSec.toLong()}|$latStr|$lonStr|$bssid|worker")
                    val (batt, chg) = LocationService.readBattery(applicationContext)
                    val obj = JSONObject().apply {
                        put("ping_uid", uid)
                        put("ts", nowSec)
                        if (loc != null) {
                            put("lat", loc.latitude)
                            put("lon", loc.longitude)
                            if (loc.hasAccuracy()) put("accuracy_m", loc.accuracy.toDouble())
                            if (loc.hasSpeed()) put("speed_mps", loc.speed.toDouble())
                            put("provider", loc.provider ?: "worker")
                        } else {
                            put("provider", "wifi")
                        }
                        if (ssid.isNotBlank()) put("wifi_ssid", ssid)
                        if (bssid.isNotBlank()) put("wifi_bssid", bssid)
                        if (batt >= 0) put("battery_pct", batt)
                        put("charging", chg)
                    }
                    spool.enqueueLocationPing(uid, obj)
                }
            }

            if (config.isConfigured()) {
                val res = HubUploader.flushSpool(config, spool)
                if (!res.ok) Result.retry() else Result.success()
            } else {
                Result.success()
            }
        } catch (_: Throwable) {
            Result.retry()
        } finally {
            spool.close()
        }
    }

    private fun sha1Hex(s: String): String {
        val md = MessageDigest.getInstance("SHA-1")
        return md.digest(s.toByteArray()).joinToString("") { "%02x".format(it) }.take(28)
    }

    companion object {
        private const val PERIODIC_NAME = "telem_periodic_sync"

        fun schedulePeriodic(context: Context) {
            val constraints = Constraints.Builder()
                .setRequiredNetworkType(NetworkType.CONNECTED)
                .build()
            val req = PeriodicWorkRequestBuilder<SyncWorker>(15, TimeUnit.MINUTES)
                .setConstraints(constraints)
                .build()
            WorkManager.getInstance(context).enqueueUniquePeriodicWork(
                PERIODIC_NAME,
                ExistingPeriodicWorkPolicy.KEEP,
                req
            )
        }

        fun enqueueImmediate(context: Context) {
            val req = OneTimeWorkRequestBuilder<SyncWorker>().build()
            WorkManager.getInstance(context).enqueue(req)
        }
    }
}
