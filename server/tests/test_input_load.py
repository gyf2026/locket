"""Opt-in contention check using synthetic images, transcripts, and a temporary database."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import os
from statistics import quantiles
import time

from fastapi.testclient import TestClient
import pytest

from locket_server.app import build_runtime, create_app
from locket_server.asr import FakeASR
from locket_server.config import load_config
from locket_server.inputs import Inputs
from locket_server.store import Store
from locket_server.timeutil import utcnow


@pytest.mark.slow
def test_concurrent_import(tmp_path, monkeypatch):
    from PIL import Image
    for key in list(os.environ):
        if key.startswith("LOCKET_"):
            monkeypatch.delenv(key)
    monkeypatch.chdir(tmp_path)
    config = tmp_path / "locket.toml"
    config.write_text('[features]\nscenes=["library","meetings"]\n[updates]\ncheck_enabled=false\n')
    cfg = load_config(config)
    folder = tmp_path / "photos"
    folder.mkdir()
    Image.new("RGB", (64, 64), "blue").save(folder / "0.jpg")
    data = (folder / "0.jpg").read_bytes()
    count = 2000
    for i in range(1, count):
        (folder / f"{i}.jpg").write_bytes(data)
    rt = build_runtime(cfg, asr=FakeASR([f"sample {i}" for i in range(120)]))
    store = rt.store
    root = Inputs(store).register(folder)
    user = store.verify_token(store.add_token("reader", ["read"]))
    store.add_memory(store.ensure_source("test", "system"), "summary", "budget")
    start = utcnow()

    def scan():
        from contextlib import closing
        with closing(Store(cfg.db_path, cfg.audio_dir)) as other:
            return Inputs(other).scan(root)

    with TestClient(create_app(rt), base_url="http://localhost", client=("127.0.0.1", 1)) as client:
        def exercise(first):
            samples = [[], [], []]
            for i in range(first, first + 40):
                before = time.monotonic()
                assert rt.ingest.pipeline.store_recording("desk", str(i), bytes(32000), start + timedelta(seconds=i))
                sent = time.monotonic()
                assert rt.service.search_memory(user, "budget")
                searched = time.monotonic()
                assert client.get("/api/admin/features").status_code == 200
                for group, elapsed in zip(samples, (sent-before, searched-sent, time.monotonic()-searched)):
                    group.append(elapsed * 1000)
                time.sleep(0.02)
            print("P95 ms (recording receipt, search, admin)", [round(quantiles(s, n=20)[-1], 2) for s in samples])
            assert rt.ingest.pipeline.drain(10)

        exercise(0)
        with ThreadPoolExecutor(1) as pool:
            future = pool.submit(scan)
            exercise(40)
            assert future.result() == {"files": count, "errors": 0}
        deadline = time.monotonic() + 90
        while not store._query("SELECT 1 FROM input_events LIMIT 1"):
            assert time.monotonic() < deadline
            time.sleep(0.05)
        assert store._query("SELECT COUNT(*) FROM input_events")[0][0] < count
        exercise(80)
        assert store._query("SELECT COUNT(*) FROM segments")[0][0] == 120
        while store._query("SELECT COUNT(*) FROM input_events")[0][0] < count:
            assert time.monotonic() < deadline
            time.sleep(0.1)
        assert store._query("SELECT COUNT(DISTINCT version) FROM input_events")[0][0] == count
        assert store._query("SELECT COUNT(*) FROM input_tasks WHERE state='done'")[0][0] == count
