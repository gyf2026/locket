"use strict";

const assert = require("node:assert/strict");
const { test } = require("node:test");
const { translateRecorder } = require("../src/i18n.js");

test("the recorder can switch languages without losing live connection and upload details", () => {
  assert.equal(translateRecorder("已连接", "zh"), "已连接");
  assert.equal(translateRecorder("已连接", "en"), "Connected");
  assert.equal(translateRecorder("待上传 1 段", "en"), "1 recording pending");
  assert.equal(translateRecorder("待上传 2 段", "en"), "2 recordings pending");
  assert.equal(translateRecorder("后端暂未接收录音（HTTP 503），已保留待上传录音。", "en"),
    "The server returned HTTP 503. Pending recordings have been saved.");
  assert.equal(translateRecorder("本机后端尚未就绪，请查看 C:\\path\\backend.log。", "en"),
    "The local server is still unavailable. See C:\\path\\backend.log.");
  assert.equal(translateRecorder("重新授权", "en"), "Reauthorize");
  assert.equal(translateRecorder("未连接", "en"), "Disconnected");
  assert.equal(translateRecorder("本机", "en"), "Local");
  assert.equal(translateRecorder("局域网", "en"), "LAN");
  assert.equal(translateRecorder("公网", "en"), "Public");
  assert.equal(translateRecorder("取消", "en"), "Cancel");
  assert.equal(translateRecorder("无法连接后端，将自动重试", "en"),
    "Unable to reach server; retrying automatically");
});
