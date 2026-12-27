import type { ToolPresentation } from "@/api/types";

export function isApprovalRejected(
  presentation: Pick<ToolPresentation, "error"> | null | undefined,
): boolean {
  const error = presentation?.error;
  return (
    typeof error === "object" &&
    error !== null &&
    !Array.isArray(error) &&
    error.code === "APPROVAL_REJECTED"
  );
}
