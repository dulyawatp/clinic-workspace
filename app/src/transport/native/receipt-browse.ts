import { z } from "zod";
import { ReceiptRequestError, receiptReview, requestReceipt } from "./receipt-draft";

const name = receiptReview.shape.name;
const summary = z.object({
  name,
  docstatus: receiptReview.shape.docstatus,
  supplier: z.string().nullable(),
  supplier_name: z.string().nullable(),
  supplier_delivery_note: z.string().nullable(),
  posting_date: z.string().regex(/^\d{4}-\d{2}-\d{2}$/).nullable(),
  currency: z.string().nullable(),
  grand_total: z.number().finite().nullable(),
  warehouse: z.discriminatedUnion("kind", [
    z.object({ kind: z.literal("single"), name }),
    z.object({ kind: z.literal("multiple") }),
  ]).nullable(),
});
const item = z.object({
  item_code: z.string().min(1),
  item_name: z.string().nullable(),
  qty: z.number().finite().nullable(),
  uom: z.string().nullable(),
});
const row = summary.extend({ items: z.array(item).max(5) });
const page = z.object({ rows: z.array(row).max(25), next_offset: z.number().int().positive().nullable() });
const invoiceSource = z.strictObject({
  receipt: name.refine((value) => value.length <= 140),
  receipt_modified: z.string()
    .regex(/^\d{4}-\d{2}-\d{2} (?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d(?:\.\d{1,6})?$/)
    .refine((value) => z.iso.date().safeParse(value.slice(0, 10)).success),
});
const detail = z.object({
  summary,
  items: z.array(item.extend({ matches_query: z.boolean() })),
  review: receiptReview.nullable(),
  review_state: z.enum(["available", "stale", "unsupported", "unavailable"]),
  lot_review_available: z.boolean().optional().catch(undefined),
  delivery_review_available: z.boolean().optional().catch(undefined),
  invoice_source: invoiceSource.optional().catch(undefined),
});

export type ReceiptFilter = "all" | "draft" | "posted";
export type ReceiptSummary = z.infer<typeof summary>;
export type ReceiptItem = z.infer<typeof item>;
export type ReceiptPage = z.infer<typeof page>;
export type ReceiptDetail = z.infer<typeof detail>;

export async function readReceipts(input: {
  status: ReceiptFilter; query: string; supplier?: string; offset: number;
}, signal: AbortSignal): Promise<ReceiptPage> {
  const result = await requestReceipt("list_receipts", input, page, signal);
  if ((result.next_offset !== null && result.next_offset !== input.offset + 25) ||
      (input.status !== "all" && result.rows.some((row) => row.docstatus !== (input.status === "draft" ? 0 : 1)))) {
    throw new ReceiptRequestError("unavailable");
  }
  return result;
}

export async function readReceiptDetail(receiptName: string, query: string, signal: AbortSignal): Promise<ReceiptDetail> {
  if (!name.safeParse(receiptName).success || receiptName.length > 140) throw new ReceiptRequestError("unavailable");
  const result = await requestReceipt("receipt_detail", { name: receiptName, ...(query ? { query } : {}) }, detail, signal);
  if (result.summary.name !== receiptName ||
      (result.review && (result.review.name !== receiptName || result.review.docstatus !== result.summary.docstatus))) {
    throw new ReceiptRequestError("unavailable");
  }
  if (result.invoice_source?.receipt !== result.summary.name || result.summary.docstatus !== 1 || result.items.length !== 1) {
    delete result.invoice_source;
  }
  return result;
}
