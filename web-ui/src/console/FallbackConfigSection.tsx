import { useEffect, useMemo, useRef, useState } from "react";
import { ChevronDown, Loader2, Play, RefreshCw } from "lucide-react";
import { Badge } from "../components/Badge";
import { Button } from "../components/Button";
import { useToast } from "../components/Toast";
import { useI18n } from "../i18n";
import type { ExistingEndpointInfo, LlmPreset } from "../lib/types";
import {
  buildReuseOptions,
  CURRENT_ENDPOINT_ID,
  isLikelyLocalUrl,
  resolveFallbackDraft,
  type CurrentEndpointOption,
  type FallbackDraft,
  type SavedFallbackLike,
} from "./fallbackConfig";

export type { CurrentEndpointOption, FallbackDraft } from "./fallbackConfig";
export {
  buildFallbackPayload,
  CURRENT_ENDPOINT_ID,
  initFallbackDraft,
  isLikelyLocalUrl,
  resolveFallbackDraft,
} from "./fallbackConfig";

export interface FallbackConfigSectionProps {
  presets: LlmPreset[];
  existingEndpoints: ExistingEndpointInfo[];
  currentEndpoint: CurrentEndpointOption | null;
  savedFallback?: SavedFallbackLike | null;
  primaryModels?: string[];
  value: FallbackDraft;
  onChange: (next: FallbackDraft) => void;
  onLoadModels: (draft: FallbackDraft) => Promise<{ models: string[]; suggested?: string }>;
  onTestModel: (draft: FallbackDraft) => Promise<{ reply?: string }>;
  disabled?: boolean;
  compact?: boolean;
}

