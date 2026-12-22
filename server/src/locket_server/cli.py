"""命令行入口 locket。"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import logging
import os
import subprocess
import sys
from datetime import timedelta
from pathlib import Path

from .config import Config, ConsentRequired, in_container, load_config
from .connect import CLIENTS, _stdio_entry

log = logging.getLogger("locket")

SERVER_DIR = Path(__file__).resolve().parents[2]
EXAMPLE_CONFIG = SERVER_DIR / "locket.example.toml"


def _utf8_stdio() -> None:
    """Windows 控制台默认不是 UTF-8,中文会乱码。"""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure:
            reconfigure(encoding="utf-8", errors="replace")


LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"
LOG_FILE_BYTES = 5 * 1024 * 1024


def _logging(verbose: bool) -> None:
    # 日志一律写 stderr:stdio 模式的 MCP 用 stdout 传协议
    logging.basicConfig(level=logging.DEBUG if verbose else logging.INFO, format=LOG_FORMAT, stream=sys.stderr)
    for noisy in ("httpx", "httpcore", "faster_whisper", "mcp", "uvicorn.access"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


class _LogStream:
    """把 print 到 stderr 的启动提示也写进日志文件(后台运行时没有终端)。"""

    def __init__(self, logger: logging.Logger) -> None:
        self.logger = logger
        self._buf = ""

    def write(self, text: str) -> int:
        self._buf += text
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            if line.strip():
                self.logger.info(line)
        return len(text)

    def flush(self) -> None:
        if self._buf.strip():
            self.logger.info(self._buf)
        self._buf = ""

    def isatty(self) -> bool:
        return False


def _log_to_file(path: Path) -> None:
    """serve --log-file:日志写到文件,按 5MB 轮换,保留 3 份。"""
    from logging.handlers import RotatingFileHandler

    path.parent.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(path, maxBytes=LOG_FILE_BYTES, backupCount=3, encoding="utf-8")
    handler.setFormatter(logging.Formatter(LOG_FORMAT))
    root = logging.getLogger()
    for old in root.handlers[:]:
        root.removeHandler(old)  # 原来的处理器写 stderr,stderr 马上要改成写日志,不能形成循环
    root.addHandler(handler)
    if root.level == logging.NOTSET or root.level > logging.INFO:
        root.setLevel(logging.INFO)
    stream = _LogStream(logging.getLogger("locket.console"))
    sys.stderr = stream  # type: ignore[assignment]
    if sys.stdout is None:  # Windows 的 pythonw 没有标准输出
        sys.stdout = stream  # type: ignore[assignment]


# ---- init ----


def cmd_init(args: argparse.Namespace, cfg: Config) -> int:
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    target = cfg.config_path or (cfg.data_dir / "locket.toml" if in_container() else Path("locket.toml"))
    if target.exists():
        print(f"配置已存在: {target}")
    else:
        target.write_text(EXAMPLE_CONFIG.read_text(encoding="utf-8"), encoding="utf-8")
        print(f"已创建配置: {target}")
    print(f"数据目录: {cfg.data_dir}")
    print("下一步:")
    print("  locket serve                              # 启动,默认关闭电脑麦克风，可在管理后台按需开启")
    print("  打开 http://localhost:8765/               # 管理后台:配置记忆整理模型、令牌、设备")
    return 0


# ---- serve / ingest ----


def _local_sources(args: argparse.Namespace) -> list:  # noqa: ANN401 - 返回 AudioSource 列表
    """--source file 的文件来源。麦克风由 SourceManager 按配置管理。"""
    from .ingest import FileSource

    if args.source != "file":
        return []
    if not args.path:
        raise SystemExit("--source file 需要提供文件路径")
    return [FileSource(Path(args.path), realtime=args.realtime)]


def cmd_serve(args: argparse.Namespace, cfg: Config) -> int:
    from .ingest import SourceUnavailable

    if args.source == "mic" and in_container():
        print("错误: 容器中无法访问电脑麦克风。请改用设备(网络)输入或文件输入。", file=sys.stderr)
        return 2
    cfg, mic_off = _apply_source_choice(args.source, cfg)
    if in_container():
        mic_off = None  # build_runtime 会给出「容器中无法访问电脑麦克风」的说明
    try:
        sources = _local_sources(args)
    except SourceUnavailable as err:
        print(f"错误: {err}", file=sys.stderr)
        return 2
    if sys.platform == "win32":
        from .windows_install import register
        try:
            register()
        except OSError:
            log.warning("无法登记 Windows 卸载入口", exc_info=True)
    return _serve_loop(args, cfg, mic_off, sources)


def _restore_shortcut():
    try:
        from .desktop_launch import restore_after_update
        restore_after_update()
    except Exception:
        log.warning("无法补建 Locket 桌面入口", exc_info=True)


def _start_runtime(build, cfg, mic_off):
    import sqlite3
    import time
    for delay in (1, 3, None):
        try:
            return build(cfg, mic_disabled_reason=mic_off)
        except sqlite3.OperationalError as exc:
            if getattr(exc, "sqlite_errorcode", 0) & 255 not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                raise
            if delay is None:
                print("数据库仍被占用，请检查其它 Locket 进程后重启。", file=sys.stderr)
                return None
            print(f"数据库暂时被占用，{delay} 秒后重试启动。", file=sys.stderr)
            time.sleep(delay)


def _serve_loop(args: argparse.Namespace, cfg: Config, mic_off: str | None, sources: list) -> int:  # noqa: ANN401
    """运行 serve。管理后台请求重启时,在同一进程内重新加载配置、重建组件,再次监听。"""
    import threading

    import uvicorn

    from .app import build_runtime, create_app, startup_banner
    from .config import load_config
    from .settings import config_target

    _open_console_later(cfg.server.port, interactive=bool(sys.stderr and sys.stderr.isatty()), in_container=in_container(),
                        disabled=bool(getattr(args, "no_browser", False)))  # fmt: skip
    while True:
        rt = _start_runtime(build_runtime, cfg, mic_off)
        if rt is None:
            return 2
        for line in startup_banner(rt):
            print(line, file=sys.stderr)
        class ServiceServer(uvicorn.Server):
            async def startup(self, sockets=None):
                await super().startup(sockets)
                if self.started and rt.updater:
                    verified = rt.updater.verify_startup()
                    fd = os.environ.pop("LOCKET_UPDATE_READY_FD", None)
                    if fd is not None:
                        op = rt.updater.summary()["operation"]
                        with os.fdopen(int(fd), "wb") as ready:
                            if op.get("state") == "verified":
                                ready.write(op["operation_id"].encode())
                            else:
                                self.should_exit = True
                    if verified and sys.platform in ("darwin", "win32"):
                        threading.Thread(target=_restore_shortcut, daemon=True).start()

        server = ServiceServer(uvicorn.Config(
            create_app(rt, sources), host=cfg.server.host, port=cfg.server.port,
            log_level="warning", timeout_graceful_shutdown=25,
        ))  # fmt: skip
        # 先让接口把响应发出去,再让 uvicorn 优雅退出
        rt.restart_hook = lambda srv=server: threading.Timer(0.5, setattr, (srv, "should_exit", True)).start()
        server.run()
        if not server.started:
            print("服务启动未完成，请检查上方启动日志后重试。", file=sys.stderr)
            return 2
        if not rt.restart_requested:
            return 0
        if rt.restart_mode == "exit":
            return 0
        if rt.restart_mode == "process":
            print("正在完整重启服务进程…", file=sys.stderr)
            argv = [sys.executable, "-m", "locket_server", *sys.argv[1:]]
            if os.name == "nt":
                # pythonw has no console. Wait for the old process to release the
                # listener and pass working stdio handles to the replacement.
                from .updater import _spawn_windows_update_helper
                _spawn_windows_update_helper(os.getpid(), SERVER_DIR, False, argv)
                return 0
            if rt.updater:
                op = rt.updater.summary()["operation"]
                if op.get("state") == "restarting" and op.get("kind") in ("all", "core"):
                    return _guard_update(rt.updater, argv)
            os.execv(sys.executable, argv)
        print("正在重载服务…", file=sys.stderr)
        cfg, mic_off = _apply_source_choice(args.source, load_config(config_target(cfg)))
        if in_container():
            mic_off = None
        sources = []  # 文件来源只在第一轮处理一次


def _guard_update(updater, argv, *, timeout=120):
    """Keep the previous release in memory until the child binds and verifies its own operation."""
    import selectors
    import signal

    operation = updater.summary()["operation"]["operation_id"]
    reader, writer = os.pipe()
    child = None
    stopping = False

    def stop(signum, frame):
        nonlocal stopping
        stopping = True
        if child is not None:
            child.send_signal(signum)

    previous = {sig: signal.signal(sig, stop) for sig in (signal.SIGINT, signal.SIGTERM)}
    try:
        reason = "launch_failed"
        with os.fdopen(reader, "rb") as pipe:
            try:
                child = subprocess.Popen(argv, pass_fds=(writer,),
                                         env={**os.environ, "LOCKET_UPDATE_READY_FD": str(writer)})
            except OSError:
                log.exception("无法启动新版本")
            finally:
                os.close(writer)
            if child is not None:
                if stopping:
                    child.terminate()
                with selectors.DefaultSelector() as selector:
                    selector.register(pipe, selectors.EVENT_READ)
                    readable = selector.select(timeout)
                if readable and os.read(reader, 128) == operation.encode() and child.poll() is None:
                    # Preserve the launcher's PID and stop signals without keeping old models loaded.
                    relay = Path(__file__).with_name("_update_wait.py")
                    if relay.is_file():
                        try:
                            os.execv(sys.executable, [sys.executable, "-I", "-S", str(relay), str(child.pid)])
                        except OSError:
                            log.warning("未能释放旧进程，将继续转发停止信号")
                    return child.wait()
                reason = "startup_failed" if readable else "startup_timeout"
                if child.poll() is None:
                    child.terminate()
                    try:
                        child.wait(timeout=30)
                    except subprocess.TimeoutExpired:
                        child.kill()
                        child.wait()
        if stopping:
            return 0
        try:
            updater.recover_failed_start(reason)
        except Exception:
            log.exception("无法安全自动回退，请保留当前数据并检查 .locket-rollback 恢复点")
            return 2
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
    log.error("更新启动失败，已恢复程序文件，正在重新启动旧版本")
    try:
        os.execv(argv[0], argv)
    except OSError:
        log.exception("旧版本启动失败，请检查解释器与依赖并手动启动")
        return 2


def _service_ready(port: int) -> bool:
    import httpx

    try:
        return httpx.get(f"http://127.0.0.1:{port}/api/status", timeout=1).status_code == 200
    except httpx.HTTPError:
        return False


def _open_console_later(port: int, interactive: bool, in_container: bool, disabled: bool):  # noqa: ANN202
    """服务能响应后在浏览器打开管理后台。只在第一次启动时调用,服务内重启不会重复打开。"""
    import threading
    import time
    import webbrowser

    if disabled or in_container or not interactive:
        return None

    def wait_and_open() -> None:
        for _ in range(60):
            if _service_ready(port):
                webbrowser.open(f"http://localhost:{port}/")
                return
            time.sleep(0.5)

    thread = threading.Thread(target=wait_and_open, name="locket-open-console", daemon=True)
    thread.start()
    return thread


def _apply_source_choice(choice: str | None, cfg: Config) -> tuple[Config, str | None]:
    """--source 只影响本次运行,不改配置文件。返回 (配置, 本次不用麦克风的原因)。"""
    from dataclasses import replace

    if choice == "mic":
        return replace(cfg, mic=replace(cfg.mic, enabled=True)), None
    if choice == "network":
        return replace(cfg, network_enabled=True), "本次用 --source network 启动,不使用电脑麦克风"
    if choice == "file":
        from .features import file_config
        return file_config(cfg), "本次用 --source file 启动,不使用电脑麦克风"
    return cfg, None


def cmd_ingest(args: argparse.Namespace, cfg: Config) -> int:
    """一次性处理音频文件:切段、转写、入库,可选立即总结。不需要启动 serve。"""
    from .app import build_runtime
    from .ingest import FileSource, SourceUnavailable
    from .timeutil import utcnow

    try:
        source = FileSource(Path(args.path))
    except SourceUnavailable as err:
        print(f"错误: {err}", file=sys.stderr)
        return 2
    from .features import file_config
    rt = build_runtime(file_config(cfg))
    if not rt.enabled("transcription"):
        rt.store.close()
        raise ValueError("请先启用语音转写")
    before = rt.store.stats()["segments"]
    print(f"处理 {source.path.name},使用 {rt.ingest.pipeline.asr.describe()}…", file=sys.stderr)
    asyncio.run(rt.ingest.run_source(source))
    rt.ingest.shutdown(timeout_s=3600)
    added = rt.store.stats()["segments"] - before
    print(f"新增转写分段 {added} 条。")
    if args.summarize:
        rt.summarizer.settle = timedelta(0)
        n = rt.summarizer.run_summary(utcnow())
        print("未配置 LLM,跳过总结。" if n is None else f"新增摘要 {n} 条。")
    rt.store.close()
    return 0


# ---- mcp ----


def cmd_mcp(args: argparse.Namespace, cfg: Config) -> int:
    from .admin import AdminService, ConfigOnlyRuntime
    from .app import _SemanticEmbedder, build_semantic
    from .mcp_server import build_mcp
    from .service import MemoryService
    from .status import build_status
    from .store import Store

    token = os.environ.get("LOCKET_TOKEN", "")
    store = Store(cfg.db_path, cfg.audio_dir)
    principal = store.verify_token(token) if token else None
    if principal is None:
        print("错误: 需要有效的令牌。请在环境变量 LOCKET_TOKEN 中提供(locket token add 生成)。", file=sys.stderr)
        return 2
    service = MemoryService(store, cfg.tzinfo(), status_fn=lambda: build_status(store, cfg))
    from .features import LiveSelection
    service.feature_enabled = LiveSelection(cfg, store).enabled
    service.semantic = build_semantic(cfg, store)  # 只查询;下载模型和补索引由 serve 进程负责
    service.context.embedder = _SemanticEmbedder(service.semantic)
    admin = AdminService(store, ConfigOnlyRuntime(cfg))
    mcp = build_mcp(service, store.verify_token, admin=admin, stdio_token=token)
    log.info("MCP stdio 已启动,身份 %s,权限 %s", principal.name, ",".join(sorted(principal.scopes)))
    try:
        asyncio.run(mcp.run_stdio_async())
    finally:
        store.close()
    return 0


# ---- ask ----


def cmd_ask(args: argparse.Namespace, cfg: Config) -> int:
    from .agent import MemoryAgent
    from .llm import build_chat_client
    from .service import MemoryService
    from .status import build_status
    from .store import Principal, Store

    chat = build_chat_client(cfg)
    if chat is None:
        print("还没有配置 LLM。请先运行: locket llm setup", file=sys.stderr)
        return 2
    store = Store(cfg.db_path, cfg.audio_dir)
    service = MemoryService(store, cfg.tzinfo(), status_fn=lambda: build_status(store, cfg))
    from .features import LiveSelection
    service.feature_enabled = LiveSelection(cfg, store).enabled
    agent = MemoryAgent(service, Principal("locket-ask", frozenset({"read", "write", "delete", "owner"})), chat)  # 删除前会让用户确认
    try:
        if args.question:
            _ask_once(agent, " ".join(args.question))
        else:
            print("输入问题,空行退出。", file=sys.stderr)
            while question := input("> ").strip():
                _ask_once(agent, question)
    except (EOFError, KeyboardInterrupt):
        pass
    finally:
        store.close()
    return 0


def _ask_once(agent: object, question: str) -> None:
    from .agent import MemoryAgent

    assert isinstance(agent, MemoryAgent)
    result = agent.ask(question)
    print(result.answer)
    if result.pending_range:
        _confirm_range(agent, result.pending_range)
    if not result.pending_delete:
        return
    print(f"\n将删除以下 {len(result.pending_delete)} 条记忆:")
    for item in result.pending_delete:
        print(f"  [{item['id']}] {item['time'][:16].replace('T', ' ')} {item['source']}: {item['text'][:80]}")
    if input("确认删除? [y/N] ").strip().lower() in {"y", "yes"}:
        counts = agent.confirm_delete(result.pending_delete)
        print(f"已删除:转写 {counts['segments']} 条,其他记忆 {counts['memories']} 条。")
    else:
        print("已取消,没有删除。")


def _describe_counts(c: dict[str, int]) -> str:
    return f"转写 {c['segments']} 条、其他记忆 {c['memories']} 条、录音 {c.get('audio', 0)} 个"


def _confirm_range(agent: object, pending: dict) -> None:
    from .agent import MemoryAgent

    assert isinstance(agent, MemoryAgent)
    span = f"{pending['since'][:16].replace('T', ' ')} 到 {pending['until'][:16].replace('T', ' ')}"
    print(f"\n将处理 {span} 之间的{_describe_counts(pending['counts'])}。转写和记忆移入回收站，录音永久删除。")
    if input("确认删除? [y/N] ").strip().lower() in {"y", "yes"}:
        print("已删除:" + _describe_counts(agent.confirm_delete_range(pending)) + "。")
    else:
        print("已取消,没有删除。")


# ---- keep / forget ----

OWNER_NAME = "locket-cli"


def _owner_service(cfg: Config):  # noqa: ANN202 - 返回 (Store, MemoryService, Principal)
    from .service import MemoryService
    from .store import Principal, Store

    store = Store(cfg.db_path, cfg.audio_dir)
    return store, MemoryService(store, cfg.tzinfo()), Principal(OWNER_NAME, frozenset({"read", "write", "delete", "owner"}))


def cmd_keep(args: argparse.Namespace, cfg: Config) -> int:
    from .service import InvalidInput

    store, svc, owner = _owner_service(cfg)
    try:
        result = svc.keep_audio(owner, args.ids, keep=not args.off)
    except InvalidInput as err:
        print(f"错误: {err}", file=sys.stderr)
        return 2
    finally:
        store.close()
    n = next(iter(result.values()))
    print(f"已{'取消保存' if args.off else '保存'} {n} 段录音。" + ("(这些转写没有对应的录音,可能已被清理)" if n == 0 else ""))
    return 0


def cmd_forget(args: argparse.Namespace, cfg: Config) -> int:
    from .service import InvalidInput

    if bool(args.ids) == bool(args.since or args.until):
        print("错误: 提供记忆 id,或者同时提供 --since 和 --until,二选一。", file=sys.stderr)
        return 2
    store, svc, owner = _owner_service(cfg)
    try:
        if args.ids:
            items = svc.get_items(owner, args.ids)
            for item in items:
                print(f"  [{item['id']}] {item['time'][:16].replace('T', ' ')} {item['source']}: {item['text'][:80]}")
            prompt = f"将删除以上 {len(items)} 条"
        else:
            preview = svc.preview_delete_range(owner, args.since, args.until)
            prompt = (
                f"将处理 {preview['since'][:16]} 到 {preview['until'][:16]} 之间的"
                f"{_describe_counts(preview['counts'])}。转写和记忆移入回收站，录音永久删除。"
            )
        print(prompt)
        if not args.yes and input("确认删除? [y/N] ").strip().lower() not in {"y", "yes"}:
            print("已取消,没有删除。")
            return 1
        counts = svc.forget(owner, args.ids) if args.ids else svc.delete_range(owner, args.since, args.until)
        print("已删除:" + _describe_counts(counts) + "。")
        return 0
    except InvalidInput as err:
        print(f"错误: {err}", file=sys.stderr)
        return 2
    finally:
        store.close()


# ---- voice ----


def _record_or_load(args: argparse.Namespace, cfg: Config, prompt: str) -> bytes:
    from .ingest import AudioChunk, MicSource, load_pcm

    if args.file:
        return load_pcm(Path(args.file))
    mic = MicSource(cfg.mic.device)
    print(prompt.format(seconds=args.seconds))

    async def capture() -> bytes:
        chunks: list[bytes] = []
        events = mic.events()
        loop = asyncio.get_running_loop()
        deadline = loop.time() + args.seconds
        try:
            while loop.time() < deadline:
                event = await asyncio.wait_for(anext(events), timeout=max(0.1, deadline - loop.time() + 1))
                if isinstance(event, AudioChunk):
                    chunks.append(event.pcm)
        finally:
            await events.aclose()
        return b"".join(chunks)

    return asyncio.run(capture())


def cmd_voice(args: argparse.Namespace, cfg: Config) -> int:
    import numpy as np

    from .app import build_labeler
    from .ingest import SourceUnavailable
    from .speaker import (
        ME, EnrollError, SherpaEmbedder, SpeakerLabeler, add_voice_sample, enroll, save_voiceprint, score_windows,
    )
    from .store import Store

    store = Store(cfg.db_path, cfg.audio_dir)
    embedder = SherpaEmbedder(cfg.models_dir, cfg.speaker.model_url)
    try:
        if args.voice_command == "status":
            samples = store.voice_samples(ME)
            print(f"声纹: {'已录入 ' + str(len(samples)) + ' 份样本' if samples else '未录入'}")
            for x in samples:
                print(f"  #{x.id} {x.created_at[:19]} {x.label}")
            print(f"说话人标注: {'开启' if cfg.speaker.enabled else '关闭'},阈值 {cfg.speaker.threshold}")
            return 0
        if args.voice_command == "forget":
            print("已删除本人的声纹。未匹配的声音将按说话人编号标注。" if store.delete_voiceprint(ME) else "没有已录入的声纹。")
            return 0
        if args.voice_command == "enroll":
            pcm = _record_or_load(args, cfg, "请用平常的语气连续说话 {seconds:.0f} 秒(读一段文字也可以)…")
            vector = enroll(pcm, embedder)
            if args.add:
                add_voice_sample(store, vector, embedder.model_name, args.label or "")
                print(f"已增加一份声音样本,现在共 {len(store.voice_samples(ME))} 份。")
            else:
                save_voiceprint(store, vector, embedder.model_name)
                print("声纹已录入(替换了之前的全部样本),只保存在本机。之后的转写会标注「我」和「他人」。")
            print("建议再用 locket voice test 分别测一下自己和别人的声音,确认阈值合适。")
            return 0
        labeler = build_labeler(cfg, store) or SpeakerLabeler(store, embedder, cfg.speaker.threshold)
        vp = labeler.voiceprint()
        if vp is None:
            print("还没有录入声纹。请先运行: locket voice enroll", file=sys.stderr)
            return 2
        pcm = _record_or_load(args, cfg, "请说话 {seconds:.0f} 秒(可以让别人说,看看能否区分)…")
        scores = [w.score for w in score_windows(pcm, embedder, vp)]
        if not scores:
            print("没有检测到语音。")
            return 1
        mean = float(np.mean(scores))
        verdict = "我" if mean >= cfg.speaker.threshold else "他人"
        print(f"相似度:平均 {mean:.2f},最低 {min(scores):.2f},最高 {max(scores):.2f}(阈值 {cfg.speaker.threshold})")
        print(f"判断为:{verdict}")
        print("如果判断不对,在 locket.toml 的 [speaker] 里调整 threshold:自己的声音应高于阈值,别人的应低于阈值。")
        return 0
    except (EnrollError, SourceUnavailable) as err:
        print(f"错误: {err}", file=sys.stderr)
        return 2
    finally:
        store.close()


# ---- device ----


def cmd_device(args: argparse.Namespace, cfg: Config) -> int:
    from .store import Store

    store = Store(cfg.db_path, cfg.audio_dir)
    try:
        if args.device_command == "remove":
            ok = store.remove_device(args.name)
            print("已移除设备并吊销令牌。" if ok else "没有找到这个设备。")
            return 0 if ok else 1
        devices = store.list_devices()
        if not devices:
            print("还没有 ESP32 设备，请在控制台生成一次性配网地址。")
        for d in devices:
            state = "已配对" if d.approved else "等待确认"
            print(f"{d.name:18} {d.device_id}  {state}  最近 {(d.last_seen_at or '-')[:19]}")
        return 0
    finally:
        store.close()


# ---- token ----


def cmd_token(args: argparse.Namespace, cfg: Config) -> int:
    from .store import Store

    store = Store(cfg.db_path, cfg.audio_dir)
    try:
        if args.token_command == "add":
            return _token_add(store, cfg, args.name, args.scope)
        if args.token_command == "revoke":
            ok = store.revoke_token(args.name)
            print("已吊销。" if ok else "没有找到有效的同名令牌。")
            return 0 if ok else 1
        for t in store.list_tokens():
            state = "已吊销" if t.revoked_at else "有效"
            print(f"{t.name:20} {','.join(t.scopes):12} {state:6} 创建于 {t.created_at[:19]}")
        return 0
    finally:
        store.close()


def _token_add(store: object, cfg: Config, name: str, scope: str) -> int:
    from .store import Store

    assert isinstance(store, Store)
    try:
        token = store.add_token(name, [s.strip() for s in scope.split(",") if s.strip()], allow_owner=True)
    except ValueError as err:
        print(f"错误: {err}", file=sys.stderr)
        return 2
    print(f"令牌 {name}({scope}),只显示这一次,请妥善保存:\n\n  {token}\n")
    stdio = {"mcpServers": {"locket": _stdio_entry(token, SERVER_DIR)}}
    print("本机 Agent(stdio)的 MCP 配置示例:")
    print(json.dumps(stdio, ensure_ascii=False, indent=2))
    print(f"\n远程或容器(HTTP): http://<主机>:{cfg.server.port}/mcp,请求头 Authorization: Bearer <令牌>")
    return 0


# ---- connect(需求 25.6) ----


def cmd_connect(args: argparse.Namespace, cfg: Config) -> int:
    """以本人身份管理接入。Docker 里:docker compose exec locket locket connect add kiro --via tailscale"""
    from .admin import OWNER, AdminService, ConfigOnlyRuntime
    from .service import InvalidInput, PermissionDenied
    from .store import Store

    store = Store(cfg.db_path, cfg.audio_dir)
    admin = AdminService(store, ConfigOnlyRuntime(cfg))
    try:
        cmd = args.connect_command
        if cmd == "list":
            _print_connections(admin.list_connections(OWNER))
            return 0
        if cmd == "options":
            for o in admin.connection_options(OWNER)["options"]:
                print(f"{o['via']:10} " + (o["url"] if o["available"] else "不可用:" + o["reason"]))
            return 0
        if cmd == "revoke":
            admin.revoke_connection(OWNER, args.name)
            print(f"已吊销 {args.name}。")
            return 0
        if cmd == "add":
            from .permissions import MANAGER_SCOPES
            scopes = (sorted(MANAGER_SCOPES) if args.manager else
                      [s.strip() for s in args.scope.split(",") if s.strip()])
            info = admin.create_connection(OWNER, args.client, scopes, args.via, args.name, confirm=args.yes)
        else:
            info = admin.rotate_connection(OWNER, args.name, args.via)
        if args.json:
            print(json.dumps({k: v for k, v in info.items() if k != "clients"}, ensure_ascii=False, indent=2))
        else:
            _print_connection(info)
        return 0
    except (InvalidInput, PermissionDenied) as err:
        print(f"错误: {err}", file=sys.stderr)
        return 2
    finally:
        store.close()


def cmd_oauth(args: argparse.Namespace, cfg: Config) -> int:
    """以本人身份管理 OAuth MCP 客户端。Docker 里:docker compose exec locket locket oauth ..."""
    from .admin import OWNER, AdminService, ConfigOnlyRuntime
    from .service import InvalidInput, PermissionDenied
    from .store import Store

    store = Store(cfg.db_path, cfg.audio_dir)
    admin = AdminService(store, ConfigOnlyRuntime(cfg))
    try:
        cmd = args.oauth_command
        if cmd == "list":
            res = admin.list_oauth_clients(OWNER)
            if args.json:
                print(json.dumps(res, ensure_ascii=False, indent=2))
            elif not res["items"]:
                print("暂无已登记的 OAuth MCP 客户端。")
            else:
                for item in res["items"]:
                    uris = ", ".join(item["redirect_uris"])
                    print(
                        f"{item['client_id']}  {item['client_name']}  [{item['source']}]"
                        f"  active={item['active_tokens']}  redirects={uris}"
                    )
            return 0
        if cmd == "add":
            res = admin.create_oauth_client(OWNER, args.name, list(args.redirect_uri))
            if args.json:
                print(json.dumps(res, ensure_ascii=False, indent=2))
            else:
                print(f"已创建 OAuth 客户端 {res['client_name']} (密钥仅显示这一次,请妥善保存):")
                print(f"  client_id:     {res['client_id']}")
                print(f"  client_secret: {res['client_secret']}")
                print(f"  redirect_uris: {', '.join(res['redirect_uris'])}")
            return 0
        res = admin.delete_oauth_client(OWNER, args.client_id)
        if args.json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            print(f"已删除 OAuth 客户端 {args.client_id} 并吊销其令牌。")
        return 0
    except (InvalidInput, PermissionDenied) as err:
        print(f"错误: {err}", file=sys.stderr)
        return 2
    finally:
        store.close()


def _print_connections(items: list[dict]) -> None:  # type: ignore[type-arg]
    for c in items:
        state = "已吊销" if c["revoked"] else "有效"
        print(f"{c['name']:20} {c['client'] or '-':12} {c['via'] or '-':10} {','.join(c['scopes']):24} {state}")


def _print_connection(info: dict) -> None:  # type: ignore[type-arg]
    from .i18n import lang, tr

    setup = info["setup"]
    scopes = ",".join(info["scopes"])
    print(tr(f"接入 {info['name']}({info['client']},{info['via']},权限 {scopes})",
             f"Connection {info['name']} ({info['client']}, {info['via']}, scopes {scopes})"))  # fmt: skip
    print(tr("地址: ", "URL: ") + info["url"])
    print(tr("令牌(只显示这一次): ", "Token (shown only once): ") + info["token"] + "\n")
    for note in info["notes"]:
        print(tr("注意: ", "Note: ") + note)
    labels = {
        "link": ("安装链接", "Install link"), "command": ("在终端运行", "Run in a terminal"),
        "env_posix": ("先设置环境变量(macOS/Linux)", "Set the environment variable first (macOS/Linux)"),
        "env_windows": ("先设置环境变量(Windows)", "Set the environment variable first (Windows)"),
        "path": ("配置文件位置", "Config file"), "json": ("MCP 配置(HTTP)", "MCP config (HTTP)"),
        "stdio": ("MCP 配置(stdio)", "MCP config (stdio)"),
    }  # fmt: skip
    for key in ("env_posix", "env_windows", "command", "link", "path", "json", "stdio"):
        if setup.get(key):
            print(tr(*labels[key]) + ":\n" + setup[key] + "\n")
    print(tr("推荐提示词(粘贴到 Agent 的规则或系统提示词里):", "Suggested prompt (paste it into the agent's rules or system prompt):") + "\n")
    print(info["prompt"]["en" if lang() == "en" else "zh"])


# ---- service ----




def cmd_service(args: argparse.Namespace, cfg: Config) -> int:
    from .autostart import AutostartError, current
    from .i18n import tr

    auto = current(cfg.server.port, cfg.data_dir)
    if auto is None:
        print(tr("这个环境不支持开机自动运行(容器里请用 Docker 的重启策略)。",
                 "Autostart isn't available here (in a container, use Docker's restart policy)."), file=sys.stderr)  # fmt: skip
        return 2
    try:
        if args.action == "install":
            auto.install()
            print(tr("已设为登录后自动运行。日志: ", "Locket will start when you log in. Log: ") + str(auto.log_file))
            print(tr("手动启动后台服务可运行 locket service start。",
                     "To start the background service manually, run locket service start."))  # fmt: skip
        elif args.action == "uninstall":
            auto.uninstall()
            print(tr("已取消开机自动运行,后台服务已停止。", "Autostart removed and the background service stopped."))
        elif args.action == "start":
            auto.start()
            print(tr("后台服务已启动: ", "Background service started: ") + f"http://localhost:{cfg.server.port}/")
        elif args.action == "stop":
            auto.stop()
            print(tr("后台服务已停止。登录后仍会自动运行,要取消请用 uninstall。",
                     "Background service stopped. It still starts at login; use uninstall to remove it."))  # fmt: skip
        else:
            print(json.dumps(auto.status(), ensure_ascii=False, indent=2))
    except AutostartError as err:
        print(tr("错误: ", "Error: ") + str(err), file=sys.stderr)
        return 1
    return 0


# ---- profile / backup / status ----


def cmd_profile(args: argparse.Namespace, cfg: Config) -> int:
    from .model_routes import client
    from .store import Store
    from .summarize import Summarizer
    from .timeutil import utcnow

    chat = client(cfg, "summary")
    if chat is None:
        print("还没有配置 LLM。请先运行: locket llm setup", file=sys.stderr)
        return 2
    store = Store(cfg.db_path, cfg.audio_dir)
    try:
        now = utcnow()
        s = Summarizer(store, chat, cfg.tzinfo(), settle=timedelta(0), vocabulary=cfg.summary_vocabulary)
        s.run_summary(now)
        n = s.run_profile(now, day=now.astimezone(cfg.tzinfo()).date())
        latest = store.memories(kinds=["profile"], limit=1, source_kind="system")
        print(latest[0].text if n and latest else "今天还没有可以提炼的摘要。")
        return 0
    finally:
        store.close()


def cmd_backup(args: argparse.Namespace, cfg: Config) -> int:
    from .store import Store
    from .timeutil import file_stamp, utcnow

    dest = Path(args.path) if args.path else cfg.backups_dir / f"locket-{file_stamp(utcnow())}.sqlite3"
    store = Store(cfg.db_path, cfg.audio_dir)
    try:
        print(f"已备份到 {store.backup(dest)}")
    finally:
        store.close()
    return 0


def cmd_access(args: argparse.Namespace, cfg: Config) -> int:
    """控制台访问密码(WP10a):locket access set-password。"""
    from .config import hash_password
    from .settings import config_target, patch_config

    if args.access_command != "set-password":
        return 2
    password = args.password
    if not password:
        import getpass

        password = getpass.getpass("新的控制台密码(至少 6 位): ")
        confirm = getpass.getpass("再次输入确认: ")
        if password != confirm:
            print("两次输入不一致,未修改。", file=sys.stderr)
            return 2
    if len(password) < 6:
        print("密码至少 6 个字符。", file=sys.stderr)
        return 2
    path = config_target(cfg)
    try:
        patch_config(path, {"access.password_hash": hash_password(password)})
    except Exception as err:  # noqa: BLE001
        print(f"写入控制台密码失败: {type(err).__name__}: {err}", file=sys.stderr)
        return 2
    print("已设置控制台访问密码。之后访问管理后台需要先登录(本机也需密码)。")
    return 0


def cmd_db(args: argparse.Namespace, cfg: Config) -> int:
    """记忆数据库加密(WP10b):locket db encrypt / status。"""
    import json as _json

    from . import db_crypto

    if args.db_command == "status":
        print(_json.dumps(db_crypto.status(cfg.data_dir), ensure_ascii=False, indent=2))
        return 0
    if args.db_command != "encrypt":
        return 2
    result = db_crypto.encrypt_database(cfg.db_path, cfg.data_dir, cfg.backups_dir)
    print(_json.dumps(result, ensure_ascii=False, indent=2))
    if not result.get("ok"):
        print(
            "提示:记忆数据库加密未启用(常见于离线环境)。其它功能不受影响;"
            "安装 sqlcipher3-binary 后可再次运行 `locket db encrypt`。",
            file=sys.stderr,
        )
    return 0


def cmd_context(args: argparse.Namespace, cfg: Config) -> int:
    from .store import Store

    if args.context_command == "reset":
        if not args.yes:
            answer = input("确认清空所有上下文表(ctx_*,将先自动备份)? [y/N] ").strip().lower()
            if answer not in {"y", "yes"}:
                print("已取消。")
                return 0
        store = Store(cfg.db_path, cfg.audio_dir)
        try:
            backup_path = store.reset_context_tables()
            print(f"已备份到 {backup_path} 并重置上下文表。")
            return 0
        finally:
            store.close()
    return 2


def cmd_restore_backup(args: argparse.Namespace) -> int:
    from .recovery import restore_snapshot

    if not args.restore or not args.into or args.path:
        print("用法: locket backup --restore <备份文件> --into <新数据目录>", file=sys.stderr)
        return 2
    try:
        path = restore_snapshot(Path(args.restore), Path(args.into))
    except (ValueError, OSError) as err:
        print(f"恢复失败: {err}", file=sys.stderr)
        return 2
    print(f"已恢复数据库到 {path}")
    print("启动服务时把 LOCKET_DATA_DIR 设为恢复目录。SQLite 快照包含转写、记忆和项目数据，原始录音和服务配置需另行迁移。")
    return 0


def cmd_status(args: argparse.Namespace, cfg: Config) -> int:
    from .status import build_status
    from .store import Store

    store = Store(cfg.db_path, cfg.audio_dir)
    try:
        s = build_status(store, cfg)
    finally:
        store.close()
    if args.json:
        print(json.dumps(s, ensure_ascii=False, indent=2))
        return 0
    mode = {"local": "本地", "cloud": "云端", "off": "未启用"}
    print(f"服务: {'运行中' if s['serve']['running'] else '未运行'}")
    print(f"语音识别: {mode[s['privacy']['asr']['mode']]} ({s['privacy']['asr']['detail']})")
    print(f"总结模型: {mode[s['privacy']['llm']['mode']]} ({s['privacy']['llm']['detail']})")
    for src in s["sources"]:
        modes = {"paused": "暂停收音", "speaking": "回答中"}
        state = "离线" if not src["online"] else "静音" if src["muted"] else modes.get(src.get("mode") or "", "聆听中")
        print(f"来源 {src['name']}: {state}")
    c = s["counts"]
    print(f"记忆: 转写 {c['segments']},摘要 {c['summaries']},观察 {c['observations']},画像 {c['profiles']}")
    print(f"录音: {s['audio']['files']} 个,保留 {s['audio']['retention_hours']} 小时")
    if retryable := s["pipeline"]["retryable"]:
        print(f"转写失败: {retryable} 段，可在控制台概览查看并重试")
    if s["organize_health"].get("error"):
        print("上次记忆整理失败，可在控制台检查整理状态并重试")
    for alert in s.get("health", {}).get("alerts", []):
        print(f"提醒 #{alert['id']} {alert['code']} · {alert['impact']}")
    if s["storage"]["warning"]:
        print("警告: " + s["storage"]["warning"])
    return 0


def cmd_doctor(args: argparse.Namespace, cfg: Config) -> int:
    from .doctor import run_doctor
    from .store import Store

    store = Store(cfg.db_path, cfg.audio_dir)
    try:
        report = run_doctor(cfg, store, full=getattr(args, "full", False), probe_llm=bool(getattr(args, "probe", False)), probe_tailscale=bool(getattr(args, "probe", False)))
    finally:
        store.close()
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report["ok"] else 1
    icons = {"ok": "[OK]", "warn": "[WARN]", "error": "[ERR]", "info": "[INFO]"}
    for item in report["checks"]:
        tag = icons.get(item["status"], "[?]")
        print(f"{tag:6} {item['name']}: {item['summary']}")
        if item.get("detail"):
            print(f"       -> {item['detail']}")
    s = report["summary"]
    print(f"\n体检结果: {s['ok']} 正常, {s['warn']} 警告, {s['error']} 错误, {s['info']} 提示")
    return 0 if report["ok"] else 1


def cmd_demo(args: argparse.Namespace, cfg: Config) -> int:
    from .demo import run_demo

    return run_demo(
        file=Path(args.file) if args.file else None,
        mic_seconds=args.mic,
        query=args.query,
        data_dir=Path(args.data_dir) if args.data_dir else None,
    )


def cmd_llm_setup(args: argparse.Namespace, cfg: Config) -> int:
    from .llm_setup import run_setup

    config_path = Path(args.config) if args.config else (cfg.config_path or Path("locket.toml"))
    return run_setup(
        ask=input,
        ask_secret=getpass.getpass,
        say=print,
        config_path=config_path,
        env_path=config_path.parent / ".env",
        target=args.model,
    )


# ---- 参数 ----


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="locket", description="Locket:给所有 Agent 共用的本地记忆中心")
    parser.add_argument("-v", "--verbose", action="store_true", help="输出调试日志(不含转写内容)")
    sub = parser.add_subparsers(dest="command", required=True)

    from . import dimension_inference, features, input_cli, local_models, model_routes
    features.configure(sub)
    model_routes.configure(sub)
    dimension_inference.configure(sub)
    input_cli.configure(sub)
    prepare = sub.add_parser("prepare-search", help="为本地 ONNX 模型预建索引，不改变运行配置")
    prepare.add_argument("directory", type=Path)
    prepare.set_defaults(func=local_models.prepare_search)
    sub.add_parser("init", help="创建配置文件和数据目录").set_defaults(func=cmd_init)

    serve = sub.add_parser("serve", help="启动服务:音频接入、整理、管理后台、MCP HTTP;启动后自动打开管理后台")
    serve.add_argument("--source", choices=["mic", "network", "file"], help="覆盖配置中的音频来源")
    serve.add_argument("path", nargs="?", help="--source file 时的音频文件")
    serve.add_argument("--realtime", action="store_true", help="按实际时长回放文件(演示用)")
    serve.add_argument("--no-browser", action="store_true", help="启动后不自动打开管理后台")
    serve.add_argument("--log-file", help="日志写到这个文件(后台运行时使用)")
    serve.set_defaults(func=cmd_serve)

    connect = sub.add_parser("connect", help="给其他 Agent 接入 Locket:生成令牌、配置和推荐提示词").add_subparsers(
        dest="connect_command", required=True)  # fmt: skip
    cadd = connect.add_parser("add", help="创建一份接入")
    cadd.add_argument("client", choices=list(CLIENTS))
    cadd.add_argument("--name", default="", help="名称,默认用客户端名")
    grants = cadd.add_mutually_exclusive_group()
    grants.add_argument("--scope", default="read,write", help="明确列出权限，默认 read,write")
    grants.add_argument("--manager", action="store_true", help="全部可委派权限，含敏感信息和跨来源删除，不含 owner")
    cadd.add_argument("--via", default="local", choices=["local", "lan", "tailscale", "public", "custom"], help="接入方式")
    cadd.add_argument("--yes", action="store_true", help="公网接入带管理权限时确认风险")
    crot = connect.add_parser("rotate", help="重新获取接入信息:生成新令牌,旧令牌立即失效")
    crot.add_argument("name")
    crot.add_argument("--via", choices=["local", "lan", "tailscale", "public", "custom"])
    crev = connect.add_parser("revoke", help="吊销一份接入")
    crev.add_argument("name")
    connect.add_parser("list", help="列出全部接入")
    connect.add_parser("options", help="查看四种接入方式是否可用")
    for cp in (cadd, crot):
        cp.add_argument("--json", action="store_true", help="以 JSON 输出(给脚本或 Agent 用)")
    for cp in connect.choices.values():
        cp.set_defaults(func=cmd_connect)

    oauth = sub.add_parser("oauth", help="管理远程 OAuth MCP 客户端（如 Gemini / Claude 网页版）").add_subparsers(
        dest="oauth_command", required=True)  # fmt: skip
    oadd = oauth.add_parser("add", help="手动创建 OAuth 客户端凭据")
    oadd.add_argument("name", help="客户端名称，如 Gemini")
    oadd.add_argument("--redirect-uri", action="append", required=True, help="回调 URI，可重复指定")
    odel = oauth.add_parser("delete", help="删除 OAuth 客户端并吊销其令牌")
    odel.add_argument("client_id")
    oauth.add_parser("list", help="列出已登记的 OAuth 客户端")
    for op in oauth.choices.values():
        op.add_argument("--json", action="store_true", help="以 JSON 输出(给脚本或 Agent 用)")
        op.set_defaults(func=cmd_oauth)

    service = sub.add_parser("service", help="开机自动运行:install、uninstall、start、stop、status")
    service.add_argument("action", choices=["install", "uninstall", "start", "stop", "status"])
    service.set_defaults(func=cmd_service)

    ingest = sub.add_parser("ingest", help="一次性处理一个音频文件")
    ingest.add_argument("path")
    ingest.add_argument("--summarize", action="store_true", help="处理完立即总结")
    ingest.set_defaults(func=cmd_ingest)

    sub.add_parser("mcp", help="以 stdio 模式运行 MCP(令牌来自 LOCKET_TOKEN)").set_defaults(func=cmd_mcp)

    ask = sub.add_parser("ask", help="用自然语言检索或删除记忆")
    ask.add_argument("question", nargs="*")
    ask.set_defaults(func=cmd_ask)

    token = sub.add_parser("token", help="管理 Agent 和设备的令牌").add_subparsers(dest="token_command", required=True)
    add = token.add_parser("add")
    add.add_argument("name")
    add.add_argument("--scope", default="read", help="read、write、admin 的组合,例如 read,write;owner 是你本人,用于从 Docker 宿主机或其他设备登录管理后台")
    token.add_parser("list")
    revoke = token.add_parser("revoke")
    revoke.add_argument("name")
    for p in (add, revoke, token.choices["list"]):
        p.set_defaults(func=cmd_token)

    access = sub.add_parser("access", help="控制台访问密码").add_subparsers(dest="access_command", required=True)
    asp = access.add_parser("set-password", help="设置或重置控制台访问密码(本机也需密码登录)")
    asp.add_argument("--password", help="直接提供密码(默认交互输入)")
    asp.set_defaults(func=cmd_access)

    db = sub.add_parser("db", help="记忆数据库加密(SQLCipher)").add_subparsers(dest="db_command", required=True)
    db.add_parser("encrypt", help="迁移为加密库(需安装 sqlcipher3-binary)").set_defaults(func=cmd_db)
    db.add_parser("status", help="查看加密能力与密钥状态").set_defaults(func=cmd_db)

    keep = sub.add_parser("keep", help="保存转写对应的录音,不受 24 小时自动删除影响")
    keep.add_argument("ids", nargs="+", help="转写 id,例如 s:12")
    keep.add_argument("--off", action="store_true", help="取消保存")
    keep.set_defaults(func=cmd_keep)

    forget = sub.add_parser("forget", help="按 id 或时间范围删除记忆(执行前确认)")
    forget.add_argument("ids", nargs="*", help="记忆 id,例如 s:12 m:3")
    forget.add_argument("--since", help="起始时间,例如 2026-11-24 或 2026-11-24T14:00")
    forget.add_argument("--until", help="结束时间(不含)")
    forget.add_argument("--yes", action="store_true", help="不询问,直接删除")
    forget.set_defaults(func=cmd_forget)

    voice = sub.add_parser("voice", help="声纹:区分「我」和「他人」").add_subparsers(dest="voice_command", required=True)
    for name, text in (("enroll", "录入你的声纹(至少 10 秒有效语音)"), ("test", "测试一段声音与声纹的相似度")):
        vp = voice.add_parser(name, help=text)
        vp.add_argument("--file", help="用音频文件代替麦克风")
        vp.add_argument("--seconds", type=float, default=25 if name == "enroll" else 8, help="麦克风录音时长")
        if name == "enroll":
            vp.add_argument("--add", action="store_true", help="增加一份样本(例如开会、嗓子哑时的声音),不替换已有的")
            vp.add_argument("--label", default="", help="样本备注,配合 --add")
        vp.set_defaults(func=cmd_voice)
    voice.add_parser("status", help="查看声纹状态").set_defaults(func=cmd_voice)
    voice.add_parser("forget", help="删除声纹").set_defaults(func=cmd_voice)

    device = sub.add_parser("device", help="ESP32 录音设备").add_subparsers(dest="device_command", required=True)
    remove = device.add_parser("remove", help="移除设备并吊销令牌")
    remove.add_argument("name")
    for dp in (remove, device.add_parser("list", help="列出设备")):
        dp.set_defaults(func=cmd_device)

    sub.add_parser("profile", help="立即提炼今天的画像").set_defaults(func=cmd_profile)

    backup = sub.add_parser("backup", help="在线备份数据库或恢复到新目录")
    backup.add_argument("path", nargs="?")
    backup.add_argument("--restore", metavar="文件", help="恢复 SQLite 快照")
    backup.add_argument("--into", metavar="新目录", help="恢复目标数据目录")
    backup.set_defaults(func=cmd_backup)

    ctx = sub.add_parser("context", help="跨 Agent 上下文管理").add_subparsers(dest="context_command", required=True)
    creset = ctx.add_parser("reset", help="备份后清空并重建所有 ctx_* 上下文表(保留令牌、设置与录音)")
    creset.add_argument("--yes", "-y", action="store_true", help="跳过交互确认")
    creset.set_defaults(func=cmd_context)

    status = sub.add_parser("status", help="查看服务状态")
    status.add_argument("--json", action="store_true")
    status.set_defaults(func=cmd_status)

    doctor = sub.add_parser("doctor", help="检查本地环境、存储、模型、网络与配置健康状态")
    doctor.add_argument("--json", action="store_true", help="以 JSON 输出")
    doctor.add_argument("--full", action="store_true", help="包括未选场景的完整体检")
    doctor.add_argument("--probe", action="store_true", help="同时检测已配置 LLM 与 Tailscale 的在线状态")
    doctor.set_defaults(func=cmd_doctor)

    demo = sub.add_parser("demo", help="端到端演示:音频 -> 转写 -> 总结 -> MCP 查询(使用临时数据目录)")
    demo.add_argument("--file", help="音频文件,默认使用 samples/demo.m4a")
    demo.add_argument("--mic", type=float, metavar="秒", help="改用电脑麦克风录这么多秒")
    demo.add_argument("--query", default=None, help="演示 search_memory 时的关键词(默认:中文环境「预算」,英文环境 Alice)")
    demo.add_argument("--data-dir", help="演示数据目录,默认新建临时目录")
    demo.set_defaults(func=cmd_demo)

    llm = sub.add_parser("llm", help="LLM 配置").add_subparsers(dest="llm_command", required=True)
    setup = llm.add_parser("setup", help="交互式配置记忆整理用的大模型(GLM、DeepSeek、OpenAI、OpenRouter、Ollama)")
    setup.add_argument("--model", default=None, help="要选择的模型名称(默认用服务商的推荐模型)")
    setup.add_argument("--config", help="写入的配置文件路径(默认 locket.toml)")
    setup.set_defaults(func=cmd_llm_setup)
    return parser


def main(argv: list[str] | None = None) -> None:
    _utf8_stdio()
    args = build_parser().parse_args(argv)
    _logging(args.verbose)
    if getattr(args, "log_file", None):
        _log_to_file(Path(args.log_file))
    try:
        if args.command == "backup" and (args.restore is not None or args.into is not None):
            code = cmd_restore_backup(args)
        else:
            cfg = load_config()
            code = args.func(args, cfg)
    except ConsentRequired as err:
        print(f"未启动:{err}", file=sys.stderr)
        code = 3
    except ValueError as err:
        print(f"配置错误:{err}", file=sys.stderr)
        code = 2
    sys.exit(code)
