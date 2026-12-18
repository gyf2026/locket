import test from "node:test";
import assert from "node:assert/strict";
import { createSerialQueue } from "../src/lib/asyncQueue.ts";

test("createSerialQueue executes tasks strictly in FIFO order even if earlier task is slower", async () => {
  const q = createSerialQueue();
  const events = [];

  const first = q.enqueue(async () => {
    events.push("start-1");
    await new Promise((resolve) => setTimeout(resolve, 25));
    events.push("end-1");
    return 1;
  });

  const second = q.enqueue(async () => {
    events.push("start-2");
    events.push("end-2");
    return 2;
  });

  assert.deepEqual(await Promise.all([first, second]), [1, 2]);
  assert.deepEqual(events, ["start-1", "end-1", "start-2", "end-2"]);
});

test("createSerialQueue continues running queued tasks after a failure", async () => {
  const q = createSerialQueue();
  const failing = q.enqueue(async () => {
    throw new Error("boom");
  });
  const recovering = q.enqueue(async () => "ok");

  await assert.rejects(failing, /boom/);
  assert.equal(await recovering, "ok");
});
