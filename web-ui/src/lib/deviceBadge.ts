import type { BadgeTone } from "../components/Badge";

/**
 * Shared device-source badge tone matching Device Management (DevicesView.tsx):
 * - phone -> "cloud"
 * - hardware (xiaozhi / esp32 / device) -> "ok"
 * - desktop / local mic (macos / windows / mic) -> "local"
 * - uploaded file / unknown -> "neutral"
 */
export function deviceSourceTone(name: string, kind?: string): BadgeTone {
  const n = (name || "").toLowerCase();
  const k = (kind || "").toLowerCase();
  if (k === "phone" || n.startsWith("phone")) return "cloud";
  if (
    k === "mic" ||
    k === "macos" ||
    k === "windows" ||
    n === "mic" ||
    n.startsWith("macos") ||
    n.startsWith("windows") ||
    n.includes("desktop")
  ) {
    return "local";
  }
  if (k === "device" || k === "xiaozhi" || k === "esp32" || n.startsWith("xiaozhi") || n.startsWith("esp32")) {
    return "ok";
  }
  return "neutral";
}

export interface DeviceSourceEntry {
  name: string;
  kind: string;
  label: string;
}
