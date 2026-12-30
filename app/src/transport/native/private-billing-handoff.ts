import { z } from "zod";
import { frappeRequest, FRAPPE_CSRF_HEADER } from "./frappe";
import { nativeCsrfToken } from "./session";

function isHandoffIdentifier(value: string, max = 140) {
  return value.length > 0 && Array.from(value).length <= max &&
    value === value.trim() && !/[\p{Cc}\p{Cf}]/u.test(value);
}

export function isHandoffAppointmentNumber(value: string) {
  return isHandoffIdentifier(value) &&
    !/^wsa1_[0-9a-f]{32}_[0-9a-f]{16}_[A-Za-z0-9_-]{16,128}$/.test(value);
}

const number = z.string().refine(isHandoffAppointmentNumber);
function catalogueLabelWith(alphabet: RegExp) {
  return z.string().refine((value) =>
    isHandoffIdentifier(value, 80) && value.split(/\s+/).length <= 8 && alphabet.test(value));
}
const catalogueLabel = catalogueLabelWith(/^[\p{L}\p{N} &()/.,-]+$/u);
// Only Thai spelling marks extend the existing procedure catalogue alphabet.
const procedureCatalogueLabel = catalogueLabelWith(/^[\p{L}\p{N}\u0E31\u0E34-\u0E3A\u0E47-\u0E4E &()/.,-]+$/u);
const serviceQuantity = z.number().refine((value) => value > 0 && value <= Number.MAX_SAFE_INTEGER);
const rowFields = {
  kind: z.enum(["consultation", "lab"]),
  service_display: catalogueLabel.nullable(),
  quantity: z.literal(1).nullable(),
  billing_status_at_snapshot: z.enum(["Pending", "Partly Invoiced", "Invoiced"]).nullable(),
  state: z.enum(["snapshot", "unknown"]),
};
const snapshotServiceRow = z.union([
  z.strictObject({
    ...rowFields,
    quantity: serviceQuantity.nullable(),
  }),
  z.strictObject({
    ...rowFields,
    kind: z.literal("procedure"),
    service_display: procedureCatalogueLabel.nullable(),
  }),
]).refine((value) => value.state === "unknown" ||
  (value.service_display !== null && value.quantity !== null && value.billing_status_at_snapshot !== null));
const medicationRow = z.strictObject({
  kind: z.literal("medication"),
  service_display: catalogueLabel,
  quantity: z.number().refine((value) => Number.isSafeInteger(value) && value >= 1),
  billing_status_at_snapshot: z.literal("Pending"),
  state: z.enum(["snapshot", "no_charge"]),
  stock_uom: catalogueLabel,
});
const snapshotRows = z.array(z.union([snapshotServiceRow, medicationRow])).min(1).max(50).refine((rows) => {
  const hasMedication = rows.some((value) => value.kind === "medication");
  // A published procedure visit can include a lab that is not eligible for pricing.
  const allowsNonUnitLab = hasMedication || rows.some((value) => value.kind === "procedure");
  if (!rows.every((value) => value.kind === "medication" || value.quantity === null || value.quantity === 1 ||
    (allowsNonUnitLab && value.kind === "lab"))) return false;
  if (!hasMedication) return true;
  const consultation = rows.findIndex((value) => value.kind === "consultation");
  return consultation !== -1 && !rows.some((value, index) => index !== consultation && value.kind === "consultation");
});
const readResponse = z.object({ message: z.discriminatedUnion("state", [
  z.strictObject({ state: z.literal("unavailable") }),
  z.strictObject({
    state: z.literal("ready"),
    appointment_number: number,
    rows: snapshotRows,
  }),
]) });
const money = z.string().refine((value) => /^(0|[1-9][0-9]*)\.[0-9]{2}$/.test(value) && value !== "0.00");
const priceFields = { rate: money, amount: money };
const pricedProcedureRow = z.strictObject({
  ...priceFields,
  kind: z.literal("procedure"),
  service_display: procedureCatalogueLabel,
  quantity: z.literal(1),
  billing_status_at_snapshot: z.literal("Pending"),
  state: z.literal("snapshot"),
}).refine((value) => value.rate === value.amount);
const pricedReadyFields = {
  state: z.literal("ready"),
  appointment_number: number,
  currency: z.literal("THB"),
  rows: z.array(z.union([
    z.strictObject({
      ...rowFields,
      ...priceFields,
      service_display: catalogueLabel,
      quantity: z.literal(1),
    }).refine((value) => value.rate === value.amount &&
      (value.state === "unknown" || value.billing_status_at_snapshot !== null)),
    pricedProcedureRow,
  ])).min(1).max(50),
  grand_total: money,
};
const pricedUnavailable = z.strictObject({ state: z.literal("unavailable") });
const estimateResponse = z.object({ message: z.discriminatedUnion("state", [
  pricedUnavailable,
  z.strictObject(pricedReadyFields),
]) });
const mixedEstimateRow = z.union([
  z.strictObject({
    ...priceFields,
    kind: z.literal("consultation"),
    service_display: catalogueLabel,
    quantity: z.literal(1),
    billing_status_at_snapshot: z.literal(null),
    state: z.literal("unknown"),
  }),
  z.strictObject({
    ...priceFields,
    kind: z.literal("lab"),
    service_display: catalogueLabel,
    quantity: serviceQuantity,
    billing_status_at_snapshot: z.literal("Pending"),
    state: z.literal("snapshot"),
  }),
  z.strictObject({
    ...medicationRow.shape,
    ...priceFields,
    state: z.literal("snapshot"),
  }),
  z.strictObject({
    ...medicationRow.shape,
    state: z.literal("no_charge"),
    rate: z.literal("0.00"),
    amount: z.literal("0.00"),
  }),
  pricedProcedureRow,
]).refine((value) => value.quantity !== 1 || value.rate === value.amount);
const mixedEstimateRows = z.array(mixedEstimateRow).min(1).max(50);
const mixedEstimateResponse = z.strictObject({ message: z.discriminatedUnion("state", [
  pricedUnavailable,
  z.strictObject({ ...pricedReadyFields, rows: mixedEstimateRows }),
]) });
const issueReview = z.string().refine((value) => value.length === 64 && /^[0-9a-f]+$/.test(value));
const previewFields = {
  ...pricedReadyFields,
  basis: z.literal("native_mapping"),
  issue_review: issueReview.optional(),
};
const mixedPreviewResponse = z.strictObject({ message: z.discriminatedUnion("state", [
  pricedUnavailable,
  z.strictObject({ ...previewFields, rows: mixedEstimateRows }),
]) });
const previewResponse = z.object({ message: z.discriminatedUnion("state", [
  pricedUnavailable,
  z.strictObject(previewFields),
]) });
const issueResponse = z.object({ message: z.strictObject({
  state: z.literal("issued"),
  appointment_number: number,
  invoice: z.string().refine((value) => isHandoffIdentifier(value)),
  currency: z.literal("THB"),
  grand_total: money,
}) });
const publishResponse = z.object({ message: z.strictObject({
  appointment_number: number,
  state: z.literal("published"),
  outcome: z.enum(["created", "replayed"]),
}) });

