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

SAMPLE = Path(__file__).resolve().parents[2] / "samples" / "demo.m4a"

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
    query: str = "预算",
    data_dir: Path | None = None,
) -> int:
    from .app import build_runtime
    from .ingest import FileSource, MicSource, SourceUnavailable
    from .timeutil import utcnow

    target = prepare_env(data_dir)
    cfg = load_config()
    say("== Locket 演示 ==")
    for line in describe_privacy(cfg):
        say(line)
    say(f"演示数据目录: {target}")

    try:
        source = MicSource(cfg.mic.device) if mic_seconds else FileSource(file or SAMPLE)
    except SourceUnavailable as err:
        say(f"错误: {err}")
        return 2
    rt = build_runtime(cfg)

    say("\n[1/4] 采集音频")
    if mic_seconds:
        say(f"请对着麦克风说话,{mic_seconds:.0f} 秒后结束…")
        asyncio.run(_run_for(rt.ingest.run_source(source), mic_seconds))
    else:
        say(f"读取 {source.name}")
        asyncio.run(rt.ingest.run_source(source))

    say(f"\n[2/4] 本地转写({rt.ingest.pipeline.asr.describe()})")
    rt.ingest.shutdown(timeout_s=1800)
    items = rt.store.recent(24 * 60)
    for item in items:
        say(f"  [{item.language}] {item.text}")
    if not items:
        say("  没有识别到语音。")

    say("\n[3/4] 整理摘要")
    rt.summarizer.settle = timedelta(0)
    count = rt.summarizer.run_summary(utcnow())
    if count is None:
        say("  未配置 LLM,跳过(运行 locket llm setup 可以启用)。转写仍然可以检索。")
    for m in rt.store.memories(kinds=["summary"], limit=5):
        say(f"  {m.text}")

    token = rt.store.add_token("demo-agent", ["read", "write"])
    rt.store.close()

    say("\n[4/4] 另一个进程作为 Agent,通过 MCP(stdio)读取记忆")
    try:
        result = asyncio.run(_query_over_mcp(token, query))
    except Exception as err:  # noqa: BLE001 - 演示里把任何 MCP 错误都直接展示给用户
        say(f"  MCP 调用失败: {type(err).__name__}: {err}")
        return 1
    say(f"  工具: {', '.join(result['tools'])}")
    say(f"  get_current_context 返回 {len(result['context']['items'])} 条最近的记忆")
    say(f"  search_memory(\"{query}\"):")
    for hit in result["hits"] or [{"text": "(没有结果)", "time": "", "source": ""}]:
        say(f"    {hit['time'][:16].replace('T', ' ')} {hit['source']}: {hit['text']}")
    say(f"  add_observation -> {result['observation']}")
    say(f"\n完成。演示数据在 {target},可以直接删除。")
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
        context = (await client.call_tool("get_current_context", {"minutes": 24 * 60})).structured_content
        hits = (await client.call_tool("search_memory", {"query": query})).structured_content
        obs = (await client.call_tool("add_observation", {"text": "用户运行了 Locket 演示"})).structured_content
    return {
        "tools": tools,
        "context": context or {"items": []},
        "hits": (hits or {}).get("items", []),
        "observation": (obs or {}).get("id"),
    }
