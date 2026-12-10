package com.ben.telem

import org.json.JSONArray
import org.json.JSONObject
import java.io.BufferedReader
import java.io.InputStreamReader
import java.net.HttpURLConnection
import java.net.URL

object HubUploader {

    data class Result(val ok: Boolean, val code: Int, val message: String)

    fun testHealth(hubUrl: String, token: String): Result {
        return try {
            val url = URL("${hubUrl.trimEnd('/')}/api/v1/health")
            val conn = (url.openConnection() as HttpURLConnection).apply {
                requestMethod = "GET"
                connectTimeout = 8000
                readTimeout = 8000
                setRequestProperty("Authorization", "Bearer $token")
            }
            val code = conn.responseCode
            val body = readBody(conn)
            conn.disconnect()
            if (code == 200) {
                val j = JSONObject(body)
                val cur = j.optJSONObject("current_segment")?.optString("place_name") ?: ""
                val places = j.optInt("places_count", 0)
                val extra = if (cur.isNotBlank()) " | current: $cur" else ""
                Result(true, code, "Connected (v${j.optString("version", "?")}, places=$places$extra)")
            } else {
                Result(false, code, "HTTP $code: ${body.take(160)}")
            }
        } catch (t: Throwable) {
            Result(false, 0, t.message ?: t.javaClass.simpleName)
        }
    }

    fun flushSpool(config: ConfigStore, spool: SpoolDb): Result {
        if (!config.isConfigured()) {
            return Result(false, 0, "Not configured (set URL + token)")
        }

        var sentApps = 0
        var sentLocs = 0
        var sentMarkers = 0

        for (batch in 0 until 20) {
            val apps = spool.peekAppEvents(400)
            val locs = spool.peekLocationPings(200)
            val mks = spool.peekMarkers(100)
            if (apps.isEmpty() && locs.isEmpty() && mks.isEmpty()) {
                break
            }

            val payload = JSONObject().apply {
                put("device_id", config.deviceId)
                put("profile", config.profile)
                put("app_events", JSONArray().apply { apps.forEach { put(it.json) } })
                put("location_pings", JSONArray().apply { locs.forEach { put(it.json) } })
                put("markers", JSONArray().apply { mks.forEach { put(it.json) } })
            }

            val postRes = postBatch(config.hubUrl, config.token, payload)
            if (!postRes.ok) {
                config.lastSyncStatus = "Sync failed: ${postRes.message}"
                return postRes
            }

            spool.deleteIds("queued_app_events", apps.map { it.id })
            spool.deleteIds("queued_location_pings", locs.map { it.id })
            spool.deleteIds("queued_markers", mks.map { it.id })
            sentApps += apps.size
            sentLocs += locs.size
            sentMarkers += mks.size
        }

        val msg = "OK (+$sentApps apps, +$sentLocs locs, +$sentMarkers markers)"
        config.lastSyncMs = System.currentTimeMillis()
        config.lastSyncStatus = msg
        return Result(true, 200, msg)
    }

    private fun postBatch(hubUrl: String, token: String, payload: JSONObject): Result {
        return try {
            val url = URL("${hubUrl.trimEnd('/')}/api/v1/mobile/batch")
            val bytes = payload.toString().toByteArray(Charsets.UTF_8)
            val conn = (url.openConnection() as HttpURLConnection).apply {
                requestMethod = "POST"
                doOutput = true
                connectTimeout = 10000
                readTimeout = 15000
                setRequestProperty("Authorization", "Bearer $token")
                setRequestProperty("Content-Type", "application/json")
                setFixedLengthStreamingMode(bytes.size)
            }
            conn.outputStream.use { it.write(bytes) }
            val code = conn.responseCode
            val body = readBody(conn)
            conn.disconnect()
            if (code in 200..299) {
                Result(true, code, body)
            } else {
                Result(false, code, "HTTP $code: ${body.take(160)}")
            }
        } catch (t: Throwable) {
            Result(false, 0, t.message ?: t.javaClass.simpleName)
        }
    }

    private fun readBody(conn: HttpURLConnection): String {
        val stream = try {
            if (conn.responseCode in 200..299) conn.inputStream else conn.errorStream
        } catch (_: Throwable) {
            null
        } ?: return ""
        return BufferedReader(InputStreamReader(stream)).use { it.readText() }
    }
}
