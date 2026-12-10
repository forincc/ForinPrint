package com.forinprint.app.ui

import android.app.Application
import android.net.Uri
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import com.forinprint.app.data.ForinPrintRepository
import com.forinprint.app.data.MediaRepository
import com.forinprint.app.data.SessionStore
import com.forinprint.app.model.*
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch

data class MainUiState(
    val session: AccountSession = AccountSession(),
    val isAuthBusy: Boolean = false,
    val authError: String? = null,
    val isDiscovering: Boolean = false,
    val devices: List<BoundDevice> = emptyList(),
    val selectedDeviceId: String = "",
    val recentDocuments: List<LocalDocumentItem> = emptyList(),
    val imageFolders: List<ImageFolder> = emptyList(),
    val allImages: List<LocalImageItem> = emptyList(),
    val selectedFolderId: String = MediaRepository.ALL_IMAGES_BUCKET_ID,
    val jobs: List<PrintJobItem> = emptyList(),
    val activeDraft: PrintDraft? = null,
    val isPrinting: Boolean = false,
    val toastMessage: String? = null,
) {
    val activeDevice: BoundDevice?
        get() = devices.firstOrNull { it.deviceId == selectedDeviceId }
            ?: devices.firstOrNull { it.online }
            ?: devices.firstOrNull()
}

class ForinPrintViewModel(application: Application) : AndroidViewModel(application) {
    private val store = SessionStore(application)
    private val repo = ForinPrintRepository(application)

    private val _state = MutableStateFlow(MainUiState(session = store.load()))
    val state: StateFlow<MainUiState> = _state.asStateFlow()

    init {
        val loaded = store.load()
        _state.update { it.copy(session = loaded, selectedDeviceId = loaded.selectedDeviceId) }
        if (loaded.isLoggedIn) {
            refreshDevices()
        }
        refreshLocalMedia()
    }

    fun clearToast() {
        _state.update { it.copy(toastMessage = null) }
    }

    private fun showToast(msg: String) {
        _state.update { it.copy(toastMessage = msg) }
    }

    fun loginOrRegister(
        username: String,
        password: String,
        cloudServerUrl: String,
        register: Boolean,
    ) {
        val u = username.trim()
        if (u.length < 2 || password.length < 4) {
            _state.update { it.copy(authError = "请输入至少 2 位账号与 4 位密码") }
            return
        }
        viewModelScope.launch {
            _state.update { it.copy(isAuthBusy = true, authError = null) }
            try {
                val token = repo.authenticateAccount(u, password, cloudServerUrl, register)
                val nextSession = _state.value.session.copy(
                    username = u,
                    password = password,
                    cloudServerUrl = cloudServerUrl.trim().trimEnd('/'),
                    cloudToken = token,
                )
                store.save(nextSession)
                _state.update { it.copy(session = nextSession, isAuthBusy = false, authError = null) }
                showToast(if (register) "账号注册成功，正在自动连接打印机..." else "登录成功，正在自动发现打印机...")
                refreshDevices()
            } catch (e: Exception) {
                _state.update { it.copy(isAuthBusy = false, authError = e.message ?: "登录失败") }
            }
        }
    }

    fun logout() {
        store.clearAuth()
        _state.update {
            it.copy(
                session = store.load(),
                devices = emptyList(),
                selectedDeviceId = "",
                jobs = emptyList(),
                activeDraft = null,
            )
        }
    }

    fun refreshDevices() {
        val sess = _state.value.session
        if (!sess.isLoggedIn) return
        viewModelScope.launch {
            _state.update { it.copy(isDiscovering = true) }
            try {
                val found = repo.discoverAllDevices(sess)
                val preferred = found.firstOrNull { it.deviceId == _state.value.selectedDeviceId }
                    ?: found.firstOrNull { it.online }
                    ?: found.firstOrNull()
                val nextDeviceId = preferred?.deviceId ?: ""
                if (nextDeviceId.isNotBlank()) {
                    val updatedSess = sess.copy(selectedDeviceId = nextDeviceId)
                    store.save(updatedSess)
                    _state.update { it.copy(session = updatedSess) }
                }
                _state.update {
                    it.copy(
                        devices = found,
                        selectedDeviceId = nextDeviceId,
                        isDiscovering = false,
                    )
                }
                if (preferred != null && preferred.online) {
                    refreshJobs()
                }
            } catch (e: Exception) {
                _state.update { it.copy(isDiscovering = false) }
                showToast("搜索打印机失败：${e.message}")
            }
        }
    }

