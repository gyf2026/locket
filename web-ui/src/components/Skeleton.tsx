/**
 * 加载占位块：替换整块「加载中…」，数据到位后版式不跳。
 * 按钮内的小转圈仍用 Loader2，这里只用于列表、卡片、表格的整块加载。
 */
export function Skeleton({ className = "" }: { className?: string }) {
  return <span aria-hidden="true" className={`lk-skeleton ${className}`.trim()} />;
}

export function SkeletonCard({ lines = 3, className = "" }: { lines?: number; className?: string }) {
  return (
    <div className={`lk-card space-y-3 p-4 sm:p-5 ${className}`.trim()}>
      <Skeleton className="h-4 w-1/3" />
      {Array.from({ length: lines }, (_, i) => (
        <Skeleton key={i} className={`h-3 ${i === lines - 1 ? "w-2/3" : "w-full"}`} />
      ))}
    </div>
  );
}

export function SkeletonRows({ rows = 4, cols = 4 }: { rows?: number; cols?: number }) {
  return (
    <div className="space-y-2.5 py-1">
      {Array.from({ length: rows }, (_, r) => (
        <div key={r} className="flex gap-3">
          {Array.from({ length: cols }, (_, c) => (
            <Skeleton key={c} className={`h-3 ${c === 0 ? "w-1/4" : "flex-1"}`} />
          ))}
        </div>
      ))}
    </div>
  );
}

/** 列表页的整块加载占位：几张卡片骨架，替换原来的转圈加「加载中…」。 */
export function SkeletonList({ count = 3 }: { count?: number }) {
  return (
    <div className="space-y-3">
      {Array.from({ length: count }, (_, i) => (
        <SkeletonCard key={i} lines={3} />
      ))}
    </div>
  );
}
