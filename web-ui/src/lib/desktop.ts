import { useSyncExternalStore } from "react";

const desktop = window.matchMedia("(min-width: 1024px)");
const subscribe = (notify: () => void) => {
  desktop.addEventListener("change", notify);
  return () => desktop.removeEventListener("change", notify);
};

export function useDesktop() {
  return useSyncExternalStore(subscribe, () => desktop.matches);
}
