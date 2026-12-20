"""音频接入:来源(网络、麦克风、文件)-> 会话(静音、时间)-> 切段 -> Pipeline(存 WAV、ASR、入库)。

核心只认 AudioSource 接口,不关心音频从哪来。
"""

from __future__ import annotations

import asyncio
import errno
import hashlib
import json
import logging
import math
import os
import queue
import re
import shutil
import threading
import time
import uuid
import wave
from collections.abc import AsyncIterator, Callable
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from .asr import ASR, Transcript
from .audio import SAMPLE_RATE, SAMPLE_WIDTH, duration_s, write_wav
from .config import in_container
from .segmenter import AudioSegment, Segmenter, SegmenterConfig
from .overlap import BETTER_FACTOR, MERGE_SLACK_S, MergeConfig, is_duplicate, normalize
from .permissions import has_scope
from .speaker import SpeakerClusters
from .store import Store, StoredSegment
from .timeutil import file_stamp, from_iso, to_iso, utcnow

if TYPE_CHECKING:
    from .speaker import SpeakerLabeler

log = logging.getLogger(__name__)

HELLO_TIMEOUT_S = 5.0
CLOCK_TOLERANCE_S = 2.0


class SourceUnavailable(Exception):
    """音频来源在当前环境下不可用。"""


def recording_storage_full(store: Store, size: int = 0) -> bool:
    # Leave room for a WAV header and a database/WAL write, even on separate volumes.
    reserve = 1024 * 1024
    for path, needed in ((store.audio_dir, size + 44 + reserve), (store.db_path.parent, reserve)):
        try:
            if shutil.disk_usage(path).free < needed:
                return True
        except OSError:
            continue  # The real write remains authoritative.
    return False


class RecordingConflict(Exception):
    """同一个录音编号已用于其他内容。"""


# ---- 事件与来源接口 ----


@dataclass(frozen=True)
class AudioChunk:
    pcm: bytes
    at: datetime | None = None  # None 表示实时音频,由会话按到达时间推算


@dataclass(frozen=True)
class MuteEvent:
    on: bool


AudioEvent = AudioChunk | MuteEvent


class AudioSource(Protocol):
    name: str
    kind: str

    def events(self) -> AsyncIterator[AudioEvent]: ...


# ---- Pipeline:写 WAV、ASR 工作线程、入库 ----


@dataclass(frozen=True)
class Utterance:
    """入库后交给监听者的一句话。"""

    segment_id: int
    text: str
    speaker: str | None
    started_at: datetime


TranscriptListener = Callable[[list[Utterance]], None]
TimedUtterance = tuple[datetime, datetime, str, str | None, str | None]


@dataclass(frozen=True)
class _Job:
    source_id: int
    audio_id: int
    segment: AudioSegment
    listener: TranscriptListener | None = None
    source_name: str = ""
    clusters: SpeakerClusters | None = None
    voice_source: str = ""
    upload_cluster: bool = False


def _stitch_pcm_clips(clips: list[tuple[datetime, datetime, bytes]]) -> tuple[datetime, datetime, bytes]:
    """Concatenate chronologically ordered 16kHz 16-bit mono PCM clips, trimming overlap and padding gaps."""
    first_start, cur_end, first_pcm = clips[0]
    buf = bytearray(first_pcm)
    for start, end, pcm in clips[1:]:
        delta_s = (start - cur_end).total_seconds()
        if delta_s < 0:
            trim = int(round((-delta_s) * SAMPLE_RATE)) * SAMPLE_WIDTH
            trim -= trim % SAMPLE_WIDTH
            if trim < len(pcm):
                buf.extend(pcm[trim:])
            cur_end = max(cur_end, end)
        elif delta_s > 0:
            pad = int(round(delta_s * SAMPLE_RATE)) * SAMPLE_WIDTH
            pad -= pad % SAMPLE_WIDTH
            if pad > 0:
                buf.extend(b"\x00" * pad)
            buf.extend(pcm)
            cur_end = end
        else:
            buf.extend(pcm)
            cur_end = end
    stitched = bytes(buf)
    return first_start, first_start + timedelta(seconds=duration_s(stitched)), stitched


def audio_filename(started_at: datetime, source: str) -> str:
    """时间加来源加随机后缀。不含冒号等 Windows 不允许的字符。"""
    safe = re.sub(r"[^A-Za-z0-9_-]+", "_", source).strip("_") or "src"
    return f"{file_stamp(started_at)}_{safe[:40]}_{uuid.uuid4().hex[:6]}.wav"


@dataclass(frozen=True)
class _DupGroup:
    """已入库的、和新转写重复的一组转写行(同一段录音切出来的)。"""

    rows: tuple[StoredSegment, ...]

    @property
    def text(self) -> str:
        return "".join(r.text for r in self.rows)

    @property
    def ids(self) -> list[int]:
        return [r.id for r in self.rows]


