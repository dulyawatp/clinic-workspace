import { z } from "zod";
import { FRAPPE_CSRF_HEADER, frappeRequest } from "./frappe";
import { nativeCsrfToken } from "./session";

const method = "clinic_ui.api.inventory.";
const text = z.string().min(1).refine((value) => value === value.trim());
const options = z.strictObject({
  price_list: text, currency: text, item_groups: z.array(text), uoms: z.array(text),
  medication_classes: z.array(text), dosage_forms: z.array(text),
  batch_tracking_available: z.boolean().default(false),
  expiry_tracking_available: z.boolean().default(false),
});
const receipt = z.strictObject({ item_code: text, medication: text.nullable(), item_price: text });

export type ProductSetupOptions = z.input<typeof options>;
type UntrackedProduct = { has_batch_no?: never; has_expiry_date?: never; shelf_life_in_days?: never };
export type ProductInput = { code: string; name: string; group: string; uom: string; price_list: string; rate: number } & (
  ({ is_medication: false } & UntrackedProduct) |
  ({ is_medication: true; medication_class: string; strength: number; strength_uom: string; dosage_form: string } & (
    UntrackedProduct |
    { has_batch_no: true; has_expiry_date?: never; shelf_life_in_days?: never } |
    { has_batch_no: true; has_expiry_date: true; shelf_life_in_days: number }
  ))
);
export type ProductReceipt = z.infer<typeof receipt>;

export async function readProductSetupOptions(signal: AbortSignal) {
  const response = await frappeRequest(`${method}product_setup_options`, { signal });
  if (response.status === 401 || response.status === 403) return { state: "denied" } as const;
  if (!response.ok) return { state: "unavailable" } as const;
  const parsed = z.object({ message: options }).safeParse(await response.json());
  return parsed.success ? { state: "ready", options: parsed.data.message } as const : { state: "unavailable" } as const;
}

export async function createProduct(input: ProductInput) {
  const token = nativeCsrfToken();
  if (!token) return { state: "denied" } as const;
  try {
    const response = await frappeRequest(`${method}create_product`, {
      method: "POST", headers: { "Content-Type": "application/json", [FRAPPE_CSRF_HEADER]: token },
      body: JSON.stringify(input),
    });
    if (response.status === 401 || response.status === 403) return { state: "denied" } as const;
    if (response.status === 409) return { state: "conflict" } as const;
    if (response.status === 400 || response.status === 417 || response.status === 422)
      return { state: "rejected" } as const;
    if (response.ok) {
      const parsed = z.object({ message: receipt }).safeParse(await response.json());
      if (parsed.success && parsed.data.message.item_code === input.code &&
          (parsed.data.message.medication !== null) === input.is_medication)
        return { state: "created", receipt: parsed.data.message } as const;
    }
  } catch { /* A dispatched request can commit even when its response is lost. */ }
  return { state: "unknown" } as const;
}

const existing = z.object({ item_code: text, item_name: text, stock_uom: text });
export type ExistingProduct = z.infer<typeof existing>;

export async function readExistingProduct(code: string, signal: AbortSignal) {
  const params = new URLSearchParams({
    fields: JSON.stringify(["item_code", "item_name", "stock_uom"]),
    filters: JSON.stringify({ item_code: code }),
    limit_page_length: "2",
  });
  const response = await fetch(`/api/resource/Item?${params}`, {
    credentials: "same-origin", cache: "no-store", redirect: "error", signal,
  });
  if (!response.ok) return null;
  const parsed = z.object({ data: z.tuple([existing]) }).safeParse(await response.json());
  return parsed.success && parsed.data.data[0].item_code === code ? parsed.data.data[0] : null;
}
