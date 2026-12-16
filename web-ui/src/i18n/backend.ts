import { acceptLanguage, detectLang, LANG_KEY, type Lang } from "../lib/lang";

export type { Lang };
export { acceptLanguage, detectLang, LANG_KEY };

export const BACKEND: Record<string, string> = {
  "ESP32 离线缓存由 LOCKET_XIAOZHI_CACHE_MINUTES 固定": "The ESP32 offline buffer is set by LOCKET_XIAOZHI_CACHE_MINUTES.",
  "ESP32 离线缓存时长应为 1 到 360 分钟的整数": "Enter a whole number from 1 to 360 for the ESP32 offline buffer.",
  "请先在「网络接入」页填写 Docker 宿主机的局域网地址": "Enter the Docker host’s LAN address in Network Access first.",
  "Docker 宿主机地址必须是可供局域网设备访问的 HTTP 地址，例如 http://192.168.1.20:8765": "Use an HTTP address that LAN devices can reach, such as http://192.168.1.20:8765.",
  "宿主机地址由 LOCKET_ACCESS_DOCKER_LAN_URL 固定": "The host address is set by LOCKET_ACCESS_DOCKER_LAN_URL.",
  "此设置仅适用于 Docker 部署": "This setting is available in Docker deployments.",
  "请在 Docker 宿主机上配置 Tailscale": "Configure Tailscale on the Docker host.",
  "先在「网络接入」页打开「允许局域网设备接入」并重启服务": "First turn on \"Allow LAN devices\" on the Network access page and restart the service.",
  "没有找到这台电脑的局域网地址": "No LAN address was found for this computer.",
  "局域网地址是 http,令牌在局域网里明文传输;只在你信任的网络里使用": "The LAN address uses http, so the token travels unencrypted on your network. Use it only on networks you trust.",
  "先在「网络接入」页开启 Tailscale Serve(只有你 tailnet 里的设备能访问)": "First turn on Tailscale Serve on the Network access page (only devices in your tailnet can reach it).",
  "先在「网络接入」页开启 Tailscale Funnel,或填写其他隧道的公网地址": "First turn on Tailscale Funnel on the Network access page, or enter the public URL of another tunnel.",
  "Kiro 只接受 https 地址(本机除外),请改用 Tailscale 或公网方式": "Kiro only accepts https addresses (except on this computer). Use Tailscale or the public option.",
  "创建带管理权限的接入只能由用户本人在管理后台完成": "Only you can create a connection with admin scope, in the admin console.",
  "只能操作你自己创建的接入": "You can only manage connections you created.",
  "小智设备的令牌不能在这里重新生成,请让设备重新配对": "A xiaozhi device token can't be regenerated here; pair the device again.",
  "公网接入带管理权限:任何拿到令牌的人都能改你的 Locket 设置。确认风险后再创建(confirm)": "Admin over the public internet: anyone with the token can change your Locket settings. Confirm the risk to create it.",
  "智谱 GLM": "Zhipu GLM",
  "Ollama(本地)": "Ollama (local)",
  "自定义(OpenAI 兼容)": "Custom (OpenAI-compatible)",
  "OpenAI 语音转写": "OpenAI transcription",
  "音频": "Audio",
  "图片": "Images",
  "视频": "Video",
  "电脑麦克风、流式接入(ESP32、手机)、音频文件": "Laptop mic, streaming (ESP32, phone), audio files",
  "暂未开放": "Coming soon",
  "已关闭": "Off",
  "未配置,不做总结": "Not set up, no summaries",
  "本次用 --source network 启动,不使用电脑麦克风": "Started with --source network; laptop mic not used",
  "本次用 --source file 启动,不使用电脑麦克风": "Started with --source file; laptop mic not used",
  "容器中无法访问电脑麦克风,请用流式接入(设备或手机)或文件输入": "The laptop mic isn't available in a container; use streaming (device or phone) or files",
  "监听地址和端口": "listen address and port",
  "数据目录": "data folder",
  "小智设备接入开关": "xiaozhi device access",
  "Base URL 应以 http:// 或 https:// 开头": "Base URL must start with http:// or https://",
  "Funnel 会让 Locket 可以从公网访问。所有请求仍然需要令牌。请勾选确认后再开启。": "Funnel makes Locket reachable from the internet. Every request still needs a token. Tick the box to confirm.",
  "Tailscale 没有运行或没有登录。请先打开 Tailscale。": "Tailscale isn't running or isn't logged in. Open Tailscale first.",
  "你的 tailnet 没有给这台设备开启 Funnel 权限。请在 Tailscale 管理后台的访问策略里允许 funnel。": "Your tailnet doesn't allow Funnel for this device. Allow funnel in your Tailscale access policy.",
  "公网地址必须以 https:// 开头": "The public URL must start with https://",
  "名称只能包含字母、数字、下划线和短横线,最多 30 个字符": "Names may only contain letters, digits, _ and -, up to 30 characters",
  "名称只能包含字母、数字、点、下划线和短横线,最多 40 个字符": "Names may only contain letters, digits, ., _ and -, up to 40 characters",
  "当前进程不支持自动重启,请在终端里停止 locket serve 后重新运行": "This process can't restart itself. Stop locket serve in the terminal and run it again.",
  "手机浏览器只能在 HTTPS 下录音。请先开启 Tailscale 访问,或填写其他隧道的公网地址。": "Mobile browsers only record over HTTPS. Turn on Tailscale access or enter another tunnel's public URL first.",
  "没有找到 Tailscale。请先安装并登录:https://tailscale.com/download": "Tailscale not found. Install it and log in: https://tailscale.com/download",
  "没有找到这个激活码。请确认设备屏幕上显示的是最新的激活码。": "Code not found. Make sure it's the latest code on the device screen.",
  "激活码是设备屏幕上显示的 6 位数字": "The code is the 6 digits shown on the device screen",
  "登录已过期(10 分钟),请重新点击登录。": "The login expired (10 minutes). Click log in again.",
  "登录请求不存在或已使用,请重新点击登录。": "This login request doesn't exist or was already used. Click log in again.",
  "监听地址被环境变量 LOCKET_SERVER_HOST 固定(容器里固定为 0.0.0.0),这里不能修改": "The listen address is fixed by LOCKET_SERVER_HOST (0.0.0.0 in containers) and can't be changed here",
  "请选择模型": "Choose a model",
  "没有要修改的项": "Nothing to change",
  "请求体应为 JSON": "The request body must be JSON",
  "请求体应为 JSON 对象": "The request body must be a JSON object",
  "从其他设备访问管理后台需要带 admin 范围的令牌": "Accessing the console from another device needs a token with admin scope",
  "缺少 X-Locket-Admin 请求头": "Missing X-Locket-Admin header",
  "跨站请求被拒绝": "Cross-site request rejected",
  "请用 http://localhost:<端口>/ 打开管理后台": "Open the console at http://localhost:<port>/",
  "ids 应为字符串列表": "ids must be a list of strings",
  "还没有录入声纹": "No voiceprint enrolled yet",
  "声纹由另一个模型生成,请重新录入": "The voiceprint was made with another model; please enroll again",
  "没有检测到语音": "No speech detected",
  "音频应为 16kHz、16bit 单声道 PCM": "Audio must be 16 kHz 16-bit mono PCM",
  "录音太长,请控制在 2 分钟以内": "The recording is too long; keep it under 2 minutes",
  "阈值应为数字": "The threshold must be a number",
  "阈值应在 0.3 到 0.95 之间": "The threshold must be between 0.3 and 0.95",
  "下载源必须是 https:// 开头的地址,留空为 Hugging Face 官方": "The download source must start with https://; leave empty for Hugging Face",
  "立即整理只能在 serve 运行时进行": "Organize now only works while locket serve is running",
  "还没有配置记忆整理模型,请先在「记忆整理」页配置": "No memory organizer model yet. Set one up on the Memory organizer page.",
  "调用记忆整理模型失败,请在「记忆整理」页发送测试消息检查": "The memory organizer model call failed. Send a test message on the Memory organizer page to check.",
  "未录入声纹(在「声纹」页录入)": "No voiceprint enrolled (enroll on the Voiceprint page)",
  "没有找到这份样本": "Sample not found",
  "id 应为整数": "id must be an integer",
  "最初录入": "First enrollment"
};

