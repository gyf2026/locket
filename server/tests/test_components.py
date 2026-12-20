from dataclasses import replace
from datetime import timedelta
import base64
import builtins
import os
import sys

import numpy as np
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
from locket_server.inputs import (
    Finding,
    Inputs,
    Metadata,
    register_processor,
    registered_processors,
    unregister_processor,
)
from locket_server.llm import ChatReply, FakeChatClient, ToolCall
from locket_server.mcp_server import build_mcp
from locket_server.plugins import CapabilityPlugin, default_registry
from locket_server.speaker import SpeakerLabeler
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
    assert chosen.resolve(cfg) == {"transcription", "devices", "voiceprint"}
    assert chosen.resolve(replace(cfg, speaker=replace(cfg.speaker, enabled=False))) == {"transcription", "devices", "voiceprint"}
    assert replace(chosen, scenes=()).resolve(cfg) == {"transcription", "voiceprint"}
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
    # Cloud fallback without consent is rejected
    cfg.config_path.write_text(
        '[llm]\nbase_url="http://localhost:11434/v1"\nmodel="main-m"\n'
        '[llm.fallback]\nbase_url="https://fb.example.com/v1"\nmodel="fb-m"\n'
    )
    with pytest.raises(ConsentRequired):
        check_consent(load_config())
    cfg.config_path.write_text(
        '[routes.organize]\nbase_url="http://localhost:1234/v1"\nmodel="other"\n'
        '[routes.organize.fallback]\nbase_url="https://fb.example.com/v1"\nmodel="fb-other"\n'
    )
    with pytest.raises(ConsentRequired):
        check_consent(load_config())
    cfg.config_path.write_text(
        '[routes.organize]\nbase_url="http://localhost:1234/v1"\nmodel="other"\n'
        '[routes.organize.fallback]\nbase_url="http://localhost:1234/v1"\nmodel="other-fb"\n'
        '[routes.insights]\nbase_url="http://localhost:1234/v1"\nmodel="insight-m"\n'
        '[routes.ask]\nbase_url="http://localhost:1234/v1"\nmodel="ask-m"\n'
    )
    chat = FakeChatClient(["ok", '{"ok":true}', ChatReply(None, [ToolCall("1", "ping", {})])])
    rt = build_runtime(load_config(), chat=chat)
    try:
        assert rt.summarizer.chat is chat and not chat.requests
        assert rt.context_organizer.chat.model == "other"
        assert rt.context_organizer.chat.fallback.model == "other-fb"
        assert rt.context_organizer.chat is rt.work_organizer.chat
        assert rt.insights_chat.model == "insight-m"
        assert rt.ask_chat.model == "ask-m"
        desc = model_routes.describe(rt.cfg)
        assert desc["organize"]["fallback"]["configured"] is True
        assert desc["organize"]["fallback"]["model"] == "other-fb"
        assert desc["organize"]["fallback"]["same_endpoint"] is True
        assert desc["insights"]["shared"] is False and desc["insights"]["model"] == "insight-m"
        assert desc["insights"]["fallback"]["configured"] is False
        assert desc["ask"]["shared"] is False and desc["ask"]["model"] == "ask-m"
        assert desc["summary"]["shared"] is True
        assert set(model_routes.probe(chat).values()) == {"verified"}
        assert set(model_routes.probe(FakeChatClient([], fail=True)).values()) == {"unverified"}
        # Probe unwraps FallbackChatClient and never silently falls back
        from locket_server.llm import FallbackChatClient
        fb_good = FakeChatClient(["ok", '{"ok":true}', ChatReply(None, [ToolCall("1", "ping", {})])])
        wrapped = FallbackChatClient(FakeChatClient([], fail=True), fb_good)
        assert set(model_routes.probe(wrapped).values()) == {"unverified"}
        assert not fb_good.requests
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


