"use strict";

const english = new Map(Object.entries({
  "Locket 录音客户端": "Locket Recorder",
  "切换语言": "Change language",
  "最小化": "Minimize",
  "后端连接": "Server connection",
  "使用本机服务": "Use local server",
  "导入接入配置": "Import connection file",
  "尚未配置。连接另一台设备时，请导入该设备控制台生成的配置。": "To connect to another device, import a connection file from its console.",
  "连接后端": "Connect",
  "等待连接": "Waiting to connect",
  "录音与上传": "Recording and uploads",
  "开始录音并上传": "Start recording and uploading",
  "重试上传": "Retry uploads",
  "录音已关闭。开始后可以最小化。": "Recording is off. You can minimize the window after starting.",
  "正在录音。最小化后继续录音和上传。": "Recording. You can minimize this window and keep recording and uploading.",
  "管理后台": "Admin console",
  "打开管理后台": "Open admin console",
  "复制控制台令牌": "Copy console token",
  "首次打开网页时，将复制的控制台令牌粘贴到登录框。": "When you first open the console, paste the copied token into the sign-in field.",
  "令牌已复制，请粘贴到网页控制台的登录框。": "Token copied. Paste it into the console’s sign-in field.",
  "本机服务": "Local server",
  "另一台设备": "Remote server",
  "停止录音": "Stop recording",
  "正在上传": "Uploading",
  "正在连接…": "Connecting…",
  "连接未完成": "Connection failed",
  "导入 Locket 录音配置": "Import a Locket recording connection",
  "Locket 配置": "Locket connection files",
  "无法识别配置文件，请在 Locket 控制台重新下载。": "Download a new connection file from the Locket console.",
  "配置文件中的服务器地址无效。": "The server address in the connection file is invalid.",
  "请输入本机、局域网或公网 HTTPS 服务的源地址。": "Enter a local, LAN, or public HTTPS server origin.",
  "本机模式仅接受回环地址，并且无需令牌。": "Use a loopback address without tokens in local mode.",
  "连接另一台设备需要录音上传令牌。": "A recording upload token is required for remote servers.",
  "控制台令牌无效。": "The console token is invalid.",
  "GitHub 上没有可用的 Locket 正式版。": "No stable Locket release is available on GitHub.",
  "GitHub 最新正式版还不支持桌面录音，请升级到 v1.0.2 或更新版本。": "Desktop recording requires a Locket release of v1.0.2 or later.",
  "后端发布包的 SHA-256 校验失败。": "The server archive failed its SHA-256 check.",
  "正在获取 GitHub 最新正式版…": "Checking GitHub for the latest stable release…",
  "无法读取 GitHub 正式版，请检查网络连接。": "Could not fetch the latest GitHub release. Check your connection.",
  "无法下载后端发布包及其校验文件。": "Could not download the server archive and its checksum file.",
  "正在安装 Python 和后端依赖，首次安装可能需要几分钟…": "Installing Python and server dependencies. First-time setup may take a few minutes…",
  "本机服务已开启令牌保护，请从该控制台导入带令牌的配置。": "The local server requires a token. Import a connection file from its console.",
  "本机服务已暂停录音接入，请在控制台恢复。": "Resume recording uploads in the local server’s console.",
  "此端口的服务不支持桌面录音，请先更新现有后端。": "Update the server on this port to enable desktop recording.",
  "此地址未运行后端，请确认已有服务的端口。": "No server is running at this address. Check its port.",
  "正在启动本机 Locket 后端…": "Starting the local Locket server…",
  "录音格式或时间无效。": "The recording format or timestamp is invalid.",
  "待上传录音已满，请恢复连接后再录音。": "The upload queue is full. Reconnect before recording again.",
  "上传权限已失效，请重新导入配置。": "Upload access has expired. Import a new connection file.",
  "连接中断，已保留待上传录音。": "Connection lost. Pending recordings have been saved.",
  "请先停止录音或等待连接完成。": "Stop recording or wait for the connection to complete.",
  "系统凭据加密不可用，无法保存配置。": "System credential encryption is unavailable. The connection cannot be saved.",
  "无法读取已保存的连接，请重新导入配置。": "Could not read the saved connection. Import the connection file again.",
  "请先选择本机服务，或导入另一台设备的配置。": "Select the local server or import a remote server connection file.",
  "上传令牌无效或已撤销，请重新导入配置。": "The upload token is invalid or revoked. Import a new connection file.",
  "后端已暂停录音接入，请在控制台恢复。": "Resume recording uploads in the server console.",
  "后端版本不支持桌面录音，请先更新服务。": "Update the server to enable desktop recording.",
  "无法连接后端，请检查服务器地址和网络。": "Could not connect. Check the server address and your network.",
  "已连接": "Connected",
  "无效的客户端窗口。": "Invalid recorder window.",
  "配置文件过大。": "The connection file is too large.",
  "无法读取配置文件。": "Could not read the connection file.",
  "请先连接 Locket 服务。": "Connect to a Locket server first.",
  "请先开始录音。": "Start recording first.",
  "此配置没有控制台权限。": "This connection does not have console access.",
  "此配置不包含控制台令牌。": "This connection does not include a console token.",
}));

const dynamicEnglish = [
  [/^待上传 (\d+) 段$/, (_, count) => `${count} recording${count === "1" ? "" : "s"} pending`],
  [/^正式版缺少附件 (.+)。$/, "The release is missing its $1 asset."],
  [/^安装后端失败（退出码 (.+)），请查看 (.+)$/s, "Server installation failed (exit code $1). See $2"],
  [/^本机后端尚未就绪(?:（([^）]+)）)?，请查看 (.+)。$/s, (_, reason, log) =>
    `The local server is still unavailable${reason ? ` (${reason})` : ""}. See ${log}.`],
  [/^后端暂未接收录音（HTTP (\d+)），已保留待上传录音。$/, "The server returned HTTP $1. Pending recordings have been saved."],
  [/^无法开始录音，请检查麦克风权限。(.*)$/s, "Could not start recording. Check microphone permissions.$1"],
];

function translateRecorder(text, language) {
  if (language !== "en" || !text) return text;
  if (english.has(text)) return english.get(text);
  const match = dynamicEnglish.find(([pattern]) => pattern.test(text));
  return match ? text.replace(...match) : text;
}

if (typeof module !== "undefined") module.exports = { translateRecorder };
