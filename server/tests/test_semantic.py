"""语义检索(需求 23):向量索引、混合检索、模型下载状态、配置与管理接口。"""

import threading
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pytest

from locket_server.config import load_config
from locket_server.embed import SemanticSearch
from locket_server.service import MemoryService
from locket_server.store import Principal, Store

T0 = datetime(2026, 12, 1, 2, 0, tzinfo=UTC)
ME = Principal("me", frozenset({"read", "write"}))
# 每个概念一个维度;文本里出现任一同义词,那一维就是 1
CONCEPTS = [("预算", "budget", "经费"), ("爬山", "hiking", "登山"), ("火锅", "dinner", "吃饭"), ("医生", "doctor", "健康")]


class ConceptEmbedder:
    name = "fake-concepts"

    def __init__(self) -> None:
        self.calls = 0

    def embed(self, texts: Sequence[str]) -> np.ndarray:
        self.calls += 1
        rows = []
        for text in texts:
            low = text.lower()
            v = np.array([1.0 if any(w in low for w in words) else 0.0 for words in CONCEPTS] + [0.01], dtype=np.float32)
            rows.append(v / np.linalg.norm(v))
        return np.stack(rows)


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    s = Store(tmp_path / "db.sqlite3", tmp_path / "audio")
    yield s
    s.close()


def semantic(store: Store, tmp_path: Path, present: bool = True, **kw: object) -> SemanticSearch:
    return SemanticSearch(
        store, tmp_path / "models" / "embed", enabled=True, min_score=0.35, embedder=ConceptEmbedder(),
        presence=lambda root: present, **kw,
    )  # fmt: skip


def add(store: Store, kind: str, text: str, at: datetime = T0, **kw: object) -> str:
    src = store.ensure_source("locket", "system")
    return f"m:{store.add_memory(src, kind, text, created_at=at, covers_from=at, **kw)}"  # type: ignore[arg-type]


def test_index_and_query(store: Store, tmp_path: Path) -> None:
    budget = add(store, "conversation", "和老王讨论明年的经费")
    add(store, "summary", "周末去登山")
    sem = semantic(store, tmp_path)
    assert sem.status()["indexed"] == 0 and sem.status()["total"] == 2
    assert sem.index_pending() == 2
    assert sem.index_pending() == 0  # 已经都有向量
    hits = sem.query("budget")
    assert [f"m:{mid}" for mid, _ in hits] == [budget]  # 跨语言:budget 找到「经费」;不相关的低于阈值
    assert sem.status() | {"state": "ready", "indexed": 2, "total": 2} == sem.status()


def test_edit_and_delete_update_index(store: Store, tmp_path: Path) -> None:
    mid = add(store, "summary", "周末去登山")
    sem = semantic(store, tmp_path)
    sem.index_pending()
    store.update_memory(mid, "owner", "", text="和医生约了复诊")
    assert sem.status()["indexed"] == 0  # 修改后旧向量作废
    sem.index_pending()
    assert sem.query("health doctor")[0][0] == int(mid[2:])
    assert sem.query("hiking") == []
    store.delete([mid])
    assert sem.status()["total"] == 0 and sem.query("doctor") == []


def test_hybrid_search_in_service(store: Store, tmp_path: Path) -> None:
    budget = add(store, "conversation", "和老王讨论明年的经费", tags={"person": ["老王"]})
    add(store, "conversation", "budget 表格已经发出", at=T0 + timedelta(hours=1))
    hike = add(store, "summary", "周末去登山", at=T0 + timedelta(hours=2))
    src = store.ensure_source("mic", "mic")
    store.add_segment(src, None, T0, T0 + timedelta(seconds=3), "en", "the budget sentence")
    service = MemoryService(store, ZoneInfo("Asia/Shanghai"))
    assert [i["id"] for i in service.search_memory(ME, "预算")] == []  # 没有语义检索时只按原词
    sem = semantic(store, tmp_path)
    sem.index_pending()
    service.semantic = sem
    found = [i["text"] for i in service.search_memory(ME, "budget")]
    assert found[0] == "budget 表格已经发出"  # 关键词和语义都命中,排在最前
    assert set(found) == {"budget 表格已经发出", "和老王讨论明年的经费", "the budget sentence"}  # 转写原文只走关键词
    assert [i["id"] for i in service.search_memory(ME, "预算", person="老王")] == [budget]  # 筛选同样生效
    assert [i["id"] for i in service.search_memory(ME, "预算", kind="summary")] == []
    assert [i["id"] for i in service.search_memory(ME, "hiking", since="2026-12-01T13:00")] == []
    assert [i["id"] for i in service.search_memory(ME, "hiking")] == [hike]


def test_find_activity_uses_semantic(store: Store, tmp_path: Path) -> None:
    service = MemoryService(store, ZoneInfo("Asia/Shanghai"), now_fn=lambda: T0)
    service.log_activity(ME, "整理了明年的经费表")
    sem = semantic(store, tmp_path)
    sem.index_pending()
    service.semantic = sem
    assert [a["text"] for a in service.find_activity(ME, "budget")] == ["整理了明年的经费表"]


