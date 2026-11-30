import { z } from "zod";
import { FRAPPE_CSRF_HEADER, frappeRequest } from "./frappe";
import { nativeCsrfToken } from "./session";

const text = z.string().min(1).refine((value) => value === value.trim());
const version = z.string().min(1);
const price = z.object({
  id: text, version, price_list: text, currency: text, uom: text.nullish(),
  rate: z.number().finite(), can_edit: z.boolean(),
  valid_from: z.iso.date().nullish(), valid_upto: z.iso.date().nullish(),
  customer: text.nullish(), supplier: text.nullish(), batch_no: text.nullish(),
  packing_unit: z.number().finite().nullish(), buying: z.boolean(), selling: z.boolean(),
});
const product = z.object({
  code: text, name: text, group: text, uom: text, version,
  can_edit_item: z.boolean(), item_groups: z.array(text),
  prices_available: z.boolean(), prices_has_more: z.boolean(), prices: z.array(price),
  next_price_cursor: version.nullable(),
});

export type SavedProduct = z.infer<typeof product>;
export type LinkedPrice = z.infer<typeof price>;
export type ProductChanges = { name?: string; group?: string };

async function request(action: "product_detail" | "update_product", code: string, body: object, signal?: AbortSignal) {
  const token = nativeCsrfToken();
  if (!token) return { state: "denied" } as const;
  try {
    const result = await frappeRequest(`clinic_ui.api.inventory.${action}`, {
      method: "POST", body: JSON.stringify(body), signal,
      headers: { "Content-Type": "application/json", [FRAPPE_CSRF_HEADER]: token },
    });
    if (result.status === 401 || result.status === 403) return { state: "denied" } as const;
    if (result.status === 409) return { state: "stale" } as const;
    if ([400, 417, 422].includes(result.status)) return { state: "rejected" } as const;
    if (result.ok) {
      const parsed = z.object({ message: product }).safeParse(await result.json());
      if (parsed.success && parsed.data.message.code === code)
        return { state: "ready", product: parsed.data.message } as const;
    }
  } catch { /* An update may have committed before its response was lost. */ }
  return { state: "unknown" } as const;
}

export function readSavedProduct(code: string, signal: AbortSignal, cursor?: string) {
  return request("product_detail", code, cursor ? { code, price_cursor: cursor } : { code }, signal);
}

export async function readExactPrice(code: string, id: string, signal: AbortSignal, first?: SavedProduct) {
  const visited = new Set<string>();
  let cursor: string | undefined;
  while (!signal.aborted) {
    const result = first ? { state: "ready", product: first } as const : await readSavedProduct(code, signal, cursor);
    first = undefined;
    if (result.state !== "ready") return { state: "unavailable" } as const;
    if (!result.product.prices_available) return { state: "unavailable" } as const;
    const exact = result.product.prices.find((entry) => entry.id === id && entry.selling);
    if (exact) return { state: "ready", price: exact } as const;
    if (!result.product.prices_has_more) return { state: "notListed" } as const;
    cursor = result.product.next_price_cursor ?? undefined;
    if (!cursor || visited.has(cursor)) break;
    visited.add(cursor);
  }
  return { state: "unavailable" } as const;
}

export function updateLinkedPrice(code: string, selected: LinkedPrice, rate: number) {
  return request("update_product", code, { code, price_id: selected.id, version: selected.version, changes: { rate } });
}

export async function updateSavedProduct(saved: SavedProduct, changes: ProductChanges) {
  const { code, version } = saved;
  const result = await request("update_product", code, { code, version, changes });
  if (result.state === "ready" && (result.product.uom !== saved.uom || result.product.version === version))
    return { state: "unknown" } as const;
  return result;
}
