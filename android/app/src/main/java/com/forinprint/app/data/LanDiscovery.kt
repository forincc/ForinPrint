package com.forinprint.app.data

import android.content.Context
import android.net.wifi.WifiManager
import com.forinprint.app.model.BoundDevice
import com.forinprint.app.model.ConnectionMode
import com.forinprint.app.model.PrinterInfo
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.InetAddress
import java.net.NetworkInterface
import java.security.MessageDigest
import java.util.UUID

/**
 * 局域网 UDP 自动发现器：
 * 同 Wi-Fi 下按登录账号哈希广播探测，自动发现已绑定该账号的 Windows ForinPrint 主机，
 * 无需扫码、无需记住或手动输入 IP/网址。
 */
object LanDiscovery {
    private const val DISCOVERY_PORT = 18899

    private fun sha256Lower(input: String): String {
        val digest = MessageDigest.getInstance("SHA-256")
            .digest(input.trim().lowercase().toByteArray(Charsets.UTF_8))
        return digest.joinToString("") { "%02x".format(it) }
    }

    private fun broadcastAddresses(): List<InetAddress> {
        val targets = mutableSetOf<InetAddress>()
        runCatching { targets.add(InetAddress.getByName("255.255.255.255")) }
        runCatching {
            val interfaces = NetworkInterface.getNetworkInterfaces()
            while (interfaces.hasMoreElements()) {
                val iface = interfaces.nextElement()
                if (!iface.isUp || iface.isLoopback) continue
                for (addr in iface.interfaceAddresses) {
                    addr.broadcast?.let { targets.add(it) }
                }
            }
        }
        return targets.toList()
    }

    suspend fun discover(
        context: Context,
        username: String,
        timeoutMs: Int = 1800,
    ): List<BoundDevice> = withContext(Dispatchers.IO) {
        val wifiManager = context.applicationContext.getSystemService(Context.WIFI_SERVICE) as? WifiManager
        val multicastLock = runCatching {
            wifiManager?.createMulticastLock("forinprint_lan_lock")?.apply {
                setReferenceCounted(false)
                acquire()
            }
        }.getOrNull()

        val found = linkedMapOf<String, BoundDevice>()
        val nonce = UUID.randomUUID().toString().take(8)
        val payload = JSONObject().apply {
            put("type", "forinprint_discover")
            put("account_hash", if (username.isNotBlank()) sha256Lower(username) else "")
            put("nonce", nonce)
        }.toString().toByteArray(Charsets.UTF_8)

        var socket: DatagramSocket? = null
        try {
            socket = DatagramSocket().apply {
                broadcast = true
                soTimeout = 350
            }
            val targets = broadcastAddresses()
            // 发送两次广播提高无线网络发现成功率
            repeat(2) {
                for (target in targets) {
                    runCatching {
                        socket.send(DatagramPacket(payload, payload.size, target, DISCOVERY_PORT))
                    }
                }
            }

            val deadline = System.currentTimeMillis() + timeoutMs
            val buf = ByteArray(8192)
            while (System.currentTimeMillis() < deadline) {
                val packet = DatagramPacket(buf, buf.size)
                try {
                    socket.receive(packet)
                } catch (_: Exception) {
                    continue
                }
                val raw = String(packet.data, 0, packet.length, Charsets.UTF_8)
                runCatching {
                    val obj = JSONObject(raw)
                    if (obj.optString("type") != "forinprint_offer") return@runCatching
                    val deviceId = obj.optString("device_id")
                    if (deviceId.isBlank()) return@runCatching
                    val port = obj.optInt("port", 8899)
                    val senderIp = packet.address.hostAddress ?: ""

                    val urls = mutableListOf<String>()
                    if (senderIp.isNotBlank()) {
                        urls.add("http://$senderIp:$port")
                    }
                    val arr = obj.optJSONArray("lan_urls")
                    if (arr != null) {
                        for (i in 0 until arr.length()) {
                            val u = arr.optString(i)
                            if (u.isNotBlank() && u !in urls) urls.add(u)
                        }
                    }

                    val printers = mutableListOf<PrinterInfo>()
                    val pArr = obj.optJSONArray("printers")
                    if (pArr != null) {
                        for (i in 0 until pArr.length()) {
                            val p = pArr.optJSONObject(i) ?: continue
                            printers.add(
                                PrinterInfo(
                                    name = p.optString("name"),
                                    statusText = p.optString("status_text", "就绪"),
                                    isReady = p.optBoolean("is_ready", true),
                                    isDefault = p.optBoolean("is_default", false),
                                )
                            )
                        }
                    }

                    found[deviceId] = BoundDevice(
                        deviceId = deviceId,
                        deviceName = obj.optString("device_name", "ForinPrint-PC"),
                        accountUsername = obj.optString("account_username", ""),
                        lanUrls = urls,
                        printers = printers,
                        defaultPrinter = obj.optString("default_printer", printers.firstOrNull()?.name ?: ""),
                        online = true,
                        connectionMode = ConnectionMode.LAN,
                        activeLanUrl = urls.firstOrNull(),
                    )
                }
            }
        } finally {
            runCatching { socket?.close() }
            runCatching { multicastLock?.release() }
        }

        found.values.toList()
    }
}