class Pipeline:
    def __init__(
        self, store: Store, asr: ASR, labeler: SpeakerLabeler | None = None, merge: MergeConfig | None = None
    ) -> None:
        self.store = store
        self.asr = asr
        self.labeler = labeler
        self.merge = merge  # 为空或 enabled=False 时不合并;可以在运行时替换
        self._asr_lock = threading.Lock()
        self._recording_lock = threading.Lock()
        self._upload_clusters: dict[int, tuple[datetime, SpeakerClusters]] = {}
        self._retry_lock = threading.Lock()
        self._retrying: set[int] = set()
        self._q: queue.Queue[_Job | None] = queue.Queue()
        self._counts = {"processed": 0, "failed": 0, "empty": 0, "merged": 0}
        self._last_transcribed_at: str | None = None
        self._thread: threading.Thread | None = None
        self._lifecycle = threading.RLock()
        self.enabled = True
        self._coalesce_enabled = False
        self._coalesce_target_s = 30.0
        self._coalesce_max_s = 35.0
        self._coalesce_idle_s = 20.0
        self._coalesce_max_gap_s = 2.0
        self._coalesce_lock = threading.Lock()

    def enable_upload_coalescing(
        self, *, target_s: float = 30.0, max_s: float = 35.0, idle_s: float = 20.0, max_gap_s: float = 2.0,
    ) -> None:
        with self._coalesce_lock:
            self._coalesce_enabled = True
            self._coalesce_target_s = target_s
            self._coalesce_max_s = max_s
            self._coalesce_idle_s = idle_s
            self._coalesce_max_gap_s = max_gap_s

    def _ensure_worker(self):
        with self._lifecycle:
            if not self.enabled:
                raise ValueError("语音转写未启用")
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, name="locket-asr", daemon=True)
                self._thread.start()

    def set_enabled(self, enabled):
        with self._lifecycle:
            if self.enabled == enabled:
                return
            if enabled and self._thread and self._thread.is_alive():
                raise ValueError("旧转写任务仍在结束，请稍后重试")
            self.enabled = enabled
            if not enabled:
                self._upload_clusters.clear()
            if not enabled and self._thread and self._thread.is_alive():
                self._q.put(None)
            elif enabled:
                self._thread = None

    def submit(
        self, source_id: int, source_name: str, segment: AudioSegment, listener: TranscriptListener | None = None,
        clusters: SpeakerClusters | None = None, voice_source: str = "",
    ) -> int:
        with self._lifecycle:
            self._ensure_worker()
            filename = audio_filename(segment.started_at, source_name)
            wav_path = self.store.audio_dir / filename
            write_wav(wav_path, segment.pcm)
            try:
                audio_id = self.store.add_audio(source_id, filename, segment.started_at, duration_s(segment.pcm), voice_source)
            except BaseException:
                wav_path.unlink(missing_ok=True)
                raise
            self._q.put(_Job(source_id, audio_id, segment, listener, source_name, clusters, voice_source))
            return audio_id

    def store_recording(
        self, name: str, recording_id: str, pcm: bytes, at: datetime, *, device_at: datetime | None = None,
    ) -> bool:
        """用设备报告的录制时间识别补传，用校正后的时间入库。"""
        if not self.enabled:
            raise ValueError("语音转写未启用")
        source_id = self.store.ensure_source(name, "device")
        digest = hashlib.sha256(to_iso(device_at or at).encode() + pcm).hexdigest()
        with self._recording_lock:
            receipt = self.store.recording_receipt(source_id, recording_id)
            if receipt is not None:
                if receipt != digest:
                    raise RecordingConflict
                return False
            if recording_storage_full(self.store, len(pcm)):
                raise OSError(errno.ENOSPC, "Insufficient recording storage")
            seconds = duration_s(pcm)
            segment = AudioSegment(pcm, at, at + timedelta(seconds=seconds))
            voice_only = self.store.is_voice_capture(name, segment.started_at, segment.ended_at)
            if self._coalesce_enabled and not voice_only:
                filename = audio_filename(at, name)
                path = self.store.audio_dir / filename
                try:
                    write_wav(path, pcm)
                    with path.open("r+b") as saved:
                        os.fsync(saved.fileno())
                    if os.name != "nt":
                        fd = os.open(path.parent, os.O_RDONLY)
                        try:
                            os.fsync(fd)
                        finally:
                            os.close(fd)
                    self.store.save_recording(
                        source_id, recording_id, digest, filename, at, seconds, None, (),
                        voice_source=name, voice_only=False, transcription_error=None, defer_transcription=True,
                    )
                except BaseException:
                    path.unlink(missing_ok=True)
                    raise
                flush_after = True
            else:
                flush_after = False
                result = Transcript("", None)
                utterances: list[TimedUtterance] = []
                failure = None
                clusters = SpeakerClusters()
                if not voice_only:
                    try:
                        with self._asr_lock:
                            result = self.asr.transcribe(pcm, SAMPLE_RATE)
                    except Exception as err:
                        failure = "recognition"
                        log.warning("设备转写失败,正在保存录音 错误类型=%s", type(err).__name__)
                    else:
                        if result.text.strip():
                            cached = self._upload_clusters.get(source_id)
                            if self.labeler is not None and cached:
                                end, previous = cached
                                if -1 <= (at - end).total_seconds() <= 60:
                                    # Commit the updated identities only after saving the audio.
                                    clusters = deepcopy(previous)
                            utterances = self._utterances(segment, result, name, clusters)
                filename = audio_filename(at, name)
                path = self.store.audio_dir / filename
                try:
                    write_wav(path, pcm)
                    with path.open("r+b") as saved:
                        os.fsync(saved.fileno())
                    if os.name != "nt":
                        fd = os.open(path.parent, os.O_RDONLY)
                        try:
                            os.fsync(fd)
                        finally:
                            os.close(fd)
                    self.store.save_recording(
                        source_id, recording_id, digest, filename, at, seconds, result.language, utterances,
                        voice_source=name, voice_only=voice_only, transcription_error=failure,
                    )
                except BaseException:
                    path.unlink(missing_ok=True)
                    raise
                if failure:
                    self._counts["failed"] += 1
                elif utterances:
                    if self.enabled and self.labeler is not None and clusters.centers:
                        self._upload_clusters.pop(source_id, None)
                        if len(self._upload_clusters) >= 32:
                            self._upload_clusters.pop(next(iter(self._upload_clusters)))
                        self._upload_clusters[source_id] = segment.ended_at, clusters
                    self._counts["processed"] += 1
                    self._last_transcribed_at = to_iso(utcnow())
                elif not voice_only:
                    self._counts["empty"] += 1
        if flush_after:
            self.flush_upload_queue(source_id=source_id, force=False)
        return True

    def flush_upload_queue(
        self, *, source_id: int | None = None, force: bool = False, now: datetime | None = None,
    ) -> int:
        with self._coalesce_lock:
            if not self.enabled:
                return 0
            rows = self.store.pending_upload_queue(source_id=source_id)
            if not rows:
                return 0
            by_source: dict[int, list[Any]] = {}
            for row in rows:
                by_source.setdefault(int(row["source_id"]), []).append(row)
            current_now = now or utcnow()
            flushed = 0
            for sid, items in by_source.items():
                runs: list[list[Any]] = []
                cur_run: list[Any] = []
                run_start: datetime | None = None
                prev_end: datetime | None = None
                for item in items:
                    c_start = from_iso(item["started_at"])
                    c_end = from_iso(item["ended_at"])
                    if not cur_run:
                        cur_run = [item]
                        run_start, prev_end = c_start, c_end
                        continue
                    assert run_start is not None and prev_end is not None
                    gap_s = (c_start - prev_end).total_seconds()
                    span_s = (max(prev_end, c_end) - run_start).total_seconds()
                    if not (-self._coalesce_max_gap_s <= gap_s <= self._coalesce_max_gap_s) or span_s > self._coalesce_max_s:
                        runs.append(cur_run)
                        cur_run = [item]
                        run_start, prev_end = c_start, c_end
                    else:
                        cur_run.append(item)
                        prev_end = max(prev_end, c_end)
                if cur_run:
                    runs.append(cur_run)
                for idx, run in enumerate(runs):
                    r_start = from_iso(run[0]["started_at"])
                    r_end = max(from_iso(r["ended_at"]) for r in run)
                    max_queued = max(from_iso(r["queued_at"]) for r in run)
                    is_last = idx == len(runs) - 1
                    ready = (
                        force
                        or not is_last
                        or (r_end - r_start).total_seconds() >= self._coalesce_target_s
                        or (current_now - max_queued).total_seconds() >= self._coalesce_idle_s
                    )
                    if not ready:
                        continue
                    clips: list[tuple[datetime, datetime, bytes]] = []
                    valid_run: list[Any] = []
                    for r in run:
                        path = self._retry_path(str(r["path"]))
                        if path is None:
                            aid = int(r["audio_id"])
                            with self.store._tx() as c:
                                c.execute("DELETE FROM audio_transcription_queue WHERE audio_id = ?", (aid,))
                            self._record_failure(aid, "processing", FileNotFoundError("录音文件已缺失"))
                            continue
                        max_bytes = max(1, math.ceil(float(r["duration_s"])) + 1) * SAMPLE_RATE * SAMPLE_WIDTH
                        try:
                            pcm = load_pcm(path, max_pcm_bytes=max_bytes)
                        except Exception as err:
                            aid = int(r["audio_id"])
                            with self.store._tx() as c:
                                c.execute("DELETE FROM audio_transcription_queue WHERE audio_id = ?", (aid,))
                            self._record_failure(aid, "processing", err)
                            continue
                        clips.append((from_iso(r["started_at"]), from_iso(r["ended_at"]), pcm))
                        valid_run.append(r)
                    if not valid_run:
                        continue
                    self._ensure_worker()
                    src_name = str(valid_run[0]["source"])
                    voice_source = str(valid_run[0]["voice_source"] or src_name)
                    if len(valid_run) == 1:
                        aid = int(valid_run[0]["audio_id"])
                        c_start, c_end, pcm = clips[0]
                        claimed, _ = self.store.replace_coalesced_audio(
                            sid, [aid], "", c_start, duration_s(pcm), voice_source,
                        )
                        if claimed:
                            self._q.put(_Job(
                                sid, claimed, AudioSegment(pcm, c_start, c_end),
                                source_name=src_name, voice_source=voice_source, upload_cluster=True,
                            ))
                            flushed += 1
                    else:
                        merged_start, merged_end, merged_pcm = _stitch_pcm_clips(clips)
                        merged_dur = duration_s(merged_pcm)
                        merged_name = audio_filename(merged_start, src_name)
                        merged_path = self.store.audio_dir / merged_name
                        try:
                            write_wav(merged_path, merged_pcm)
                            with merged_path.open("r+b") as saved:
                                os.fsync(saved.fileno())
                            if os.name != "nt":
                                fd = os.open(merged_path.parent, os.O_RDONLY)
                                try:
                                    os.fsync(fd)
                                finally:
                                    os.close(fd)
                            old_ids = [int(r["audio_id"]) for r in valid_run]
                            new_aid, old_paths = self.store.replace_coalesced_audio(
                                sid, old_ids, merged_name, merged_start, merged_dur, voice_source,
                            )
                        except BaseException:
                            merged_path.unlink(missing_ok=True)
                            raise
                        if not new_aid:
                            merged_path.unlink(missing_ok=True)
                            continue
                        for op in old_paths:
                            (self.store.audio_dir / op).unlink(missing_ok=True)
                        self._q.put(_Job(
                            sid, new_aid, AudioSegment(merged_pcm, merged_start, merged_end),
                            source_name=src_name, voice_source=voice_source, upload_cluster=True,
                        ))
                        flushed += 1
            return flushed

    def failed_transcriptions(self) -> list[dict[str, Any]]:
        with self._retry_lock:
            return [
                {key: row[key] for key in ("id", "source", "started_at", "duration_s", "failed_at", "stage")}
                | {"retrying": row["id"] in self._retrying}
                | {"available": self._retry_path(row["path"]) is not None}
                for row in self.store.failed_transcriptions()
            ]

    def _retry_path(self, filename: str) -> Path | None:
        directory = self.store.audio_dir.resolve()
        path = (directory / filename).resolve()
        return path if path.is_relative_to(directory) and path.is_file() else None

    def retry_transcription(self, audio_id: int) -> bool:
        with self._lifecycle, self._retry_lock:
            if audio_id in self._retrying:
                return False
            self._ensure_worker()
            rows = self.store.failed_transcriptions(audio_id)
            if not rows:
                raise ValueError("这段录音已处理或已被清理")
            row = rows[0]
            path = self._retry_path(row["path"])
            if path is None:
                raise ValueError("录音文件已找不到，无法重新转写")
            max_bytes = max(1, math.ceil(row["duration_s"])) * SAMPLE_RATE * SAMPLE_WIDTH
            pcm = load_pcm(path, max_pcm_bytes=max_bytes)
            started = from_iso(row["started_at"])
            segment = AudioSegment(pcm, started, started + timedelta(seconds=duration_s(pcm)))
            self._retrying.add(audio_id)
            self._q.put(_Job(row["source_id"], audio_id, segment, source_name=row["source"],
                             voice_source=row["voice_source"]))
            return True

    def _record_failure(self, audio_id: int, stage: str, error: Exception) -> None:
        self._counts["failed"] += 1
        log.warning("转写失败 stage=%s audio_id=%s 错误类型=%s", stage, audio_id, type(error).__name__)
        try:
            self.store.mark_transcription_failure(audio_id, stage)
        except Exception as err:
            log.error("无法保存转写失败状态 audio_id=%s 错误类型=%s", audio_id, type(err).__name__)

    def _run(self) -> None:
        while True:
            job = self._q.get()
            try:
                if job is None:
                    return
                if not self.enabled:
                    self._record_failure(job.audio_id, "recognition", ValueError("转写已停用"))
                    continue
                self._process(job)
            except Exception as err:
                self._record_failure(job.audio_id, "processing", err)
            finally:
                if job is not None:
                    with self._retry_lock:
                        self._retrying.discard(job.audio_id)
                self._q.task_done()

    def _process(self, job: _Job) -> None:
        seg = job.segment
        try:
            with self._asr_lock:
                result = self.asr.transcribe(seg.pcm, SAMPLE_RATE)
        except Exception as err:  # noqa: BLE001 - 任何识别错误都不能让工作线程退出
            self._record_failure(job.audio_id, "recognition", err)
            return
        if not result.text.strip():
            self._counts["empty"] += 1
            if not job.upload_cluster:
                self.store.discard_audio(job.audio_id)
            return
        clusters = job.clusters
        if job.upload_cluster:
            clusters = SpeakerClusters()
            cached = self._upload_clusters.get(job.source_id)
            if self.labeler is not None and cached:
                end, previous = cached
                if -1 <= (seg.started_at - end).total_seconds() <= 60:
                    clusters = deepcopy(previous)
        utterances = self._utterances(seg, result, job.voice_source, clusters)
        saved = self._save(job, seg, result, utterances)
        if job.upload_cluster and utterances and self.labeler is not None and clusters is not None and clusters.centers:
            self._upload_clusters.pop(job.source_id, None)
            if len(self._upload_clusters) >= 32:
                self._upload_clusters.pop(next(iter(self._upload_clusters)))
            self._upload_clusters[job.source_id] = seg.ended_at, clusters
        self._counts["processed"] += 1
        if job.listener is not None:
            try:
                job.listener(saved)
            except Exception:  # noqa: BLE001 - 监听者出错不能影响转写线程
                log.exception("转写监听者出错")
        self._last_transcribed_at = to_iso(utcnow())
        log.debug("已转写 audio_id=%s 语言=%s 字数=%d", job.audio_id, result.language, len(result.text))

    def _save(
        self, job: _Job, seg: AudioSegment, result: Any, utterances: list[TimedUtterance]
    ) -> list[Utterance]:
        """入库。多个来源听到同一段话时合并成一份(需求 27);无论怎样,监听者都会收到这段转写。"""
        dups = self._find_duplicates(job, seg, result.text)
        if dups:
            return self._merge(job, result, utterances, dups)
        return self._insert(job, result.language, utterances, [])

    def _insert(
        self, job: _Job, language: str | None, utterances: list[TimedUtterance],
        heard_by: list[str],
    ) -> list[Utterance]:  # fmt: skip
        ids = self.store.save_transcription(job.source_id, job.audio_id, language, utterances, heard_by)
        return [Utterance(sid, text, speaker, start)
                for sid, (start, _, text, speaker, _) in zip(ids, utterances)]

    def _find_duplicates(self, job: _Job, seg: AudioSegment, text: str) -> list[_DupGroup]:
        cfg = self.merge
        if cfg is None or not cfg.enabled:
            return []
        slack = timedelta(seconds=MERGE_SLACK_S)
        candidates = self.store.overlapping_segments(seg.started_at - slack, seg.ended_at + slack, job.source_id)
        groups: dict[object, list[StoredSegment]] = {}
        for row in candidates:
            groups.setdefault(row.audio_id if row.audio_id is not None else ("row", row.id), []).append(row)
        found = [_DupGroup(tuple(rows)) for rows in groups.values()]
        return [g for g in found if is_duplicate(text, g.text, cfg.min_similarity)]

    def _merge(
        self, job: _Job, result: Any, utterances: list[TimedUtterance],
        dups: list[_DupGroup],
    ) -> list[Utterance]:  # fmt: skip
        old_len = sum(len(normalize(g.text)) for g in dups)
        better = len(normalize(result.text)) > old_len * BETTER_FACTOR
        cursor = self.store.get_job("summarize")
        summarized_up_to = int(cursor.cursor) if cursor and cursor.cursor else 0
        unsummarized = all(min(g.ids) > summarized_up_to for g in dups)
        self._counts["merged"] += 1
        old_ids = [i for g in dups for i in g.ids]
        if better and unsummarized:  # 新的明显更完整,而且旧的还没被整理:用新的替换旧的
            heard = [n for g in dups for r in g.rows for n in (r.source, *r.heard_by)]
            new_ids = self.store.replace_segments(
                old_ids, job.source_id, job.audio_id, utterances, result.language, heard, protect_confirmed=True,
            )
            if new_ids:
                return [Utterance(i, text, speaker, start)
                        for i, (start, _e, text, speaker, _label) in zip(new_ids, utterances)]
        # 保留已有的,记下新来源也听到了;这份重复的转写不入库,录音原件删除
        self.store.merge_heard_by(old_ids, [job.source_name])
        self.store.discard_audio(job.audio_id)
        keep = old_ids[0]
        return [Utterance(keep, text, speaker, start) for (start, _e, text, speaker, _label) in utterances]


    def _utterances(
        self, seg: AudioSegment, result: Transcript, source: str, clusters: SpeakerClusters | None = None,
    ) -> list[TimedUtterance]:
        """按说话人拆句，标注失败时保留完整转写。"""
        utts = None
        if self.labeler is not None:
            try:
                utts = self.labeler.label(seg.pcm, result, source=source, clusters=clusters)
            except Exception as err:  # noqa: BLE001 - 声纹模型出错时照常入库,只是不标注
                log.warning("说话人标注失败,本段不标注: %s", type(err).__name__)
        if not utts:
            start, end = seg.started_at, seg.ended_at
            if result.words and all(math.isfinite(word.start) and math.isfinite(word.end) for word in result.words):
                first = max(0.0, min(word.start for word in result.words))
                last = min((end - start).total_seconds(), max(word.end for word in result.words))
                if first < last:
                    end = start + timedelta(seconds=last)
                    start += timedelta(seconds=first)
            return [(start, end, result.text, None, None)]
        return [
            (seg.started_at + timedelta(seconds=u.start), seg.started_at + timedelta(seconds=u.end),
             u.text, u.speaker, u.speaker_label)
            for u in utts
        ]

    def drain(self, timeout_s: float | None = None) -> bool:
        """等待队列清空。超时返回 False。"""
        deadline = None if timeout_s is None else time.monotonic() + timeout_s
        while self._q.unfinished_tasks:
            if deadline is not None and time.monotonic() > deadline:
                return False
            time.sleep(0.01)
        return True

    def close(self, timeout_s: float = 20.0) -> None:
        if self._coalesce_enabled and self.enabled:
            try:
                self.flush_upload_queue(force=True)
            except Exception:
                log.exception("停止时刷新缓冲录音失败")
        self._upload_clusters.clear()
        if self._thread is None or not self._thread.is_alive():
            return
        drained = self.drain(timeout_s)
        if not drained:
            log.warning("停止时仍有 %d 段未转写,录音已保存", self._q.qsize())
        if self.enabled:
            self._q.put(None)
        self._thread.join(timeout=1.0 if not drained else timeout_s)

    def busy(self) -> bool:
        return self._recording_lock.locked() or bool(self._q.unfinished_tasks)

    def stats(self) -> dict[str, Any]:
        return {
            "asr": self.asr.describe(),
            "speaker": self.labeler.describe() if self.labeler else "off",
            "queued": self._q.qsize(),
            "idle": self._thread is None or not self.enabled,
            "alive": self._thread is not None and self._thread.is_alive(),
            "retryable": self.store.transcription_failure_count(),
            **self._counts,
            "last_transcribed_at": self._last_transcribed_at,
        }