export function FallbackConfigSection({
  presets,
  existingEndpoints,
  currentEndpoint,
  savedFallback,
  primaryModels = [],
  value,
  onChange,
  onLoadModels,
  onTestModel,
  disabled = false,
  compact = false,
}: FallbackConfigSectionProps) {
  const { t, tb } = useI18n();
  const { showError } = useToast();

  const [fetchedModels, setFetchedModels] = useState<string[]>([]);
  const [showModels, setShowModels] = useState(false);
  const [modelFilter, setModelFilter] = useState("");
  const [loadingModels, setLoadingModels] = useState(false);
  const [testing, setTesting] = useState(false);
  const [statusMsg, setStatusMsg] = useState("");
  const containerRef = useRef<HTMLDivElement>(null);
  const valueRef = useRef(value);
  valueRef.current = value;
  const loadSeqRef = useRef(0);
  const testSeqRef = useRef(0);

  const reuseOptions = useMemo(
    () => buildReuseOptions(currentEndpoint, existingEndpoints),
    [currentEndpoint, existingEndpoints],
  );

  const selectedReuse = useMemo(
    () => reuseOptions.find((o) => o.id === value.reuseTarget) ?? reuseOptions[0] ?? null,
    [reuseOptions, value.reuseTarget],
  );

  // 避免下拉选项变化后 UI 与实际提交的 reuseExisting / reuseTarget 漂移。
  useEffect(() => {
    const resolved = resolveFallbackDraft(value, currentEndpoint, existingEndpoints);
    if (resolved !== value) {
      onChange(resolved);
    }
  }, [value, currentEndpoint, existingEndpoints, onChange]);

  // When reusing current endpoint and it has no loaded list yet, expose primaryModels directly.
  const availableModels = useMemo(() => {
    if (fetchedModels.length > 0) return fetchedModels;
    if (value.reuseExisting && selectedReuse?.id === CURRENT_ENDPOINT_ID && primaryModels.length > 0) {
      return primaryModels;
    }
    return [];
  }, [fetchedModels, value.reuseExisting, selectedReuse?.id, primaryModels]);

  const filteredModels = useMemo(() => {
    const q = modelFilter.trim().toLowerCase();
    if (!q) return availableModels;
    return availableModels.filter((m) => m.toLowerCase().includes(q));
  }, [availableModels, modelFilter]);

  const currentPreset = useMemo(
    () => presets.find((p) => p.id === value.provider),
    [presets, value.provider],
  );

  const needsKey = value.reuseExisting ? false : currentPreset?.auth !== "none";
  const isNewLocal = value.provider === "custom" ? isLikelyLocalUrl(value.baseUrl) : Boolean(currentPreset?.local);
  const resolvedIsLocal = value.reuseExisting ? Boolean(selectedReuse?.is_local) : isNewLocal;
  const isReusingCurrent = value.reuseExisting && selectedReuse?.id === CURRENT_ENDPOINT_ID;
  const needsConsent =
    value.enabled &&
    !resolvedIsLocal &&
    (!value.reuseExisting || (!isReusingCurrent && !selectedReuse?.consent));

  useEffect(() => {
    if (!showModels) return;
    const onPointerDown = (e: MouseEvent) => {
      if (containerRef.current && !containerRef.current.contains(e.target as Node)) {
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

  const update = (patch: Partial<FallbackDraft>) => {
    setStatusMsg("");
    onChange({ ...value, ...patch });
  };

  const handleLoadModels = async () => {
    const seq = ++loadSeqRef.current;
    setLoadingModels(true);
    setStatusMsg(t("读取中…"));
    try {
      const effectiveDraft = resolveFallbackDraft(valueRef.current, currentEndpoint, existingEndpoints);
      const res = await onLoadModels(effectiveDraft);
      if (seq !== loadSeqRef.current) return;
      const list = res.models ?? [];
      setFetchedModels(list);
      setShowModels(list.length > 0);
      setModelFilter("");
      const latest = resolveFallbackDraft(valueRef.current, currentEndpoint, existingEndpoints);
      if (!latest.model.trim() && (res.suggested || list.length > 0)) {
        onChange({ ...latest, model: res.suggested || list[0] });
      }
      setStatusMsg(t("找到 {0} 个模型", list.length));
    } catch (err) {
      if (seq !== loadSeqRef.current) return;
      setStatusMsg("");
      showError(err);
    } finally {
      if (seq === loadSeqRef.current) setLoadingModels(false);
    }
  };

  const handleTest = async () => {
    if (!value.model.trim()) {
      setStatusMsg(t("请输入备用模型名称"));
      return;
    }
    if (needsConsent && !value.consent) {
      setStatusMsg(t("请先勾选允许向该云端备用端点发送数据"));
      return;
    }
    const seq = ++testSeqRef.current;
    setTesting(true);
    setStatusMsg(t("测试中…"));
    try {
      const effectiveDraft = resolveFallbackDraft(valueRef.current, currentEndpoint, existingEndpoints);
      const res = await onTestModel(effectiveDraft);
      if (seq !== testSeqRef.current) return;
      setStatusMsg(res.reply ? `${t("已测试成功")} · ${res.reply}` : t("已测试成功"));
    } catch (err) {
      if (seq !== testSeqRef.current) return;
      setStatusMsg("");
      showError(err);
    } finally {
      if (seq === testSeqRef.current) setTesting(false);
    }
  };

  const savedKeyHint = (() => {
    if (value.reuseExisting) return "";
    if (
      savedFallback &&
      savedFallback.provider === value.provider &&
      (value.provider !== "custom" ||
        (savedFallback.base_url || "").trim().replace(/\/+$/, "").toLowerCase() ===
          value.baseUrl.trim().replace(/\/+$/, "").toLowerCase())
    ) {
      if (savedFallback.key?.set) return savedFallback.key.hint;
      if (savedFallback.has_key && savedFallback.key_hint) return savedFallback.key_hint;
    }
    if (currentPreset?.key?.set) return currentPreset.key.hint;
    return "";
  })();

  const reuseProviderName = (providerId: string) =>
    presets.find((p) => p.id === providerId)?.name || providerId || t("自定义");

  const textSize = compact ? "text-xs" : "text-sm";

  return (
    <div className="space-y-2.5 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-secondary)]/35 p-3">
      <label className="flex cursor-pointer items-start gap-2">
        <input
          type="checkbox"
          className="mt-0.5"
          disabled={disabled}
          checked={value.enabled}
          onChange={(e) => {
            const nextEnabled = e.target.checked;
            if (nextEnabled) {
              const hasReuse = reuseOptions.length > 0;
              update({
                enabled: true,
                reuseExisting: hasReuse ? value.reuseExisting : false,
                reuseTarget:
                  reuseOptions.some((o) => o.id === value.reuseTarget)
                    ? value.reuseTarget
                    : reuseOptions[0]?.id ?? CURRENT_ENDPOINT_ID,
              });
            } else {
              update({ enabled: false });
            }
          }}
        />
        <span className="min-w-0">
          <span className={`block font-medium text-[var(--text-primary)] ${textSize}`}>
            {t("启用备用模型（Fallback）")}
          </span>
          <span className="block text-xs text-[var(--text-muted)]">
            {t("主模型调用失败时自动切换到备用模型。")}
          </span>
        </span>
      </label>

      {value.enabled && (
        <div className="space-y-3 border-t border-[var(--border-hairline)] pt-3">
          {reuseOptions.length > 0 && (
            <label className="flex cursor-pointer items-start gap-2">
              <input
                type="checkbox"
                className="mt-0.5"
                disabled={disabled}
                checked={value.reuseExisting}
                onChange={(e) => {
                  const nextReuse = e.target.checked;
                  setFetchedModels([]);
                  setShowModels(false);
                  setModelFilter("");
                  update({
                    reuseExisting: nextReuse,
                    reuseTarget:
                      nextReuse && !reuseOptions.some((o) => o.id === value.reuseTarget)
                        ? reuseOptions[0].id
                        : value.reuseTarget,
                    consent: nextReuse ? false : value.consent,
                  });
                }}
              />
              <span className="min-w-0">
                <span className="block text-xs font-medium text-[var(--text-primary)]">
                  {t("复用现有接入点")}
                </span>
                <span className="block text-xs text-[var(--text-muted)]">
                  {t("勾选后自动带入已有接入点的地址与信息，只需选择模型。")}
                </span>
              </span>
            </label>
          )}

          {value.reuseExisting && selectedReuse ? (
            <div className="space-y-2 rounded-md border border-[var(--border-hairline)] bg-[var(--bg-canvas)] p-2.5 text-xs">
              {reuseOptions.length > 1 && (
                <label className="block space-y-1">
                  <span className="text-[var(--text-muted)]">{t("选择已有接入点")}</span>
                  <select
                    className="lk-input w-full text-xs"
                    disabled={disabled}
                    value={selectedReuse.id}
                    onChange={(e) => {
                      setFetchedModels([]);
                      setShowModels(false);
                      setModelFilter("");
                      update({ reuseTarget: e.target.value, consent: false });
                    }}
                  >
                    {reuseOptions.map((opt) => (
                      <option key={opt.id} value={opt.id}>
                        {opt.label}
                      </option>
                    ))}
                  </select>
                </label>
              )}
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-medium text-[var(--text-primary)]">
                  {selectedReuse.id === CURRENT_ENDPOINT_ID && currentEndpoint
                    ? tb(currentEndpoint.providerLabel)
                    : tb(reuseProviderName(selectedReuse.provider))}
                </span>
                <Badge tone={selectedReuse.is_local ? "ok" : "warn"}>
                  {selectedReuse.is_local ? t("本地") : t("云端")}
                </Badge>
                <span className="text-[var(--text-muted)]">
                  {selectedReuse.has_key
                    ? selectedReuse.key_hint
                      ? t("已有密钥 {0}", selectedReuse.key_hint)
                      : t("沿用当前接入点密钥")
                    : selectedReuse.is_local
                      ? t("无需密钥")
                      : t("未设置密钥")}
                </span>
              </div>
              <div className="break-all font-mono text-[var(--text-muted)]">
                {selectedReuse.base_url || t("默认地址")}
              </div>
            </div>
          ) : (
            <div className="grid gap-2.5 sm:grid-cols-2">
              <label className="block space-y-1">
                <span className="text-xs text-[var(--text-muted)]">{t("备用服务商")}</span>
                <select
                  className="lk-input w-full text-xs"
                  disabled={disabled}
                  value={value.provider}
                  onChange={(e) => {
                    setFetchedModels([]);
                    setShowModels(false);
                    setModelFilter("");
                    const nextProv = e.target.value;
                    const nextPreset = presets.find((p) => p.id === nextProv);
                    update({
                      provider: nextProv,
                      baseUrl: nextProv === "custom" ? value.baseUrl : "",
                      apiKey: "",
                      consent: Boolean(nextPreset?.consented),
                    });
                  }}
                >
                  {presets.map((p) => (
                    <option key={p.id} value={p.id}>
                      {tb(p.name)}
                    </option>
                  ))}
                  {!presets.some((p) => p.id === "custom") && <option value="custom">Custom</option>}
                </select>
              </label>
              {value.provider === "custom" ? (
                <label className="block space-y-1">
                  <span className="text-xs text-[var(--text-muted)]">{t("备用 Base URL")}</span>
                  <input
                    type="text"
                    className="lk-input w-full font-mono text-xs"
                    disabled={disabled}
                    placeholder="https://…/v1"
                    value={value.baseUrl}
                    onChange={(e) => update({ baseUrl: e.target.value })}
                  />
                </label>
              ) : (
                <div className="flex flex-col justify-end space-y-1">
                  <span className="text-xs text-[var(--text-muted)]">{t("地址:")}</span>
                  <code className="break-all font-mono text-xs text-[var(--text-primary)]">
                    {currentPreset?.base_url || ""}
                  </code>
                </div>
              )}
              {needsKey && (
                <label className="block space-y-1 sm:col-span-2">
                  <span className="text-xs text-[var(--text-muted)]">
                    {t("备用 API Key")}
                    {currentPreset?.auth === "optional" ? t("(可选)") : ""}
                  </span>
                  <input
                    type="password"
                    autoComplete="off"
                    className="lk-input w-full font-mono text-xs"
                    disabled={disabled}
                    placeholder={
                      savedKeyHint
                        ? t("已保存 {0},留空则不修改", savedKeyHint)
                        : t("粘贴 API Key")
                    }
                    value={value.apiKey}
                    onChange={(e) => update({ apiKey: e.target.value })}
                  />
                </label>
              )}
            </div>
          )}

          <div ref={containerRef} className="space-y-1.5">
            <div className="text-xs font-medium text-[var(--text-muted)]">{t("备用模型")}</div>
            <div className="flex flex-wrap items-center gap-2">
              <Button size="sm" disabled={disabled || loadingModels} onClick={() => void handleLoadModels()}>
                <RefreshCw
                  className={`h-3.5 w-3.5 ${loadingModels ? "animate-spin" : ""}`}
                  aria-hidden="true"
                />
                <span>{t("读取模型列表")}</span>
              </Button>
              {availableModels.length > 0 && (
                <Button
                  size="sm"
                  aria-expanded={showModels}
                  disabled={disabled}
                  onClick={() => {
                    setShowModels((prev) => {
                      const next = !prev;
                      if (next) setModelFilter("");
                      return next;
                    });
                  }}
                >
                  <ChevronDown
                    className={`h-3.5 w-3.5 ${showModels ? "rotate-180" : ""}`}
                    aria-hidden="true"
                  />
                  {t("从 {0} 个模型中选择", availableModels.length)}
                </Button>
              )}
              <input
                type="text"
                aria-label={t("备用模型")}
                className="lk-input min-w-44 flex-1 font-mono text-xs"
                disabled={disabled}
                placeholder={t("或直接输入备用模型名")}
                value={value.model}
                onChange={(e) => update({ model: e.target.value })}
              />
            </div>
            {showModels && availableModels.length > 0 && (
              <div className="overflow-hidden rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-elevated)] shadow-md">
                {availableModels.length > 6 && (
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
                )}
                <div className="max-h-52 overflow-y-auto overscroll-contain">
                  {filteredModels.length === 0 ? (
                    <p className="m-0 px-3 py-2 text-center text-xs text-[var(--text-muted)]">
                      {t("没有匹配的模型")}
                    </p>
                  ) : (
                    filteredModels.map((m) => (
                      <button
                        key={m}
                        type="button"
                        aria-pressed={m === value.model}
                        className="block w-full cursor-pointer px-3 py-1.5 text-left font-mono text-xs break-all hover:bg-[var(--bg-canvas)] aria-pressed:font-semibold aria-pressed:text-[var(--accent-fg)]"
                        onClick={() => {
                          update({ model: m });
                          setShowModels(false);
                        }}
                      >
                        {m}
                      </button>
                    ))
                  )}
                </div>
              </div>
            )}
          </div>

          {needsConsent && (
            <label className="flex items-start gap-2 text-xs text-[var(--text-primary)]">
              <input
                type="checkbox"
                className="mt-0.5"
                disabled={disabled}
                checked={value.consent}
                onChange={(e) => update({ consent: e.target.checked })}
              />
              <span>{t("允许主模型失败时向该云端备用端点发送文本数据")}</span>
            </label>
          )}

          <div className="flex flex-wrap items-center gap-2">
            <Button size="sm" disabled={disabled || testing} onClick={() => void handleTest()}>
              {testing ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
              ) : (
                <Play className="h-3.5 w-3.5" aria-hidden="true" />
              )}
              <span>{t("测试备用模型")}</span>
            </Button>
            {statusMsg && (
              <span role="status" className="text-xs text-[var(--text-muted)]">
                {statusMsg}
              </span>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
