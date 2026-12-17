import { http, HttpResponse } from "msw";
import { expect, it, vi } from "vitest";
import { server } from "../../test/msw/server";
import { readNativeInventory, readNativeItemReorderLevels, searchReceivableItems, searchTransferItems, searchTransferWarehouses } from "./inventory-read";

const samples = {
  items: { name: "MED-1", item_code: "MED-1", item_name: "Paracetamol", stock_uom: "Tablet", disabled: 0, is_stock_item: 1, has_batch_no: 1 },
  batches: { name: "LOT-1", batch_id: "LOT-1", item: "MED-1", expiry_date: null, disabled: 0 },
  balances: { name: "BIN-1", item_code: "MED-1", warehouse: "Pharmacy", stock_uom: "Tablet", actual_qty: 42, projected_qty: 42 },
  movements: { name: "SLE-1", item_code: "MED-1", warehouse: "Pharmacy", posting_date: "2026-01-01", posting_time: "12:00:00", actual_qty: -3, qty_after_transaction: 42, voucher_type: "Stock Entry", voucher_no: "STE-1", is_cancelled: 0 },
  warehouses: { name: "Pharmacy", company: "Clinic", disabled: 0 },
};

it.each([
  ["items", "Item", samples.items, { is_stock_item: 1 }],
  ["batches", "Batch", samples.batches, {}],
  ["balances", "Bin", samples.balances, {}],
  ["movements", "Stock Ledger Entry", samples.movements, { is_cancelled: 0 }],
  ["warehouses", "Warehouse", samples.warehouses, { is_group: 0 }],
] as const)("reads %s with explicit fields and bounded paging", async (kind, doctype, row, filters) => {
  let requestUrl: URL | undefined;
  server.use(http.get(`http://localhost:5173/api/resource/${doctype}`, ({ request }) => {
    requestUrl = new URL(request.url);
    return HttpResponse.json({ data: [row] });
  }));
  const fetchSpy = vi.spyOn(globalThis, "fetch");
  const signal = new AbortController().signal;
  try {
    await expect(readNativeInventory(kind, 25, signal)).resolves.toEqual({ rows: [row], hasMore: false });
    expect(JSON.parse(requestUrl!.searchParams.get("fields")!)).toEqual(Object.keys(row));
    expect(JSON.parse(requestUrl!.searchParams.get("filters")!)).toEqual(filters);
    expect(requestUrl!.searchParams.get("limit_start")).toBe("25");
    expect(requestUrl!.searchParams.get("limit_page_length")).toBe("26");
    expect(requestUrl!.searchParams.get("order_by")).toBe("name asc");
    expect(fetchSpy.mock.calls[0]?.[1]).toMatchObject({ credentials: "same-origin", cache: "no-store", redirect: "error", signal });
  } finally {
    fetchSpy.mockRestore();
  }
});

it("reads complete reorder levels through the permission-checked exact Item document", async () => {
  const item = {
    name: "MED-1",
    reorder_levels: [{
      warehouse: "Pharmacy", warehouse_group: "Pharmacy",
      warehouse_reorder_level: 20, warehouse_reorder_qty: 20, material_request_type: "Purchase",
    }],
  };
  let requestUrl: string | undefined;
  server.use(http.get("http://localhost:5173/api/resource/Item/MED-1", ({ request }) => {
    requestUrl = request.url;
    return HttpResponse.json({ data: item });
  }));
  await expect(readNativeItemReorderLevels("MED-1", new AbortController().signal)).resolves.toEqual(item.reorder_levels);
  expect(requestUrl).toBe("http://localhost:5173/api/resource/Item/MED-1");
});

it.each([401, 403])("maps Warehouse HTTP %i to permission", async (status) => {
  server.use(http.get("http://localhost:5173/api/resource/Warehouse", () => new HttpResponse(null, { status })));
  await expect(readNativeInventory("warehouses", 0)).rejects.toMatchObject({ kind: "permission" });
});

