"""端到端演示:音频(样例文件或电脑麦克风)-> 转写入库 -> 总结(配置了 LLM 时)-> 另一个进程通过 MCP 查到。

使用临时数据目录,不影响用户自己的记忆。模型复用已下载的缓存。
"""

from __future__ import annotations

import asyncio
import os
import sys
import tempfile
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

from .config import describe_privacy, load_config
from .i18n import tr

SAMPLE = Path(__file__).resolve().parents[2] / "samples" / "demo.m4a"
SAMPLE_EN = SAMPLE.with_name("demo-en.m4a")  # 两个声音的英文对话(macOS 合成语音)

Say = Callable[[str], None]


def prepare_env(data_dir: Path | None) -> Path:
    """切换到演示用的数据目录,模型目录沿用当前配置。"""
    models = load_config().models_dir
    target = data_dir or Path(tempfile.mkdtemp(prefix="locket-demo-"))
    os.environ["LOCKET_DATA_DIR"] = str(target)
    os.environ["LOCKET_ASR_MODELS_DIR"] = str(models)
    return target


def run_demo(
    say: Say = print,
    file: Path | None = None,
    mic_seconds: float | None = None,
    query: str | None = None,
    data_dir: Path | None = None,
) -> int:
    from .app import build_runtime
    from .ingest import FileSource, MicSource, SourceUnavailable
    from .timeutil import utcnow

    target = prepare_env(data_dir)
    query = query or tr("预算", "Alice")
    cfg = load_config()
    say(tr("== Locket 演示 ==", "== Locket demo =="))
    for line in describe_privacy(cfg):
        say(line)
    say(tr("演示数据目录: ", "Demo data folder: ") + str(target))

    try:
        source = MicSource(cfg.mic.device) if mic_seconds else FileSource(file or tr(str(SAMPLE), str(SAMPLE_EN)))
    except SourceUnavailable as err:
        say(tr("错误: ", "Error: ") + str(err))
        return 2
    from .features import file_config
    rt = build_runtime(file_config(cfg))

    say(tr("\n[1/4] 采集音频", "\n[1/4] Capture audio"))
    if mic_seconds:
        say(tr(f"请对着麦克风说话,{mic_seconds:.0f} 秒后结束…", f"Speak into the microphone; stopping in {mic_seconds:.0f} s…"))
        asyncio.run(_run_for(rt.ingest.run_source(source), mic_seconds))
    else:
        say(tr("读取 ", "Reading ") + source.name)
        asyncio.run(rt.ingest.run_source(source))

    say(tr("\n[2/4] 本地转写", "\n[2/4] Local transcription") + f" ({rt.ingest.pipeline.asr.describe()})")
    rt.ingest.shutdown(timeout_s=1800)
    items = rt.store.recent(24 * 60)
    for item in items:
        say(f"  [{item.language}] {item.text}")
    if not items:
        say(tr("  没有识别到语音。", "  No speech recognized."))

    say(tr("\n[3/4] 整理摘要", "\n[3/4] Organize memories"))
    rt.summarizer.settle = timedelta(0)
    count = rt.summarizer.run_summary(utcnow())
    if count is None:
        say(tr("  未配置 LLM,跳过(运行 locket llm setup 可以启用)。转写仍然可以检索。",
               "  No LLM configured, skipped (set one up in the admin console or with locket llm setup). Transcripts are still searchable."))
    for m in rt.store.memories(kinds=["summary"], limit=5):
        say(f"  {m.text}")

    token = rt.store.add_token("demo-agent", ["read", "write"])
    rt.store.close()

    say(tr("\n[4/4] 另一个进程作为 Agent,通过 MCP(stdio)读取记忆", "\n[4/4] Another process, acting as an agent, reads the memories over MCP (stdio)"))
    try:
        result = asyncio.run(_query_over_mcp(token, query))
    except Exception as err:  # noqa: BLE001 - 演示里把任何 MCP 错误都直接展示给用户
        say(tr("  MCP 调用失败: ", "  MCP call failed: ") + f"{type(err).__name__}: {err}")
        return 1
    say(tr("  工具: ", "  Tools: ") + ', '.join(result['tools']))
    say(tr(f"  query_facts 返回 {len(result['facts'])} 条事实", f"  query_facts returned {len(result['facts'])} facts"))
    say(f"  search_transcript(\"{query}\"):")
    for hit in result["hits"] or [{"text": tr("(没有结果)", "(no results)"), "time": "", "source": ""}]:
        say(f"    {hit['time'][:16].replace('T', ' ')} {hit['source']}: {hit['text']}")
    say(f"  report -> fact:{result['fact_id']}")
    say(tr(f"\n完成。演示数据在 {target},可以直接删除。", f"\nDone. Demo data is in {target}; you can delete it."))
    return 0


async def _run_for(coro: Any, seconds: float) -> None:
    task = asyncio.ensure_future(coro)
    await asyncio.sleep(seconds)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


async def _query_over_mcp(token: str, query: str) -> dict[str, Any]:
    from mcp import Client, StdioServerParameters

    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "locket_server", "mcp"],
        env={**os.environ, "LOCKET_TOKEN": token},
    )
    async with Client(params) as client:
        tools = sorted(t.name for t in (await client.list_tools()).tools)
        hits = (await client.call_tool("search_transcript", {"query": query})).structured_content
        rep = (await client.call_tool("report", {"items": [
            {"type": "note", "statement": tr("用户运行了 Locket 演示", "The user ran the Locket demo")},
        ]})).structured_content
        facts = (await client.call_tool("query_facts", {"limit": 10})).structured_content
    rep_items = (rep or {}).get("items") or [{}]
    return {
        "tools": tools,
        "facts": (facts or {}).get("hits", []),
        "hits": (hits or {}).get("items", []),
        "fact_id": rep_items[0].get("fact_id"),
    }
