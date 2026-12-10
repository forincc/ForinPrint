package com.forinprint.app.model

import android.net.Uri

data class AccountSession(
    val username: String = "",
    val password: String = "",
    val cloudServerUrl: String = "",
    val cloudToken: String = "",
    val selectedDeviceId: String = "",
    val defaultMarginTop: Float = 10f,
    val defaultMarginBottom: Float = 10f,
    val defaultMarginLeft: Float = 10f,
    val defaultMarginRight: Float = 10f,
) {
    val isLoggedIn: Boolean get() = username.isNotBlank() && password.isNotBlank()
}

data class PrinterInfo(
    val name: String,
    val statusText: String,
    val isReady: Boolean,
    val isDefault: Boolean,
)

enum class ConnectionMode(val label: String) {
    LAN("局域网直连"),
    CLOUD("云中继远程"),
    OFFLINE("离线")
}

data class BoundDevice(
    val deviceId: String,
    val deviceName: String,
    val accountUsername: String,
    val lanUrls: List<String>,
    val printers: List<PrinterInfo>,
    val defaultPrinter: String,
    val online: Boolean,
    val connectionMode: ConnectionMode,
    val activeLanUrl: String? = null,
    val lanToken: String? = null,
)

data class PrintJobItem(
    val id: String,
    val mediaType: String, // "image" | "document"
    val filename: String,
    val printer: String,
    val copies: Int,
    val pageRange: String,
    val status: String, // queued | printing | completed | failed
    val printedPages: Int,
    val marginTop: Float,
    val marginBottom: Float,
    val marginLeft: Float,
    val marginRight: Float,
    val createdAt: String,
    val error: String,
    val canReprint: Boolean,
)

data class LocalDocumentItem(
    val uri: Uri,
    val displayName: String,
    val ext: String,
    val sizeBytes: Long,
    val modifiedSeconds: Long,
    val folderLabel: String,
    val mimeType: String,
)

data class LocalImageItem(
    val uri: Uri,
    val displayName: String,
    val bucketId: String,
    val bucketName: String,
    val sizeBytes: Long,
    val modifiedSeconds: Long,
    val width: Int,
    val height: Int,
)

data class ImageFolder(
    val bucketId: String,
    val displayName: String,
    val count: Int,
    val coverUri: Uri?,
)

data class PrintDraft(
    val uri: Uri,
    val displayName: String,
    val mediaType: String, // "image" | "document"
    val mimeType: String,
    val width: Int = 0,
    val height: Int = 0,
)

data class PrintOptions(
    val printer: String = "",
    val copies: Int = 1,
    val pageRange: String = "",
    val orientation: String = "auto", // auto | portrait | landscape
    val fitMode: String = "fit",      // fit | fill
    val dpi: Int = 300,
    val grayscale: Boolean = true,
    val marginTop: Float = 10f,
    val marginBottom: Float = 10f,
    val marginLeft: Float = 10f,
    val marginRight: Float = 10f,
)
