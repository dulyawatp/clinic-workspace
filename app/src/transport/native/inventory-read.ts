export type InventoryKind = "items" | "batches" | "balances" | "movements";
type InventoryResourceKind = InventoryKind | "warehouses";

export interface InventoryRows {
  items: { name: string; item_code: string; item_name: string; stock_uom: string; disabled: number; is_stock_item: number; has_batch_no: number };
  batches: { name: string; batch_id: string; item: string; expiry_date: string | null; disabled: number };
  balances: {
    name: string; item_code: string; warehouse: string; stock_uom: string; actual_qty: number; projected_qty: number;
    reorder_level?: number | null; reorder_status?: "low" | "ok" | "notConfigured" | "unavailable";
  };
  movements: { name: string; item_code: string; warehouse: string; posting_date: string; posting_time: string; actual_qty: number; qty_after_transaction: number; voucher_type: string; voucher_no: string; is_cancelled: number };
  warehouses: { name: string; company: string; disabled: number };
}

export class InventoryReadError extends Error {
  constructor(readonly kind: "permission" | "unavailable") {
    super(kind);
  }
}

function isAbort(cause: unknown): boolean {
  return typeof cause === "object" && cause !== null && "name" in cause && cause.name === "AbortError";
}

function escapeLikeTerm(term: string): string {
  return term.replace(/[\\%_]/g, "\\$&");
}

const resources = {
  items: { doctype: "Item", fields: ["name", "item_code", "item_name", "stock_uom", "disabled", "is_stock_item", "has_batch_no"], numbers: ["disabled", "is_stock_item", "has_batch_no"], filters: { is_stock_item: 1 } },
  batches: { doctype: "Batch", fields: ["name", "batch_id", "item", "expiry_date", "disabled"], numbers: ["disabled"], filters: {} },
  balances: { doctype: "Bin", fields: ["name", "item_code", "warehouse", "stock_uom", "actual_qty", "projected_qty"], numbers: ["actual_qty", "projected_qty"], filters: {} },
  movements: { doctype: "Stock Ledger Entry", fields: ["name", "item_code", "warehouse", "posting_date", "posting_time", "actual_qty", "qty_after_transaction", "voucher_type", "voucher_no", "is_cancelled"], numbers: ["actual_qty", "qty_after_transaction", "is_cancelled"], filters: { is_cancelled: 0 } },
  warehouses: { doctype: "Warehouse", fields: ["name", "company", "disabled"], numbers: ["disabled"], filters: { is_group: 0 } },
};

