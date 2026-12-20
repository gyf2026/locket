"use strict";

const fs = require("node:fs/promises");
const path = require("node:path");
const { errorCode, messages } = require("./recording-errors.cjs");
const { createHash, randomBytes } = require("node:crypto");

const MAX_CLIP_BYTES = 60 * 32_000;
const MAX_CLIPS = 360;
const MAX_FAILED_CLIPS = 50;
const DEFAULT_MAX_BYTES = 60 * 60 * 32_000;
const FILE = /^(\d{13})-([a-f0-9]{24})\.pcm$/;
const PARTIAL = /\.pcm\.partial$/;

async function moveFileSafe(src, dst) {
  try {
    await fs.link(src, dst);
    await fs.unlink(src);
  } catch (error) {
    if (error.code === "EEXIST") {
      await fs.unlink(src);
      return;
    }
    if (["EPERM", "ENOTSUP", "EXDEV"].includes(error.code)) {
      await fs.rename(src, dst);
      return;
    }
    throw error;
  }
}

function partition(root, server, identity) {
  return path.join(root, createHash("sha256").update(server).update("\n").update(identity).digest("hex"));
}

class UploadQueue {
  constructor(root, config, send, onStatus, options = {}) {
    // Enabling Funnel changes credentials while the existing local queue stays on this machine.
    const identity = config.managedLocal ? "token:local"
      : config.recording_token && config.name ? `device:${config.name}` : `token:${config.recording_token || "local"}`;
    this.dir = partition(root, config.server, identity);
    this.legacyDir = partition(root, config.server, config.recording_token || "local");
    this.failedDir = path.join(this.dir, "failed");
    this.config = config;
    this.send = send;
    this.onStatus = onStatus;
    this.maxBytes = Number.isSafeInteger(options.maxBytes) && options.maxBytes > 0 ? options.maxBytes : DEFAULT_MAX_BYTES;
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
      await moveFileSafe(path.join(this.legacyDir, name), path.join(this.dir, name));
    }
    await this.recoverPartial();
  }

  async files() {
    return (await fs.readdir(this.dir)).filter(name => FILE.test(name)).sort();
  }

  // 待上传片段与正在写的中间存档,合计占用磁盘。
  async stored() {
    const all = await fs.readdir(this.dir);
    let bytes = 0;
    for (const name of all.filter(name => FILE.test(name) || PARTIAL.test(name))) {
      try {
        bytes += (await fs.stat(path.join(this.dir, name))).size;
      } catch (error) {
        if (error.code !== "ENOENT") throw error;
      }
    }
    return { names: all.filter(name => FILE.test(name)).sort(), partials: all.filter(name => PARTIAL.test(name)), bytes };
  }

  async status(error = this.error) {
    this.error = error;
    const failed = (await fs.readdir(this.failedDir)).filter(name => FILE.test(name)).length;
    const { names, bytes } = await this.stored();
    this.onStatus({
      pending: names.length, pendingBytes: bytes, maxBytes: this.maxBytes,
      failed, uploading: this.abort !== null, error, errorCode: this.errorCode,
    });
  }

  setMaxBytes(bytes) {
    if (!Number.isSafeInteger(bytes) || bytes <= 0) throw new Error("离线缓存时长无效。");
    this.maxBytes = bytes;
    void this.status().catch(() => {});
  }

  enqueue(pcm, startedAt, id = randomBytes(12).toString("hex"), final = true) {
    if (!(pcm instanceof ArrayBuffer) || pcm.byteLength <= 0 || pcm.byteLength % 2 || pcm.byteLength > MAX_CLIP_BYTES
      || !Number.isSafeInteger(startedAt) || startedAt < 1_577_836_800_000 || startedAt > Date.now() + 120_000
      || typeof id !== "string" || !/^[a-f0-9]{24}$/.test(id) || typeof final !== "boolean") {
      return Promise.reject(new Error("录音格式或时间无效。"));
    }
    const name = `${startedAt}-${id}.pcm`;
    const write = this.write.then(async () => {
      const { names, partials, bytes } = await this.stored();
      // 缓存写满后还允许写完正在录的那一段(最多一段),再往后才拒绝,所以"已满"之后不会再丢音频。
      const known = names.includes(name) || partials.includes(name + ".partial");
      if (names.length >= MAX_CLIPS || (!known && bytes >= this.maxBytes + MAX_CLIP_BYTES)) {
        throw new Error("录音缓存已满，请恢复连接后再录音。");
      }
      const file = path.join(this.dir, name);
      const partial = file + ".partial";
      const tempPath = file + ".tmp";
      const temp = await fs.open(tempPath, "w", 0o600);
      try {
        await temp.writeFile(Buffer.from(pcm));
        await temp.sync();
      } catch (err) {
        await temp.close().catch(() => {});
        await fs.unlink(tempPath).catch(() => {});
        throw err;
      }
      await temp.close();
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
    for (const entry of await fs.readdir(this.dir)) {
      if (entry.endsWith(".tmp")) {
        await fs.unlink(path.join(this.dir, entry)).catch(() => {});
        continue;
      }
      if (!entry.endsWith(".partial")) continue;
      const name = entry.slice(0, -".partial".length);
      if (!FILE.test(name)) continue;
      await moveFileSafe(path.join(this.dir, entry), path.join(this.dir, name));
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
          "Device-Now-Ms": String(Date.now()),
        };
        if (this.config.recording_token) headers.Authorization = `Bearer ${this.config.recording_token}`;
        await this.status(error);
        const res = await this.send(this.config.server + "/api/recordings", {
          method: "POST", headers, body: await fs.readFile(file), redirect: "error",
          credentials: "omit", signal: AbortSignal.any([signal, AbortSignal.timeout(180_000)]),
        });
        if (signal.aborted) break;
        const code = errorCode(res);
        if ([400, 409, 413].includes(res.status)) {
          await fs.rename(file, path.join(this.failedDir, name));
          const failedNames = (await fs.readdir(this.failedDir)).filter(n => FILE.test(n)).sort();
          while (failedNames.length > MAX_FAILED_CLIPS) {
            const oldest = failedNames.shift();
            await fs.unlink(path.join(this.failedDir, oldest)).catch(() => {});
          }
          error = messages[code] || `后端未接收这段录音（HTTP ${res.status}），原件留在本机。`;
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
          // Older servers report failed disk writes as 503 recording_unavailable.
          this.errorCode = res.status === 507 ? "recording_storage_full"
            : res.status === 503 && code === "recording_unavailable" ? "recording_save_failed"
            : code || "recording_unavailable";
          error = (code || res.status === 507) && messages[this.errorCode]
            || `后端暂未接收录音（HTTP ${res.status}），已保留待上传录音。`;
          if (["recording_paused", "recording_disabled"].includes(this.errorCode)) this.active = false;
          this.retryAt = Date.now() + (res.status === 507 ? 30_000 : 5_000);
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
