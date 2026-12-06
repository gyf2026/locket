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
  const box = document.getElementById("toast");
  box.textContent = bad ? tb(text) : text;
  box.className = bad ? "toast bad" : "toast";
  box.hidden = false;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => { box.hidden = true; }, bad ? 7000 : 3000);
}

function fmtTime(iso) {
  if (!iso) return "—";
  const d = new Date(iso);
  if (isNaN(d)) return iso;
  return d.toLocaleString(LANG === "en" ? "en-US" : "zh-CN", { hour12: false });
}

function fmtClock(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  return isNaN(d) ? iso : d.toLocaleTimeString(LANG === "en" ? "en-US" : "zh-CN", { hour12: false, hour: "2-digit", minute: "2-digit" });
}

function fmtBytes(n) {
  if (!n) return "0 B";
  const units = ["B", "KB", "MB", "GB"];
  let i = 0;
  while (n >= 1024 && i < units.length - 1) { n /= 1024; i++; }
  return n.toFixed(i ? 1 : 0) + " " + units[i];
}

const MIC_STATES = { listening: t("正在记录"), paused: t("已暂停"), disabled: t("已关闭"), error: t("不可用"), unavailable: t("不使用"), starting: t("正在打开"), stopped: t("服务未运行") };

function badge(text, kind) { return h("span", { class: "badge " + (kind || "") }, text); }

function modeBadge(mode) {
  if (mode === "local") return badge(t("本地"), "local");
  if (mode === "cloud") return badge(t("云端"), "cloud");
  return badge(t("未启用"), "warn");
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
      toast(t("已保存。以下项需要重启服务才会生效:") + result.restart_needed.map(tb).join(t("、")) + t("。可以在「网络接入」页或概览页点「重启服务」。"));
    } else if (okText) {
      toast(okText);
    }
    refreshBadge();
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
    h("h1", {}, t("需要令牌")),
    h("div", { class: "card" },
      h("p", {}, t("这个请求不是从本机直接发来的(其他设备、HTTPS 隧道或 Docker),需要令牌。")),
      h("p", {}, t("完整管理(填写密钥、确认云端服务、创建令牌):在电脑上运行 "), h("code", {}, t("locket token add 我 --scope owner")),
        t(",Docker 里运行 "), h("code", {}, t("docker compose exec locket locket token add 我 --scope owner")), "。"),
      h("p", {}, t("只做日常管理(暂停收音、切换模型):用 "), h("code", {}, "--scope read,admin"), t(" 的令牌。")),
      h("p", { class: "muted small" }, t("令牌只保存在这个浏览器标签页里,关闭后失效。")),
      h("div", { class: "row" }, input,
        h("button", { class: "primary", onclick: () => {
          sessionStorage.setItem(TOKEN_KEY, input.value.trim());
          route();
        } }, t("进入"))))
  );
}

// ---------- 页面:概览 ----------

async function pageOverview(main) {
  const [st, settings] = await Promise.all([api("/api/status"), loadSettings()]);
  state.status = st;
  const cards = [];
  if (!st.storage.persistent && st.storage.warning) cards.push(h("div", { class: "banner bad" }, tb(st.storage.warning)));
  if (!st.serve.running) cards.push(h("div", { class: "banner warn" }, t("服务没有运行。在电脑上运行 locket serve 启动。")));
  if (st.restart_needed && st.restart_needed.length) {
    cards.push(h("div", { class: "banner warn" }, t("以下修改需要重启服务才会生效:") + st.restart_needed.map(tb).join(t("、")) + " ", restartButton()));
  }
  if (!settings.llm.enabled) cards.push(wizardCard(settings));

  const mic = st.mic || {};
  const micText = MIC_STATES[mic.state] || mic.state;
  const micKind = { listening: "ok", paused: "warn", error: "bad", unavailable: "warn" }[mic.state] || "";
  const pauseBtn = mic.state === "listening"
    ? h("button", { onclick: () => act(() => api("/api/admin/listening", { paused: true, source: "mic" }), t("已暂停收音")).then(route) }, t("暂停麦克风"))
    : mic.state === "paused"
      ? h("button", { class: "primary", onclick: () => act(() => api("/api/admin/listening", { paused: false, source: "mic" }), t("已恢复收音")).then(route) }, t("恢复麦克风"))
      : null;

  if ((st.sources || []).some((x) => x.name !== "mic")) cards.push(inputsCard());
  cards.push(h("div", { class: "grid" },
    h("div", { class: "card" }, h("h2", {}, t("电脑麦克风")), h("p", {}, badge(micText, micKind)),
      mic.error ? h("p", { class: "muted small" }, tb(mic.error)) : null, pauseBtn),
    h("div", { class: "card" }, h("h2", {}, t("语音识别")), h("p", {}, modeBadge(st.privacy.asr.mode), " ", tb(st.privacy.asr.detail))),
    h("div", { class: "card" }, h("h2", {}, t("记忆整理")), h("p", {}, modeBadge(st.privacy.llm.mode), " ", tb(st.privacy.llm.detail)),
      organizeBox(settings.llm.enabled)),
    h("div", { class: "card" }, h("h2", {}, t("说话人")), h("p", {}, modeBadge(st.privacy.speaker.mode), " ", tb(st.privacy.speaker.detail))),
  ));

  cards.push(h("div", { class: "grid" },
    h("div", { class: "card" }, h("h2", {}, t("服务")), kv([
      [t("状态"), st.serve.running ? badge(t("运行中"), "ok") : badge(t("未运行"), "bad")],
      [t("启动于"), fmtTime(st.serve.started)],
      [t("版本"), st.serve.version],
      [t("时区"), st.timezone],
    ])),
    h("div", { class: "card" }, h("h2", {}, t("数据")), kv([
      [t("转写分段"), st.counts.segments],
      [t("交谈 / 摘要"), `${st.counts.conversations} / ${st.counts.summaries}`],
      [t("Agent 观察"), st.counts.observations],
      [t("录音"), t("{0} 段,{1}(保存 {2} 段)", st.audio.files, fmtBytes(st.audio.bytes), st.audio.kept)],
      [t("持久化"), st.storage.persistent ? badge(t("是"), "ok") : badge(t("否"), "bad")],
    ])),
    h("div", { class: "card" }, h("h2", {}, t("最近")), kv([
      [t("转写"), fmtTime(st.last.segment)],
      [t("摘要"), fmtTime(st.last.summary)],
      [t("交谈"), fmtTime(st.last.conversation)],
      [t("画像"), fmtTime(st.last.profile)],
    ])),
  ));

  const sources = (st.sources || []).filter((s) => s.kind !== "mic");
  if (sources.length) {
    cards.push(h("div", { class: "card" }, h("h2", {}, t("流式来源与设备")),
      h("table", {}, h("tr", {}, h("th", {}, t("名称")), h("th", {}, t("类型")), h("th", {}, t("状态")), h("th", {}, t("最近音频"))),
        sources.map((s) => h("tr", {}, h("td", {}, s.name), h("td", {}, s.kind),
          h("td", {}, s.online ? badge(s.muted ? t("已静音") : (s.mode === "listening" ? t("聆听中") : t("在线")), s.muted ? "warn" : "ok") : badge(t("离线"))),
          h("td", {}, fmtTime(s.last_audio)))))));
  }
  const p = st.pipeline || {};
  cards.push(h("p", { class: "muted small" },
    t("识别队列 {0},已处理 {1},失败 {2},无语音 {3}", p.queued ?? 0, p.processed ?? 0, p.failed ?? 0, p.empty ?? 0)));
  setKids(main, h("h1", {}, t("概览")), ...cards);
}

function wizardCard(settings) {
  return h("div", { class: "card" },
    h("h2", {}, t("第一步:配置记忆整理模型")),
    h("p", { class: "muted" }, t("录音在本机转写。整理成摘要、交谈记忆和画像需要一个大模型,默认推荐云端服务商。没有配置时转写仍会保存并可检索。")),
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
      placeholder: p.key.set ? t("已保存 {0},留空则不修改", p.key.hint) : t("粘贴 API Key") });
    const urlInput = h("input", { type: "text", placeholder: "https://…/v1", value: p.id === settings.llm.provider ? settings.llm.base_url : "" });
    const modelSelect = h("select", {}, h("option", { value: "" }, t("先点「读取模型列表」")));
    const modelInput = h("input", { type: "text", placeholder: t("或直接输入模型名"), value: p.id === settings.llm.provider ? settings.llm.model : "" });
    const consent = h("input", { type: "checkbox", checked: p.consented });
    const status = h("span", { class: "muted small" });

    const body = () => ({
      provider: p.id,
      base_url: p.id === "custom" ? urlInput.value.trim() : null,
      api_key: keyInput.value.trim() || null,
    });
    const model = () => modelSelect.value || modelInput.value.trim();

    const loadModels = async () => {
      status.textContent = t("读取中…");
      try {
        const r = await api("/api/admin/llm/models", body());
        setKids(modelSelect, ...r.models.map((m) => h("option", { value: m, selected: m === (r.suggested || modelInput.value) }, m)));
        status.textContent = t("找到 {0} 个模型", r.models.length) + (r.suggested ? t(",推荐 {0}", r.suggested) : "");
      } catch (err) { status.textContent = ""; toast(err.message, true); }
    };
    const test = async () => {
      status.textContent = t("测试中…");
      try {
        const r = await api("/api/admin/llm/test", { ...body(), model: model() });
        status.textContent = t("测试成功,模型回复:") + r.reply;
      } catch (err) { status.textContent = ""; toast(err.message, true); }
    };
    const save = async () => {
      await act(() => api("/api/admin/llm", { ...body(), model: model(), consent: consent.checked }), t("已保存,马上生效"));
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
      }, h("div", { class: "name" }, tb(x.name)), h("div", { class: "small muted" },
        x.local ? t("本地") : (x.id === "custom" ? t("OpenAI 兼容地址") : t("云端")),
        x.key.set ? t(" · 已有密钥") : "", x.consented ? t(" · 已确认") : "")))),
      p.id === "custom" ? h("label", { class: "field" }, h("span", {}, "Base URL"), urlInput) :
        h("p", { class: "muted small" }, t("地址:") + p.base_url),
      p.local ? h("p", { class: "muted small" }, t("需要先在电脑上安装并运行 Ollama,并拉取一个模型(例如 ollama pull qwen3:4b)。"), " ",
        h("a", { href: p.key_url, target: "_blank", rel: "noopener" }, t("下载 Ollama"))) : null,
      needsKey ? h("label", { class: "field" }, h("span", {}, "API Key" + (p.auth === "optional" ? t("(可选)") : "")), keyInput,
        p.key_url ? h("div", { class: "small" }, h("a", { href: p.key_url, target: "_blank", rel: "noopener" }, t("去获取密钥"))) : null) : null,
      p.oauth ? h("div", { class: "row" },
        local ? h("button", { type: "button", onclick: login }, t("用 OpenRouter 账号登录(自动取得密钥)"))
          : h("span", { class: "muted small" }, t("用令牌访问时不能使用 OpenRouter 登录(Docker 也是这种情况),请在 openrouter.ai 创建 API Key 后粘贴到上面。"))) : null,
      h("div", { class: "row" }, h("button", { type: "button", onclick: loadModels }, t("读取模型列表")), modelSelect, modelInput),
      p.local ? null : h("label", { class: "check" }, consent, h("span", {},
        t("我了解:启用后,转写文本、摘要和画像会发送到 {0}({1}),用于整理记忆和回答问题。录音本身不会发送。", tb(p.name), p.base_url || t("你填写的地址")))),
      h("div", { class: "row" },
        h("button", { type: "button", onclick: test }, t("发送测试消息")),
        h("button", { type: "button", class: "primary", onclick: save }, t("保存并启用")),
        status),
    );
  }
  render();
  return box;
}

function advanced(title, ...children) {
  return h("details", { class: "advanced" }, h("summary", {}, title), ...children);
}

// ---------- 页面:记忆整理 ----------

