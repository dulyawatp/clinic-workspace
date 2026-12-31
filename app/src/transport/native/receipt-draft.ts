import { z } from "zod";
import { captureClinicRequestContext, FRAPPE_CSRF_HEADER, frappeRequest } from "./frappe";
import { readReceiptRejectionReason, type ReceiptRejectionReason } from "./receipt-rejection";
import { nativeCsrfToken } from "./session";

const text = z.string().min(1).refine((value) => value.trim() === value && !/[\p{C}]/u.test(value));
const named = z.object({ name: text });
const positive = z.number().finite().positive();
const totals = z.number().finite().nonnegative();
const supplierCreation = z.object({
  supplier_types: z.array(text),
  default_supplier_type: text,
}).refine(({ supplier_types, default_supplier_type }) => supplier_types.includes(default_supplier_type));
const supplierConfirmation = z.object({
  status: z.enum(["created", "existing"]),
  supplier: named.extend({ supplier_name: text }),
});
// A legacy Supplier name that can't be represented here must not block other choices.
const supplierChoices = z.array(named.nullable().catch(null)).transform((rows) => rows.filter((row) => row !== null));
const assistedSupplier = named.extend({ supplier_name: text.nullish().catch(undefined) });
const assistedSupplierChoices = z.array(assistedSupplier.nullable().catch(null))
  .transform((rows) => rows.filter((row) => row !== null));
const options = z.object({
  companies: z.array(named.extend({ currency: text })), suppliers: supplierChoices,
  suppliers_has_more: z.boolean().default(false),
  items: z.array(named.extend({ stock_uom: text })), warehouses: z.array(named.extend({ company: text })),
  can_create: z.boolean(),
  can_assign_receipt_lots: z.boolean().optional().catch(undefined),
  can_record_delivery: z.boolean().optional().catch(undefined),
  supplier_creation: supplierCreation.nullish().catch(null),
});
export const receiptReview = z.object({
  name: text, version: text, docstatus: z.union([z.literal(0), z.literal(1)]),
  company: text, currency: text, supplier: text, supplier_delivery_note: text,
  item_code: text, stock_uom: text, warehouse: text, qty: positive, rate: positive,
  net_total: totals, grand_total: totals, can_submit: z.boolean(),
});
export type ReceiptOptions = z.infer<typeof options>;
export type SupplierConfirmation = z.infer<typeof supplierConfirmation>;
export type Receipt = z.infer<typeof receiptReview>;
export type Delivery = Pick<Receipt, "company" | "supplier" | "supplier_delivery_note">;
export type DraftInput = Delivery & Pick<Receipt, "item_code" | "stock_uom" | "warehouse" | "qty" | "rate">;

export class ReceiptRequestError extends Error {
  constructor(readonly kind: "unavailable" | "denied" | "rejected" | "conflict",
    readonly conflictCode?: "STALE_VERSION" | "OPERATION_CONFLICT",
    readonly reason?: ReceiptRejectionReason) { super(kind); }
}

export async function requestReceipt<T>(action: string, body: object, schema: z.ZodType<T>, signal?: AbortSignal,
  namespace: "purchase_receipts" | "receipt_batch_master" = "purchase_receipts") {
  const token = nativeCsrfToken();
  if (!token) throw new ReceiptRequestError("denied");
  const lotSubmitCurrent = namespace === "purchase_receipts" && action === "submit_lot_draft"
    ? captureClinicRequestContext() : undefined;
  const response = await frappeRequest(`clinic_ui.api.${namespace}.${action}`, {
    method: "POST", headers: { "Content-Type": "application/json", [FRAPPE_CSRF_HEADER]: token },
    body: JSON.stringify(body), signal,
  });
  if (response.status === 401 || response.status === 403) throw new ReceiptRequestError("denied");
  if (response.status === 417 && lotSubmitCurrent) {
    const reason = await readReceiptRejectionReason(response);
    if (!lotSubmitCurrent() || nativeCsrfToken() !== token) throw new ReceiptRequestError("unavailable");
    throw new ReceiptRequestError("rejected", undefined, reason);
  }
  if (response.status === 409) {
    const body: unknown = await response.json().catch(() => null);
    const issue = z.object({ code: z.enum(["STALE_VERSION", "OPERATION_CONFLICT"]) });
    const code = issue.safeParse(body).data?.code ??
      z.object({ message: issue }).safeParse(body).data?.message.code;
    throw new ReceiptRequestError("conflict", code);
  }
  if ([400, 417, 422].includes(response.status)) throw new ReceiptRequestError("rejected");
  if (!response.ok) throw new ReceiptRequestError("unavailable");
  const result = z.object({ message: schema }).safeParse(await response.json());
  if (!result.success) throw new ReceiptRequestError("unavailable");
  return result.data.message;
}

export function readReceiptOptions(company: string, signal: AbortSignal) {
  return requestReceipt("options", { ...(company && { company }), supplier_limit: 25 }, options, signal);
}

export function searchReceiptSuppliers(query: string, exact: boolean, signal: AbortSignal, offset?: number):
  Promise<{ suppliers: z.infer<typeof assistedSupplier>[]; has_more: boolean }> {
  return requestReceipt("search_suppliers", { query, exact, ...(offset !== undefined && { offset }) },
    z.object({ suppliers: exact ? z.array(named) : assistedSupplierChoices, has_more: z.boolean().default(false) }), signal);
}

export async function createReceiptSupplier(supplier_name: string, supplier_type: string, signal: AbortSignal) {
  const confirmation = await requestReceipt("create_supplier", { supplier_name, supplier_type }, supplierConfirmation, signal);
  if (confirmation.supplier.name !== supplier_name || confirmation.supplier.supplier_name !== supplier_name)
    throw new ReceiptRequestError("unavailable");
  return confirmation;
}

export function sameDelivery(a: Delivery, b: Delivery) {
  return a.company === b.company && a.supplier === b.supplier && a.supplier_delivery_note === b.supplier_delivery_note;
}

export async function createReceiptDraft(input: DraftInput, currency: string) {
  const result = await requestReceipt("create_draft", input, receiptReview);
  if (result.docstatus !== 0 || !sameDelivery(result, input) || result.currency !== currency ||
      result.item_code !== input.item_code || result.stock_uom !== input.stock_uom || result.warehouse !== input.warehouse)
    throw new ReceiptRequestError("unavailable");
  return result;
}

export async function readReceiptStatus(target: Delivery | { name: string }, signal: AbortSignal) {
  const result = await requestReceipt("status", target, receiptReview.nullable(), signal);
  if (result && ("name" in target ? result.name !== target.name : !sameDelivery(result, target)))
    throw new ReceiptRequestError("unavailable");
  return result;
}

export function sameReceipt(a: Receipt, b: Receipt) {
  return a.name === b.name && sameDelivery(a, b) && a.currency === b.currency &&
    a.item_code === b.item_code && a.stock_uom === b.stock_uom && a.warehouse === b.warehouse &&
    a.qty === b.qty && a.rate === b.rate && a.net_total === b.net_total && a.grand_total === b.grand_total;
}

export async function postReceipt(draft: Receipt) {
  const result = await requestReceipt("submit", { name: draft.name, version: draft.version }, receiptReview);
  if (result.docstatus !== 1 || !sameReceipt(result, draft)) throw new ReceiptRequestError("unavailable");
  return result;
}
