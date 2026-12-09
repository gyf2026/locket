import { useEffect, useState, type ReactNode } from "react";

/**
 * 首次 active 时挂载，之后隐藏但不卸载。
 * 切回时零等待，滚动位置和填了一半的表单都保留；未访问过的分支不渲染。
 */
export function KeepAlive({ active, children }: { active: boolean; children: ReactNode }) {
  const [mounted, setMounted] = useState(active);

  useEffect(() => {
    if (active) setMounted(true);
  }, [active]);

  if (!mounted) return null;
  return <div hidden={!active}>{children}</div>;
}
