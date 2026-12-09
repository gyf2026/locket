import { Banner } from "../components/Banner";
import { Button } from "../components/Button";
import { useI18n } from "../i18n";

export function ConsoleLoadError({ retry, loading }: { retry: () => Promise<void>; loading: boolean }) {
  const { t } = useI18n();
  return (
    <Banner tone="bad" actions={
      <Button size="sm" disabled={loading} onClick={() => void retry()}>
        {loading ? t("加载中…") : t("重新加载")}
      </Button>
    }>
      {t("无法加载此页面。请检查服务连接和访问权限。")}
    </Banner>
  );
}