async function pageLLM(main) {
  const s = await loadSettings();
  const llm = s.llm;
  const params = new URLSearchParams(location.hash.split("?")[1] || "");
  const notes = [];
  if (params.get("openrouter") === "ok") notes.push(h("div", { class: "banner info" }, t("OpenRouter 登录成功,密钥已保存。请选择模型、测试并保存。")));
  const consented = llm.presets.filter((p) => (p.consented && p.key.set) || p.local);
  const search = await api("/api/admin/search_settings").catch(() => null);
  setKids(main, 
    h("h1", {}, t("记忆整理")),
    ...notes,
    h("div", { class: "card" }, h("h2", {}, t("当前")),
      llm.enabled ? kv([
        [t("服务商"), tb((llm.presets.find((p) => p.id === llm.provider) || { name: llm.provider || t("自定义") }).name)],
        [t("模型"), llm.model],
        [t("位置"), llm.is_local ? badge(t("本地"), "local") : badge(t("云端"), "cloud")],
        [t("密钥"), llm.key.set ? llm.key.hint : t("无")],
      ]) : h("p", { class: "muted" }, t("还没有配置。没有模型时转写照常保存,但不会整理成摘要和交谈记忆。")),
      llm.enabled ? h("div", { class: "row" }, h("button", { class: "danger", onclick: async () => {
        if (!confirm(t("关闭记忆整理?转写会继续保存。"))) return;
        await act(() => api("/api/admin/llm/disable", {}), t("已关闭")); route();
      } }, t("关闭记忆整理"))) : null),
    consented.length > 1 ? h("div", { class: "card" }, h("h2", {}, t("快速切换")),
      h("p", { class: "muted small" }, t("这些服务商已经确认过隐私并保存了密钥,Agent 也可以通过 MCP 的 use_llm 在它们之间切换。")),
      h("div", { class: "row" }, consented.filter((p) => !p.local).map((p) => h("button", {
        disabled: p.id === llm.provider,
        onclick: async () => { await act(() => api("/api/admin/llm/use", { provider: p.id }), t("已切换到 ") + tb(p.name)); route(); },
      }, tb(p.name))))) : null,
    llm.enabled ? h("div", { class: "card" }, organizeBox(true)) : null,
    llm.enabled
      ? advanced(t("配置服务商"), h("div", { class: "card" }, llmForm(s, llm.provider || llm.default, () => route())))
      : h("div", { class: "card" }, h("h2", {}, t("配置服务商")), llmForm(s, llm.provider || llm.default, () => route())),
    search ? advanced(t("语义检索"), searchCard(search)) : null,
  );
}

// 语义检索(需求 23):本地多语种向量模型,和关键词检索合并
function searchCard(st) {
  const mb = (b) => Math.round(b / 1048576) + " MB";
  const toggle = h("input", { type: "checkbox", checked: st.enabled, onchange: async () => {
    try { await act(() => api("/api/admin/search_settings", { enabled: toggle.checked }), toggle.checked ? t("已开启语义检索") : t("已关闭语义检索")); } catch (err) { /* 已提示 */ }
    route();
  } });
  let state;
  if (st.state === "off") state = h("p", { class: "muted" }, t("已关闭,只用关键词检索。"));
  else if (st.state === "ready") state = h("p", {}, badge(t("就绪"), "ok"), " ", t("已建立索引 {0} / {1} 条记忆", st.indexed, st.total));
  else if (st.state === "downloading") {
    const pct = st.total_bytes ? Math.min(99, Math.floor((100 * st.done_bytes) / st.total_bytes)) : 0;
    state = h("div", { class: "row" }, h("span", {}, t("正在下载模型")), h("progress", { max: "100", value: String(pct) }),
      h("span", { class: "muted small" }, `${pct}% · ${mb(st.done_bytes)} / ${mb(st.total_bytes)}`));
    clearTimeout(searchCard.timer);
    searchCard.timer = setTimeout(async () => {
      if (!stateNode.isConnected) return;
      try { stateNode.replaceWith(searchCard(await api("/api/admin/search_settings"))); } catch (err) { /* Refresh on navigation */ }
    }, 1500);
  } else if (st.state === "error") state = h("div", { class: "banner bad" }, t("下载模型失败:{0}", st.error), " ", t("国内网络可以在「语音识别」页把下载源换成国内镜像后再试。"));
  else if (st.state === "missing") state = h("p", { class: "muted" }, t("模型还没有下载(约 {0}),下载前只用关键词检索。", mb(st.total_bytes)));
  else state = h("p", { class: "muted" }, t("当前进程不提供语义检索。"));
  const stateNode = h("div", { class: "card" }, h("h2", {}, t("语义检索")),
    h("p", { class: "muted small" }, t("按意思查找记忆:换一种说法、换一种语言也能找到。向量模型在本机运行,记忆不会发送出去。")),
    h("label", { class: "check" }, toggle, h("span", {}, t("开启语义检索"))),
    state,
    st.state === "missing" || st.state === "error" ? h("div", { class: "row" }, h("button", { onclick: async () => {
      try { await act(() => api("/api/admin/search_settings/download", {}), t("开始下载")); } catch (err) { /* 已提示 */ }
      route();
    } }, st.state === "error" ? t("重试下载") : t("下载模型"))) : null);
  return stateNode;
}

// ---------- 页面:语音识别 ----------

async function pageASR(main) {
  const s = await loadSettings();
  const asr = s.asr;
  const sizeText = (mb) => (mb >= 1000 ? (mb / 1024).toFixed(1) + " GB" : mb + " MB");
  const modelLabel = (m) => `${m.label} · ${sizeText(m.size_mb)} · ` + (m.downloaded ? t("已下载") : t("未下载")) + (m.slow_on_cpu ? " · " + t("在 CPU 上较慢") : "");
  const model = h("select", {}, asr.models.map((m) => h("option", { value: m.name, selected: m.name === asr.model }, modelLabel(m))));
  const mirror = h("select", {}, asr.mirrors.map((u) => h("option", { value: u, selected: u === asr.mirror }, u ? t("国内镜像 {0}", u.replace("https://", "")) : t("Hugging Face 官方"))));
  const slowNote = h("p", { class: "muted small" });
  const updateNote = () => {
    const m = asr.models.find((x) => x.name === model.value);
    slowNote.textContent = !m ? "" : (m.downloaded ? "" : t("这个模型还没下载,保存后会先在后台下载 {0},下载完成后才切换,期间继续用现在的模型。", sizeText(m.size_mb)) + " ")
      + (m.slow_on_cpu ? t("它在 CPU 上明显慢于 small,连续说话时转写可能跟不上录音。") : "");
  };
  model.addEventListener("change", updateNote);
  updateNote();
  const downloadRows = Object.entries(asr.downloads || {}).filter(([, d]) => d.state !== "done" || asr.pending).map(([name, d]) => {
    if (d.state === "downloading") {
      const pct = d.total_bytes ? Math.min(99, Math.floor((100 * d.done_bytes) / d.total_bytes)) : 0;
      return h("div", { class: "row" }, h("span", {}, t("正在下载 {0}", name)), h("progress", { max: "100", value: String(pct) }),
        h("span", { class: "muted small" }, `${pct}% · ${sizeText(Math.round(d.done_bytes / 1048576))} / ${sizeText(Math.round(d.total_bytes / 1048576))}`),
        asr.pending === name ? h("span", { class: "muted small" }, t("下载完成后自动切换")) : null);
    }
    if (d.state === "error") {
      return h("div", { class: "banner bad" }, t("下载 {0} 失败:{1}", name, d.error), " ",
        asr.mirror ? "" : t("国内网络可以把下载源换成国内镜像后再试。"));
    }
    return null;
  });
  if (Object.values(asr.downloads || {}).some((d) => d.state === "downloading")) {
    clearTimeout(pageASR.timer);
    pageASR.timer = setTimeout(() => { if (location.hash.startsWith("#/asr")) route(); }, 1500);
  }
  const lang = h("input", { type: "text", value: asr.language, placeholder: t("留空自动识别,如 zh、en") });
  const cloud = asr.cloud;
  const preset = h("select", {}, asr.cloud_presets.map((p) => h("option", { value: p.id, selected: p.id === (cloud.provider || "openai") }, tb(p.name))));
  const cUrl = h("input", { type: "text", value: cloud.base_url, placeholder: t("自定义时填写 https://…/v1") });
  const cModel = h("input", { type: "text", value: cloud.model || "whisper-1" });
  const cKey = h("input", { type: "password", autocomplete: "off", placeholder: cloud.key.set ? t("已保存 {0}", cloud.key.hint) : "API Key" });
  const cConsent = h("input", { type: "checkbox", checked: cloud.consent });
  setKids(main, 
    h("h1", {}, t("语音识别")),
    h("div", { class: "card" }, h("h2", {}, t("当前")),
      h("p", {}, asr.provider === "local" ? [badge(t("本地"), "local"), ` ${asr.models.find((m) => m.name === asr.model)?.label || asr.model}`] : [badge(t("云端"), "cloud"), ` ${cloud.base_url} / ${cloud.model}`])),
    h("div", { class: "card" }, h("h2", {}, t("本地模型(默认,录音不离开电脑)")),
      h("p", { class: "muted small" }, t("SenseVoiceSmall-int8 是默认模型，支持普通话、粤语、英语、日语和韩语。其他语言可选 Whisper。未下载的模型会在后台下载，完成后切换。")),
      downloadRows,
      h("label", { class: "field" }, h("span", {}, t("模型")), model),
      slowNote,
      h("label", { class: "field" }, h("span", {}, t("语言")), lang),
      h("button", { class: "primary", onclick: async () => {
        let r;
        try { r = await act(() => api("/api/admin/asr/local", { model: model.value, language: lang.value.trim() })); } catch (err) { return; }
        toast(r && r.downloading ? t("开始下载 {0},完成后自动切换", model.value) : t("已切换到本地识别"));
        route();
      } }, asr.provider === "local" ? t("保存") : t("切换到本地识别")),
      advanced(t("模型下载源"), h("label", { class: "field" }, h("span", {}, t("模型下载源")), mirror),
      h("button", { onclick: async () => {
        try { await act(() => api("/api/admin/asr/mirror", { mirror: mirror.value }), t("已保存")); } catch (err) { /* 已提示 */ }
        route();
      } }, t("保存下载源")))),
    advanced(t("云端识别(可选)"), h("div", { class: "card" },
      h("label", { class: "field" }, h("span", {}, t("服务商")), preset),
      h("label", { class: "field" }, h("span", {}, t("Base URL(自定义时)")), cUrl),
      h("label", { class: "field" }, h("span", {}, t("模型")), cModel),
      h("label", { class: "field" }, h("span", {}, "API Key"), cKey),
      h("label", { class: "check" }, cConsent, h("span", {}, t("我了解:启用后,录音会上传到这个服务商做识别。"))),
      h("div", { class: "row" },
        h("button", { class: "primary", onclick: async () => {
          await act(() => api("/api/admin/asr/cloud", { provider: preset.value, base_url: cUrl.value.trim() || null,
            model: cModel.value.trim(), api_key: cKey.value.trim() || null, consent: cConsent.checked }), t("已启用云端识别"));
          route();
        } }, t("保存并启用云端识别")),
        cloud.configured && asr.provider === "local" ? h("button", { onclick: async () => {
          await act(() => api("/api/admin/asr/use", { provider: "cloud" }), t("已切换到云端识别")); route();
        } }, t("切回已配置的云端识别")) : null))),
  );
}

// ---------- 页面:输入源 ----------

