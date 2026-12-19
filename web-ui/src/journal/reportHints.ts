const labels: Record<string, string> = {
  goal: "目标", progress: "进展", decision: "决定", blocker: "阻塞", next: "下一步",
  todo: "待办", commitment: "承诺", appointment: "约定", preference: "偏好",
  event: "事件", note: "手记",
};

export function factTypeLabel(type: string, t: (key: string) => string) {
  return Object.hasOwn(labels, type) ? t(labels[type]) : type;
}

// ContextService._item_hint emits one tagged line per item before the optional turn.
export function reportHints(text: string, reply?: unknown) {
  const hints: { type: string; content: string }[] = [];
  for (const line of text.split(/\r?\n/)) {
    if (!line.trim()) continue;
    const match = /^\[([a-z]+)\]\s+(.+)$/.exec(line.trim());
    if (!match || !Object.hasOwn(labels, match[1])) return null;
    const [, type, content] = match;
    if (/^[{\[]|"turn"\s*:/.test(content)) return null;
    const statement = content.replace(/（涉及:[^（）]*）$/u, "").trim();
    if (type === "progress" && typeof reply === "string" && statement === reply.trim()) continue;
    hints.push({ type, content: statement });
  }
  return hints;
}