# ---- 会话:每个来源连接一个 ----


DESKTOP_HEARTBEAT_TTL_S = 35.0
STREAM_RECENT_AUDIO_S = 5.0


@dataclass
class SourceState:
    name: str
    kind: str
    connections: int = 0
    muted: bool = False  # 设备自己静音(它发来 mute 消息)
    paused: bool = False  # 服务端暂停这个来源(需求 26)
    connected_at: str | None = None
    last_audio_at: str | None = None
    last_contact_at: str | None = None
    verified_at: str | None = None
    last_heartbeat_at: datetime | None = None
    bytes_received: int = 0
    mode: str | None = None  # 小智设备:listening / paused / speaking

    def to_dict(self) -> dict[str, Any]:
        now = utcnow()
        heartbeat_online = bool(
            self.last_heartbeat_at is not None
            and (now - self.last_heartbeat_at).total_seconds() <= DESKTOP_HEARTBEAT_TTL_S
        )
        online = self.connections > 0 or heartbeat_online
        receiving_stream_audio = (
            self.mode is None and self.connections > 0 and self.last_audio_at is not None
            and (now - from_iso(self.last_audio_at)).total_seconds() <= STREAM_RECENT_AUDIO_S
        )
        return {
            "mode": self.mode,
            "name": self.name,
            "kind": self.kind,
            "online": online,
            "recording": online and not self.paused and not self.muted
            and (self.mode == "listening" or receiving_stream_audio),
            "muted": self.muted,
            "paused": self.paused,
            "connected_at": self.connected_at,
            "last_audio_at": self.last_audio_at,
            "last_contact_at": self.last_contact_at,
            "verified_at": self.verified_at,
            "bytes_received": self.bytes_received,
        }