async function pageSources(main) {
  const s = await loadSettings();
  const devices = await api("/api/admin/audio/devices").then((r) => r.items).catch(() => []);
  const mic = s.sources.mic;
  const st = mic.status || {};
  const devSelect = h("select", {}, h("option", { value: "", selected: !mic.device }, t("系统默认输入设备")),
    devices.map((d) => h("option", { value: d.value || d.name, selected: (d.value || d.name) === mic.device }, d.name + (d.default ? t("(默认)") : ""))));
  const origin = location.origin;
  const wsUrl = origin.replace(/^http/, "ws") + "/ws/audio";
  const modules = s.modules.map((m) => h("div", { class: "card" + (m.state === "available" ? "" : " disabled") },
    h("h2", {}, tb(m.name)), h("p", {}, m.state === "available" ? badge(t("可用"), "ok") : badge(t("暂未开放"))), h("p", { class: "muted small" }, tb(m.detail))));
  setKids(main, 
    h("h1", {}, t("输入源")),
    h("div", { class: "grid" }, modules),
    inputsCard(),
    mergeCard(s.sources.merge),
    h("div", { class: "card" }, h("h2", {}, t("电脑麦克风(主要输入)")),
      s.in_container ? h("div", { class: "banner warn" }, t("在容器里运行时无法使用电脑麦克风,请用流式接入或音频文件。")) : null,
      kv([[t("状态"), MIC_STATES[st.state] || st.state || "—"], [t("说明"), tb(st.error) || t("无")]]),
      h("label", { class: "check" }, h("input", { type: "checkbox", checked: mic.enabled, onchange: async (e) => {
        await act(() => api("/api/admin/mic", { enabled: e.target.checked }), e.target.checked ? t("已打开麦克风") : t("已关闭麦克风")); route();
      } }), h("span", {}, t("启用电脑麦克风(写入配置,下次启动仍然有效)"))),
      h("div", { class: "row" }, devSelect, h("button", { onclick: async () => {
        await act(() => api("/api/admin/mic", { device: devSelect.value }), t("已切换输入设备")); route();
      } }, t("使用这个设备"))),
      st.state === "listening" ? h("button", { onclick: async () => { await act(() => api("/api/admin/listening", { paused: true, source: "mic" }), t("已暂停")); route(); } }, t("暂停麦克风"))
        : st.state === "paused" ? h("button", { class: "primary", onclick: async () => { await act(() => api("/api/admin/listening", { paused: false, source: "mic" }), t("已恢复")); route(); } }, t("恢复麦克风")) : null,
      h("p", { class: "muted small" }, t("暂停会关闭音频流,系统的麦克风指示灯随之熄灭;服务重启后按配置恢复。macOS 第一次使用时会请求麦克风权限。"))),
    h("div", { class: "card" }, h("h2", {}, t("流式接入(ESP32、手机)")),
      h("label", { class: "check" }, h("input", { type: "checkbox", checked: s.sources.network.enabled, onchange: async (e) => {
        await act(() => api("/api/admin/network", { enabled: e.target.checked }), t("已保存")); route();
      } }), h("span", {}, t("接受流式音频连接"))),
      h("h3", {}, t("ESP32 或其他设备")),
      h("p", { class: "muted small" }, t("WebSocket 发送 16kHz、16bit、单声道 PCM。首条消息 {\"type\":\"hello\",\"token\":\"…\"},或用 Authorization: Bearer 请求头。令牌需要 write 范围,在「Agent 与令牌」页创建。")),
      h("pre", { class: "code" }, wsUrl.replace("localhost", t("<电脑的局域网 IP>"))),
      h("p", { class: "small" }, t("在"), h("a", { href: "#/access" }, t("网络接入")), t("查看同网的 WS 地址或远程的 WSS 地址。")),
      h("h3", {}, t("手机")),
      h("p", { class: "muted small" }, t("手机浏览器只在 HTTPS 下允许录音。在 "), h("a", { href: "#/access" }, t("网络接入")), t(" 页开启 HTTPS 访问,再点「添加手机」,用手机扫二维码即可。")),
      h("h3", {}, t("小智设备")),
      h("p", { class: "muted small" }, s.sources.xiaozhi.enabled
        ? [t("小智支持局域网 OTA 和远程 HTTPS OTA。"), " ", h("a", { href: "#/devices" }, t("生成配网地址")), " ",
          t("唤起词：{0}", s.sources.xiaozhi.wake_words.join(t("、")))]
        : t("小智设备接入已关闭。"))),
  );
}

// ---------- 输入源:分别暂停(需求 26) ----------

function inputStatus(i) {
  if (i.paused) return badge(t("已暂停"), "warn");
  if (i.kind === "mic" && !i.enabled) return badge(t("已关闭"));
  if (!i.online) return badge(i.kind === "mic" ? t("未连接") : t("离线"));
  if (i.muted) return badge(t("设备端静音"), "warn");
  if (i.mode === "paused") return badge(t("待命"));
  return badge(t("正在记录"), "ok");
}
function inputName(i) { return i.name === "mic" ? t("电脑麦克风") : i.name; }
function inputsCard() {
  const box = h("div", {});
  const load = async () => {
    let items;
    try { items = (await api("/api/admin/inputs")).items; } catch (err) { setKids(box, h("p", { class: "muted" }, err.message)); return; }
    const change = async (paused, source) => {
      try { await act(() => api("/api/admin/listening", source ? { paused, source } : { paused }), paused ? t("已暂停") : t("已恢复")); } catch (err) { /* 已提示 */ }
      load(); refreshBadge();
    };
    const usable = items.filter((i) => i.kind !== "mic" || i.enabled);
    setKids(box, h("table", {}, h("tr", {}, h("th", {}, t("输入源")), h("th", {}, t("状态")), h("th", {}, "")),
      items.map((i) => h("tr", {}, h("td", {}, inputName(i)), h("td", {}, inputStatus(i)),
        h("td", {}, i.kind === "mic" && !i.enabled ? null : i.paused
          ? h("button", { class: "primary small-btn", onclick: () => change(false, i.name) }, t("恢复"))
          : h("button", { class: "small-btn", onclick: () => change(true, i.name) }, t("暂停")))))),
    h("div", { class: "row" },
      h("button", { disabled: !usable.some((i) => !i.paused), onclick: () => change(true, null) }, t("全部暂停")),
      h("button", { disabled: !usable.some((i) => i.paused), onclick: () => change(false, null) }, t("全部恢复"))));
  };
  load();
  return h("div", { class: "card" }, h("h2", {}, t("输入源")),
    h("p", { class: "muted small" }, t("每个输入源可以单独暂停,其他不受影响。暂停后服务端不再接收它的音频。手机会收到通知并关闭麦克风;小智设备收不到通知,设备端继续上传但服务端直接丢弃。服务重启后恢复。")),
    box);
}

// 多个输入源同时收音:同一段话被重复听到时合并成一份(需求 27)
function mergeCard(m) {
  const on = h("input", { type: "checkbox", checked: m.enabled });
  const level = h("input", { type: "number", min: "0.3", max: "0.95", step: "0.05", value: String(m.min_similarity), style: "width:90px" });
  const save = async () => {
    try { await act(() => api("/api/admin/merge", { enabled: on.checked, min_similarity: Number(level.value) }), t("已保存")); } catch (err) { /* 已提示 */ }
    route();
  };
  on.addEventListener("change", save);
  return h("div", { class: "card" }, h("h2", {}, t("多个输入源同时收音")),
    h("p", { class: "muted small" }, t("几个输入源可以同时记录。如果同一段话被多个来源听到(时间重叠、文字高度相似),只保留较完整的一份,并在原始转写里标出还被谁听到;重复的那份转写和录音原件会被删除。")),
    h("label", { class: "check" }, on, h("span", {}, t("合并重复的转写"))),
    h("div", { class: "row" }, h("label", { class: "row" }, t("相似度阈值"), level), h("button", { onclick: save }, t("保存")),
      h("span", { class: "muted small" }, t("越高越严格(0.3 到 0.95),默认 0.6。"))));
}

// ---------- 立即整理 ----------

// 「立即整理」按钮和待整理句数。整理可能要几十秒,期间按钮显示「整理中…」。
function organizeBox(enabled) {
  const note = h("span", { class: "muted small" });
  const btn = h("button", { type: "button", disabled: !enabled }, t("立即整理"));
  const refresh = async () => {
    try {
      const st = await api("/api/admin/organize");
      const counts = [st.pending ? t("{0} 句待整理", st.pending) : "", st.refresh_pending ? t("{0} 条记忆待重新整理", st.refresh_pending) : ""].filter(Boolean);
      note.textContent = st.busy ? t("正在整理…") : counts.join(" · ") || t("没有待整理的内容");
      btn.disabled = !st.enabled || st.busy || !counts.length;
    } catch (err) { note.textContent = ""; }
  };
  btn.addEventListener("click", async () => {
    btn.disabled = true; btn.textContent = t("整理中…"); note.textContent = "";
    try {
      const r = await api("/api/admin/organize", {});
      toast(t("已整理 {0} 条记忆", r.summaries) + (r.profile ? t(",画像已更新") : ""));
      route();
    } catch (err) {
      toast(err.message, true);
    } finally {
      btn.textContent = t("立即整理");
      refresh();
    }
  });
  if (!enabled) note.textContent = t("先配置记忆整理模型");
  else refresh();
  return h("div", { class: "row" }, btn, note);
}

// ---------- 重启 ----------

function restartButton() {
  return h("button", { class: "primary", onclick: restartServer }, t("重启服务"));
}

async function restartServer() {
  if (!confirm(t("重启服务?正在录的一段音频会先转写保存,大约需要几秒。"))) return;
  const before = state.status && state.status.serve.started;
  try { await api("/api/admin/restart", {}); } catch (err) { toast(err.message, true); return; }
  toast(t("正在重启…"));
  for (let i = 0; i < 60; i++) {
    await new Promise((r) => setTimeout(r, 1000));
    try {
      const st = await api("/api/status");
      if (st.serve.running && st.serve.started !== before) { toast(t("服务已重启")); route(); return; }
    } catch (err) { /* 重启期间连不上是正常的 */ }
  }
  toast(t("等了 60 秒服务还没有恢复。如果改了端口,请用新端口打开管理后台;否则请查看终端里的错误。"), true);
}

// ---------- 页面:网络接入 ----------

