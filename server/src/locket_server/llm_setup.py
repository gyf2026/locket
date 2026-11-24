"""locket llm setup:交互式配置 LLM。

输入 Base URL 和密钥 -> 列出模型并自动选择 -> 发测试消息 -> 云端时确认隐私风险 -> 写配置和 .env。
任何一步失败都不写文件。密钥不打印、不进配置文件。
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .config import is_local_url
from .llm import LLMError, OpenAICompatClient, pick_model

KEY_ENV = "LOCKET_LLM_API_KEY"
DEFAULT_TARGET = "GLM 5.4"

Ask = Callable[[str], str]
Say = Callable[[str], None]
MakeClient = Callable[[str, str, str], OpenAICompatClient]


def run_setup(
    ask: Ask,
    ask_secret: Ask,
    say: Say,
    config_path: Path,
    env_path: Path,
    make_client: MakeClient | None = None,
    target: str = DEFAULT_TARGET,
) -> int:
    make = make_client or (lambda url, key, model: OpenAICompatClient(url, model, api_key=key or None))
    url = ask("Base URL(例如 https://open.bigmodel.cn/api/paas/v4): ").strip().rstrip("/")
    if urlparse(url).scheme not in {"http", "https"} or not urlparse(url).hostname:
        say("Base URL 应以 http:// 或 https:// 开头。")
        return 2
    key = ask_secret("API Key(输入不显示;本地服务可留空): ").strip()

    model = _choose_model(make(url, key, ""), target, ask, say)
    if model is None:
        return 1
    if not _test_chat(make(url, key, model), model, say):
        return 1
    consent = False
    if not is_local_url(url):
        if not _confirm_privacy(url, ask, say):
            say("已取消,没有写入任何文件。")
            return 1
        consent = True

    if key:
        update_env_file(env_path, KEY_ENV, key)
    update_toml_section(
        config_path,
        "llm",
        {"base_url": url, "model": model, "api_key_env": KEY_ENV if key else "", "consent": consent},
    )
    say(f"已写入配置 {config_path}" + (f",密钥保存在 {env_path}(权限 600,不会提交到 git)" if key else ""))
    return 0


def _choose_model(client: OpenAICompatClient, target: str, ask: Ask, say: Say) -> str | None:
    try:
        models = client.list_models()
    except LLMError as err:
        say(f"读取模型列表失败: {err}")
        return None
    if not models:
        say("该服务没有返回任何模型。")
        return None
    chosen = pick_model(models, target)
    if chosen:
        say(f"找到 {len(models)} 个模型,选择 {chosen}")
        return chosen
    say(f"未找到 {target},可用模型:")
    for i, m in enumerate(models, 1):
        say(f"  {i}. {m}")
    answer = ask("输入编号: ").strip()
    if not answer.isdigit() or not 1 <= int(answer) <= len(models):
        say("编号无效。")
        return None
    return models[int(answer) - 1]


def _test_chat(client: OpenAICompatClient, model: str, say: Say) -> bool:
    say(f"向 {model} 发送测试消息(不含任何个人数据)...")
    try:
        reply = client.chat([{"role": "user", "content": "只回复 OK 两个字母。"}])
    except LLMError as err:
        say(f"测试失败: {err}")
        return False
    say(f"测试成功,模型回复: {(reply.content or '').strip()[:60]}")
    return True


def _confirm_privacy(url: str, ask: Ask, say: Say) -> bool:
    host = urlparse(url).hostname
    say(
        f"隐私说明:{host} 是云端服务。启用后,转写文本、摘要和画像会发送到该服务商,"
        "用于生成摘要和回答你的问题。录音本身不会发送(除非你另外启用云端 ASR)。"
    )
    return ask("确认启用? [y/N] ").strip().lower() in {"y", "yes"}


def _toml_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int | float):
        return str(value)
    return json.dumps(str(value), ensure_ascii=False)  # JSON 字符串是合法的 TOML 基本字符串


def update_toml_section(path: Path, section: str, values: dict[str, Any]) -> None:
    """替换(或追加)一个顶层表,保留文件其他部分。"""
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    kept: list[str] = []
    skipping = False
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("["):
            skipping = stripped == f"[{section}]"
        if not skipping:
            kept.append(line)
    while kept and not kept[-1].strip():
        kept.pop()
    block = [f"[{section}]"] + [f"{k} = {_toml_value(v)}" for k, v in values.items()]
    text = "\n".join(kept + ([""] if kept else []) + block) + "\n"
    _atomic_write(path, text, mode=None)


def update_env_file(path: Path, key: str, value: str) -> None:
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    lines = [ln for ln in lines if not ln.strip().startswith(f"{key}=")]
    lines.append(f"{key}={value}")
    _atomic_write(path, "\n".join(lines) + "\n", mode=0o600)


def _atomic_write(path: Path, text: str, mode: int | None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode if mode is not None else 0o644)
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    if mode is not None:
        os.chmod(tmp, mode)
    os.replace(tmp, path)