@dataclass
class SourceSession:
    ingest: Ingest
    source_id: int
    state: SourceState
    segmenter: Segmenter
    listener: TranscriptListener | None = None
    notify: Callable[[dict[str, Any]], None] | None = None  # 把暂停状态告诉客户端;可能在任意线程调用
    _clock: datetime | None = None
    _explicit_clock: bool = False
    _closed: bool = field(default=False)
    voice_source: str = ""
    _clusters: SpeakerClusters = field(default_factory=SpeakerClusters)
    queued_segments: int = 0
    first_segment_at: datetime | None = None
    _last_segment_end: datetime | None = None

    @property
    def name(self) -> str:
        return self.state.name

    def set_mute(self, on: bool) -> None:
        if on and not self.state.muted:
            self.segmenter.reset()  # 静音前未切完的音频一并丢弃
        self.state.muted = on

    def set_paused(self, on: bool) -> None:
        """服务端暂停或恢复这个来源。暂停时没切完的音频丢弃,并通知客户端。"""
        if on and not self.state.paused:
            self.segmenter.reset()
        changed = self.state.paused != on
        self.state.paused = on
        if changed and self.notify is not None:
            try:
                self.notify({"type": "pause", "on": on})
            except Exception:  # noqa: BLE001 - 通知失败(连接已断开)不影响暂停本身
                log.debug("通知来源 %s 暂停状态失败", self.name)

    def set_clock(self, at: datetime) -> None:
        """设备补传缓存时,声明接下来音频的真实起始时间。"""
        self._clock = at
        self._explicit_clock = True

    def audio(self, pcm: bytes, at: datetime | None = None) -> None:
        if not self.ingest.pipeline.enabled or self.state.muted or self.state.paused or self._closed:
            return  # 静音或暂停期间的音频直接丢弃,不计入统计
        start = at or self._infer_start(pcm)
        self._clock = start + timedelta(seconds=duration_s(pcm))
        self.state.bytes_received += len(pcm)
        self.state.last_audio_at = to_iso(utcnow())
        for seg in self.segmenter.feed(pcm, start):
            self._submit(seg)

    def _submit(self, segment: AudioSegment) -> None:
        if not self.ingest.pipeline.enabled:
            return
        if self._last_segment_end is not None and (
            segment.started_at - self._last_segment_end
        ).total_seconds() > 60:
            self._clusters = SpeakerClusters()
        self._last_segment_end = segment.ended_at
        self.ingest.pipeline.submit(
            self.source_id, self.name, segment, self.listener, self._clusters, voice_source=self.voice_source,
        )

        self.queued_segments += 1
        if self.first_segment_at is None:
            self.first_segment_at = segment.started_at

    def _infer_start(self, pcm: bytes) -> datetime:
        now = utcnow()
        expected = now - timedelta(seconds=duration_s(pcm))
        clock = self._clock
        if clock is None:
            return expected
        if self._explicit_clock:
            if clock >= now - timedelta(seconds=CLOCK_TOLERANCE_S):
                self._explicit_clock = False  # 补传已追上实时
            return clock
        if abs((clock - expected).total_seconds()) < CLOCK_TOLERANCE_S:
            return clock  # 连续的实时音频,时间首尾相接
        return expected

    def flush(self) -> None:
        """一段输入结束(例如设备退出聆听):把未切完的语音送去识别,下一段重新计时。"""
        if not self.state.muted and not self.state.paused:
            for seg in self.segmenter.flush():
                self._submit(seg)
        self._clock = None
        self._clusters = SpeakerClusters()
        self._last_segment_end = None

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self.flush()
        self.ingest._session_closed(self)


