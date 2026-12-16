const { test } = require("node:test");
const assert = require("node:assert/strict");
const { RecorderHealth } = require("../src/health.cjs");

test("maintenance suppresses transient disconnects, never storage or capacity", () => {
  const monitor = new RecorderHealth();
  monitor.maintenanceUntil = 90000;
  assert.equal(monitor.observe("offline", null, 0), null);
  assert.equal(monitor.observe("offline", null, 7000), null);
  assert.equal(monitor.observe("offline", { maxBytes: 100, pendingBytes: 90 }, 7100), "capacity");
  assert.equal(monitor.observe("storage", null, 7200), "storage");
  assert.equal(monitor.observe("storage", null, 7300), null);
  assert.equal(monitor.observe("ready", null, 7400), "");
  assert.equal(monitor.observe("offline", null, 91000), null);
  assert.equal(monitor.observe("offline", null, 97000), "offline");
  assert.equal(monitor.observe("protected", null, 98000), "access");
});
