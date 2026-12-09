"use strict";

// 声纹录入的朗读文本由服务端维护(GET /api/recordings/voice-sample)。
// 下面的内置文本只用于不支持该接口的旧后端,平时不会用到。
const FALLBACK_TEXT = "以下是录制声纹，不需要保存到记忆。清晨的风吹过街角，路边的小店刚刚开门。我沿着河边慢慢走，看见树影落在水面上。走过那座小桥之后，我停下来听了一会儿鸟叫。";

async function fetchSampleText(send, server, token) {
  const headers = token ? { Authorization: `Bearer ${token}` } : {};
  try {
    const res = await send(`${server}/api/recordings/voice-sample`, {
      headers, redirect: "error", credentials: "omit", signal: AbortSignal.timeout(5_000),
    });
    if (res.ok) {
      const text = (await res.json())?.sample_text;
      if (typeof text === "string" && text) return { text, fromServer: true };
    }
  } catch {
    // 旧后端或网络异常:回退到内置文本,保证声纹录入仍可用。
  }
  return { text: FALLBACK_TEXT, fromServer: false };
}

module.exports = { FALLBACK_TEXT, fetchSampleText };
