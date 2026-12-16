import type { UpdateStatusResponse } from "./types";

export interface UpdateAttempt {
  targetVersion?: string | null;
  operationId?: string;
  previousId?: string;
  kind?: string;
}

export function updateResult(attempt: UpdateAttempt, status: UpdateStatusResponse, runningVersion: string) {
  const op = status.operation;
  if (!op?.operation_id || op.operation_id === attempt.previousId ||
      (attempt.operationId && op.operation_id !== attempt.operationId) ||
      !attempt.targetVersion || op.target !== attempt.targetVersion || op.kind !== attempt.kind) {
    return "unverified";
  }
  if (op.state === "completed" && status.last_diff?.restart_required === false) return "hot";
  if (op.state === "verified" && runningVersion === op.target && status.current_version === op.target) {
    return "restarted";
  }
  return "unverified";
}