it.each([
  { data: [{ ...samples.warehouses, company: null }] },
  { data: [{ ...samples.warehouses, disabled: "0" }] },
  { data: Array(27).fill(samples.warehouses) },
])("rejects malformed Warehouse data", async (body) => {
  server.use(http.get("http://localhost:5173/api/resource/Warehouse", () => HttpResponse.json(body)));
  await expect(readNativeInventory("warehouses", 0)).rejects.toMatchObject({ kind: "unavailable" });
});

it("returns a bounded Warehouse sentinel page", async () => {
  const rows = Array.from({ length: 26 }, (_, i) => ({ ...samples.warehouses, name: `Warehouse-${i}` }));
  server.use(http.get("http://localhost:5173/api/resource/Warehouse", () => HttpResponse.json({ data: rows })));
  await expect(readNativeInventory("warehouses", 0)).resolves.toEqual({ rows: rows.slice(0, 25), hasMore: true });
});
it("searches a bounded Warehouse page by exact company and partial name", async () => {
  const rows = Array.from({ length: 26 }, (_, i) => ({ ...samples.warehouses, name: `Pharmacy-${i}` }));
  const queries: URLSearchParams[] = [];
  server.use(http.get("http://localhost:5173/api/resource/Warehouse", ({ request }) => {
    queries.push(new URL(request.url).searchParams);
    return HttpResponse.json({ data: rows });
  }));
  await expect(searchTransferWarehouses("Clinic", "  Pharm  ", new AbortController().signal))
    .resolves.toEqual({ rows: rows.slice(0, 25), hasMore: true });
  expect(queries).toHaveLength(1);
  const query = queries[0]!;
  expect(JSON.parse(query.get("filters")!)).toEqual([
    ["company", "=", "Clinic"], ["disabled", "=", 0], ["is_group", "=", 0], ["name", "like", "%Pharm%"],
  ]);
  expect(query.has("or_filters")).toBe(false);
  expect(query.get("limit_start")).toBe("0");
  expect(query.get("limit_page_length")).toBe("26");
});
it("searches Warehouse names with literal percent, underscore, and backslash", async () => {
  const row = { ...samples.warehouses, name: "Shelf 50%_A\\ - Clinic" };
  let query: URLSearchParams | undefined;
  server.use(http.get("http://localhost:5173/api/resource/Warehouse", ({ request }) => {
    query = new URL(request.url).searchParams;
    return HttpResponse.json({ data: [row] });
  }));
  await expect(searchTransferWarehouses("Clinic", "Shelf 50%_A\\", new AbortController().signal))
    .resolves.toEqual({ rows: [row], hasMore: false });
  expect(JSON.parse(query!.get("filters")!)).toEqual([
    ["company", "=", "Clinic"], ["disabled", "=", 0], ["is_group", "=", 0], ["name", "like", "%Shelf 50\\%\\_A\\\\%"],
  ]);
  expect(query!.has("or_filters")).toBe(false);
});
it.each([["", "Pharm"], [" \t", "Pharm"], ["Clinic", ""], ["Clinic", " \t"]])(
  "does not fetch Warehouse search for blank input (%j, %j)",
  async (company, term) => {
    const fetchSpy = vi.spyOn(globalThis, "fetch");
    try {
      await expect(searchTransferWarehouses(company, term, new AbortController().signal))
        .resolves.toEqual({ rows: [], hasMore: false });
      expect(fetchSpy).not.toHaveBeenCalled();
    } finally {
      fetchSpy.mockRestore();
    }
  },
);
it.each([
  { company: "Other Clinic" }, { company: "clinic" }, { disabled: 1 }, { name: " \t" }, { name: " Pharmacy" },
])("fails Warehouse search closed for an invalid row %j", async (invalid) => {
  const rows = [samples.warehouses, { ...samples.warehouses, ...invalid }];
  server.use(http.get("http://localhost:5173/api/resource/Warehouse", () => HttpResponse.json({ data: rows })));
  await expect(searchTransferWarehouses("Clinic", "Pharm", new AbortController().signal))
    .rejects.toMatchObject({ kind: "unavailable" });
});
it("fails Warehouse search closed for a wrong-company sentinel row", async () => {
  const rows = [...Array(25).fill(samples.warehouses), { ...samples.warehouses, company: "Other Clinic" }];
  server.use(http.get("http://localhost:5173/api/resource/Warehouse", () => HttpResponse.json({ data: rows })));
  await expect(searchTransferWarehouses("Clinic", "Pharm", new AbortController().signal))
    .rejects.toMatchObject({ kind: "unavailable" });
});
it.each([401, 403])("preserves Warehouse search permission failure on HTTP %i without retry", async (status) => {
  const fetchSpy = vi.spyOn(globalThis, "fetch");
  server.use(http.get("http://localhost:5173/api/resource/Warehouse", () => new HttpResponse(null, { status })));
  try {
    await expect(searchTransferWarehouses("Clinic", "Pharm", new AbortController().signal))
      .rejects.toMatchObject({ kind: "permission" });
    expect(fetchSpy).toHaveBeenCalledTimes(1);
  } finally {
    fetchSpy.mockRestore();
  }
});
it("passes Warehouse search signal to fetch and preserves abort unchanged", async () => {
  const abort = new DOMException("Aborted", "AbortError");
  const controller = new AbortController();
  const fetchSpy = vi.spyOn(globalThis, "fetch").mockImplementationOnce(() =>
    new Promise((_resolve, reject) => controller.signal.addEventListener("abort", () => reject(abort))),
  );
  try {
    const result = searchTransferWarehouses("Clinic", "Pharm", controller.signal);
    controller.abort();
    await expect(result).rejects.toBe(abort);
    expect(fetchSpy.mock.calls[0]?.[1]?.signal).toBe(controller.signal);
  } finally {
    fetchSpy.mockRestore();
  }
});
it("returns multiple distinct batches, including null expiry", async () => {
  const rows = [samples.batches, { ...samples.batches, name: "LOT-2", batch_id: "LOT-2", item: "MED-2", expiry_date: "2027-01-01" }, { ...samples.batches, name: "LOT-3", batch_id: "LOT-3", item: "MED-1", expiry_date: "2028-02-02" }];
  server.use(http.get("http://localhost:5173/api/resource/Batch", () => HttpResponse.json({ data: rows })));
  await expect(readNativeInventory("batches", 0)).resolves.toEqual({ rows, hasMore: false });
});

