package com.forinprint.app.ui

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Computer
import androidx.compose.material.icons.filled.Logout
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import com.forinprint.app.model.AccountSession
import com.forinprint.app.model.BoundDevice

@Composable
fun AccountScreen(
    session: AccountSession,
    devices: List<BoundDevice>,
    selectedDeviceId: String,
    isDiscovering: Boolean,
    onRefreshDevices: () -> Unit,
    onSelectDevice: (String) -> Unit,
    onSaveDefaultMargins: (Float, Float, Float, Float) -> Unit,
    onLogout: () -> Unit,
) {
    var topStr by remember(session) { mutableStateOf(session.defaultMarginTop.toString()) }
    var bottomStr by remember(session) { mutableStateOf(session.defaultMarginBottom.toString()) }
    var leftStr by remember(session) { mutableStateOf(session.defaultMarginLeft.toString()) }
    var rightStr by remember(session) { mutableStateOf(session.defaultMarginRight.toString()) }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .verticalScroll(rememberScrollState())
            .padding(16.dp),
        verticalArrangement = Arrangement.spacedBy(14.dp),
    ) {
        // 账号卡片
        ElevatedCard(modifier = Modifier.fillMaxWidth()) {
            Column(
                modifier = Modifier.padding(16.dp),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Text("当前登录账号", style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
                Text(session.username, style = MaterialTheme.typography.titleLarge, fontWeight = FontWeight.Bold)
                Text(
                    text = if (session.cloudServerUrl.isNotBlank()) {
                        "云中继 + 局域网双通道 (${session.cloudServerUrl})"
                    } else {
                        "局域网自动发现模式（同 Wi-Fi 自动连接）"
                    },
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
        }

        // 已绑定的 Windows 打印主机
        ElevatedCard(modifier = Modifier.fillMaxWidth()) {
            Column(
                modifier = Modifier.padding(16.dp),
                verticalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.SpaceBetween,
                ) {
                    Text("已绑定的 Windows 打印主机", style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.Bold)
                    IconButton(onClick = onRefreshDevices, enabled = !isDiscovering) {
                        Icon(Icons.Default.Refresh, contentDescription = "刷新设备")
                    }
                }

                if (isDiscovering) {
                    LinearProgressIndicator(modifier = Modifier.fillMaxWidth())
                }

                if (devices.isEmpty()) {
                    Text(
                        text = "暂未发现该账号下在线的 Windows 打印机。请确认电脑已打开 ForinPrint 并登录相同账号（${session.username}）。",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                } else {
                    devices.forEach { dev ->
                        val isSelected = dev.deviceId == selectedDeviceId
                        Surface(
                            tonalElevation = if (isSelected) 4.dp else 1.dp,
                            shape = MaterialTheme.shapes.medium,
                            modifier = Modifier
                                .fillMaxWidth()
                                .clickable { onSelectDevice(dev.deviceId) },
                        ) {
                            Row(
                                modifier = Modifier.padding(12.dp),
                                verticalAlignment = Alignment.CenterVertically,
                                horizontalArrangement = Arrangement.spacedBy(10.dp),
                            ) {
                                Icon(Icons.Default.Computer, contentDescription = null)
                                Column(modifier = Modifier.weight(1f)) {
                                    Text(dev.deviceName, fontWeight = FontWeight.SemiBold)
                                    Text(
                                        text = "${dev.connectionMode.label} · ${dev.printers.size} 台打印机",
                                        style = MaterialTheme.typography.bodySmall,
                                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                                    )
                                }
                                RadioButton(selected = isSelected, onClick = { onSelectDevice(dev.deviceId) })
                            }
                        }
                    }
                }
            }
        }

        // 默认四边边距设置
        ElevatedCard(modifier = Modifier.fillMaxWidth()) {
            Column(
                modifier = Modifier.padding(16.dp),
                verticalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                Text("默认纸张边距 (mm，上下左右独立)", style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.Bold)
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    OutlinedTextField(
                        value = topStr,
                        onValueChange = { topStr = it },
                        label = { Text("上") },
                        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Decimal),
                        modifier = Modifier.weight(1f),
                    )
                    OutlinedTextField(
                        value = bottomStr,
                        onValueChange = { bottomStr = it },
                        label = { Text("下") },
                        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Decimal),
                        modifier = Modifier.weight(1f),
                    )
                    OutlinedTextField(
                        value = leftStr,
                        onValueChange = { leftStr = it },
                        label = { Text("左") },
                        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Decimal),
                        modifier = Modifier.weight(1f),
                    )
                    OutlinedTextField(
                        value = rightStr,
                        onValueChange = { rightStr = it },
                        label = { Text("右") },
                        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Decimal),
                        modifier = Modifier.weight(1f),
                    )
                }
                Button(
                    onClick = {
                        onSaveDefaultMargins(
                            topStr.toFloatOrNull() ?: 10f,
                            bottomStr.toFloatOrNull() ?: 10f,
                            leftStr.toFloatOrNull() ?: 10f,
                            rightStr.toFloatOrNull() ?: 10f,
                        )
                    },
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    Text("保存默认边距")
                }
            }
        }

        OutlinedButton(
            onClick = onLogout,
            colors = ButtonDefaults.outlinedButtonColors(contentColor = MaterialTheme.colorScheme.error),
            modifier = Modifier.fillMaxWidth(),
        ) {
            Icon(Icons.Default.Logout, contentDescription = null)
            Spacer(Modifier.width(6.dp))
            Text("退出当前账号")
        }
    }
}
