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

const authorizationIdentity = { appointment_number: identifier, request: identifier, version: displayText };
const reviewToken = z.string().refine((value) => value.length === 64 && /^[a-f0-9]+$/u.test(value));

const handoverRow = z.strictObject({
  request: identifier,
  patient_name: identifier,
  medication: identifier,
  item_code: identifier,
  quantity: z.number().int().positive(),
  stock_uom: identifier,
  warehouse: identifier,
  review_token: reviewToken,
  batch_no: identifier.optional(),
  expiry_date: z.iso.date().refine((value) => value.length === 10 && !value.startsWith("0000")).nullable().optional(),
}).refine(({ batch_no, expiry_date }) => (batch_no === undefined) === (expiry_date === undefined));
const handoverReview = z.object({
  message: z.strictObject({
    state: z.literal("ready"),
    invoice: identifier,
    rows: z.array(handoverRow).refine((rows) => new Set(rows.map(({ request }) => request)).size === rows.length),
  }),
});
const handoverIdentity = { invoice: identifier, request: identifier };
const handoverRequests = z.array(identifier).min(2)
  .refine((requests) => new Set(requests).size === requests.length);
const handoverSelection = z.strictObject({ request: identifier, review_token: reviewToken });
const handoverBatchIdentity = { invoice: identifier, requests: handoverRequests };
const handoverLookup = z.union([
  z.strictObject(handoverIdentity),
  z.strictObject(handoverBatchIdentity),
]);
const handoverEvidence = z.union([
  z.strictObject({ ...handoverIdentity, review_token: reviewToken }),
  z.strictObject({
    invoice: identifier,
    selections: z.array(handoverSelection).min(2)
      .refine((selections) => new Set(selections.map(({ request }) => request)).size === selections.length),
  }),
]);
const deliveryFields = {
  state: z.literal("delivered"),
  delivery_note: identifier,
};
const handoverDelivered = z.union([
  z.strictObject({ ...handoverIdentity, ...deliveryFields }),
  z.strictObject({ ...handoverBatchIdentity, ...deliveryFields }),
]);
const handoverResult = z.object({ message: handoverDelivered });
const handoverStatus = z.object({
  message: z.union([handoverDelivered, z.strictObject({ state: z.literal("unavailable") })]),
});
const handoverUnavailable = { state: "unavailable" } as const;

export const isHandoverInvoice = isWireIdentifier;
export type HandoverLookup = z.infer<typeof handoverLookup>;

function matchesHandover(delivered: z.infer<typeof handoverDelivered>, identity: HandoverLookup) {
  if (delivered.invoice !== identity.invoice) return false;
  if ("request" in identity) return "request" in delivered && delivered.request === identity.request;
  return "requests" in delivered && delivered.requests.length === identity.requests.length &&
    delivered.requests.every((request, index) => request === identity.requests[index]);
}

function postHandover(
  method: "review_handover" | "confirm_handover" | "handover_status",
  body: { invoice: string } | z.infer<typeof handoverEvidence> | HandoverLookup,
  csrf: string,
  signal: AbortSignal,
) {
  return frappeRequest(`clinic_ui.api.dispensing.${method}`, {
    method: "POST",
    signal,
    headers: { "content-type": "application/json", [FRAPPE_CSRF_HEADER]: csrf },
    body: JSON.stringify(body),
  });
}

export async function reviewPaidHandover(invoice: string, signal: AbortSignal) {
  const isCurrent = captureClinicRequestContext();
  const csrf = nativeCsrfToken();
  if (!csrf || signal.aborted || !isHandoverInvoice(invoice)) return handoverUnavailable;
  try {
    const response = await postHandover("review_handover", { invoice }, csrf, signal);
    if (!response.ok || signal.aborted || !isCurrent()) return handoverUnavailable;
    const { message } = handoverReview.parse(await response.json());
    return !signal.aborted && isCurrent() && message.invoice === invoice ? message : handoverUnavailable;
  } catch {
    return handoverUnavailable;
  }
}

export async function confirmPaidHandover(
  evidence: z.infer<typeof handoverEvidence>,
  signal: AbortSignal,
) {
  const isCurrent = captureClinicRequestContext();
  const csrf = nativeCsrfToken();
  const parsed = handoverEvidence.safeParse(evidence);
  if (!parsed.success || !csrf || signal.aborted) return { state: "rejected" } as const;
  const evidenceToSend = parsed.data;
  const identity = "selections" in evidenceToSend
    ? { invoice: evidenceToSend.invoice, requests: evidenceToSend.selections.map(({ request }) => request) }
    : evidenceToSend;
  try {
    const response = await postHandover("confirm_handover", evidenceToSend, csrf, signal);
    if (response.status === 401 || response.status === 403) return { state: "rejected" } as const;
    if (response.ok && !signal.aborted && isCurrent()) {
      const { message } = handoverResult.parse(await response.json());
      if (!signal.aborted && isCurrent() && matchesHandover(message, identity)) return message;
    }
  } catch {
    // The write may have committed. Let the workspace reconcile without resending it.
  }
  return handoverUnavailable;
}

