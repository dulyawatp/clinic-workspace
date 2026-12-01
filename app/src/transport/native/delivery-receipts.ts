import { z } from "zod";
import { ReceiptRequestError, requestReceipt } from "./receipt-draft";

const MAX_ROWS = 50;
const MAX_LOTS = 50;
const text = z.string().min(1).max(140).refine((value) => value.trim() === value && !/[\p{C}]/u.test(value));
const positive = z.number().finite().positive();
const version = z.string().regex(/^[0-9a-f]{64}$/);
const lot = z.object({ batch_no: text, qty: positive }).strict();
const reviewedLot = lot.extend({ expiry_date: z.iso.date().nullable() }).strict();
const lotsUnique = (lots: Array<{ batch_no: string }>) => new Set(lots.map((row) => row.batch_no)).size === lots.length;

const reviewedRow = z.object({
  line_id: text, item_code: text, stock_uom: text, qty: positive, rate: positive,
  allocation_state: z.enum(["not_required", "unallocated", "allocated"]),
  lots: z.array(reviewedLot).max(MAX_LOTS),
}).strict().refine((row) => (row.allocation_state === "allocated") === (row.lots.length > 0) && lotsUnique(row.lots));

export const deliveryReview = z.object({
  company: text, supplier: text, supplier_delivery_note: text, name: text, warehouse: text, currency: text,
  posting_date: z.iso.date(), net_total: positive, grand_total: z.number().finite(),
  items: z.array(reviewedRow).min(1).max(MAX_ROWS),
  docstatus: z.literal(0), can_save: z.literal(false), can_submit: z.literal(false), version,
}).strict().refine((review) => new Set(review.items.map((row) => row.line_id)).size === review.items.length);

export const deliveryDraftInput = z.object({
  company: text, supplier: text, supplier_delivery_note: text, warehouse: text,
  items: z.array(z.object({ item_code: text, qty: positive, rate: positive, lots: z.array(lot).max(MAX_LOTS) }).strict())
    .min(1).max(MAX_ROWS),
}).strict();

export type DeliveryReview = z.infer<typeof deliveryReview>;
export type DeliveryDraftInput = z.infer<typeof deliveryDraftInput>;
export type DeliveryKey = Pick<DeliveryReview, "company" | "supplier" | "supplier_delivery_note">;
// Stock UOMs are local expectations only; they are never sent to the server.
// tracked is one flag per requested item: tracked rows may be zero-lot unallocated or fully allocated.
export type DeliveryExpectation = { currency: string; stockUoms: readonly string[]; tracked: readonly boolean[] };

const unavailable = () => new ReceiptRequestError("unavailable");
const sortLots = (lots: ReadonlyArray<{ batch_no: string; qty: number }>) =>
  [...lots].sort((a, b) => (a.batch_no < b.batch_no ? -1 : a.batch_no > b.batch_no ? 1 : 0));
function sameLots(actual: ReadonlyArray<{ batch_no: string; qty: number }>,
  requested: ReadonlyArray<{ batch_no: string; qty: number }>) {
  const left = sortLots(actual), right = sortLots(requested);
  return left.length === right.length && left.every((row, i) => {
    const other = right[i];
    return other !== undefined && row.batch_no === other.batch_no && row.qty === other.qty;
  });
}

function verifyCreated(input: DeliveryDraftInput, expected: DeliveryExpectation, review: DeliveryReview) {
  // Returned expiry is valid metadata (null renders as "Unavailable"); it is never compared with picker data.
  if (review.company !== input.company || review.supplier !== input.supplier ||
      review.supplier_delivery_note !== input.supplier_delivery_note || review.warehouse !== input.warehouse ||
      review.currency !== expected.currency || review.items.length !== input.items.length) throw unavailable();
  review.items.forEach((row, i) => {
    const requested = input.items[i];
    const stockUom = expected.stockUoms[i];
    const tracked = expected.tracked[i];
    if (requested === undefined || stockUom === undefined || tracked === undefined) throw unavailable();
    const state = !tracked ? "not_required" : requested.lots.length > 0 ? "allocated" : "unallocated";
    if (row.item_code !== requested.item_code || row.qty !== requested.qty || row.rate !== requested.rate ||
        row.stock_uom !== stockUom || row.allocation_state !== state || !sameLots(row.lots, requested.lots)) {
      throw unavailable();
    }
  });
}

export async function createDeliveryDraft(input: DeliveryDraftInput, expected: DeliveryExpectation,
  signal?: AbortSignal) {
  const parsed = deliveryDraftInput.safeParse(input);
  const count = input.items.length;
  // Local expectation is validated before any dispatch; an ordinary row can never carry lots.
  if (!parsed.success || expected.stockUoms.length !== count || expected.tracked.length !== count ||
      expected.currency.length === 0 || expected.stockUoms.some((uom) => uom.length === 0) ||
      expected.tracked.some((flag, i) => typeof flag !== "boolean" || (!flag && (input.items[i]?.lots.length ?? 0) > 0))) {
    throw new ReceiptRequestError("rejected");
  }
  const body = {
    company: input.company, supplier: input.supplier, supplier_delivery_note: input.supplier_delivery_note,
    warehouse: input.warehouse,
    items: input.items.map((row) => ({ line_id: null, item_code: row.item_code, qty: row.qty, rate: row.rate,
      lots: row.lots.map((entry) => ({ batch_no: entry.batch_no, qty: entry.qty })) })),
  };
  const review = await requestReceipt("save_delivery_draft", body, deliveryReview, signal);
  verifyCreated(parsed.data, expected, review);
  return review;
}

export async function readDeliveryStatus(target: { name: string } | DeliveryKey, signal?: AbortSignal) {
  const result = await requestReceipt("delivery_status", target, deliveryReview.nullable(), signal);
  if (result === null) return null;
  const matches = "name" in target ? result.name === target.name
    : result.company === target.company && result.supplier === target.supplier &&
      result.supplier_delivery_note === target.supplier_delivery_note;
  if (!matches) throw unavailable();
  return result;
}
