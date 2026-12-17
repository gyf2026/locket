export function duePatch(initial: string | undefined, draft: string) {
  return (initial || "") === draft.trim() ? undefined : draft.trim();
}

export function mergeDraft<T>(initial: T, draft: T, current: T) {
  return {
    value: initial === draft ? current : draft,
    conflict: initial !== draft && initial !== current && draft !== current,
  };
}