class Ingest:
    def __init__(
        self,
        store: Store,
        asr: ASR,
        segmenter_cfg: SegmenterConfig | None = None,
        labeler: SpeakerLabeler | None = None,
        merge: MergeConfig | None = None,
    ) -> None:
        self.store = store
        self.pipeline = Pipeline(store, asr, labeler, merge)
        self._segmenter_cfg = segmenter_cfg or SegmenterConfig()
        self._states: dict[str, SourceState] = {}
        self._open: dict[int, SourceSession] = {}
        self._paused = set(store.get_status().get("paused_sources", {}).get("value", []))
        self._lock = threading.Lock()

    def open(self, name: str, kind: str, *, voice_source: str | None = None) -> SourceSession:
        source_id = self.store.ensure_source(name, kind)
        with self._lock:
            state = self._states.setdefault(name, SourceState(name, kind))
            state.paused = name in self._paused
            if not state.connections:
                state.mode = None
            state.connections += 1
            state.connected_at = to_iso(utcnow())
            scope = (voice_source or name) if kind != "file" else ""
            session = SourceSession(self, source_id, state, Segmenter(self._segmenter_cfg), voice_source=scope)
            self._open[id(session)] = session
        log.info("音频来源已连接: %s (%s)", name, kind)
        return session

    def set_paused(self, name: str, on: bool) -> None:
        """暂停或恢复一个来源。来源还没连上也可以:连上后仍处于暂停状态。"""
        with self._lock:
            paused = self._paused | {name} if on else self._paused - {name}
            if paused != self._paused:
                self.store.set_status("paused_sources", sorted(paused))
                self._paused = paused
            sessions = [s for s in self._open.values() if s.name == name]
            state = self._states.get(name)
            if state is not None and not sessions:
                state.paused = on  # 没有在线的会话:直接记下;有会话时由会话改状态并通知
        for session in sessions:
            session.set_paused(on)

    def note_recording_contact(self, name: str) -> None:
        with self._lock:
            state = self._states.setdefault(name, SourceState(name, "device", paused=name in self._paused))
            state.last_contact_at = to_iso(utcnow())

    def note_recording_heartbeat(self, name: str, *, capturing: bool | None = None) -> bool:
        """记录录音客户端心跳并返回是否首次通过连接测试。"""
        with self._lock:
            state = self._states.setdefault(name, SourceState(name, "device", paused=name in self._paused))
            first_verified = state.verified_at is None
            now = utcnow()
            now_iso = to_iso(now)
            state.last_contact_at = now_iso
            state.last_heartbeat_at = now
            state.verified_at = state.verified_at or now_iso
            if capturing is not None and not state.connections:
                state.mode = "listening" if capturing else "mic_off"
            return first_verified

    def note_recording_received(self, name: str, size: int) -> None:
        """补传是一次 HTTP 上传，更新最近收音时间与心跳窗口。"""
        with self._lock:
            state = self._states.setdefault(name, SourceState(name, "device", paused=name in self._paused))
            now = utcnow()
            now_iso = to_iso(now)
            state.last_audio_at = state.last_contact_at = now_iso
            state.last_heartbeat_at = now
            state.verified_at = state.verified_at or now_iso
            state.bytes_received += size

    def clear_source_state(self, name: str) -> None:
        with self._lock:
            state = self._states.get(name)
            if state is not None and state.connections <= 0:
                self._states.pop(name, None)

    def is_paused(self, name: str) -> bool:
        with self._lock:
            return name in self._paused

    def paused_names(self) -> set[str]:
        with self._lock:
            return set(self._paused)

    def _session_closed(self, session: SourceSession) -> None:
        with self._lock:
            session.state.connections = max(0, session.state.connections - 1)
            self._open.pop(id(session), None)
        log.info("音频来源已断开: %s", session.name)

    async def run_source(self, source: AudioSource) -> SourceSession:
        session = self.open(source.name, source.kind)
        try:
            async for event in source.events():
                if isinstance(event, MuteEvent):
                    session.set_mute(event.on)
                else:
                    session.audio(event.pcm, event.at)
        finally:
            session.close()
        return session

    def sources_status(self) -> list[dict[str, Any]]:
        with self._lock:
            return [s.to_dict() for s in sorted(self._states.values(), key=lambda s: s.name)]

    def shutdown(self, timeout_s: float = 20.0) -> None:
        """关闭所有会话(把未完成的分段送去识别),再等 ASR 队列清空。"""
        with self._lock:
            sessions = list(self._open.values())
        for session in sessions:
            session.close()
        self.pipeline.close(timeout_s)


