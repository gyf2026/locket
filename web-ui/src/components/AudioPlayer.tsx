import { useEffect, useRef, useState } from "react";
import { Loader2, Pause, Play, Volume2 } from "lucide-react";
import { useI18n } from "../i18n";
import { apiAudioBlobUrl } from "../lib/api";
import { Button } from "./Button";

export interface AudioPlayerProps {
  segmentId: string;
  compact?: boolean;
  className?: string;
}

export function AudioPlayer({ segmentId, compact = false, className = "" }: AudioPlayerProps) {
  const { t, tb } = useI18n();
  const [blobUrl, setBlobUrl] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [playing, setPlaying] = useState(false);
  const audioRef = useRef<HTMLAudioElement | null>(null);
  const urlRef = useRef<string | null>(null);
  const requestRef = useRef<AbortController | null>(null);

  useEffect(() => {
    setBlobUrl(null);
    setPlaying(false);
    setLoading(false);
    setError(null);
    return () => {
      requestRef.current?.abort();
      requestRef.current = null;
      if (urlRef.current) {
        URL.revokeObjectURL(urlRef.current);
        urlRef.current = null;
      }
    };
  }, [segmentId]);

  const handleLoadAndPlay = async () => {
    if (blobUrl && audioRef.current) {
      if (playing) {
        audioRef.current.pause();
      } else {
        await audioRef.current.play().catch(() => {});
      }
      return;
    }

    setLoading(true);
    setError(null);
    const ctrl = new AbortController();
    requestRef.current = ctrl;
    try {
      const url = await apiAudioBlobUrl(segmentId, ctrl.signal);
      if (ctrl.signal.aborted) {
        URL.revokeObjectURL(url);
        return;
      }
      if (urlRef.current) URL.revokeObjectURL(urlRef.current);
      urlRef.current = url;
      setBlobUrl(url);
      window.setTimeout(() => {
        if (urlRef.current === url) audioRef.current?.play().catch(() => {});
      }, 0);
    } catch (err) {
      if (!ctrl.signal.aborted) setError(err instanceof Error ? tb(err.message) : t("音频加载失败"));
    } finally {
      if (requestRef.current === ctrl) {
        requestRef.current = null;
        setLoading(false);
      }
    }
  };

  return (
    <div className={`inline-flex flex-wrap items-center gap-2 ${className}`.trim()}>
      <Button
        size="sm"
        onClick={handleLoadAndPlay}
        disabled={loading}
        aria-label={playing ? t("暂停播放") : t("播放录音")}
      >
        {loading ? (
          <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
        ) : playing ? (
          <Pause className="h-3.5 w-3.5" aria-hidden="true" />
        ) : (
          <Play className="h-3.5 w-3.5" aria-hidden="true" />
        )}
        {!compact && (
          <span>
            {loading ? t("加载音频中…") : playing ? t("暂停播放") : t("播放录音")}
          </span>
        )}
      </Button>

      {blobUrl && (
        <audio
          ref={audioRef}
          src={blobUrl}
          controls
          className="h-8 max-w-full"
          onPlay={() => setPlaying(true)}
          onPause={() => setPlaying(false)}
          onEnded={() => setPlaying(false)}
          onError={() => {
            setPlaying(false);
            setError(t("音频加载失败"));
          }}
        >
          <Volume2 className="h-4 w-4" aria-hidden="true" />
        </audio>
      )}

      {error && <span className="text-xs text-[var(--bad-fg)]">{error}</span>}
    </div>
  );
}