def test_live_insights_cli_and_restart(cfg, capsys):
    import json

    rt = build_runtime(cfg)
    try:
        for flag, enabled in (("--no-insights", False), ("--insights", True)):
            args = build_parser().parse_args(["features", flag])
            assert args.func(args, load_config(cfg.config_path)) == 0
            status = json.loads(capsys.readouterr().out)
            assert status["insights"] == enabled and not status["restart_required"]
            assert rt.enabled("insights") == enabled and not rt.semantic.loaded
            assert not features.runtime_report(rt)["restart_required"]
            restarted = build_runtime(load_config(cfg.config_path))
            try:
                assert restarted.enabled("insights") == enabled
            finally:
                restarted.store.close()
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


def test_m1_pure_core_and_agent_skip_models_and_inference_libs(cfg, monkeypatch):
    cfg.config_path.write_text('[features]\nscenes=["agent"]\n[search]\nsemantic=false\n[xiaozhi]\nenabled=false\n')
    pure_cfg = load_config(cfg.config_path)
    blocked = ("faster_whisper", "sherpa_onnx", "fastembed", "sounddevice")
    real_import = builtins.__import__

    def guarded_import(name, globals=None, locals=None, fromlist=(), level=0):
        root = name.split(".", 1)[0]
        if root in blocked:
            raise AssertionError(f"unexpected inference import: {name}")
        return real_import(name, globals, locals, fromlist, level)

    for target in ("build_asr", "build_labeler", "build_tts"):
        monkeypatch.setattr("locket_server.app." + target, lambda *a: pytest.fail("unexpected model build"))
    monkeypatch.setattr(builtins, "__import__", guarded_import)

    rt = build_runtime(pure_cfg)
    with TestClient(create_app(rt), base_url="http://localhost", client=("127.0.0.1", 1)) as client:
        assert rt.selected == frozenset()
        assert not rt.ingest.pipeline.enabled
        assert rt.ingest.pipeline.labeler is None
        assert not rt.narration.loaded
        assert rt.hub is None
        assert getattr(rt.semantic.embedder, "_model", None) is None
        res = client.get("/api/admin/features")
        assert res.status_code == 200
        components = res.json()["components"]
        assert components["insights"]["state"] == "running"
        assert all(item["state"] == "off" for name, item in components.items() if name != "insights")


def test_m1_core_plus_semantic_status_lazy_and_keyword_fallback(cfg, monkeypatch):
    cfg.config_path.write_text('[features]\nscenes=["agent"]\n[search]\nsemantic=true\n')
    sem_cfg = load_config(cfg.config_path)
    embed_calls = 0

    class FailingEmbedder:
        name = "test-embedder"

        def embed(self, texts):
            nonlocal embed_calls
            embed_calls += 1
            raise RuntimeError("inference backend unavailable")

    rt = build_runtime(sem_cfg)
    rt.semantic.embedder = FailingEmbedder()
    rt.semantic._present = lambda _root: True

    try:
        report = features.runtime_report(rt, None)
        assert rt.enabled("semantic")
        assert report["components"]["semantic"]["enabled"] is True
        assert report["components"]["semantic"]["loaded"] is False
        assert embed_calls == 0
        for name in ("transcription", "mic", "devices", "voiceprint", "images", "tts"):
            assert not rt.enabled(name)
            assert report["components"][name]["state"] == "off"

        src = rt.store.ensure_source("agent", "agent")
        mid = rt.store.add_memory(src, "summary", "量子笔记：按需加载与关键词回退", created_at=utcnow())
        rt.store.put_vectors("test-embedder", [(mid, np.array([1.0, 0.0], dtype=np.float32).tobytes())])
        p = rt.store.verify_token(rt.store.add_token("reader", ["read"]))
        items = rt.service.search_memory(p, "量子笔记")
        assert len(items) == 1 and "量子笔记" in items[0]["text"]
        assert embed_calls == 1
    finally:
        rt.store.close()