# ---- 文件来源 ----


def load_pcm(path: Path, max_pcm_bytes: int | None = None) -> bytes:
    """读取音频文件,转成 16kHz 单声道 PCM。"""
    try:
        with wave.open(str(path), "rb") as w:
            if (w.getframerate(), w.getnchannels(), w.getsampwidth()) == (SAMPLE_RATE, 1, SAMPLE_WIDTH):
                _check_pcm_size(w.getnframes() * SAMPLE_WIDTH, max_pcm_bytes)
                return w.readframes(w.getnframes())
    except (wave.Error, EOFError):
        pass  # 不是 16kHz 单声道 WAV,交给 PyAV 解码
    return _decode_with_av(path, max_pcm_bytes)


def _check_pcm_size(size: int, limit: int | None) -> None:
    if limit is not None and size > limit:
        raise SourceUnavailable("音频时长超过上传处理上限，请拆成较短的文件后重试")


def _decode_with_av(path: Path, max_pcm_bytes: int | None = None) -> bytes:
    """PyAV 随 faster-whisper 安装,支持 mp3、m4a、flac 和各种采样率的 WAV。"""
    import av

    resampler = av.AudioResampler(format="s16", layout="mono", rate=SAMPLE_RATE)
    out = bytearray()
    with av.open(str(path)) as container:
        for frame in container.decode(audio=0):
            for converted in resampler.resample(frame):
                size = converted.samples * SAMPLE_WIDTH
                _check_pcm_size(len(out) + size, max_pcm_bytes)
                out.extend(memoryview(converted.planes[0])[:size])
        for converted in resampler.resample(None):
            size = converted.samples * SAMPLE_WIDTH
            _check_pcm_size(len(out) + size, max_pcm_bytes)
            out.extend(memoryview(converted.planes[0])[:size])
    return bytes(out)


