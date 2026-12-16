"use strict";

const assert = require("node:assert/strict");
const { test } = require("node:test");
const { acceptLanguage, micErrorText, translateRecorder } = require("../src/i18n.js");

test("requests carry the interface language so server messages match the UI", () => {
  assert.equal(acceptLanguage("zh"), "zh-CN,zh;q=0.9");
  assert.equal(acceptLanguage("en"), "en-US,en;q=0.9");
  assert.equal(acceptLanguage(undefined), "zh-CN,zh;q=0.9");
});

test("microphone failures say what to do instead of always blaming permissions", () => {
  const cases = {
    NotAllowedError: ["无法开始录音：麦克风权限被拒绝，请在系统设置里允许后重试。",
      "Could not start recording: microphone access was denied. Allow it in your system settings and try again."],
    NotFoundError: ["无法开始录音：没有找到可用的麦克风，请接入设备后重试。",
      "Could not start recording: no microphone was found. Connect one and try again."],
    OverconstrainedError: ["无法开始录音：没有找到可用的麦克风，请接入设备后重试。",
      "Could not start recording: no microphone was found. Connect one and try again."],
    NotReadableError: ["无法开始录音：麦克风可能正被其他程序占用，请关闭后重试。",
      "Could not start recording: the microphone may be in use by another app. Close it and try again."],
    AbortError: ["无法开始录音：麦克风启动被中断，请重试。",
      "Could not start recording: the microphone was interrupted while starting. Try again."],
  };
  for (const [name, [text, englishText]] of Object.entries(cases)) {
    assert.equal(micErrorText(Object.assign(new Error("raw " + name), { name })), text);
    assert.equal(translateRecorder(text, "en"), englishText);
  }
  // 认不出的错误保留原始信息,方便排查
  const unknown = Object.assign(new Error("sample rate not supported"), { name: "NotSupportedError" });
  assert.equal(micErrorText(unknown), "无法开始录音，请检查麦克风权限。 sample rate not supported");
  assert.equal(translateRecorder(micErrorText(unknown), "en"),
    "Could not start recording. Check microphone permissions. sample rate not supported");
  assert.equal(micErrorText(undefined), "无法开始录音，请检查麦克风权限。");
});

test("the log folder entry is translated", () => {
  assert.equal(translateRecorder("打开日志目录", "en"), "Open log folder");
  assert.equal(translateRecorder("无法打开日志目录。", "en"), "Could not open the log folder.");
});

