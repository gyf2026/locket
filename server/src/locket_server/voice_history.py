"""Revisit anonymous speech after enrollment without rerunning ASR."""
import wave
from datetime import timedelta

from .asr import Transcript
from .audio import SAMPLE_RATE
from .speaker import ME, OTHER, WINDOW_S, SpeakerLabeler
from .timeutil import from_iso, to_iso, utcnow


def match_batch(labeler: SpeakerLabeler, audio_hours: int, limit: int = 16) -> bool:
    """Process newest first. Wake summarization once the scan has drained."""
    store = labeler.store
    job = store.get_job("voice_history")
    if not job or not job.cursor:
        return False
    cutoff = to_iso(utcnow() - timedelta(hours=audio_hours))
    rows = store._query(
        "SELECT s.id,s.audio_id,s.started_at,s.ended_at,s.text,a.started_at AS origin,"
        " COALESCE(NULLIF(a.voice_source,''),src.name) AS source"
        " FROM segments s JOIN audio a ON a.id=s.audio_id JOIN sources src ON src.id=s.source_id"
        " WHERE s.id<=? AND s.speaker_confirmed=0 AND COALESCE(s.speaker,'')!='me'"
        " AND (s.speaker_label IS NULL OR s.speaker_label LIKE 'speaker:%')"
        " AND (a.keep=1 OR a.started_at>=?) ORDER BY s.id DESC LIMIT ?",
        (int(job.cursor), cutoff, limit),
    )
    samples = store.voice_samples()
    if not any(s.model == labeler.embedder.model_name for s in samples):
        rows = []
    # A low live-recognition threshold should not propagate weak guesses through history.
    matcher = SpeakerLabeler(store, labeler.embedder, max(0.7, labeler.threshold))
    matches = []
    for row in rows:
        path = store.segment_audio_path(row["id"])
        if not path:
            continue
        origin = from_iso(row["origin"])
        start, end = (round((from_iso(row[k]) - origin).total_seconds() * SAMPLE_RATE)
                      for k in ("started_at", "ended_at"))
        if start < 0 or end - start < WINDOW_S * SAMPLE_RATE:
            continue
        try:
            with wave.open(str(path), "rb") as audio:
                if (audio.getframerate(), audio.getnchannels(), audio.getsampwidth()) != (SAMPLE_RATE, 1, 2):
                    continue
                if end > audio.getnframes():
                    continue
                audio.setpos(start)
                pcm = audio.readframes(end - start)
        except (OSError, EOFError, wave.Error):
            continue
        if len(pcm) != 2 * (end - start):
            continue
        # Without word alignment label() accepts only unanimous voiced windows.
        turns = matcher.label(pcm, Transcript(row["text"], None), source=row["source"])
        if not turns:
            continue
        turn = turns[0]
        if turn.speaker == ME or (turn.speaker_label or "").startswith("person:"):
            matches.append((turn.speaker or OTHER, turn.speaker_label, row))

    with store._tx() as c:
        # Enrollment, deletion and manual corrections may race with inference.
        if store.get_job(job.name) != job or store.voice_samples() != samples:
            return False
        changed = []
        for speaker, label, row in matches:
            if c.execute(
                "UPDATE segments SET speaker=?,speaker_label=? WHERE id=? AND audio_id=?"
                " AND started_at=? AND ended_at=? AND speaker_confirmed=0 AND COALESCE(speaker,'')!='me'"
                " AND (speaker_label IS NULL OR speaker_label LIKE 'speaker:%')",
                (speaker, label, row["id"], row["audio_id"], row["started_at"], row["ended_at"]),
            ).rowcount:
                changed.append(row["id"])
        if changed:
            store._refresh_speakers(c, changed)
        if len(rows) == limit:
            store._set_job_tx(c, job.name, utcnow(), str(rows[-1]["id"] - 1))
            return False
        c.execute("DELETE FROM jobs WHERE name=?", (job.name,))
        return bool(store.summary_refresh_count())
