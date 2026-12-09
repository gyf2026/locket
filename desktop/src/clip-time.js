"use strict";

// 片段时间戳:一次录音会话内用单调时钟,系统时钟被改动或休眠唤醒后重新对齐。
// 这样一段录音的各片段时间不会被中途校时打乱;设备时钟整体不准时,再由服务端按偏差校正。
function createClipClock(now, mono, resyncMs = 2000) {
  let offset = null;
  return function clipNow() {
    const wall = now();
    const tick = mono();
    const current = wall - tick;
    if (offset === null || Math.abs(current - offset) > resyncMs) offset = current;
    return Math.round(tick + offset);
  };
}

if (typeof module !== "undefined") module.exports = { createClipClock };
