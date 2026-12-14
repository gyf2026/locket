"use strict";

function errorCode(response) {
  return response.headers?.get("X-Locket-Error") || "";
}

const messages = {
  recording_unauthorized: "录音授权已失效，请重新配对。",
  recording_forbidden: "当前令牌没有录音权限，请重新配对。",
  recording_paused: "服务端已暂停接收，请在控制台恢复。",
  recording_disabled: "服务端已关闭录音接入，请在控制台开启。",
  recording_storage_full: "后端磁盘空间不足，请在后端释放空间，客户端将自动补传。",
  recording_save_failed: "后端未能保存录音，请检查后端磁盘空间和写入权限。录音已保留，将自动重试。",
  recording_unavailable: "暂时无法连接录音服务，将自动重试。",
  invalid_recording: "录音片段格式或时间无效。",
  recording_too_large: "录音片段超过大小限制。",
  recording_conflict: "录音片段编号冲突。",
  pairing_expired: "配对链接无效、已过期或已被使用，请在控制台重新生成。",
  pairing_conflict: "配对未完成，请在控制台生成新的配对链接。",
};

module.exports = { errorCode, messages };
