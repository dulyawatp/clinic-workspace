import { z } from "zod";
import { ReceiptRequestError, requestReceipt } from "./receipt-draft";

const MAX_ROWS = 50;
const MAX_LOTS = 50;
const text = z.string().min(1).max(140).refine((value) => value.trim() === value && !/[\p{C}]/u.test(value));
const positive = z.number().finite().positive();
const nonnegative = z.number().finite().nonnegative();
const version = z.string().regex(/^[0-9a-f]{64}$/);
const lot = z.object({ batch_no: text, qty: positive }).strict();
const reviewedLot = lot.extend({ expiry_date: z.iso.date().nullable() }).strict();
const deliveryRow = z.object({
  line_id: text, item_code: text, stock_uom: text, qty: positive, rate: positive,
  allocation_state: z.enum(["not_required", "unallocated", "allocated"]),
  lots: z.array(reviewedLot).max(MAX_LOTS),
}).strict().refine((row) => {
  const batches = row.lots.map(({ batch_no }) => batch_no);
  return (row.allocation_state === "allocated") === (row.lots.length > 0) && new Set(batches).size === batches.length;
});
const uniqueRows = (rows: Array<{ line_id: string }>) => new Set(rows.map((row) => row.line_id)).size === rows.length;
const rows = z.array(deliveryRow).min(1).max(MAX_ROWS).refine(uniqueRows);
const header = z.object({
  company: text, supplier: text, supplier_delivery_note: text, name: text, warehouse: text, currency: text,
  posting_date: z.iso.date(), net_total: positive, grand_total: nonnegative, items: rows,
}).strict();
const readOnlyDraft = header.extend({
  docstatus: z.literal(0), can_save: z.literal(false), can_submit: z.literal(false), version,
}).strict();
const editableDraft = header.extend({
  docstatus: z.literal(0), can_save: z.literal(true), can_submit: z.literal(false), version,
}).strict();
const submitOnlyDraft = header.extend({
  docstatus: z.literal(0), can_save: z.literal(false), can_submit: z.literal(true), version,
  submit_version: version,
});
const dualActionDraft = header.extend({
  docstatus: z.literal(0), can_save: z.literal(true), can_submit: z.literal(true), version,
  submit_version: version,
});
const actionableDraft = z.union([submitOnlyDraft, dualActionDraft]).refine((value) =>
  value.version !== value.submit_version && value.items.every((row) => row.allocation_state !== "unallocated"));
const postedHeader = header.extend({
  docstatus: z.literal(1), can_save: z.literal(false), can_submit: z.literal(false), version,
}).strict();
const hasNoUnallocatedRows = (value: z.infer<typeof postedHeader>) =>
  value.items.every((row) => row.allocation_state !== "unallocated");
const postedReview = postedHeader.refine(hasNoUnallocatedRows);
const unverifiedPostedStatus = postedHeader.extend({ posted_verification: z.literal("unverified") })
  .refine(hasNoUnallocatedRows);
const keyedStatusReview = z.union([readOnlyDraft, postedReview]);
const editableReview = z.union([editableDraft, dualActionDraft]);
const editResponseReview = z.union([readOnlyDraft, editableDraft, dualActionDraft]);
const submitEligibleReview = actionableDraft;

// These are distinct authority states; mixed action flags and stray submit tokens are rejected.
export const deliveryReview = z.union([readOnlyDraft, editableDraft, submitOnlyDraft, dualActionDraft, postedReview]);
const exactStatusReview = z.union([deliveryReview, unverifiedPostedStatus]);
export const deliveryCreateReview = readOnlyDraft;
export const deliveryEditReview = editableReview;
export const deliveryEditResponse = editResponseReview;
export const deliverySubmitReview = submitEligibleReview;

export const deliveryDraftInput = z.object({
  company: text, supplier: text, supplier_delivery_note: text, warehouse: text,
  items: z.array(z.object({ item_code: text, qty: positive, rate: positive, lots: z.array(lot).max(MAX_LOTS) }).strict())
    .min(1).max(MAX_ROWS),
}).strict();
const editInputSchema = z.object({
  items: z.array(z.object({ line_id: text, item_code: text, qty: positive, rate: positive, lots: z.array(lot).max(MAX_LOTS) }).strict())
    .min(1).max(MAX_ROWS),
}).strict();

export type DeliveryReview = z.infer<typeof deliveryReview>;
export type DeliveryStatusReview = z.infer<typeof exactStatusReview>;
export type DeliveryCreateReview = z.infer<typeof deliveryCreateReview>;
export type DeliveryEditReview = z.infer<typeof deliveryEditReview>;
export type DeliveryEditResponse = z.infer<typeof deliveryEditResponse>;
export type DeliverySubmitReview = z.infer<typeof deliverySubmitReview>;
export type DeliveryDraftInput = z.infer<typeof deliveryDraftInput>;
export type DeliveryKey = Pick<DeliveryCreateReview, "company" | "supplier" | "supplier_delivery_note">;
export type DeliveryExpectation = {
  currency: string;
  stockUoms: readonly string[];
  tracked: readonly boolean[];
};
export type DeliveryEditInput = z.infer<typeof editInputSchema>;
export type DeliveryEditExpectation = DeliveryExpectation;

