"""Hugging Face 与 GitHub 的按需镜像选择与回退工具。

所有探测严格按需触发（仅在下载、更新或体检调用时执行），不启动任何后台轮询线程或定时探针。
"""

from __future__ import annotations

import math
import os
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from inspect import signature

import httpx

HF_OFFICIAL = "https://huggingface.co"
HF_MIRROR = "https://hf-mirror.com"

ProbeFn = Callable[..., float | None]


def _default_probe(url: str, timeout_s: float = 2.0) -> float | None:
    """对单个端点发起一次轻量 HEAD 请求，返回耗时（秒）；不可达或 5xx 返回 None。"""
    start = time.monotonic()
    try:
        with httpx.Client(timeout=timeout_s, follow_redirects=True) as client:
            resp = client.head(url)
        if resp.status_code >= 500:
            return None
        return max(0.0, time.monotonic() - start)
    except (httpx.HTTPError, OSError):
        return None


def _call_probe(probe_fn: ProbeFn, url: str, timeout_s: float) -> float:
    try:
        param_count = len(signature(probe_fn).parameters)
    except (TypeError, ValueError):
        param_count = 2
    try:
        raw = probe_fn(url) if param_count == 1 else probe_fn(url, timeout_s)
    except Exception:  # noqa: BLE001 - 探测异常按不可达处理
        return math.inf
    if raw is None:
        return math.inf
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return math.inf
    if math.isnan(val) or val < 0:
        return math.inf
    return val


def resolve_hf_endpoints(
    setting: str,
    *,
    probe_fn: ProbeFn | None = None,
    timeout_s: float = 2.0,
) -> list[str]:
    """按配置或按需并发 HEAD 探测返回有序的 Hugging Face 端点列表（主端点 + 1 个备用回退）。

    - ``"official"`` -> ``[""]``
    - ``"http://..."`` / ``"https://..."`` -> ``[setting.rstrip("/"), ""]``
    - ``""`` / ``"auto"`` -> 若设置 ``HF_ENDPOINT`` 则优先使用并回退官方；否则并发 HEAD 探测官方与镜像。
    """
    clean = (setting or "").strip().rstrip("/")
    if clean == "official":
        return [""]
    if clean.startswith("http://") or clean.startswith("https://"):
        return [clean, ""]

    env_ep = (os.environ.get("HF_ENDPOINT") or "").strip().rstrip("/")
    if env_ep:
        return [env_ep, ""]

    probe = probe_fn or _default_probe
    timeout = max(0.1, float(timeout_s))
    candidates = (HF_OFFICIAL, HF_MIRROR)
    pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="locket-mirror-probe")
    try:
        f_official = pool.submit(_call_probe, probe, HF_OFFICIAL, timeout)
        f_mirror = pool.submit(_call_probe, probe, HF_MIRROR, timeout)
        deadline = time.monotonic() + timeout + 0.05
        try:
            lat_official = f_official.result(timeout=max(0.05, deadline - time.monotonic()))
        except Exception:  # noqa: BLE001
            lat_official = math.inf
        try:
            lat_mirror = f_mirror.result(timeout=max(0.05, deadline - time.monotonic()))
        except Exception:  # noqa: BLE001
            lat_mirror = math.inf
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    if lat_mirror < lat_official:
        return [candidates[1], candidates[0]]
    return [candidates[0], candidates[1]]


def rewrite_hf_url(url: str, endpoint: str) -> str:
    """将 URL 中的 Hugging Face 官方或镜像前缀替换为指定端点（为空时用官方地址）。"""
    target = (endpoint or "").strip().rstrip("/") or HF_OFFICIAL
    for prefix in (HF_OFFICIAL, HF_MIRROR):
        if url == prefix or url.startswith(prefix + "/"):
            return target + url[len(prefix) :]
    return url


def resolve_github_urls(url: str, mirror: str = "") -> list[str]:
    """返回有序的 GitHub 下载地址列表：配置了镜像时优先镜像并附带直连回退（去重）。"""
    from .updater import apply_mirror

    clean_url = (url or "").strip()
    if not clean_url:
        return []
    clean_mirror = (mirror or "").strip().rstrip("/")
    if not clean_mirror:
        return [clean_url]
    mirrored = apply_mirror(clean_url, clean_mirror)
    urls: list[str] = []
    for candidate in (mirrored, clean_url):
        if candidate and candidate not in urls:
            urls.append(candidate)
    return urls
