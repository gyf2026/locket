"use strict";

const fs = require("node:fs/promises");
const path = require("node:path");
const { createHash, randomBytes } = require("node:crypto");

const MAX_CLIP_BYTES = 15 * 32_000;
const MAX_CLIPS = 360;
const FILE = /^(\d{13})-([a-f0-9]{24})\.pcm$/;

class UploadQueue {
  constructor(root, config, send, onStatus) {
    const partition = createHash("sha256").update(config.server).update("\n")
      .update(config.recording_token || "local").digest("hex");
    this.dir = path.join(root, partition);
    this.config = config;
    this.send = send;
    this.onStatus = onStatus;
    this.write = Promise.resolve();
    this.active = false;
    this.sending = false;
    this.retryAt = 0;
  }

  async initialize() {
    await fs.mkdir(this.dir, { recursive: true, mode: 0o700 });
    await this.status();
  }

  async files() {
    return (await fs.readdir(this.dir)).filter(name => FILE.test(name)).sort();
  }

  async status(error = "") {
    this.onStatus({ pending: (await this.files()).length, uploading: this.sending, error });
  }

  enqueue(pcm, startedAt) {
    if (!(pcm instanceof ArrayBuffer) || pcm.byteLength <= 0 || pcm.byteLength % 2 || pcm.byteLength > MAX_CLIP_BYTES
      || !Number.isSafeInteger(startedAt) || startedAt < 1_577_836_800_000 || startedAt > Date.now() + 120_000) {
      return Promise.reject(new Error("录音格式或时间无效。"));
    }
    const write = this.write.then(async () => {
      if ((await this.files()).length >= MAX_CLIPS) {
        throw new Error("待上传录音已满，请恢复连接后再录音。");
      }
      const name = `${startedAt}-${randomBytes(12).toString("hex")}.pcm`;
      const file = path.join(this.dir, name);
      await fs.writeFile(file + ".tmp", Buffer.from(pcm), { flag: "wx", mode: 0o600 });
      await fs.rename(file + ".tmp", file);
      await this.status();
    });
    this.write = write.catch(() => {});
    return write;
  }

  async pump() {
    if (!this.active || this.sending || Date.now() < this.retryAt) return;
    this.sending = true;
    let error = "";
    try {
      for (const name of await this.files()) {
        if (!this.active) break;
        const [, at, id] = FILE.exec(name);
        const file = path.join(this.dir, name);
        const headers = {
          "Content-Type": "application/octet-stream", "Recording-Id": id, "Recorded-At-Ms": at,
        };
        if (this.config.recording_token) headers.Authorization = `Bearer ${this.config.recording_token}`;
        await this.status();
        const res = await this.send(this.config.server + "/api/recordings", {
          method: "POST", headers, body: await fs.readFile(file), redirect: "error",
          credentials: "omit", signal: AbortSignal.timeout(90_000),
        });
        if (res.status !== 204) {
          if ([401, 403].includes(res.status)) throw new Error("上传权限已失效，请重新导入配置。");
          throw new Error(`后端暂未接收录音（HTTP ${res.status}），已保留待上传录音。`);
        }
        await fs.unlink(file);
      }
    } catch (err) {
      this.retryAt = Date.now() + 5_000;
      error = err instanceof Error && err.message.includes("录音") ? err.message : "连接中断，已保留待上传录音。";
    } finally {
      this.sending = false;
      await this.status(error);
    }
  }

  start() {
    this.active = true;
    this.retryAt = 0;
  }

  deactivate() {
    this.active = false;
  }
}

module.exports = { UploadQueue };
