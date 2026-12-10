package com.forinprint.app.ui

import android.graphics.Bitmap
import android.graphics.pdf.PdfRenderer
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.Description
import androidx.compose.material.icons.filled.Print
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.shadow
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.ColorFilter
import androidx.compose.ui.graphics.ColorMatrix
import androidx.compose.ui.graphics.PathEffect
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import coil.compose.AsyncImage
import com.forinprint.app.model.AccountSession
import com.forinprint.app.model.BoundDevice
import com.forinprint.app.model.PrintDraft
import com.forinprint.app.model.PrintOptions
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun PrintConfigScreen(
    draft: PrintDraft,
    session: AccountSession,
    activeDevice: BoundDevice?,
    isPrinting: Boolean,
    onBack: () -> Unit,
    onSubmitPrint: (PrintOptions) -> Unit,
) {
    val context = LocalContext.current
    val printers = activeDevice?.printers ?: emptyList()

    var selectedPrinter by remember(activeDevice) {
        mutableStateOf(activeDevice?.defaultPrinter?.ifBlank { printers.firstOrNull()?.name ?: "" } ?: "")
    }
    var printerExpanded by remember { mutableStateOf(false) }

    var copies by remember { mutableIntStateOf(1) }
    var pageRange by remember { mutableStateOf("") }
    var orientation by remember { mutableStateOf("auto") } // auto | portrait | landscape
    var fitMode by remember { mutableStateOf("fit") }      // fit | fill
    var dpi by remember { mutableIntStateOf(300) }
    var grayscale by remember { mutableStateOf(true) }

    // 上、下、左、右独立边距（毫米）
    var marginTop by remember { mutableStateOf(session.defaultMarginTop.toString()) }
    var marginBottom by remember { mutableStateOf(session.defaultMarginBottom.toString()) }
    var marginLeft by remember { mutableStateOf(session.defaultMarginLeft.toString()) }
    var marginRight by remember { mutableStateOf(session.defaultMarginRight.toString()) }
    var syncMargins by remember { mutableStateOf(false) }

    fun parseMm(raw: String): Float = (raw.toFloatOrNull() ?: 0f).coerceIn(0f, 80f)

    val topMm = parseMm(marginTop)
    val bottomMm = parseMm(marginBottom)
    val leftMm = parseMm(marginLeft)
    val rightMm = parseMm(marginRight)

    fun updateMargin(side: String, newValue: String) {
        if (syncMargins) {
            marginTop = newValue
            marginBottom = newValue
            marginLeft = newValue
            marginRight = newValue
        } else {
            when (side) {
                "top" -> marginTop = newValue
                "bottom" -> marginBottom = newValue
                "left" -> marginLeft = newValue
                "right" -> marginRight = newValue
            }
        }
    }

    // 若为 PDF 文档，使用系统 PdfRenderer 渲染首页高清预览图
    var pdfBitmap by remember(draft.uri) { mutableStateOf<Bitmap?>(null) }
    LaunchedEffect(draft.uri) {
        if (draft.mediaType == "document" && draft.displayName.lowercase().endsWith(".pdf")) {
            pdfBitmap = withContext(Dispatchers.IO) {
                runCatching {
                    context.contentResolver.openFileDescriptor(draft.uri, "r")?.use { pfd ->
                        PdfRenderer(pfd).use { renderer ->
                            if (renderer.pageCount > 0) {
                                renderer.openPage(0).use { page ->
                                    val w = 700
                                    val h = (page.height.toFloat() / page.width.coerceAtLeast(1) * w).toInt().coerceIn(200, 1100)
                                    val bmp = Bitmap.createBitmap(w, h, Bitmap.Config.ARGB_8888)
                                    bmp.eraseColor(android.graphics.Color.WHITE)
                                    page.render(bmp, null, null, PdfRenderer.Page.RENDER_MODE_FOR_DISPLAY)
                                    bmp
                                }
                            } else null
                        }
                    }
                }.getOrNull()
            }
        } else {
            pdfBitmap = null
        }
    }

    val isLandscapePreview = remember(orientation, draft.width, draft.height) {
        when (orientation) {
            "landscape" -> true
            "portrait" -> false
            else -> draft.width > draft.height && draft.width > 0
        }
    }

    Scaffold(
        topBar = {
            TopAppBar(
                title = {
                    Column {
                        Text(
                            text = if (draft.mediaType == "image") "图片打印设置" else "文档打印设置",
                            style = MaterialTheme.typography.titleMedium,
                            fontWeight = FontWeight.Bold,
                        )
                        Text(
                            text = draft.displayName,
                            style = MaterialTheme.typography.bodySmall,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    }
                },
                navigationIcon = {
                    IconButton(onClick = onBack) {
                        Icon(Icons.AutoMirrored.Filled.ArrowBack, contentDescription = "返回")
                    }
                },
            )
        },
        bottomBar = {
            Surface(shadowElevation = 8.dp) {
                Box(
                    modifier = Modifier
                        .fillMaxWidth()
                        .padding(16.dp),
                ) {
                    Button(
                        onClick = {
                            onSubmitPrint(
                                PrintOptions(
                                    printer = selectedPrinter,
                                    copies = copies,
                                    pageRange = if (draft.mediaType == "document") pageRange.trim() else "",
                                    orientation = orientation,
                                    fitMode = fitMode,
                                    dpi = dpi,
                                    grayscale = grayscale,
                                    marginTop = topMm,
                                    marginBottom = bottomMm,
                                    marginLeft = leftMm,
                                    marginRight = rightMm,
                                )
                            )
                        },
                        enabled = !isPrinting && activeDevice?.online == true,
                        modifier = Modifier
                            .fillMaxWidth()
                            .height(52.dp),
                    ) {
                        if (isPrinting) {
                            CircularProgressIndicator(
                                modifier = Modifier.size(20.dp),
                                strokeWidth = 2.dp,
                                color = MaterialTheme.colorScheme.onPrimary,
                            )
                            Spacer(Modifier.width(8.dp))
                            Text("正在发送打印任务...")
                        } else {
                            Icon(Icons.Default.Print, contentDescription = null)
                            Spacer(Modifier.width(8.dp))
                            Text(
                                if (activeDevice?.online == true) "立即发送到打印机"
                                else "未连接在线打印机"
                            )
                        }
                    }
                }
            }
        },
    ) { padding ->
        Column(
            modifier = Modifier
                .fillMaxSize()
                .padding(padding)
                .verticalScroll(rememberScrollState())
                .padding(horizontal = 16.dp, vertical = 12.dp),
            verticalArrangement = Arrangement.spacedBy(14.dp),
        ) {
            // ==================== 1. 实时 A4 边距可视化预览 ====================
            Card(
                colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surfaceVariant),
            ) {
                Column(
                    modifier = Modifier
                        .fillMaxWidth()
                        .padding(14.dp),
                    horizontalAlignment = Alignment.CenterHorizontally,
                ) {
                    A4MarginPreviewBox(
                        draft = draft,
                        pdfBitmap = pdfBitmap,
                        isLandscape = isLandscapePreview,
                        fitMode = fitMode,
                        grayscale = grayscale,
                        topMm = topMm,
                        bottomMm = bottomMm,
                        leftMm = leftMm,
                        rightMm = rightMm,
                    )
                    Spacer(Modifier.height(8.dp))
                    Text(
                        text = "A4 边距预览：上 ${topMm} · 下 ${bottomMm} · 左 ${leftMm} · 右 ${rightMm} mm",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
            }

            // ==================== 2. 上下左右独立边距设置 ====================
            ElevatedCard {
                Column(
                    modifier = Modifier
                        .fillMaxWidth()
                        .padding(14.dp),
                    verticalArrangement = Arrangement.spacedBy(10.dp),
                ) {
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.SpaceBetween,
                    ) {
                        Text(
                            text = "纸张边距设置 (mm，上下左右独立)",
                            style = MaterialTheme.typography.titleSmall,
                            fontWeight = FontWeight.Bold,
                        )
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            Text("四边同步", style = MaterialTheme.typography.bodySmall)
                            Spacer(Modifier.width(4.dp))
                            Switch(checked = syncMargins, onCheckedChange = { syncMargins = it })
                        }
                    }

                    // 快捷预设
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        listOf("无边距 0" to "0", "窄 5" to "5", "标准 10" to "10", "宽 20" to "20").forEach { (label, v) ->
                            AssistChip(
                                onClick = {
                                    marginTop = v
                                    marginBottom = v
                                    marginLeft = v
                                    marginRight = v
                                },
                                label = { Text(label, style = MaterialTheme.typography.labelSmall) },
                            )
                        }
                    }

                    // 2x2 独立输入：上、下、左、右
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.spacedBy(10.dp),
                    ) {
                        MarginNumberField(
                            label = "上边距 (mm)",
                            value = marginTop,
                            onValueChange = { updateMargin("top", it) },
                            modifier = Modifier.weight(1f),
                        )
                        MarginNumberField(
                            label = "下边距 (mm)",
                            value = marginBottom,
                            onValueChange = { updateMargin("bottom", it) },
                            modifier = Modifier.weight(1f),
                        )
                    }
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.spacedBy(10.dp),
                    ) {
                        MarginNumberField(
                            label = "左边距 (mm)",
                            value = marginLeft,
                            onValueChange = { updateMargin("left", it) },
                            modifier = Modifier.weight(1f),
                        )
                        MarginNumberField(
                            label = "右边距 (mm)",
                            value = marginRight,
                            onValueChange = { updateMargin("right", it) },
                            modifier = Modifier.weight(1f),
                        )
                    }
                }
            }

            // ==================== 3. 目标打印机与打印参数 ====================
            ElevatedCard {
                Column(
                    modifier = Modifier
                        .fillMaxWidth()
                        .padding(14.dp),
                    verticalArrangement = Arrangement.spacedBy(12.dp),
                ) {
                    Text(
                        text = "打印参数",
                        style = MaterialTheme.typography.titleSmall,
                        fontWeight = FontWeight.Bold,
                    )

                    ExposedDropdownMenuBox(
                        expanded = printerExpanded,
                        onExpandedChange = { printerExpanded = !printerExpanded },
                    ) {
                        OutlinedTextField(
                            value = selectedPrinter.ifBlank { "未检测到打印机" },
                            onValueChange = {},
                            readOnly = true,
                            label = { Text("目标打印机") },
                            trailingIcon = { ExposedDropdownMenuDefaults.TrailingIcon(expanded = printerExpanded) },
                            modifier = Modifier
                                .menuAnchor()
                                .fillMaxWidth(),
                        )
                        ExposedDropdownMenu(
                            expanded = printerExpanded,
                            onDismissRequest = { printerExpanded = false },
                        ) {
                            printers.forEach { p ->
                                DropdownMenuItem(
                                    text = { Text("${p.name} (${p.statusText})") },
                                    onClick = {
                                        selectedPrinter = p.name
                                        printerExpanded = false
                                    },
                                )
                            }
                        }
                    }

                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.SpaceBetween,
                    ) {
                        Text("打印份数", style = MaterialTheme.typography.bodyMedium)
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            FilledTonalButton(
                                onClick = { if (copies > 1) copies-- },
                                contentPadding = PaddingValues(0.dp),
                                modifier = Modifier.size(36.dp),
                            ) { Text("-") }
                            Text(
                                text = "$copies 份",
                                modifier = Modifier.padding(horizontal = 16.dp),
                                fontWeight = FontWeight.SemiBold,
                            )
                            FilledTonalButton(
                                onClick = { if (copies < 99) copies++ },
                                contentPadding = PaddingValues(0.dp),
                                modifier = Modifier.size(36.dp),
                            ) { Text("+") }
                        }
                    }

                    if (draft.mediaType == "document") {
                        OutlinedTextField(
                            value = pageRange,
                            onValueChange = { pageRange = it },
                            label = { Text("页码范围（选填，留空打全部）") },
                            placeholder = { Text("例如 1-3, 5") },
                            singleLine = true,
                            modifier = Modifier.fillMaxWidth(),
                        )
                    }

                    // 方向选择
                    Text("纸张方向", style = MaterialTheme.typography.labelMedium)
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        listOf("auto" to "自动", "portrait" to "纵向", "landscape" to "横向").forEach { (key, lbl) ->
                            FilterChip(
                                selected = orientation == key,
                                onClick = { orientation = key },
                                label = { Text(lbl) },
                            )
                        }
                    }

                    // 缩放模式
                    Text("缩放模式", style = MaterialTheme.typography.labelMedium)
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        listOf("fit" to "完整适应边距", "fill" to "铺满边距裁切").forEach { (key, lbl) ->
                            FilterChip(
                                selected = fitMode == key,
                                onClick = { fitMode = key },
                                label = { Text(lbl) },
                            )
                        }
                    }

                    // DPI
                    Text("渲染清晰度", style = MaterialTheme.typography.labelMedium)
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        listOf(150 to "150 DPI", 300 to "300 DPI", 600 to "600 DPI").forEach { (v, lbl) ->
                            FilterChip(
                                selected = dpi == v,
                                onClick = { dpi = v },
                                label = { Text(lbl) },
                            )
                        }
                    }

                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.SpaceBetween,
                    ) {
                        Column(modifier = Modifier.weight(1f)) {
                            Text("黑白优化", style = MaterialTheme.typography.bodyMedium, fontWeight = FontWeight.Medium)
                            Text(
                                "黑白激光打印机开启更清晰，彩色打印机可关闭",
                                style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        }
                        Switch(checked = grayscale, onCheckedChange = { grayscale = it })
                    }
                }
            }
            Spacer(Modifier.height(12.dp))
        }
    }
}

