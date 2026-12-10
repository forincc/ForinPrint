package com.forinprint.app

import android.Manifest
import android.os.Build
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.compose.setContent
import androidx.activity.result.PickVisualMediaRequest
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.*
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Description
import androidx.compose.material.icons.filled.ListAlt
import androidx.compose.material.icons.filled.Person
import androidx.compose.material.icons.filled.PhotoLibrary
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontWeight
import androidx.lifecycle.viewmodel.compose.viewModel
import com.forinprint.app.ui.*

class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContent {
            MaterialTheme(colorScheme = lightColorScheme()) {
                ForinPrintRootApp()
            }
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun ForinPrintRootApp(vm: ForinPrintViewModel = viewModel()) {
    val state by vm.state.collectAsState()
    val snackbarHostState = remember { SnackbarHostState() }
    var currentTab by remember { mutableIntStateOf(0) }

    // 首次进入申请读取相册与本地文档权限
    val permLauncher = rememberLauncherForActivityResult(
        ActivityResultContracts.RequestMultiplePermissions()
    ) {
        vm.refreshLocalMedia()
    }

    LaunchedEffect(Unit) {
        val perms = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            arrayOf(Manifest.permission.READ_MEDIA_IMAGES)
        } else {
            arrayOf(Manifest.permission.READ_EXTERNAL_STORAGE)
        }
        permLauncher.launch(perms)
    }

    // 系统文档选择器（SAF：支持任意位置的 PDF/Word/Excel/PPT/TXT）
    val docPickerLauncher = rememberLauncherForActivityResult(
        ActivityResultContracts.OpenDocument()
    ) { uri ->
        if (uri != null) vm.openExternalUri(uri, "document")
    }

    // 系统相册选择器（Photo Picker）
    val photoPickerLauncher = rememberLauncherForActivityResult(
        ActivityResultContracts.PickVisualMedia()
    ) { uri ->
        if (uri != null) vm.openExternalUri(uri, "image")
    }

    LaunchedEffect(state.toastMessage) {
        val msg = state.toastMessage
        if (!msg.isNullOrBlank()) {
            snackbarHostState.showSnackbar(msg)
            vm.clearToast()
        }
    }

    if (!state.session.isLoggedIn) {
        LoginScreen(
            initialCloudUrl = state.session.cloudServerUrl,
            isBusy = state.isAuthBusy,
            error = state.authError,
            onLogin = { u, p, url, reg -> vm.loginOrRegister(u, p, url, reg) },
        )
        return
    }

    val draft = state.activeDraft
    if (draft != null) {
        PrintConfigScreen(
            draft = draft,
            session = state.session,
            activeDevice = state.activeDevice,
            isPrinting = state.isPrinting,
            onBack = { vm.closeDraft() },
            onSubmitPrint = { opts -> vm.submitDraftPrint(opts) },
        )
        return
    }

    val activeDevice = state.activeDevice

    Scaffold(
        snackbarHost = { SnackbarHost(snackbarHostState) },
        topBar = {
            TopAppBar(
                title = {
                    Column {
                        Text("ForinPrint", fontWeight = FontWeight.Bold)
                        Text(
                            text = if (activeDevice != null && activeDevice.online) {
                                "${activeDevice.deviceName} · ${activeDevice.connectionMode.label}"
                            } else if (state.isDiscovering) {
                                "正在按账号自动搜索打印机..."
                            } else {
                                "未找到在线打印主机（点击「账号」刷新）"
                            },
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    }
                },
            )
        },
        bottomBar = {
            NavigationBar {
                NavigationBarItem(
                    selected = currentTab == 0,
                    onClick = { currentTab = 0 },
                    icon = { Icon(Icons.Default.Description, contentDescription = null) },
                    label = { Text("最近文档") },
                )
                NavigationBarItem(
                    selected = currentTab == 1,
                    onClick = { currentTab = 1 },
                    icon = { Icon(Icons.Default.PhotoLibrary, contentDescription = null) },
                    label = { Text("相册图片") },
                )
                NavigationBarItem(
                    selected = currentTab == 2,
                    onClick = {
                        currentTab = 2
                        vm.refreshJobs()
                    },
                    icon = { Icon(Icons.Default.ListAlt, contentDescription = null) },
                    label = { Text("任务队列") },
                )
                NavigationBarItem(
                    selected = currentTab == 3,
                    onClick = { currentTab = 3 },
                    icon = { Icon(Icons.Default.Person, contentDescription = null) },
                    label = { Text("账号") },
                )
            }
        },
    ) { padding ->
        Box(
            modifier = Modifier
                .fillMaxSize()
                .padding(padding),
        ) {
            when (currentTab) {
                0 -> RecentDocumentsScreen(
                    documents = state.recentDocuments,
                    onPickSystemDocument = {
                        docPickerLauncher.launch(
                            arrayOf(
                                "application/pdf",
                                "application/msword",
                                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                                "application/vnd.ms-excel",
                                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                                "application/vnd.ms-powerpoint",
                                "application/vnd.openxmlformats-officedocument.presentationml.presentation",
                                "text/plain",
                                "*/*",
                            )
                        )
                    },
                    onRefresh = { vm.refreshLocalMedia() },
                    onSelectDocument = { vm.openDocumentDraft(it) },
                )
                1 -> ImageGalleryScreen(
                    folders = state.imageFolders,
                    images = state.allImages,
                    selectedFolderId = state.selectedFolderId,
                    onSelectFolder = { vm.selectImageFolder(it) },
                    onOpenSystemPhotoPicker = {
                        photoPickerLauncher.launch(
                            PickVisualMediaRequest(ActivityResultContracts.PickVisualMedia.ImageOnly)
                        )
                    },
                    onRefresh = { vm.refreshLocalMedia() },
                    onSelectImage = { vm.openImageDraft(it) },
                )
                2 -> QueueScreen(
                    jobs = state.jobs,
                    onRefresh = { vm.refreshJobs() },
                    onReprint = { vm.reprintJob(it) },
                    onDelete = { vm.deleteJob(it) },
                )
                3 -> AccountScreen(
                    session = state.session,
                    devices = state.devices,
                    selectedDeviceId = state.selectedDeviceId,
                    isDiscovering = state.isDiscovering,
                    onRefreshDevices = { vm.refreshDevices() },
                    onSelectDevice = { vm.selectDevice(it) },
                    onSaveDefaultMargins = { t, b, l, r -> vm.saveDefaultMargins(t, b, l, r) },
                    onLogout = { vm.logout() },
                )
            }
        }
    }
}