    fun selectDevice(deviceId: String) {
        val sess = _state.value.session.copy(selectedDeviceId = deviceId)
        store.save(sess)
        _state.update { it.copy(session = sess, selectedDeviceId = deviceId) }
        refreshJobs()
    }

    fun refreshLocalMedia() {
        val app = getApplication<Application>()
        viewModelScope.launch {
            val docs = MediaRepository.loadRecentDocuments(app)
            val (folders, images) = MediaRepository.loadImagesAndFolders(app)
            _state.update {
                it.copy(
                    recentDocuments = docs,
                    imageFolders = folders,
                    allImages = images,
                )
            }
        }
    }

    fun selectImageFolder(bucketId: String) {
        _state.update { it.copy(selectedFolderId = bucketId) }
    }

    fun openDocumentDraft(doc: LocalDocumentItem) {
        _state.update {
            it.copy(
                activeDraft = PrintDraft(
                    uri = doc.uri,
                    displayName = doc.displayName,
                    mediaType = "document",
                    mimeType = doc.mimeType,
                )
            )
        }
    }

    fun openImageDraft(img: LocalImageItem) {
        _state.update {
            it.copy(
                activeDraft = PrintDraft(
                    uri = img.uri,
                    displayName = img.displayName,
                    mediaType = "image",
                    mimeType = "image/*",
                    width = img.width,
                    height = img.height,
                )
            )
        }
    }

    fun openExternalUri(uri: Uri, mediaType: String) {
        val app = getApplication<Application>()
        val fallback = if (mediaType == "image") "photo.jpg" else "document.pdf"
        val name = MediaRepository.resolveDisplayName(app, uri, fallback)
        val mime = app.contentResolver.getType(uri)
            ?: if (mediaType == "image") "image/*" else "application/octet-stream"
        _state.update {
            it.copy(
                activeDraft = PrintDraft(
                    uri = uri,
                    displayName = name,
                    mediaType = mediaType,
                    mimeType = mime,
                )
            )
        }
    }

    fun closeDraft() {
        _state.update { it.copy(activeDraft = null) }
    }

    fun saveDefaultMargins(top: Float, bottom: Float, left: Float, right: Float) {
        val updated = _state.value.session.copy(
            defaultMarginTop = top.coerceIn(0f, 80f),
            defaultMarginBottom = bottom.coerceIn(0f, 80f),
            defaultMarginLeft = left.coerceIn(0f, 80f),
            defaultMarginRight = right.coerceIn(0f, 80f),
        )
        store.save(updated)
        _state.update { it.copy(session = updated) }
        showToast("已保存默认边距设置")
    }

    fun submitDraftPrint(options: PrintOptions) {
        val draft = _state.value.activeDraft ?: return
        val device = _state.value.activeDevice
        if (device == null || !device.online) {
            showToast("未找到在线的 Windows 打印机，请确认电脑已运行 ForinPrint 并登录同一账号")
            return
        }
        viewModelScope.launch {
            _state.update { it.copy(isPrinting = true) }
            try {
                repo.submitPrint(
                    session = _state.value.session,
                    device = device,
                    uri = draft.uri,
                    filename = draft.displayName,
                    mediaType = draft.mediaType,
                    mimeType = draft.mimeType,
                    options = options,
                )
                _state.update { it.copy(isPrinting = false, activeDraft = null) }
                showToast("已发送到 ${device.deviceName} 开始打印！")
                refreshJobs()
            } catch (e: Exception) {
                _state.update { it.copy(isPrinting = false) }
                showToast("打印失败：${e.message}")
            }
        }
    }

    fun refreshJobs() {
        val device = _state.value.activeDevice ?: return
        if (!device.online) return
        viewModelScope.launch {
            runCatching {
                val jobs = repo.fetchJobs(_state.value.session, device)
                _state.update { it.copy(jobs = jobs) }
            }
        }
    }

    fun reprintJob(jobId: String) {
        val device = _state.value.activeDevice ?: return
        viewModelScope.launch {
            try {
                repo.reprintJob(_state.value.session, device, jobId)
                showToast("已重新提交打印任务")
                refreshJobs()
            } catch (e: Exception) {
                showToast("重打失败：${e.message}")
            }
        }
    }

    fun deleteJob(jobId: String) {
        val device = _state.value.activeDevice ?: return
        viewModelScope.launch {
            try {
                repo.deleteJob(_state.value.session, device, jobId)
                refreshJobs()
            } catch (e: Exception) {
                showToast("删除失败：${e.message}")
            }
        }
    }
}
