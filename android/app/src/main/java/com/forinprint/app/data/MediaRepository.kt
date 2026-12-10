package com.forinprint.app.data

import android.content.ContentUris
import android.content.Context
import android.net.Uri
import android.os.Build
import android.provider.MediaStore
import android.provider.OpenableColumns
import com.forinprint.app.model.ImageFolder
import com.forinprint.app.model.LocalDocumentItem
import com.forinprint.app.model.LocalImageItem
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

/**
 * 本地媒体与文件读取仓库：
 * 1. 扫描手机「最近文档」（PDF / Word / Excel / PPT / TXT，标注微信、QQ、下载等来源目录）
 * 2. 读取手机「相册与相关图片文件夹」（按文件夹分组：全部图片、相机、微信、截屏、QQ、下载等）
 */
object MediaRepository {
    const val ALL_IMAGES_BUCKET_ID = "__ALL__"

    private val docExtensions = setOf("pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "rtf", "txt", "md")

    private fun friendlyFolderName(rawBucket: String): String {
        val lower = rawBucket.lowercase()
        return when {
            lower == "camera" || lower == "dcim" -> "相机 ($rawBucket)"
            lower.contains("weixin") || lower.contains("wechat") -> "微信 ($rawBucket)"
            lower.contains("screenshot") -> "截屏 ($rawBucket)"
            lower.contains("qq_images") || lower == "qq" -> "QQ ($rawBucket)"
            lower == "download" || lower == "downloads" -> "下载 ($rawBucket)"
            lower == "pictures" -> "图片 ($rawBucket)"
            lower.isBlank() -> "其他图片"
            else -> rawBucket
        }
    }

    private fun friendlyDocSource(relPath: String): String {
        val lower = relPath.lowercase()
        return when {
            lower.contains("weixin") || lower.contains("wechat") || lower.contains("micromsg") -> "微信文档"
            lower.contains("qqfile") || lower.contains("tencent/qq") -> "QQ 文件"
            lower.contains("dingtalk") -> "钉钉文件"
            lower.contains("download") -> "下载目录"
            lower.contains("documents") -> "我的文档"
            relPath.isBlank() -> "本地存储"
            else -> relPath.trim('/').substringBeforeLast('/').ifBlank { relPath.trim('/') }
        }
    }

    suspend fun loadRecentDocuments(context: Context, limit: Int = 120): List<LocalDocumentItem> =
        withContext(Dispatchers.IO) {
            val result = mutableListOf<LocalDocumentItem>()
            val collection = MediaStore.Files.getContentUri("external")

            val pathColumn = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                MediaStore.MediaColumns.RELATIVE_PATH
            } else {
                @Suppress("DEPRECATION")
                MediaStore.MediaColumns.DATA
            }

            val projection = arrayOf(
                MediaStore.Files.FileColumns._ID,
                MediaStore.MediaColumns.DISPLAY_NAME,
                MediaStore.MediaColumns.SIZE,
                MediaStore.MediaColumns.DATE_MODIFIED,
                MediaStore.MediaColumns.MIME_TYPE,
                pathColumn,
            )

            val sortOrder = "${MediaStore.MediaColumns.DATE_MODIFIED} DESC"

            runCatching {
                context.contentResolver.query(collection, projection, null, null, sortOrder)?.use { cursor ->
                    val idIdx = cursor.getColumnIndexOrThrow(MediaStore.Files.FileColumns._ID)
                    val nameIdx = cursor.getColumnIndexOrThrow(MediaStore.MediaColumns.DISPLAY_NAME)
                    val sizeIdx = cursor.getColumnIndexOrThrow(MediaStore.MediaColumns.SIZE)
                    val dateIdx = cursor.getColumnIndexOrThrow(MediaStore.MediaColumns.DATE_MODIFIED)
                    val mimeIdx = cursor.getColumnIndexOrThrow(MediaStore.MediaColumns.MIME_TYPE)
                    val pathIdx = cursor.getColumnIndex(pathColumn)

                    while (cursor.moveToNext() && result.size < limit) {
                        val name = cursor.getString(nameIdx) ?: continue
                        val ext = name.substringAfterLast('.', "").lowercase()
                        if (ext !in docExtensions) continue
                        val size = cursor.getLong(sizeIdx)
                        if (size <= 0L) continue

                        val id = cursor.getLong(idIdx)
                        val uri = ContentUris.withAppendedId(collection, id)
                        val rawPath = if (pathIdx >= 0) cursor.getString(pathIdx) ?: "" else ""
                        result.add(
                            LocalDocumentItem(
                                uri = uri,
                                displayName = name,
                                ext = ext,
                                sizeBytes = size,
                                modifiedSeconds = cursor.getLong(dateIdx),
                                folderLabel = friendlyDocSource(rawPath),
                                mimeType = cursor.getString(mimeIdx) ?: "application/octet-stream",
                            )
                        )
                    }
                }
            }
            result
        }