it("handles empty and sentinel pages", async () => {
  let rows: typeof samples.items[] = [];
  server.use(http.get("http://localhost:5173/api/resource/Item", () => HttpResponse.json({ data: rows })));
  await expect(readNativeInventory("items", 0)).resolves.toEqual({ rows: [], hasMore: false });
  rows = Array.from({ length: 26 }, (_, i) => ({ ...samples.items, name: `MED-${i}`, item_code: `MED-${i}` }));
  await expect(readNativeInventory("items", 0)).resolves.toEqual({ rows: rows.slice(0, 25), hasMore: true });
});

it("queries item code equality for a setup handoff without broad LIKE", async () => {
  const code = "BOX_%1";
  const row = { ...samples.items, name: code, item_code: code };
  let query: URLSearchParams | undefined;
  server.use(http.get("http://localhost:5173/api/resource/Item", ({ request }) => {
    query = new URL(request.url).searchParams;
    return HttpResponse.json({ data: [row] });
  }));
  await expect(searchReceivableItems(code, new AbortController().signal, { exactCode: true }))
    .resolves.toEqual({ rows: [row], hasMore: false });
  expect(JSON.parse(query!.get("filters")!)).toEqual({ is_stock_item: 1, disabled: 0, item_code: code });
  expect(query!.has("or_filters")).toBe(false);
});

