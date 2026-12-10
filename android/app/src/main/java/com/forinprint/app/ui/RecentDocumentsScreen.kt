package com.forinprint.app.ui

import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Description
import androidx.compose.material.icons.filled.FolderOpen
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material.icons.filled.Search
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.forinprint.app.model.LocalDocumentItem
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

@Composable
fun RecentDocumentsScreen(
    documents: List<LocalDocumentItem>,
    onPickSystemDocument: () -> Unit,
    onRefresh: () -> Unit,
    onSelectDocument: (LocalDocumentItem) -> Unit,
) {
    var query by remember { mutableStateOf("") }
    var activeFilter by remember { mutableStateOf("全部") }
    val filters = listOf("全部", "PDF", "Word", "Excel", "PPT", "TXT")

    val filtered = remember(documents, query, activeFilter) {
        documents.filter { doc ->
            val matchText = query.isBlank() || doc.displayName.contains(query, ignoreCase = true)
            val matchExt = when (activeFilter) {
                "PDF" -> doc.ext == "pdf"
                "Word" -> doc.ext in setOf("doc", "docx", "rtf")
                "Excel" -> doc.ext in setOf("xls", "xlsx")
                "PPT" -> doc.ext in setOf("ppt", "pptx")
                "TXT" -> doc.ext in setOf("txt", "md")
                else -> true
            }
            matchText && matchExt
        }
    }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .padding(horizontal = 16.dp, vertical = 12.dp),
    ) {
        Row(
            modifier = Modifier.fillMaxWidth(),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Button(
                onClick = onPickSystemDocument,
                modifier = Modifier.weight(1f),
            ) {
                Icon(Icons.Default.FolderOpen, contentDescription = null)
                Spacer(Modifier.width(6.dp))
                Text("浏览手机全部文档")
            }
            IconButton(onClick = onRefresh) {
                Icon(Icons.Default.Refresh, contentDescription = "刷新最近文档")
            }
        }

        Spacer(Modifier.height(10.dp))

        OutlinedTextField(
            value = query,
            onValueChange = { query = it },
            placeholder = { Text("搜索最近文档名称...") },
            leadingIcon = { Icon(Icons.Default.Search, contentDescription = null) },
            singleLine = true,
            modifier = Modifier.fillMaxWidth(),
        )

        Spacer(Modifier.height(8.dp))

        Row(
            modifier = Modifier
                .fillMaxWidth()
                .horizontalScroll(rememberScrollState()),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            filters.forEach { f ->
                FilterChip(
                    selected = activeFilter == f,
                    onClick = { activeFilter = f },
                    label = { Text(f) },
                )
            }
        }

        Spacer(Modifier.height(8.dp))

        if (filtered.isEmpty()) {
            Box(
                modifier = Modifier.fillMaxSize(),
                contentAlignment = Alignment.Center,
            ) {
                Column(horizontalAlignment = Alignment.CenterHorizontally) {
                    Icon(
                        Icons.Default.Description,
                        contentDescription = null,
                        modifier = Modifier.size(48.dp),
                        tint = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                    Spacer(Modifier.height(8.dp))
                    Text(
                        text = "未扫描到符合条件的最近文档",
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                    Spacer(Modifier.height(4.dp))
                    Text(
                        text = "可点击上方「浏览手机全部文档」从微信、下载或系统文件中选择",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
            }
        } else {
            LazyColumn(
                verticalArrangement = Arrangement.spacedBy(8.dp),
                contentPadding = PaddingValues(bottom = 16.dp),
            ) {
                items(filtered, key = { it.uri.toString() }) { doc ->
                    DocumentRowCard(doc = doc, onClick = { onSelectDocument(doc) })
                }
            }
        }
    }
}

@Composable
private fun DocumentRowCard(doc: LocalDocumentItem, onClick: () -> Unit) {
    val dateStr = remember(doc.modifiedSeconds) {
        SimpleDateFormat("MM-dd HH:mm", Locale.getDefault()).format(Date(doc.modifiedSeconds * 1000L))
    }
    val sizeStr = remember(doc.sizeBytes) {
        when {
            doc.sizeBytes < 1024 -> "${doc.sizeBytes} B"
            doc.sizeBytes < 1024 * 1024 -> "${"%.1f".format(doc.sizeBytes / 1024.0)} KB"
            else -> "${"%.2f".format(doc.sizeBytes / (1024.0 * 1024.0))} MB"
        }
    }

    ElevatedCard(
        modifier = Modifier
            .fillMaxWidth()
            .clickable(onClick = onClick),
    ) {
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .padding(14.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            Surface(
                color = MaterialTheme.colorScheme.primaryContainer,
                shape = MaterialTheme.shapes.medium,
                modifier = Modifier.size(44.dp),
            ) {
                Box(contentAlignment = Alignment.Center) {
                    Text(
                        text = doc.ext.uppercase().take(4),
                        style = MaterialTheme.typography.labelMedium,
                        fontWeight = FontWeight.Bold,
                        color = MaterialTheme.colorScheme.primary,
                    )
                }
            }

            Column(modifier = Modifier.weight(1f)) {
                Text(
                    text = doc.displayName,
                    style = MaterialTheme.typography.bodyLarge,
                    fontWeight = FontWeight.Medium,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
                Spacer(Modifier.height(2.dp))
                Text(
                    text = "${doc.folderLabel} · $sizeStr · $dateStr",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
            }
        }
    }
}