async function pageAccess(main) {
  const a = await api("/api/admin/access");
  const ts = a.tailscale || {};
  const notes = [];
  if (a.restart_needed.length) {
    notes.push(h("div", { class: "banner warn" }, t("以下修改需要重启服务才会生效:") + a.restart_needed.map(tb).join(t("、")) + " ", restartButton()));
  }

  const lanCard = h("section", { class: "card access-method" },
    h("div", { class: "access-heading" }, h("h2", {}, t("局域网接入")), badge(a.lan_enabled ? t("已开启") : t("未开启"), a.lan_enabled ? "ok" : "")),
    a.host_locked ? h("div", { class: "banner info" }, a.in_container
      ? t("容器里监听地址固定为 0.0.0.0,局域网设备可以直接访问宿主机的端口。")
      : t("监听地址被环境变量 LOCKET_SERVER_HOST 固定,这里不能修改。")) : null,
    h("label", { class: "check" }, h("input", { type: "checkbox", checked: a.lan_enabled, disabled: a.host_locked, onchange: async (e) => {
      try { await act(() => api("/api/admin/access/lan", { enabled: e.target.checked })); } catch (err) { /* 已提示 */ }
      route();
    } }), h("span", {}, t("允许局域网设备接入。更改后需重启 Locket。"))),
    a.lan_enabled && a.lan_urls.length ? h("table", {},
      h("tr", {}, h("th", {}, t("本机地址")), h("th", {}, t("ESP32 音频地址")), h("th", {}, t("小智配网地址"))),
      a.lan_urls.map((u) => h("tr", {}, h("td", {}, u.ip), h("td", {}, h("code", {}, u.ws)), h("td", {}, h("code", {}, u.ota)))))
      : a.lan_enabled ? h("p", { class: "muted small" }, t("没有检测到局域网地址。")) : null,
    (a.xiaozhi_setup_bases || []).some((url) => url.startsWith("http://"))
      ? h("a", { href: "#/devices" }, t("生成小智局域网配网地址")) : null);

  const funnelOk = h("input", { type: "checkbox" });
  const tsBody = [];
  if (a.in_container) {
    tsBody.push(h("p", { class: "muted" }, t("容器里不能控制 Tailscale。请在宿主机上运行 tailscale serve,或用下面的「其他隧道」。")));
  } else if (!ts.installed) {
    tsBody.push(h("p", { class: "muted" }, t("没有检测到 Tailscale。"), h("a", { href: "https://tailscale.com/download", target: "_blank", rel: "noopener" }, t("下载 Tailscale")), t(",登录后刷新这个页面。")));
  } else if (!ts.running) {
    tsBody.push(h("p", { class: "muted" }, tb(ts.error) || t("Tailscale 没有运行或没有登录。请先打开 Tailscale。")));
  } else {
    const modeText = { off: t("未开启"), serve: t("已开启(只有你的 tailnet 设备能访问)"), funnel: t("已开启 Funnel(公网可以访问)") }[ts.mode];
    const funnelFree = [8443, 10000, 443].some((port) => ts.free_ports.includes(port) || port === ts.port);
    tsBody.push(kv([[t("设备"), ts.dns_name], [t("状态"), ts.mode === "off" ? badge(modeText) : badge(modeText, ts.mode === "funnel" ? "warn" : "ok")],
      [t("地址"), ts.url ? h("a", { href: ts.url, target: "_blank", rel: "noopener" }, ts.url) : "—"]]));
    const set = async (mode, confirmFunnel) => {
      try { await act(() => api("/api/admin/access/tailscale", { mode, confirm: Boolean(confirmFunnel) }), mode === "off" ? t("已关闭") : t("已开启")); } catch (err) { /* 已提示 */ }
      route();
    };
    tsBody.push(
      h("p", { class: "muted small" }, ts.port ? t("Locket 使用 Tailscale 的 HTTPS 端口 {0}。", ts.port) : t("Locket 会选一个没有被占用的 HTTPS 端口(优先 8443),不会改动你已有的 Tailscale Serve 和 Funnel 配置。")),
      h("div", { class: "row" },
        h("button", { disabled: ts.mode === "serve", onclick: () => set("serve") }, t("开启 Serve（仅 Tailnet）")),
        ts.mode !== "off" ? h("button", { class: "danger", onclick: () => set("off") }, t("关闭")) : null),
      h("p", { class: "muted small" }, t("Serve 仅供能访问你的 Tailnet 的网络使用。普通外部 Wi-Fi 上的小智可用 Funnel 或其他公网隧道。")),
      h("h3", {}, t("公网访问(Funnel)")),
      ts.funnel_allowed ? [
        h("label", { class: "check" }, funnelOk, h("span", {}, t("我了解，Funnel 会公开此地址。设备上传音频仍需有效令牌。"))),
        funnelFree ? null : h("p", { class: "muted small" }, t("Funnel 只能用 8443、10000、443 端口,它们都已经被别的服务使用。")),
        h("button", { disabled: ts.mode === "funnel" || !funnelFree, onclick: () => {
          if (!funnelOk.checked) { toast(t("请先勾选确认"), true); return; }
          set("funnel", true);
        } }, t("开启 Funnel")),
      ] : h("p", { class: "muted small" }, t("这台设备没有 Funnel 权限。需要时在 Tailscale 管理后台的访问策略里允许 funnel。")));
  }

  const pub = h("input", { type: "text", value: a.public_url, placeholder: "https://locket.example.com" });
  const publicBases = new Set((a.xiaozhi_setup_bases || []).filter((url) => url.startsWith("https://")));
  const remoteBases = [...new Set([ts.url, a.public_url].filter((url) => url && url.startsWith("https://")))];
  const httpsCard = h("section", { class: "card access-method" },
    h("div", { class: "access-heading" }, h("h2", {}, t("HTTPS 远程接入")),
      badge(remoteBases.length ? t("已配置") : t("未配置"), remoteBases.length ? "ok" : "")),
    remoteBases.length ? remoteBases.map((url) => {
      const base = url.replace(/\/$/, "");
      const hostType = url === ts.url && ts.mode === "serve" ? t("仅 Tailnet") : t("公网");
      return h("div", { class: "access-endpoint" }, h("h3", {}, hostType),
        kv([[t("ESP32 音频地址"), h("code", {}, base.replace(/^https:/, "wss:") + "/ws/audio")],
          [t("小智配网地址"), h("code", {}, base + "/xiaozhi/ota/")]]),
        publicBases.has(url) ? h("a", { href: "#/devices" }, t("生成小智 HTTPS 配网地址")) : null);
    }) : null,
    advanced(t("配置 Tailscale Serve / Funnel"), ...tsBody),
    advanced(t("其他隧道(Cloudflare Tunnel 等)"),
      h("p", { class: "muted small" }, t("将隧道转发到 {0}，然后填写它的公网地址。", "http://127.0.0.1:" + a.port)),
      h("div", { class: "row" }, pub, h("button", { onclick: async () => {
        try { await act(() => api("/api/admin/access/public_url", { url: pub.value.trim() }), t("已保存")); } catch (err) { /* 已提示 */ }
        route();
      } }, t("保存")))));

  const phoneName = h("input", { type: "text", placeholder: t("名称,如 iphone"), maxlength: "30" });
  const phoneOut = h("div", {});
  const phoneCard = h("div", { class: "card" }, h("h2", {}, t("添加手机")),
    a.https_url ? [
      h("p", { class: "muted small" }, t("生成一个只能上传音频的令牌和录音链接。用手机扫描二维码,在浏览器里打开即可录音。")),
      h("div", { class: "row" }, phoneName, h("button", { class: "primary", onclick: async () => {
        let r;
        try { r = await act(() => api("/api/admin/phone", { name: phoneName.value.trim() || "phone" })); } catch (err) { return; }
        setKids(phoneOut,
          h("img", { src: r.qr, alt: t("手机录音二维码"), width: "220", height: "220" }),
          h("p", { class: "small" }, t("或在手机上打开:")), h("pre", { class: "code" }, r.url),
          h("p", { class: "muted small" }, t("链接里含有令牌 {0},只显示这一次,不要发给别人。不用时在「Agent 与令牌」页吊销。", r.name)));
      } }, t("生成二维码"))),
      phoneOut,
    ] : h("p", { class: "muted" }, t("手机浏览器录音需要 HTTPS。")));

  setKids(main, h("h1", {}, t("网络接入")),
    h("p", { class: "muted" }, t("局域网和 HTTPS 都支持 ESP32 设备、手机等终端。")), ...notes,
    h("div", { class: "access-methods" }, lanCard, httpsCard), phoneCard);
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
  const search = h("input", { type: "text", value: q, placeholder: t("关键词") });
  const go = (p) => { location.hash = "#/memories?" + new URLSearchParams(p).toString(); };
  const chip = (name, kind, on) => h("button", { class: "chip" + (on ? " on" : ""), onclick: () => go(on ? {} : { [kind]: name }) }, name);
  const results = h("div", { class: "card" }, h("p", { class: "muted" }, t("加载中…")));

  setKids(main, 
    h("h1", {}, t("记忆")),
    h("div", { class: "card" },
      h("div", { class: "row" }, dateInput, search,
        h("button", { onclick: () => go(search.value.trim() ? { q: search.value.trim() } : { date }) }, t("检索"))),
      organizeBox(true),
      tags.topics.length ? h("div", {}, h("span", { class: "muted small" }, t("主题")), h("div", { class: "chips" }, tags.topics.map((tag) => chip(tag.name, "topic", tag.name === topic)))) : null,
      tags.people.length ? h("div", {}, h("span", { class: "muted small" }, t("人物")), h("div", { class: "chips" }, tags.people.map((tag) => chip(tag.name, "person", tag.name === person)))) : null),
    results,
  );

  if (q || topic || person) {
    const r = await api("/api/admin/search?" + new URLSearchParams({ q, topic, person, limit: "50" }));
    setKids(results, h("h2", {}, q ? t("「{0}」的结果", q) : t("{0} 的记忆", topic || person)),
      r.items.length ? r.items.map(memoryItem) : h("p", { class: "muted" }, t("没有找到。")));
    return;
  }
  const [day, profile] = await Promise.all([api("/api/day?" + new URLSearchParams({ date })),
    api("/api/admin/search?" + new URLSearchParams({ kind: "profile", limit: "1" }))]);
  const sections = [];
  const u = day.utterances || {};
  sections.push(h("p", { class: "muted small" }, t("{0}:交谈 {1},摘要 {2},活动 {3},观察 {4}", day.date, day.conversations.length, day.summaries.length, day.activities.length, day.observations.length) +
    (u.me || u.other ? t(";我说了 {0} 句,他人 {1} 句", u.me || 0, u.other || 0) : "")));
  for (const [title, items] of [[t("交谈"), day.conversations], [t("摘要"), day.summaries], [t("在 AI 客户端里做的事"), day.activities], [t("Agent 观察"), day.observations]]) {
    if (items.length) sections.push(h("h2", {}, title), ...items.map(memoryItem));
  }
  const rawBox = h("div", {});
  sections.push(h("div", { class: "row" }, h("button", { onclick: () => loadRaw(rawBox, date) }, t("查看当天的原始转写"))), rawBox);
  if (!day.conversations.length && !day.summaries.length && !day.observations.length && !day.activities.length) {
    sections.unshift(h("p", { class: "muted" }, t("这一天还没有整理好的记忆。转写会在对话结束几分钟后整理。")));
  }
  if (profile.items.length) sections.push(h("h2", {}, t("长期画像")), memoryItem(profile.items[0]));
  setKids(results, ...sections);
}

function editorName(name) { return name === "owner" ? t("你") : name; }

function memoryItem(m) {
  const d = m.details || {};
  const list = (title, arr) => arr && arr.length ? h("div", {}, h("span", { class: "muted small" }, title), h("ul", {}, arr.map((x) => h("li", {}, x)))) : null;
  const extra = h("div", {});
  const editable = m.kind !== "segment";
  const el = h("div", { class: "item" },
    h("div", { class: "meta" }, fmtTime(m.time), m.ended ? "– " + fmtClock(m.ended) : "", badge(kindName(m.kind)), m.source,
      m.heard_by && m.heard_by.length ? badge(t("还被 {0} 听到", m.heard_by.join(t("、"))), "") : null,
      speakerName(m) ? badge(speakerName(m)) : null,
      m.speaker_confirmed ? badge(t("已确认")) : null,
      m.needs_refresh ? badge(t("待重新整理"), "warn") : null,
      m.edited_by ? badge(t("已由 {0} 修改", editorName(m.edited_by)), "warn") : null),
    m.title ? h("div", { class: "title" }, m.title) : null,
    // 存储的 text 末尾附带决定和待办(给 Agent 读);body 是不含它们的正文
    h("div", { class: "body" }, m.body || m.text),
    list(t("决定"), d.decisions), list(t("我的待办"), d.my_todos), list(t("对方答应"), d.their_commitments),
    d.where ? h("div", {}, h("span", { class: "muted small" }, t("在哪里接着做")), h("div", { class: "code-inline" }, d.where)) : null,
    list(t("下一步"), d.next),
    m.tags ? h("div", { class: "chips" }, [...(m.tags.topic || []), ...(m.tags.person || [])].map((t) => h("span", { class: "chip" }, t))) : null,
    h("div", { class: "row" },
      m.kind === "conversation" || m.kind === "summary" ? h("button", { onclick: () => loadTranscript(extra, m.id) }, t("原文")) : null,
      m.kind === "segment" ? h("button", { onclick: () => act(() => api("/api/admin/keep", { ids: [m.id], keep: true }), t("已保存录音,不会被自动删除")) }, t("保存录音")) : null,
      editable ? h("button", { class: "small-btn", onclick: () => {
        const form = memoryCorrection(m, (updated) => el.replaceWith(memoryItem(updated)), () => setKids(extra));
        setKids(extra, form);
        form.querySelector("textarea").focus();
      } }, t("纠正")) : null,
      editable ? h("button", { onclick: () => setKids(extra, memoryEditor(m, (updated) => el.replaceWith(memoryItem(updated)))) }, t("修改")) : null,
      m.edited_by ? h("button", { onclick: () => loadHistory(extra, m, (updated) => el.replaceWith(memoryItem(updated))) }, t("修改历史")) : null,
      h("button", { class: "danger", onclick: async () => {
        if (!confirm(t("删除这条记忆?不可恢复。"))) return;
        await act(() => api("/api/admin/forget", { ids: [m.id] }), t("已删除"));
        el.remove();
      } }, t("删除"))),
    extra);
  return el;
}

