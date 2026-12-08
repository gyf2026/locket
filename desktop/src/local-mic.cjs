"use strict";

const { randomBytes } = require("node:crypto");

class LocalMicHandoff {
  static forConnection(config, report, send = fetch) {
    if (config.mode !== "local") return null;
    return new LocalMicHandoff(config.server, report, send);
  }

  constructor(server, report, send) {
    this.url = `${server}/api/recordings/local-mic/${randomBytes(16).toString("hex")}`;
    this.report = report;
    this.send = send;
  }

  async request(method) {
    try {
      const response = await this.send(this.url, {
        method, headers: { "X-Locket-Recorder": "1" }, redirect: "error", signal: AbortSignal.timeout(3_000),
      });
      return response.status;
    } catch {
      return 0;
    }
  }

  renew() {
    if (this.pending) return this.pending;
    this.pending = this.request("POST").then(status => {
      if (status !== this.lastStatus && !this.stopped) {
        if (status === 404) this.report("本机后端需要更新，当前无法自动暂停它的麦克风。");
        else if (status === 204) this.report("已连接");
        else if (status !== 409 || this.lastStatus !== undefined) this.report("暂时无法协调本机后端麦克风，录音仍会在本机保存。");
      }
      this.lastStatus = status;
      return status;
    }).finally(() => { this.pending = undefined; });
    return this.pending;
  }

  async start() {
    if (await this.renew() === 409) throw new Error("另一录音客户端正在使用本机麦克风，请稍后重试。");
    if (!this.stopped) this.timer = setInterval(() => { void this.renew(); }, 8_000).unref();
  }

  async stop() {
    this.stopped = true;
    clearInterval(this.timer);
    await this.pending;
    if (this.lastStatus !== 404 && this.lastStatus !== 409) await this.request("DELETE");
  }
}

module.exports = { LocalMicHandoff };
