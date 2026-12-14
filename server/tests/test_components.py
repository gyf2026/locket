from dataclasses import replace
from datetime import timedelta
import base64
import os

import pytest
from fastapi.testclient import TestClient
from mcp import Client

from locket_server import features, model_routes
from locket_server.app import build_runtime, create_app
from locket_server.asr import FakeASR
from locket_server.ingest import AudioSegment
from locket_server.cli import build_parser
from locket_server.config import ConsentRequired, check_consent, load_config
from locket_server.features import Selection
from locket_server.inputs import Inputs, Metadata
from locket_server.llm import ChatReply, FakeChatClient, ToolCall
from locket_server.mcp_server import build_mcp
from locket_server.timeutil import utcnow
from locket_server.tts import FakeTTS


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    for k in list(os.environ):
        if k.startswith("LOCKET_"):
            monkeypatch.delenv(k)
    monkeypatch.chdir(tmp_path)
    path = tmp_path / "locket.toml"
    path.write_text('[features]\nscenes=["agent"]\n')
    return load_config(path)


def test_core_and_selection(cfg, monkeypatch):
    for target in ("build_asr", "build_labeler", "build_tts"):
        monkeypatch.setattr("locket_server.app." + target, lambda *a: pytest.fail("unexpected load"))
    rt = build_runtime(cfg)
    with TestClient(create_app(rt), base_url="http://localhost", client=("127.0.0.1", 1)) as client:
        assert rt.selected == frozenset()
        assert rt.ingest.pipeline._thread is None
        assert not rt.narration.loaded
        assert client.get("/api/admin/features").status_code == 200
        assert rt.summarizer and rt.semantic and rt.context_organizer
        assert not rt.ingest.pipeline.enabled
        assert client.post("/api/admin/narrate", json={"text": "hi"}, headers={"X-Locket-Admin": "1"}).status_code == 400
    chosen = Selection(("meetings", "conversation"), ("transcription",))
    assert chosen.resolve(cfg) == {"transcription", "devices"}
    assert replace(chosen, scenes=()).resolve(cfg) == {"transcription"}
    assert Selection(("library",)).resolve(cfg) == {"images"}
    assert Selection((), (), ("desktop",)).resolve(cfg) == {"tts"}


def test_desktop_narration_isolated_and_persistent(cfg):
    tts = FakeTTS()
    rt = build_runtime(cfg, tts=tts)
    headers = {"X-Locket-Admin": "1"}
    with TestClient(create_app(rt), base_url="http://localhost", client=("127.0.0.1", 1)) as c:
        def update(narrators):
            return c.post("/api/admin/features", json={"narrators": narrators}, headers=headers)
        assert update(["esp32:unknown"]).status_code == 400
        assert update(["desktop"]).status_code == 200
        assert not rt.narration.loaded and not rt.ingest.pipeline.enabled
        with pytest.raises(ValueError):
            rt.narration.synthesize("esp32:other", "不应播报")
        data = c.post("/api/admin/narrate", json={"text": "测试"}, headers=headers)
        assert base64.b64decode(data.json()["wav"])[:4] == b"RIFF"
        assert rt.narration.loaded and tts.texts == ["测试"]
        assert load_config().features.narrators == ("desktop",)
        assert update([]).status_code == 200 and not rt.narration.loaded
        assert not load_config().features.narrators
        assert c.post("/api/admin/narrate", json={"text": "停止"}, headers=headers).status_code == 400
        assert len(tts.texts) == 1


def test_audio_lifecycle_and_history(cfg):
    rt = build_runtime(cfg, asr=FakeASR(["hello"]))
    pipeline = rt.ingest.pipeline
    try:
        rt.apply(replace(cfg, features=Selection(("meetings",))))
        assert pipeline.enabled and pipeline._thread is None and not rt.narration.loaded
        start = utcnow()
        source = rt.store.ensure_source("file", "file")
        pipeline.submit(source, "file", AudioSegment(bytes(32000), start, start + timedelta(seconds=1)))
        assert pipeline.drain(2) and rt.store.search("hello")
        worker = pipeline._thread
        rt.apply(cfg)
        worker.join(2)
        assert not worker.is_alive() and not pipeline.enabled
        assert rt.store.search("hello")
        with pytest.raises(ValueError):
            pipeline.store_recording("mic", "123", b"00", start)
        rt.apply(replace(cfg, features=Selection(("meetings",))))
        assert pipeline.enabled
    finally:
        rt.ingest.shutdown()
        rt.store.close()


