import { metaErrorText } from "@/lib/metaErrorText";

type FailedMsg = { delivery_error_code?: number | null; delivery_error_title?: string | null };

/** Why a message failed, in plain words ("" when we have nothing to say). */
export function failedReason(msg: FailedMsg): string {
  return metaErrorText(msg.delivery_error_code) ?? (msg.delivery_error_title?.trim() || "");
}

/** The red bar's text on a failed message. */
export function failedLabel(msg: FailedMsg): string {
  const reason = failedReason(msg);
  return reason ? `Not delivered: ${reason}` : "Not delivered";
}
