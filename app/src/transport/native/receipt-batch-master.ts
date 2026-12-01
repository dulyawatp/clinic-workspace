import { z } from "zod";
import { receiptReview, ReceiptRequestError, requestReceipt } from "./receipt-draft";

const name = receiptReview.shape.name.refine((value) => Array.from(value).length <= 140);
const version = z.string().regex(/^[a-f0-9]{64}$/);
const date = z.string().regex(/^\d{4}-\d{2}-\d{2}$/);
const batch = z.object({
  name, item: name, batch_id: name, expiry_date: date.nullable(), manufacturing_date: date.nullish(),
  disabled: z.union([z.literal(0), z.literal(1), z.boolean()]).nullish(),
  version,
});
const detail = z.object({ batch, version, can_delete: z.boolean() }).refine(({ batch, version }) => batch.version === version);
const page = z.object({
  item: z.object({
    name, has_batch_no: z.union([z.literal(0), z.literal(1), z.boolean()]),
    has_expiry_date: z.union([z.literal(0), z.literal(1), z.boolean()]).nullish(),
    shelf_life_in_days: z.number().finite().nonnegative().nullish(),
    naming: z.enum(["manual", "automatic"]), can_create: z.boolean(),
  }),
  rows: z.array(batch).max(25), next_offset: z.number().int().positive().nullable(),
});
export type ReceiptBatchDetail = z.infer<typeof detail>;
export type ReceiptBatchCreationPolicy = {
  showExpiry: boolean; expiryRequired: boolean; manufactureRequired: boolean; current: () => boolean;
};
const batchCreationInput = z.strictObject({
  item: name, batch_id: name, expiry_date: date.optional(), manufacturing_date: date.optional(),
});
type BatchCreationInput = z.infer<typeof batchCreationInput>;
export function validReceiptBatchIdentifier(value: string) { return name.safeParse(value).success; }

function rpc<T>(method: string, body: object, schema: z.ZodType<T>, signal?: AbortSignal) {
  return requestReceipt(method, body, schema, signal, "receipt_batch_master");
}

export async function readReceiptBatchPolicy(item: string, signal: AbortSignal) {
  const result = await rpc("lots", { item }, page, signal);
  if (result.item.name !== item || result.rows.some((row) => row.item !== item) ||
      (result.next_offset !== null && result.next_offset !== 25)) throw new ReceiptRequestError("unavailable");
  return result.item;
}

export async function readReceiptBatch(name: string, item: string, signal: AbortSignal) {
  const result = await rpc("lot_detail", { name }, detail, signal);
  if (result.batch.name !== name || result.batch.item !== item) throw new ReceiptRequestError("unavailable");
  return result;
}

export async function createReceiptBatch(input: BatchCreationInput) {
  const verified = batchCreationInput.safeParse(input);
  if (!verified.success) throw new ReceiptRequestError("rejected");
  const result = await rpc("create_lot", verified.data, detail);
  if (result.batch.item !== input.item || result.batch.batch_id !== input.batch_id || result.batch.name !== input.batch_id ||
      (input.expiry_date && result.batch.expiry_date !== input.expiry_date) ||
      (input.manufacturing_date && result.batch.manufacturing_date !== input.manufacturing_date) ||
      result.batch.disabled === true || result.batch.disabled === 1) throw new ReceiptRequestError("unavailable");
  return result;
}

export async function deleteReceiptBatch(expected: ReceiptBatchDetail) {
  const { batch, version, can_delete } = expected;
  if (!can_delete) throw new ReceiptRequestError("denied");
  const result = await rpc("delete_lot", { name: batch.name, item: batch.item, version },
    z.object({ deleted: z.literal(true), name }));
  if (result.name !== batch.name) throw new ReceiptRequestError("unavailable");
}
