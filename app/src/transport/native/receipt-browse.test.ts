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
