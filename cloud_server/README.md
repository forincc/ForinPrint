# ForinPrint Cloud Relay Server（轻量级账号与外网中继服务）

用于实现 **ForinPrint 账号绑定、免扫码、免记网址** 的跨公网远程打印（同 Wi-Fi 下手机客户端仍会自动走局域网直连，外网自动切换云中继）。

## 1. 直接运行（Python 3.10+）

```bash
cd cloud_server
pip install -r requirements.txt
uvicorn main:app --host 0.0.0.0 --port 8900
```

## 2. Docker 一键部署

```bash
cd cloud_server
docker build -t forinprint-cloud .
docker run -d --name forinprint-cloud \
  -p 8900:8900 \
  -v $(pwd)/data:/app/data \
  -e FORINPRINT_CLOUD_SECRET="请替换为随机长密钥" \
  --restart unless-stopped \
  forinprint-cloud
```

## 3. 使用方式

1. 将云服务地址（如 `http://你的服务器IP:8900` 或配置 HTTPS 域名 `https://print.yourdomain.com`）填入 Windows 端 **ForinPrint → 账号与设置**，注册或登录账号即可绑定打印机。
2. 在 Android 手机客户端登录同一账号，即可免扫码、免记 IP/网址直接看到在线的 Windows 打印机并随时远程打印！
3. 如果仅在家庭/办公室同一 Wi-Fi 下使用，**无需部署云中继服务**，在 Windows 和手机端直接留空云服务地址并登录同一账号即可通过局域网 UDP 自动发现完成连接。
