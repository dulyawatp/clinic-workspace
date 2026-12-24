import { afterEach, expect, it, vi } from "vitest";
import { createProduct, type ProductInput, readProductSetupOptions } from "./product-setup";

vi.mock("./session", () => ({ nativeCsrfToken: () => "csrf" }));
afterEach(() => vi.restoreAllMocks());

const signal = new AbortController().signal;
const response = (message: unknown) => new Response(JSON.stringify({ message }));
const options = {
  price_list: "Selling", currency: "THB", item_groups: ["Products"], uoms: ["Unit"],
  medication_classes: ["Analgesic"], dosage_forms: ["Tablet"],
};

it.each([
  { flags: {}, batch: false, expiry: false },
  { flags: { batch_tracking_available: true }, batch: true, expiry: false },
  { flags: { batch_tracking_available: true, expiry_tracking_available: true }, batch: true, expiry: true },
])("reads native tracking options with independent defaults: $flags", async ({ flags, batch, expiry }) => {
  vi.spyOn(globalThis, "fetch").mockResolvedValue(response({ ...options, ...flags }));
  expect(await readProductSetupOptions(signal)).toEqual({
    state: "ready", options: { ...options, batch_tracking_available: batch, expiry_tracking_available: expiry },
  });
});

it.each([
  { batch_tracking_available: 1 },
  { expiry_tracking_available: "false" },
  { unexpected: true },
])("rejects invalid option fields: %j", async (extra) => {
  vi.spyOn(globalThis, "fetch").mockResolvedValue(response({ ...options, ...extra }));
  expect(await readProductSetupOptions(signal)).toEqual({ state: "unavailable" });
});

const product = { code: "ITEM-1", name: "Product", group: "Products", uom: "Unit", price_list: "Selling", rate: 10 };
const medication = {
  ...product, is_medication: true as const, medication_class: "Analgesic",
  strength: 500, strength_uom: "mg", dosage_form: "Tablet",
};
const lotOnly = { ...medication, has_batch_no: true as const };
const expiring = { ...lotOnly, has_expiry_date: true as const, shelf_life_in_days: 0 };

it.each<{ mode: string; input: ProductInput }>([
  { mode: "ordinary supply", input: { ...product, is_medication: false } },
  { mode: "ordinary medication", input: medication },
  { mode: "lot-only medication", input: lotOnly },
  { mode: "expiring medication with zero shelf life", input: expiring },
])("posts $mode without changing the body or receipt", async ({ input }) => {
  const receipt = { item_code: product.code, medication: input.is_medication ? "MED-1" : null, item_price: "PRICE-1" };
  const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(response(receipt));
  expect(await createProduct(input)).toEqual({ state: "created", receipt });
  expect(fetch).toHaveBeenCalledOnce();
  expect(fetch).toHaveBeenCalledWith("/api/method/clinic_ui.api.inventory.create_product", expect.objectContaining({
    method: "POST",
    headers: expect.objectContaining({ "X-Frappe-CSRF-Token": "csrf" }),
    body: JSON.stringify(input),
  }));
});

it("leaves a lost response uncertain without replaying the write", async () => {
  const fetch = vi.spyOn(globalThis, "fetch").mockRejectedValue(new Error("network"));
  expect(await createProduct(expiring)).toEqual({ state: "unknown" });
  expect(fetch).toHaveBeenCalledOnce();
});

it("does not accept unrecognized fields in a success receipt", async () => {
  vi.spyOn(globalThis, "fetch").mockResolvedValue(response({
    item_code: product.code, medication: "MED-1", item_price: "PRICE-1", has_batch_no: true,
  }));
  expect(await createProduct(lotOnly)).toEqual({ state: "unknown" });
});