def test_model_routes_and_probe(cfg, monkeypatch):
    cfg.config_path.write_text('[routes.organize]\nbase_url="https://example.com/v1"\nmodel="m"\n')
    with pytest.raises(ConsentRequired):
        check_consent(load_config())
    cfg.config_path.write_text('[routes.organize]\nbase_url="http://localhost:1234/v1"\nmodel="other"\n')
    chat = FakeChatClient(["ok", '{"ok":true}', ChatReply(None, [ToolCall("1", "ping", {})])])
    rt = build_runtime(load_config(), chat=chat)
    try:
        assert rt.summarizer.chat is chat and not chat.requests
        assert rt.context_organizer.chat.model == "other"
        assert rt.context_organizer.chat is rt.work_organizer.chat
        assert set(model_routes.probe(chat).values()) == {"verified"}
        assert set(model_routes.probe(FakeChatClient([], fail=True)).values()) == {"unverified"}
    finally:
        rt.store.close()


def test_install_failure_keeps_config(cfg, monkeypatch):
    args = build_parser().parse_args(["features", "--install", "--scenes", "library"])
    monkeypatch.setattr(features, "install", lambda c, **kwargs: (_ for _ in ()).throw(ValueError("failed")))
    with pytest.raises(ValueError):
        args.func(args, cfg)
    assert load_config().features == cfg.features


async def test_stop_revokes_existing_image_session(cfg, tmp_path):
    rt = build_runtime(replace(cfg, features=Selection(("library",))))
    try:
        api = Inputs(rt.store, enabled=lambda: rt.enabled("images"))
        folder = tmp_path / "images"
        folder.mkdir()
        (folder / "a.jpg").write_bytes(b"\xff\xd8\xffsample")
        root = api.register(folder)
        p = rt.store.verify_token(rt.store.add_token("test", ["read"]))
        api.grant(root, p.token_id, ["summary"])
        api.scan(root)
        job = api.claim(Metadata.key)
        async with Client(build_mcp(rt.service, rt.store.verify_token, p)) as client:
            assert not (await client.call_tool("list_input_events", {})).is_error
            rt.apply(cfg)
            assert not api.finish(job, "late")
            assert (await client.call_tool("list_input_events", {})).is_error
            rt.apply(replace(cfg, features=Selection(("library",))))
            assert api.process()
    finally:
        rt.store.close()


def test_auto_directory_lifecycle_and_disabled_cli(cfg, tmp_path, capsys):
    import json
    auto = replace(cfg, features=Selection())
    rt = build_runtime(auto)
    def run(config, *args):
        parsed = build_parser().parse_args(list(args))
        parsed.func(parsed, config)
        return json.loads(capsys.readouterr().out)
    try:
        folder = tmp_path / "photos"
        folder.mkdir()
        (folder / "a.jpg").write_bytes(b"sample")
        root = run(auto, "inputs", "register", str(folder))["id"]
        assert rt.enabled("images")
        assert run(auto, "features")["components"]["images"]["selected"]
        with pytest.raises(ValueError, match="图片"):
            run(cfg, "inputs", "scan", root)
        assert not run(cfg, "inputs", "tasks")
        run(cfg, "inputs", "pause", root)
        rt.apply(auto)
        run(cfg, "inputs", "remove", root)
        assert not rt.enabled("images")
        assert not run(auto, "features")["components"]["images"]["selected"]
    finally:
        rt.store.close()


def test_running_service_observes_cli_disable(cfg, tmp_path):
    cfg.config_path.write_text('[features]\nscenes=["library"]\n')
    rt = build_runtime(load_config(cfg.config_path))
    try:
        api = Inputs(rt.store, enabled=lambda: rt.enabled("images"))
        root = api.register(tmp_path)
        assert rt.enabled("images")
        cfg.config_path.write_text('[features]\nscenes=["agent"]\n')
        assert not rt.enabled("images")
        with pytest.raises(ValueError, match="图片"):
            api.scan(root)
        api.enable(root, False)
        api.remove(root)
    finally:
        rt.store.close()
