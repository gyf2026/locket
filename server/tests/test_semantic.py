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


def _write_tiny_onnx_dir(directory: Path) -> bytes:
    from tokenizers import Tokenizer, models

    def field(n: int, payload: int | bytes) -> bytes:
        if isinstance(payload, int):
            return bytes([8 * n, payload])
        return bytes([8 * n + 2, len(payload)]) + payload

    def info(name: bytes, dtype: int) -> bytes:
        shape = field(1, field(2, b"batch")) + field(1, field(1, 1))
        return field(1, name) + field(2, field(1, field(1, dtype) + field(2, shape)))

    cast = field(1, b"input_ids") + field(2, b"y") + field(4, b"Cast")
    cast += field(5, field(1, b"to") + field(3, 1) + bytes([160, 1, 2]))
    graph = field(1, cast) + field(2, b"g") + field(11, info(b"input_ids", 7)) + field(12, info(b"y", 1))
    proto = field(1, 8) + field(7, graph) + field(8, field(2, 13))
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "model.onnx").write_bytes(proto)
    tok = Tokenizer(models.WordLevel({"[PAD]": 0, "[UNK]": 1}, unk_token="[UNK]"))
    tok.save(str(directory / "tokenizer.json"))
    return proto


def test_lazy_resource_single_flight_and_deferred_release() -> None:
    from concurrent.futures import ThreadPoolExecutor

    from locket_server.lifecycle import LazyResource, ResourceUnavailable

    created = 0
    closed: list[int] = []

    class Dummy:
        def __init__(self, idx: int) -> None:
            self.idx = idx

        def close(self) -> None:
            closed.append(self.idx)

    def make() -> Dummy:
        nonlocal created
        created += 1
        return Dummy(created)

    res: LazyResource[Dummy] = LazyResource(make)
    assert not res.loaded and res.current is None

    barrier = threading.Barrier(8)

    def worker() -> int:
        barrier.wait(timeout=5)
        with res.use() as inst:
            return inst.idx

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: worker(), range(8)))
    assert results == [1] * 8 and created == 1 and res.loaded

    entered = threading.Event()
    proceed = threading.Event()

    def inflight() -> None:
        with res.use() as inst:
            assert inst.idx == 1
            entered.set()
            assert proceed.wait(timeout=5)

    t = threading.Thread(target=inflight)
    t.start()
    assert entered.wait(timeout=5)
    res.configure(make, enabled=False)
    assert not res.loaded and closed == []  # 活跃使用者未退出前不释放实例
    with pytest.raises(ResourceUnavailable):
        res.acquire()
    proceed.set()
    t.join(timeout=5)
    assert closed == [1]

    res.configure(make, enabled=True)
    assert not res.loaded and created == 1
    with res.use() as inst:
        assert inst.idx == 2
    assert created == 2 and res.loaded
    res.release()
    assert not res.loaded and closed == [1, 2]


def test_default_and_custom_encoder_lazy_lifecycle(store: Store, tmp_path: Path, monkeypatch) -> None:
    from concurrent.futures import ThreadPoolExecutor

    import fastembed
    import onnxruntime as ort

    # 1) 默认编码器(FastEmbedder)初始化计数、并发首次查询、后台索引、停用释放、再启用重新加载
    fast_inits = 0
    fast_gate = threading.Event()
    fast_gate.set()

    class FakeTextEmbedding:
        def __init__(self, *args, **kwargs) -> None:
            nonlocal fast_inits
            fast_gate.wait(timeout=5)
            fast_inits += 1

        def embed(self, texts):
            return [np.array([1.0, 0.2], dtype=np.float32) for _ in texts]

    monkeypatch.setattr(fastembed, "TextEmbedding", FakeTextEmbedding)

    add(store, "summary", "周末去登山")
    default_sem = SemanticSearch(store, tmp_path / "embed", enabled=True, min_score=0.35, presence=lambda _: True)
    assert not default_sem.loaded
    assert default_sem.status()["state"] == "ready"
    assert fast_inits == 0

    assert default_sem.index_pending() == 1
    assert fast_inits == 1 and default_sem.loaded and default_sem.embedder._model is not None
    default_sem.configure(False, 0.35)
    assert not default_sem.loaded and default_sem.embedder._model is None and default_sem.status()["state"] == "off"
    default_sem.configure(True, 0.35)
    assert not default_sem.loaded and fast_inits == 1

    fast_gate.clear()
    barrier = threading.Barrier(6)

    def run_default_query() -> list[tuple[int, float]]:
        barrier.wait(timeout=5)
        return default_sem.query("登山")

    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = [pool.submit(run_default_query) for _ in range(6)]
        fast_gate.set()
        all_hits = [f.result(timeout=5) for f in futures]
    assert fast_inits == 2 and default_sem.loaded
    assert all(len(h) == 1 for h in all_hits)

    # 2) 自定义 model_dir：启动/status 不创建 InferenceSession，并发首次查询只加载一次，停用释放、再启用重载
    model_dir = tmp_path / "custom-onnx"
    _write_tiny_onnx_dir(model_dir)
    ort_inits = 0
    ort_gate = threading.Event()
    ort_gate.set()
    real_session = ort.InferenceSession

    def counting_session(*args, **kwargs):
        nonlocal ort_inits
        ort_gate.wait(timeout=5)
        ort_inits += 1
        return real_session(*args, **kwargs)

    monkeypatch.setattr(ort, "InferenceSession", counting_session)

    custom_sem = SemanticSearch(store, tmp_path / "embed", enabled=True, min_score=0.1, model_dir=str(model_dir))
    assert not custom_sem.loaded and ort_inits == 0
    status_before = custom_sem.status()
    assert status_before["state"] == "ready"
    assert status_before["model"].startswith("onnx:mean256-v1:")
    assert status_before["indexed"] == 0 and status_before["total"] == 1
    assert not custom_sem.loaded and ort_inits == 0

    assert custom_sem.index_pending() == 1
    assert ort_inits == 1 and custom_sem.loaded
    assert custom_sem.status()["indexed"] == 1

    custom_sem.configure(False, 0.1)
    assert not custom_sem.loaded and custom_sem.status()["state"] == "off"
    custom_sem.configure(True, 0.1)
    assert not custom_sem.loaded and ort_inits == 1

    ort_gate.clear()
    c_barrier = threading.Barrier(6)

    def run_custom_query() -> list[tuple[int, float]]:
        c_barrier.wait(timeout=5)
        return custom_sem.query("test")

    with ThreadPoolExecutor(max_workers=6) as pool:
        c_futures = [pool.submit(run_custom_query) for _ in range(6)]
        ort_gate.set()
        custom_hits = [f.result(timeout=5) for f in c_futures]
    assert ort_inits == 2 and custom_sem.loaded
    assert all(len(h) == 1 for h in custom_hits)


