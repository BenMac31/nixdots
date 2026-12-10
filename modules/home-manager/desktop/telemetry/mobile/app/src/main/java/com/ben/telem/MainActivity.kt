package com.ben.telem

import android.Manifest
import android.annotation.SuppressLint
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Color
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.PowerManager
import android.provider.Settings
import android.text.InputType
import android.view.Gravity
import android.view.View
import android.view.ViewGroup
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.Switch
import android.widget.TextView
import androidx.appcompat.app.AppCompatActivity
import androidx.core.app.ActivityCompat
import androidx.core.content.ContextCompat
import org.json.JSONObject
import java.security.MessageDigest
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import kotlin.concurrent.thread

class MainActivity : AppCompatActivity() {

    private lateinit var config: ConfigStore
    private lateinit var urlInput: EditText
    private lateinit var tokenInput: EditText
    private lateinit var deviceInput: EditText
    private lateinit var profileBadge: TextView
    private lateinit var usageSwitch: Switch
    private lateinit var locationSwitch: Switch
    private lateinit var statusBox: TextView
    private lateinit var permContainer: LinearLayout

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        config = ConfigStore(this)
        setContentView(buildUi())

        SyncWorker.schedulePeriodic(this)
        LocationService.startOrStop(this, config)
    }

    override fun onResume() {
        super.onResume()
        refreshPermissionsUi()
        refreshStatusText()
        LocationService.startOrStop(this, config)
    }

    private fun dp(v: Int): Int = (v * resources.displayMetrics.density).toInt()

    private fun card(): LinearLayout = LinearLayout(this).apply {
        orientation = LinearLayout.VERTICAL
        setPadding(dp(16), dp(14), dp(16), dp(14))
        background = GradientDrawable().apply {
            setColor(Color.parseColor("#161B22"))
            cornerRadius = dp(12).toFloat()
            setStroke(dp(1), Color.parseColor("#30363D"))
        }
        layoutParams = LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT,
            ViewGroup.LayoutParams.WRAP_CONTENT
        ).apply { bottomMargin = dp(12) }
    }

    private fun sectionTitle(text: String): TextView = TextView(this).apply {
        this.text = text
        setTextColor(Color.parseColor("#E6EDF3"))
        textSize = 16f
        setTypeface(null, Typeface.BOLD)
        setPadding(0, 0, 0, dp(8))
    }

    private fun styledButton(label: String, bgHex: String = "#238636", onClick: () -> Unit): Button {
        return Button(this).apply {
            text = label
            isAllCaps = false
            setTextColor(Color.WHITE)
            textSize = 14f
            background = GradientDrawable().apply {
                setColor(Color.parseColor(bgHex))
                cornerRadius = dp(8).toFloat()
            }
            setPadding(dp(12), dp(8), dp(12), dp(8))
            setOnClickListener { onClick() }
        }
    }

    private fun styledInput(hintText: String, initial: String, secret: Boolean = false): EditText {
        return EditText(this).apply {
            hint = hintText
            setText(initial)
            setTextColor(Color.parseColor("#E6EDF3"))
            setHintTextColor(Color.parseColor("#8B949E"))
            textSize = 14f
            inputType = if (secret) {
                InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD
            } else {
                InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_URI
            }
            background = GradientDrawable().apply {
                setColor(Color.parseColor("#0D1117"))
                cornerRadius = dp(8).toFloat()
                setStroke(dp(1), Color.parseColor("#30363D"))
            }
            setPadding(dp(12), dp(10), dp(12), dp(10))
            layoutParams = LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.WRAP_CONTENT
            ).apply { bottomMargin = dp(8) }
        }
    }

    private fun buildUi(): View {
        val scroll = ScrollView(this).apply {
            setBackgroundColor(Color.parseColor("#0D1117"))
        }
        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(16), dp(24), dp(16), dp(36))
        }

        // Header + Profile selector
        val header = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            layoutParams = LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.WRAP_CONTENT
            ).apply { bottomMargin = dp(12) }
        }
        val title = TextView(this).apply {
            text = "Telem Mobile"
            setTextColor(Color.parseColor("#E6EDF3"))
            textSize = 22f
            setTypeface(null, Typeface.BOLD)
            layoutParams = LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f)
        }
        profileBadge = TextView(this).apply {
            textSize = 13f
            setTypeface(null, Typeface.BOLD)
            setPadding(dp(12), dp(6), dp(12), dp(6))
            setOnClickListener {
                config.profile = if (config.profile == "work") "personal" else "work"
                updateProfileBadge()
                refreshStatusText()
            }
        }
        updateProfileBadge()
        header.addView(title)
        header.addView(profileBadge)
        root.addView(header)

        // Connection Card
        val connCard = card()
        connCard.addView(sectionTitle("Hub Connection (Tailscale)"))
        urlInput = styledInput("Hub URL", config.hubUrl)
        tokenInput = styledInput("Bearer Token (from ~/.config/telemetry/hub-token)", config.token, secret = true)
        deviceInput = styledInput("Device ID (e.g. pixel7)", config.deviceId)
        connCard.addView(urlInput)
        connCard.addView(tokenInput)
        connCard.addView(deviceInput)

        val btnRow = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            layoutParams = LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.WRAP_CONTENT
            )
        }
        val saveBtn = styledButton("Save & Test", "#1F6FEB") {
            saveInputs()
            runTestHealth()
        }.apply {
            layoutParams = LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f).apply {
                marginEnd = dp(8)
            }
        }
        val syncBtn = styledButton("Sync Now", "#238636") {
            saveInputs()
            runSyncNow()
        }.apply {
            layoutParams = LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f)
        }
        btnRow.addView(saveBtn)
        btnRow.addView(syncBtn)
        connCard.addView(btnRow)
        root.addView(connCard)

        // Collectors Card
        val collCard = card()
        collCard.addView(sectionTitle("Collectors (tap badge above to switch Personal/Work)"))
        usageSwitch = Switch(this).apply {
            text = "App Usage & Screen Unlocks"
            setTextColor(Color.parseColor("#E6EDF3"))
            isChecked = config.usageEnabled
            setPadding(0, dp(4), 0, dp(8))
            setOnCheckedChangeListener { _, checked ->
                config.usageEnabled = checked
                refreshPermissionsUi()
            }
        }
        locationSwitch = Switch(this).apply {
            text = "GPS, Wi-Fi Venue & Commute (enable in Personal only)"
            setTextColor(Color.parseColor("#E6EDF3"))
            isChecked = config.locationEnabled
            setPadding(0, dp(4), 0, dp(4))
            setOnCheckedChangeListener { _, checked ->
                config.locationEnabled = checked
                LocationService.startOrStop(this@MainActivity, config)
                refreshPermissionsUi()
            }
        }
        collCard.addView(usageSwitch)
        collCard.addView(locationSwitch)
        root.addView(collCard)

        // Permissions Card
        val permCard = card()
        permCard.addView(sectionTitle("Permissions"))
        permContainer = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        permCard.addView(permContainer)
        root.addView(permCard)

        // Quick Markers Card
        val mkCard = card()
        mkCard.addView(sectionTitle("Quick Markers"))
        val mkRow = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL }
        listOf("meds" to "Meds", "caffeine" to "Caffeine", "cafe" to "At Cafe", "walk" to "Walk").forEachIndexed { i, (tag, lbl) ->
            val b = styledButton(lbl, "#30363D") { logQuickMarker(tag) }.apply {
                layoutParams = LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f).apply {
                    if (i > 0) marginStart = dp(6)
                }
            }
            mkRow.addView(b)
        }
        mkCard.addView(mkRow)
        root.addView(mkCard)

        // Live Status Card
        val stCard = card()
        stCard.addView(sectionTitle("Status"))
        statusBox = TextView(this).apply {
            setTextColor(Color.parseColor("#8B949E"))
            textSize = 13f
            typeface = Typeface.MONOSPACE
        }
        stCard.addView(statusBox)
        root.addView(stCard)

        scroll.addView(root)
        return scroll
    }

    private fun updateProfileBadge() {
        val isWork = config.profile == "work"
        profileBadge.text = if (isWork) "WORK PROFILE" else "PERSONAL PROFILE"
        profileBadge.setTextColor(Color.WHITE)
        profileBadge.background = GradientDrawable().apply {
            setColor(Color.parseColor(if (isWork) "#8957E5" else "#1F6FEB"))
            cornerRadius = dp(16).toFloat()
        }
    }

    private fun saveInputs() {
        config.hubUrl = urlInput.text.toString()
        config.token = tokenInput.text.toString()
        config.deviceId = deviceInput.text.toString()
    }

    @SuppressLint("BatteryLife")
    private fun refreshPermissionsUi() {
        permContainer.removeAllViews()

        fun addPermRow(label: String, granted: Boolean, onGrant: () -> Unit) {
            val row = LinearLayout(this).apply {
                orientation = LinearLayout.HORIZONTAL
                gravity = Gravity.CENTER_VERTICAL
                setPadding(0, dp(4), 0, dp(4))
            }
            val tv = TextView(this).apply {
                text = (if (granted) "[OK] " else "[MISSING] ") + label
                setTextColor(Color.parseColor(if (granted) "#3FB950" else "#D29922"))
                textSize = 13f
                layoutParams = LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f)
            }
            row.addView(tv)
            if (!granted) {
                row.addView(styledButton("Grant", "#30363D", onGrant))
            }
            permContainer.addView(row)
        }

        if (config.usageEnabled) {
            addPermRow("Usage Access", UsageCollector.hasUsagePermission(this)) {
                startActivity(Intent(Settings.ACTION_USAGE_ACCESS_SETTINGS))
            }
        }

        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            val notifOk = ContextCompat.checkSelfPermission(this, Manifest.permission.POST_NOTIFICATIONS) ==
                PackageManager.PERMISSION_GRANTED
            addPermRow("Notifications (Android 13+)", notifOk) {
                ActivityCompat.requestPermissions(this, arrayOf(Manifest.permission.POST_NOTIFICATIONS), 101)
            }
        }

        if (config.locationEnabled) {
            val fineOk = LocationService.hasLocationPermission(this)
            addPermRow("Precise Location (GPS + Wi-Fi)", fineOk) {
                ActivityCompat.requestPermissions(
                    this,
                    arrayOf(Manifest.permission.ACCESS_FINE_LOCATION, Manifest.permission.ACCESS_COARSE_LOCATION),
                    102
                )
            }
            if (fineOk && Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                val bgOk = LocationService.hasBackgroundLocationPermission(this)
                addPermRow("Background Location (Allow all the time)", bgOk) {
                    ActivityCompat.requestPermissions(
                        this,
                        arrayOf(Manifest.permission.ACCESS_BACKGROUND_LOCATION),
                        103
                    )
                }
            }
        }

        val pm = getSystemService(POWER_SERVICE) as PowerManager
        val battOk = pm.isIgnoringBatteryOptimizations(packageName)
        addPermRow("Unrestricted Battery (survive Doze)", battOk) {
            val intent = Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS).apply {
                data = Uri.parse("package:$packageName")
            }
            startActivity(intent)
        }
    }

    private fun refreshStatusText(extraLine: String = "") {
        val spool = SpoolDb(this)
        val (a, l, m) = spool.pendingCounts()
        spool.close()
        val lastSync = if (config.lastSyncMs > 0L) {
            SimpleDateFormat("MMM d, h:mm a", Locale.getDefault()).format(Date(config.lastSyncMs))
        } else {
            "never"
        }
        val lines = mutableListOf(
            "Profile: ${config.profile} (auto-detected work=${config.detectedWorkProfile})",
            "Device: ${config.deviceId}",
            "Queued: $a apps, $l locs, $m markers",
            "Last sync: $lastSync",
            "Result: ${config.lastSyncStatus}",
            "Location: ${config.lastLocationSummary}"
        )
        if (extraLine.isNotBlank()) lines.add(extraLine)
        statusBox.text = lines.joinToString("\n")
    }

    private fun runTestHealth() {
        statusBox.text = "Testing connection to ${config.hubUrl}..."
        thread {
            val res = HubUploader.testHealth(config.hubUrl, config.token)
            runOnUiThread {
                refreshStatusText("Health: ${res.message}")
            }
        }
    }

    private fun runSyncNow() {
        statusBox.text = "Collecting usage & syncing..."
        thread {
            val spool = SpoolDb(this)
            try {
                val collected = UsageCollector.collect(this, config, spool)
                val res = HubUploader.flushSpool(config, spool)
                runOnUiThread {
                    refreshStatusText("Collected $collected new events -> ${res.message}")
                }
            } finally {
                spool.close()
            }
        }
    }

    private fun logQuickMarker(tag: String) {
        thread {
            val spool = SpoolDb(this)
            try {
                val nowSec = System.currentTimeMillis() / 1000.0
                val loc = LocationService.bestLastKnownLocation(this)
                val md = MessageDigest.getInstance("SHA-1")
                val uid = md.digest("${config.deviceId}|$tag|${nowSec.toLong()}".toByteArray())
                    .joinToString("") { "%02x".format(it) }.take(28)
                val obj = JSONObject().apply {
                    put("marker_uid", uid)
                    put("ts", nowSec)
                    put("tag", tag)
                    put("note", "mobile:${config.profile}")
                    if (loc != null) {
                        put("lat", loc.latitude)
                        put("lon", loc.longitude)
                    }
                }
                spool.enqueueMarker(uid, obj)
                val res = HubUploader.flushSpool(config, spool)
                runOnUiThread {
                    refreshStatusText("Logged marker '$tag': ${res.message}")
                }
            } finally {
                spool.close()
            }
        }
    }
}
