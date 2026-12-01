import { afterEach, describe, expect, it, vi } from "vitest";
import {
  createStockItem, readStockItemSetupOptions, readStockItemSetupStatus,
} from "./stock-item-setup";

const session = vi.hoisted(() => ({ token: "csrf" as string | null }));
vi.mock("./session", () => ({ nativeCsrfToken: () => session.token }));

const item = {
  code: "SKU-1", name: "Stock item", group: "Consumables", uom: "Box",
  tracking: "batch", track_expiry: true,
} as const;
const options = { item_groups: ["Consumables"], uoms: ["Box"], can_create: true };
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
    await expect(createStockItem(item)).resolves.toEqual({ state: "created", item });
    await expect(readStockItemSetupStatus(item.code, signal)).resolves.toEqual({ state: "found", item });
    await expect(readStockItemSetupStatus(item.code, signal)).resolves.toEqual({ state: "missing" });
    expect(fetch.mock.calls.map(([url, request]) => [
      url, request?.method, new Headers(request?.headers).get("X-Frappe-CSRF-Token"), request?.body,
    ])).toEqual([
      [`${method}stock_item_setup_options`, "POST", "csrf", "{}"],
      [`${method}create_stock_item`, "POST", "csrf", JSON.stringify(item)],
      [`${method}stock_item_setup_status`, "POST", "csrf", '{"code":"SKU-1"}'],
      [`${method}stock_item_setup_status`, "POST", "csrf", '{"code":"SKU-1"}'],
    ]);
  });

  it("requires exact validated snapshots; missing envelope is not an exact miss", async () => {
    const fetch = vi.spyOn(globalThis, "fetch");
    for (const changes of [
      { code: "sku-1" }, { name: "Other" }, { group: "Other" }, { uom: "Other" },
      { tracking: "ordinary" }, { track_expiry: false }, { hidden: "value" },
    ]) {
      fetch.mockResolvedValueOnce(Response.json({ message: { ...item, ...changes } }));
      await expect(createStockItem(item)).resolves.toEqual({ state: "unknown" });
    }
    fetch.mockResolvedValueOnce(Response.json({ message: { ...item, code: "sku-1" } }));
    await expect(readStockItemSetupStatus(item.code, signal)).resolves.toEqual({ state: "unavailable" });
    fetch.mockResolvedValueOnce(Response.json({}));
    await expect(readStockItemSetupStatus(item.code, signal)).resolves.toEqual({ state: "unavailable" });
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
      await expect(createStockItem(item)).resolves.toEqual({ state });
    }
    expect(fetch).toHaveBeenCalledTimes(6);
  });

  it("rejects invalid input and missing CSRF without dispatch", async () => {
    const fetch = vi.spyOn(globalThis, "fetch");
    await expect(createStockItem({ ...item, tracking: "ordinary" })).resolves.toEqual({ state: "rejected" });
    session.token = null;
    await expect(createStockItem(item)).resolves.toEqual({ state: "denied" });
    await expect(readStockItemSetupOptions(signal)).resolves.toEqual({ state: "denied" });
    await expect(readStockItemSetupStatus(item.code, signal)).resolves.toEqual({ state: "denied" });
    expect(fetch).not.toHaveBeenCalled();
  });
});