export const PATTERNS: Array<[RegExp, string]> = [
  [new RegExp("^读取模型列表失败: (.*)$"), "Couldn't load models: $1"],
  [new RegExp("^测试失败: (.*)$"), "Test failed: $1"],
  [new RegExp("无法连接 ([^:]+): (\\w+)"), "can't connect to $1: $2"],
  [new RegExp("(GET|POST) (\\S+) 返回 HTTP (\\d+): "), "$1 $2 returned HTTP $3: "],
  [new RegExp("^(.+)只能由用户本人在管理后台完成(:(.*))?$"), "Only the owner can do this ($1), in the admin console $3"],
  [new RegExp("^(.+) 是云端服务,转写文本、摘要和画像会发送到 (.+)。请勾选确认后再保存。$"), "$1 is a cloud service: transcripts, summaries and profile will be sent to $2. Tick the box to confirm, then save."],
  [new RegExp("^云端 ASR 会把录音发送到 (.+)。请勾选确认后再保存。$"), "Cloud ASR uploads audio to $1. Tick the box to confirm, then save."],
  [new RegExp("^(.+) 需要 API Key(\\(或先登录\\))?$"), "$1 needs an API key"],
  [new RegExp("^(.+) 还没有 API Key.*:(.*)$"), "$1 has no API key yet. Add it in the admin console: $2"],
  [new RegExp("^(.+) 还没有经用户确认隐私风险.*:(.*)$"), "$1 hasn't been confirmed by the owner yet. Confirm it in the admin console: $2"],
  [new RegExp("^令牌名称 (.+) 已存在$"), "A token named $1 already exists"],
  [new RegExp("^令牌 (.+) 没有 (\\w+) 权限$"), "Token $1 has no $2 scope"],
  [new RegExp("^没有找到有效的令牌 (.+)$"), "No active token named $1"],
  [new RegExp("^没有找到设备 (.+)$"), "No device named $1"],
  [new RegExp("^新配置无法生效,已恢复原配置: (.*)$"), "The new settings couldn't be applied; the previous settings were restored: $1"],
  [new RegExp("^Tailscale 的 HTTPS 端口 (.+) 都已经被别的服务使用,Locket 不会覆盖它们。$"), "Tailscale HTTPS ports $1 are all used by other services; Locket won't overwrite them."],
  [new RegExp("^tailscale 报错: (.*)$"), "tailscale error: $1"],
  [new RegExp("^OpenRouter 拒绝了授权\\(HTTP (\\d+)\\),请重新登录。$"), "OpenRouter rejected the authorization (HTTP $1). Log in again."],
  [new RegExp("^未知的时区: (.+)$"), "Unknown time zone: $1"],
  [new RegExp("^(.+) 应在 (\\d+) 到 (\\d+) 之间$"), "$1 must be between $2 and $3"],
  [new RegExp("^整理间隔\\(分钟\\)$"), "organize interval (minutes)"],
  [new RegExp("^录音保留时长\\(小时\\)$"), "audio retention (hours)"],
  [new RegExp("^范围只能是 (.+) 的组合$"), "Scopes must be a combination of $1"],
  [new RegExp("^数据目录 (.+) 不是挂载的卷,删除容器后记忆会全部丢失。请用 docker compose 启动,或加上 -v locket-data:\\/data。$"), "The data folder $1 is not a mounted volume; all memories are lost when the container is removed. Start with docker compose, or add -v locket-data:/data."],
  [new RegExp("^有效语音约 (\\d+) 秒,至少需要 (\\d+) 秒。请靠近麦克风多说一会儿。$"), "Only about $1 s of speech was detected; at least $2 s are needed. Move closer to the microphone and speak a little longer."],
  [new RegExp("^本地模型只能是 (.+)$"), "The local model must be one of $1"],
  [new RegExp("^已录入声纹\\((\\d+) 份样本\\),阈值 (.+)$"), "Voiceprint enrolled ($1 samples), threshold $2"],
  [new RegExp("^最多保存 (\\d+) 份声音样本,请先删除不需要的$"), "You can keep at most $1 voice samples; delete one first"],
];