def test_transcription_requires_voiceprint_even_via_mic(cfg, monkeypatch):
    class ReleaseASR(FakeASR):
        def __init__(self):
            super().__init__(["ok"])
            self.loaded = True
            self.released = False

        def release(self):
            self.released = True
            self.loaded = False

    class ReleaseEmbedder:
        model_name = "fake-voice"

        def __init__(self, path):
            self.path = path
            self.loaded = True
            self.released = False

        def release(self):
            self.released = True
            self.loaded = False

    voice_file = cfg.models_dir / "speaker.onnx"
    voice_file.parent.mkdir(parents=True, exist_ok=True)
    voice_file.write_bytes(b"stub")
    embedder = ReleaseEmbedder(voice_file)
    asr_instance = ReleaseASR()

    monkeypatch.setattr("locket_server.features.installed", lambda _cfg, _f, **_kw: True)
    monkeypatch.setattr("locket_server.app.build_labeler",
                        lambda c, store: SpeakerLabeler(store, embedder, c.speaker.threshold))

    cfg.config_path.write_text('[features]\nscenes=["agent"]\n[sources.mic]\nenabled=true\n[speaker]\nenabled=true\n')
    base = load_config(cfg.config_path)
    rt = build_runtime(base, asr=asr_instance)
    try:
        # 1) Transcription includes speaker processing without enabling capture
        rt.apply(replace(base, features=Selection((), ("transcription",))))
        assert rt.enabled("transcription") and not rt.enabled("mic") and rt.enabled("voiceprint")
        assert rt.ingest.pipeline.enabled and rt.ingest.pipeline.labeler is not None
        assert not rt.effective_mic().enabled

        # 2) Mic brings both dependencies
        rt.apply(replace(base, features=Selection((), ("mic",))))
        assert rt.enabled("transcription") and rt.enabled("mic") and rt.enabled("voiceprint")
        assert rt.effective_mic().enabled

        # 3) Voiceprint independently without transcription or mic
        rt.apply(replace(base, features=Selection((), ("voiceprint",))))
        assert not rt.enabled("transcription") and not rt.enabled("mic") and rt.enabled("voiceprint")
        assert not rt.ingest.pipeline.enabled and rt.ingest.pipeline.labeler is not None
        assert asr_instance.released is True

        # 4) Transcription + voiceprint, then drop both -> embedder released cleanly
        asr_instance.released = False
        rt.apply(replace(base, features=Selection((), ("transcription", "voiceprint"))))
        assert rt.enabled("transcription") and rt.enabled("voiceprint") and rt.ingest.pipeline.labeler is not None
        rt.apply(replace(base, features=Selection((), ("transcription",))))
        assert rt.enabled("voiceprint") and rt.ingest.pipeline.labeler is not None
        assert rt.enabled("transcription") and asr_instance.released is False
        rt.apply(replace(base, features=Selection((), ())))
        assert not rt.enabled("voiceprint") and rt.ingest.pipeline.labeler is None
        assert embedder.released is True
    finally:
        rt.ingest.shutdown()
        rt.store.close()


