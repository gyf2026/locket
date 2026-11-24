"""状态看板:单页 HTML 加 JSON 接口。本机回环地址免令牌,其他地址需要 read 令牌。

看板只显示摘要、观察和画像,不显示原始转写全文。
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import HTMLResponse

from .ingest import bearer_token
from .service import MemoryService
from .store import Principal, Store

LOOPBACK = {"127.0.0.1", "::1", "localhost"}
OWNER = Principal("dashboard", frozenset({"read"}))


def dashboard_router(
    store: Store, service: MemoryService, status_fn: Callable[[], dict[str, Any]]
) -> APIRouter:
    router = APIRouter()

    def principal(request: Request, token: str | None) -> Principal:
        host = request.client.host if request.client else ""
        if host in LOOPBACK:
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
        request: Request, token: str | None = Query(default=None), limit: int = Query(default=20, ge=1, le=100)
    ) -> dict[str, Any]:
        p = principal(request, token)
        items = store.memories(kinds=["summary", "observation", "profile"], limit=limit)
        return {"items": [service.get_items(p, [i.id])[0] for i in items]}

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
    <div class="row"><span>数据持久化</span><span id="persist"></span></div>
  </section>
  <section class="card"><h2>记忆</h2>
    <div class="row"><span>转写分段</span><span id="c-seg" class="big">-</span></div>
    <div class="row"><span>摘要 / 观察 / 画像</span><span id="c-mem"></span></div>
    <div class="row"><span>录音</span><span id="c-audio"></span></div>
  </section>
  <section class="card"><h2>最近</h2>
    <div class="row"><span>转写</span><span id="l-seg">-</span></div>
    <div class="row"><span>摘要</span><span id="l-sum">-</span></div>
    <div class="row"><span>画像</span><span id="l-pro">-</span></div>
    <div class="row"><span>识别队列</span><span id="queue">-</span></div>
  </section>
  <section class="card wide"><h2>最近的摘要与观察</h2><div id="memories" class="empty">还没有摘要</div></section>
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
  mode($("asr"), s.privacy.asr); mode($("llm"), s.privacy.llm);
  $("persist").textContent = s.storage.persistent ? "是" : "否";
  const box = $("sources");
  box.className = s.sources.length ? "" : "empty";
  box.replaceChildren(...(s.sources.length ? s.sources.map((src) => {
    const row = el("div", "src");
    const state = !src.online ? ["", "离线"] : src.muted ? ["warn", "静音"] : ["ok", "聆听中"];
    row.append(el("span", "dot " + state[0]), el("span", "name", src.name), el("span", null, state[1]),
               el("span", "meta", src.kind + " · " + when(src.last_audio)));
    return row;
  }) : [document.createTextNode("还没有来源连接")]));
  $("c-seg").textContent = s.counts.segments;
  $("c-mem").textContent = [s.counts.summaries, s.counts.observations, s.counts.profiles].join(" / ");
  $("c-audio").textContent = s.audio.files + " 个 · " + size(s.audio.bytes) + " · 保留 " + s.audio.retention_hours + " 小时";
  $("l-seg").textContent = when(s.last.segment); $("l-sum").textContent = when(s.last.summary);
  $("l-pro").textContent = when(s.last.profile);
  const p = s.pipeline || {};
  $("queue").textContent = p.asr ? `排队 ${p.queued} · 完成 ${p.processed} · 失败 ${p.failed}` : "-";
  $("tz").textContent = " 时区 " + s.timezone + "。";
}
const KIND = { summary: "摘要", observation: "观察", profile: "画像" };
function renderMemories(items) {
  const box = $("memories");
  box.className = items.length ? "" : "empty";
  box.replaceChildren(...(items.length ? items.map((m) => {
    const row = el("div", "mem");
    const head = el("div", "when", when(m.time) + " · " + m.source);
    head.append(el("span", "kind", KIND[m.kind] || m.kind));
    row.append(head, el("div", null, m.text));
    return row;
  }) : [document.createTextNode("还没有摘要")]));
}
async function refresh() {
  try {
    const [s, m] = await Promise.all([
      fetch("api/status" + location.search, { headers }).then((r) => r.json()),
      fetch("api/memories" + location.search, { headers }).then((r) => r.json()),
    ]);
    render(s); renderMemories(m.items);
  } catch (e) {
    $("serve-dot").className = "dot bad"; $("serve-text").textContent = "无法连接";
  }
}
refresh(); setInterval(refresh, 5000);
</script>
</body>
</html>
"""
