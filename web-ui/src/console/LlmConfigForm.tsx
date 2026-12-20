import { useEffect, useMemo, useRef, useState } from "react";
import { ChevronDown, ExternalLink, KeyRound, Play, RefreshCw, Save } from "lucide-react";
import { Badge } from "../components/Badge";
import { Button } from "../components/Button";
import { CheckboxRow } from "../components/CheckboxRow";
import { useToast } from "../components/Toast";
import { useI18n } from "../i18n";
import { apiPost, getAdminToken, makeRequestGuard } from "../lib/api";
import type { LlmPreset, SettingsResponse } from "../lib/types";
import type { LiveStatusState } from "../lib/useLiveStatus";
import {
  buildFallbackPayload,
  CURRENT_ENDPOINT_ID,
  FallbackConfigSection,
  initFallbackDraft,
  isLikelyLocalUrl,
  resolveFallbackDraft,
  type CurrentEndpointOption,
  type FallbackDraft,
} from "./FallbackConfigSection";
import { useConsoleAction } from "./consoleHelpers";

export interface LlmConfigFormProps {
  settings: SettingsResponse;
  live: LiveStatusState;
  initialProviderId?: string;
  onSaved?: () => void;
}

export function LlmConfigForm({
  settings,
  live,
  initialProviderId,
  onSaved,
}: LlmConfigFormProps) {
  const { t, tb } = useI18n();
  const { showError } = useToast();
  const act = useConsoleAction(live);

  const presets = settings.llm.presets;
  const startId = initialProviderId || settings.llm.provider || settings.llm.default;
  const [selectedId, setSelectedId] = useState<string>(() => {
    return presets.find((p) => p.id === startId)?.id ?? presets[0]?.id ?? "";
  });

  const currentPreset: LlmPreset | undefined = useMemo(
    () => presets.find((p) => p.id === selectedId) ?? presets[0],
    [presets, selectedId],
  );

  const [apiKeyInput, setApiKeyInput] = useState("");
  const [baseUrlInput, setBaseUrlInput] = useState(() =>
    startId === settings.llm.provider ? settings.llm.base_url : "",
  );
  const [modelValue, setModelValue] = useState(() => {
    const initial = presets.find((p) => p.id === startId) ?? presets[0];
    if (initial && initial.id === settings.llm.provider && settings.llm.model) {
      return settings.llm.model;
    }
    return initial?.suggested || "";
  });
  const modelInput = useRef<HTMLInputElement>(null);
  const modelsContainerRef = useRef<HTMLDivElement>(null);
  const [showModels, setShowModels] = useState(false);
  const [modelFilter, setModelFilter] = useState("");
  const [availableModels, setAvailableModels] = useState<string[]>([]);
  const [consentChecked, setConsentChecked] = useState(() => currentPreset?.consented ?? false);
  const [statusMessage, setStatusMessage] = useState("");
  const [loadingModels, setLoadingModels] = useState(false);
  const [testing, setTesting] = useState(false);
  const [saving, setSaving] = useState(false);
  const [oauthBusy, setOauthBusy] = useState(false);
  const [modelsGuard] = useState(() => makeRequestGuard());
  const [testGuard] = useState(() => makeRequestGuard());
  const [ctxWindow, setCtxWindow] = useState(() => String(settings.llm.context_window ?? 0));
  const [outTokens, setOutTokens] = useState(() => String(settings.llm.output_tokens ?? 0));
  const [fallbackDraft, setFallbackDraft] = useState<FallbackDraft>(() =>
    initFallbackDraft(
      settings.llm.fallback,
      settings.llm.existing_endpoints ?? [],
      settings.llm.provider || "custom",
    ),
  );

  useEffect(() => {
    setCtxWindow(String(settings.llm.context_window ?? 0));
    setOutTokens(String(settings.llm.output_tokens ?? 0));
  }, [settings.llm.context_window, settings.llm.output_tokens]);

  // Sync fallback draft when settings reload from server.
  useEffect(() => {
    setFallbackDraft(
      initFallbackDraft(
        settings.llm.fallback,
        settings.llm.existing_endpoints ?? [],
        settings.llm.provider || "custom",
      ),
    );
  }, [
    settings.llm.provider,
    settings.llm.existing_endpoints,
    settings.llm.fallback?.enabled,
    settings.llm.fallback?.provider,
    settings.llm.fallback?.base_url,
    settings.llm.fallback?.model,
    settings.llm.fallback?.same_endpoint,
    settings.llm.fallback?.consent,
  ]);

  const primaryIsLocal =
    currentPreset?.id === "custom" ? isLikelyLocalUrl(baseUrlInput) : Boolean(currentPreset?.local);

  // 每次渲染都读一次：令牌可能在登录后变化，不能只算一次。
  const isLocalHostNoToken = (() => {
    if (typeof window === "undefined") return false;
    const host = window.location.hostname;
    return !getAdminToken() && (host === "localhost" || host === "127.0.0.1" || host === "[::1]");
  })();

  useEffect(() => {
    if (!currentPreset) return;
    modelsGuard.abort();
    testGuard.abort();
    setLoadingModels(false);
    setTesting(false);
    setApiKeyInput("");
    setBaseUrlInput(currentPreset.id === settings.llm.provider ? settings.llm.base_url : "");
    const nextModel =
      currentPreset.id === settings.llm.provider && settings.llm.model
        ? settings.llm.model
        : currentPreset.suggested || "";
    setModelValue(nextModel);
    setAvailableModels([]);
    setShowModels(false);
    setModelFilter("");
    setConsentChecked(Boolean(currentPreset.consented));
    setStatusMessage("");

    if (!currentPreset.local) return;
    const { signal, isCurrent } = modelsGuard.next();
    setLoadingModels(true);
    apiPost<{ models: string[]; suggested?: string }>(
      "/api/admin/llm/models",
      {
        provider: currentPreset.id,
        base_url: null,
        api_key: null,
      },
      undefined,
      signal,
    )
      .then((res) => {
        if (!isCurrent()) return;
        const list = res.models ?? [];
        setAvailableModels(list);
        const target = list.includes(nextModel) ? nextModel : res.suggested;
        if (target) {
          setModelValue(target);
        } else if (!nextModel.trim() && list.length > 0) {
          setModelValue(list[0]);
        }
        if (list.length > 0) {
          setStatusMessage(
            t("找到 {0} 个模型", list.length) +
              (res.suggested ? t(",推荐 {0}", res.suggested) : ""),
          );
        } else {
          setStatusMessage(t("已连接本机 Ollama，但尚未拉取模型（可运行 ollama pull qwen3:4b）"));
        }
      })
      .catch(() => {
        if (!isCurrent()) return;
        setStatusMessage(t("未检测到本机 Ollama 服务，请先启动 Ollama 后点「读取模型列表」"));
      })
      .finally(() => {
        if (isCurrent()) setLoadingModels(false);
      });

    return () => {
      modelsGuard.abort();
      testGuard.abort();
      setLoadingModels(false);
      setTesting(false);
    };
  }, [currentPreset, modelsGuard, testGuard, settings.llm.provider, settings.llm.base_url, settings.llm.model, t]);

  if (!currentPreset) return null;

  const buildPayloadBase = () => ({
    provider: currentPreset.id,
    base_url: currentPreset.id === "custom" ? baseUrlInput.trim() : null,
    api_key: apiKeyInput.trim() || null,
  });

  const handleLoadModels = async (quiet = false) => {
    const { signal, isCurrent } = modelsGuard.next();
    setLoadingModels(true);
    setStatusMessage(t("读取中…"));
    try {
      const res = await apiPost<{ models: string[]; suggested?: string }>(
        "/api/admin/llm/models",
        buildPayloadBase(),
        undefined,
        signal,
      );
      if (!isCurrent()) return;
      const list = res.models ?? [];
      setAvailableModels(list);
      setShowModels(!quiet && list.length > 0);
      const target = list.includes(modelValue) ? modelValue : res.suggested;
      if (target) {
        setModelValue(target);
      } else if (!modelValue.trim() && list.length > 0) {
        setModelValue(list[0]);
      }
      setStatusMessage(
        t("找到 {0} 个模型", list.length) + (res.suggested ? t(",推荐 {0}", res.suggested) : ""),
      );
    } catch (err) {
      if (!isCurrent()) return;
      setStatusMessage("");
      if (!quiet) {
        showError(err);
      }
    } finally {
      if (isCurrent()) setLoadingModels(false);
    }
  };

  const handleTest = async () => {
    if (!primaryIsLocal && !consentChecked) {
      setStatusMessage(t("请先勾选允许向该服务端点发送测试样例"));
      return;
    }
    const { signal, isCurrent } = testGuard.next();
    setTesting(true);
    setStatusMessage(t("测试中…"));
    try {
      const res = await apiPost<{ reply: string }>(
        "/api/admin/llm/test",
        {
          ...buildPayloadBase(),
          model: modelValue.trim(),
        },
        undefined,
        signal,
      );
      if (!isCurrent()) return;
      setStatusMessage(t("测试成功,模型回复:") + (res.reply ?? ""));
    } catch (err) {
      if (!isCurrent()) return;
      setStatusMessage("");
      showError(err);
    } finally {
      if (isCurrent()) setTesting(false);
    }
  };

  const buildFallbackProbePayload = (draft: FallbackDraft) => {
    if (draft.reuseExisting) {
      if (draft.reuseTarget === CURRENT_ENDPOINT_ID) {
        return { ...buildPayloadBase(), fallback: false };
      }
      return { provider: "", base_url: null, api_key: null, reuse_endpoint: draft.reuseTarget, fallback: true };
    }
    return {
      provider: draft.provider || "custom",
      base_url: draft.provider === "custom" ? draft.baseUrl.trim() || null : null,
      api_key: draft.apiKey.trim() || null,
      fallback: true,
    };
  };

  const handleLoadFallbackModels = async (draft: FallbackDraft) => {
    return apiPost<{ models: string[]; suggested?: string }>(
      "/api/admin/llm/models",
      buildFallbackProbePayload(draft),
    );
  };

  const handleTestFallbackModel = async (draft: FallbackDraft) => {
    return apiPost<{ reply?: string }>("/api/admin/llm/test", {
      ...buildFallbackProbePayload(draft),
      model: draft.model.trim(),
    });
  };

  const handleSave = async () => {
    if (!primaryIsLocal && !consentChecked) {
      setStatusMessage(t("请先勾选允许向该服务端点发送测试样例"));
      return;
    }
    const existingList = settings.llm.existing_endpoints ?? [];
    const currentUrl = currentPreset.id === "custom" ? baseUrlInput.trim() : currentPreset.base_url;
    const currentEp: CurrentEndpointOption | null =
      !currentUrl && currentPreset.id === "custom"
        ? null
        : {
            provider: currentPreset.id,
            providerLabel: currentPreset.name,
            baseUrl: currentUrl,
            isLocal: primaryIsLocal,
            consent: Boolean(primaryIsLocal || consentChecked),
            hasKey: Boolean(apiKeyInput.trim() || currentPreset.key.set),
            keyHint: apiKeyInput.trim() ? "" : currentPreset.key.hint,
            label: t("当前主接入点（{0}）", tb(currentPreset.name)),
          };
    const effectiveFallback = resolveFallbackDraft(fallbackDraft, currentEp, existingList);
    if (effectiveFallback.enabled) {
      if (!effectiveFallback.model.trim()) {
        setStatusMessage(t("请输入备用模型名称"));
        return;
      }
      const reusingCurrent =
        effectiveFallback.reuseExisting && effectiveFallback.reuseTarget === CURRENT_ENDPOINT_ID;
      const reusingOther = effectiveFallback.reuseExisting && !reusingCurrent
        ? existingList.find((e) => e.id === effectiveFallback.reuseTarget)
        : undefined;
      const fbPreset = presets.find((p) => p.id === effectiveFallback.provider);
      const fbLocal = reusingCurrent
        ? primaryIsLocal
        : reusingOther
          ? reusingOther.is_local
          : effectiveFallback.provider === "custom"
            ? isLikelyLocalUrl(effectiveFallback.baseUrl)
            : Boolean(fbPreset?.local);
      const fbNeedsConsent =
        !fbLocal && !reusingCurrent && !(reusingOther && reusingOther.consent);
      if (fbNeedsConsent && !effectiveFallback.consent) {
        setStatusMessage(t("请先勾选允许向该云端备用端点发送数据"));
        return;
      }
    }
    setSaving(true);
    try {
      const cw = Math.max(0, Number.parseInt(ctxWindow, 10) || 0);
      const ot = Math.max(0, Number.parseInt(outTokens, 10) || 0);
      const res = await act(
        () =>
          apiPost("/api/admin/llm", {
            ...buildPayloadBase(),
            model: modelValue.trim(),
            consent: consentChecked,
            context_window: cw,
            output_tokens: ot,
            fallback: buildFallbackPayload(effectiveFallback),
          }),
        t("已保存,马上生效"),
      );
      if (res) {
        onSaved?.();
      }
    } finally {
      setSaving(false);
    }
  };

  const handleOpenRouterLogin = async () => {
    setOauthBusy(true);
    try {
      const res = await apiPost<{ url: string }>("/api/admin/llm/openrouter/start", {});
      if (res.url) {
        window.location.href = res.url;
      } else {
        setOauthBusy(false);
      }
    } catch (err) {
      showError(err);
      setOauthBusy(false);
    }
  };

  useEffect(() => {
    if (!showModels) return;
    const onPointerDown = (e: MouseEvent) => {
      if (modelsContainerRef.current && !modelsContainerRef.current.contains(e.target as Node)) {
        setShowModels(false);
      }
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.stopPropagation();
        setShowModels(false);
      }
    };
    document.addEventListener("mousedown", onPointerDown);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("mousedown", onPointerDown);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [showModels]);

  const filteredModels = useMemo(() => {
    const q = modelFilter.trim().toLowerCase();
    if (!q) return availableModels;
    return availableModels.filter((m) => m.toLowerCase().includes(q));
  }, [availableModels, modelFilter]);

  const needsKey = currentPreset.auth !== "none";


  return (
    <div className="space-y-4">
      <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-3">
        {presets.map((preset) => {
          const active = preset.id === currentPreset.id;
          return (
            <button
              key={preset.id}
              type="button"
              aria-pressed={active}
              disabled={saving || testing || oauthBusy}
              onClick={() => setSelectedId(preset.id)}
              className={`flex flex-col items-start rounded-lg border px-3 py-2.5 text-left transition-colors cursor-pointer disabled:opacity-60 ${
                active
                  ? "border-[var(--accent)] bg-[var(--accent-soft)]"
                  : "border-[var(--border-hairline)] bg-[var(--bg-canvas)] hover:border-[var(--text-muted)]/40 hover:bg-[var(--bg-secondary)]"
              }`}
            >
              <div className="flex w-full items-center justify-between gap-1">
                <span className="truncate text-sm font-semibold text-[var(--text-primary)]">
                  {tb(preset.name)}
                </span>
                {preset.id === settings.llm.provider && settings.llm.enabled && (
                  <Badge tone="accent">{t("当前")}</Badge>
                )}
              </div>
              <div className="mt-1 text-xs leading-snug text-[var(--text-muted)]">
                {preset.local
                  ? t("本地")
                  : preset.id === "custom"
                    ? t("OpenAI 兼容地址")
                    : t("云端")}
                {preset.key.set ? t(" · 已有密钥") : ""}
                {preset.consented ? t(" · 已确认") : ""}
              </div>
            </button>
          );
        })}
      </div>

      <div className="space-y-3 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] p-4">
        {currentPreset.id === "custom" ? (
          <label className="block space-y-1">
            <span className="text-xs font-medium text-[var(--text-muted)]">Base URL</span>
            <input
              type="text"
              className="lk-input w-full text-sm"
              placeholder="https://…/v1"
              value={baseUrlInput}
              onChange={(e) => setBaseUrlInput(e.target.value)}
            />
          </label>
        ) : (
          <div className="text-xs text-[var(--text-muted)]">
            {t("地址:")}
            <code className="break-all font-mono text-[var(--text-primary)]">{currentPreset.base_url}</code>
          </div>
        )}

        {currentPreset.local && (
          <p className="m-0 text-xs leading-relaxed text-[var(--text-muted)]">
            {t("需要先在电脑上安装并运行 Ollama,并拉取一个模型(例如 ollama pull qwen3:4b)。")}{" "}
            {currentPreset.key_url && (
              <a
                href={currentPreset.key_url}
                target="_blank"
                rel="noopener"
                className="inline-flex items-center gap-1 text-[var(--accent-fg)] hover:underline"
              >
                <span>{t("下载 Ollama")}</span>
                <ExternalLink className="h-3 w-3" aria-hidden="true" />
              </a>
            )}
          </p>
        )}

        {needsKey && (
          <div className="space-y-1.5">
            <label className="block space-y-1">
              <span className="flex items-center gap-1.5 text-xs font-medium text-[var(--text-muted)]">
                <KeyRound className="h-3.5 w-3.5" aria-hidden="true" />
                <span>
                  API Key{currentPreset.auth === "optional" ? t("(可选)") : ""}
                </span>
              </span>
              <input
                type="password"
                autoComplete="off"
                className="lk-input w-full text-sm"
                placeholder={
                  currentPreset.key.set
                    ? t("已保存 {0},留空则不修改", currentPreset.key.hint)
                    : t("粘贴 API Key")
                }
                value={apiKeyInput}
                onChange={(e) => setApiKeyInput(e.target.value)}
                onBlur={() => {
                  if (apiKeyInput.trim() && availableModels.length === 0 && !loadingModels) {
                    void handleLoadModels(true);
                  }
                }}
              />
            </label>
            {currentPreset.key_url && (
              <div>
                <a
                  href={currentPreset.key_url}
                  target="_blank"
                  rel="noopener"
                  className="inline-flex items-center gap-1 text-xs text-[var(--accent-fg)] hover:underline"
                >
                  <span>{t("去获取密钥")}</span>
                  <ExternalLink className="h-3 w-3" aria-hidden="true" />
                </a>
              </div>
            )}
          </div>
        )}

        {currentPreset.oauth && (
          <div>
            {isLocalHostNoToken ? (
              <Button size="sm" disabled={oauthBusy} onClick={handleOpenRouterLogin}>
                <ExternalLink className="h-3.5 w-3.5" aria-hidden="true" />
                <span>{t("用 OpenRouter 账号登录(自动取得密钥)")}</span>
              </Button>
            ) : (
              <p className="m-0 text-xs leading-relaxed text-[var(--text-muted)]">
                {t("用令牌访问时不能使用 OpenRouter 登录(Docker 也是这种情况),请在 openrouter.ai 创建 API Key 后粘贴到上面。")}
              </p>
            )}
          </div>
        )}

        <div ref={modelsContainerRef} className="space-y-1.5">
          <div className="text-xs font-medium text-[var(--text-muted)]">{t("模型")}</div>
          <div className="flex flex-wrap items-center gap-2">
            <Button disabled={loadingModels} onClick={() => void handleLoadModels(false)}>
              <RefreshCw
                className={`h-3.5 w-3.5 ${loadingModels ? "animate-spin" : ""}`}
                aria-hidden="true"
              />
              <span>{t("读取模型列表")}</span>
            </Button>

            {availableModels.length > 0 && (
              <Button
                aria-expanded={showModels}
                onClick={() => {
                  setShowModels((prev) => {
                    const next = !prev;
                    if (next) setModelFilter("");
                    return next;
                  });
                }}
              >
                <ChevronDown className={`h-4 w-4 ${showModels ? "rotate-180" : ""}`} aria-hidden="true" />
                {t("从 {0} 个模型中选择", availableModels.length)}
              </Button>
            )}
            <input
              type="text"
              ref={modelInput}
              aria-label={t("模型")}
              className="lk-input min-w-48 flex-1 font-mono text-sm"
              placeholder={t("或直接输入模型名")}
              value={modelValue}
              onChange={(e) => setModelValue(e.target.value)}
            />
          </div>
          {showModels && availableModels.length > 0 && (
            <div className="overflow-hidden rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-elevated)] shadow-md">
              <div className="border-b border-[var(--border-hairline)] p-2">
                <input
                  type="search"
                  value={modelFilter}
                  onChange={(e) => setModelFilter(e.target.value)}
                  placeholder={t("筛选模型…")}
                  aria-label={t("筛选模型…")}
                  className="lk-input w-full text-xs"
                />
              </div>
              <div className="max-h-52 overflow-y-auto overscroll-contain">
                {filteredModels.length === 0 ? (
                  <p className="m-0 px-3 py-3 text-center text-xs text-[var(--text-muted)]">
                    {t("没有匹配的模型")}
                  </p>
                ) : (
                  filteredModels.map((model) => (
                    <button
                      key={model}
                      type="button"
                      aria-pressed={model === modelValue}
                      className="block w-full cursor-pointer px-3 py-2 text-left font-mono text-sm break-all hover:bg-[var(--bg-canvas)] aria-pressed:text-[var(--accent-fg)] aria-pressed:font-semibold"
                      onClick={() => {
                        setModelValue(model);
                        setShowModels(false);
                        modelInput.current?.focus({ preventScroll: true });
                      }}
                    >
                      {model}
                    </button>
                  ))
                )}
              </div>
            </div>
          )}
        </div>

        {!primaryIsLocal && (
          <CheckboxRow
            checked={consentChecked}
            onChange={setConsentChecked}
            label={t(
              "我了解:启用后,转写文本、摘要和画像会发送到 {0}({1}),用于整理记忆和回答问题。录音本身不会发送。",
              tb(currentPreset.name),
              currentPreset.base_url || t("你填写的地址"),
            )}
          />
        )}

        <div className="grid gap-2.5 sm:grid-cols-2">
          <label className="block space-y-1">
            <span className="text-xs font-medium text-[var(--text-muted)]">
              {t("上下文窗口（令牌，0 为默认）")}
            </span>
            <input
              type="number"
              min={0}
              className="lk-input w-full text-xs"
              value={ctxWindow}
              onChange={(e) => setCtxWindow(e.target.value)}
            />
          </label>
          <label className="block space-y-1">
            <span className="text-xs font-medium text-[var(--text-muted)]">
              {t("最大输出（令牌，0 为默认）")}
            </span>
            <input
              type="number"
              min={0}
              className="lk-input w-full text-xs"
              value={outTokens}
              onChange={(e) => setOutTokens(e.target.value)}
            />
          </label>
        </div>

        <FallbackConfigSection
          presets={presets}
          existingEndpoints={settings.llm.existing_endpoints ?? []}
          currentEndpoint={(() => {
            const url = currentPreset.id === "custom" ? baseUrlInput.trim() : currentPreset.base_url;
            if (!url && currentPreset.id === "custom") return null;
            const ep: CurrentEndpointOption = {
              provider: currentPreset.id,
              providerLabel: currentPreset.name,
              baseUrl: url,
              isLocal:
                currentPreset.id === "custom"
                  ? /^https?:\/\/(localhost|127\.0\.0\.1|\[::1\]|host\.docker\.internal|10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.)/i.test(url)
                  : Boolean(currentPreset.local),
              consent: Boolean(currentPreset.local || consentChecked),
              hasKey: Boolean(apiKeyInput.trim() || currentPreset.key.set),
              keyHint: apiKeyInput.trim() ? "" : currentPreset.key.hint,
              label: t("当前主接入点（{0}）", tb(currentPreset.name)),
            };
            return ep;
          })()}
          savedFallback={settings.llm.fallback}
          primaryModels={availableModels}
          value={fallbackDraft}
          onChange={setFallbackDraft}
          onLoadModels={handleLoadFallbackModels}
          onTestModel={handleTestFallbackModel}
          disabled={saving || testing || oauthBusy}
        />

        <div className="flex flex-wrap items-center gap-2.5 pt-1">
          <Button disabled={testing || saving} onClick={handleTest}>
            <Play className="h-3.5 w-3.5" aria-hidden="true" />
            <span>{t("发送测试消息")}</span>
          </Button>
          <Button variant="primary" disabled={saving || testing} onClick={handleSave}>
            <Save className="h-3.5 w-3.5" aria-hidden="true" />
            <span>{t("保存并启用")}</span>
          </Button>
          {statusMessage && (
            <span role="status" className="text-xs text-[var(--text-muted)]">{statusMessage}</span>
          )}
        </div>
      </div>
    </div>
  );
}
