"""状态看板:单页 HTML 加 JSON 接口。本机回环地址免令牌,其他地址需要 read 令牌。

看板只显示摘要、观察和画像,不显示原始转写全文。
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import HTMLResponse

from .ingest import bearer_token
from .service import InvalidInput, MemoryService
from .xiaozhi import is_local_request
from .store import Principal, Store

OWNER = Principal("dashboard", frozenset({"read"}))
DASHBOARD_KINDS = ("conversation", "summary", "observation", "profile")


def dashboard_router(
    store: Store, service: MemoryService, status_fn: Callable[[], dict[str, Any]]
) -> APIRouter:
    router = APIRouter()

    def principal(request: Request, token: str | None) -> Principal:
        if is_local_request(request.client.host if request.client else None, request.headers):
            return OWNER
        given = bearer_token(request.headers.get("authorization")) or token
        found = store.verify_token(given) if given else None
        if found is None or "read" not in found.scopes:
            raise HTTPException(401, "从其他设备访问看板需要带 read 权限的令牌:在地址后加 ?token=...")
        return found

    @router.get("/", response_class=HTMLResponse)
    def index(request: Request, token: str | None = Query(default=None)) -> HTMLResponse:
        try:
            principal(request, token)
        except HTTPException:
            return HTMLResponse(NEED_TOKEN_PAGE, status_code=401)
        return HTMLResponse(PAGE)

    @router.get("/api/status")
    def api_status(request: Request, token: str | None = Query(default=None)) -> dict[str, Any]:
        principal(request, token)
        return status_fn()

    @router.get("/api/memories")
    def api_memories(
        request: Request,
        token: str | None = Query(default=None),
        limit: int = Query(default=20, ge=1, le=100),
        topic: str | None = Query(default=None),
        person: str | None = Query(default=None),
    ) -> dict[str, Any]:
        """摘要、交谈、观察、画像;不返回原始转写。"""
        p = principal(request, token)
        if topic or person:
            return {"items": service.search_memory(p, limit=limit, topic=topic, person=person)}
        items = store.memories(kinds=list(DASHBOARD_KINDS), limit=limit)
        by_id = {d["id"]: d for d in service.get_items(p, [i.id for i in items])}
        return {"items": [by_id[i.id] for i in items if i.id in by_id]}  # 保持从新到旧

    @router.get("/api/tags")
    def api_tags(request: Request, token: str | None = Query(default=None)) -> dict[str, Any]:
        p = principal(request, token)
        return {"topics": service.list_tags(p, "topic", limit=30), "people": service.list_tags(p, "person", limit=30)}

    @router.get("/api/day")
    def api_day(request: Request, token: str | None = Query(default=None), date: str | None = None) -> dict[str, Any]:
        p = principal(request, token)
        try:
            return service.get_day(p, date)
        except InvalidInput as err:
            raise HTTPException(400, str(err)) from None

    return router


NEED_TOKEN_PAGE = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><title>Locket · 需要令牌</title>
<style>body{font:15px/1.6 -apple-system,"PingFang SC","Microsoft YaHei",sans-serif;max-width:560px;margin:60px auto;padding:0 20px;color:#1d1d1f}
code{background:#f1f0ec;padding:2px 6px;border-radius:6px}</style></head>
<body><h1>需要令牌</h1>
<p>只有从运行 Locket 的这台电脑本机访问时,看板才免令牌。从其他设备访问,或 Locket 运行在 Docker 里时,需要一个带读权限的令牌。</p>
<p>生成令牌:</p>
<p><code>locket token add browser --scope read</code></p>
<p>Docker 部署时:</p>
<p><code>docker compose exec locket locket token add browser --scope read</code></p>
<p>然后在地址后面加上 <code>?token=令牌</code> 再打开。</p>
</body></html>
"""