function memoryCorrection(m, done, close) {
  const note = h("textarea", { rows: "3", maxlength: "1000", required: true, placeholder: t("说说哪里需要改") });
  const submit = h("button", { type: "submit", class: "primary" }, t("提交纠正"));
  const cancel = h("button", { type: "button", onclick: close }, t("取消"));
  return h("form", { class: "card editor", onsubmit: async (event) => {
    event.preventDefault();
    const text = note.value.trim();
    if (!text) { note.focus(); return; }
    submit.disabled = cancel.disabled = note.disabled = true;
    submit.textContent = t("正在纠正…");
    try {
      const updated = await act(() => api("/api/admin/memories/correct", { id: m.id, note: text }), t("已纠正"));
      done(updated);
    } catch (err) {
      note.disabled = cancel.disabled = submit.disabled = false;
      submit.textContent = t("提交纠正");
    }
  } }, h("label", { class: "field" }, h("span", {}, t("说说哪里需要改")), note),
    h("div", { class: "row" }, submit, cancel));
}

function detailKeys() { return [["decisions", t("决定")], ["my_todos", t("我的待办")], ["their_commitments", t("对方答应")]]; }

function memoryEditor(m, done) {
  const d = m.details || {};
  const lines = (arr) => (arr || []).join("\n");
  const split = (s, re) => s.split(re).map((x) => x.trim()).filter(Boolean);
  const title = h("input", { type: "text", value: m.title || "", placeholder: t("标题") });
  const body = h("textarea", { rows: "4" });
  body.value = m.body || m.text;
  const hasDetails = m.kind === "conversation" || m.kind === "summary";
  const details = hasDetails ? detailKeys().map(([key, label]) => {
    const box = h("textarea", { rows: "2", placeholder: t("每行一项") });
    box.value = lines(d[key]);
    return [key, label, box];
  }) : [];
  const isActivity = m.kind === "activity";
  const where = isActivity ? h("input", { type: "text", value: d.where || "", placeholder: t("项目路径、仓库或链接") }) : null;
  const next = isActivity ? h("textarea", { rows: "2", placeholder: t("每行一项") }) : null;
  if (next) next.value = lines(d.next);
  const tags = m.tags || {};
  const topics = h("input", { type: "text", value: (tags.topic || []).join(", "), placeholder: t("用逗号分开") });
  const people = h("input", { type: "text", value: (tags.person || []).join(", "), placeholder: t("用逗号分开") });
  const reason = h("input", { type: "text", placeholder: t("为什么改(可不填)") });
  const field = (label, input) => h("label", { class: "field" }, h("span", { class: "muted small" }, label), input);
  return h("div", { class: "card editor" },
    field(t("标题"), title), field(t("正文"), body),
    ...details.map(([, label, box]) => field(label, box)),
    isActivity ? field(t("在哪里接着做"), where) : null, isActivity ? field(t("下一步"), next) : null,
    field(t("主题"), topics), field(t("人物"), people), field(t("理由"), reason),
    h("div", { class: "row" },
      h("button", { class: "primary", onclick: async () => {
        const payload = { id: m.id, title: title.value, text: body.value, topics: split(topics.value, /[,,、]/), people: split(people.value, /[,,、]/), reason: reason.value };
        for (const [key, , box] of details) payload[key] = split(box.value, /\n/);
        if (isActivity) { payload.where = where.value; payload.next_steps = split(next.value, /\n/); }
        let r;
        try { r = await act(() => api("/api/admin/memories/update", payload), t("已保存,可以在修改历史里恢复")); } catch (err) { return; }
        if (r) done(r);
      } }, t("保存")),
      h("button", { onclick: () => done(m) }, t("取消"))));
}

async function loadHistory(box, m, done) {
  let r;
  try { r = await api("/api/admin/memories/history?" + new URLSearchParams({ id: m.id })); } catch (err) { toast(err.message, true); return; }
  setKids(box, h("div", { class: "card" }, h("h2", {}, t("修改历史")),
    r.history.length ? r.history.map((e) => h("div", { class: "item" },
      h("div", { class: "meta" }, fmtTime(e.at), editorName(e.editor), e.reason ? "· " + e.reason : ""),
      h("div", { class: "muted small" }, t("修改前:")),
      e.before.title ? h("div", { class: "title" }, e.before.title) : null,
      h("div", { class: "body" }, e.before.text),
      h("div", { class: "row" }, h("button", { onclick: async () => {
        if (!confirm(t("恢复到这次修改之前的内容?当前内容会进入修改历史。"))) return;
        let out;
        try { out = await act(() => api("/api/admin/memories/revert", { id: m.id, edit_id: e.id }), t("已恢复")); } catch (err) { return; }
        if (out) done(out);
      } }, t("恢复到修改前"))))) : h("p", { class: "muted" }, t("没有修改记录。"))));
}

function kindName(k) {
  return { conversation: t("交谈"), summary: t("摘要"), observation: t("观察"), profile: t("画像"), segment: t("转写"), activity: t("活动") }[k] || k;
}

function speakerName(item) {
  const label = item.speaker_label || "";
  if (label.startsWith("speaker:")) return t("说话人 {0}", label.slice(8));
  if (label.startsWith("person:")) return label.slice(7);
  return item.speaker === "me" ? t("我") : item.speaker === "other" ? t("他人") : "";
}

function speakerEditor(items, renderLine, reload) {
  const selected = new Set();
  const person = h("input", { type: "text", maxlength: "40", placeholder: t("姓名或「我」") });
  const enroll = h("input", { type: "checkbox" });
  const submit = h("button", { class: "primary", type: "submit", disabled: true }, t("标记选中片段"));
  const checkboxes = items.map((item) => {
    const check = h("input", {
      type: "checkbox", "aria-label": t("选择片段 {0}", fmtClock(item.time)),
      onchange: () => {
        if (check.checked) selected.add(item.id);
        else selected.delete(item.id);
        submit.disabled = !selected.size;
      },
    });
    return check;
  });
  const all = h("button", { type: "button", onclick: () => {
    const checked = selected.size !== items.length;
    items.forEach((item, index) => {
      checkboxes[index].checked = checked;
      if (checked) selected.add(item.id);
      else selected.delete(item.id);
    });
    submit.disabled = !selected.size;
  } }, t("全选／取消全选"));
  const form = h("form", { class: "card", onsubmit: async (event) => {
    event.preventDefault();
    if (!person.value.trim() || !selected.size) {
      toast(t("请输入说话人姓名并选择转写片段"), true); return;
    }
    const ids = [...selected];
    const saveSample = enroll.checked;
    submit.disabled = true;
    all.disabled = true;
    checkboxes.forEach((check) => { check.disabled = true; });
    try {
      const result = await api("/api/admin/segments/speaker", { ids, person: person.value.trim() });
      toast(t("已保存说话人标记"));
      if (saveSample && confirm(t("录入他人的声纹前必须获得对方的明确同意。请确认已获得同意，且所选片段中只有此人发言。声纹将保存在 Locket 主机，用于匹配同一设备的录音。是否录入？"))) {
        try {
          await api("/api/admin/voice/enroll_segments", { ids, person: result.person, consent: true });
          toast(t("已添加一份样本,只保存在本机。"));
        } catch (err) {
          toast(err.message, true);
        }
      }
      await reload();
    } catch (err) {
      toast(err.message, true);
    } finally {
      submit.disabled = !selected.size;
      all.disabled = false;
      checkboxes.forEach((check) => { check.disabled = false; });
    }
  } },
    h("div", { class: "row" }, all, h("label", { class: "row" }, t("姓名"), person), submit),
    h("label", { class: "check" }, enroll, t("同时录入该录音设备的声纹")),
    h("p", { class: "muted small" }, t("录入声纹需要选中同一设备仍保留录音的片段，并包含至少 10 秒清晰的单人语音。")));
  return [form, ...items.map((item, index) => h("div", { class: "selectable-transcript" }, checkboxes[index], renderLine(item)))];
}

function transcriptLine(item) {
  return h("div", { class: "line" }, h("span", { class: "who" + (item.speaker === "me" ? " me" : "") },
    speakerName(item) || fmtClock(item.time), item.speaker_confirmed ? badge(t("已确认")) : null),
    h("span", {}, item.text, h("span", { class: "muted small" }, " · ", fmtClock(item.time), " · ", item.source)));
}

async function loadTranscript(box, id) {
  try {
    const r = await api("/api/admin/conversation?" + new URLSearchParams({ id }));
    setKids(box, h("div", { class: "card" },
      r.memory.needs_refresh ? h("p", { class: "muted small" }, t("说话人已更正，摘要将在下一轮整理时更新。")) : null,
      ...(r.transcript.length ? speakerEditor(r.transcript, transcriptLine, () => loadTranscript(box, id))
        : [h("p", { class: "muted" }, t("原始转写已被删除。"))])));
  } catch (err) { toast(err.message, true); }
}

async function loadRaw(box, date, offset = 0) {
  const since = new Date(date + "T00:00:00");
  const until = new Date(since);
  until.setDate(until.getDate() + 1);
  try {
    const r = await api("/api/admin/segments?" + new URLSearchParams({ since: since.toISOString(), until: until.toISOString(), offset }));
    const segs = r.items;
    setKids(box, h("div", { class: "card" }, h("h2", {}, t("原始转写({0} 句)", segs.length)),
      ...(segs.length ? speakerEditor(segs, memoryItem, () => loadRaw(box, date, offset)) : [h("p", { class: "muted" }, t("没有转写。"))]),
      h("div", { class: "row" },
        offset ? h("button", { onclick: () => loadRaw(box, date, Math.max(0, offset - 200)) }, t("上一页")) : null,
        r.has_more ? h("button", { onclick: () => loadRaw(box, date, offset + 200) }, t("下一页")) : null,
        segs.length ? h("button", { class: "danger", onclick: () => forgetRange(since, until) }, t("删除这一天的全部记录")) : null)));
  } catch (err) { toast(err.message, true); }
}

async function forgetRange(since, until) {
  const body = { since: since.toISOString(), until: until.toISOString() };
  try {
    const pv = await api("/api/admin/forget_range/preview", body);
    const c = pv.counts;
    if (!confirm(t("将删除 {0} 条转写、{1} 条记忆、{2} 段录音,不可恢复。确定?", c.segments, c.memories, c.audio))) return;
    await act(() => api("/api/admin/forget_range", body), t("已删除"));
    route();
  } catch (err) { toast(err.message, true); }
}

