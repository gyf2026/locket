type Entry = { name: string; display_name?: string; revoked?: boolean };

const reserved = new Set(["owner", "voice", "web", "locket", "mic", "服务端麦克风", "server microphone",
  "recorder-local-macos", "recorder-local-windows", "recorder-local-desktop"]);
const key = (value: string) => value.normalize("NFKC").trim().toLowerCase();

export function nameTaken(value: string, entries: Entry[], except?: string) {
  const candidate = key(value);
  return !!candidate && (reserved.has(candidate) || entries.some(row =>
    !row.revoked && row.name !== except &&
    (key(row.name) === candidate || key(row.display_name || "") === candidate)));
}

export function nameConflictMessage(lang: string) {
  return lang === "zh" ? "名称已被使用或由系统保留，请换一个名称。" : "This name is in use or reserved. Choose another name.";
}
