import { z } from "zod";
import { FRAPPE_CSRF_HEADER, frappeRequest } from "./frappe";
import { nativeCsrfToken } from "./session";

const method = "clinic_ui.api.inventory.";
const text = z.string().min(1).max(140).refine((value) =>
  value === value.trim() && !/[\p{C}<>]/u.test(value));
const itemDefaults = z.strictObject({
  is_stock_item: z.boolean(), is_purchase_item: z.boolean(), is_sales_item: z.boolean(),
  has_batch_no: z.boolean(), has_expiry_date: z.boolean(), shelf_life_in_days: z.number().int(),
});
const snapshot = itemDefaults.extend({ code: text, name: text, group: text, uom: text });
const unifiedOptions = z.strictObject({
  item_groups: z.array(text), uoms: z.array(text), can_create: z.boolean(),
  item_defaults: itemDefaults.nullable(), batch_tracking_available: z.boolean(),
}).refine(({ can_create, item_groups, uoms, item_defaults }) =>
  !can_create || (item_groups.length > 0 && uoms.length > 0 && item_defaults !== null));
const priceOptions = z.strictObject({
  price_lists: z.array(z.strictObject({ name: text, currency: text })), default_price_list: text.nullable(),
});
const priceInput = z.strictObject({ item_code: text, price_list: text, price_list_rate: z.number() });
const priceSnapshot = priceInput.extend({ currency: text, item_price: text });
const error = z.strictObject({ code: z.string() });

export type StockItemSnapshot = z.infer<typeof snapshot>;
export type StockItemInput = StockItemSnapshot;
export type StockItemDefaults = z.infer<typeof itemDefaults>;
export type StockItemSetupOptions = z.infer<typeof unifiedOptions>;
export type StockItemPriceOptions = z.infer<typeof priceOptions>;
export type StockItemPriceInput = z.infer<typeof priceInput>;
export type StockItemPriceSnapshot = z.infer<typeof priceSnapshot>;

function post(methodName: string, body: object, token: string, signal?: AbortSignal) {
  return frappeRequest(`${method}${methodName}`, {
    method: "POST", headers: { "Content-Type": "application/json", [FRAPPE_CSRF_HEADER]: token },
    body: JSON.stringify(body), signal,
  });
}

async function read<T>(methodName: string, body: object, schema: z.ZodType<T>, signal: AbortSignal) {
  const token = nativeCsrfToken();
  if (!token) return { state: "denied" } as const;
  try {
    const response = await post(methodName, body, token, signal);
    if (response.status === 401 || response.status === 403) return { state: "denied" } as const;
    if (response.ok) {
      const parsed = z.object({ message: schema }).safeParse(await response.json());
      if (parsed.success) return { state: "ready", value: parsed.data.message } as const;
    }
  } catch {
    // Aborted or stale request cannot establish an exact result.
  }
  return { state: "unavailable" } as const;
}

export async function readStockItemSetupOptions(signal: AbortSignal) {
  const result = await read("stock_item_setup_options", { unified: true }, unifiedOptions, signal);
  return result.state === "ready" ? { state: "ready", options: result.value } as const : result;
}

function matches<T extends object>(input: T, result: T) {
  return (Object.keys(input) as Array<keyof T>).every((key) => input[key] === result[key]);
}

export async function readStockItemSetupStatus(input: StockItemInput, signal: AbortSignal) {
  const parsed = snapshot.safeParse(input);
  if (!parsed.success) return { state: "unavailable" } as const;
  return readExact("stock_item_setup_status", { item: parsed.data }, snapshot, parsed.data, signal);
}

export async function readStockItemPriceOptions(code: string, signal: AbortSignal) {
  if (!text.safeParse(code).success) return { state: "unavailable" } as const;
  return read("stock_item_price_options", { item_code: code }, priceOptions, signal);
}

export async function readStockItemPriceStatus(input: StockItemPriceInput, signal: AbortSignal) {
  const parsed = priceInput.safeParse(input);
  if (!parsed.success) return { state: "unavailable" } as const;
  return readExact("stock_item_price_status", parsed.data, priceSnapshot, parsed.data, signal);
}

async function readExact<T extends object, R extends T>(
  methodName: string, body: object, schema: z.ZodType<R>, input: T, signal: AbortSignal,
) {
  const result = await read(methodName, body, schema.nullable(), signal);
  if (result.state !== "ready") return result;
  if (result.value === null) return { state: "missing" } as const;
  return matches(input, result.value)
    ? { state: "found", item: result.value } as const
    : { state: "unavailable" } as const;
}

export async function createStockItem(input: StockItemInput) {
  const submitted = snapshot.safeParse(input);
  if (!submitted.success) return { state: "rejected" } as const;
  return create("create_stock_item", submitted.data, snapshot);
}

export async function createStockItemPrice(input: StockItemPriceInput) {
  const submitted = priceInput.safeParse(input);
  if (!submitted.success) return { state: "rejected" } as const;
  return create("create_stock_item_price", submitted.data, priceSnapshot);
}

async function create<T extends object, R extends T>(methodName: string, input: T, schema: z.ZodType<R>) {
  const token = nativeCsrfToken();
  if (!token) return { state: "denied" } as const;
  try {
    const response = await post(methodName, input, token);
    const body: unknown = await response.json();
    if (response.ok) {
      const saved = z.object({ message: schema }).safeParse(body);
      if (saved.success) {
        if (matches(input, saved.data.message)) return { state: "created", item: saved.data.message } as const;
      }
    } else {
      const parsed = error.safeParse(body);
      if (parsed.success) {
        const code = parsed.data.code;
        if ((response.status === 401 && code === "AUTH_EXPIRED") || (response.status === 403 && code === "FORBIDDEN"))
          return { state: "denied" } as const;
        if (response.status === 409 && code === "OPERATION_CONFLICT") return { state: "conflict" } as const;
        if ([400, 417, 422].includes(response.status) && code === "VALIDATION")
          return { state: "rejected" } as const;
      }
    }
  } catch {
    // A dispatched request may commit even when the response is lost.
  }
  return { state: "unknown" } as const;
}
