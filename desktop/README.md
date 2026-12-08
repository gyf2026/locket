# Locket 桌面录音客户端

## 安装与录音

在 Locket 的 **控制台 → 录音与设备 → 添加 Mac 或添加 Windows** 选择对应的下载包。Mac 解压后打开 **Locket Recorder.app**。Windows 解压整个 ZIP，再从该目录打开 **Locket Recorder.exe**。

- **本机服务**。选择「使用本机服务」。客户端先检查本机默认端口 8765 上的 Locket。如果服务尚未安装，会从 GitHub 的最新正式 Release 下载系统对应的后端包，校验 SHA-256，再把服务安装到客户端自己的应用数据目录。后台服务使用本机回环地址，安装后会自动启动。若已有后端启用了访问令牌，请从该服务的控制台导入配置。
- **连接另一台设备**。在后端的控制台选择接入地址并下载 JSON 配置，然后在客户端点击「导入接入配置」。录音上传始终需要独立的令牌。勾选「访问管理后台」会额外生成控制台令牌。点击「打开管理后台」会打开默认浏览器，首次登录时可从客户端复制控制台令牌。
- **录音**。点击「开始录音并上传」后授予麦克风权限。最小化窗口时录音和上传继续。断网时，已录制的分段保留在这台电脑上，恢复连接后可以续传。退出客户端会停止录音。

公网自定义地址需要先在「网络接入」启用访问令牌鉴权。将 HTTPS 反向代理转发到 Locket 的监听端口，并保留外部 Host 和 HTTPS 协议信息。选择自定义公网地址后，可独立生成 Agent 令牌、手机录音链接、设备配网链接和桌面配置。

下载的远程 JSON 含令牌，导入完成后可删除该文件。若设备丢失，可在「录音与设备」移除该客户端，同时撤销它的录音和控制台令牌。

## 构建

在仓库根目录使用 Node.js 24 或更新版本。构建 Windows ZIP 还需要 Python 3。

```sh
npm --prefix desktop ci
npm --prefix desktop test
npm --prefix desktop run package -- darwin arm64
npm --prefix desktop run package -- darwin x64
npm --prefix desktop run package -- win32 x64
```

macOS 包应在 Mac 上构建。ZIP 输出到 `desktop/dist/`，本地后端会优先提供这些文件，正式发布工作流则会把三种 ZIP 附到同一 GitHub Release。构建仅包含 macOS 临时签名，正式分发时如有 Apple Developer ID 或 Windows 代码签名证书，可另行对相应程序签名。

客户端提供中文和英文界面，默认跟随系统语言，也可在窗口顶部切换。录音客户端内置 Electron 和 Chromium，后端、Python 环境和语音识别模型均独立安装。