/**
 * Translate backend-returned text into the target language.
 * Matches exact sentences first, then regex patterns, then inline provider/phrase replacements.
 */
export function tb(s: string, lang: Lang = "zh"): string {
  if (lang !== "en" || typeof s !== "string") return s;
  if (Object.prototype.hasOwnProperty.call(BACKEND, s)) return BACKEND[s];
  let out = s;
  for (const [re, rep] of PATTERNS) {
    out = out.replace(re, rep);
  }
  for (const [zh, en] of Object.entries(BACKEND)) {
    if (zh.length > 3 && out.includes(zh)) {
      out = out.split(zh).join(en);
    }
  }
  return out;
}

// 稳定错误码 → 说明。服务端文案保持中文;英文界面遇到没有译文的后端文案时改用这里的英文说明。
// 录音与配对相关的文案与桌面端、手机页保持一致(需求 28.5)。
export const ERROR_CODES: Record<string, { zh: string; en: string }> = {
  unauthorized: { zh: "登录已失效，请重新输入令牌。", en: "Your session expired. Enter the token again." },
  token_required: { zh: "需要令牌才能访问管理后台，请先登录。", en: "A token is required. Sign in to the console first." },
  token_invalid: { zh: "令牌无效或已过期，请重新输入。", en: "The token is invalid or expired. Enter it again." },
  permission_denied: { zh: "当前令牌没有这个操作的权限。", en: "This token does not have permission for this action." },
  owner_only: { zh: "只有所有者本人可以执行这个操作。", en: "Only the owner can do this." },
  consent_required: { zh: "需要先确认隐私风险后才能继续。", en: "Confirm the privacy risk before continuing." },
  host_not_allowed: { zh: "请求的来源地址不在允许列表中。", en: "The request host is not allowed." },
  csrf_header_missing: { zh: "缺少 X-Locket-Admin 请求头，请刷新页面后重试。", en: "Missing the X-Locket-Admin header. Refresh the page and try again." },
  cross_origin_denied: { zh: "跨站请求被拒绝，请从管理后台页面操作。", en: "Cross-site request rejected. Use the console page." },
  local_only: { zh: "这个操作只能在本机管理后台完成。", en: "This action is only available in the local console." },
  not_found: { zh: "没有找到对应的内容。", en: "Not found." },
  conflict: { zh: "操作冲突，请刷新后重试。", en: "Conflict. Refresh and try again." },
  payload_too_large: { zh: "上传内容超过大小限制。", en: "The upload exceeds the size limit." },
  unsupported_media_type: { zh: "不支持的请求格式。", en: "Unsupported request format." },
  invalid_json: { zh: "请求体不是合法的 JSON。", en: "The request body is not valid JSON." },
  invalid_input: { zh: "输入无效，请检查后重试。", en: "Invalid input. Check the values and try again." },
  service_unavailable: { zh: "服务暂时不可用，请稍后重试。", en: "The service is temporarily unavailable. Try again shortly." },
  upstream_error: { zh: "上游服务调用失败，请稍后重试。", en: "An upstream service call failed. Try again shortly." },
  server_error: { zh: "服务器内部错误，请稍后重试。", en: "Internal server error. Try again shortly." },
  recording_unauthorized: { zh: "录音授权已失效，请重新配对。", en: "Recording authorization expired. Pair the device again." },
  recording_forbidden: { zh: "当前令牌没有录音权限，请重新配对。", en: "This token cannot upload recordings. Pair the device again." },
  recording_paused: { zh: "服务端已暂停接收，请在控制台恢复。", en: "The server paused recording uploads. Resume reception in the console." },
  recording_disabled: { zh: "服务端已关闭录音接入，请在控制台开启。", en: "Recording uploads are disabled. Enable them in the console." },
  recording_storage_full: { zh: "后端磁盘空间不足，请释放空间，录音将自动补传。", en: "Free disk space on the server. Uploads will retry automatically." },
  recording_unavailable: { zh: "暂时无法连接录音服务，将自动重试。", en: "The recording service is temporarily unavailable. Retrying automatically." },
  invalid_recording: { zh: "录音片段格式或时间无效。", en: "The clip format or recording time is invalid." },
  recording_too_large: { zh: "录音片段超过大小限制。", en: "The recording clip exceeds the size limit." },
  recording_conflict: { zh: "录音片段编号冲突。", en: "The clip ID conflicts with another recording." },
  pairing_expired: { zh: "授权链接无效、已过期或已被使用，请在控制台重新生成。", en: "The authorization link is invalid, expired, or already used. Generate a new one in the console." },
  pairing_conflict: { zh: "配对未完成，请在控制台生成新的授权链接。", en: "Pairing did not complete. Generate a new authorization link in the console." },
  unsupported: { zh: "当前服务版本不支持手机录音补传，请更新后端。", en: "This server version does not support mobile audio uploads. Update the backend." },
};

const hasChinese = (text: string): boolean => /[\u4e00-\u9fff]/.test(text);

/**
 * 把一个错误对象转成当前语言的说明。
 * 优先用服务端文案(它带具体细节);英文界面下服务端文案没有译文时,改用稳定错误码的英文说明。
 */
export function errorText(err: unknown, lang: Lang = "zh"): string {
  const message = err instanceof Error ? err.message : typeof err === "string" ? err : String(err ?? "");
  const code = err && typeof err === "object" && typeof (err as { code?: unknown }).code === "string"
    ? (err as { code: string }).code
    : "";
  const entry = code ? ERROR_CODES[code] : undefined;
  if (!message) return entry ? entry[lang] : "";
  const detail = tb(message, lang);
  if (lang === "en" && entry && hasChinese(detail)) return entry.en;
  return detail;
}
