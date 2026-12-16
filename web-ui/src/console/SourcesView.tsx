import { useEffect, useState } from "react";
import { Banner } from "../components/Banner";
import { Button } from "../components/Button";
import { useViewActive } from "../components/KeepAlive";
import { useI18n } from "../i18n";
import { apiGet } from "../lib/api";
import type { InputsOverviewResponse } from "../lib/types";
import { navigateTo } from "../router";
import { InputSourcesCard } from "./InputSourcesCard";

export function SourcesView() {
  const { t } = useI18n();
  const active = useViewActive();
  const [imagesEnabled, setImagesEnabled] = useState<boolean | null>(null);

  useEffect(() => {
    if (!active) return;
    let cancelled = false;
    apiGet<InputsOverviewResponse>("/api/admin/inputs")
      .then((res) => {
        if (!cancelled) {
          setImagesEnabled(res.images_enabled ?? null);
        }
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [active]);

  return (
    <div className="space-y-4">
      {imagesEnabled === false && (
        <Banner
          tone="warn"
          actions={
            <Button size="sm" onClick={() => navigateTo("#/console/models?tab=scenes")}>
              <span>{t("前往场景与组件")}</span>
            </Button>
          }
        >
          {t("图片目录索引组件当前未启用。已有目录与授权保留不变，启用该组件后可继续扫描和提取文字。")}
        </Banner>
      )}
      <InputSourcesCard visible={active} />
    </div>
  );
}
