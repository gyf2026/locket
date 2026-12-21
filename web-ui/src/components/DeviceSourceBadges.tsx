import { Cpu, FileAudio, Laptop, Mic, Smartphone } from "lucide-react";
import { Badge } from "./Badge";
import { deviceSourceTone, type DeviceSourceEntry } from "../lib/deviceBadge";

function DeviceIcon({ name, kind }: { name: string; kind: string }) {
  const n = (name || "").toLowerCase();
  const k = (kind || "").toLowerCase();
  const cls = "h-3 w-3 shrink-0";
  if (k === "mic" || n === "mic") return <Mic className={cls} aria-hidden="true" />;
  if (k === "phone" || n.startsWith("phone")) return <Smartphone className={cls} aria-hidden="true" />;
  if (k === "macos" || k === "windows" || n.startsWith("macos") || n.startsWith("windows") || n.includes("desktop")) {
    return <Laptop className={cls} aria-hidden="true" />;
  }
  if (k === "file") return <FileAudio className={cls} aria-hidden="true" />;
  if (k === "device" || k === "xiaozhi" || k === "esp32" || n.startsWith("xiaozhi") || n.startsWith("esp32")) {
    return <Cpu className={cls} aria-hidden="true" />;
  }
  return <FileAudio className={cls} aria-hidden="true" />;
}

export function DeviceSourceBadges({
  devices,
  onSelect,
  className = "",
}: {
  devices: DeviceSourceEntry[];
  onSelect?: (name: string) => void;
  className?: string;
}) {
  if (!devices.length) return null;
  return (
    <>
      {devices.map((dev) => {
        const tone = deviceSourceTone(dev.name, dev.kind);
        const content = (
          <Badge tone={tone} className={`font-sans align-middle ${className}`.trim()}>
            <DeviceIcon name={dev.name} kind={dev.kind} />
            <span>{dev.label}</span>
          </Badge>
        );
        if (onSelect) {
          return (
            <button
              key={dev.name}
              type="button"
              onClick={() => onSelect(dev.name)}
              className="inline-flex cursor-pointer border-0 bg-transparent p-0 align-middle focus-visible:outline-2 focus-visible:outline-[var(--accent)]"
            >
              {content}
            </button>
          );
        }
        return <span key={dev.name} className="inline-flex align-middle">{content}</span>;
      })}
    </>
  );
}
