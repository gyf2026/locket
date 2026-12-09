"use strict";

const fs = require("node:fs/promises");
const path = require("node:path");
const { errorCode, messages } = require("./recording-errors.cjs");
const { createHash, randomBytes } = require("node:crypto");

const MAX_CLIP_BYTES = 15 * 32_000;
const MAX_CLIPS = 360;
const FILE = /^(\d{13})-([a-f0-9]{24})\.pcm$/;

function partition(root, server, identity) {
  return path.join(root, createHash("sha256").update(server).update("\n").update(identity).digest("hex"));
}

class UploadQueue {
  constructor(root, config, send, onStatus) {
    const identity = config.recording_token && config.name ? `device:${config.name}` : `token:${config.recording_token || "local"}`;
    this.dir = partition(root, config.server, identity);
    this.legacyDir = partition(root, config.server, config.recording_token || "local");
    this.failedDir = path.join(this.dir, "failed");
    this.config = config;
    this.send = send;
    this.onStatus = onStatus;
    this.write = Promise.resolve();
    this.active = false;
    this.pumping = null;
    this.abort = null;
    this.retryAt = 0;
    this.error = "";
    this.errorCode = "";
  }

  async initialize() {
    await fs.mkdir(this.dir, { recursive: true, mode: 0o700 });
    await fs.mkdir(this.failedDir, { recursive: true, mode: 0o700 });
    const previous = await fs.readdir(this.legacyDir).catch(error => {
      if (error.code === "ENOENT") return [];
      throw error;
    });
    for (const name of previous.filter(name => FILE.test(name))) {
      const original = path.join(this.legacyDir, name);
      try {
        await fs.link(original, path.join(this.dir, name));
      } catch (error) {
        if (error.code !== "EEXIST") throw error;
      }
      await fs.unlink(original);
    }
    await this.recoverPartial();
  }

  async files() {
    return (await fs.readdir(this.dir)).filter(name => FILE.test(name)).sort();
  }

  async status(error = this.error) {
    this.error = error;
    const failed = (await fs.readdir(this.failedDir)).filter(name => FILE.test(name)).length;
    const pending = (await this.files()).length;
    this.onStatus({ pending, failed, uploading: this.abort !== null, error, errorCode: this.errorCode });
  }

  enqueue(pcm, startedAt, id = randomBytes(12).toString("hex"), final = true) {
    if (!(pcm instanceof ArrayBuffer) || pcm.byteLength <= 0 || pcm.byteLength % 2 || pcm.byteLength > MAX_CLIP_BYTES
      || !Number.isSafeInteger(startedAt) || startedAt < 1_577_836_800_000 || startedAt > Date.now() + 120_000
      || typeof id !== "string" || !/^[a-f0-9]{24}$/.test(id) || typeof final !== "boolean") {
      return Promise.reject(new Error("录音格式或时间无效。"));
    }
    const write = this.write.then(async () => {
      if ((await this.files()).length >= MAX_CLIPS) {
        throw new Error("待上传录音已满，请恢复连接后再录音。");
      }
      const file = path.join(this.dir, `${startedAt}-${id}.pcm`);
      const partial = file + ".partial";
      const tempPath = file + ".tmp";
      const temp = await fs.open(tempPath, "w", 0o600);
      try {
        await temp.writeFile(Buffer.from(pcm));
        await temp.sync();
      } finally {
        await temp.close();
      }
      await fs.rename(tempPath, partial);
      if (final) await fs.rename(partial, file);
    });
    this.write = write.catch(() => {});
    if (!final) return write;
    // A status refresh is separate from the durable-write acknowledgement.
    return write.then(() => {
      void this.status().catch(() => {});
    });
  }

  async recoverPartial() {
    await this.write;
    for (const partial of await fs.readdir(this.dir)) {
      if (!partial.endsWith(".partial")) continue;
      const name = partial.slice(0, -".partial".length);
      if (!FILE.test(name)) continue;
      const original = path.join(this.dir, partial);
      try {
        await fs.link(original, path.join(this.dir, name));
      } catch (error) {
        if (error.code !== "EEXIST") throw error;
      }
      await fs.unlink(original);
    }
    await this.status();
  }

  pump() {
    if (this.pumping) return this.pumping;
    if (!this.active || Date.now() < this.retryAt) return Promise.resolve();
    this.abort = new AbortController();
    this.pumping = this.upload(this.abort.signal).finally(() => { this.pumping = null; });
    return this.pumping;
  }

  async upload(signal) {
    let error = this.error;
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
          credentials: "omit", signal: AbortSignal.any([signal, AbortSignal.timeout(90_000)]),
        });
        if (signal.aborted) break;
        const code = errorCode(res);
        if ([400, 409, 413].includes(res.status)) {
          await fs.rename(file, path.join(this.failedDir, name));
          error = messages[code] || `有录音无法上传（HTTP ${res.status}），原件已保留。`;
          this.errorCode = "";
          continue;
        }
        if (res.status !== 204) {
          if ([401, 403].includes(res.status)) {
            this.active = false;
            this.errorCode = code || (res.status === 401 ? "recording_unauthorized" : "recording_forbidden");
            error = messages[this.errorCode];
            break;
          }
          this.errorCode = code || (res.status === 503 ? "recording_paused" : "recording_unavailable");
          error = messages[this.errorCode];
          if (["recording_paused", "recording_disabled"].includes(this.errorCode)) this.active = false;
          this.retryAt = Date.now() + 5_000;
          break;
        }
        await fs.unlink(file);
        this.errorCode = "";
        error = "";
      }
    } catch {
      if (!signal.aborted) {
        this.retryAt = Date.now() + 5_000;
        this.errorCode = "recording_unavailable";
        error = messages.recording_unavailable;
      }
    } finally {
      this.abort = null;
      await this.status(error);
    }
  }

  start() {
    if (!this.active) {
      this.error = "";
      this.errorCode = "";
    }
    this.active = true;
    this.retryAt = 0;
  }

  async deactivate() {
    this.active = false;
    this.abort?.abort();
    await this.pumping;
  }
}

module.exports = { UploadQueue };
