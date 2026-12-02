// 手机录音页:浏览器麦克风 -> 16kHz PCM -> WebSocket /ws/audio。
// 协议:首条文本消息 {"type":"hello","token","device"},服务端回 {"type":"ready"};之后发送二进制 PCM。
"use strict";

const TOKEN_KEY = "locket-record-token";
const $ = (id) => document.getElementById(id);
const rec = { ws: null, ctx: null, stream: null, node: null, running: false, paused: false, retry: 0 };

function setState(text, kind) {
  $("state").textContent = text;
  $("state").className = "badge " + (kind || "");
}

function info(text) { $("info").textContent = text; }

function buttons() {
  $("start").disabled = rec.running;
  $("pause").disabled = !rec.running;
  $("stop").disabled = !rec.running;
  $("pause").textContent = rec.paused ? t("继续") : t("暂停");
}

function wsUrl(name) {
  const scheme = location.protocol === "https:" ? "wss" : "ws";
  return `${scheme}://${location.host}/ws/audio?source=${encodeURIComponent(name)}`;
}

function connect(token, name) {
  return new Promise((resolve, reject) => {
    const ws = new WebSocket(wsUrl(name));
    ws.binaryType = "arraybuffer";
    let ready = false;
    ws.onopen = () => ws.send(JSON.stringify({ type: "hello", token, device: name }));
    ws.onmessage = (e) => {
      if (typeof e.data !== "string") return;
      let msg = {};
      try { msg = JSON.parse(e.data); } catch (err) { return; }
      if (msg.type === "ready" && !ready) { ready = true; resolve(ws); }
    };
    ws.onclose = (e) => {
      if (!ready) {
        const reasons = { 4401: t("令牌无效"), 4403: t("令牌没有 write 权限"), 4404: t("电脑上关闭了流式接入") };
        reject(new Error(reasons[e.code] || t("连接失败({0})", e.code)));
      } else {
        onDisconnected(e.code);
      }
    };
  });
}

async function openMic() {
  rec.stream = await navigator.mediaDevices.getUserMedia({
    audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true },
  });
  rec.ctx = new AudioContext();
  await rec.ctx.audioWorklet.addModule("/web/pcm-worklet.js");
  const src = rec.ctx.createMediaStreamSource(rec.stream);
  rec.node = new AudioWorkletNode(rec.ctx, "pcm-downsampler");
  rec.node.port.onmessage = (e) => {
    $("level").value = e.data.peak;
    if (rec.ws && rec.ws.readyState === WebSocket.OPEN && !rec.paused) rec.ws.send(e.data.pcm);
  };
  src.connect(rec.node);
}

function closeMic() {
  if (rec.stream) rec.stream.getTracks().forEach((t) => t.stop());
  if (rec.ctx) rec.ctx.close();
  rec.stream = rec.ctx = rec.node = null;
  $("level").value = 0;
}

async function start() {
  const token = $("token").value.trim();
  const raw = $("name").value.trim().replace(/[^\w-]/g, "") || "phone";
  const name = raw.startsWith("phone") ? raw : "phone-" + raw;
  if (!token) { info(t("请先填写令牌。")); return; }
  sessionStorage.setItem(TOKEN_KEY, token);
  setState(t("连接中…"));
  try {
    rec.ws = await connect(token, name);
    await openMic();
  } catch (err) {
    closeMic();
    if (rec.ws) rec.ws.close();
    setState(t("未开始"), "bad");
    info(err.name === "NotAllowedError" ? t("没有麦克风权限,请在浏览器设置里允许。") : err.message);
    return;
  }
  rec.running = true;
  rec.paused = false;
  rec.retry = 0;
  rec.name = name;
  setState(t("● 正在录音"), "ok");
  info(t("已连接,来源名称 {0}。", name));
  buttons();
}

async function togglePause() {
  rec.paused = !rec.paused;
  if (rec.ws && rec.ws.readyState === WebSocket.OPEN) rec.ws.send(JSON.stringify({ type: "mute", on: rec.paused }));
  if (rec.paused) {
    closeMic();
    setState(t("已暂停"), "warn");
  } else {
    try { await openMic(); } catch (err) { info(err.message); }
    setState(t("● 正在录音"), "ok");
  }
  buttons();
}

function stop() {
  rec.running = false;
  closeMic();
  if (rec.ws) rec.ws.close(1000);
  rec.ws = null;
  setState(t("已结束"));
  info(t("录音已结束,电脑会转写最后一段。"));
  buttons();
}

function onDisconnected(code) {
  if (!rec.running) return;
  setState(t("连接断开,重连中…"), "warn");
  const delay = Math.min(30000, 1000 * 2 ** rec.retry++);
  setTimeout(async () => {
    if (!rec.running) return;
    try {
      rec.ws = await connect(sessionStorage.getItem(TOKEN_KEY) || "", rec.name);
      if (rec.paused) rec.ws.send(JSON.stringify({ type: "mute", on: true }));
      rec.retry = 0;
      setState(rec.paused ? t("已暂停") : t("● 正在录音"), rec.paused ? "warn" : "ok");
    } catch (err) {
      onDisconnected(code);
    }
  }, delay);
}

function init() {
  translateStatic();
  const secure = window.isSecureContext && navigator.mediaDevices && window.AudioWorkletNode;
  $("insecure").hidden = Boolean(secure);
  $("start").disabled = !secure;
  // 管理后台生成的链接把令牌放在 # 后面(浏览器不会发给服务器);读出后从地址栏清除,不留在浏览历史里
  const fromLink = new URLSearchParams(location.hash.slice(1));
  if (fromLink.get("token")) {
    sessionStorage.setItem(TOKEN_KEY, fromLink.get("token"));
    if (fromLink.get("name")) $("name").value = fromLink.get("name");
    history.replaceState(null, "", location.pathname);
    info(t("已从链接读取令牌,点「开始录音」即可。"));
  }
  $("token").value = sessionStorage.getItem(TOKEN_KEY) || "";
  $("start").addEventListener("click", start);
  $("pause").addEventListener("click", togglePause);
  $("stop").addEventListener("click", stop);
}

init();
