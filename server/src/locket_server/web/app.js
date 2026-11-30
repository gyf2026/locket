// Locket 管理后台。无构建工具、无外部依赖。
// 数据一律用 textContent 和 DOM 节点渲染,不拼接 HTML 字符串,转写内容不会被当成 HTML 执行。
"use strict";

const TOKEN_KEY = "locket-admin-token";
const state = { settings: null, status: null };

// ---------- 工具 ----------

function h(tag, attrs, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") el.className = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "checked" || k === "disabled" || k === "selected") el[k] = Boolean(v);
    else if (k === "value") el.value = v;
    else el.setAttribute(k, v === true ? "" : String(v));
  }
  for (const c of children.flat(Infinity)) {
    if (c === null || c === undefined || c === false) continue;
    el.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return el;
}

// 替换子节点:展开任意层数组,跳过 null、undefined、false
function setKids(el, ...children) {
  el.replaceChildren(...children.flat(Infinity).filter((c) => c !== null && c !== undefined && c !== false)
    .map((c) => (c instanceof Node ? c : document.createTextNode(String(c)))));
}

function toast(text, bad) {
  const t = document.getElementById("toast");
  t.textContent = text;
  t.className = bad ? "toast bad" : "toast";
  t.hidden = false;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => { t.hidden = true; }, bad ? 7000 : 3000);
}

function fmtTime(iso) {
  if (!iso) return "—";
  const d = new Date(iso);
  if (isNaN(d)) return iso;
  return d.toLocaleString("zh-CN", { hour12: false });
}

function fmtClock(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  return isNaN(d) ? iso : d.toLocaleTimeString("zh-CN", { hour12: false, hour: "2-digit", minute: "2-digit" });
}

function fmtBytes(n) {
  if (!n) return "0 B";
  const units = ["B", "KB", "MB", "GB"];
  let i = 0;
  while (n >= 1024 && i < units.length - 1) { n /= 1024; i++; }
  return n.toFixed(i ? 1 : 0) + " " + units[i];
}

const MIC_STATES = { listening: "正在记录", paused: "已暂停", disabled: "已关闭", error: "不可用", unavailable: "不使用", starting: "正在打开", stopped: "服务未运行" };

function badge(text, kind) { return h("span", { class: "badge " + (kind || "") }, text); }

function modeBadge(mode) {
  if (mode === "local") return badge("本地", "local");
  if (mode === "cloud") return badge("云端", "cloud");
  return badge("未启用", "warn");
}