    suspend fun loadImagesAndFolders(context: Context): Pair<List<ImageFolder>, List<LocalImageItem>> =
        withContext(Dispatchers.IO) {
            val images = mutableListOf<LocalImageItem>()
            val bucketMap = linkedMapOf<String, MutableList<LocalImageItem>>()

            val collection = MediaStore.Images.Media.EXTERNAL_CONTENT_URI
            val projection = arrayOf(
                MediaStore.Images.Media._ID,
                MediaStore.Images.Media.DISPLAY_NAME,
                MediaStore.Images.Media.BUCKET_ID,
                MediaStore.Images.Media.BUCKET_DISPLAY_NAME,
                MediaStore.Images.Media.SIZE,
                MediaStore.Images.Media.DATE_MODIFIED,
                MediaStore.Images.Media.WIDTH,
                MediaStore.Images.Media.HEIGHT,
            )
            val sortOrder = "${MediaStore.Images.Media.DATE_MODIFIED} DESC"

            runCatching {
                context.contentResolver.query(collection, projection, null, null, sortOrder)?.use { cursor ->
                    val idIdx = cursor.getColumnIndexOrThrow(MediaStore.Images.Media._ID)
                    val nameIdx = cursor.getColumnIndexOrThrow(MediaStore.Images.Media.DISPLAY_NAME)
                    val bIdIdx = cursor.getColumnIndex(MediaStore.Images.Media.BUCKET_ID)
                    val bNameIdx = cursor.getColumnIndex(MediaStore.Images.Media.BUCKET_DISPLAY_NAME)
                    val sizeIdx = cursor.getColumnIndexOrThrow(MediaStore.Images.Media.SIZE)
                    val dateIdx = cursor.getColumnIndexOrThrow(MediaStore.Images.Media.DATE_MODIFIED)
                    val wIdx = cursor.getColumnIndex(MediaStore.Images.Media.WIDTH)
                    val hIdx = cursor.getColumnIndex(MediaStore.Images.Media.HEIGHT)

                    while (cursor.moveToNext() && images.size < 600) {
                        val size = cursor.getLong(sizeIdx)
                        if (size <= 0L) continue
                        val id = cursor.getLong(idIdx)
                        val uri = ContentUris.withAppendedId(collection, id)
                        val bucketId = if (bIdIdx >= 0) cursor.getString(bIdIdx) ?: "other" else "other"
                        val rawBucketName = if (bNameIdx >= 0) cursor.getString(bNameIdx) ?: "其他图片" else "其他图片"

                        val item = LocalImageItem(
                            uri = uri,
                            displayName = cursor.getString(nameIdx) ?: "image_$id.jpg",
                            bucketId = bucketId,
                            bucketName = friendlyFolderName(rawBucketName),
                            sizeBytes = size,
                            modifiedSeconds = cursor.getLong(dateIdx),
                            width = if (wIdx >= 0) cursor.getInt(wIdx) else 0,
                            height = if (hIdx >= 0) cursor.getInt(hIdx) else 0,
                        )
                        images.add(item)
                        bucketMap.getOrPut(bucketId) { mutableListOf() }.add(item)
                    }
                }
            }

            val folders = mutableListOf<ImageFolder>()
            folders.add(
                ImageFolder(
                    bucketId = ALL_IMAGES_BUCKET_ID,
                    displayName = "全部图片",
                    count = images.size,
                    coverUri = images.firstOrNull()?.uri,
                )
            )
            for ((bId, list) in bucketMap) {
                folders.add(
                    ImageFolder(
                        bucketId = bId,
                        displayName = list.first().bucketName,
                        count = list.size,
                        coverUri = list.firstOrNull()?.uri,
                    )
                )
            }

            folders to images
        }

    fun resolveDisplayName(context: Context, uri: Uri, fallback: String): String {
        runCatching {
            context.contentResolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)?.use { c ->
                if (c.moveToFirst()) {
                    val name = c.getString(0)
                    if (!name.isNullOrBlank()) return name
                }
            }
        }
        return fallback
    }
}
