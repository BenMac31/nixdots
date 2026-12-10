package com.ben.telem

import android.app.admin.DevicePolicyManager
import android.content.Context
import android.os.Build
import android.os.UserManager

class ConfigStore(private val context: Context) {
    private val prefs = context.getSharedPreferences("telem_config", Context.MODE_PRIVATE)

    val detectedWorkProfile: Boolean
        get() {
            return try {
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
                    val um = context.getSystemService(Context.USER_SERVICE) as UserManager
                    if (um.isManagedProfile) return true
                }
                val dpm = context.getSystemService(Context.DEVICE_POLICY_SERVICE) as DevicePolicyManager
                val admins = dpm.activeAdmins ?: emptyList()
                admins.any { dpm.isProfileOwnerApp(it.packageName) }
            } catch (_: Throwable) {
                false
            }
        }

    var hubUrl: String
        get() = prefs.getString("hub_url", DEFAULT_HUB_URL) ?: DEFAULT_HUB_URL
        set(v) = prefs.edit().putString("hub_url", v.trim().trimEnd('/')).apply()

    var token: String
        get() = prefs.getString("token", "") ?: ""
        set(v) = prefs.edit().putString("token", v.trim()).apply()

    var deviceId: String
        get() = prefs.getString("device_id", defaultDeviceId()) ?: defaultDeviceId()
        set(v) = prefs.edit().putString("device_id", v.trim()).apply()

    var profile: String
        get() = prefs.getString("profile", if (detectedWorkProfile) "work" else "personal")
            ?: if (detectedWorkProfile) "work" else "personal"
        set(v) = prefs.edit().putString("profile", if (v == "work") "work" else "personal").apply()

    var usageEnabled: Boolean
        get() = prefs.getBoolean("usage_enabled", true)
        set(v) = prefs.edit().putBoolean("usage_enabled", v).apply()

    var locationEnabled: Boolean
        get() = prefs.getBoolean("location_enabled", !detectedWorkProfile)
        set(v) = prefs.edit().putBoolean("location_enabled", v).apply()

    var lastUsageCursorMs: Long
        get() = prefs.getLong("last_usage_cursor_ms", 0L)
        set(v) = prefs.edit().putLong("last_usage_cursor_ms", v).apply()

    var lastSyncMs: Long
        get() = prefs.getLong("last_sync_ms", 0L)
        set(v) = prefs.edit().putLong("last_sync_ms", v).apply()

    var lastSyncStatus: String
        get() = prefs.getString("last_sync_status", "Never synced") ?: "Never synced"
        set(v) = prefs.edit().putString("last_sync_status", v).apply()

    var lastLocationSummary: String
        get() = prefs.getString("last_location_summary", "No GPS ping yet") ?: "No GPS ping yet"
        set(v) = prefs.edit().putString("last_location_summary", v).apply()

    fun isConfigured(): Boolean = hubUrl.isNotBlank() && token.isNotBlank()

    private fun defaultDeviceId(): String {
        val model = (Build.MODEL ?: "android").lowercase().replace(Regex("[^a-z0-9]+"), "")
        return model.ifBlank { "pixel7" }
    }

    companion object {
        const val DEFAULT_HUB_URL = "https://ben-comms-hub.prairiedog-galaxy.ts.net:8785"
    }
}
