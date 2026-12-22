"""属性测试(hypothesis):对随机生成的输入检查必须一直成立的性质。

每条性质对应一项需求,写在测试的说明里。
"""

from __future__ import annotations

import os
import tempfile
import tomllib
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
from hypothesis import HealthCheck, assume, given, settings
from hypothesis import strategies as st

from locket_server.audio import SAMPLE_RATE, from_float32
from locket_server.network import filter_lan
from locket_server.segmenter import Segmenter
from locket_server.service import parse_user_time
from locket_server.settings import mask, patch_config
from locket_server.store import Store

FAST = settings(max_examples=int(os.environ.get("LOCKET_PBT_EXAMPLES", "60")), deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
T0 = datetime(2026, 11, 30, 2, 0, tzinfo=UTC)


# ---- 切段(需求 2.3):分段结果不能取决于网络把音频切成多大的块 ----

def _speech_pattern(spans: list[tuple[float, float]]) -> bytes:
    """交替的静音和 220Hz 音调。spans 为 (静音秒数, 有声秒数)。"""
    parts = []
    for silence, voiced in spans:
        parts.append(np.zeros(int(SAMPLE_RATE * silence)))
        t = np.arange(int(SAMPLE_RATE * voiced)) / SAMPLE_RATE
        parts.append(0.3 * np.sin(2 * np.pi * 220 * t))
    parts.append(np.zeros(SAMPLE_RATE))
    return from_float32(np.concatenate(parts))


def _segments(pcm: bytes, chunk: int) -> list[tuple[datetime, int]]:
    seg = Segmenter()
    out = []
    for offset in range(0, len(pcm), chunk):
        at = T0 + timedelta(seconds=offset / (SAMPLE_RATE * 2))
        out += seg.feed(pcm[offset : offset + chunk], at)
    out += seg.flush()
    return [(s.started_at, len(s.pcm)) for s in out]


@FAST
@given(
    spans=st.lists(st.tuples(st.floats(0.0, 1.5), st.floats(0.1, 2.5)), min_size=1, max_size=4),
    chunk_samples=st.integers(37, 4000),
)
def test_segmentation_does_not_depend_on_chunk_size(spans: list[tuple[float, float]], chunk_samples: int) -> None:
    pcm = _speech_pattern(spans)
    reference = _segments(pcm, len(pcm))  # 一次性送入
    assert _segments(pcm, chunk_samples * 2) == reference


@FAST
@given(spans=st.lists(st.tuples(st.floats(0.0, 1.5), st.floats(0.1, 2.5)), min_size=1, max_size=4))
def test_segments_are_ordered_bounded_and_inside_the_audio(spans: list[tuple[float, float]]) -> None:
    pcm = _speech_pattern(spans)
    total = len(pcm) / (SAMPLE_RATE * 2)
    starts = [s for s, _ in _segments(pcm, 960)]
    assert starts == sorted(starts)
    for start, size in _segments(pcm, 960):
        assert T0 <= start and (start - T0).total_seconds() + size / (SAMPLE_RATE * 2) <= total + 1e-6
        assert size / (SAMPLE_RATE * 2) <= 30.5  # 最长 30 秒加前置音频


# ---- 检索(需求 10.3):存进去的话,用其中任意一段子串都能搜到 ----

TEXT = st.text(
    alphabet=st.sampled_from(list("的会议预算外壳吊坠设计团队明天下午") + list("abcXYZ019 _%\"'*-()")),
    min_size=3,
    max_size=30,
)


@FAST
@given(text=TEXT, data=st.data())
def test_any_substring_finds_the_segment(text: str, data: st.DataObject) -> None:
    assume(text.strip())
    start = data.draw(st.integers(0, len(text) - 1))
    end = data.draw(st.integers(start + 1, len(text)))
    query = text[start:end].strip()
    assume(query and " " not in query)  # 空格在检索里表示「多个词」
    with tempfile.TemporaryDirectory() as tmp:
        store = Store(Path(tmp) / "db.sqlite3", Path(tmp) / "audio")
        try:
            src = store.ensure_source("mic", "mic")
            sid = store.add_segment(src, None, T0, T0 + timedelta(seconds=2), "zh", text, None)
            store.add_segment(src, None, T0, T0 + timedelta(seconds=2), "zh", "无关的另一句", None)
            assert f"s:{sid}" in [i.id for i in store.search(query, limit=50)]
        finally:
            store.close()


# ---- 时间(需求 6.1):用户写的时间换算成同一时刻,不受时区写法影响 ----

@FAST
@given(
    when=st.datetimes(min_value=datetime(2000, 1, 1), max_value=datetime(2099, 12, 31)),
    tz=st.sampled_from(["Asia/Shanghai", "America/Los_Angeles", "Europe/Berlin", "UTC"]),
)
def test_iso_time_round_trip(when: datetime, tz: str) -> None:
    zone = ZoneInfo(tz)
    aware = when.replace(tzinfo=zone, microsecond=0)
    parsed = parse_user_time(aware.isoformat(), ZoneInfo("Asia/Tokyo"))
    # During a DST fold, ZoneInfo and a fixed offset can represent the same
    # instant but compare unequal. ISO retains the offset, not the zone key.
    assert parsed is not None and parsed.utcoffset() == aware.utcoffset()
    assert parsed.timestamp() == aware.timestamp()
    naive = parse_user_time(when.replace(microsecond=0).isoformat(), zone)
    assert naive is not None and naive.utcoffset() == aware.utcoffset()


# ---- 密钥(tech.md):脱敏后最多露出末 4 位 ----

@FAST
@given(secret=st.text(min_size=0, max_size=80))
def test_mask_never_reveals_more_than_four_chars(secret: str) -> None:
    shown = mask(secret).removeprefix("••••")
    assert len(shown) <= 4 and (not shown or secret.endswith(shown))
    if len(secret) < 8:
        assert shown == ""


# ---- 局域网地址(需求 19.1):只列出私有 IPv4,不重复,不包含 Tailscale 和回环地址 ----

IPV4 = st.tuples(*[st.integers(0, 255)] * 4).map(lambda p: ".".join(map(str, p)))


@FAST
@given(addrs=st.lists(st.one_of(IPV4, st.sampled_from(["::1", "fe80::1", "not-an-ip", "100.64.0.1", "127.0.0.1"]))))
def test_filter_lan_properties(addrs: list[str]) -> None:
    import ipaddress

    out = filter_lan(addrs)
    assert len(out) == len(set(out)) and set(out) <= set(addrs)
    for a in out:
        ip = ipaddress.ip_address(a)
        assert ip.version == 4 and ip.is_private and not ip.is_loopback
        assert ip not in ipaddress.ip_network("100.64.0.0/10")


# ---- 配置文件(需求 15.1):改一项不影响其他项,也不丢用户的注释 ----

@FAST
@given(
    interval=st.integers(1, 1440),
    hours=st.integers(1, 8760),
    model=st.sampled_from(["tiny", "base", "small", "medium"]),
    comment=st.text(alphabet=st.characters(blacklist_categories=("Cs", "Cc")), max_size=30),
)
def test_patch_config_keeps_comments_and_other_values(interval: int, hours: int, model: str, comment: str) -> None:
    saved = {k: os.environ.pop(k) for k in list(os.environ) if k.startswith("LOCKET_")}
    try:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "locket.toml"
            path.write_text(f"# {comment}\n[asr]\nmodel = \"{model}\"\n", encoding="utf-8")
            patch_config(path, {"summarize.interval_minutes": interval})
            patch_config(path, {"retention.audio_hours": hours})
            text = path.read_text(encoding="utf-8")
            data = tomllib.loads(text)
            assert text.startswith(f"# {comment}\n")
            assert data["asr"]["model"] == model
            assert data["summarize"]["interval_minutes"] == interval and data["retention"]["audio_hours"] == hours
    finally:
        os.environ.update(saved)
