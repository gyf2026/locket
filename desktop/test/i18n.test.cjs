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
});
