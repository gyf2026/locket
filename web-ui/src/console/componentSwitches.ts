import type { FeatureState } from "../lib/types";

export function recommendations(features: FeatureState, scenes: string[]) {
  const keys = new Set(scenes.flatMap(scene => features.recommended?.[scene] ?? []));
  for (const key of keys) {
    for (const dependency of features.requires?.[key] ?? []) keys.add(dependency);
  }
  return keys;
}

export function switchChanges(features: FeatureState, key: string, on: boolean) {
  const affected = new Set([key]);
  if (!on) {
    for (const dependency of affected) {
      for (const [name, requires] of Object.entries(features.requires ?? {})) {
        if (features.components[name]?.selected && requires.includes(dependency)) affected.add(name);
      }
    }
  }
  const enabled = features.enabled.filter(name => !affected.has(name));
  const disabled = (features.disabled ?? []).filter(name => !affected.has(name));
  if (on) enabled.push(key);
  else disabled.push(...affected);
  return { enabled, disabled, dependents: [...affected].slice(1) };
}

export function disabledAfterSceneChange(features: FeatureState, scenes: string[]) {
  const added = recommendations(features, scenes.filter(scene => !features.scenes.includes(scene)));
  return features.disabled?.filter(key => !added.has(key));
}
