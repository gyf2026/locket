import { createContext, useContext, useEffect, useState, type ReactNode } from "react";

/**
 * 当前视图是否处于前台。保活的隐藏视图里还留着弹窗、轮询、定时器，
 * 它们靠这个上下文判断「我所在的视图是否可见」，隐藏时不再响应。
 */
const ViewActiveContext = createContext(true);

export function useViewActive(): boolean {
  return useContext(ViewActiveContext);
}

export function ViewActiveProvider({ active, children }: { active: boolean; children: ReactNode }) {
  return <ViewActiveContext.Provider value={active}>{children}</ViewActiveContext.Provider>;
}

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
  return (
    <ViewActiveProvider active={active}>
      <div className="lk-view" hidden={!active}>{children}</div>
    </ViewActiveProvider>
  );
}