const unavailable = () => new ReceiptRequestError("unavailable");
const sortLots = <T extends { batch_no: string }>(lots: readonly T[]) =>
  [...lots].sort((a, b) => (a.batch_no < b.batch_no ? -1 : a.batch_no > b.batch_no ? 1 : 0));
function sameLots(actual: readonly { batch_no: string; qty: number }[],
  requested: readonly { batch_no: string; qty: number }[]) {
  const left = sortLots(actual), right = sortLots(requested);
  return left.length === right.length && left.every((row, i) => {
    const other = right[i];
    return other !== undefined && row.batch_no === other.batch_no && row.qty === other.qty;
  });
}
function sameReviewedLots(actual: readonly z.infer<typeof reviewedLot>[],
  expected: readonly z.infer<typeof reviewedLot>[]) {
  const left = sortLots(actual), right = sortLots(expected);
  return left.length === right.length && left.every((row, i) => {
    const other = right[i];
    return other !== undefined && row.batch_no === other.batch_no && row.qty === other.qty &&
      row.expiry_date === other.expiry_date;
  });
}
function expectedAllocation(tracked: boolean, requestedLots: readonly { batch_no: string; qty: number }[]) {
  return !tracked ? "not_required" : requestedLots.length ? "allocated" : "unallocated";
}
function validateExpectation(count: number, expected: DeliveryExpectation, items: readonly { lots: readonly unknown[] }[]) {
  if (typeof expected.currency !== "string" || !expected.currency || !Array.isArray(expected.stockUoms) ||
      !Array.isArray(expected.tracked) || expected.stockUoms.length !== count || expected.tracked.length !== count)
    return false;
  for (let i = 0; i < count; i++) {
    const uom = expected.stockUoms[i], tracked = expected.tracked[i];
    if (typeof uom !== "string" || !uom || typeof tracked !== "boolean" ||
        (!tracked && (items[i]?.lots.length ?? 0) > 0)) return false;
  }
  return true;
}
function verifyRequestedRows(requested: readonly { item_code: string; qty: number; rate: number; lots: readonly { batch_no: string; qty: number }[] }[],
  expected: DeliveryExpectation, actual: DeliveryCreateReview["items"]) {
  if (actual.length !== requested.length) throw unavailable();
  actual.forEach((row, i) => {
    const wanted = requested[i], stockUom = expected.stockUoms[i], tracked = expected.tracked[i];
    if (!wanted || stockUom === undefined || tracked === undefined || row.item_code !== wanted.item_code ||
        row.qty !== wanted.qty || row.rate !== wanted.rate || row.stock_uom !== stockUom ||
        row.allocation_state !== expectedAllocation(tracked, wanted.lots) || !sameLots(row.lots, wanted.lots)) {
      throw unavailable();
    }
  });
}
function verifyHeader(review: DeliveryReview, key: DeliveryKey, warehouse: string, currency: string) {
  if (review.company !== key.company || review.supplier !== key.supplier ||
      review.supplier_delivery_note !== key.supplier_delivery_note || review.warehouse !== warehouse ||
      review.currency !== currency) throw unavailable();
}

export async function createDeliveryDraft(input: DeliveryDraftInput, expected: DeliveryExpectation, signal?: AbortSignal) {
  const parsed = deliveryDraftInput.safeParse(input);
  if (!parsed.success) throw new ReceiptRequestError("rejected");
  if (!validateExpectation(parsed.data.items.length, expected, parsed.data.items))
    throw new ReceiptRequestError("rejected");
  const request = parsed.data;
  const body = {
    company: request.company, supplier: request.supplier, supplier_delivery_note: request.supplier_delivery_note,
    warehouse: request.warehouse,
    items: request.items.map((row) => ({ line_id: null, item_code: row.item_code, qty: row.qty, rate: row.rate,
      lots: row.lots.map(({ batch_no, qty }) => ({ batch_no, qty })) })),
  };
  const review = await requestReceipt("save_delivery_draft", body, deliveryCreateReview, signal);
  verifyHeader(review, request, request.warehouse, expected.currency);
  verifyRequestedRows(request.items, expected, review.items);
  return review;
}

