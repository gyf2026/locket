"use strict";

// Local recorder state is available even when HTTP and MCP are both down.
class RecorderHealth {
  constructor() {
    this.reset();
  }
  reset() {
    this.downSince = null;
    this.maintenanceUntil = 0;
    this.current = "";
  }
  observe(probe, queue, now = Date.now()) {
    if (probe === "offline") this.downSince ??= now;
    else this.downSince = null;
    const next = probe === "storage" || queue?.errorCode === "recording_storage_full" ? "storage"
      : ["protected", "disabled"].includes(probe) || ["recording_unauthorized", "recording_forbidden"].includes(queue?.errorCode) ? "access"
      : queue?.maxBytes && queue.pendingBytes >= 0.9 * queue.maxBytes ? "capacity"
      : this.downSince !== null && now - this.downSince >= 6000 && now >= this.maintenanceUntil ? "offline" : "";
    if (next === this.current) return null;
    this.current = next;
    return next;
  }
}
const labels = {
  storage: ["后端存储空间不足，请检查磁盘。", "Backend storage full. Check disk space."],
  access: ["上传暂停，请检查录音授权。", "Upload paused. Check recorder permissions."],
  capacity: ["离线录音缓存已用 90% 以上。", "Offline recording cache is at least 90% full."],
  offline: ["后端离线，请检查连接。", "Backend offline. Check the connection."],
};
module.exports = { RecorderHealth, labels };
