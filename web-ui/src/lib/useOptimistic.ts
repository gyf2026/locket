import { useEffect, useState } from "react";

/**
 * 乐观值：先改界面，真实值追上后自动清掉覆盖。
 * 用法：const [value, setValue] = useOptimistic(actual);
 * 点开关时 setValue(next)；请求失败时 setValue(null) 回滚。
 */
export function useOptimistic<T>(actual: T): [T, (next: T | null) => void] {
  const [override, setOverride] = useState<T | null>(null);

  useEffect(() => {
    setOverride((prev) => (prev !== null && Object.is(prev, actual) ? null : prev));
  }, [actual]);

  return [override ?? actual, setOverride];
}
