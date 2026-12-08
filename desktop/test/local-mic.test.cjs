"use strict";

const assert = require("node:assert/strict");
const { test } = require("node:test");
const { LocalMicHandoff } = require("../src/local-mic.cjs");

const server = "http://127.0.0.1:8765";

test("mic coordination only applies to local mode, even when a remote config uses localhost", () => {
  assert.equal(LocalMicHandoff.forConnection({ mode: "remote", server }, () => {}), null);
});

test("the local client uses the same lease to pause, renew, and release the backend mic", async () => {
  const sent = [];
  const handoff = LocalMicHandoff.forConnection({ mode: "local", server }, () => {}, async (url, options) => {
    sent.push({ url, method: options.method });
    assert.equal(options.redirect, "error");
    assert.equal(options.headers["X-Locket-Recorder"], "1");
    return { status: 204 };
  });
  try {
    await handoff.start();
    await handoff.renew();
  } finally {
    await handoff.stop();
  }
  assert.match(sent[0].url, /^http:\/\/127\.0\.0\.1:8765\/api\/recordings\/local-mic\/[a-f0-9]{32}$/);
  assert.deepEqual(sent, ["POST", "POST", "DELETE"].map(method => ({ method, url: sent[0].url })));
});

test("a temporarily unreachable backend does not prevent offline recording", async () => {
  const messages = [];
  const handoff = LocalMicHandoff.forConnection({ mode: "local", server }, text => messages.push(text), async () => {
    throw new Error("offline");
  });
  try {
    await handoff.start();
    assert.match(messages[0], /录音仍会在本机保存/);
  } finally {
    await handoff.stop();
  }
});