function verifySameSnapshot(before: DeliveryReview, after: DeliveryReview, expected: DeliveryExpectation,
  requested?: DeliveryEditInput["items"]) {
  verifyHeader(after, before, before.warehouse, before.currency);
  if (after.name !== before.name || after.items.length !== before.items.length ||
      after.posting_date !== before.posting_date ||
      after.net_total !== before.net_total || after.grand_total !== before.grand_total)
    throw unavailable();
  after.items.forEach((row, i) => {
    const old = before.items[i], edit = requested?.[i];
    if (!old || row.line_id !== old.line_id || row.stock_uom !== expected.stockUoms[i] ||
        row.item_code !== (edit?.item_code ?? old.item_code) || row.qty !== (edit?.qty ?? old.qty) ||
        row.rate !== (edit?.rate ?? old.rate)) throw unavailable();
    const wantedLots = edit?.lots ?? old.lots;
    const lotsMatch = requested
      ? sameLots(row.lots, wantedLots)
      : sameReviewedLots(row.lots, old.lots);
    if (row.allocation_state !== expectedAllocation(expected.tracked[i] ?? false, wantedLots) ||
        !lotsMatch) throw unavailable();
  });
}

export async function saveDeliveryDraft(snapshot: DeliveryEditReview, input: DeliveryEditInput,
  expected: DeliveryEditExpectation, signal?: AbortSignal) {
  const frozen = deliveryEditReview.safeParse(snapshot);
  const parsed = editInputSchema.safeParse(input);
  if (!frozen.success || !parsed.success || parsed.data.items.length !== snapshot.items.length ||
      !validateExpectation(parsed.data.items.length, expected, parsed.data.items) ||
      !parsed.data.items.every((row, i) => row.line_id === snapshot.items[i]?.line_id &&
        row.item_code === snapshot.items[i]?.item_code && row.qty === snapshot.items[i]?.qty &&
        row.rate === snapshot.items[i]?.rate && expected.tracked[i] === (snapshot.items[i]?.allocation_state !== "not_required"))) {
    throw new ReceiptRequestError("rejected");
  }
  const body = {
    name: snapshot.name, version: snapshot.version, company: snapshot.company, supplier: snapshot.supplier,
    supplier_delivery_note: snapshot.supplier_delivery_note, warehouse: snapshot.warehouse,
    items: parsed.data.items.map(({ line_id, item_code, qty, rate, lots }) => ({ line_id, item_code, qty, rate,
      lots: lots.map(({ batch_no, qty: lotQty }) => ({ batch_no, qty: lotQty })) })),
  };
  const result = await requestReceipt("save_delivery_draft", body, deliveryEditResponse, signal);
  verifySameSnapshot(snapshot, result, expected, parsed.data.items);
  return result;
}

export async function submitDeliveryDraft(snapshot: DeliverySubmitReview, signal?: AbortSignal) {
  const frozen = deliverySubmitReview.safeParse(snapshot);
  if (!frozen.success) throw new ReceiptRequestError("rejected");
  const result = await requestReceipt("submit_delivery_draft", {
    name: snapshot.name, version: snapshot.submit_version,
  }, postedReview, signal);
  verifySameSnapshot(snapshot, result, {
    currency: snapshot.currency, stockUoms: snapshot.items.map((row) => row.stock_uom),
    tracked: snapshot.items.map((row) => row.allocation_state !== "not_required"),
  });
  return result;
}

export async function readDeliveryStatus(target: { name: string } | DeliveryKey, signal?: AbortSignal) {
  const byName = "name" in target;
  const result = await requestReceipt("delivery_status", target,
    (byName ? exactStatusReview : keyedStatusReview).nullable(), signal);
  if (result === null) return null;
  const matches = "name" in target ? result.name === target.name
    : result.company === target.company && result.supplier === target.supplier &&
      result.supplier_delivery_note === target.supplier_delivery_note;
  if (!matches) throw unavailable();
  return result;
}

// Exact-name recovery can confirm a posted snapshot, but key recovery grants no action authority.
export function matchesPostedDelivery(snapshot: DeliverySubmitReview, recovered: DeliveryStatusReview | null) {
  if (!submitEligibleReview.safeParse(snapshot).success || !recovered || !postedReview.safeParse(recovered).success)
    return false;
  return recovered.name === snapshot.name && recovered.company === snapshot.company &&
    recovered.supplier === snapshot.supplier && recovered.supplier_delivery_note === snapshot.supplier_delivery_note &&
    recovered.warehouse === snapshot.warehouse && recovered.currency === snapshot.currency &&
    recovered.posting_date === snapshot.posting_date &&
    recovered.net_total === snapshot.net_total && recovered.grand_total === snapshot.grand_total &&
    recovered.items.length === snapshot.items.length && recovered.items.every((row, i) => {
      const before = snapshot.items[i];
      return !!before && row.line_id === before.line_id && row.item_code === before.item_code &&
        row.stock_uom === before.stock_uom && row.qty === before.qty && row.rate === before.rate &&
        row.allocation_state === before.allocation_state && sameReviewedLots(row.lots, before.lots);
    });
}
