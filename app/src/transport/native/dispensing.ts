import { z } from "zod";
import { frappeRequest, FRAPPE_CSRF_HEADER } from "./frappe";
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
