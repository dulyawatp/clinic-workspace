import { z } from "zod";
import { decimalQuantitySum, quantityNumber } from "../../domain/receipt-quantity";
import { type Delivery, type DraftInput, receiptReview, ReceiptRequestError, requestReceipt, sameDelivery, sameReceipt } from "./receipt-draft";

const id = receiptReview.shape.name.refine((value) => Array.from(value).length <= 140);
const date = z.string().regex(/^\d{4}-\d{2}-\d{2}$/).nullable();
const lotAllocation = z.object({ batch_no: id, qty: receiptReview.shape.qty });
const lotWithExpiry = lotAllocation.extend({ expiry_date: date });
const poSource = z.object({ purchase_order: id, purchase_order_item: id, po_modified: id });
export type LotPoSource = z.infer<typeof poSource>;
type OptionalLotPoSource = LotPoSource | { [Field in keyof LotPoSource]?: never };
export type LotReceiptDelivery = Delivery & OptionalLotPoSource;

function totalMatches(qty: number, lots: Array<{ batch_no: string; qty: number }>) {
  const sum = quantityNumber(decimalQuantitySum(lots, (row) => row.qty));
  return Number.isFinite(sum) && Math.abs(sum - qty) <= Number.EPSILON * 16 * Math.max(qty, sum) &&
    new Set(lots.map(({ batch_no }) => batch_no)).size === lots.length;
}
const lotReview = receiptReview.extend({
  posting_date: z.iso.date(),
  lots: z.array(lotWithExpiry).min(1),
  can_save: z.boolean(),
});
const receiptLots = z.union([
  lotReview.extend({ purchase_order: z.null(), purchase_order_item: z.null(), po_modified: z.never().optional() }),
  lotReview.extend(poSource.shape),
]).refine((receipt) => totalMatches(receipt.qty, receipt.lots) &&
  (receipt.docstatus === 0 || (!receipt.can_save && !receipt.can_submit)));
export type LotReceipt = z.infer<typeof receiptLots>;
export type LotDraftInput = DraftInput & OptionalLotPoSource & { lots: Array<z.infer<typeof lotAllocation>> };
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

function matchesAllocations(a: Pick<LotDraftInput, "lots">, b: Pick<LotDraftInput, "lots">) {
  return a.lots.length === b.lots.length && a.lots.every((row) =>
    b.lots.some((other) => other.batch_no === row.batch_no && other.qty === row.qty));
}

function lotDeliveryBody(target: LotReceiptDelivery) {
  const { company, supplier, supplier_delivery_note, purchase_order, purchase_order_item, po_modified } = target;
  const delivery = { company, supplier, supplier_delivery_note };
  if (purchase_order === undefined && purchase_order_item === undefined && po_modified === undefined) return delivery;
  const source = poSource.safeParse({ purchase_order, purchase_order_item, po_modified });
  if (!source.success) throw new ReceiptRequestError("rejected");
  return { ...delivery, ...source.data };
}

function matchesPoLinks(receipt: LotReceipt, source: OptionalLotPoSource) {
  return receipt.purchase_order === (source.purchase_order ?? null) &&
    receipt.purchase_order_item === (source.purchase_order_item ?? null);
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
  const delivery = lotDeliveryBody(input);
  if (!totalMatches(input.qty, input.lots) || !input.lots.length || (current && (
      !matchesPoLinks(current, input) || current.po_modified !== input.po_modified ||
      !current.can_save || current.docstatus !== 0))) throw new ReceiptRequestError("rejected");
  const { item_code, stock_uom, warehouse, qty, rate, lots } = input;
  const result = await requestReceipt("save_lot_draft", {
    ...delivery, item_code, stock_uom, warehouse, qty, rate,
    lots: lots.map(({ batch_no, qty }) => ({ batch_no, qty })),
    ...(current && { name: current.name, version: current.version }),
  }, receiptLots);
  if (!matchesPoLinks(result, input) || result.po_modified !== input.po_modified || result.docstatus !== 0 ||
      (current && (result.name !== current.name || result.version === current.version || result.posting_date !== current.posting_date)) ||
      !sameDelivery(result, input) || result.currency !== currency || result.item_code !== input.item_code ||
      result.stock_uom !== input.stock_uom || result.warehouse !== input.warehouse ||
      result.qty !== input.qty || result.rate !== input.rate || !matchesAllocations(result, input)) {
    throw new ReceiptRequestError("unavailable");
  }
  return result;
}

export async function readReceiptLotStatus(target: LotReceiptDelivery | { name: string }, signal: AbortSignal) {
  if ("name" in target) {
    const fields = Object.keys(target);
    if (fields.length !== 1 || fields[0] !== "name") throw new ReceiptRequestError("rejected");
  }
  const body = "name" in target ? { name: target.name } : lotDeliveryBody(target);
  const result = await requestReceipt("lot_status", body, receiptLots.nullable(), signal);
  if (!result) return null;
  if ("name" in target) {
    if (result.name !== target.name) throw new ReceiptRequestError("unavailable");
    return result;
  }
  if (!sameDelivery(result, target) || !matchesPoLinks(result, target)) {
    throw new ReceiptRequestError("unavailable");
  }
  // Standalone discovery may return action hints; require named review for authority.
  if (standaloneLotReceipt(result)) return { ...result, can_save: false, can_submit: false };
  if (result.can_save || result.can_submit) throw new ReceiptRequestError("unavailable");
  return result;
}

export async function postReceiptLotDraft(draft: LotReceipt) {
  if (!draft.can_submit || draft.docstatus !== 0) throw new ReceiptRequestError("rejected");
  const result = await requestReceipt("submit_lot_draft", { name: draft.name, version: draft.version }, receiptLots);
  if (result.docstatus !== 1 || !sameReceiptRecord(result, draft)) throw new ReceiptRequestError("unavailable");
  return result;
}