def test_not_ready_states(store: Store, tmp_path: Path) -> None:
    off = SemanticSearch(store, tmp_path, enabled=False, min_score=0.35, embedder=ConceptEmbedder(), presence=lambda r: True)
    assert off.status()["state"] == "off" and not off.ready() and off.query("budget") == []
    missing = semantic(store, tmp_path, present=False)
    assert missing.status()["state"] == "missing" and missing.index_pending() == 0


def test_download_runs_in_background(store: Store, tmp_path: Path) -> None:
    present = {"ok": False}
    release = threading.Event()

    def fake_download(root: Path, endpoint: str) -> None:
        assert endpoint == "https://hf-mirror.com"
        release.wait(5)
        present["ok"] = True

    sem = SemanticSearch(store, tmp_path, enabled=True, min_score=0.35, embedder=ConceptEmbedder(),
                         presence=lambda r: present["ok"], downloader=fake_download)  # fmt: skip
    sem.start_download("https://hf-mirror.com")
    assert sem.status()["state"] == "downloading"
    sem.start_download("https://hf-mirror.com")  # 正在下载时不重复开始
    release.set()
    sem.wait_download(5)
    assert sem.status()["state"] == "ready"


def test_download_error_is_reported(store: Store, tmp_path: Path) -> None:
    def broken(root: Path, endpoint: str) -> None:
        raise OSError("网络不通")

    sem = SemanticSearch(store, tmp_path, enabled=True, min_score=0.35, embedder=ConceptEmbedder(),
                         presence=lambda r: False, downloader=broken)  # fmt: skip
    sem.start_download("")
    sem.wait_download(5)
    assert sem.status()["state"] == "error" and "网络不通" in sem.status()["error"]


def test_search_config(tmp_path: Path) -> None:
    assert load_config(tmp_path / "none.toml").search.semantic is True
    (tmp_path / "locket.toml").write_text("[search]\nsemantic = false\nmin_score = 0.5\n", encoding="utf-8")
    cfg = load_config(tmp_path / "locket.toml")
    assert cfg.search.semantic is False and cfg.search.min_score == 0.5


def test_profile_is_not_indexed(store: Store, tmp_path: Path) -> None:
    add(store, "profile", "- 在做预算\n- 喜欢爬山")
    add(store, "summary", "周末去登山")
    sem = semantic(store, tmp_path)
    assert sem.index_pending() == 1 and sem.status()["total"] == 1
    assert len(sem.query("hiking")) == 1


def test_switch_off_during_inference(store: Store, tmp_path: Path, monkeypatch) -> None:
    add(store, "summary", "周末去登山")
    sem = semantic(store, tmp_path)
    encode = sem.embedder.embed

    def disable(texts):
        sem.configure(False, 0.35)
        return encode(texts)

    with monkeypatch.context() as patch:
        patch.setattr(sem.embedder, "embed", disable)
        assert sem.index_pending() == 0
    sem.configure(True, 0.35)
    assert sem.index_pending() == 1
    monkeypatch.setattr(sem.embedder, "embed", disable)
    assert sem.query("登山") == []


def test_scope_before_ranking_and_deep_pages(store, tmp_path):
    for i in range(65):
        add(store, "summary", f"经费 {i}", at=T0 + timedelta(days=1))
    target = add(store, "summary", "经费 登山", tags={"topic": ["旅行"]})
    sem = semantic(store, tmp_path)
    sem.index_pending()
    svc = MemoryService(store, ZoneInfo("UTC"), semantic=sem)
    assert [m["id"] for m in svc.search_memory(ME, "budget", topic="旅行")] == [target]
    assert [m["id"] for m in svc.search_memory(ME, "budget", until="2026-12-02")] == [target]
    assert not svc.search_memory(ME, "budget", topic="其他")
    src = store.ensure_source("project", "system")
    extra = store.add_memory(src, "summary", "登山 经费", created_at=T0)
    sem.index_pending()
    assert [m["id"] for m in svc.search_memory(ME, "budget", source="project")] == [f"m:{extra}"]
    store.delete([f"m:{extra}"])
    pages = [svc._search_page("budget", None, None, 20, ["summary"], offset=i) for i in range(0, 80, 20)]
    assert [more for _, more in pages] == [True, True, True, False]
    assert len({m.id for rows, _ in pages for m in rows}) == 66


def test_keyword_survives_invalid_or_busy_encoder(store, tmp_path, monkeypatch):
    mid = add(store, "summary", "budget")
    sem = semantic(store, tmp_path)
    sem.index_pending()
    svc = MemoryService(store, ZoneInfo("UTC"), semantic=sem)
    with sem._indexing:
        assert svc.search_memory(ME, "budget")[0]["id"] == mid
    monkeypatch.setattr(sem.embedder, "embed", lambda _: [[float("nan")]])
    assert svc.search_memory(ME, "budget")[0]["id"] == mid
    add(store, "summary", "more")
    with pytest.raises(ValueError):
        sem.index_pending()
    assert sem.status()["indexed"] == 1