export type PrivateBillingSnapshot = Extract<z.infer<typeof readResponse>["message"], { state: "ready" }>;
export function hasPrivateBillingMedication(snapshot: PrivateBillingSnapshot) {
  return snapshot.rows.some((row) => row.kind === "medication");
}
export function canReviewPrivateBillingEstimate(snapshot: PrivateBillingSnapshot): boolean {
  const hasMedication = hasPrivateBillingMedication(snapshot);
  if (!hasMedication && !snapshot.rows.some((row) => row.kind === "procedure")) return true;
  return snapshotRows.safeParse(snapshot.rows).success && snapshot.rows.every((row) => {
    if (!hasMedication && row.kind !== "procedure") {
      return row.kind !== "lab" || row.quantity === null || row.quantity === 1;
    }
    if (row.service_display === null || row.quantity === null) return false;
    return row.kind === "consultation"
      ? row.state === "unknown" && row.billing_status_at_snapshot === null
      : row.billing_status_at_snapshot === "Pending" &&
        (row.state === "snapshot" || (row.kind === "medication" && row.state === "no_charge"));
  });
}
const queueResponse = z.object({ message: z.discriminatedUnion("state", [
  z.strictObject({ state: z.literal("ready"), items: z.array(z.strictObject({
    appointment_number: number,
    rows: snapshotRows,
  })).max(50), limit: z.literal(50), truncated: z.boolean() }),
]) });
export type PrivateBillingQueue = { numbers: string[]; truncated: boolean };
export class HandoffDenied extends Error {}

function post(
  operation: "read" | "estimate" | "preview" | "issue" | "issue_status" | "publish" | "queue",
  body: { appointment_number?: string; issue_review?: string },
  signal: AbortSignal,
) {
  const csrf = nativeCsrfToken();
  if (!csrf || (operation !== "queue" && !isHandoffAppointmentNumber(body.appointment_number ?? ""))) {
    throw new Error("Handoff unavailable");
  }
  return frappeRequest(`clinic_ui.api.cashier_billing_handoff.${operation}`, {
    method: "POST", signal,
    headers: { "content-type": "application/json", [FRAPPE_CSRF_HEADER]: csrf },
    body: JSON.stringify(body),
  });
}

