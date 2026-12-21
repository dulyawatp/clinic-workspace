import { afterEach, describe, expect, it, vi } from "vitest";
import {
  HandoffDenied,
  previewPrivateBillingInvoice,
  reviewPrivateBillingEstimate,
  type PrivateBillingSnapshot,
} from "./private-billing-handoff";
vi.mock("./session", () => ({ nativeCsrfToken: () => "csrf" }));
const consultation = {
  kind: "consultation", service_display: "Consultation", quantity: 1,
  billing_status_at_snapshot: null, state: "unknown",
} as const;
const lab = {
  kind: "lab", service_display: "Blood Test", quantity: 1,
  billing_status_at_snapshot: "Pending", state: "snapshot",
} as const;
const snapshot: PrivateBillingSnapshot = {
  state: "ready", appointment_number: "APPT-1", rows: [consultation, lab],
};
const consultationPrice = { ...consultation, rate: "150.00", amount: "150.00" };
const labPrice = { ...lab, rate: "0.01", amount: "0.01" };
const estimate = {
  state: "ready", appointment_number: "APPT-1", currency: "THB",
  rows: [consultationPrice, labPrice], grand_total: "150.01",
};
const ready = { ...estimate, basis: "native_mapping" };
afterEach(() => vi.restoreAllMocks());
describe("private billing preview transport", () => {
  it("does not request a preview for complete billable mixed rows", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message: ready }));
    const mixed: PrivateBillingSnapshot = {
      ...snapshot,
      rows: [consultation, {
        kind: "medication", service_display: "Paracetamol", quantity: 2,
        billing_status_at_snapshot: "Pending", state: "snapshot", stock_uom: "Tablet",
      }],
    };

    await expect(previewPrivateBillingInvoice(mixed, new AbortController().signal)).rejects.toThrow("Handoff unavailable");
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("posts only the appointment number once and returns the native mapping preview", async () => {
    const signal = new AbortController().signal;
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message: ready }));
    expect(previewPrivateBillingInvoice).toBeTypeOf("function");
    await expect(previewPrivateBillingInvoice(snapshot, signal)).resolves.toEqual(ready);
    expect(fetchMock).toHaveBeenCalledExactlyOnceWith(
      "/api/method/clinic_ui.api.cashier_billing_handoff.preview",
      expect.objectContaining({
        method: "POST", signal,
        headers: expect.objectContaining({
          "content-type": "application/json", "X-Frappe-CSRF-Token": "csrf",
        }),
        body: '{"appointment_number":"APPT-1"}',
      }),
    );
  });
  it("returns unavailable without retry or fallback", async () => {
    const message = { state: "unavailable" };
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message }));
    expect(previewPrivateBillingInvoice).toBeTypeOf("function");
    await expect(previewPrivateBillingInvoice(snapshot, new AbortController().signal)).resolves.toEqual(message);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });
  it.each([
    ["missing basis", estimate],
    ["wrong basis", { ...ready, basis: "estimate" }],
    ["unavailable with basis", { state: "unavailable", basis: "native_mapping" }],
    ["ready extra field", { ...ready, extra: true }],
    ["wrong appointment", { ...ready, appointment_number: "APPT-2" }],
    ["wrong row count", { ...ready, rows: [consultationPrice] }],
    ["wrong row order", { ...ready, rows: [labPrice, consultationPrice] }],
    ["changed kind", { ...ready, rows: [{ ...consultationPrice, kind: "lab" }, labPrice] }],
    ["changed label", { ...ready, rows: [{ ...consultationPrice, service_display: "Other" }, labPrice] }],
    ["changed quantity", { ...ready, rows: [{ ...consultationPrice, quantity: 2 }, labPrice] }],
    ["changed status", { ...ready, rows: [{ ...consultationPrice, billing_status_at_snapshot: "Pending" }, labPrice] }],
    ["changed state", { ...ready, rows: [consultationPrice, { ...labPrice, state: "unknown" }] }],
    ["invalid money", { ...ready, rows: [{ ...consultationPrice, rate: 150 }, labPrice] }],
  ])("rejects %s without retry or fallback", async (_label, message) => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message }));
    expect(previewPrivateBillingInvoice).toBeTypeOf("function");
    await expect(previewPrivateBillingInvoice(snapshot, new AbortController().signal)).rejects.toThrow();
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });
  it.each([401, 403])("preserves HandoffDenied on HTTP %i", async (status) => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response(null, { status }));
    expect(previewPrivateBillingInvoice).toBeTypeOf("function");
    await expect(previewPrivateBillingInvoice(snapshot, new AbortController().signal)).rejects.toBeInstanceOf(HandoffDenied);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });
  it("does not accept the preview basis on an estimate response", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message: ready }));
    await expect(reviewPrivateBillingEstimate(snapshot, new AbortController().signal)).rejects.toThrow();
  });
});