// ---------- 接入 Agent(需求 17.4、25) ----------
const CLIENT_IDS = ["kiro", "claude-code", "cursor", "vscode", "codex", "other"];
const DEFAULT_NAMES = { kiro: "kiro", "claude-code": "claude-code", cursor: "cursor", vscode: "vscode", codex: "codex", other: "agent" };
const SCOPE_IDS = ["read", "write", "delete", "admin"];
const VIA_IDS = ["local", "lan", "tailscale", "public"];
function clientLabel(id) {
  return { kiro: "Kiro", "claude-code": "Claude Code", cursor: "Cursor", vscode: "VS Code", codex: "Codex", other: t("其他客户端"), xiaozhi: t("小智设备") }[id] || id || "-";
}
function scopeLabel(id) {
  return { read: t("读取记忆"), write: t("写入(观察、活动、修改记忆、上传音频)"), delete: t("删除记忆"), admin: t("管理 Locket") }[id] || id;
}
function viaLabel(id) {
  return { local: t("本机"), lan: t("局域网"), tailscale: t("Tailscale 私网"), public: t("公网") }[id] || id || "-";
}
function copyBox(text) {
  const btn = h("button", { onclick: async () => {
    try { await navigator.clipboard.writeText(text); toast(t("已复制")); } catch (err) { toast(t("复制失败,请手动选中复制"), true); }
  } }, t("复制"));
  return h("div", {}, h("pre", { class: "code" }, text), btn);
}
function installLink(href, label) {
  return h("p", {}, h("a", { class: "btn primary", href, target: href.startsWith("https:") ? "_blank" : null, rel: "noopener" }, label));
}
function setupBlocks(id, c, token) {
  const name = clientLabel(id);
  if (id === "kiro") return [
    installLink(c.link, t("添加到 Kiro")),
    h("p", { class: "muted small" }, t("链接经过 kiro.dev 网页打开 Kiro,令牌会出现在它的网址里。介意的话,把下面的配置粘贴到 {0}(已有内容时只加 locket 这一项),保存后 Kiro 自动连接。", c.path)),
    copyBox(c.json)];
  if (id === "cursor" || id === "vscode") return [
    installLink(c.link, t("添加到 {0}", name)),
    h("p", { class: "muted small" }, t("点击后 {0} 会打开并请你确认添加。", name))];
  if (id === "codex" && c.env_posix) return [
    h("p", { class: "small" }, t("先把令牌设为环境变量。macOS、Linux:")), copyBox(c.env_posix),
    h("p", { class: "small" }, t("Windows(设置后重新打开终端):")), copyBox(c.env_windows),
    h("p", { class: "small" }, t("再运行这条命令,然后重新打开 Codex:")), copyBox(c.command)];
  if (id === "claude-code" || id === "codex") return [
    h("p", { class: "small" }, t("在终端运行这条命令,然后重新打开 {0}:", name)), copyBox(c.command)];
  return [
    h("p", { class: "small" }, t("HTTP 方式(服务运行时可用,管理工具立即生效):")), copyBox(c.json),
    c.stdio ? h("p", { class: "small" }, t("stdio 方式(客户端自己启动 Locket 的 MCP 进程):")) : null, c.stdio ? copyBox(c.stdio) : null,
    h("p", { class: "muted small" }, t("令牌:")), copyBox(token)];
}
function connectResult(r) {
  const lang = LANG === "en" ? "en" : "zh";
  return [
    h("div", { class: "banner info" }, t("接入 {0} 已创建,令牌只显示这一次。不用时在下面的列表里吊销。", r.name)),
    kv([[t("客户端"), clientLabel(r.client)], [t("接入方式"), viaLabel(r.via)], [t("地址"), r.url], [t("权限"), r.scopes.map(scopeLabel).join(t("、"))]]),
    ...r.notes.map((n) => h("div", { class: "banner warn" }, tb(n))),
    ...setupBlocks(r.client, r.setup, r.token),
    h("h3", {}, t("推荐提示词")),
    h("p", { class: "muted small" }, t("粘贴到这个 Agent 的规则、指令或系统提示词里,它就知道什么时候读、写记忆。")),
    copyBox(r.prompt[lang]),
  ];
}
function viaChoices(opts, picked, onPick) {
  return h("div", {}, opts.map((o) => h("label", { class: "check" + (o.available ? "" : " muted") },
    h("input", { type: "radio", name: "via", value: o.via, checked: o.via === picked, disabled: !o.available, onchange: () => onPick(o.via) }),
    h("span", {}, viaLabel(o.via), " ", o.available ? h("span", { class: "muted small" }, o.url) :
      h("span", { class: "muted small" }, tb(o.reason), " ", o.page ? h("a", { href: "#/" + o.page }, t("去设置")) : null)))));
}
// ---------- 页面:Agent 与令牌 ----------
async function pageAgents(main) {
  const [tokens, log] = await Promise.all([api("/api/admin/tokens"), api("/api/admin/log")]);
  const name = h("input", { type: "text", placeholder: t("名称,如 claude、cursor、phone") });
  const scopes = SCOPE_IDS.map((sc) => h("input", { type: "checkbox", value: sc, checked: sc === "read" || sc === "write" }));
  const created = h("div", {});
  const viaBox = h("div", {});
  const confirmBox = h("input", { type: "checkbox" });
  const confirmRow = h("label", { class: "check", hidden: true }, confirmBox,
    h("span", {}, t("我了解:公网接入带管理权限,任何拿到令牌的人都能改我的 Locket 设置。")));
  let via = "local";
  const refreshConfirm = () => { confirmRow.hidden = !(via === "public" && scopes[3].checked); };
  scopes[3].addEventListener("change", refreshConfirm);
  const loadVia = async () => {
    const r = await api("/api/admin/connections/options?" + new URLSearchParams({ client: client.value }));
    if (!r.options.some((o) => o.via === via && o.available)) via = "local";
    setKids(viaBox, viaChoices(r.options, via, (v) => { via = v; refreshConfirm(); }));
    refreshConfirm();
  };
  const client = h("select", { onchange: () => {
    if (!name.value.trim() || Object.values(DEFAULT_NAMES).includes(name.value.trim())) name.value = DEFAULT_NAMES[client.value];
    loadVia();
  } }, CLIENT_IDS.map((id) => h("option", { value: id }, clientLabel(id))));
  name.value = DEFAULT_NAMES[client.value];
  setKids(main,
    h("h1", {}, t("Agent 与令牌")),
    h("div", { class: "card" }, h("h2", {}, t("接入 Agent")),
      h("p", { class: "muted small" }, t("选客户端、权限和接入方式,创建后点一下或复制一条命令就能接入,并附推荐提示词。每个 Agent 或设备用一份接入,可以建多份。填写密钥始终只能在这里由你完成。")),
      h("div", { class: "row" }, h("label", { class: "row" }, t("客户端"), client), name),
      h("h3", {}, t("权限")),
      h("div", {}, scopes.map((c) => h("label", { class: "check" }, c, h("span", {}, scopeLabel(c.value))))),
      h("h3", {}, t("接入方式")),
      viaBox, confirmRow,
      h("button", { class: "primary", onclick: async () => {
        let r;
        try {
          r = await act(() => api("/api/admin/connections", { client: client.value, name: name.value.trim(), via,
            scopes: scopes.filter((c) => c.checked).map((c) => c.value), confirm: confirmBox.checked }));
        } catch (err) { return; }
        if (!r) return;
        setKids(created, ...connectResult(r));
        pageAgentsList(listBox, created);
      } }, t("创建并接入")), created),
    h("div", { class: "card" }, h("h2", {}, t("已有接入")), (listBox = h("div", {}))),
    advanced(t("最近的管理操作"), h("div", { class: "card" },
      log.items.length ? h("table", {}, h("tr", {}, h("th", {}, t("时间")), h("th", {}, t("操作者")), h("th", {}, t("操作")), h("th", {}, t("内容"))),
        log.items.map((e) => h("tr", {}, h("td", {}, fmtTime(e.at)), h("td", {}, e.actor), h("td", {}, e.action), h("td", { class: "small" }, e.detail))))
        : h("p", { class: "muted" }, t("还没有记录。")))),
  );
  var listBox;
  renderTokens(listBox, tokens.items, created);
  loadVia();
}
async function pageAgentsList(box, created) { renderTokens(box, (await api("/api/admin/tokens")).items, created); }
function tokenEditor(tok, box, created) {
  const checks = SCOPE_IDS.map((sc) => h("input", { type: "checkbox", value: sc, checked: tok.scopes.includes(sc) }));
  return h("div", { class: "card editor" },
    h("div", {}, checks.map((c) => h("label", { class: "check" }, c, h("span", {}, scopeLabel(c.value))))),
    h("div", { class: "row" },
      h("button", { class: "primary", onclick: async () => {
        try { await act(() => api("/api/admin/connections/update", { name: tok.name, scopes: checks.filter((c) => c.checked).map((c) => c.value) }), t("权限已修改,立即生效")); } catch (err) { return; }
        pageAgentsList(box, created);
      } }, t("保存")),
      h("button", { onclick: () => pageAgentsList(box, created) }, t("取消"))));
}
function renderTokens(box, items, created) {
  const live = items.filter((tok) => !tok.revoked);
  const gone = items.length - live.length;
  const actions = (tok, row) => {
    if (tok.scopes.includes("owner")) return h("span", { class: "muted small" }, t("本人令牌,用命令行管理"));
    return h("div", { class: "row" },
      h("button", { onclick: () => { const slot = h("tr", {}, h("td", { colspan: "6" }, tokenEditor(tok, box, created))); row.after(slot); } }, t("修改权限")),
      tok.device ? null : h("button", { onclick: async () => {
        if (!confirm(t("重新获取 {0} 的接入信息?会生成新令牌,旧令牌立即失效,要在客户端里换成新的。", tok.name))) return;
        let r;
        try { r = await act(() => api("/api/admin/connections/rotate", { name: tok.name })); } catch (err) { return; }
        if (r && created) { setKids(created, ...connectResult(r)); created.scrollIntoView({ behavior: "smooth" }); }
      } }, t("重新获取")),
      h("button", { class: "danger", onclick: async () => {
        if (!confirm(t("吊销 {0}?使用它的 Agent 或设备会立刻失去访问权限。", tok.name))) return;
        await act(() => api("/api/admin/connections/revoke", { name: tok.name }), t("已吊销")); pageAgentsList(box, created);
      } }, t("吊销")));
  };
  setKids(box, live.length ? h("table", {},
    h("tr", {}, h("th", {}, t("名称")), h("th", {}, t("客户端")), h("th", {}, t("接入方式")), h("th", {}, t("权限")), h("th", {}, t("创建")), h("th", {}, "")),
    live.map((tok) => {
      const row = h("tr", {}, h("td", {}, tok.name), h("td", {}, tok.device ? t("小智设备") : clientLabel(tok.client)), h("td", {}, viaLabel(tok.via)),
        h("td", { class: "small" }, tok.scopes.map(scopeLabel).join(t("、"))),
        h("td", { class: "small" }, fmtTime(tok.created_at), tok.created_by && tok.created_by !== "owner" ? h("div", { class: "muted" }, t("由 {0} 创建", tok.created_by)) : null),
        h("td", {}));
      setKids(row.lastChild, actions(tok, row));
      return row;
    })) : h("p", { class: "muted" }, t("还没有接入。")),
    gone ? h("p", { class: "muted small" }, t("另有 {0} 份已吊销的接入。", gone)) : null);
}
// ---------- 页面:设备 ----------

