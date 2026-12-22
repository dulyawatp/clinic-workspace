import { expect, it, vi } from "vitest";
import { searchReceiptSuppliers } from "./receipt-draft";

const request = vi.hoisted(() => vi.fn());
vi.mock("./frappe", () => ({
  frappeRequest: request,
  FRAPPE_CSRF_HEADER: "X-Frappe-CSRF-Token",
}));
vi.mock("./session", () => ({ nativeCsrfToken: () => "csrf" }));

function reply(message: unknown) {
  request.mockResolvedValueOnce(new Response(JSON.stringify({ message })));
}

it.each([0, 25])("sends literal assisted terms with offset %s and preserves valid display names", async (offset) => {
  const suppliers = [{ name: "SUP-1", supplier_name: "บริษัท ทดสอบ" }];
  const signal = new AbortController().signal;
  const query = "บริษัท_%\\";
  reply({ suppliers, has_more: true });
  await expect(searchReceiptSuppliers(query, false, signal, offset)).resolves.toEqual({ suppliers, has_more: true });
  expect(request).toHaveBeenLastCalledWith("clinic_ui.api.purchase_receipts.search_suppliers", expect.objectContaining({
    body: JSON.stringify({ query, exact: false, offset }), signal,
  }));
});

it("falls back to valid IDs when optional company names cannot be represented", async () => {
  reply({ suppliers: [
    { name: "SUP-1", supplier_name: 17 },
    { name: "SUP-2", supplier_name: "  " },
    { name: "SUP-3", supplier_name: "bad\u0000label" },
    { name: "SUP-4", supplier_name: null },
    { name: "SUP-5" },
    { name: "invalid\u0000id", supplier_name: "Valid label" },
  ], has_more: false });
  const signal = new AbortController().signal;
  const results = await searchReceiptSuppliers("sup", false, signal, 0);
  expect(results.suppliers.map(({ name, supplier_name }) => supplier_name ?? name))
    .toEqual(["SUP-1", "SUP-2", "SUP-3", "SUP-4", "SUP-5"]);
  expect(results.suppliers[3]).toEqual({ name: "SUP-4", supplier_name: null });
});

it.each([true, false])("does not send an offset for a three-argument lookup (exact: %s)", async (exact) => {
  const query = "SUP_%\\";
  const signal = new AbortController().signal;
  reply({ suppliers: [{ name: query, supplier_name: "Display only" }] });
  const result = await searchReceiptSuppliers(query, exact, signal);
  expect(result.has_more).toBe(false);
  if (exact) expect(result.suppliers).toEqual([{ name: query }]);
  expect(request).toHaveBeenLastCalledWith("clinic_ui.api.purchase_receipts.search_suppliers", expect.objectContaining({
    body: JSON.stringify({ query, exact }), signal,
  }));
});

it("keeps exact recovery strict about invalid IDs and preserves duplicate rows for collision detection", async () => {
  const signal = new AbortController().signal;
  reply({ suppliers: [{ name: "SUP-1" }, { name: "SUP-1" }], has_more: false });
  await expect(searchReceiptSuppliers("SUP-1", true, signal)).resolves.toEqual({
    suppliers: [{ name: "SUP-1" }, { name: "SUP-1" }], has_more: false,
  });
  reply({ suppliers: [{ name: "SUP-1" }, { name: "" }], has_more: false });
  await expect(searchReceiptSuppliers("SUP-1", true, signal)).rejects.toMatchObject({ kind: "unavailable" });
});
