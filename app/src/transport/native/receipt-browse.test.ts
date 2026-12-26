import { expect, it, vi } from "vitest";
import { frappeRequest } from "./frappe";
import { readReceiptDetail } from "./receipt-browse";

vi.mock("./session", () => ({ nativeCsrfToken: () => "csrf" }));
vi.mock("./frappe", async (importOriginal) => ({
  ...(await importOriginal<typeof import("./frappe")>()), frappeRequest: vi.fn(),
}));

it.each([
  ["supported", { delivery_review_available: true }, true],
  ["disabled", { delivery_review_available: false }, false],
  ["legacy", {}, undefined],
  ["string", { delivery_review_available: "true" }, undefined],
  ["number", { delivery_review_available: 1 }, undefined],
  ["null", { delivery_review_available: null }, undefined],
  ["object", { delivery_review_available: { can_save: true } }, undefined],
] as const)("decodes %s exact delivery review hint without changing native detail", async (_, hint, expected) => {
  const summary = {
    name: "PR-1", docstatus: 1, supplier: null, supplier_name: null, supplier_delivery_note: null,
    posting_date: null, currency: null, grand_total: null, warehouse: null,
  };
  vi.mocked(frappeRequest).mockResolvedValueOnce(new Response(JSON.stringify({
    message: { summary, items: [], review: null, review_state: "unsupported", ...hint },
  }), { headers: { "Content-Type": "application/json" } }));
  const result = await readReceiptDetail("PR-1", "", new AbortController().signal);
  expect(result.summary).toEqual(summary);
  expect(result.delivery_review_available).toBe(expected);
});

const invoiceSource = { receipt: "PR-1", receipt_modified: "2026-12-07 10:00:00.123456" };
const postedSummary = {
  name: "PR-1", docstatus: 1, supplier: null, supplier_name: null, supplier_delivery_note: null,
  posting_date: null, currency: null, grand_total: null, warehouse: null,
};
const item = { item_code: "GAUZE", item_name: null, qty: 1, uom: "Box", matches_query: false };

it.each([
  ["native timestamp", invoiceSource, 1, [item], invoiceSource],
  ["whole-second timestamp", { ...invoiceSource, receipt_modified: "2026-12-07 10:00:00" }, 1, [item],
    { ...invoiceSource, receipt_modified: "2026-12-07 10:00:00" }],
  ["missing hint", undefined, 1, [item], undefined],
  ["wrong receipt", { ...invoiceSource, receipt: "PR-2" }, 1, [item], undefined],
  ["extra key", { ...invoiceSource, company: "Other Clinic" }, 1, [item], undefined],
  ["malformed receipt", { ...invoiceSource, receipt: " PR-1" }, 1, [item], undefined],
  ["invalid timestamp", { ...invoiceSource, receipt_modified: "2026-02-30 10:00:00" }, 1, [item], undefined],
  ["timestamp with trailing newline", { ...invoiceSource, receipt_modified: `${invoiceSource.receipt_modified}\n` }, 1, [item], undefined],
  ["receipt version hash", { ...invoiceSource, receipt_modified: "a".repeat(64) }, 1, [item], undefined],
  ["draft receipt", invoiceSource, 0, [item], undefined],
  ["no visible item", invoiceSource, 1, [], undefined],
  ["multiple items", invoiceSource, 1, [item, { ...item, qty: 2 }], invoiceSource],
] as const)("decodes optional invoice source with %s", async (_, invoice_source, docstatus, items, expected) => {
  const summary = { ...postedSummary, docstatus };
  vi.mocked(frappeRequest).mockResolvedValueOnce(new Response(JSON.stringify({
    message: { summary, items, review: null, review_state: "unsupported", invoice_source },
  }), { headers: { "Content-Type": "application/json" } }));
  const result = await readReceiptDetail(summary.name, "", new AbortController().signal);
  expect(result.summary).toEqual(summary);
  expect(result.invoice_source).toEqual(expected);
});
