import type { MemoryItem } from "../lib/types";
import type { InspectorTab } from "./MemoryInspectorDrawer";
import { TagDirectoryView } from "./TagDirectoryView";

export interface TopicsViewProps {
  selectedParam: string | null;
  updatedMemory: MemoryItem | null;
  onInspect: (item: MemoryItem, tab: InspectorTab) => void;
}

export function TopicsView(props: TopicsViewProps) {
  return <TagDirectoryView kind="topic" {...props} />;
}