def test_m1_text_only_and_multi_narrator_channel_release(cfg):
    tts = FakeTTS()
    rt = build_runtime(cfg, tts=tts)
    released_calls = []
    orig_configure = rt.narration.configure

    class SpyNarration:
        def __init__(self, inner):
            self._inner = inner

        def __getattr__(self, name):
            return getattr(self._inner, name)

        def configure(self, factory, terminals):
            return orig_configure(factory, terminals)

        def release(self):
            released_calls.append(True)

    rt.narration = SpyNarration(rt.narration)
    try:
        # Text-only output: TTS stays unloaded and disabled
        assert not rt.enabled("tts") and not rt.narration.loaded
        with pytest.raises(ValueError):
            rt.narration.desktop("不应播报")

        # Single channel (desktop)
        rt.apply(replace(cfg, features=Selection(("agent",), (), ("desktop",))))
        assert rt.enabled("tts")
        assert base64.b64decode(rt.narration.desktop("单通道")["wav"])[:4] == b"RIFF"
        assert rt.narration.loaded
        with pytest.raises(ValueError):
            rt.narration.synthesize("esp32:dev1", "未授权通道")

        # Multi-channel (desktop + esp32:dev1)
        rt.apply(replace(cfg, features=Selection(("agent",), (), ("desktop", "esp32:dev1"))))
        assert rt.narration.synthesize("esp32:dev1", "多通道设备")[1] > 0
        assert rt.narration.desktop("多通道桌面")["wav"]

        # Remove desktop while keeping esp32:dev1
        rt.apply(replace(cfg, features=Selection(("agent",), (), ("esp32:dev1",))))
        assert rt.enabled("tts")
        with pytest.raises(ValueError):
            rt.narration.desktop("已关闭桌面")
        assert rt.narration.synthesize("esp32:dev1", "设备仍在")[1] > 0

        # Remove last channel -> TTS disabled, unloaded, release() invoked
        rt.apply(replace(cfg, features=Selection(("agent",), (), ())))
        assert not rt.enabled("tts") and not rt.narration.loaded
        assert released_calls == [True]
        with pytest.raises(ValueError):
            rt.narration.synthesize("esp32:dev1", "已全部关闭")
    finally:
        rt.store.close()


def test_m1_directory_inputs_custom_processor_registry(cfg, tmp_path):
    from locket_server import input_worker

    class CaptionTestProcessor:
        key = "test-caption:v1"

        def describe(self, data: bytes) -> Finding:
            return Finding(f"caption:{len(data)}", dimensions={"format": "JPEG"})

    register_processor(CaptionTestProcessor.key, CaptionTestProcessor)
    rt = build_runtime(replace(cfg, features=Selection(("library",))))
    try:
        assert Metadata.key in registered_processors()
        assert CaptionTestProcessor.key in registered_processors()

        api = Inputs(rt.store, enabled=lambda: rt.enabled("images"))
        folder = tmp_path / "assets"
        folder.mkdir()
        (folder / "photo.jpg").write_bytes(b"\xff\xd8\xffhello-image")
        root = api.register(folder)
        p = rt.store.verify_token(rt.store.add_token("reader", ["read"]))
        api.grant(root, p.token_id, ["summary"])
        api.scan(root, processor=CaptionTestProcessor.key)

        job = api.claim([CaptionTestProcessor.key])
        assert job is not None and job["processor"] == CaptionTestProcessor.key
        output = input_worker.run_job(job)
        result = output["result"]
        assert api.finish(job, Finding(**result))

        events = api.list_events(p)["items"]
        assert len(events) == 1
        assert events[0]["processor"] == CaptionTestProcessor.key
        assert events[0]["body"] == f"caption:{len(b'\xff\xd8\xffhello-image')}"

        with pytest.raises(ValueError, match="unregistered processor"):
            input_worker.run_job({"processor": "evil.pkg:BadProcessor", "relative": "photo.jpg", "digest": "0"})
    finally:
        unregister_processor(CaptionTestProcessor.key)
        rt.store.close()