@Composable
private fun MarginNumberField(
    label: String,
    value: String,
    onValueChange: (String) -> Unit,
    modifier: Modifier = Modifier,
) {
    OutlinedTextField(
        value = value,
        onValueChange = { raw ->
            if (raw.isEmpty() || raw.matches(Regex("^\\d{0,2}(\\.\\d?)?$"))) {
                onValueChange(raw)
            }
        },
        label = { Text(label) },
        singleLine = true,
        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Decimal),
        modifier = modifier,
    )
}

@Composable
private fun A4MarginPreviewBox(
    draft: PrintDraft,
    pdfBitmap: Bitmap?,
    isLandscape: Boolean,
    fitMode: String,
    grayscale: Boolean,
    topMm: Float,
    bottomMm: Float,
    leftMm: Float,
    rightMm: Float,
) {
    val paperWmm = if (isLandscape) 297f else 210f
    val paperHmm = if (isLandscape) 210f else 297f
    val boxWidth = if (isLandscape) 250.dp else 184.dp
    val aspect = paperWmm / paperHmm

    val colorFilter = remember(grayscale) {
        if (grayscale) ColorFilter.colorMatrix(ColorMatrix().apply { setToSaturation(0f) }) else null
    }

    BoxWithConstraints(
        modifier = Modifier
            .width(boxWidth)
            .aspectRatio(aspect)
            .shadow(6.dp, RoundedCornerShape(3.dp))
            .background(Color.White)
            .clip(RoundedCornerShape(3.dp)),
    ) {
        val leftDp = maxWidth * (leftMm / paperWmm).coerceIn(0f, 0.44f)
        val rightDp = maxWidth * (rightMm / paperWmm).coerceIn(0f, 0.44f)
        val topDp = maxHeight * (topMm / paperHmm).coerceIn(0f, 0.44f)
        val bottomDp = maxHeight * (bottomMm / paperHmm).coerceIn(0f, 0.44f)

        // 边距内内容区域
        Box(
            modifier = Modifier
                .fillMaxSize()
                .padding(start = leftDp, end = rightDp, top = topDp, bottom = bottomDp),
            contentAlignment = Alignment.Center,
        ) {
            val scale = if (fitMode == "fill") ContentScale.Crop else ContentScale.Fit
            when {
                draft.mediaType == "image" -> {
                    AsyncImage(
                        model = draft.uri,
                        contentDescription = draft.displayName,
                        contentScale = scale,
                        colorFilter = colorFilter,
                        modifier = Modifier.fillMaxSize(),
                    )
                }
                pdfBitmap != null -> {
                    Image(
                        bitmap = pdfBitmap.asImageBitmap(),
                        contentDescription = draft.displayName,
                        contentScale = scale,
                        colorFilter = colorFilter,
                        modifier = Modifier.fillMaxSize(),
                    )
                }
                else -> {
                    Column(horizontalAlignment = Alignment.CenterHorizontally) {
                        Icon(
                            Icons.Default.Description,
                            contentDescription = null,
                            tint = Color(0xFF2563EB),
                            modifier = Modifier.size(34.dp),
                        )
                        Spacer(Modifier.height(4.dp))
                        Text(
                            text = draft.displayName,
                            style = MaterialTheme.typography.labelSmall,
                            color = Color(0xFF334155),
                            maxLines = 2,
                            overflow = TextOverflow.Ellipsis,
                            modifier = Modifier.padding(horizontal = 6.dp),
                        )
                    }
                }
            }
        }

        // 蓝色虚线边距指示框
        Canvas(modifier = Modifier.fillMaxSize()) {
            val l = (leftMm / paperWmm).coerceIn(0f, 0.44f) * size.width
            val r = (rightMm / paperWmm).coerceIn(0f, 0.44f) * size.width
            val t = (topMm / paperHmm).coerceIn(0f, 0.44f) * size.height
            val b = (bottomMm / paperHmm).coerceIn(0f, 0.44f) * size.height
            drawRect(
                color = Color(0xAA2563EB),
                topLeft = Offset(l, t),
                size = Size((size.width - l - r).coerceAtLeast(1f), (size.height - t - b).coerceAtLeast(1f)),
                style = Stroke(
                    width = 2.5f,
                    pathEffect = PathEffect.dashPathEffect(floatArrayOf(10f, 6f)),
                ),
            )
        }
    }
}