export interface NativeItemReorderLevel {
  warehouse: string;
  warehouse_group: string;
  warehouse_reorder_level: number;
  warehouse_reorder_qty: number;
  material_request_type: string;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

export async function readNativeItemReorderLevels(itemCode: string, signal?: AbortSignal): Promise<NativeItemReorderLevel[]> {
  let response: Response;
  try {
    response = await fetch(`/api/resource/Item/${encodeURIComponent(itemCode)}`, {
      credentials: "same-origin", cache: "no-store", redirect: "error", signal,
    });
  } catch (cause) {
    if (isAbort(cause)) throw cause;
    throw new InventoryReadError("unavailable");
  }
  if (response.status === 401 || response.status === 403) throw new InventoryReadError("permission");
  if (!response.ok) throw new InventoryReadError("unavailable");
  const body: unknown = await response.json().catch((cause: unknown) => {
    if (isAbort(cause)) throw cause;
    return null;
  });
  if (!isRecord(body) || !isRecord(body.data) || !Array.isArray(body.data.reorder_levels)) {
    throw new InventoryReadError("unavailable");
  }
  return body.data.reorder_levels.map((row: unknown) => {
    if (!isRecord(row) ||
        typeof row.warehouse !== "string" || typeof row.warehouse_group !== "string" ||
        typeof row.warehouse_reorder_level !== "number" || !Number.isFinite(row.warehouse_reorder_level) ||
        typeof row.warehouse_reorder_qty !== "number" || !Number.isFinite(row.warehouse_reorder_qty) ||
        typeof row.material_request_type !== "string") {
      throw new InventoryReadError("unavailable");
    }
    return {
      warehouse: row.warehouse,
      warehouse_group: row.warehouse_group,
      warehouse_reorder_level: row.warehouse_reorder_level,
      warehouse_reorder_qty: row.warehouse_reorder_qty,
      material_request_type: row.material_request_type,
    };
  });
}

export async function readNativeInventory<K extends InventoryResourceKind>(
  kind: K, offset: number, signal?: AbortSignal, itemSearch?: { term: string; exactCode?: boolean },
  warehouseSearch?: { company: string; term: string },
): Promise<{ rows: InventoryRows[K][]; hasMore: boolean }> {
  const resource = resources[kind];
  if (!resource || !Number.isSafeInteger(offset) || offset < 0) throw new InventoryReadError("unavailable");
  if (warehouseSearch && (!warehouseSearch.company.trim() || !warehouseSearch.term.trim())) {
    return { rows: [], hasMore: false };
  }
  const query = new URLSearchParams({
    fields: JSON.stringify(resource.fields),
    filters: JSON.stringify(resource.filters),
    limit_start: String(offset),
    limit_page_length: "26",
    order_by: "name asc",
  });
  if (kind === "items" && itemSearch !== undefined) {
    const { term, exactCode } = itemSearch;
    query.set("filters", JSON.stringify({ is_stock_item: 1, disabled: 0, ...(exactCode && { item_code: term }) }));
    if (!exactCode) {
      const pattern = `%${term}%`;
      query.set("or_filters", JSON.stringify([["item_code", "like", pattern], ["item_name", "like", pattern]]));
    }
  }
  if (kind === "warehouses" && warehouseSearch) {
    query.set("filters", JSON.stringify([
      ["company", "=", warehouseSearch.company], ["disabled", "=", 0], ["is_group", "=", 0],
      ["name", "like", `%${escapeLikeTerm(warehouseSearch.term.trim())}%`],
    ]));
  }
  let response: Response;
  try {
    response = await fetch(`/api/resource/${encodeURIComponent(resource.doctype)}?${query}`, {
      credentials: "same-origin", cache: "no-store", redirect: "error", signal,
    });
  } catch (cause) {
    if (isAbort(cause)) throw cause;
    throw new InventoryReadError("unavailable");
  }
  if (response.status === 401 || response.status === 403) throw new InventoryReadError("permission");
  if (!response.ok) throw new InventoryReadError("unavailable");
  const body: unknown = await response.json().catch((cause: unknown) => {
    if (isAbort(cause)) throw cause;
    return null;
  });
  if (!body || typeof body !== "object" || !("data" in body) || !Array.isArray(body.data) || body.data.length > 26) {
    throw new InventoryReadError("unavailable");
  }
  for (const row of body.data) {
    if (!row || typeof row !== "object" || Array.isArray(row)) throw new InventoryReadError("unavailable");
    for (const field of resource.fields) {
      const value: unknown = row[field];
      if (kind === "batches" && field === "expiry_date" && value === null) continue;
      if (resource.numbers.includes(field) ? typeof value !== "number" || !Number.isFinite(value) : typeof value !== "string") {
        throw new InventoryReadError("unavailable");
      }
    }
    if (kind === "warehouses" && warehouseSearch &&
        (row.company !== warehouseSearch.company || row.disabled !== 0 || !row.name || row.name !== row.name.trim())) {
      throw new InventoryReadError("unavailable");
    }
  }
  return { rows: body.data.slice(0, 25) as InventoryRows[K][], hasMore: body.data.length > 25 };
}

export async function searchReceivableItems(term: string, signal: AbortSignal, options?: { exactCode?: boolean }) {
  const page = await readNativeInventory("items", 0, signal, { term, exactCode: options?.exactCode });
  const rows = page.rows.filter((row) => row.disabled === 0 && row.is_stock_item === 1 &&
    row.item_code.trim() && row.item_code === row.item_code.trim() && row.item_name.trim() && row.stock_uom.trim());
  return { ...page, rows };
}

export function searchTransferItems(term: string, signal: AbortSignal) {
  return searchReceivableItems(escapeLikeTerm(term), signal);
}

export function searchTransferWarehouses(
  company: string, term: string, signal: AbortSignal,
): Promise<{ rows: InventoryRows["warehouses"][]; hasMore: boolean }> {
  return readNativeInventory("warehouses", 0, signal, undefined, { company, term });
}