class FileSource:
    kind = "file"

    def __init__(
        self, path: Path, start: datetime | None = None, chunk_s: float = 0.5, realtime: bool = False,
        *, display_name: str | None = None, max_pcm_bytes: int | None = None,
    ) -> None:
        self.path = Path(path)
        if not self.path.is_file():
            raise SourceUnavailable(f"找不到音频文件: {self.path}")
        self.name = f"file:{display_name or self.path.name}"
        self.start = start
        self.chunk_s = chunk_s
        self.realtime = realtime
        self.max_pcm_bytes = max_pcm_bytes

    async def events(self) -> AsyncIterator[AudioEvent]:
        pcm = await asyncio.to_thread(load_pcm, self.path, self.max_pcm_bytes)
        start = self.start or utcnow() - timedelta(seconds=duration_s(pcm))
        step = int(SAMPLE_RATE * self.chunk_s) * SAMPLE_WIDTH
        for offset in range(0, len(pcm), step):
            yield AudioChunk(pcm[offset : offset + step], start + timedelta(seconds=offset / (SAMPLE_RATE * 2)))
            await asyncio.sleep(self.chunk_s if self.realtime else 0)


# ---- 麦克风来源 ----


class MicSource:
    """电脑麦克风。sounddevice 是可选依赖,只在这里导入。"""

    kind = "mic"

    def __init__(self, device: str = "", name: str = "mic", block_ms: int = 30) -> None:
        if in_container():
            raise SourceUnavailable("容器中无法访问电脑麦克风。请改用设备(网络)输入或文件输入。")
        try:
            import sounddevice
        except (ImportError, OSError) as err:
            raise SourceUnavailable("麦克风输入需要可选依赖,请运行: uv sync --locked --no-dev --inexact --extra mic") from err
        self._sd = sounddevice
        self.device = device or None
        self.name = name
        self.block_ms = block_ms
        self.blocksize = SAMPLE_RATE * block_ms // 1000
        self.dropped_blocks = 0

    @property
    def dropped_seconds(self) -> float:
        """处理跟不上时丢弃的音频时长(秒)。"""
        return self.dropped_blocks * self.block_ms / 1000

    def offer(self, queue: asyncio.Queue[bytes], pcm: bytes) -> None:
        """把一块音频放进队列。队列满时丢弃并计数,不阻塞音频线程。"""
        if queue.full():
            self.dropped_blocks += 1
            return
        queue.put_nowait(pcm)

    async def events(self) -> AsyncIterator[AudioEvent]:
        loop = asyncio.get_running_loop()
        chunks: asyncio.Queue[bytes] = asyncio.Queue(maxsize=2000)

        def put(pcm: bytes) -> None:
            self.offer(chunks, pcm)

        def callback(indata: Any, frames: int, time_info: Any, status: Any) -> None:
            try:
                loop.call_soon_threadsafe(put, bytes(indata))
            except RuntimeError:
                pass

        stream = self._sd.RawInputStream(
            samplerate=SAMPLE_RATE,
            channels=1,
            dtype="int16",
            blocksize=self.blocksize,
            device=self.device,
            callback=callback,
        )
        stream.start()
        try:
            while True:
                yield AudioChunk(await chunks.get())
        finally:
            stream.stop()
            stream.close()