async function pageDevices(main) {
  const [deviceList, access] = await Promise.all([api("/api/admin/devices"), api("/api/admin/access")]);
  const devices = deviceList.items;
  const bases = access.xiaozhi_setup_bases || [];
  const base = h("select", { "aria-label": t("配网接入地址") }, bases.map((url) => h("option", { value: url }, url)));
  const setupResult = h("div", { "aria-live": "polite" });
  const generate = h("button", { class: "primary", onclick: async () => {
    generate.disabled = true;
    setKids(setupResult);
    try {
      const setup = await act(() => api("/api/admin/devices/setup", { base: base.value }));
      setKids(setupResult, copyBox(setup.url),
        h("p", { class: "muted small" }, t("连接小智的热点，在配网页的「高级选项」里把这个地址填入「自定义 OTA 地址」并保存，再选 Wi-Fi。首次连接后自动配对。地址须在 10 分钟内首次使用，只能配对一台设备。")));
    } catch (err) { /* act 已显示错误 */ }
    finally { generate.disabled = false; }
  } }, t("生成配网地址"));
  base.addEventListener("change", () => setKids(setupResult));
  const code = h("input", { type: "text", placeholder: t("6 位激活码"), maxlength: "6", inputmode: "numeric" });
  setKids(main, 
    h("h1", {}, t("设备")),
    h("div", { class: "card" }, h("h2", {}, t("小智热点配网")),
      h("p", { class: "muted small" }, t("按小智将使用的网络选择配网地址。同一局域网可用本地地址，跨网可用公网 HTTPS。")),
      bases.length ? [h("div", { class: "row" }, base, generate), setupResult]
        : h("p", { class: "muted small" },
          t("请先启用局域网接入、Tailscale Funnel 或其他公网 HTTPS 隧道。"), " ",
          h("a", { href: "#/access" }, t("网络接入")))),
    h("div", { class: "card" }, h("h2", {}, t("确认新设备")),
      h("p", { class: "muted small" }, t("小智设备第一次连上 Locket 时,屏幕会显示并朗读 6 位激活码。输入后设备才能上传音频。")),
      h("div", { class: "row" }, code, h("button", { class: "primary", onclick: async () => {
        await act(() => api("/api/admin/devices/approve", { code: code.value.trim() }), t("设备已确认")); route();
      } }, t("确认")))),
    h("div", { class: "card" }, h("h2", {}, t("设备列表")),
      devices.length ? h("table", {}, h("tr", {}, h("th", {}, t("名称")), h("th", {}, t("状态")), h("th", {}, t("最近在线")), h("th", {}, "")),
        devices.map((d) => h("tr", {}, h("td", {}, d.name), h("td", {}, d.approved ? badge(t("已确认"), "ok") : badge(t("待确认"), "warn")),
          h("td", {}, fmtTime(d.last_seen_at)),
          h("td", {}, h("button", { class: "danger", onclick: async () => {
            if (!confirm(t("移除 {0}?设备需要重新配对。", d.name))) return;
            await act(() => api("/api/admin/devices/remove", { name: d.name }), t("已移除")); route();
          } }, t("移除"))))))
        : h("p", { class: "muted" }, t("还没有设备。"))),
  );
}

// ---------- 页面:声纹 ----------

const ENROLL_S = 20;
const TEST_S = 6;

// 浏览器录音:复用手机录音页的 AudioWorklet,得到 16kHz、16bit 单声道 PCM
async function recordPcm(seconds, onTick) {
  if (!window.isSecureContext || !navigator.mediaDevices || !window.AudioWorkletNode) {
    throw new Error(t("这个浏览器不能录音。请在电脑上用 http://localhost 打开管理后台,或通过 HTTPS 访问。"));
  }
  const stream = await navigator.mediaDevices.getUserMedia({
    audio: { channelCount: 1, echoCancellation: false, noiseSuppression: false, autoGainControl: true },
  });
  const ctx = new AudioContext();
  const chunks = [];
  let stop;
  const done = new Promise((resolve) => { stop = resolve; });
  try {
    await ctx.audioWorklet.addModule("/web/pcm-worklet.js");
    const node = new AudioWorkletNode(ctx, "pcm-downsampler");
    node.port.onmessage = (e) => { chunks.push(new Int16Array(e.data.pcm)); onTick && onTick(chunks.length / 10, e.data.peak); };
    ctx.createMediaStreamSource(stream).connect(node);
    const timer = setTimeout(stop, seconds * 1000);
    recordPcm.stop = () => { clearTimeout(timer); stop(); };
    await done;
  } finally {
    recordPcm.stop = null;
    stream.getTracks().forEach((track) => track.stop());
    ctx.close();
  }
  const total = chunks.reduce((n, c) => n + c.length, 0);
  const pcm = new Int16Array(total);
  let offset = 0;
  for (const c of chunks) { pcm.set(c, offset); offset += c.length; }
  return pcm.buffer;
}

async function apiAudio(path, buffer) {
  const headers = { "Content-Type": "application/octet-stream", "X-Locket-Admin": "1", "Accept": "application/json" };
  const token = sessionStorage.getItem(TOKEN_KEY);
  if (token) headers["Authorization"] = "Bearer " + token;
  const resp = await fetch(path, { method: "POST", headers, body: buffer, credentials: "same-origin" });
  let data = null;
  try { data = await resp.json(); } catch (e) { data = null; }
  if (!resp.ok) throw new ApiError(resp.status, data);
  return data;
}

function recorderUi(seconds, label, onAudio) {
  const status = h("span", { class: "muted small" });
  const meter = h("meter", { class: "level", min: "0", max: "1", value: "0" });
  const stopBtn = h("button", { type: "button", disabled: true, onclick: () => recordPcm.stop && recordPcm.stop() }, t("提前结束"));
  const startBtn = h("button", { type: "button", class: "primary", onclick: async () => {
    startBtn.disabled = true; stopBtn.disabled = false;
    try {
      const buffer = await recordPcm(seconds, (elapsed, peak) => {
        meter.value = peak;
        status.textContent = t("录音中… 还剩 {0} 秒", Math.max(0, Math.ceil(seconds - elapsed)));
      });
      meter.value = 0; stopBtn.disabled = true;
      status.textContent = t("正在处理…(第一次会下载约 28MB 的声纹模型)");
      await onAudio(buffer, status);
    } catch (err) {
      status.textContent = "";
      toast(err.name === "NotAllowedError" ? t("没有麦克风权限,请在浏览器设置里允许。") : err.message, true);
    } finally {
      startBtn.disabled = false; stopBtn.disabled = true; meter.value = 0;
    }
  } }, label);
  return h("div", {}, h("div", { class: "row" }, startBtn, stopBtn, meter), h("div", { class: "row" }, status));
}

async function pageVoice(main) {
  const v = await api("/api/admin/voice");
  let savedThreshold = v.threshold;
  const thresholdNote = h("span", { class: "muted small" });
  // 阈值改了就保存(失去焦点或回车),测试前也会先保存,避免「框里是新值、实际还是旧值」
  const saveThreshold = async () => {
    const value = Number(threshold.value);
    if (value === savedThreshold) return true;
    try {
      await act(() => api("/api/admin/speaker", { threshold: value }), t("已保存"));
    } catch (err) {
      threshold.value = savedThreshold;
      return false;
    }
    savedThreshold = value;
    thresholdNote.textContent = t("当前生效:{0}", value);
    return true;
  };
  const threshold = h("input", { type: "number", min: "0.3", max: "0.95", step: "0.01", value: v.threshold, onchange: saveThreshold });
  thresholdNote.textContent = t("当前生效:{0}", v.threshold);
  const testResult = h("div", {});
  const label = h("input", { type: "text", maxlength: "40", placeholder: t("备注,如 平时、开会、嗓子哑、嘈杂环境") });
  const person = h("input", { type: "text", maxlength: "40", placeholder: t("留空录入「我」") });
  const recordings = v.recordings || [];
  const recording = h("select", {}, h("option", { value: "" }, t("选择设备录音")),
    recordings.map((r) => h("option", { value: String(r.id) }, r.source + " · " + fmtTime(r.started_at))));
  const details = () => ({ person: person.value.trim(), label: label.value.trim() });
  const samplesCard = v.samples.length ? h("div", { class: "card" }, h("h2", {}, t("声纹样本")),
    h("p", { class: "muted small" }, t("每个人在每个来源可保存 {0} 份样本。有同设备的样本时优先使用，否则使用通用样本。", v.max_samples)),
    h("table", {}, h("tr", {}, h("th", {}, t("说话人")), h("th", {}, t("来源")), h("th", {}, t("备注")), h("th", {}, t("录入于")), h("th", {}, "")),
      v.samples.map((x) => h("tr", {}, h("td", {}, x.person === "me" ? t("我") : x.person),
        h("td", {}, x.source || t("通用")), h("td", {}, x.label || "—"), h("td", {}, fmtTime(x.created_at)),
        h("td", {}, h("button", { class: "danger", onclick: async () => {
          if (!confirm(t("删除这份样本?"))) return;
          await act(() => api("/api/admin/voice/samples/delete", { id: x.id }), t("已删除")); route();
        } }, t("删除"))))))) : null;
  const enrollCard = h("div", { class: "card" }, h("h2", {}, v.enrolled ? t("添加一份样本") : t("录入声纹")),
    h("p", { class: "muted small" }, t("用平常的语气连续说 {0} 秒左右,可以读下面这段话。周围尽量安静,只有你一个人说话。", ENROLL_S)),
    h("label", { class: "field" }, h("span", {}, t("姓名")), person),
    h("label", { class: "field" }, h("span", {}, t("备注(可选)")), label),
    h("p", { class: "muted small" }, t("麦克风录入会保存通用样本。设备样本请选择该说话人独自发言的设备录音。")),
    recordings.length ? h("div", { class: "row" }, recording, h("button", { onclick: async () => {
      if (!recording.value) return;
      await act(() => api("/api/admin/voice/enroll_recording", { ...details(), audio_id: Number(recording.value) }),
        t("已添加一份样本,只保存在本机。"));
      route();
    } }, t("从设备录音添加声纹"))) : null,
    h("blockquote", { class: "read-aloud" }, t("今天我想先把手头的工作整理一下,然后和团队开个短会,讨论项目进度、预算和下周的安排。会后我要回几封邮件,下午去看看原型的外壳做得怎么样。晚上回家的路上,顺便买点水果和明天的早饭。")),
    recorderUi(ENROLL_S, t("开始录音"), async (buffer, status) => {
      try {
        await apiAudio("/api/admin/voice/enroll?" + new URLSearchParams(details()), buffer);
      } catch (err) { status.textContent = ""; throw err; }
      toast(v.enrolled ? t("已添加一份样本,只保存在本机。") : t("声纹已录入,只保存在本机。"));
      route();
    }));
  const testCard = h("div", { class: "card" }, h("h2", {}, t("测试")),
    h("p", { class: "muted small" }, t("录 {0} 秒,看看和声纹的相似度。自己说一次,再请别人说一次:自己的应高于阈值,别人的应低于阈值。", TEST_S)),
    recorderUi(TEST_S, t("录音测试"), async (buffer, status) => {
      if (!(await saveThreshold())) { status.textContent = ""; return; }
      const r = await apiAudio("/api/admin/voice/test", buffer);
      status.textContent = "";
      setKids(testResult, h("div", { class: "banner " + (r.verdict === "me" ? "info" : "warn") },
        t("判断为:{0}。相似度平均 {1},最低 {2},最高 {3}(阈值 {4})。", r.verdict === "me" ? t("我") : t("他人"), r.mean, r.min, r.max, r.threshold),
        v.samples.length > 1 ? " " + t("最接近的样本:{0}", tb(r.best_label) || "#" + r.best_id) : ""));
    }), testResult);
  setKids(main,
    h("h1", {}, t("声纹")),
    h("div", { class: "card" },
      kv([[t("状态"), v.enrolled ? badge(t("已录入"), "ok") : badge(t("未录入"), "warn")], [t("录入于"), fmtTime(v.created_at)]]),
      h("p", { class: "muted small" }, t("已录入的人按姓名标注，其他人按录音内的说话人编号标注。声纹只保存在本机。")),
      h("label", { class: "check" }, h("input", { type: "checkbox", checked: v.enabled, onchange: async (e) => {
        try { await act(() => api("/api/admin/speaker", { enabled: e.target.checked }), t("已保存")); } catch (err) { /* 已提示 */ }
        route();
      } }), h("span", {}, t("标注说话人"))),
    ),
    enrollCard,
    samplesCard,
    advanced(t("测试与阈值"),
      h("div", { class: "card" },
        h("div", { class: "row" }, h("span", { class: "muted small" }, t("判断阈值")), threshold,
          h("button", { onclick: saveThreshold }, t("保存")), thresholdNote),
        v.enrolled ? h("button", { class: "danger", onclick: async () => {
          if (!confirm(t("删除所有属于「我」的样本？"))) return;
          await act(() => api("/api/admin/voice/forget", {}), t("已删除声纹")); route();
        } }, t("删除我的全部样本")) : null),
      v.enrolled ? testCard : null));
}

// ---------- 页面:隐私与通用 ----------

