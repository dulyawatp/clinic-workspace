import { afterEach, describe, expect, it, vi } from "vitest";
import {
  createStockItem, createStockItemPrice, readStockItemPriceOptions, readStockItemPriceStatus,
  readStockItemSetupOptions, readStockItemSetupStatus,
} from "./stock-item-setup";

const session = vi.hoisted(() => ({ token: "csrf" as string | null }));
vi.mock("./session", () => ({ nativeCsrfToken: () => session.token }));

const item = {
  code: "SKU-1", name: "Stock item", group: "Consumables", uom: "Box",
  is_stock_item: true, is_purchase_item: true, is_sales_item: false,
  has_batch_no: true, has_expiry_date: true, shelf_life_in_days: -12,
} as const;
const { code: _code, name: _name, group: _group, uom: _uom, ...item_defaults } = item;
const options = { item_groups: ["Consumables"], uoms: ["Box"], can_create: true, item_defaults, batch_tracking_available: true };
const input = item;
const signal = new AbortController().signal;
const method = "/api/method/clinic_ui.api.inventory.";

describe("native stock item setup", () => {
  afterEach(() => {
    session.token = "csrf";
    vi.restoreAllMocks();
  });

  it("uses POST and CSRF for options, creation and exact status", async () => {
    const fetch = vi.spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(Response.json({ message: options }))
      .mockResolvedValueOnce(Response.json({ message: item }))
      .mockResolvedValueOnce(Response.json({ message: item }))
      .mockResolvedValueOnce(Response.json({ message: null }));
    await expect(readStockItemSetupOptions(signal)).resolves.toEqual({ state: "ready", options });
    await expect(createStockItem(input)).resolves.toEqual({ state: "created", item });
    await expect(readStockItemSetupStatus(input, signal)).resolves.toEqual({ state: "found", item });
    await expect(readStockItemSetupStatus(input, signal)).resolves.toEqual({ state: "missing" });
    expect(fetch.mock.calls.map(([url, request]) => [
      url, request?.method, new Headers(request?.headers).get("X-Frappe-CSRF-Token"), JSON.parse(String(request?.body)),
    ])).toEqual([
      [`${method}stock_item_setup_options`, "POST", "csrf", { unified: true }],
      [`${method}create_stock_item`, "POST", "csrf", input],
      [`${method}stock_item_setup_status`, "POST", "csrf", { item: input }],
      [`${method}stock_item_setup_status`, "POST", "csrf", { item: input }],
    ]);
  });

  it("requires exact validated snapshots; missing envelope is not an exact miss", async () => {
    const fetch = vi.spyOn(globalThis, "fetch");
    for (const changes of [
      { code: "sku-1" }, { name: "Other" }, { group: "Other" }, { uom: "Other" },
      { is_stock_item: false }, { is_purchase_item: false }, { is_sales_item: true }, { has_batch_no: false },
      { has_expiry_date: false }, { shelf_life_in_days: 0 }, { hidden: "value" },
    ]) {
      fetch.mockResolvedValueOnce(Response.json({ message: { ...item, ...changes } }));
      await expect(createStockItem(input)).resolves.toEqual({ state: "unknown" });
    }
    fetch.mockResolvedValueOnce(Response.json({ message: { ...item, code: "sku-1" } }));
    await expect(readStockItemSetupStatus(input, signal)).resolves.toEqual({ state: "unavailable" });
    fetch.mockResolvedValueOnce(Response.json({}));
    await expect(readStockItemSetupStatus(input, signal)).resolves.toEqual({ state: "unavailable" });
    fetch.mockResolvedValueOnce(Response.json({ message: { ...options, can_create: 1 } }));
    await expect(readStockItemSetupOptions(signal)).resolves.toEqual({ state: "unavailable" });
  });

  it("distinguishes authoritative refusal from an ambiguous dispatched response without retry", async () => {
    const fetch = vi.spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(Response.json({ code: "FORBIDDEN" }, { status: 403 }))
      .mockResolvedValueOnce(Response.json({ code: "OPERATION_CONFLICT" }, { status: 409 }))
      .mockResolvedValueOnce(Response.json({ code: "VALIDATION" }, { status: 417 }))
      .mockResolvedValueOnce(new Response("proxy error", { status: 403 }))
      .mockResolvedValueOnce(Response.json({ code: "CONFLICT_STALE" }, { status: 409 }))
      .mockRejectedValueOnce(new Error("lost connection"));
    for (const state of ["denied", "conflict", "rejected", "unknown", "unknown", "unknown"]) {
      await expect(createStockItem(input)).resolves.toEqual({ state });
    }
    expect(fetch).toHaveBeenCalledTimes(6);
  });

  it("rejects invalid input and missing CSRF without dispatch", async () => {
    const fetch = vi.spyOn(globalThis, "fetch");
    await expect(createStockItem({ ...input, shelf_life_in_days: 0.5 })).resolves.toEqual({ state: "rejected" });
    session.token = null;
    await expect(createStockItem(input)).resolves.toEqual({ state: "denied" });
    await expect(readStockItemSetupOptions(signal)).resolves.toEqual({ state: "denied" });
    await expect(readStockItemSetupStatus(input, signal)).resolves.toEqual({ state: "denied" });
    expect(fetch).not.toHaveBeenCalled();
  });

  it("keeps selling price options and exact status on their independent POSTs", async () => {
    const input = { item_code: item.code, price_list: "Selling", price_list_rate: 0 };
    const choices = { price_lists: [{ name: "Selling", currency: "THB" }], default_price_list: null };
    const result = { ...input, item_price: "IP-1", currency: "THB" };
    const fetch = vi.spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(Response.json({ message: choices }))
      .mockResolvedValueOnce(Response.json({ message: { ...result, price_list_rate: 5 } }))
      .mockResolvedValueOnce(Response.json({ message: null }))
      .mockResolvedValueOnce(Response.json({ message: result }));
    await expect(readStockItemPriceOptions(item.code, signal)).resolves.toEqual({ state: "ready", value: choices });
    await expect(createStockItemPrice(input)).resolves.toEqual({ state: "unknown" });
    await expect(readStockItemPriceStatus(input, signal)).resolves.toEqual({ state: "missing" });
    await expect(readStockItemPriceStatus(input, signal)).resolves.toEqual({ state: "found", item: result });
    expect(fetch.mock.calls.map(([url, request]) => [url, JSON.parse(String(request?.body))]))
      .toEqual([
        [`${method}stock_item_price_options`, { item_code: item.code }],
        [`${method}create_stock_item_price`, input],
        [`${method}stock_item_price_status`, input],
        [`${method}stock_item_price_status`, input],
      ]);
  });
});