export async function readPaidHandoverStatus(
  identity: HandoverLookup,
  signal: AbortSignal,
) {
  const isCurrent = captureClinicRequestContext();
  const csrf = nativeCsrfToken();
  const parsed = handoverLookup.safeParse(identity);
  if (!parsed.success || !csrf || signal.aborted) return handoverUnavailable;
  try {
    const response = await postHandover("handover_status", parsed.data, csrf, signal);
    if (!response.ok || signal.aborted || !isCurrent()) return handoverUnavailable;
    const { message } = handoverStatus.parse(await response.json());
    if (!signal.aborted && isCurrent() && message.state === "delivered" &&
        matchesHandover(message, parsed.data)) return message;
  } catch {
    // Fail closed without a retry.
  }
  return handoverUnavailable;
}

const authorizationReviewResponse = z.object({
  message: z.union([
    z.strictObject({
      ...authorizationIdentity,
      state: z.literal("ready"),
      medication: identifier,
      item_code: identifier,
      recipients: z.array(displayText).min(1).refine((names) =>
        names.every((name, index) => index === 0 || precedesByCodePoint(names[index - 1]!, name))),
      quantity: z.number().int().positive(),
      dosage: identifier,
      dosage_form: identifier,
      period: identifier,
      comment: z.union([z.string(), z.null()]),
      review_token: reviewToken,
    }),
    z.strictObject({ ...authorizationIdentity, state: z.enum(["recorded", "manual_review"]) }),
  ]),
});
const authorizationConfirmResponse = z.object({
  message: z.strictObject({ ...authorizationIdentity, state: z.literal("submitted") }),
});

// Match the server's exact code-point ordering, not locale or UTF-16 ordering.
function precedesByCodePoint(first: string, second: string) {
  const a = Array.from(first);
  const b = Array.from(second);
  const different = a.findIndex((character, index) => character !== b[index]);
  if (different < 0) return a.length < b.length;
  const right = b[different];
  return right !== undefined && a[different]!.codePointAt(0)! < right.codePointAt(0)!;
}

export async function reviewDispensingAuthorization(appointmentNumber: string, requestName: string, signal: AbortSignal) {
  try {
    if (!isWireIdentifier(appointmentNumber) || !isWireIdentifier(requestName)) return { state: "unavailable" } as const;
    const response = await postAuthorization("review_authorization", {
      appointment_number: appointmentNumber, request: requestName,
    }, signal);
    const { message } = authorizationReviewResponse.parse(await response.json());
    if (!signal.aborted && message.appointment_number === appointmentNumber && message.request === requestName) return message;
  } catch {
    // Never surface native error text or unexpected fields.
  }
  return { state: "unavailable" } as const;
}

export async function confirmDispensingAuthorization(
  { appointment_number, request, version, medication, item_code, recipients, review_token }:
    ReleaseEvidence & { review_token: string },
  signal: AbortSignal,
) {
  try {
    const response = await postAuthorization("confirm_authorization",
      { appointment_number, request, version, medication, item_code, recipients, review_token }, signal);
    const { message } = authorizationConfirmResponse.parse(await response.json());
    if (!signal.aborted && message.appointment_number === appointment_number &&
        message.request === request && message.version === version) return message;
  } catch {
    // A dispatched write can be uncertain. No retry or implied success.
  }
  return { state: "unavailable" } as const;
}

async function postAuthorization(
  method: "review_authorization" | "confirm_authorization",
  evidence: Pick<ReleaseEvidence, "appointment_number" | "request"> | (ReleaseEvidence & { review_token: string }),
  signal: AbortSignal,
) {
  const csrf = nativeCsrfToken();
  if (signal.aborted || !csrf) throw new Error();
  const response = await frappeRequest(`clinic_ui.api.dispensing.${method}`, {
    method: "POST",
    signal,
    headers: { "content-type": "application/json", [FRAPPE_CSRF_HEADER]: csrf },
    body: JSON.stringify(evidence),
  });
  if (!response.ok || signal.aborted) throw new Error();
  return response;
}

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
