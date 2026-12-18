export function duePatch(initial: string | undefined, draft: string) {
  return (initial || "") === draft.trim() ? undefined : draft.trim();
}

export function mergeDraft<T>(initial: T, draft: T, current: T) {
  return {
    value: initial === draft ? current : draft,
    conflict: initial !== draft && initial !== current && draft !== current,
  };
}

export interface GeneralDraft {
  intervalMin: string;
  audioHours: string;
  timezone: string;
}

export interface GeneralServerValues {
  summarize_interval_minutes: number;
  audio_hours: number;
  timezone?: string | null;
}

export function rebaseGeneralDraft(
  base: GeneralServerValues,
  draft: GeneralDraft,
  incoming: GeneralServerValues,
): { draft: GeneralDraft; conflicts: Array<"interval" | "audio" | "timezone">; hasChanges: boolean } {
  const minutes = mergeDraft(
    String(base.summarize_interval_minutes),
    draft.intervalMin,
    String(incoming.summarize_interval_minutes),
  );
  const retention = mergeDraft(
    String(base.audio_hours),
    draft.audioHours,
    String(incoming.audio_hours),
  );
  const baseZone = (base.timezone || "").trim();
  const draftZone = draft.timezone.trim();
  const incomingZone = (incoming.timezone || "").trim();
  const zone = mergeDraft(baseZone, draftZone, incomingZone);
  const nextDraft: GeneralDraft = {
    intervalMin: minutes.value,
    audioHours: retention.value,
    timezone: baseZone === draftZone ? (incoming.timezone || "") : draft.timezone,
  };
  const conflicts: Array<"interval" | "audio" | "timezone"> = [];
  if (minutes.conflict) conflicts.push("interval");
  if (retention.conflict) conflicts.push("audio");
  if (zone.conflict) conflicts.push("timezone");
  const hasChanges =
    nextDraft.intervalMin !== String(incoming.summarize_interval_minutes) ||
    nextDraft.audioHours !== String(incoming.audio_hours) ||
    nextDraft.timezone.trim() !== incomingZone;
  return { draft: nextDraft, conflicts, hasChanges };
}
