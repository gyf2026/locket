export const ASK_HISTORY_KEY = "locket.ask.history.v1";

export function clearLegacyAskHistory(): void {
  try {
    localStorage.removeItem(ASK_HISTORY_KEY);
  } catch {
    // Storage can be disabled in this browser.
  }
}

export function clearAskHistory(): void {
  clearLegacyAskHistory();
  try {
    sessionStorage.removeItem(ASK_HISTORY_KEY);
  } catch {
    // Storage can be disabled in this browser.
  }
}
