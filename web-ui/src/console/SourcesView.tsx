import { useState } from "react";
import { Banner } from "../components/Banner";
import { Button } from "../components/Button";
import { useViewActive } from "../components/KeepAlive";
import { useI18n } from "../i18n";
import { navigateTo } from "../router";
import { InputSourcesCard } from "./InputSourcesCard";

export function SourcesView() {
  const { t } = useI18n();
  const active = useViewActive();
  const [imagesEnabled, setImagesEnabled] = useState<boolean | null>(null);

  return (
    <div className="space-y-4">
      {imagesEnabled === false && (
        <Banner
          tone="warn"
          actions={
            <Button size="sm" onClick={() => navigateTo("#/console/models?tab=scenes")}>
              <span>{t("前往快速设置")}</span>
            </Button>
          }
        >
          {t("图片目录索引组件当前未启用。已有目录与授权保留不变，启用该组件后可继续扫描和提取文字。")}
        </Banner>
      )}
      <InputSourcesCard visible={active} onImagesEnabledChange={setImagesEnabled} />
    </div>
  );
}