# ---- 网络来源:WebSocket ----


def bearer_token(header: str | None) -> str | None:
    if not header:
        return None
    scheme, _, value = header.partition(" ")
    if scheme.lower() != "bearer":
        return None
    return value.strip() or None


def audio_router(ingest: Ingest, store: Store, enabled: Callable[[], bool] = lambda: True) -> APIRouter:
    """流式接入开关和上传权限同样适用于已经连接的客户端。"""
    router = APIRouter()

    @router.websocket("/ws/audio")
    async def ws_audio(ws: WebSocket) -> None:
        await ws.accept()
        if not enabled():
            await ws.close(code=4404, reason="流式音频接入已关闭,请在管理后台打开")
            return
        token = await _recording_token(ws)
        principal = await asyncio.to_thread(store.verify_token, token) if token else None
        if principal is None:
            await ws.close(code=4401, reason="需要有效录音令牌")
            return
        if (
            not has_scope(principal, "transcript:write")
            or await asyncio.to_thread(store.token_client_type, principal.name) == "desktop-console"
        ):
            await ws.close(code=4403, reason="令牌没有录音上传权限")
            return
        source = principal.name
        session = ingest.open(source, "device", voice_source=source)
        loop = asyncio.get_running_loop()
        send_lock = asyncio.Lock()
        outbox: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        session.notify = lambda msg: loop.call_soon_threadsafe(outbox.put_nowait, msg)
        sender = asyncio.create_task(_send_loop(ws, outbox, send_lock))
        try:
            ready = {"type": "ready", "source": source}
            async with send_lock:
                await ws.send_json({**ready, "paused": True} if session.state.paused else ready)
                if session.state.paused:
                    await ws.send_json({"type": "pause", "on": True})
            assert token is not None
            await _receive_loop(ws, session, store, token, enabled, send_lock)
        finally:
            sender.cancel()
            await asyncio.gather(sender, return_exceptions=True)
            session.notify = None
            session.close()
    return router


async def _send_loop(
    ws: WebSocket, outbox: "asyncio.Queue[dict[str, Any]]", send_lock: asyncio.Lock,
) -> None:
    """把服务端要通知客户端的消息(暂停状态)发出去。"""
    try:
        while True:
            msg = await outbox.get()
            async with send_lock:
                await ws.send_json(msg)
    except (asyncio.CancelledError, RuntimeError):
        return


async def _recording_token(ws: WebSocket) -> str | None:
    """优先使用 Authorization，否则从第一条 hello 读取令牌。"""
    token = bearer_token(ws.headers.get("authorization"))
    if token:
        return token
    try:
        hello = json.loads(await asyncio.wait_for(ws.receive_text(), HELLO_TIMEOUT_S))
    except (TimeoutError, ValueError, KeyError, RuntimeError, WebSocketDisconnect):
        return None
    if not isinstance(hello, dict) or hello.get("type") != "hello":
        return None
    token = hello.get("token")
    return token if isinstance(token, str) and token else None


async def _receive_loop(
    ws: WebSocket, session: SourceSession, store: Store, token: str, enabled: Callable[[], bool],
    send_lock: asyncio.Lock,
) -> None:
    loop = asyncio.get_running_loop()
    next_check = loop.time() + 1
    while True:
        remaining = next_check - loop.time()
        if remaining <= 0:
            if not enabled():
                await ws.close(code=4404, reason="流式音频接入已关闭")
                return
            principal = await asyncio.to_thread(store.verify_token, token)
            if principal is None:
                await ws.close(code=4401, reason="录音令牌已失效")
                return
            if not has_scope(principal, "transcript:write"):
                await ws.close(code=4403, reason="令牌没有录音上传权限")
                return
            next_check = loop.time() + 1
            remaining = 1
        try:
            msg = await asyncio.wait_for(ws.receive(), timeout=remaining)
        except TimeoutError:
            continue
        if msg["type"] == "websocket.disconnect":
            return
        if msg.get("bytes") is not None:
            session.audio(msg["bytes"])
        elif msg.get("text") is not None:
            reply = _control(session, msg["text"])
            if reply is not None:
                async with send_lock:
                    await ws.send_json(reply)


def _control(session: SourceSession, text: str) -> dict[str, Any] | None:
    try:
        data = json.loads(text)
        kind = data["type"]
    except (ValueError, KeyError, TypeError):
        return {"type": "error", "error": "控制消息应为 JSON 且带 type 字段"}
    if kind == "mute":
        session.set_mute(bool(data.get("on")))
        return {"type": "mute", "on": session.state.muted}
    if kind == "at":
        try:
            at = datetime.fromisoformat(str(data["t"]))
            if at.tzinfo is None:
                raise ValueError("缺少时区")
            session.set_clock(at)
        except (KeyError, ValueError):
            return {"type": "error", "error": "at 消息的 t 应为带时区的 ISO 8601 时间"}
        return None
    if kind in {"hello", "ping"}:
        return {"type": "pong"} if kind == "ping" else None
    return {"type": "error", "error": f"未知的消息类型: {kind}"}
