package com.forinprint.app.data

import android.content.Context
import android.net.Uri
import com.forinprint.app.model.*
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.MediaType.Companion.toMediaTypeOrNull
import okhttp3.MultipartBody
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONArray
import org.json.JSONObject
import java.util.concurrent.TimeUnit

/**
 * ForinPrint 核心网络仓库：
 * 自动融合「局域网账号直连」与「云中继远程通道」，全程免扫码、免记网址。
 */
class ForinPrintRepository(private val context: Context) {

    private val client = OkHttpClient.Builder()
        .connectTimeout(12, TimeUnit.SECONDS)
        .readTimeout(90, TimeUnit.SECONDS)
        .writeTimeout(90, TimeUnit.SECONDS)
        .build()

    private val jsonType = "application/json; charset=utf-8".toMediaType()

    private fun parsePrinters(arr: JSONArray?): List<PrinterInfo> {
        val list = mutableListOf<PrinterInfo>()
        if (arr == null) return list
        for (i in 0 until arr.length()) {
            val o = arr.optJSONObject(i) ?: continue
            list.add(
                PrinterInfo(
                    name = o.optString("name"),
                    statusText = o.optString("status_text", "就绪"),
                    isReady = o.optBoolean("is_ready", true),
                    isDefault = o.optBoolean("is_default", false),
                )
            )
        }
        return list
    }

    private fun parseJobs(arr: JSONArray?): List<PrintJobItem> {
        val list = mutableListOf<PrintJobItem>()
        if (arr == null) return list
        for (i in 0 until arr.length()) {
            val o = arr.optJSONObject(i) ?: continue
            list.add(
                PrintJobItem(
                    id = o.optString("id"),
                    mediaType = o.optString("media_type", "document"),
                    filename = o.optString("filename"),
                    printer = o.optString("printer"),
                    copies = o.optInt("copies", 1),
                    pageRange = o.optString("page_range", ""),
                    status = o.optString("status", "queued"),
                    printedPages = o.optInt("printed_pages", 0),
                    marginTop = o.optDouble("margin_top", 10.0).toFloat(),
                    marginBottom = o.optDouble("margin_bottom", 10.0).toFloat(),
                    marginLeft = o.optDouble("margin_left", 10.0).toFloat(),
                    marginRight = o.optDouble("margin_right", 10.0).toFloat(),
                    createdAt = o.optString("created_at", ""),
                    error = o.optString("error", ""),
                    canReprint = o.optBoolean("can_reprint", false),
                )
            )
        }
        return list
    }

    private fun executeJson(req: Request): JSONObject {
        client.newCall(req).execute().use { resp ->
            val body = resp.body?.string().orEmpty()
            val obj = runCatching { JSONObject(body) }.getOrDefault(JSONObject())
            if (!resp.isSuccessful) {
                val detail = obj.optString("detail").ifBlank { "请求失败 (${resp.code})" }
                throw IllegalStateException(detail)
            }
            return obj
        }
    }

    /** 云中继账号登录或注册（云地址为空时跳过云登录，走纯局域网账号绑定） */
    suspend fun authenticateAccount(
        username: String,
        password: String,
        cloudServerUrl: String,
        register: Boolean,
    ): String = withContext(Dispatchers.IO) {
        val cleanUrl = cloudServerUrl.trim().trimEnd('/')
        if (cleanUrl.isBlank()) return@withContext ""
        val path = if (register) "/api/auth/register" else "/api/auth/login"
        val payload = JSONObject().apply {
            put("username", username.trim())
            put("password", password)
        }.toString()
        val req = Request.Builder()
            .url("$cleanUrl$path")
            .post(payload.toRequestBody(jsonType))
            .build()
        val res = executeJson(req)
        res.optString("token")
    }

