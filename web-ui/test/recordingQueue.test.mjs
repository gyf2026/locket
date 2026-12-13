import "fake-indexeddb/auto";
import test from "node:test";
import assert from "node:assert/strict";
import { openRecordingQueue, wav } from "../src/record/recordingQueue.ts";

const clip = (id, at = Date.now()) => ({ id, at, pcm: new Int16Array([1, -2, 5]).buffer });

test("rejected clips survive reopen without blocking later uploads or crossing pairings", async () => {
  const first = await openRecordingQueue("one");
  for (const code of [400, 409, 413]) {
    await first.add(clip(String(code)));
    await first.move(String(code), code);
  }
  await first.add(clip("later"));
  assert.equal((await first.first()).id, "later");
  await first.remove("later");
  first.close();
  const other = await openRecordingQueue("two");
  assert.equal((await other.failed()).length, 0);
  await other.remove("400", true);
  await other.move("409");
  other.close();
  const restored = await openRecordingQueue("one");
  assert.equal(await restored.count(), 0);
  assert.deepEqual((await restored.failed()).map(x => x.failure), [400, 409, 413]);
  await restored.move("409");
  assert.deepEqual((await restored.first()).pcm, clip("409").pcm);
  await restored.remove("400", true);
  assert.equal((await restored.failed()).length, 1);
  restored.close();
});

test("failed and active clips share storage and expiration limits", async () => {
  const q = await openRecordingQueue("limit");
  await q.add(clip("old", Date.now() - 86400001));
  await q.move("old", 413);
  for (let i = 0; i < 59; i++) assert.ok(await q.add(clip("clip" + i)));
  assert.equal(await q.add(clip("full")), false);
  q.close();
  const reopened = await openRecordingQueue("limit");
  assert.equal((await reopened.failed()).length, 0);
  assert.ok(await reopened.add(clip("free")));
  reopened.close();
});

test("WAV export preserves 16 kHz mono PCM", async () => {
  const { pcm } = clip("sample");
  const data = await wav(pcm).arrayBuffer();
  assert.equal(new DataView(data).getUint32(24, true), 16000);
  assert.equal(new DataView(data).getUint32(40, true), pcm.byteLength);
  assert.deepEqual(data.slice(44), pcm);
});
