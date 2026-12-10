; ForinPrint Windows 安装程序脚本 (Inno Setup 6)
; 编译命令: iscc installer\ForinPrint.iss

#define MyAppName "ForinPrint"
#define MyAppVersion "2.0.0"
#define MyAppPublisher "ForinPrint"
#define MyAppExeName "ForinPrint.exe"

[Setup]
AppId={{7B6F5C4E-8F29-4C4D-9B31-3D8E9B77F102}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={autopf}\{#MyAppName}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
OutputDir=Output
OutputBaseFilename=ForinPrint_Setup_{#MyAppVersion}
SetupIconFile=ForinPrint.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=admin
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible

[Languages]
Name: "default"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式 (Create Desktop Shortcut)"; GroupDescription: "附加任务:"; Flags: checkedonce
Name: "autostart"; Description: "开机自动启动 ForinPrint（在系统托盘静默常驻）"; GroupDescription: "附加任务:"; Flags: checkedonce
Name: "firewall"; Description: "自动放行 Windows 防火墙端口 (TCP 8899 / UDP 18899，手机免网址自动发现必需)"; GroupDescription: "网络配置:"; Flags: checkedonce

[Files]
Source: "..\dist\ForinPrint\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{group}\卸载 {#MyAppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon
Name: "{userstartup}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Parameters: "--minimized"; Tasks: autostart

[Run]
Filename: "netsh"; Parameters: "advfirewall firewall delete rule name=""ForinPrint Print Server"""; Flags: runhidden; Tasks: firewall
Filename: "netsh"; Parameters: "advfirewall firewall add rule name=""ForinPrint Print Server"" dir=in action=allow protocol=TCP localport=8899 profile=private,domain,public"; Flags: runhidden; Tasks: firewall
Filename: "netsh"; Parameters: "advfirewall firewall delete rule name=""ForinPrint LAN Discovery"""; Flags: runhidden; Tasks: firewall
Filename: "netsh"; Parameters: "advfirewall firewall add rule name=""ForinPrint LAN Discovery"" dir=in action=allow protocol=UDP localport=18899 profile=private,domain,public"; Flags: runhidden; Tasks: firewall
Filename: "{app}\{#MyAppExeName}"; Description: "立即启动 {#MyAppName} 并打开账号绑定与打印界面"; Flags: nowait postinstall skipifsilent

[UninstallRun]
Filename: "taskkill"; Parameters: "/F /IM {#MyAppExeName}"; Flags: runhidden; RunOnceId: "KillForinPrint"
Filename: "netsh"; Parameters: "advfirewall firewall delete rule name=""ForinPrint Print Server"""; Flags: runhidden; RunOnceId: "DelFwTcp"
Filename: "netsh"; Parameters: "advfirewall firewall delete rule name=""ForinPrint LAN Discovery"""; Flags: runhidden; RunOnceId: "DelFwUdp"