export async function listPrivateBillingHandoffs(signal: AbortSignal): Promise<PrivateBillingQueue> {
  const response = await post("queue", {}, signal);
  if (response.status === 401 || response.status === 403) throw new HandoffDenied();
  if (!response.ok) throw new Error("Handoff unavailable");
  const { message } = queueResponse.parse(await response.json());
  const numbers = message.items.map((item) => item.appointment_number);
  if (new Set(numbers).size !== numbers.length || (message.truncated && numbers.length !== message.limit)) {
    throw new Error("Handoff unavailable");
  }
  return { numbers, truncated: message.truncated };
}

export async function readPrivateBillingHandoff(appointmentNumber: string, signal: AbortSignal) {
  const response = await post("read", { appointment_number: appointmentNumber }, signal);
  if (response.status === 401 || response.status === 403) throw new HandoffDenied();
  if (!response.ok) throw new Error("Handoff unavailable");
  const { message } = readResponse.parse(await response.json());
  if (message.state === "ready" && message.appointment_number !== appointmentNumber) {
    throw new Error("Handoff unavailable");
  }
  return message;
}

async function requestPrivateBillingPricing(
  operation: "estimate" | "preview",
  snapshot: PrivateBillingSnapshot,
  signal: AbortSignal,
): Promise<unknown> {
  const response = await post(operation, { appointment_number: snapshot.appointment_number }, signal);
  if (response.status === 401 || response.status === 403) throw new HandoffDenied();
  if (!response.ok) throw new Error("Handoff unavailable");
  return response.json();
}
function assertPricingMatchesSnapshot(
  message: z.infer<typeof estimateResponse>["message"] | z.infer<typeof mixedEstimateResponse>["message"],
  snapshot: PrivateBillingSnapshot,
) {
  if (message.state === "ready" && (
    message.appointment_number !== snapshot.appointment_number ||
    message.rows.length !== snapshot.rows.length ||
    message.rows.some((actual, index) => {
      const expected = snapshot.rows[index];
      return !expected || actual.kind !== expected.kind ||
        actual.service_display !== expected.service_display || actual.quantity !== expected.quantity ||
        actual.billing_status_at_snapshot !== expected.billing_status_at_snapshot || actual.state !== expected.state ||
        (actual.kind === "medication" && (expected.kind !== "medication" || actual.stock_uom !== expected.stock_uom));
    })
  )) {
    throw new Error("Handoff unavailable");
  }
}
export async function reviewPrivateBillingEstimate(snapshot: PrivateBillingSnapshot, signal: AbortSignal) {
  if (!canReviewPrivateBillingEstimate(snapshot)) throw new Error("Handoff unavailable");
  const schema = hasPrivateBillingMedication(snapshot) ? mixedEstimateResponse : estimateResponse;
  const { message } = schema.parse(await requestPrivateBillingPricing("estimate", snapshot, signal));
  assertPricingMatchesSnapshot(message, snapshot);
  return message;
}
export async function previewPrivateBillingInvoice(snapshot: PrivateBillingSnapshot, signal: AbortSignal) {
  if (!canReviewPrivateBillingEstimate(snapshot)) throw new Error("Handoff unavailable");
  const schema = hasPrivateBillingMedication(snapshot) ? mixedPreviewResponse : previewResponse;
  const { message } = schema.parse(await requestPrivateBillingPricing("preview", snapshot, signal));
  assertPricingMatchesSnapshot(message, snapshot);
  return message;
}

type InvoiceIssueReview = Pick<Extract<z.infer<typeof previewResponse>["message"], { state: "ready" }>,
  "appointment_number" | "grand_total" | "issue_review">;

async function requestInvoiceIssueResult(
  operation: "issue" | "issue_status",
  preview: InvoiceIssueReview,
  signal: AbortSignal,
) {
  const { appointment_number, grand_total } = preview;
  const response = await post(operation, { appointment_number, issue_review: issueReview.parse(preview.issue_review) }, signal);
  if (response.status === 401 || response.status === 403) throw new HandoffDenied();
  if (!response.ok) throw new Error("Invoice issue unconfirmed");
  const { message } = issueResponse.parse(await response.json());
  if (message.appointment_number !== appointment_number || message.grand_total !== grand_total) {
    throw new Error("Invoice issue unconfirmed");
  }
  return message;
}

export function issuePrivateBillingInvoice(preview: InvoiceIssueReview, signal: AbortSignal) {
  return requestInvoiceIssueResult("issue", preview, signal);
}

export function readPrivateBillingInvoiceIssueStatus(preview: InvoiceIssueReview, signal: AbortSignal) {
  return requestInvoiceIssueResult("issue_status", preview, signal);
}

export async function publishPrivateBillingHandoff(
  appointmentNumber: string,
  signal: AbortSignal,
) {
  const response = await post("publish", { appointment_number: appointmentNumber }, signal);
  if (!response.ok) throw new Error("Handoff publish unconfirmed");
  const { message } = publishResponse.parse(await response.json());
  if (message.appointment_number !== appointmentNumber) {
    throw new Error("Handoff publish unconfirmed");
  }
}
