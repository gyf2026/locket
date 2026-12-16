# Locket 桌面录音客户端

桌面客户端是可选的录音入口。只接入 Agent 可以直接使用 Locket 服务。上传录音前先在服务端启用转写并配置模型，登记声纹时另开声纹组件。控制台朗读在浏览器中使用，配对录音客户端不会开启语音合成。

## 安装与录音

在本机使用时，推荐先从 [GitHub 正式发行页](https://github.com/gyf2026/locket/releases/latest)安装客户端，再让客户端安装并启动本机后端。如果 Locket 部署在远程电脑或云主机，则先部署后端，再到 **控制台 → 录音与设备 → 添加 Mac 或添加 Windows** 生成客户端配对链接。两种流程见[中文快速开始](../README.zh-CN.md#快速开始不需要硬件)和 [English quick start](../README.md#quick-start-no-hardware-needed)。

Mac 选择对应芯片的 ZIP，解压后打开 **Locket Recorder.app**。Windows 双击 **recorder-locket-windows-x64-setup.exe** 安装到当前用户的程序目录。安装时默认创建桌面快捷方式，并在开始菜单添加 **Locket Recorder**。点击「管理后台 → 卸载客户端」进入 **设置 → 应用 → 已安装的应用**，选择 Locket Recorder。便携版可打开解压目录。后端在本机控制台「系统与数据 → 隐私与通用」单独卸载。卸载会保留接入配置、待上传录音和本机模式的后端数据。

Windows 便携版仍使用 ZIP。使用时先解压整个压缩包，再打开 **Locket Recorder.exe**。

- **本机服务**。选择「使用本机服务」。客户端先检查本机默认端口 8765 上的 Locket。如果服务尚未安装，会从 GitHub 的最新正式 Release 下载系统对应的后端包，校验 SHA-256，再把服务安装到客户端自己的应用数据目录。后台服务默认使用本机回环地址，安装后会自动启动。若已有后端启用了访问令牌，请从该服务的控制台生成配对链接。
- **连接另一台设备**。在后端的控制台选择接入地址，生成一次性配对链接，再粘贴到客户端。链接有效期为 10 分钟。录音上传使用独立令牌，可选授权从客户端直接打开管理后台。
- **录音**。点击「开始录音并上传」后授予麦克风权限。Windows 和 Mac 点击关闭按钮后窗口隐藏，录音和上传继续。通过托盘、菜单栏或再次启动恢复窗口。选择松鼠菜单中的「退出」才会结束客户端。录音可暂停和继续。断网时，分段保留在本机，恢复连接后补传。离线缓存可选 15 分钟、1 小时或 3 小时，默认 1 小时，达到上限后停止录音。正常退出会先保存已采集的尾段。

使用「本机服务」录音时，支持此功能的后端会在桌面端打开麦克风之前释放自己的麦克风。录音结束时，后端按原有的启用和暂停设置恢复。客户端异常退出、无法通知后端时，后端在约 30 秒内解除临时暂停。连接另一台设备时，客户端只上传录音，不控制那台设备的麦克风。

公网自定义地址需要先在「网络接入」启用访问令牌鉴权。将 HTTPS 反向代理转发到 Locket 的监听端口，并保留外部 Host 和 HTTPS 协议信息。选择自定义公网地址后，可独立生成 Agent 令牌、手机录音链接、设备配网链接和桌面配置。

若设备丢失，可在「录音与设备」移除该客户端，同时撤销它的录音和控制台令牌。

## 版本与更新

从 v1.6.4 等早于 v1.7.0 的客户端管理后端升级，请先[更新客户端，再清除并重装旧后端](../docs/REINSTALL-1.7.1.md)。确认清除后会永久删除该目录内的资料与备份。

两项更新分别选择。仅更新服务端时选择「后端」，无需同时更新录音程序。

「客户端」更新当前这台 Mac 或 Windows 上的录音程序。「后端」更新当前连接的 Locket 服务，安装包由服务所在的系统决定。通过配对获得控制台管理权限后，可以从 Mac 更新 Windows 后端，也可以从 Windows 更新 Mac 后端。

如果客户端内更新失败，在「版本与更新」复制对应平台的更新命令。macOS 请粘贴到「终端」，Windows 请粘贴到 PowerShell。命令调用官方脚本下载完整安装包，连接配置和待上传录音会保留。也可以先查看 [macOS 更新脚本](../install-recorder.sh)或 [Windows 更新脚本](../install-recorder.ps1)。

Windows 终端更新前请停止录音，等上传完成，再从系统托盘退出 Locket Recorder。录音时关闭窗口可能只会最小化。若提示 `Installer exited with code 5`，表示安装中止。确认客户端已退出后重试，仍失败可查看报错中 `Setup log` 指向的日志，搜索 `Error` 或 `failed`。只分享相关错误行，隐去用户名和私人路径。

## 构建

在仓库根目录使用 Node.js 24 或更新版本。构建 Windows ZIP 还需要 Python 3。在 Windows 上构建 x64 客户端时同时生成安装程序，需要 Inno Setup 6.5 或更新版本。如果编译器装在自定义位置，将 `ISCC_PATH` 指向 `ISCC.exe`。

```sh
npm --prefix desktop ci
npm --prefix desktop test
npm --prefix desktop run package -- darwin arm64
npm --prefix desktop run package -- darwin x64
npm --prefix desktop run package -- win32 x64
```

macOS 包应在 Mac 上构建。ZIP 和 Windows 安装程序输出到 `desktop/dist/`，本地后端优先提供这些文件，正式发布工作流会把它们附到同一 GitHub Release。Mac 构建使用临时签名，Windows 安装程序未做代码签名。

客户端提供中文和英文界面，默认跟随系统语言，也可在窗口顶部切换。录音客户端内置 Electron 和 Chromium，后端、Python 环境和语音识别模型均独立安装。