    /** 验证并获取局域网主机的免密会话令牌 */
    private fun verifyLanHost(baseUrl: String, username: String, password: String): String? {
        val payload = JSONObject().apply {
            put("username", username)
            put("password", password)
        }.toString()
        val req = Request.Builder()
            .url("${baseUrl.trimEnd('/')}/api/account/verify-client")
            .post(payload.toRequestBody(jsonType))
            .build()
        return runCatching {
            val res = executeJson(req)
            res.optString("token", "")
        }.getOrNull()
    }

    /**
     * 智能发现当前账号下所有 Windows 打印主机：
     * 1. 局域网 UDP 广播自动发现
     * 2. 云中继拉取账号绑定设备列表
     * 3. 同 Wi-Fi 优先局域网直连，外网自动回退云中继
     */
    suspend fun discoverAllDevices(session: AccountSession): List<BoundDevice> = withContext(Dispatchers.IO) {
        val merged = linkedMapOf<String, BoundDevice>()

        // 1. 先尝试从云中继拉取绑定设备
        val cloudUrl = session.cloudServerUrl.trim().trimEnd('/')
        if (cloudUrl.isNotBlank() && session.cloudToken.isNotBlank()) {
            runCatching {
                val req = Request.Builder()
                    .url("$cloudUrl/api/devices")
                    .header("Authorization", "Bearer ${session.cloudToken}")
                    .get()
                    .build()
                val res = executeJson(req)
                val arr = res.optJSONArray("devices")
                if (arr != null) {
                    for (i in 0 until arr.length()) {
                        val o = arr.optJSONObject(i) ?: continue
                        val did = o.optString("device_id")
                        if (did.isBlank()) continue
                        val urls = mutableListOf<String>()
                        val uArr = o.optJSONArray("lan_urls")
                        if (uArr != null) {
                            for (j in 0 until uArr.length()) {
                                val u = uArr.optString(j)
                                if (u.isNotBlank()) urls.add(u)
                            }
                        }
                        val online = o.optBoolean("online", false)
                        merged[did] = BoundDevice(
                            deviceId = did,
                            deviceName = o.optString("device_name", "ForinPrint-PC"),
                            accountUsername = session.username,
                            lanUrls = urls,
                            printers = parsePrinters(o.optJSONArray("printers")),
                            defaultPrinter = o.optString("default_printer", ""),
                            online = online,
                            connectionMode = if (online) ConnectionMode.CLOUD else ConnectionMode.OFFLINE,
                        )
                    }
                }
            }
        }

        // 2. 局域网 UDP 自动发现（同 Wi-Fi 下毫秒级直连）
        val lanDevices = LanDiscovery.discover(context, session.username)
        for (dev in lanDevices) {
            val lanUrl = dev.lanUrls.firstOrNull() ?: continue
            val token = verifyLanHost(lanUrl, session.username, session.password) ?: continue
            merged[dev.deviceId] = dev.copy(
                online = true,
                connectionMode = ConnectionMode.LAN,
                activeLanUrl = lanUrl,
                lanToken = token,
            )
        }

        // 3. 若云端给了 lan_urls 但 UDP 广播被路由器拦截，仍直接探测局域网直连
        for ((did, dev) in merged.entries.toList()) {
            if (dev.connectionMode == ConnectionMode.LAN) continue
            for (candidateUrl in dev.lanUrls) {
                val token = verifyLanHost(candidateUrl, session.username, session.password)
                if (token != null) {
                    merged[did] = dev.copy(
                        online = true,
                        connectionMode = ConnectionMode.LAN,
                        activeLanUrl = candidateUrl,
                        lanToken = token,
                    )
                    break
                }
            }
        }

        merged.values.sortedByDescending { it.connectionMode == ConnectionMode.LAN || it.online }
    }