def test_m1_organize_and_insights_plugin_isolation(cfg):
    cfg.config_path.write_text('[features]\nscenes=["agent"]\n[search]\nsemantic=false\n')
    isolated_cfg = load_config(cfg.config_path)
    # Unregistered plugin is rejected while core organizers & default insights toggle cleanly
    with pytest.raises(ValueError):
        Selection.parse({"scenes": ["agent"], "enabled": ["unregistered_plugin"], "narrators": []})
    base_rt = build_runtime(isolated_cfg)
    try:
        assert base_rt.enabled("insights")
        base_rt.insights_enabled = False
        assert not base_rt.enabled("insights")
        assert base_rt.summarizer and base_rt.context_organizer and base_rt.work_organizer
    finally:
        base_rt.store.close()

    # Registered plugin in isolated registry toggles independently of core & other plugins
    reg = default_registry().clone()
    events = {"apply": [], "shutdown": 0}
    reg.register(CapabilityPlugin(
        id="custom_insight",
        group="insight",
        requires=(),
        configured_fn=lambda _rt: True,
        loaded_fn=lambda rt: rt.enabled("custom_insight"),
        worker_fn=lambda rt: rt.enabled("custom_insight"),
        on_apply=lambda rt, _old, _new: events["apply"].append(rt.enabled("custom_insight")),
        on_shutdown=lambda _rt: events.__setitem__("shutdown", events["shutdown"] + 1),
    ))
    rt = build_runtime(isolated_cfg, registry=reg)
    with TestClient(create_app(rt), base_url="http://localhost", client=("127.0.0.1", 1)):
        assert not rt.enabled("custom_insight")
        report_off = features.runtime_report(rt)
        assert report_off["components"]["custom_insight"]["state"] == "off"

        sel = Selection.parse({"scenes": ["agent"], "enabled": ["custom_insight"], "narrators": []}, registry=reg)
        rt.apply(replace(isolated_cfg, features=sel))
        assert rt.enabled("custom_insight")
        report_on = features.runtime_report(rt)
        assert report_on["components"]["custom_insight"]["state"] == "running"
        for other in ("transcription", "mic", "devices", "voiceprint", "images", "tts", "semantic"):
            assert report_on["components"][other]["state"] == "off"

        rt.apply(isolated_cfg)
        assert not rt.enabled("custom_insight")
        assert features.runtime_report(rt)["components"]["custom_insight"]["state"] == "off"
        assert events["apply"] == [True, False]
    assert events["shutdown"] == 1
    assert events["shutdown"] == 1


def test_narration_keeps_live_channels_until_last_release():
    import threading
    from concurrent.futures import ThreadPoolExecutor
    from locket_server.narration import Narration

    started, finish = threading.Event(), threading.Event()
    opened, closed = [], []

    class Engine:
        def __init__(self):
            opened.append(self)

        def synthesize(self, text):
            started.set()
            assert finish.wait(5)
            return [0.1], 16000

        def close(self):
            closed.append(self)

    output = Narration(Engine, ["desktop", "esp32:test"])
    with ThreadPoolExecutor() as pool:
        job = pool.submit(output.synthesize, "desktop", "test")
        try:
            assert started.wait(5)
            output.configure(Engine, ["desktop"])
            assert output.loaded and not closed
        finally:
            finish.set()
        assert job.result()[1] == 16000
        output.configure(Engine, ["desktop", "esp32:test"])
        started.clear()
        finish.clear()
        job = pool.submit(output.synthesize, "esp32:test", "last")
        try:
            assert started.wait(5)
            output.configure(Engine, [])
            assert not output.loaded and not closed
        finally:
            finish.set()
        with pytest.raises(ValueError, match="设置已变化"):
            job.result()
    assert len(opened) == 1 and closed == opened


def test_component_switches_override_scene_defaults(cfg):
    rt = build_runtime(cfg)
    headers = {"X-Locket-Admin": "1"}
    url = "/api/admin/features"
    with TestClient(create_app(rt), base_url="http://localhost", client=("127.0.0.1", 1)) as client:
        changes = {"scenes": ["library", "meetings"], "disabled": ["images", "transcription"]}
        plan = client.post(url + "/prepare", json=changes, headers=headers).json()
        assert plan["selected"] == []
        assert load_config().features == cfg.features
        state = client.post(url, json=changes, headers=headers).json()
        assert state["disabled"] == changes["disabled"]
        assert not state["components"]["images"]["selected"]
        assert load_config().features.resolve(cfg) == set()
        assert client.post(url, json={"disabled": ["unknown"]}, headers=headers).status_code == 400
        assert Selection(("conversation",), disabled=("transcription",)).resolve(cfg) == {
            "devices", "transcription", "voiceprint"}
