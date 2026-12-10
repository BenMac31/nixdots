package com.ben.telem

import android.app.AppOpsManager
import android.app.usage.UsageEvents
import android.app.usage.UsageStatsManager
import android.content.Context
import android.content.pm.PackageManager
import android.os.Build
import android.os.Process
import org.json.JSONObject
import java.security.MessageDigest

object UsageCollector {
    private val labelCache = HashMap<String, String>()

    fun hasUsagePermission(context: Context): Boolean {
        val appOps = context.getSystemService(Context.APP_OPS_SERVICE) as AppOpsManager
        val mode = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            appOps.unsafeCheckOpNoThrow(AppOpsManager.OPSTR_GET_USAGE_STATS, Process.myUid(), context.packageName)
        } else {
            @Suppress("DEPRECATION")
            appOps.checkOpNoThrow(AppOpsManager.OPSTR_GET_USAGE_STATS, Process.myUid(), context.packageName)
        }
        return mode == AppOpsManager.MODE_ALLOWED
    }

    private fun resolveLabel(pm: PackageManager, pkg: String): String {
        labelCache[pkg]?.let { return it }
        val lbl = try {
            val ai = pm.getApplicationInfo(pkg, 0)
            pm.getApplicationLabel(ai).toString().trim()
        } catch (_: Throwable) {
            pkg
        }
        val finalLbl = lbl.ifBlank { pkg }
        labelCache[pkg] = finalLbl
        return finalLbl
    }

    private fun sha1Hex(s: String): String {
        val md = MessageDigest.getInstance("SHA-1")
        return md.digest(s.toByteArray()).joinToString("") { "%02x".format(it) }.take(28)
    }

    fun collect(context: Context, config: ConfigStore, spool: SpoolDb): Int {
        if (!config.usageEnabled || !hasUsagePermission(context)) return 0
        val usm = context.getSystemService(Context.USAGE_STATS_SERVICE) as? UsageStatsManager ?: return 0
        val pm = context.packageManager

        val nowMs = System.currentTimeMillis()
        // First run looks back 24h; subsequent runs overlap by 5s (deduped via event_uid).
        val startMs = if (config.lastUsageCursorMs > 0L) {
            maxOf(nowMs - 7L * 86_400_000L, config.lastUsageCursorMs - 5_000L)
        } else {
            nowMs - 86_400_000L
        }
        if (nowMs <= startMs + 1000L) return 0

        val events = usm.queryEvents(startMs, nowMs) ?: return 0
        val ev = UsageEvents.Event()

        val deviceId = config.deviceId
        val profile = config.profile

        var activePkg: String? = null
        var activeCls = ""
        var activeStartMs = 0L
        var queued = 0
        var latestTsMs = startMs

        fun flushActive(endMs: Long) {
            val pkg = activePkg ?: return
            val durMs = endMs - activeStartMs
            activePkg = null
            activeCls = ""
            if (durMs < 1000L || durMs > 12L * 3600_000L) return
            val stSec = activeStartMs / 1000.0
            val enSec = endMs / 1000.0
            val uid = sha1Hex("$deviceId|$profile|app|$activeStartMs|$endMs|$pkg")
            val obj = JSONObject().apply {
                put("event_uid", uid)
                put("profile", profile)
                put("start_ts", stSec)
                put("end_ts", enSec)
                put("duration_sec", durMs / 1000.0)
                put("package_name", pkg)
                put("app_label", resolveLabel(pm, pkg))
                put("class_name", activeCls)
                put("event_type", "app")
            }
            spool.enqueueAppEvent(uid, obj)
            queued++
        }

        val resumedTypes = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            setOf(UsageEvents.Event.ACTIVITY_RESUMED, 1)
        } else {
            setOf(1)
        }
        val pausedTypes = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            setOf(UsageEvents.Event.ACTIVITY_PAUSED, UsageEvents.Event.ACTIVITY_STOPPED, 2)
        } else {
            setOf(2)
        }

        while (events.hasNextEvent()) {
            events.getNextEvent(ev)
            val ts = ev.timeStamp
            if (ts > latestTsMs) latestTsMs = ts
            val pkg = ev.packageName ?: ""
            val cls = ev.className ?: ""

            when (ev.eventType) {
                in resumedTypes -> {
                    if (activePkg != null && activePkg != pkg) {
                        flushActive(ts)
                    }
                    if (activePkg == null && pkg.isNotBlank()) {
                        activePkg = pkg
                        activeCls = cls
                        activeStartMs = ts
                    }
                }
                in pausedTypes -> {
                    if (activePkg == pkg) {
                        flushActive(ts)
                    }
                }
                UsageEvents.Event.SCREEN_NON_INTERACTIVE -> {
                    flushActive(ts)
                }
                UsageEvents.Event.SCREEN_INTERACTIVE, UsageEvents.Event.KEYGUARD_HIDDEN -> {
                    val uid = sha1Hex("$deviceId|$profile|unlock|$ts")
                    val obj = JSONObject().apply {
                        put("event_uid", uid)
                        put("profile", profile)
                        put("start_ts", ts / 1000.0)
                        put("end_ts", ts / 1000.0)
                        put("duration_sec", 0.0)
                        put("package_name", "android.screen")
                        put("app_label", "Screen Unlock")
                        put("event_type", "unlock")
                    }
                    spool.enqueueAppEvent(uid, obj)
                    queued++
                }
            }
        }

        // Only advance cursor to the start of an still-open session so we capture its full end next run.
        val nextCursor = if (activePkg != null && activeStartMs > 0L) activeStartMs else latestTsMs
        if (nextCursor > config.lastUsageCursorMs) {
            config.lastUsageCursorMs = nextCursor
        }
        return queued
    }
}
