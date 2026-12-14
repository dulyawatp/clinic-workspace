import { z } from "zod";
import { frappeRequest, FRAPPE_CSRF_HEADER } from "./frappe";
import { nativeCsrfToken } from "./session";

const reference = z.string().refine((value) =>
  value.length > 0 && Array.from(value).length <= 140 &&
  value === value.trim() && !/[\p{Cc}\p{Cf}]/u.test(value));
// Match the backend's sealed appointment alias boundary, not a native naming series.
const appointmentNumber = reference.refine((value) =>
  !/^wsa1_[0-9a-f]{32}_[0-9a-f]{16}_[A-Za-z0-9_-]{16,128}$/.test(value));
const rawStatus = z.unknown().transform((value) => {
  const parsed = reference.safeParse(value);
  return parsed.success ? parsed.data : null;
});
const sourceStatus = z.enum(["unknown", "source_only", "explicitly_nonbillable", "fully_billed"]);
const source = z.discriminatedUnion("kind", [
  z.strictObject({
    kind: z.literal("consultation"),
    reference_type: z.literal("Patient Appointment"),
    reference,
    qty: z.literal(1),
    status: sourceStatus,
  }),
  z.strictObject({
    kind: z.literal("lab"),
    reference_type: z.literal("Service Request"),
    reference,
    qty: z.number().finite().positive().nullable(),
    // Raw financial counters and practitioner IDs are not part of the view.
    qty_invoiced: z.unknown(),
    practitioner_ref: reference,
    lifecycle_status: rawStatus,
    billing_status: rawStatus,
    item_ref: reference,
    template_ref: reference,
    status: sourceStatus,
  }),
]);
const responseBody = z.object({
  message: z.strictObject({
    appointment_number: appointmentNumber,
    scope: z.array(z.enum(["consultation", "linked_encounter_labs"])).length(2),
    state: z.enum(["unknown", "none", "explicitly_nonbillable", "fully_billed", "source_only"]),
    completeness: z.enum(["unknown", "complete_within_scope"]),
    sources: z.array(source),
  }),
});

export class CashierVisitSourceError extends Error {
  constructor(readonly kind: "denied" | "unavailable") {
    super("Appointment source review unavailable");
  }
}

/** Accepts the exact human-visible native appointment number, never an alias. */
export async function readCashierVisitSources(selectedNumber: string, signal: AbortSignal) {
  const csrf = nativeCsrfToken();
  if (!csrf || !appointmentNumber.safeParse(selectedNumber).success) {
    throw new CashierVisitSourceError("unavailable");
  }
  const response = await frappeRequest("clinic_ui.api.cashier_appointment_billing.source_review", {
    method: "POST",
    signal,
    headers: { "content-type": "application/json", [FRAPPE_CSRF_HEADER]: csrf },
    body: JSON.stringify({ appointment_number: selectedNumber }),
  });
  if (!response.ok) {
    throw new CashierVisitSourceError(
      response.status === 401 || response.status === 403 ? "denied" : "unavailable",
    );
  }
  const parsed = responseBody.safeParse(await response.json());
  if (!parsed.success) throw new CashierVisitSourceError("unavailable");
  const review = parsed.data.message;
  const { sources } = review;
  if (
    review.appointment_number !== selectedNumber ||
    review.scope[0] !== "consultation" || review.scope[1] !== "linked_encounter_labs" ||
    (review.completeness === "unknown" && (review.state !== "unknown" || sources.length > 0)) ||
    (review.completeness === "complete_within_scope" && (review.state === "none") !== (sources.length === 0)) ||
    sources.some((row) => row.kind === "consultation" && row.reference !== selectedNumber) ||
    sources.filter((row) => row.kind === "consultation").length > 1 ||
    new Set(sources.map((row) => `${row.kind}:${row.reference}`)).size !== sources.length
  ) {
    throw new CashierVisitSourceError("unavailable");
  }
  return {
    completeness: review.completeness,
    state: review.state,
    sources: sources.map((row) => ({
      kind: row.kind,
      sourceRef: row.reference,
      quantity: row.qty,
      status: row.status,
      ...(row.kind === "lab" && {
        templateRef: row.template_ref,
        itemRef: row.item_ref,
        lifecycleStatus: row.lifecycle_status,
        nativeBillingStatus: row.billing_status,
      }),
    })),
  };
}