test("the recorder can switch languages without losing live connection and upload details", () => {
  assert.equal(translateRecorder("已连接", "zh"), "已连接");
  assert.equal(translateRecorder("已连接", "en"), "Connected");
  assert.equal(translateRecorder("待上传 1 段", "en"), "1 recording pending");
  assert.equal(translateRecorder("待上传 2 段", "en"), "2 recordings pending");
  assert.equal(translateRecorder("后端暂未接收录音（HTTP 503），已保留待上传录音。", "en"),
    "The server returned HTTP 503. Pending recordings have been saved.");
  assert.equal(translateRecorder("本机后端尚未就绪，请查看 C:\\path\\backend.log。", "en"),
    "The local server is still unavailable. See C:\\path\\backend.log.");
  assert.equal(translateRecorder("重新授权", "en"), "Reauthorize");
  assert.equal(translateRecorder("未连接", "en"), "Disconnected");
  assert.equal(translateRecorder("本机", "en"), "Local");
  assert.equal(translateRecorder("局域网", "en"), "LAN");
  assert.equal(translateRecorder("公网", "en"), "Public");
  assert.equal(translateRecorder("取消", "en"), "Cancel");
  assert.equal(translateRecorder("无法连接后端，将自动重试", "en"),
    "Unable to reach server; retrying automatically");
  assert.equal(translateRecorder("录制声纹", "en"), "Record voiceprint");
  assert.equal(translateRecorder("录制声纹样本", "en"), "Record voiceprint sample");
  assert.equal(translateRecorder("录制声纹中", "en"), "Recording voiceprint");
  assert.equal(translateRecorder("开始录制", "en"), "Start recording");
  assert.equal(translateRecorder("结束并上传", "en"), "Finish & upload");
  assert.equal(translateRecorder("收起", "en"), "Close");
  assert.equal(translateRecorder("正在上传声纹录音…", "en"), "Uploading voiceprint recording…");
  assert.equal(translateRecorder("前往后台确认归属", "en"), "Open console to assign speaker");
  assert.equal(translateRecorder("声纹已上传至后台（已记录设备来源），请前往管理后台选择归属。", "en"),
    "Voiceprint uploaded (device source recorded). Open the admin console to assign its speaker.");
  assert.equal(translateRecorder("已录制 12 秒", "en"), "12s recorded");
  assert.equal(translateRecorder("声纹上传失败（HTTP 500）", "en"), "Voiceprint upload failed (HTTP 500).");
  assert.equal(
    translateRecorder("以下是录制声纹，不需要保存到记忆。清晨的风吹过街角，路边的小店刚刚开门。我沿着河边慢慢走，看见树影落在水面上。走过那座小桥之后，我停下来听了一会儿鸟叫。", "en"),
    "This is a voiceprint recording and does not need to be saved to memory. A morning breeze blows around the street corner, and the small shop by the road has just opened. I walk slowly along the river and watch the shadows of trees fall on the water. After crossing that little bridge, I pause to listen to the birds for a while.",
  );
  assert.equal(
    translateRecorder("点击「开始录制」后，请在安静环境下清晰朗读上方文字。", "en"),
    "After clicking Start recording, read the text above clearly in a quiet environment.",
  );
  assert.equal(
    translateRecorder("点击「打开管理后台」会自动携带令牌登录；如要在其他浏览器打开，可复制令牌。", "en"),
    "Clicking Open admin console signs you in automatically; copy the token if you want to open it in another browser.",
  );
  assert.equal(translateRecorder("使用本机服务（推荐）", "en"), "Use local server (Recommended)");
  assert.equal(translateRecorder("连接其他终端", "en"), "Connect to another device");
  assert.equal(
    translateRecorder("未检测到本机 Locket 服务，是否立即一键安装到本地并启动？", "en"),
    "No local Locket server detected. Install locally and start it now?",
  );
  assert.equal(translateRecorder("立即安装并启动", "en"), "Install & start");
  assert.equal(translateRecorder("显示窗口", "en"), "Show window");
  assert.equal(translateRecorder("隐藏窗口", "en"), "Hide window");
  assert.equal(translateRecorder("开始录音", "en"), "Start recording");
  assert.equal(translateRecorder("退出", "en"), "Quit");
  assert.equal(translateRecorder("安装目录：/tmp/locket/backend", "en"), "Install folder: /tmp/locket/backend");
  assert.equal(
    translateRecorder("本机服务已开启令牌保护，请前往控制台（http://127.0.0.1:8765）生成一次性授权链接并粘贴到下方。", "en"),
    "The local server requires a token. Open the console (http://127.0.0.1:8765), generate a one-time authorization link, and paste it below.",
  );
  assert.equal(translateRecorder("版本与更新", "en"), "Version & updates");
  assert.equal(translateRecorder("检查客户端更新", "en"), "Check client update");
  assert.equal(translateRecorder("检查后端更新", "en"), "Check backend update");
  assert.equal(translateRecorder("客户端 v1.0.19", "en"), "Client v1.0.19");
  assert.equal(translateRecorder("更新客户端到 v1.0.20", "en"), "Update client to v1.0.20");
  assert.equal(translateRecorder("一键更新后端到 v1.0.20", "en"), "Update backend to v1.0.20");
  assert.equal(translateRecorder("客户端已是最新版本（v1.0.19）", "en"), "Client is up to date (v1.0.19)");
  assert.equal(translateRecorder("发现后端新版本 v1.0.20（当前 v1.0.19）", "en"), "Backend update v1.0.20 available (current v1.0.19)");
  assert.equal(translateRecorder("后端已成功更新到 v1.0.20", "en"), "Backend updated to v1.0.20");
});