    private fun buildEndpoint(session: AccountSession, device: BoundDevice, lanPath: String, cloudPath: String): Pair<String, Request.Builder> {
        return if (device.connectionMode == ConnectionMode.LAN && !device.activeLanUrl.isNullOrBlank()) {
            val url = "${device.activeLanUrl.trimEnd('/')}$lanPath"
            val builder = Request.Builder().url(url)
            if (!device.lanToken.isNullOrBlank()) {
                builder.header("X-ForinPrint-Token", device.lanToken)
            }
            url to builder
        } else {
            val cloudUrl = session.cloudServerUrl.trim().trimEnd('/')
            val url = "$cloudUrl/api/devices/${device.deviceId}$cloudPath"
            val builder = Request.Builder()
                .url(url)
                .header("Authorization", "Bearer ${session.cloudToken}")
            url to builder
        }
    }

    suspend fun fetchPrinters(session: AccountSession, device: BoundDevice): Pair<List<PrinterInfo>, String> =
        withContext(Dispatchers.IO) {
            val (_, builder) = buildEndpoint(session, device, "/api/printers", "/printers")
            val res = executeJson(builder.get().build())
            val list = parsePrinters(res.optJSONArray("printers"))
            list to res.optString("default_printer", list.firstOrNull()?.name ?: "")
        }

    suspend fun fetchJobs(session: AccountSession, device: BoundDevice): List<PrintJobItem> =
        withContext(Dispatchers.IO) {
            val (_, builder) = buildEndpoint(session, device, "/api/jobs", "/jobs")
            val res = executeJson(builder.get().build())
            parseJobs(res.optJSONArray("jobs"))
        }

    suspend fun submitPrint(
        session: AccountSession,
        device: BoundDevice,
        uri: Uri,
        filename: String,
        mediaType: String,
        mimeType: String,
        options: PrintOptions,
    ): PrintJobItem = withContext(Dispatchers.IO) {
        val bytes = context.contentResolver.openInputStream(uri)?.use { it.readBytes() }
            ?: throw IllegalStateException("无法读取所选文件，请检查存储权限")
        if (bytes.isEmpty()) throw IllegalStateException("所选文件为空")

        val body = MultipartBody.Builder()
            .setType(MultipartBody.FORM)
            .addFormDataPart(
                "file",
                filename,
                bytes.toRequestBody((mimeType.ifBlank { "application/octet-stream" }).toMediaTypeOrNull()),
            )
            .addFormDataPart("filename", filename)
            .addFormDataPart("media_type", mediaType)
            .addFormDataPart("printer", options.printer)
            .addFormDataPart("copies", options.copies.toString())
            .addFormDataPart("page_range", options.pageRange)
            .addFormDataPart("orientation", options.orientation)
            .addFormDataPart("fit_mode", options.fitMode)
            .addFormDataPart("grayscale", options.grayscale.toString())
            .addFormDataPart("dpi", options.dpi.toString())
            .addFormDataPart("margin_top", options.marginTop.toString())
            .addFormDataPart("margin_bottom", options.marginBottom.toString())
            .addFormDataPart("margin_left", options.marginLeft.toString())
            .addFormDataPart("margin_right", options.marginRight.toString())
            .addFormDataPart("source", if (device.connectionMode == ConnectionMode.LAN) "android_lan" else "android_cloud")
            .build()

        val (_, builder) = buildEndpoint(session, device, "/api/print/file", "/print")
        val res = executeJson(builder.post(body).build())
        val jobObj = res.optJSONObject("job") ?: JSONObject()
        parseJobs(JSONArray().put(jobObj)).first()
    }

    suspend fun reprintJob(session: AccountSession, device: BoundDevice, jobId: String) =
        withContext(Dispatchers.IO) {
            val (_, builder) = buildEndpoint(
                session,
                device,
                "/api/jobs/$jobId/reprint",
                "/jobs/$jobId/reprint",
            )
            executeJson(builder.post("{}".toRequestBody(jsonType)).build())
        }

    suspend fun deleteJob(session: AccountSession, device: BoundDevice, jobId: String) =
        withContext(Dispatchers.IO) {
            val (_, builder) = buildEndpoint(
                session,
                device,
                "/api/jobs/$jobId",
                "/jobs/$jobId",
            )
            executeJson(builder.delete().build())
        }
}