PAGE = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Locket</title>
<style>
  :root { --bg:#f6f5f2; --card:#fff; --ink:#1d1d1f; --mute:#6e6e73; --line:#e5e3de;
          --ok:#1f9d55; --warn:#c77700; --bad:#d64545; --cloud:#7c4dff; --local:#1f7a8c; }
  @media (prefers-color-scheme: dark) {
    :root { --bg:#141416; --card:#1e1e21; --ink:#f2f2f2; --mute:#9a9aa0; --line:#2c2c30; }
  }
  * { box-sizing: border-box; }
  body { margin:0; font:15px/1.5 -apple-system, "PingFang SC", "Microsoft YaHei", "Segoe UI", sans-serif;
         background:var(--bg); color:var(--ink); }
  header { display:flex; align-items:center; gap:12px; padding:20px 28px; }
  header h1 { font-size:22px; margin:0; letter-spacing:.5px; }
  .pill { display:inline-flex; align-items:center; gap:6px; padding:2px 10px; border-radius:999px;
          font-size:13px; border:1px solid var(--line); background:var(--card); }
  .dot { width:8px; height:8px; border-radius:50%; background:var(--mute); }
  .dot.ok { background:var(--ok); } .dot.bad { background:var(--bad); } .dot.warn { background:var(--warn); }
  main { padding:0 28px 40px; display:grid; gap:16px; grid-template-columns:repeat(auto-fit, minmax(260px, 1fr)); }
  .card { background:var(--card); border:1px solid var(--line); border-radius:14px; padding:16px 18px; }
  .card h2 { font-size:13px; font-weight:600; color:var(--mute); margin:0 0 10px; text-transform:uppercase; letter-spacing:.8px; }
  .wide { grid-column:1 / -1; }
  .row { display:flex; justify-content:space-between; gap:12px; padding:4px 0; }
  .row span:first-child { color:var(--mute); }
  .big { font-size:28px; font-weight:600; }
  .banner { margin:0 28px 16px; padding:12px 16px; border-radius:12px; background:#fdecec; color:#8a1f1f;
            border:1px solid #f5c2c2; display:none; }
  .tag { font-size:12px; padding:1px 8px; border-radius:6px; color:#fff; }
  .tag.local { background:var(--local); } .tag.cloud { background:var(--cloud); } .tag.off { background:var(--mute); }
  .src { display:flex; align-items:center; gap:8px; padding:6px 0; border-bottom:1px dashed var(--line); }
  .src:last-child { border-bottom:none; }
  .src .name { font-weight:600; } .src .meta { color:var(--mute); font-size:13px; margin-left:auto; }
  .mem { padding:10px 0; border-bottom:1px solid var(--line); }
  .mem:last-child { border-bottom:none; }
  .mem .when { color:var(--mute); font-size:13px; }
  .mem .kind { font-size:12px; color:var(--mute); border:1px solid var(--line); border-radius:6px; padding:0 6px; margin-left:6px; }
  .empty { color:var(--mute); }
  .mem .title { font-weight:600; margin-top:2px; }
  .mem .detail { color:var(--mute); font-size:13px; margin-top:4px; }
  .chips { margin-top:6px; display:flex; flex-wrap:wrap; gap:6px; }
  .chip { font-size:12px; padding:1px 8px; border-radius:999px; border:1px solid var(--line); cursor:pointer;
          background:transparent; color:var(--ink); }
  .chip.person { border-style:dashed; }
  .chip.on { background:var(--ink); color:var(--card); }
  .toolbar { display:flex; gap:8px; align-items:center; margin-bottom:8px; flex-wrap:wrap; }
  .toolbar input, .toolbar button { font:inherit; padding:2px 8px; border-radius:8px; border:1px solid var(--line);
          background:var(--card); color:var(--ink); }
  footer { color:var(--mute); font-size:12px; padding:0 28px 24px; }
</style>
</head>
<body>
<header>
  <h1>Locket</h1>
  <span class="pill"><span id="serve-dot" class="dot"></span><span id="serve-text">读取中…</span></span>
</header>
<div id="banner" class="banner"></div>
<main>
  <section class="card"><h2>音频来源</h2><div id="sources" class="empty">还没有来源连接</div></section>
  <section class="card"><h2>处理位置</h2>
    <div class="row"><span>语音识别</span><span id="asr"></span></div>
    <div class="row"><span>总结模型</span><span id="llm"></span></div>
    <div class="row"><span>区分说话人</span><span id="speaker"></span></div>
    <div class="row"><span>数据持久化</span><span id="persist"></span></div>
  </section>
  <section class="card"><h2>记忆</h2>
    <div class="row"><span>转写分段</span><span id="c-seg" class="big">-</span></div>
    <div class="row"><span>交谈 / 摘要 / 观察 / 画像</span><span id="c-mem"></span></div>
    <div class="row"><span>录音</span><span id="c-audio"></span></div>
  </section>
  <section class="card"><h2>最近</h2>
    <div class="row"><span>转写</span><span id="l-seg">-</span></div>
    <div class="row"><span>摘要</span><span id="l-sum">-</span></div>
    <div class="row"><span>画像</span><span id="l-pro">-</span></div>
    <div class="row"><span>识别队列</span><span id="queue">-</span></div>
  </section>
  <section class="card wide"><h2>主题与人物</h2><div id="tags" class="chips empty">还没有标签</div></section>
  <section class="card wide"><h2>记忆</h2>
    <div class="toolbar">
      <button id="btn-recent">最近</button>
      <input type="date" id="day"><span id="day-info" class="empty"></span>
      <span id="filter" class="empty"></span>
    </div>
    <div id="memories" class="empty">还没有记忆</div>
  </section>
</main>
<footer>每 5 秒刷新。看板不显示原始转写全文。<span id="tz"></span></footer>
<script>
const token = new URLSearchParams(location.search).get("token");
const headers = token ? { Authorization: "Bearer " + token } : {};
const $ = (id) => document.getElementById(id);
const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; };
const when = (iso) => {
  if (!iso) return "-";
  const d = new Date(iso), s = (Date.now() - d) / 1000;
  if (s < 60) return "刚刚";
  if (s < 3600) return Math.floor(s / 60) + " 分钟前";
  if (s < 86400) return Math.floor(s / 3600) + " 小时前";
  return iso.slice(0, 16).replace("T", " ");
};
const size = (b) => b > 1e6 ? (b / 1e6).toFixed(1) + " MB" : (b / 1e3).toFixed(0) + " KB";
const MODE = { local: "本地", cloud: "云端", off: "未启用" };
function mode(target, m) {
  target.replaceChildren(el("span", "tag " + m.mode, MODE[m.mode]), document.createTextNode(" " + m.detail));
}
function render(s) {
  $("serve-dot").className = "dot " + (s.serve.running ? "ok" : "bad");
  $("serve-text").textContent = s.serve.running ? "运行中 · " + when(s.serve.started).replace("前", "启动") : "服务未运行";
  const warn = [];
  if (!s.storage.persistent) warn.push(s.storage.warning);
  if (!s.serve.running) warn.push("locket serve 没有在运行,设备和麦克风的声音不会被记录。");
  $("banner").style.display = warn.length ? "block" : "none";
  $("banner").textContent = warn.join(" ");
  mode($("asr"), s.privacy.asr); mode($("llm"), s.privacy.llm); mode($("speaker"), s.privacy.speaker);
  $("persist").textContent = s.storage.persistent ? "是" : "否";
  const box = $("sources");
  box.className = s.sources.length ? "" : "empty";
  box.replaceChildren(...(s.sources.length ? s.sources.map((src) => {
    const row = el("div", "src");
    const MODE_LABEL = { listening: ["ok", "聆听中"], paused: ["warn", "暂停收音"], speaking: ["ok", "回答中"] };
    const state = !src.online ? ["", "离线"] : src.muted ? ["warn", "静音"] : (MODE_LABEL[src.mode] || ["ok", "聆听中"]);
    row.append(el("span", "dot " + state[0]), el("span", "name", src.name), el("span", null, state[1]),
               el("span", "meta", src.kind + " · " + when(src.last_audio)));
    return row;
  }) : [document.createTextNode("还没有来源连接")]));
  $("c-seg").textContent = s.counts.segments;
  $("c-mem").textContent = [s.counts.conversations, s.counts.summaries, s.counts.observations, s.counts.profiles].join(" / ");
  $("c-audio").textContent = s.audio.files + " 个 · " + size(s.audio.bytes) + " · 保留 " + s.audio.retention_hours + " 小时";
  $("l-seg").textContent = when(s.last.segment); $("l-sum").textContent = when(s.last.summary);
  $("l-pro").textContent = when(s.last.profile);
  const p = s.pipeline || {};
  $("queue").textContent = p.asr ? `排队 ${p.queued} · 完成 ${p.processed} · 失败 ${p.failed}` : "-";
  $("tz").textContent = " 时区 " + s.timezone + "。";
}
const KIND = { summary: "摘要", conversation: "交谈", observation: "观察", profile: "画像" };
const DETAIL = { decisions: "决定", my_todos: "我的待办", their_commitments: "对方答应" };
let view = { mode: "recent" };  // recent | day | tag
const api = (path) => fetch(path + (path.includes("?") ? "&" : "?") + (token ? "token=" + encodeURIComponent(token) : ""), { headers }).then((r) => r.json());
function memoryRow(m) {
  const row = el("div", "mem");
  const head = el("div", "when", when(m.time) + " · " + m.source);
  head.append(el("span", "kind", KIND[m.kind] || m.kind));
  row.append(head);
  if (m.title) row.append(el("div", "title", m.title));
  row.append(el("div", null, (m.text || "").split("\\n")[0]));
  for (const [k, label] of Object.entries(DETAIL)) {
    if (m.details && m.details[k] && m.details[k].length) row.append(el("div", "detail", label + ":" + m.details[k].join(";")));
  }
  const tags = m.tags || {};
  const chips = el("div", "chips");
  (tags.topic || []).forEach((t) => chips.append(chip(t, "topic")));
  (tags.person || []).forEach((t) => chips.append(chip(t, "person")));
  if (chips.childNodes.length) row.append(chips);
  return row;
}
function chip(name, type, count) {
  const on = view.mode === "tag" && view.type === type && view.name === name;
  const c = el("button", "chip " + type + (on ? " on" : ""), (type === "person" ? "@" : "#") + name + (count ? " " + count : ""));
  c.onclick = () => { view = on ? { mode: "recent" } : { mode: "tag", type, name }; refresh(); };
  return c;
}
function renderMemories(items, emptyText) {
  const box = $("memories");
  box.className = items.length ? "" : "empty";
  box.replaceChildren(...(items.length ? items.map(memoryRow) : [document.createTextNode(emptyText)]));
}
function renderTags(t) {
  const box = $("tags");
  const all = [...t.topics.map((x) => chip(x.name, "topic", x.count)), ...t.people.map((x) => chip(x.name, "person", x.count))];
  box.className = "chips" + (all.length ? "" : " empty");
  box.replaceChildren(...(all.length ? all : [document.createTextNode("还没有标签")]));
}
async function loadMemories() {
  $("filter").textContent = view.mode === "tag" ? "筛选:" + (view.type === "person" ? "@" : "#") + view.name : "";
  $("day-info").textContent = "";
  if (view.mode === "day") {
    const d = await api("api/day?date=" + view.date);
    const items = [...d.conversations, ...d.summaries, ...d.observations].sort((a, b) => (a.time < b.time ? 1 : -1));
    const u = d.utterances || {};
    $("day-info").textContent = `交谈 ${d.conversations.length} · 我 ${u.me || 0} 句 · 他人 ${u.other || 0} 句`;
    renderMemories(items, "这一天没有记忆");
  } else if (view.mode === "tag") {
    const q = view.type === "person" ? "person=" : "topic=";
    renderMemories((await api("api/memories?limit=50&" + q + encodeURIComponent(view.name))).items, "没有匹配的记忆");
  } else {
    renderMemories((await api("api/memories")).items, "还没有记忆");
  }
}
async function refresh() {
  try {
    const [s, t] = await Promise.all([api("api/status"), api("api/tags")]);
    render(s); renderTags(t); await loadMemories();
  } catch (e) {
    $("serve-dot").className = "dot bad"; $("serve-text").textContent = "无法连接";
  }
}
$("btn-recent").onclick = () => { view = { mode: "recent" }; $("day").value = ""; refresh(); };
$("day").onchange = (e) => { view = e.target.value ? { mode: "day", date: e.target.value } : { mode: "recent" }; refresh(); };
refresh(); setInterval(refresh, 5000);
</script>
</body>
</html>
"""