it.each([["Para", "%Para%"], ["BOX_%\\", "%BOX_%\\%"]])("keeps normal receipt search for %j on item code or name LIKE", async (term, pattern) => {
  let query: URLSearchParams | undefined;
  server.use(http.get("http://localhost:5173/api/resource/Item", ({ request }) => {
    query = new URL(request.url).searchParams;
    return HttpResponse.json({ data: [samples.items, { ...samples.items, disabled: 1 }] });
  }));
  await expect(searchReceivableItems(term, new AbortController().signal))
    .resolves.toEqual({ rows: [samples.items], hasMore: false });
  expect(JSON.parse(query!.get("filters")!)).toEqual({ is_stock_item: 1, disabled: 0 });
  expect(JSON.parse(query!.get("or_filters")!)).toEqual([["item_code", "like", pattern], ["item_name", "like", pattern]]);
});
it.each([
  ["Saline 0.9%", "%Saline 0.9\\%%"],
  ["BOX_1", "%BOX\\_1%"],
  ["A\\", "%A\\\\%"],
])("searches transfer item code or name for literal %j", async (term, pattern) => {
  let query: URLSearchParams | undefined;
  const row = { ...samples.items, item_name: term };
  server.use(http.get("http://localhost:5173/api/resource/Item", ({ request }) => {
    query = new URL(request.url).searchParams;
    return HttpResponse.json({ data: [row, { ...row, disabled: 1 }] });
  }));
  await expect(searchTransferItems(term, new AbortController().signal))
    .resolves.toEqual({ rows: [row], hasMore: false });
  expect(JSON.parse(query!.get("filters")!)).toEqual({ is_stock_item: 1, disabled: 0 });
  expect(JSON.parse(query!.get("or_filters")!)).toEqual([["item_code", "like", pattern], ["item_name", "like", pattern]]);
});

it.each([401, 403])("maps HTTP %i to permission", async (status) => {
  server.use(http.get("http://localhost:5173/api/resource/Item", () => new HttpResponse(null, { status })));
  await expect(readNativeInventory("items", 0)).rejects.toMatchObject({ kind: "permission" });
});

it("propagates abort during fetch unchanged", async () => {
  const abort = new DOMException("Aborted", "AbortError");
  const controller = new AbortController();
  const fetchSpy = vi.spyOn(globalThis, "fetch").mockImplementationOnce(() =>
    new Promise((_resolve, reject) => controller.signal.addEventListener("abort", () => reject(abort))),
  );
  try {
    const result = readNativeInventory("items", 0, controller.signal);
    controller.abort();
    await expect(result).rejects.toBe(abort);
  } finally {
    fetchSpy.mockRestore();
  }
});

it("propagates abort during response body consumption unchanged", async () => {
  const abort = new DOMException("Aborted", "AbortError");
  const controller = new AbortController();
  const response = new Response();
  let bodyStarted!: () => void;
  const started = new Promise<void>((resolve) => { bodyStarted = resolve; });
  vi.spyOn(response, "json").mockImplementationOnce(() => new Promise((_resolve, reject) => {
    controller.signal.addEventListener("abort", () => reject(abort));
    bodyStarted();
  }));
  const fetchSpy = vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(response);
  try {
    const result = readNativeInventory("items", 0, controller.signal);
    await started;
    controller.abort();
    await expect(result).rejects.toBe(abort);
  } finally {
    fetchSpy.mockRestore();
  }
});

it.each([{ data: null }, {}, { data: [{ ...samples.movements, actual_qty: "3" }] }, { data: [{ ...samples.movements, qty_after_transaction: null }] }])("rejects malformed data", async (body) => {
  server.use(http.get("http://localhost:5173/api/resource/Stock Ledger Entry", () => HttpResponse.json(body)));
  await expect(readNativeInventory("movements", 0)).rejects.toMatchObject({ kind: "unavailable" });
});
