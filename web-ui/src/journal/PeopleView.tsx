import type { MemoryItem } from "../lib/types";
import type { InspectorTab } from "./MemoryInspectorDrawer";
import { TagDirectoryView } from "./TagDirectoryView";

export interface PeopleViewProps {
  selectedParam: string | null;
  updatedMemory: MemoryItem | null;
  onInspect: (item: MemoryItem, tab: InspectorTab) => void;
}

export function PeopleView(props: PeopleViewProps) {
  return <TagDirectoryView kind="person" {...props} />;
}