function today() {
  const d = new Date();
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

function kv(pairs) {
  return h("dl", { class: "kv" }, pairs.map(([k, v]) => [h("dt", {}, k), h("dd", {}, v)]));
}

// ---------- 接口 ----------

class ApiError extends Error {
  constructor(status, body) {
    super((body && (body.error || body.detail)) || `HTTP ${status}`);
    this.status = status;
    this.body = body || {};
  }
}

async function api(path, body) {
  const headers = { "Accept": "application/json" };
  const token = sessionStorage.getItem(TOKEN_KEY);
  if (token) headers["Authorization"] = "Bearer " + token;
  const init = { headers, credentials: "same-origin" };
  if (body !== undefined) {
    init.method = "POST";
    headers["Content-Type"] = "application/json";
    headers["X-Locket-Admin"] = "1";
    init.body = JSON.stringify(body);
  }
  const resp = await fetch(path, init);
  let data = null;
  try { data = await resp.json(); } catch (e) { data = null; }
  if (resp.status === 401) { showTokenPrompt(); throw new ApiError(401, data); }
  if (!resp.ok) throw new ApiError(resp.status, data);
  return data;
}

async function act(fn, okText) {
  try {
    const result = await fn();
    if (result && result.restart_needed && result.restart_needed.length) {
      toast("已保存。以下项需要重启服务才会生效:" + result.restart_needed.join("、") + "。可以在「网络接入」页或概览页点「重启服务」。");
    } else if (okText) {
      toast(okText);
    }
    return result;
  } catch (err) {
    if (err.status !== 401) toast(err.message, true);
    throw err;
  }
}

async function loadSettings() {
  state.settings = await api("/api/admin/settings");
  return state.settings;
}

// ---------- 令牌输入(从其他设备访问时) ----------

function showTokenPrompt() {
  const input = h("input", { type: "password", placeholder: "lk_…", autocomplete: "off" });
  const main = document.getElementById("main");
  setKids(main, 
    h("h1", {}, "需要令牌"),
    h("div", { class: "card" },
      h("p", {}, "这个请求不是从本机直接发来的(其他设备、HTTPS 隧道或 Docker),需要令牌。"),
      h("p", {}, "完整管理(填写密钥、确认云端服务、创建令牌):在电脑上运行 ", h("code", {}, "locket token add 我 --scope owner"),
        ",Docker 里运行 ", h("code", {}, "docker compose exec locket locket token add 我 --scope owner"), "。"),
      h("p", {}, "只做日常管理(暂停收音、切换模型):用 ", h("code", {}, "--scope read,admin"), " 的令牌。"),
      h("p", { class: "muted small" }, "令牌只保存在这个浏览器标签页里,关闭后失效。"),
      h("div", { class: "row" }, input,
        h("button", { class: "primary", onclick: () => {
          sessionStorage.setItem(TOKEN_KEY, input.value.trim());
          route();
        } }, "进入")))
  );
}

// ---------- 页面:概览 ----------

async function pageOverview(main) {
  const [st, settings] = await Promise.all([api("/api/status"), loadSettings()]);
  state.status = st;
  const cards = [];
  if (!st.storage.persistent && st.storage.warning) cards.push(h("div", { class: "banner bad" }, st.storage.warning));
  if (!st.serve.running) cards.push(h("div", { class: "banner warn" }, "服务没有运行。在电脑上运行 locket serve 启动。"));
  if (st.restart_needed && st.restart_needed.length) {
    cards.push(h("div", { class: "banner warn" }, "以下修改需要重启服务才会生效:" + st.restart_needed.join("、") + " ", restartButton()));
  }
  if (!settings.llm.enabled) cards.push(wizardCard(settings));

  const mic = st.mic || {};
  const micText = MIC_STATES[mic.state] || mic.state;
  const micKind = { listening: "ok", paused: "warn", error: "bad", unavailable: "warn" }[mic.state] || "";
  const pauseBtn = mic.state === "listening"
    ? h("button", { onclick: () => act(() => api("/api/admin/listening", { paused: true }), "已暂停收音").then(route) }, "暂停收音")
    : mic.state === "paused"
      ? h("button", { class: "primary", onclick: () => act(() => api("/api/admin/listening", { paused: false }), "已恢复收音").then(route) }, "恢复收音")
      : null;

  cards.push(h("div", { class: "grid" },
    h("div", { class: "card" }, h("h2", {}, "电脑麦克风"), h("p", {}, badge(micText, micKind)),
      mic.error ? h("p", { class: "muted small" }, mic.error) : null, pauseBtn),
    h("div", { class: "card" }, h("h2", {}, "语音识别"), h("p", {}, modeBadge(st.privacy.asr.mode), " ", st.privacy.asr.detail)),
    h("div", { class: "card" }, h("h2", {}, "记忆整理"), h("p", {}, modeBadge(st.privacy.llm.mode), " ", st.privacy.llm.detail)),
    h("div", { class: "card" }, h("h2", {}, "说话人"), h("p", {}, modeBadge(st.privacy.speaker.mode), " ", st.privacy.speaker.detail)),
  ));

  cards.push(h("div", { class: "grid" },
    h("div", { class: "card" }, h("h2", {}, "服务"), kv([
      ["状态", st.serve.running ? badge("运行中", "ok") : badge("未运行", "bad")],
      ["启动于", fmtTime(st.serve.started)],
      ["版本", st.serve.version],
      ["时区", st.timezone],
    ])),
    h("div", { class: "card" }, h("h2", {}, "数据"), kv([
      ["转写分段", st.counts.segments],
      ["交谈 / 摘要", `${st.counts.conversations} / ${st.counts.summaries}`],
      ["Agent 观察", st.counts.observations],
      ["录音", `${st.audio.files} 段,${fmtBytes(st.audio.bytes)}(保存 ${st.audio.kept} 段)`],
      ["持久化", st.storage.persistent ? badge("是", "ok") : badge("否", "bad")],
    ])),
    h("div", { class: "card" }, h("h2", {}, "最近"), kv([
      ["转写", fmtTime(st.last.segment)],
      ["摘要", fmtTime(st.last.summary)],
      ["交谈", fmtTime(st.last.conversation)],
      ["画像", fmtTime(st.last.profile)],
    ])),
  ));

  const sources = (st.sources || []).filter((s) => s.kind !== "mic");
  if (sources.length) {
    cards.push(h("div", { class: "card" }, h("h2", {}, "流式来源与设备"),
      h("table", {}, h("tr", {}, h("th", {}, "名称"), h("th", {}, "类型"), h("th", {}, "状态"), h("th", {}, "最近音频")),
        sources.map((s) => h("tr", {}, h("td", {}, s.name), h("td", {}, s.kind),
          h("td", {}, s.online ? badge(s.muted ? "已静音" : (s.mode === "listening" ? "聆听中" : "在线"), s.muted ? "warn" : "ok") : badge("离线")),
          h("td", {}, fmtTime(s.last_audio)))))));
  }
  const p = st.pipeline || {};
  cards.push(h("p", { class: "muted small" },
    `识别队列 ${p.queued ?? 0},已处理 ${p.processed ?? 0},失败 ${p.failed ?? 0},无语音 ${p.empty ?? 0}`));
  setKids(main, h("h1", {}, "概览"), ...cards);
}

function wizardCard(settings) {
  return h("div", { class: "card" },
    h("h2", {}, "第一步:配置记忆整理模型"),
    h("p", { class: "muted" }, "录音在本机转写。整理成摘要、交谈记忆和画像需要一个大模型,默认推荐云端服务商。没有配置时转写仍会保存并可检索。"),
    llmForm(settings, settings.llm.default, () => route()));
}

// ---------- 记忆整理表单(向导和记忆整理页共用) ----------

function llmForm(settings, initialId, onSaved) {
  const presets = settings.llm.presets;
  // OpenRouter 回调请求带不了令牌,只有本机免令牌访问时才能用登录
  const local = !sessionStorage.getItem(TOKEN_KEY) &&
    (location.hostname === "localhost" || location.hostname === "127.0.0.1" || location.hostname === "[::1]");
  let current = presets.find((p) => p.id === initialId) || presets[0];
  const box = h("div", {});

  function render() {
    const p = current;
    const keyInput = h("input", { type: "password", autocomplete: "off",
      placeholder: p.key.set ? `已保存 ${p.key.hint},留空则不修改` : "粘贴 API Key" });
    const urlInput = h("input", { type: "text", placeholder: "https://…/v1", value: p.id === settings.llm.provider ? settings.llm.base_url : "" });
    const modelSelect = h("select", {}, h("option", { value: "" }, "先点「读取模型列表」"));
    const modelInput = h("input", { type: "text", placeholder: "或直接输入模型名", value: p.id === settings.llm.provider ? settings.llm.model : "" });
    const consent = h("input", { type: "checkbox", checked: p.consented });
    const status = h("span", { class: "muted small" });

    const body = () => ({
      provider: p.id,
      base_url: p.id === "custom" ? urlInput.value.trim() : null,
      api_key: keyInput.value.trim() || null,
    });
    const model = () => modelSelect.value || modelInput.value.trim();

    const loadModels = async () => {
      status.textContent = "读取中…";
      try {
        const r = await api("/api/admin/llm/models", body());
        setKids(modelSelect, ...r.models.map((m) => h("option", { value: m, selected: m === (r.suggested || modelInput.value) }, m)));
        status.textContent = `找到 ${r.models.length} 个模型` + (r.suggested ? `,推荐 ${r.suggested}` : "");
      } catch (err) { status.textContent = ""; toast(err.message, true); }
    };
    const test = async () => {
      status.textContent = "测试中…";
      try {
        const r = await api("/api/admin/llm/test", { ...body(), model: model() });
        status.textContent = "测试成功,模型回复:" + r.reply;
      } catch (err) { status.textContent = ""; toast(err.message, true); }
    };
    const save = async () => {
      await act(() => api("/api/admin/llm", { ...body(), model: model(), consent: consent.checked }), "已保存,马上生效");
      onSaved && onSaved();
    };
    const login = async () => {
      try {
        const r = await api("/api/admin/llm/openrouter/start", {});
        location.href = r.url;
      } catch (err) { toast(err.message, true); }
    };

    const needsKey = p.auth !== "none";
    setKids(box, 
      h("div", { class: "presets" }, presets.map((x) => h("button", {
        class: "preset" + (x.id === p.id ? " on" : ""), type: "button",
        onclick: () => { current = x; render(); },
      }, h("div", { class: "name" }, x.name), h("div", { class: "small muted" },
        x.local ? "本地" : (x.id === "custom" ? "OpenAI 兼容地址" : "云端"),
        x.key.set ? " · 已有密钥" : "", x.consented ? " · 已确认" : "")))),
      p.id === "custom" ? h("label", { class: "field" }, h("span", {}, "Base URL"), urlInput) :
        h("p", { class: "muted small" }, "地址:" + p.base_url),
      p.local ? h("p", { class: "muted small" }, "需要先在电脑上安装并运行 Ollama,并拉取一个模型(例如 ollama pull qwen3:4b)。", " ",
        h("a", { href: p.key_url, target: "_blank", rel: "noopener" }, "下载 Ollama")) : null,
      needsKey ? h("label", { class: "field" }, h("span", {}, "API Key" + (p.auth === "optional" ? "(可选)" : "")), keyInput,
        p.key_url ? h("div", { class: "small" }, h("a", { href: p.key_url, target: "_blank", rel: "noopener" }, "去获取密钥")) : null) : null,
      p.oauth ? h("div", { class: "row" },
        local ? h("button", { type: "button", onclick: login }, "用 OpenRouter 账号登录(自动取得密钥)")
          : h("span", { class: "muted small" }, "用令牌访问时不能使用 OpenRouter 登录(Docker 也是这种情况),请在 openrouter.ai 创建 API Key 后粘贴到上面。")) : null,
      h("div", { class: "row" }, h("button", { type: "button", onclick: loadModels }, "读取模型列表"), modelSelect, modelInput),
      p.local ? null : h("label", { class: "check" }, consent, h("span", {},
        `我了解:启用后,转写文本、摘要和画像会发送到 ${p.name}(${p.base_url || "你填写的地址"}),用于整理记忆和回答问题。录音本身不会发送。`)),
      h("div", { class: "row" },
        h("button", { type: "button", onclick: test }, "发送测试消息"),
        h("button", { type: "button", class: "primary", onclick: save }, "保存并启用"),
        status),
    );
  }
  render();
  return box;
}

// ---------- 页面:记忆整理 ----------

async function pageLLM(main) {
  const s = await loadSettings();
  const llm = s.llm;
  const params = new URLSearchParams(location.hash.split("?")[1] || "");
  const notes = [];
  if (params.get("openrouter") === "ok") notes.push(h("div", { class: "banner info" }, "OpenRouter 登录成功,密钥已保存。请选择模型、测试并保存。"));
  const consented = llm.presets.filter((p) => (p.consented && p.key.set) || p.local);
  setKids(main, 
    h("h1", {}, "记忆整理"),
    ...notes,
    h("div", { class: "card" }, h("h2", {}, "当前"),
      llm.enabled ? kv([
        ["服务商", (llm.presets.find((p) => p.id === llm.provider) || { name: llm.provider || "自定义" }).name],
        ["模型", llm.model],
        ["位置", llm.is_local ? badge("本地", "local") : badge("云端", "cloud")],
        ["密钥", llm.key.set ? llm.key.hint : "无"],
      ]) : h("p", { class: "muted" }, "还没有配置。没有模型时转写照常保存,但不会整理成摘要和交谈记忆。"),
      llm.enabled ? h("div", { class: "row" }, h("button", { class: "danger", onclick: async () => {
        if (!confirm("关闭记忆整理?转写会继续保存。")) return;
        await act(() => api("/api/admin/llm/disable", {}), "已关闭"); route();
      } }, "关闭记忆整理")) : null),
    consented.length > 1 ? h("div", { class: "card" }, h("h2", {}, "快速切换"),
      h("p", { class: "muted small" }, "这些服务商已经确认过隐私并保存了密钥,Agent 也可以通过 MCP 的 use_llm 在它们之间切换。"),
      h("div", { class: "row" }, consented.filter((p) => !p.local).map((p) => h("button", {
        disabled: p.id === llm.provider,
        onclick: async () => { await act(() => api("/api/admin/llm/use", { provider: p.id }), "已切换到 " + p.name); route(); },
      }, p.name)))) : null,
    h("div", { class: "card" }, h("h2", {}, "配置服务商"), llmForm(s, llm.provider || llm.default, () => route())),
  );
}

// ---------- 页面:语音识别 ----------

async function pageASR(main) {
  const s = await loadSettings();
  const asr = s.asr;
  const model = h("select", {}, asr.models.map((m) => h("option", { value: m, selected: m === asr.model }, m)));
  const lang = h("input", { type: "text", value: asr.language, placeholder: "留空自动识别,如 zh、en" });
  const cloud = asr.cloud;
  const preset = h("select", {}, asr.cloud_presets.map((p) => h("option", { value: p.id, selected: p.id === (cloud.provider || "openai") }, p.name)));
  const cUrl = h("input", { type: "text", value: cloud.base_url, placeholder: "自定义时填写 https://…/v1" });
  const cModel = h("input", { type: "text", value: cloud.model || "whisper-1" });
  const cKey = h("input", { type: "password", autocomplete: "off", placeholder: cloud.key.set ? `已保存 ${cloud.key.hint}` : "API Key" });
  const cConsent = h("input", { type: "checkbox", checked: cloud.consent });
  setKids(main, 
    h("h1", {}, "语音识别"),
    h("div", { class: "card" }, h("h2", {}, "当前"),
      h("p", {}, asr.provider === "local" ? [badge("本地", "local"), ` faster-whisper ${asr.model}`] : [badge("云端", "cloud"), ` ${cloud.base_url} / ${cloud.model}`])),
    h("div", { class: "card" }, h("h2", {}, "本地模型(默认,录音不离开电脑)"),
      h("p", { class: "muted small" }, "模型越大越准、越慢。首次使用某个模型时会下载(small 约 460MB)。"),
      h("label", { class: "field" }, h("span", {}, "模型"), model),
      h("label", { class: "field" }, h("span", {}, "语言"), lang),
      h("button", { class: "primary", onclick: async () => {
        await act(() => api("/api/admin/asr/local", { model: model.value, language: lang.value.trim() }), "已切换到本地识别"); route();
      } }, asr.provider === "local" ? "保存" : "切换到本地识别")),
    h("div", { class: "card" }, h("h2", {}, "云端识别(可选)"),
      h("label", { class: "field" }, h("span", {}, "服务商"), preset),
      h("label", { class: "field" }, h("span", {}, "Base URL(自定义时)"), cUrl),
      h("label", { class: "field" }, h("span", {}, "模型"), cModel),
      h("label", { class: "field" }, h("span", {}, "API Key"), cKey),
      h("label", { class: "check" }, cConsent, h("span", {}, "我了解:启用后,录音会上传到这个服务商做识别。")),
      h("div", { class: "row" },
        h("button", { class: "primary", onclick: async () => {
          await act(() => api("/api/admin/asr/cloud", { provider: preset.value, base_url: cUrl.value.trim() || null,
            model: cModel.value.trim(), api_key: cKey.value.trim() || null, consent: cConsent.checked }), "已启用云端识别");
          route();
        } }, "保存并启用云端识别"),
        cloud.configured && asr.provider === "local" ? h("button", { onclick: async () => {
          await act(() => api("/api/admin/asr/use", { provider: "cloud" }), "已切换到云端识别"); route();
        } }, "切回已配置的云端识别") : null)),
  );
}

// ---------- 页面:输入源 ----------

async function pageSources(main) {
  const s = await loadSettings();
  const devices = await api("/api/admin/audio/devices").then((r) => r.items).catch(() => []);
  const mic = s.sources.mic;
  const st = mic.status || {};
  const devSelect = h("select", {}, h("option", { value: "", selected: !mic.device }, "系统默认输入设备"),
    devices.map((d) => h("option", { value: d.value || d.name, selected: (d.value || d.name) === mic.device }, d.name + (d.default ? "(默认)" : ""))));
  const origin = location.origin;
  const wsUrl = origin.replace(/^http/, "ws") + "/ws/audio";
  const modules = s.modules.map((m) => h("div", { class: "card" + (m.state === "available" ? "" : " disabled") },
    h("h2", {}, m.name), h("p", {}, m.state === "available" ? badge("可用", "ok") : badge("暂未开放")), h("p", { class: "muted small" }, m.detail)));
  setKids(main, 
    h("h1", {}, "输入源"),
    h("div", { class: "grid" }, modules),
    h("div", { class: "card" }, h("h2", {}, "电脑麦克风(主要输入)"),
      s.in_container ? h("div", { class: "banner warn" }, "在容器里运行时无法使用电脑麦克风,请用流式接入或音频文件。") : null,
      kv([["状态", MIC_STATES[st.state] || st.state || "—"], ["说明", st.error || "无"]]),
      h("label", { class: "check" }, h("input", { type: "checkbox", checked: mic.enabled, onchange: async (e) => {
        await act(() => api("/api/admin/mic", { enabled: e.target.checked }), e.target.checked ? "已打开麦克风" : "已关闭麦克风"); route();
      } }), h("span", {}, "启用电脑麦克风(写入配置,下次启动仍然有效)")),
      h("div", { class: "row" }, devSelect, h("button", { onclick: async () => {
        await act(() => api("/api/admin/mic", { device: devSelect.value }), "已切换输入设备"); route();
      } }, "使用这个设备")),
      st.state === "listening" ? h("button", { onclick: async () => { await act(() => api("/api/admin/listening", { paused: true }), "已暂停"); route(); } }, "暂停收音")
        : st.state === "paused" ? h("button", { class: "primary", onclick: async () => { await act(() => api("/api/admin/listening", { paused: false }), "已恢复"); route(); } }, "恢复收音") : null,
      h("p", { class: "muted small" }, "暂停会关闭音频流,系统的麦克风指示灯随之熄灭;服务重启后按配置恢复。macOS 第一次使用时会请求麦克风权限。")),
    h("div", { class: "card" }, h("h2", {}, "流式接入(ESP32、手机)"),
      h("label", { class: "check" }, h("input", { type: "checkbox", checked: s.sources.network.enabled, onchange: async (e) => {
        await act(() => api("/api/admin/network", { enabled: e.target.checked }), "已保存"); route();
      } }), h("span", {}, "接受流式音频连接")),
      h("h3", {}, "ESP32 或其他设备"),
      h("p", { class: "muted small" }, "WebSocket 发送 16kHz、16bit、单声道 PCM。首条消息 {\"type\":\"hello\",\"token\":\"…\"},或用 Authorization: Bearer 请求头。令牌需要 write 范围,在「Agent 与令牌」页创建。"),
      h("pre", { class: "code" }, wsUrl.replace("localhost", "<电脑的局域网 IP>")),
      h("p", { class: "small" }, "局域网设备要先在 ", h("a", { href: "#/access" }, "网络接入"), " 页打开「允许局域网设备接入」,那里会列出完整地址。"),
      h("h3", {}, "手机"),
      h("p", { class: "muted small" }, "手机浏览器只在 HTTPS 下允许录音。在 ", h("a", { href: "#/access" }, "网络接入"), " 页开启 HTTPS 访问,再点「添加手机」,用手机扫二维码即可。"),
      h("h3", {}, "小智设备"),
      h("p", { class: "muted small" }, s.sources.xiaozhi.enabled
        ? `设备配网时把 OTA 地址填成 http://<电脑的局域网 IP>:<端口>${s.sources.xiaozhi.ota_path},然后在「设备」页输入屏幕上的激活码。唤起词:${s.sources.xiaozhi.wake_words.join("、")}`
        : "小智设备接入已关闭。")),
  );
}

// ---------- 重启 ----------

function restartButton() {
  return h("button", { class: "primary", onclick: restartServer }, "重启服务");
}

async function restartServer() {
  if (!confirm("重启服务?正在录的一段音频会先转写保存,大约需要几秒。")) return;
  const before = state.status && state.status.serve.started;
  try { await api("/api/admin/restart", {}); } catch (err) { toast(err.message, true); return; }
  toast("正在重启…");
  for (let i = 0; i < 60; i++) {
    await new Promise((r) => setTimeout(r, 1000));
    try {
      const st = await api("/api/status");
      if (st.serve.running && st.serve.started !== before) { toast("服务已重启"); route(); return; }
    } catch (err) { /* 重启期间连不上是正常的 */ }
  }
  toast("等了 60 秒服务还没有恢复。如果改了端口,请用新端口打开管理后台;否则请查看终端里的错误。", true);
}

// ---------- 页面:网络接入 ----------

async function pageAccess(main) {
  const a = await api("/api/admin/access");
  const ts = a.tailscale || {};
  const notes = [];
  if (a.restart_needed.length) {
    notes.push(h("div", { class: "banner warn" }, "以下修改需要重启服务才会生效:" + a.restart_needed.join("、") + " ", restartButton()));
  }

  const lanCard = h("div", { class: "card" }, h("h2", {}, "局域网接入(ESP32、小智设备)"),
    a.host_locked ? h("div", { class: "banner info" }, a.in_container
      ? "容器里监听地址固定为 0.0.0.0,局域网设备可以直接访问宿主机的端口。"
      : "监听地址被环境变量 LOCKET_SERVER_HOST 固定,这里不能修改。") : null,
    h("label", { class: "check" }, h("input", { type: "checkbox", checked: a.lan_enabled, disabled: a.host_locked, onchange: async (e) => {
      try { await act(() => api("/api/admin/access/lan", { enabled: e.target.checked })); } catch (err) { /* 已提示 */ }
      route();
    } }), h("span", {}, "允许局域网设备接入(监听 0.0.0.0)。所有非本机请求仍然需要令牌。改完需要重启服务。")),
    a.lan_enabled && a.lan_urls.length ? h("table", {},
      h("tr", {}, h("th", {}, "本机地址"), h("th", {}, "流式音频(ESP32)"), h("th", {}, "小智设备 OTA 地址")),
      a.lan_urls.map((u) => h("tr", {}, h("td", {}, u.ip), h("td", {}, h("code", {}, u.ws)), h("td", {}, h("code", {}, u.ota)))))
      : h("p", { class: "muted small" }, a.lan_enabled ? "没有检测到局域网地址。" : "打开后这里会列出 ESP32 和小智设备要填的地址。"),
    h("p", { class: "muted small" }, "第一次打开时,Windows 和 macOS 可能弹出防火墙提示,请选择允许(专用网络)。"));

  const funnelOk = h("input", { type: "checkbox" });
  const tsBody = [];
  if (a.in_container) {
    tsBody.push(h("p", { class: "muted" }, "容器里不能控制 Tailscale。请在宿主机上运行 tailscale serve,或用下面的「其他隧道」。"));
  } else if (!ts.installed) {
    tsBody.push(h("p", { class: "muted" }, "没有检测到 Tailscale。", h("a", { href: "https://tailscale.com/download", target: "_blank", rel: "noopener" }, "下载 Tailscale"), ",登录后刷新这个页面。"));
  } else if (!ts.running) {
    tsBody.push(h("p", { class: "muted" }, ts.error || "Tailscale 没有运行或没有登录。请先打开 Tailscale。"));
  } else {
    const modeText = { off: "未开启", serve: "已开启(只有你的 tailnet 设备能访问)", funnel: "已开启 Funnel(公网可以访问)" }[ts.mode];
    const funnelFree = [8443, 10000, 443].some((port) => ts.free_ports.includes(port) || port === ts.port);
    tsBody.push(kv([["设备", ts.dns_name], ["状态", ts.mode === "off" ? badge(modeText) : badge(modeText, ts.mode === "funnel" ? "warn" : "ok")],
      ["地址", ts.url ? h("a", { href: ts.url, target: "_blank", rel: "noopener" }, ts.url) : "—"]]));
    const set = async (mode, confirmFunnel) => {
      try { await act(() => api("/api/admin/access/tailscale", { mode, confirm: Boolean(confirmFunnel) }), mode === "off" ? "已关闭" : "已开启"); } catch (err) { /* 已提示 */ }
      route();
    };
    tsBody.push(
      h("p", { class: "muted small" }, ts.port ? `Locket 使用 Tailscale 的 HTTPS 端口 ${ts.port}。` : "Locket 会选一个没有被占用的 HTTPS 端口(优先 8443),不会改动你已有的 Tailscale Serve 和 Funnel 配置。"),
      h("div", { class: "row" },
        h("button", { class: ts.mode === "serve" ? "" : "primary", disabled: ts.mode === "serve", onclick: () => set("serve") }, "开启 Serve(推荐)"),
        ts.mode !== "off" ? h("button", { class: "danger", onclick: () => set("off") }, "关闭") : null),
      h("p", { class: "muted small" }, "Serve:手机安装 Tailscale 并登录同一个账号后即可访问,外人访问不到。"),
      h("h3", {}, "公网访问(Funnel)"),
      ts.funnel_allowed ? [
        h("label", { class: "check" }, funnelOk, h("span", {}, "我了解:开启后任何人都能访问这个地址(所有请求仍然需要令牌)。适合手机没有安装 Tailscale 的情况。")),
        funnelFree ? null : h("p", { class: "muted small" }, "Funnel 只能用 8443、10000、443 端口,它们都已经被别的服务使用。"),
        h("button", { disabled: ts.mode === "funnel" || !funnelFree, onclick: () => {
          if (!funnelOk.checked) { toast("请先勾选确认", true); return; }
          set("funnel", true);
        } }, "开启 Funnel"),
      ] : h("p", { class: "muted small" }, "这台设备没有 Funnel 权限。需要时在 Tailscale 管理后台的访问策略里允许 funnel。"));
  }

  const pub = h("input", { type: "text", value: a.public_url, placeholder: "https://locket.example.com" });
  const httpsCard = h("div", { class: "card" }, h("h2", {}, "HTTPS 访问(手机、外网)"),
    h("p", { class: "muted small" }, "手机浏览器只在 HTTPS 下允许录音;设备在外面时也要通过 HTTPS 隧道接入。"),
    h("h3", {}, "Tailscale"), tsBody,
    h("h3", {}, "其他隧道(Cloudflare Tunnel 等)"),
    h("p", { class: "muted small" }, "隧道转发到 http://127.0.0.1:" + a.port + ",把它的公网地址填在这里,用于生成手机链接。"),
    h("div", { class: "row" }, pub, h("button", { onclick: async () => {
      try { await act(() => api("/api/admin/access/public_url", { url: pub.value.trim() }), "已保存"); } catch (err) { /* 已提示 */ }
      route();
    } }, "保存")));

  const phoneName = h("input", { type: "text", placeholder: "名称,如 iphone", maxlength: "30" });
  const phoneOut = h("div", {});
  const phoneCard = h("div", { class: "card" }, h("h2", {}, "添加手机"),
    a.https_url ? [
      h("p", { class: "muted small" }, "生成一个只能上传音频的令牌和录音链接。用手机扫描二维码,在浏览器里打开即可录音。"),
      h("div", { class: "row" }, phoneName, h("button", { class: "primary", onclick: async () => {
        let r;
        try { r = await act(() => api("/api/admin/phone", { name: phoneName.value.trim() || "phone" })); } catch (err) { return; }
        setKids(phoneOut,
          h("img", { src: r.qr, alt: "手机录音二维码", width: "220", height: "220" }),
          h("p", { class: "small" }, "或在手机上打开:"), h("pre", { class: "code" }, r.url),
          h("p", { class: "muted small" }, `链接里含有令牌 ${r.name},只显示这一次,不要发给别人。不用时在「Agent 与令牌」页吊销。`));
      } }, "生成二维码")),
      phoneOut,
    ] : h("p", { class: "muted" }, "先开启上面的 Tailscale 访问,或填写其他隧道的公网地址。"));

  setKids(main, h("h1", {}, "网络接入"), ...notes, lanCard, httpsCard, phoneCard);
}

// ---------- 页面:记忆 ----------

async function pageMemories(main) {
  const params = new URLSearchParams(location.hash.split("?")[1] || "");
  const date = params.get("date") || today();
  const topic = params.get("topic") || "";
  const person = params.get("person") || "";
  const q = params.get("q") || "";
  const tags = await api("/api/tags");
  const dateInput = h("input", { type: "date", value: date, onchange: (e) => go({ date: e.target.value }) });
  const search = h("input", { type: "text", value: q, placeholder: "关键词" });
  const go = (p) => { location.hash = "#/memories?" + new URLSearchParams(p).toString(); };
  const chip = (name, kind, on) => h("button", { class: "chip" + (on ? " on" : ""), onclick: () => go(on ? {} : { [kind]: name }) }, name);
  const results = h("div", { class: "card" }, h("p", { class: "muted" }, "加载中…"));

  setKids(main, 
    h("h1", {}, "记忆"),
    h("div", { class: "card" },
      h("div", { class: "row" }, dateInput, search,
        h("button", { onclick: () => go(search.value.trim() ? { q: search.value.trim() } : { date }) }, "检索")),
      tags.topics.length ? h("div", {}, h("span", { class: "muted small" }, "主题"), h("div", { class: "chips" }, tags.topics.map((t) => chip(t.name, "topic", t.name === topic)))) : null,
      tags.people.length ? h("div", {}, h("span", { class: "muted small" }, "人物"), h("div", { class: "chips" }, tags.people.map((t) => chip(t.name, "person", t.name === person)))) : null),
    results,
  );

  if (q || topic || person) {
    const r = await api("/api/admin/search?" + new URLSearchParams({ q, topic, person, limit: "50" }));
    setKids(results, h("h2", {}, q ? `「${q}」的结果` : `${topic || person} 的记忆`),
      r.items.length ? r.items.map(memoryItem) : h("p", { class: "muted" }, "没有找到。"));
    return;
  }
  const day = await api("/api/day?" + new URLSearchParams({ date }));
  const sections = [];
  const u = day.utterances || {};
  sections.push(h("p", { class: "muted small" }, `${day.date}:交谈 ${day.conversations.length},摘要 ${day.summaries.length},观察 ${day.observations.length}` +
    (u.me || u.other ? `;我说了 ${u.me || 0} 句,他人 ${u.other || 0} 句` : "")));
  for (const [title, items] of [["交谈", day.conversations], ["摘要", day.summaries], ["Agent 观察", day.observations]]) {
    if (items.length) sections.push(h("h2", {}, title), ...items.map(memoryItem));
  }
  const rawBox = h("div", {});
  sections.push(h("div", { class: "row" }, h("button", { onclick: () => loadRaw(rawBox, date) }, "查看当天的原始转写")), rawBox);
  if (!day.conversations.length && !day.summaries.length && !day.observations.length) {
    sections.unshift(h("p", { class: "muted" }, "这一天还没有整理好的记忆。转写会在对话结束几分钟后整理。"));
  }
  setKids(results, ...sections);
}

function memoryItem(m) {
  const d = m.details || {};
  const list = (title, arr) => arr && arr.length ? h("div", {}, h("span", { class: "muted small" }, title), h("ul", {}, arr.map((x) => h("li", {}, x)))) : null;
  const extra = h("div", {});
  const el = h("div", { class: "item" },
    h("div", { class: "meta" }, fmtTime(m.time), m.ended ? "– " + fmtClock(m.ended) : "", badge(kindName(m.kind)), m.source,
      m.speaker ? badge(m.speaker === "me" ? "我" : "他人") : null),
    m.title ? h("div", { class: "title" }, m.title) : null,
    // 存储的 text 末尾附带决定和待办(给 Agent 读);这里已经单独列出,只显示第一段摘要
    h("div", {}, (d.decisions || d.my_todos || d.their_commitments) ? m.text.split("\n")[0] : m.text),
    list("决定", d.decisions), list("我的待办", d.my_todos), list("对方答应", d.their_commitments),
    m.tags ? h("div", { class: "chips" }, [...(m.tags.topic || []), ...(m.tags.person || [])].map((t) => h("span", { class: "chip" }, t))) : null,
    h("div", { class: "row" },
      m.kind === "conversation" || m.kind === "summary" ? h("button", { onclick: () => loadTranscript(extra, m.id) }, "原文") : null,
      m.kind === "segment" ? h("button", { onclick: () => act(() => api("/api/admin/keep", { ids: [m.id], keep: true }), "已保存录音,不会被自动删除") }, "保存录音") : null,
      h("button", { class: "danger", onclick: async () => {
        if (!confirm("删除这条记忆?不可恢复。")) return;
        await act(() => api("/api/admin/forget", { ids: [m.id] }), "已删除");
        el.remove();
      } }, "删除")),
    extra);
  return el;
}

function kindName(k) {
  return { conversation: "交谈", summary: "摘要", observation: "观察", profile: "画像", segment: "转写" }[k] || k;
}

function transcriptLines(items) {
  return items.map((s) => h("div", { class: "line" }, h("span", { class: "who" + (s.speaker === "me" ? " me" : "") },
    s.speaker === "me" ? "我" : s.speaker === "other" ? "他人" : fmtClock(s.time)), h("span", {}, s.text)));
}

async function loadTranscript(box, id) {
  try {
    const r = await api("/api/admin/conversation?" + new URLSearchParams({ id }));
    setKids(box, h("div", { class: "card" }, r.transcript.length ? transcriptLines(r.transcript) : h("p", { class: "muted" }, "原始转写已被删除。")));
  } catch (err) { toast(err.message, true); }
}

async function loadRaw(box, date) {
  const since = new Date(date + "T00:00:00");
  const until = new Date(since.getTime() + 86400000);
  try {
    const r = await api("/api/admin/segments?" + new URLSearchParams({ since: since.toISOString(), until: until.toISOString() }));
    const segs = r.items.filter((i) => i.kind === "segment");
    setKids(box, h("div", { class: "card" }, h("h2", {}, `原始转写(${segs.length} 句)`),
      segs.length ? segs.map(memoryItem) : h("p", { class: "muted" }, "没有转写。"),
      segs.length ? h("div", { class: "row" }, h("button", { class: "danger", onclick: () => forgetRange(since, until) }, "删除这一天的全部记录")) : null));
  } catch (err) { toast(err.message, true); }
}

async function forgetRange(since, until) {
  const body = { since: since.toISOString(), until: until.toISOString() };
  try {
    const pv = await api("/api/admin/forget_range/preview", body);
    const c = pv.counts;
    if (!confirm(`将删除 ${c.segments} 条转写、${c.memories} 条记忆、${c.audio} 段录音,不可恢复。确定?`)) return;
    await act(() => api("/api/admin/forget_range", body), "已删除");
    route();
  } catch (err) { toast(err.message, true); }
}

// ---------- 页面:Agent 与令牌 ----------

async function pageAgents(main) {
  const [tokens, log] = await Promise.all([api("/api/admin/tokens"), api("/api/admin/log")]);
  const name = h("input", { type: "text", placeholder: "名称,如 claude、cursor、phone" });
  const scopes = ["read", "write", "admin"].map((sc) => h("input", { type: "checkbox", value: sc, checked: sc === "read" }));
  const created = h("div", {});
  const scopeNames = { read: "读取记忆", write: "写入观察、上传音频", admin: "管理 Locket" };
  setKids(main, 
    h("h1", {}, "Agent 与令牌"),
    h("div", { class: "card" }, h("h2", {}, "新建令牌"),
      h("p", { class: "muted small" }, "每个 Agent 或设备用一个令牌。admin 范围允许 Agent 暂停收音、切换模型、确认设备;填写密钥和创建令牌始终只能在这里由你完成。"),
      h("div", { class: "row" }, name, scopes.map((c) => h("label", { class: "row" }, c, scopeNames[c.value]))),
      h("button", { class: "primary", onclick: async () => {
        const r = await act(() => api("/api/admin/tokens", { name: name.value.trim(), scopes: scopes.filter((c) => c.checked).map((c) => c.value) }));
        setKids(created, h("div", { class: "banner info" }, "令牌只显示这一次,请复制保存:"), h("pre", { class: "code" }, r.token),
          h("p", { class: "muted small" }, "本机 Agent(stdio)的 MCP 配置:"), h("pre", { class: "code" }, r.mcp_stdio),
          h("p", { class: "muted small" }, `HTTP 模式:${r.mcp_http},请求头 Authorization: Bearer <令牌>。管理工具在 HTTP 模式下立即生效。`));
        pageAgentsList(listBox);
      } }, "创建"), created),
    h("div", { class: "card" }, h("h2", {}, "已有令牌"), (listBox = h("div", {}))),
    h("div", { class: "card" }, h("h2", {}, "最近的管理操作"),
      log.items.length ? h("table", {}, h("tr", {}, h("th", {}, "时间"), h("th", {}, "操作者"), h("th", {}, "操作"), h("th", {}, "内容")),
        log.items.map((e) => h("tr", {}, h("td", {}, fmtTime(e.at)), h("td", {}, e.actor), h("td", {}, e.action), h("td", { class: "small" }, e.detail))))
        : h("p", { class: "muted" }, "还没有记录。")),
  );
  var listBox;
  renderTokens(listBox, tokens.items);
}

async function pageAgentsList(box) { renderTokens(box, (await api("/api/admin/tokens")).items); }

function renderTokens(box, items) {
  setKids(box, items.length ? h("table", {}, h("tr", {}, h("th", {}, "名称"), h("th", {}, "范围"), h("th", {}, "创建于"), h("th", {}, "")),
    items.map((t) => h("tr", {}, h("td", {}, t.name), h("td", {}, t.scopes.join(", ")), h("td", {}, fmtTime(t.created_at)),
      h("td", {}, t.revoked ? badge("已吊销") : h("button", { class: "danger", onclick: async () => {
        if (!confirm(`吊销 ${t.name}?使用它的 Agent 或设备会立刻失去访问权限。`)) return;
        await act(() => api("/api/admin/tokens/revoke", { name: t.name }), "已吊销"); pageAgentsList(box);
      } }, "吊销"))))) : h("p", { class: "muted" }, "还没有令牌。"));
}

// ---------- 页面:设备 ----------

async function pageDevices(main) {
  const devices = (await api("/api/admin/devices")).items;
  const code = h("input", { type: "text", placeholder: "6 位激活码", maxlength: "6", inputmode: "numeric" });
  setKids(main, 
    h("h1", {}, "设备"),
    h("div", { class: "card" }, h("h2", {}, "确认新设备"),
      h("p", { class: "muted small" }, "小智设备第一次连上 Locket 时,屏幕会显示并朗读 6 位激活码。输入后设备才能上传音频。"),
      h("div", { class: "row" }, code, h("button", { class: "primary", onclick: async () => {
        await act(() => api("/api/admin/devices/approve", { code: code.value.trim() }), "设备已确认"); route();
      } }, "确认"))),
    h("div", { class: "card" }, h("h2", {}, "设备列表"),
      devices.length ? h("table", {}, h("tr", {}, h("th", {}, "名称"), h("th", {}, "状态"), h("th", {}, "最近在线"), h("th", {}, "")),
        devices.map((d) => h("tr", {}, h("td", {}, d.name), h("td", {}, d.approved ? badge("已确认", "ok") : badge("待确认", "warn")),
          h("td", {}, fmtTime(d.last_seen_at)),
          h("td", {}, h("button", { class: "danger", onclick: async () => {
            if (!confirm(`移除 ${d.name}?设备需要重新配对。`)) return;
            await act(() => api("/api/admin/devices/remove", { name: d.name }), "已移除"); route();
          } }, "移除")))))
        : h("p", { class: "muted" }, "还没有设备。")),
  );
}

// ---------- 页面:声纹 ----------

async function pageVoice(main) {
  const v = await api("/api/admin/voice");
  setKids(main, 
    h("h1", {}, "声纹"),
    h("div", { class: "card" },
      kv([["状态", v.enrolled ? badge("已录入", "ok") : badge("未录入", "warn")], ["录入于", fmtTime(v.created_at)], ["判断阈值", v.threshold]]),
      h("p", { class: "muted small" }, "录入自己的声音后,每句转写会标注「我」或「他人」,有他人说话的录音整理成交谈记忆。声纹只保存在本机数据库,不会发给任何服务。"),
      h("p", {}, "录入:在电脑终端运行 ", h("code", {}, v.enroll_command), ",对着麦克风说 15 秒左右。用 ", h("code", {}, "locket voice test"), " 校准阈值。"),
      v.enrolled ? h("button", { class: "danger", onclick: async () => {
        if (!confirm("删除声纹?之后不再区分「我」和「他人」。")) return;
        await act(() => api("/api/admin/voice/forget", {}), "已删除声纹"); route();
      } }, "删除声纹") : null),
  );
}

// ---------- 页面:隐私与通用 ----------

async function pagePrivacy(main) {
  const s = await loadSettings();
  const g = s.general;
  const interval = h("input", { type: "number", min: "1", max: "1440", value: g.summarize_interval_minutes });
  const hours = h("input", { type: "number", min: "1", max: "8760", value: g.audio_hours });
  const tz = h("input", { type: "text", value: g.timezone, placeholder: "留空使用系统时区,如 Asia/Shanghai" });
  const llmLine = !s.llm.enabled ? "未启用" : s.llm.is_local ? `本地 ${s.llm.base_url}` : `云端 ${s.llm.base_url}:转写文本、摘要和画像会发送到这里`;
  const asrLine = s.asr.provider === "local" ? "本地 faster-whisper,录音不离开电脑" : `云端 ${s.asr.cloud.base_url}:录音会上传到这里`;
  setKids(main, 
    h("h1", {}, "隐私与通用"),
    h("div", { class: "card" }, h("h2", {}, "数据去哪里"), kv([
      ["语音识别", asrLine], ["记忆整理", llmLine],
      ["语音合成", s.tts.provider === "local" ? "本地" : `云端 ${s.tts.cloud_host}`],
      ["声纹", s.speaker.enrolled ? "已录入,只存本机" : "未录入"],
      ["数据目录", g.data_dir], ["配置文件", g.config_path],
    ]), h("p", { class: "muted small" }, "录音原件按下面的时长自动删除,除非你在记忆页标记保存。转写和摘要保留到你删除为止。")),
    s.env_overrides.length ? h("div", { class: "banner warn" }, "以下配置被环境变量覆盖,在这里修改不会生效:" + s.env_overrides.join("、")) : null,
    h("div", { class: "card" }, h("h2", {}, "通用"),
      h("label", { class: "field" }, h("span", {}, "整理间隔(分钟)"), interval),
      h("label", { class: "field" }, h("span", {}, "录音保留(小时)"), hours),
      h("label", { class: "field" }, h("span", {}, "时区"), tz),
      h("button", { class: "primary", onclick: async () => {
        await act(() => api("/api/admin/general", { summarize_interval_minutes: Number(interval.value), audio_hours: Number(hours.value), timezone: tz.value.trim() }), "已保存");
        route();
      } }, "保存")),
  );
}

// ---------- 路由 ----------

const PAGES = {
  overview: pageOverview, memories: pageMemories, sources: pageSources, access: pageAccess, asr: pageASR, llm: pageLLM,
  agents: pageAgents, devices: pageDevices, voice: pageVoice, privacy: pagePrivacy,
};

async function route() {
  const name = (location.hash.replace(/^#\//, "").split("?")[0]) || "overview";
  const page = PAGES[name] || pageOverview;
  for (const a of document.querySelectorAll("nav a")) {
    a.classList.toggle("active", a.getAttribute("href") === "#/" + name);
  }
  const main = document.getElementById("main");
  try {
    await page(main);
  } catch (err) {
    if (err.status === 401) return;
    setKids(main, h("h1", {}, "出错了"), h("div", { class: "banner bad" }, err.message || String(err)));
  }
}

async function refreshBadge() {
  const el = document.getElementById("serve-badge");
  try {
    const st = await api("/api/status");
    state.status = st;
    const mic = st.mic || {};
    el.textContent = !st.serve.running ? "服务未运行" : mic.state === "listening" ? "● 正在记录" : mic.state === "paused" ? "已暂停收音" : "运行中";
    el.className = "badge " + (!st.serve.running ? "bad" : mic.state === "listening" ? "ok" : "warn");
  } catch (err) {
    el.textContent = "无法连接";
    el.className = "badge bad";
  }
}

window.addEventListener("hashchange", route);
route();
refreshBadge();
setInterval(refreshBadge, 5000);
