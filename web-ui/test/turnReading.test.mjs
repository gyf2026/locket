import test from "node:test";
import assert from "node:assert/strict";
import { createElement as h } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";

test("Journal renders tagged reports and turns as readable conversation", async (t) => {
  const vite = await createServer({
    configFile: false, esbuild: { jsx: "automatic" },
    server: { middlewareMode: true, hmr: false, ws: false, watch: null },
    optimizeDeps: { noDiscovery: true },
  });
  t.after(() => vite.close());
  const { TurnReading } = await vite.ssrLoadModule("/src/journal/TurnReading.tsx");
  const { I18nProvider, loadEnDict } = await vite.ssrLoadModule("/src/i18n/index.tsx");
  await loadEnDict();
  const render = (body, summary) => renderToStaticMarkup(h(I18nProvider, null, h(TurnReading, { body, summary })));
  const turn = JSON.stringify({ turn: { source: "original", user: "Check build", reply: "Build passed" } });
  for (const lang of ["zh", "en"]) {
    Object.defineProperty(globalThis, "localStorage", { configurable: true, value: { getItem: () => lang } });
    const html = render('[progress] Tests passed\r\n[next] Deploy\r\n' + turn);
    assert.match(html, /Check build.*Build passed.*Tests passed.*Deploy/s);
    assert.match(html, lang === "zh" ? /进展/ : /Progress/);
    assert.doesNotMatch(html, /\[progress\]|\[next\]|turn|暂无法解析|Unable to read/);
    assert.equal(render('[progress] Build passed（涉及:Demo）\n' + turn), render(turn));
    assert.match(render('[progress] Tests passed'), /Tests passed/);
    assert.doesNotMatch(render('[progress] {"internal":123}\n' + turn), /internal/);
    assert.doesNotMatch(render('[progress] Tests passed\n{"turn":', 'Safe summary'), /progress|turn/);
    assert.match(render('{"turn":'), lang === "zh" ? /暂无法解析/ : /Unable to read/);
  }
});
