import { useEffect, useState } from "react";
import { apiGet } from "../lib/api";

export function useJournalReview(section: "profile" | "commitments"): string | null {
  const [reviewedAt, setReviewedAt] = useState<string | null>(null);

  useEffect(() => {
    const abort = new AbortController();
    const check = async () => {
      try {
        const status = await apiGet<Record<typeof section, string | null>>("/api/admin/journal/review", abort.signal);
        if (!abort.signal.aborted) setReviewedAt(status[section]);
      } catch {
        // A later check can recover from a temporary disconnect.
      }
    };
    void check();
    const timer = window.setInterval(check, 60_000);
    return () => {
      abort.abort();
      window.clearInterval(timer);
    };
  }, [section]);

  return reviewedAt;
}