def test_bad_local_model_lazy_fallback_preserves_keyword_search(store: Store, tmp_path: Path) -> None:
    model_dir = tmp_path / "bad-onnx"
    _write_tiny_onnx_dir(model_dir)
    (model_dir / "model.onnx").write_bytes(b"bad")
    mid = add(store, "summary", "budget plan")

    sem = SemanticSearch(store, tmp_path / "embed", enabled=True, min_score=0.35, model_dir=str(model_dir))
    assert not sem.loaded
    assert sem.query("budget") == []
    st = sem.status()
    assert st["state"] == "error" and "error" in st and not sem.loaded

    svc = MemoryService(store, ZoneInfo("UTC"), semantic=sem)
    assert [item["id"] for item in svc.search_memory(ME, "budget")] == [mid]


def test_heavy_resources_loaded_and_release(tmp_path: Path) -> None:
    from locket_server.asr import LocalSenseVoiceASR, LocalWhisperASR
    from locket_server.narration import Narration
    from locket_server.speaker import SherpaEmbedder

    whisper = LocalWhisperASR("small", tmp_path, loader=lambda n, r: object())
    assert not whisper.loaded and whisper._model is None
    whisper._ensure_model()
    assert whisper.loaded and whisper._model is not None
    whisper.release()
    assert not whisper.loaded and whisper._model is None

    sv = LocalSenseVoiceASR(tmp_path)
    assert not sv.loaded and sv._model is None
    sv._resource.configure(lambda: object(), enabled=True)
    sv._ensure_model()
    assert sv.loaded and sv._model is not None
    sv.release()
    assert not sv.loaded and sv._model is None

    spk = SherpaEmbedder(tmp_path, "https://example.org/demo.onnx")
    assert not spk.loaded and spk._extractor is None
    spk._resource.configure(lambda: object(), enabled=True)
    spk._load()
    assert spk.loaded and spk._extractor is not None
    spk.release()
    assert not spk.loaded and spk._extractor is None

    released: list[str] = []

    class FakeNarrationEngine:
        def synthesize(self, text: str):
            return np.zeros(8, dtype=np.float32), 16000

        def close(self) -> None:
            released.append("closed")

    nar = Narration(FakeNarrationEngine, ["desktop"])
    assert not nar.loaded
    nar.synthesize("desktop", "你好")
    assert nar.loaded
    nar.configure(FakeNarrationEngine, [])
    assert not nar.loaded and released == ["closed"]


def test_foreground_query_during_background_index(store, tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from locket_server.embed import FastEmbedder

    started, finish = threading.Event(), threading.Event()
    opened, closed = [], []

    class Model:
        def __init__(self):
            opened.append(self)

        def embed(self, texts):
            if texts == ["new"]:
                started.set()
                assert finish.wait(5)
            return [[1.0, 0.0] for _ in texts]

        def close(self):
            closed.append(self)

    monkeypatch.setattr(FastEmbedder, "_create_model", lambda self: Model())
    sem = SemanticSearch(store, tmp_path, True, 0.5, presence=lambda _: True)
    add(store, "summary", "budget")
    assert sem.index_pending() == 1
    sem.release()
    add(store, "summary", "new")
    with ThreadPoolExecutor() as pool:
        index = pool.submit(sem.index_pending)
        try:
            assert started.wait(5)
            assert sem.query("budget")
            sem.configure(False, 0.5)
            assert len(opened) == 2 and closed == opened[:1]
        finally:
            finish.set()
        assert index.result() == 0
    assert closed == opened
