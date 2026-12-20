import { z } from "zod";
import { captureClinicRequestContext, frappeRequest, FRAPPE_CSRF_HEADER } from "./frappe";
import { nativeCsrfToken } from "./session";

function isWireIdentifier(value: string) {
  // Python strip recognizes Unicode White_Space plus C0 separators, not BOM.
  return value.length > 0 && Array.from(value).length <= 140 &&
    !/[\u0000-\u001f\u007f]/u.test(value) && !/^\p{White_Space}|\p{White_Space}$/u.test(value);
}

const identifier = z.string().refine(isWireIdentifier);
const displayText = z.string().refine((value) =>
  value.length > 0 && value === value.trim() && !/[\p{Cc}\p{Cf}]/u.test(value));
const reviewResponse = z.object({
  message: z.strictObject({
    state: z.literal("ready"),
    appointment_number: identifier,
    request: identifier,
    version: displayText,
    medication: identifier,
    item_code: identifier,
    recipients: z.array(displayText).min(1).refine((names) => new Set(names).size === names.length),
  }),
});
type ReleaseEvidence = Omit<z.infer<typeof reviewResponse>["message"], "state">;
const releaseResponse = z.object({
  message: z.strictObject({
    state: z.enum(["submitted", "access_present", "manual_review"]),
    appointment_number: identifier,
    request: identifier,
    version: displayText,
  }),
});

export const SHARED_PRESCRIPTION_PAGE_SIZE = 20;
const historyText = z.string().refine((value) => value.trim().length > 0);
const sharedHistoryResponse = z.object({
  message: z.strictObject({
    items: z.array(z.strictObject({
      request: historyText,
      version: historyText,
      company: historyText,
      medication: historyText,
      item_code: historyText,
      status: historyText,
    })).max(SHARED_PRESCRIPTION_PAGE_SIZE),
    has_more: z.boolean(),
    manual_review: z.boolean(),
  }),
});

export async function readSharedPrescriptionHistory(
  offset: number,
  signal: AbortSignal,
): Promise<
  | { state: "ready"; page: z.infer<typeof sharedHistoryResponse>["message"] }
  | { state: "denied" | "expired" | "unavailable" }
> {
  const isCurrent = captureClinicRequestContext();
  try {
    const csrf = nativeCsrfToken();
    if (signal.aborted || !Number.isSafeInteger(offset) || offset < 0) return { state: "unavailable" };
    if (!csrf) return { state: "expired" };
    const response = await frappeRequest("clinic_ui.api.dispensing.shared_history", {
      method: "POST",
      signal,
      headers: { "content-type": "application/json", [FRAPPE_CSRF_HEADER]: csrf },
      body: JSON.stringify({ offset }),
    });
    if (!isCurrent() || signal.aborted) return { state: "unavailable" };
    if (response.status === 403) return { state: "denied" };
    if (response.status === 401) return { state: "expired" };
    if (!response.ok) return { state: "unavailable" };
    const { message } = sharedHistoryResponse.parse(await response.json());
    if (!isCurrent() || signal.aborted) return { state: "unavailable" };
    return { state: "ready", page: message };
  } catch {
    return { state: "unavailable" };
  }
}

export async function reviewDispensingRelease(
  appointmentNumber: string,
  requestName: string,
  signal: AbortSignal,
): Promise<z.infer<typeof reviewResponse>["message"] | { state: "unavailable" }> {
  try {
    const csrf = nativeCsrfToken();
    if (signal.aborted || !csrf || !isWireIdentifier(appointmentNumber) || !isWireIdentifier(requestName)) {
      return { state: "unavailable" };
    }
    const response = await frappeRequest("clinic_ui.api.dispensing.review_release", {
      method: "POST",
      signal,
      headers: { "content-type": "application/json", [FRAPPE_CSRF_HEADER]: csrf },
      body: JSON.stringify({ appointment_number: appointmentNumber, request: requestName }),
    });
    if (!response.ok || signal.aborted) return { state: "unavailable" };

    const { message } = reviewResponse.parse(await response.json());
    if (signal.aborted || message.appointment_number !== appointmentNumber || message.request !== requestName) {
      return { state: "unavailable" };
    }
    return message;
  } catch {
    return { state: "unavailable" };
  }
}

export function confirmDispensingRelease(evidence: ReleaseEvidence, signal: AbortSignal) {
  return postReleaseEvidence("confirm_release", evidence, signal);
}

export function checkDispensingRelease(evidence: ReleaseEvidence, signal: AbortSignal) {
  return postReleaseEvidence("release_status", evidence, signal);
}

async function postReleaseEvidence(
  method: "confirm_release" | "release_status",
  { appointment_number, request, version, medication, item_code, recipients }: ReleaseEvidence,
  signal: AbortSignal,
): Promise<z.infer<typeof releaseResponse>["message"] | { state: "unavailable" }> {
  try {
    const csrf = nativeCsrfToken();
    if (signal.aborted || !csrf) return { state: "unavailable" };
    const response = await frappeRequest(`clinic_ui.api.dispensing.${method}`, {
      method: "POST",
      signal,
      headers: { "content-type": "application/json", [FRAPPE_CSRF_HEADER]: csrf },
      body: JSON.stringify({ appointment_number, request, version, medication, item_code, recipients }),
    });
    if (!response.ok || signal.aborted) return { state: "unavailable" };
    const { message } = releaseResponse.parse(await response.json());
    if (signal.aborted || (method === "confirm_release") !== (message.state === "submitted") ||
        message.appointment_number !== appointment_number || message.request !== request || message.version !== version) {
      return { state: "unavailable" };
    }
    return message;
  } catch {
    return { state: "unavailable" };
  }
}
