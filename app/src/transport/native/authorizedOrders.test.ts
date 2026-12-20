import { afterEach, expect, it, vi } from "vitest";
import { readAuthorizedOrders, reviewAuthorizedOrder } from "./authorizedOrders";
import { setClinicRequestContext } from "./frappe";
import { nativeCsrfToken } from "./session";

vi.mock("./session", () => ({ nativeCsrfToken: vi.fn(() => "csrf") }));

const row = { request: "MR-A", version: "2026-12-20 06:00:00", company: "Clinic A", medication: "Demo medication", item_code: "ITEM-A" };
const patient = { patient: "DEMO-PATIENT", patient_name: "Demo Name" };
const detail = {
  ...row, ...patient, quantity: 12, dosage: "DEMO-DOSE", dosage_form: "DEMO-FORM", period: "DEMO-PERIOD",
  comment: "Instructions\nas prescribed", stock_uom: "DEMO-STOCK-UOM",
};
const page = { items: [row], has_more: true, manual_review: true };
const signal = () => new AbortController().signal;

afterEach(() => {
  setClinicRequestContext(undefined);
  vi.mocked(nativeCsrfToken).mockReturnValue("csrf");
  vi.restoreAllMocks();
});

it("sends only offset and explicit identity/version in single scoped POSTs", async () => {
  setClinicRequestContext({ workspace: "PHA", sessionEpoch: "current" });
  const fetch = vi.spyOn(globalThis, "fetch")
    .mockResolvedValueOnce(Response.json({ message: page }))
    .mockResolvedValueOnce(Response.json({ message: detail }));
  await expect(readAuthorizedOrders(20, signal())).resolves.toEqual({ state: "ready", page });
  await expect(reviewAuthorizedOrder(row, signal())).resolves.toEqual({ state: "ready", order: detail });
  expect(fetch).toHaveBeenCalledTimes(2);
  for (const [index, method, body] of [
    [1, "authorized_orders", { offset: 20 }], [2, "review_order", { request: row.request, version: row.version }],
  ] as const) {
    expect(fetch).toHaveBeenNthCalledWith(index, `/api/method/clinic_ui.api.dispensing.${method}`,
      expect.objectContaining({
        method: "POST", body: JSON.stringify(body), cache: "no-store", credentials: "same-origin",
        headers: expect.objectContaining({
          "X-Clinic-Workspace": "PHA", "X-Clinic-Session-Epoch": "current", "X-Frappe-CSRF-Token": "csrf",
        }),
      }));
  }
});

it.each([
  { ...page, items: [{ ...row, ...patient }] },
  { ...page, items: [row, row] },
  { ...page, items: Array.from({ length: 21 }, (_, i) => ({ ...row, request: `MR-${i}` })) },
  { ...page, items: [{ ...row, request: "x".repeat(141) }] },
  { ...page, manual_review: 1 },
])("rejects malformed or private queue fields (%j)", async (data) => {
  const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message: data }));
  await expect(readAuthorizedOrders(0, signal())).resolves.toEqual({ state: "unavailable" });
  expect(fetch).toHaveBeenCalledTimes(1);
});

it.each([
  { company: "Other" }, { request: "Other" }, { version: "Other" }, { item_code: "Other" }, { medication: "Other" },
])("rejects stale detail without disclosing any fields (%j)", async (changes) => {
  vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message: { ...detail, ...changes } }));
  await expect(reviewAuthorizedOrder(row, signal())).resolves.toEqual({ state: "stale" });
});

it.each([
  { email: "private@example.test" }, { quantity: 0 }, { quantity: 0.5 }, { comment: false }, { stock_uom: " " },
])("rejects extra or malformed detail fields (%j)", async (changes) => {
  vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message: { ...detail, ...changes } }));
  await expect(reviewAuthorizedOrder(row, signal())).resolves.toEqual({ state: "unavailable" });
});

it("does not retry a lost response or accept details from a replaced session", async () => {
  setClinicRequestContext({ workspace: "PHA", sessionEpoch: "first" });
  const fetch = vi.spyOn(globalThis, "fetch").mockRejectedValueOnce(new TypeError("Failed to fetch"))
    .mockImplementationOnce(async () => {
      setClinicRequestContext({ workspace: "PHA", sessionEpoch: "second" });
      return Response.json({ message: detail });
    });
  await expect(reviewAuthorizedOrder(row, signal())).resolves.toEqual({ state: "lost" });
  expect(fetch).toHaveBeenCalledTimes(1);
  await expect(reviewAuthorizedOrder(row, signal())).resolves.toEqual({ state: "unavailable" });
  expect(fetch).toHaveBeenCalledTimes(2);
});

it("rejects an invalid offset and never sends without CSRF", async () => {
  const fetch = vi.spyOn(globalThis, "fetch");
  await expect(readAuthorizedOrders(-1, signal())).resolves.toEqual({ state: "unavailable" });
  vi.mocked(nativeCsrfToken).mockReturnValue(null);
  await expect(reviewAuthorizedOrder(row, signal())).resolves.toEqual({ state: "expired" });
  expect(fetch).not.toHaveBeenCalled();
});
