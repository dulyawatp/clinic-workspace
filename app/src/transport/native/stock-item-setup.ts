import { z } from "zod";
import { FRAPPE_CSRF_HEADER, frappeRequest } from "./frappe";
import { nativeCsrfToken } from "./session";

const method = "clinic_ui.api.inventory.";
const text = z.string().min(1).max(140).refine((value) =>
  value === value.trim() && !/[\p{C}<>]/u.test(value));
const snapshot = z.strictObject({
  code: text, name: text, group: text, uom: text,
  tracking: z.enum(["ordinary", "batch"]), track_expiry: z.boolean(),
}).refine(({ tracking, track_expiry }) => tracking === "batch" || !track_expiry);
const options = z.strictObject({
  item_groups: z.array(text), uoms: z.array(text), can_create: z.boolean(),
}).refine(({ can_create, item_groups, uoms }) => !can_create || (item_groups.length > 0 && uoms.length > 0));
const error = z.strictObject({ code: z.string() });

export type StockItemSnapshot = z.infer<typeof snapshot>;
export type StockItemInput = StockItemSnapshot;
export type StockItemSetupOptions = z.infer<typeof options>;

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
  const result = await read("stock_item_setup_options", {}, options, signal);
  return result.state === "ready" ? { state: "ready", options: result.value } as const : result;
}

export async function readStockItemSetupStatus(code: string, signal: AbortSignal) {
  if (!text.safeParse(code).success) return { state: "unavailable" } as const;
  const result = await read("stock_item_setup_status", { code }, snapshot.nullable(), signal);
  if (result.state !== "ready") return result;
  if (result.value === null) return { state: "missing" } as const;
  return result.value.code === code
    ? { state: "found", item: result.value } as const
    : { state: "unavailable" } as const;
}

export async function createStockItem(input: StockItemInput) {
  const submitted = snapshot.safeParse(input);
  if (!submitted.success) return { state: "rejected" } as const;
  const token = nativeCsrfToken();
  if (!token) return { state: "denied" } as const;
  try {
    const response = await post("create_stock_item", submitted.data, token);
    const body: unknown = await response.json();
    if (response.ok) {
      const saved = z.object({ message: snapshot }).safeParse(body);
      if (saved.success) {
        const item = saved.data.message;
        if (item.code === submitted.data.code && item.name === submitted.data.name &&
            item.group === submitted.data.group && item.uom === submitted.data.uom &&
            item.tracking === submitted.data.tracking && item.track_expiry === submitted.data.track_expiry)
          return { state: "created", item } as const;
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
