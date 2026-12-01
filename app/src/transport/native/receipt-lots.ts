import { z } from "zod";
import { type Delivery, type DraftInput, receiptReview, ReceiptRequestError, requestReceipt, sameDelivery, sameReceipt } from "./receipt-draft";

const id = receiptReview.shape.name.refine((value) => Array.from(value).length <= 140);
const date = z.string().regex(/^\d{4}-\d{2}-\d{2}$/).nullable();
const lotAllocation = z.object({ batch_no: id, qty: receiptReview.shape.qty });
const lotWithExpiry = lotAllocation.extend({ expiry_date: date });
function totalMatches(qty: number, lots: Array<{ batch_no: string; qty: number }>) {
  const sum = lots.reduce((total, row) => total + row.qty, 0);
  return Number.isFinite(sum) && Math.abs(sum - qty) <= Number.EPSILON * 16 * Math.max(qty, sum) &&
    new Set(lots.map(({ batch_no }) => batch_no)).size === lots.length;
}
export const MAX_RECEIPT_LOTS = 50;
const receiptLots = receiptReview.extend({
  posting_date: z.iso.date(),
  purchase_order: id.nullable(), purchase_order_item: id.nullable(), lots: z.array(lotWithExpiry).min(1).max(MAX_RECEIPT_LOTS),
  can_save: z.boolean(),
}).refine((receipt) => totalMatches(receipt.qty, receipt.lots) &&
  (!!receipt.purchase_order === !!receipt.purchase_order_item) &&
  (receipt.docstatus === 0 || (!receipt.can_save && !receipt.can_submit)));
export type LotReceipt = z.infer<typeof receiptLots>;
export type LotDraftInput = DraftInput & { lots: Array<z.infer<typeof lotAllocation>> };
export type ReceiptRecord = z.infer<typeof receiptReview> | LotReceipt;
export function isLotReceipt(receipt: ReceiptRecord): receipt is LotReceipt { return "lots" in receipt; }
export function standaloneLotReceipt(receipt: LotReceipt) { return receipt.purchase_order === null && receipt.purchase_order_item === null; }

const lotOptions = z.object({
  item_code: id, stock_uom: id,
  lots: z.array(z.object({ name: id, expiry_date: date })).max(200), has_more: z.boolean(),
  may_have_more: z.boolean().optional(),
});

export async function readReceiptLotOptions(itemCode: string, unit: string, query: string, signal: AbortSignal, exact = false) {
  const result = await requestReceipt("lot_options", { item_code: itemCode, ...(query && { query }), ...(exact && { exact }) },
    lotOptions, signal);
  if (result.item_code !== itemCode || result.stock_uom !== unit ||
      (exact && (result.has_more || result.lots.some((row) => row.name !== query))) ||
      new Set(result.lots.map((lot) => lot.name)).size !== result.lots.length) throw new ReceiptRequestError("unavailable");
  return result;
}

function matchesAllocations(a: LotDraftInput, b: LotDraftInput) {
  return a.lots.length === b.lots.length && a.lots.every((row) =>
    b.lots.some((other) => other.batch_no === row.batch_no && other.qty === row.qty));
}

export function sameReceiptRecord(a: ReceiptRecord, b: ReceiptRecord) {
  if (!sameReceipt(a, b)) return false;
  if (isLotReceipt(a) && isLotReceipt(b)) {
    return a.posting_date === b.posting_date && a.purchase_order === b.purchase_order && a.purchase_order_item === b.purchase_order_item &&
      matchesAllocations(a, b) && a.lots.every((row) =>
        b.lots.some((other) => other.batch_no === row.batch_no && other.expiry_date === row.expiry_date));
  }
  return !isLotReceipt(a) && !isLotReceipt(b);
}

export async function saveReceiptLotDraft(input: LotDraftInput, currency: string, current?: LotReceipt) {
  if (!totalMatches(input.qty, input.lots) || !input.lots.length || input.lots.length > MAX_RECEIPT_LOTS || (current && (!standaloneLotReceipt(current) ||
      !current.can_save || current.docstatus !== 0))) throw new ReceiptRequestError("rejected");
  const result = await requestReceipt("save_lot_draft",
    { ...input, ...(current && { name: current.name, version: current.version }) }, receiptLots);
  if (!standaloneLotReceipt(result) || result.docstatus !== 0 ||
      (current && (result.name !== current.name || result.version === current.version || result.posting_date !== current.posting_date)) ||
      !sameDelivery(result, input) || result.currency !== currency || result.item_code !== input.item_code ||
      result.stock_uom !== input.stock_uom || result.warehouse !== input.warehouse ||
      result.qty !== input.qty || result.rate !== input.rate || !matchesAllocations(result, input)) {
    throw new ReceiptRequestError("unavailable");
  }
  return result;
}

export async function readReceiptLotStatus(target: Delivery | { name: string }, signal: AbortSignal) {
  const result = await requestReceipt("lot_status", target, receiptLots.nullable(), signal);
  if (result && ("name" in target ? result.name !== target.name : !sameDelivery(result, target))) {
    throw new ReceiptRequestError("unavailable");
  }
  return result;
}

export async function postReceiptLotDraft(draft: LotReceipt) {
  if (!standaloneLotReceipt(draft) || !draft.can_submit || draft.docstatus !== 0) throw new ReceiptRequestError("rejected");
  const result = await requestReceipt("submit_lot_draft", { name: draft.name, version: draft.version }, receiptLots);
  if (result.docstatus !== 1 || !sameReceiptRecord(result, draft)) throw new ReceiptRequestError("unavailable");
  return result;
}
