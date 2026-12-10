# ForinPrint Android 原生客户端

基于 Kotlin + Jetpack Compose + Material 3 构建，核心特性：

- **账号绑定免扫码、免记网址**：输入与 Windows 端一致的 ForinPrint 账号和密码即可自动发现并连接打印机（同 Wi-Fi 下自动局域网直连，配置云中继后支持 4G/5G 外网远程打印）。
- **最近文档**：自动扫描手机本地的 PDF / Word / Excel / PPT / TXT 文档（标注微信、QQ、下载等来源目录），并支持搜索、格式筛选与调用系统文件选择器。
- **相册与图片文件夹**：自动读取相册并按文件夹分类（全部图片、相机、微信、截屏、QQ、下载等），也可直接打开系统相册选图。
- **上下左右独立边距设置 + A4 实时可视化预览**：支持单独调整上/下/左/右边距（mm），PDF 首页与图片实时展示虚线边距参考框。

## 构建 APK

1. 使用 **Android Studio**（Ladybug 或以上，JDK 17，Android SDK 35）直接打开本 `android/` 目录。
2. 等待 Gradle Sync 完成。
3. 点击菜单 `Build -> Build Bundle(s) / APK(s) -> Build APK(s)` 或连接手机点击 `Run`。
