import test from "node:test";
import assert from "node:assert/strict";
import { disabledAfterSceneChange, recommendations, switchChanges } from "../src/console/componentSwitches.ts";

const state = {
  scenes: ["conversation"],
  recommended: { conversation: ["devices", "transcription"], library: ["images"] },
  requires: { mic: ["transcription"], devices: ["transcription"], transcription: ["voiceprint"] },
  components: { mic: { selected: true }, devices: { selected: true } },
  enabled: ["mic", "images"],
  disabled: [],
};

test("scene recommendations include dependencies but exclude independent switches", () => {
  assert.deepEqual([...recommendations(state, state.scenes)], ["devices", "transcription", "voiceprint"]);
});

test("turning off transcription lists dependent inputs and preserves unrelated switches", () => {
  const off = switchChanges(state, "transcription", false);
  assert.deepEqual(off.dependents, ["mic", "devices"]);
  assert.deepEqual(off.enabled, ["images"]);
  assert.deepEqual(off.disabled, ["transcription", "mic", "devices"]);
  const on = switchChanges({ ...state, ...off }, "transcription", true);
  assert.deepEqual(on.enabled, ["images", "transcription"]);
  assert.deepEqual(on.disabled, ["mic", "devices"]);
});

test("only newly selected scenes restore their recommendations", () => {
  const off = { ...state, disabled: ["devices", "mic", "transcription"] };
  assert.deepEqual(disabledAfterSceneChange(off, ["conversation", "library"]), off.disabled);
  assert.deepEqual(disabledAfterSceneChange(off, []), off.disabled);
  assert.deepEqual(disabledAfterSceneChange({ ...off, scenes: [] }, ["conversation"]), ["mic"]);
});