async function pagePrivacy(main) {
  const s = await loadSettings();
  const g = s.general;
  const auto = await api("/api/admin/autostart").catch(() => null);
  const interval = h("input", { type: "number", min: "1", max: "1440", value: g.summarize_interval_minutes });
  const hours = h("input", { type: "number", min: "1", max: "8760", value: g.audio_hours });
  const tz = h("input", { type: "text", value: g.timezone, placeholder: t("留空使用系统时区,如 Asia/Shanghai") });
  const llmLine = !s.llm.enabled ? t("未启用") : s.llm.is_local ? t("本地 {0}", s.llm.base_url) : t("云端 {0}:转写文本、摘要和画像会发送到这里", s.llm.base_url);
  const asrLine = s.asr.provider === "local" ? t("本地转写，录音不离开电脑") : t("云端 {0}:录音会上传到这里", s.asr.cloud.base_url);
  setKids(main, 
    h("h1", {}, t("隐私与通用")),
    s.env_overrides.length ? h("div", { class: "banner warn" }, t("以下配置被环境变量覆盖,在这里修改不会生效:") + s.env_overrides.join(t("、"))) : null,
    h("div", { class: "card" }, h("h2", {}, t("通用")),
      h("label", { class: "field" }, h("span", {}, t("整理间隔(分钟)")), interval),
      h("label", { class: "field" }, h("span", {}, t("录音保留时长（小时，默认 24）")), hours),
      h("label", { class: "field" }, h("span", {}, t("时区")), tz),
      h("button", { class: "primary", onclick: async () => {
        await act(() => api("/api/admin/general", { summarize_interval_minutes: Number(interval.value), audio_hours: Number(hours.value), timezone: tz.value.trim() }), t("已保存"));
        route();
      } }, t("保存"))),
    advanced(t("数据去哪里"), h("div", { class: "card" }, kv([
      [t("语音识别"), asrLine], [t("记忆整理"), llmLine],
      [t("语音合成"), s.tts.provider === "local" ? t("本地") : t("云端 {0}", s.tts.cloud_host)],
      [t("声纹"), s.speaker.enrolled ? t("已录入,只存本机") : t("未录入")],
      [t("数据目录"), g.data_dir], [t("配置文件"), g.config_path],
    ]), h("p", { class: "muted small" }, t("录音原件按设定时长自动删除，标记保存的录音除外。转写和摘要会继续保留。")))),
    auto && auto.supported ? advanced(t("开机自动运行"), autostartCard(auto)) : null,
  );
}

// 开机自动运行(需求 24.3):只登记或取消,不启动、不停止正在运行的服务
function autostartCard(auto) {
  const toggle = h("input", { type: "checkbox", checked: auto.installed, onchange: async () => {
    try {
      await act(() => api("/api/admin/autostart", { enabled: toggle.checked }),
        toggle.checked ? t("已设为登录后自动运行") : t("已取消开机自动运行"));
    } catch (err) { /* 已提示 */ }
    route();
  } });
  return h("div", { class: "card" }, h("h2", {}, t("开机自动运行")),
    h("p", { class: "muted small" }, t("登录电脑后 Locket 在后台自动运行,不用一直开着终端;异常退出时自动重启。")),
    h("label", { class: "check" }, toggle, h("span", {}, t("登录后自动运行 Locket"))),
    auto.installed ? h("p", { class: "muted small" }, auto.running ? t("现在正在后台运行。") :
      t("下次登录时生效。要现在就切换到后台运行:在运行 Locket 的终端按 Ctrl+C 停止,然后运行 uv run locket service start。")) : null,
    auto.installed ? kv([[t("日志"), auto.log_file]]) : null);
}

const ARCHIVE_SCOPES = { memories: t("记忆与转写"), voiceprints: t("声纹样本"), settings: t("系统配置") };

function scopeChoices(scopes, defaults) {
  const choices = scopes.map((key) => h("input", { type: "checkbox", value: key, checked: defaults.includes(key) }));
  return {
    el: h("div", {}, choices.map((check) => h("label", { class: "check" }, check, ARCHIVE_SCOPES[check.value]))),
    selected: () => choices.filter((check) => check.checked).map((check) => check.value),
  };
}

async function archiveRequest(action, params, file) {
  const headers = { "X-Locket-Admin": "1" };
  const token = sessionStorage.getItem(TOKEN_KEY);
  if (token) headers.Authorization = "Bearer " + token;
  const init = { headers, credentials: "same-origin" };
  if (file) {
    headers["Content-Type"] = "application/octet-stream";
    init.method = "POST";
    init.body = file;
  }
  const response = await fetch("/api/admin/archive/" + action + "?" + new URLSearchParams(params), init);
  if (response.ok && action === "export") return response.blob();
  const data = await response.json().catch(() => null);
  if (!response.ok) throw new ApiError(response.status, data);
  return data;
}

function pageTransfer(main) {
  const exportChoices = scopeChoices(Object.keys(ARCHIVE_SCOPES), ["memories"]);
  const start = h("input", { type: "date" });
  const end = h("input", { type: "date" });
  const input = h("input", { type: "file", accept: ".json,application/json" });
  const preview = h("div", {});
  let chosen = null;
  let busy = false;
  const askPreview = async () => {
    const file = input.files[0];
    chosen = file;
    setKids(preview);
    if (!file) return;
    try {
      const data = await archiveRequest("import", { preview: "1" }, file);
      if (chosen !== file) return;
      const available = data.scopes.filter((key) => key !== "settings" || !data.settings_error);
      const choices = scopeChoices(available, available.includes("memories") ? ["memories"] : []);
      const voice = h("input", { type: "checkbox" });
      const cloud = h("input", { type: "checkbox" });
      const settings = h("details", {}, h("summary", {}, t("查看将修改的设置")), h("ul", {},
        data.settings.map((key) => h("li", {}, key, data.endpoints[key] ? " · " + data.endpoints[key] : ""))));
      const submit = h("button", { class: "primary", onclick: async () => {
        const scopes = choices.selected();
        if (!scopes.length) { toast(t("请先选择迁移范围"), true); return; }
        if (busy || !confirm(t("将所选内容合并到当前 Locket？导入的设置会替换相应配置。"))) return;
        busy = true;
        submit.disabled = input.disabled = true;
        try {
          const result = await archiveRequest("import", {
            scopes: scopes.join(","), confirm_cloud: cloud.checked ? "1" : "0", consent_voice: voice.checked ? "1" : "0",
          }, file);
          setKids(out, h("p", {}, t("已导入 {0} 条记忆、{1} 句转写、{2} 份声纹。", result.memories || 0, result.segments || 0, result.voiceprints || 0)),
            result.already_imported ? h("p", {}, t("此档案的记忆已导入。")) : null,
            result.settings_error ? h("p", { class: "banner warn" }, result.settings_error) : null,
            result.restart_needed?.length ? h("p", {}, t("应用部分配置需要重启。"), " ", restartButton()) : null);
        } catch (err) { toast(err.message, true); }
        finally { busy = false; submit.disabled = input.disabled = false; }
      }, disabled: !available.length }, t("导入所选内容"));
      const out = h("div", { role: "status" });
      setKids(preview, h("p", { class: "muted" }, t("档案中有 {0} 条记忆、{1} 句转写、{2} 份声纹。", data.memories, data.segments, data.voiceprints)),
        choices.el, data.settings.length ? settings : null,
        data.settings_error ? h("p", { class: "banner warn" }, data.settings_error) : null,
        data.scopes.includes("voiceprints") ? h("label", { class: "check" }, voice, t("如包含他人声纹，我已获得对方同意。")) : null,
        data.cloud.length ? h("label", { class: "check" }, cloud, h("span", {}, t("我同意导入后相应数据可发送到这些云端地址。"), " ", data.cloud.join(" · "))) : null,
        submit, out);
    } catch (err) {
      if (chosen === file) setKids(preview, h("p", { class: "banner bad" }, err.message));
    }
  };
  input.addEventListener("change", askPreview);
  const download = h("button", { class: "primary", onclick: async () => {
    const scopes = exportChoices.selected();
    if (!scopes.length) { toast(t("请先选择迁移范围"), true); return; }
    download.disabled = true;
    try {
      const blob = await archiveRequest("export", { scopes: scopes.join(","), since: start.value, until: end.value });
      const url = URL.createObjectURL(blob);
      const link = h("a", { href: url, download: "locket-" + today() + ".json" });
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 10000);
    } catch (err) { toast(err.message, true); }
    finally { download.disabled = false; }
  } }, t("导出所选内容"));
  setKids(main, h("h1", {}, t("导入与导出")),
    h("p", { class: "muted" }, t("迁移档案可在 Windows、macOS 和 Linux 间使用。档案可能包含私密内容，请妥善保管。")),
    h("div", { class: "card" }, h("h2", {}, t("导出")), exportChoices.el,
      advanced(t("按日期导出记忆"), h("div", { class: "row" },
        h("label", { class: "field" }, h("span", {}, t("开始日期")), start),
        h("label", { class: "field" }, h("span", {}, t("结束日期（不含）")), end))),
      h("p", { class: "muted small" }, t("包含选中的内容。原始音频、模型文件、API 密钥和令牌需在目标机器上单独处理。")),
      download),
    h("div", { class: "card" }, h("h2", {}, t("导入")),
      h("label", { class: "field" }, h("span", {}, t("选择 Locket 档案")), input), preview));
}

// ---------- 路由 ----------

const PAGES = {
  overview: pageOverview, memories: pageMemories, sources: pageSources, access: pageAccess, asr: pageASR, llm: pageLLM,
  agents: pageAgents, devices: pageDevices, voice: pageVoice, privacy: pagePrivacy, transfer: pageTransfer,
};

const SECTIONS = {
  overview: [],
  memories: [["memories", t("记忆")], ["llm", t("记忆整理")]],
  sources: [["sources", t("输入源")], ["asr", t("语音识别")], ["voice", t("声纹")]],
  devices: [["devices", t("设备列表")], ["agents", t("Agent 与令牌")], ["access", t("网络接入")]],
  privacy: [["privacy", t("隐私与通用")], ["transfer", t("导入与导出")]],
};

async function route() {
  const requested = location.hash.replace(/^#\//, "").split("?")[0];
  const name = Object.hasOwn(PAGES, requested) ? requested : "overview";
  const page = PAGES[name];
  const section = Object.keys(SECTIONS).find((key) => key === name || SECTIONS[key].some(([id]) => id === name));
  for (const a of document.querySelectorAll("#nav a")) {
    const active = a.getAttribute("href") === "#/" + section;
    a.classList.toggle("active", active);
    if (active) a.setAttribute("aria-current", "true");
    else a.removeAttribute("aria-current");
  }
  const tabs = document.getElementById("section-nav");
  tabs.hidden = !SECTIONS[section].length;
  setKids(tabs, SECTIONS[section].map(([id, label]) => h("a", {
    href: "#/" + id, class: id === name ? "active" : "", "aria-current": id === name ? "page" : null,
  }, label)));
  const main = document.getElementById("main");
  try {
    await page(main);
  } catch (err) {
    if (err.status === 401) return;
    setKids(main, h("h1", {}, t("出错了")), h("div", { class: "banner bad" }, err.message || String(err)));
  }
}

async function refreshBadge() {
  const el = document.getElementById("serve-badge");
  try {
    const st = await api("/api/status");
    state.status = st;
    const mic = st.mic || {};
    const inputs = [...(["listening", "paused"].includes(mic.state) ? [{ paused: mic.state === "paused" }] : []),
      ...(st.sources || []).filter((x) => x.name !== "mic" && (x.online || x.paused))];
    const nPaused = inputs.filter((x) => x.paused).length;
    const label = !inputs.length ? (mic.state === "listening" ? "rec" : "idle")
      : nPaused === inputs.length ? "paused" : nPaused ? "part" : "rec";
    el.textContent = !st.serve.running ? t("服务未运行") : { rec: t("● 正在记录"), paused: t("已暂停收音"), part: t("部分暂停"), idle: t("运行中") }[label];
    el.className = "badge " + (!st.serve.running ? "bad" : label === "rec" ? "ok" : "warn");
  } catch (err) {
    el.textContent = t("无法连接");
    el.className = "badge bad";
  }
}

translateStatic();
window.addEventListener("hashchange", route);
route();
refreshBadge();
setInterval(refreshBadge, 5000);
