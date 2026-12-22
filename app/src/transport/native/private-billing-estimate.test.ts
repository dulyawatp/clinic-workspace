import { afterEach, describe, expect, it, vi } from "vitest";
import {
  canReviewPrivateBillingEstimate,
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
const consultationEstimate = { ...consultation, rate: "150.00", amount: "150.00" };
const labEstimate = { ...lab, rate: "0.01", amount: "0.01" };
const ready = {
  state: "ready", appointment_number: "APPT-1", currency: "THB",
  rows: [consultationEstimate, labEstimate], grand_total: "150.01",
};
const fractionalLab = { ...lab, quantity: 1.5 } as const;
const medication = {
  kind: "medication", service_display: "Paracetamol", quantity: 2,
  billing_status_at_snapshot: "Pending", state: "snapshot", stock_uom: "Tablet",
} as const;
const secondMedication = { ...medication, quantity: 3 };
const mixed: PrivateBillingSnapshot = {
  ...snapshot, rows: [consultation, fractionalLab, medication, secondMedication],
};
const fractionalLabEstimate = { ...fractionalLab, rate: "10.00", amount: "15.00" };
const medicationEstimate = { ...medication, rate: "10.00", amount: "20.00" };
const secondMedicationEstimate = { ...secondMedication, rate: "10.00", amount: "30.00" };
const mixedReady = {
  ...ready,
  rows: [consultationEstimate, fractionalLabEstimate, medicationEstimate, secondMedicationEstimate],
  grand_total: "215.00",
};
const freeMedication = { ...secondMedication, state: "no_charge" } as const;
const freeMedicationEstimate = { ...freeMedication, rate: "0.00", amount: "0.00" };
const mixedWithFreeMedication: PrivateBillingSnapshot = {
  ...mixed, rows: [consultation, fractionalLab, medication, freeMedication],
};
const mixedReadyWithFreeMedication = {
  ...mixedReady, rows: [consultationEstimate, fractionalLabEstimate, medicationEstimate, freeMedicationEstimate],
  grand_total: "185.00",
};

afterEach(() => vi.restoreAllMocks());

describe.each([
  { operation: "estimate", request: reviewPrivateBillingEstimate, extra: {} },
  { operation: "preview", request: previewPrivateBillingInvoice, extra: { basis: "native_mapping" } },
])("mixed $operation transport with an explicit no-charge medication", ({ request, extra }) => {
  it("returns the ordered rows with the free line's exact status, UOM and zero strings", async () => {
    const message = { ...mixedReadyWithFreeMedication, ...extra };
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message }));

    await expect(request(mixedWithFreeMedication, new AbortController().signal)).resolves.toEqual(message);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  const zero = { rate: "0.00", amount: "0.00" };
  it.each([
    ["nonzero rate on free medication", 3, { rate: "0.01" }],
    ["nonzero amount on free medication", 3, { amount: "0.01" }],
    ["positive pair on free medication", 3, { rate: "1.00", amount: "3.00" }],
    ["numeric zeros", 3, { rate: 0, amount: 0 }],
    ["noncanonical zero rate", 3, { rate: "0.0" }],
    ["noncanonical zero amount", 3, { amount: "-0.00" }],
    ["free medication now marked billable", 3, secondMedicationEstimate],
    ["changed free medication status", 3, { billing_status_at_snapshot: "Invoiced" }],
    ["changed free medication UOM", 3, { stock_uom: "Box" }],
    ["zero pair on billable medication", 2, zero],
    ["zero pair on lab", 1, zero],
    ["zero pair on consultation", 0, zero],
    ["billable medication now marked free", 2, { ...zero, state: "no_charge" }],
  ] as const)("rejects %s after fetching the response", async (_label, rowIndex, change) => {
    const rows = mixedReadyWithFreeMedication.rows.map((row, index) =>
      index === rowIndex ? { ...row, ...change } : row);
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({
      message: { ...mixedReadyWithFreeMedication, ...extra, rows },
    }));

    await expect(request(mixedWithFreeMedication, new AbortController().signal)).rejects.toThrow();
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });
});

describe("private billing estimate transport", () => {
  it("allows legacy snapshots and complete mixed snapshots for review", () => {
    expect(canReviewPrivateBillingEstimate).toBeTypeOf("function");
    expect(canReviewPrivateBillingEstimate(snapshot)).toBe(true);
    expect(canReviewPrivateBillingEstimate(mixed)).toBe(true);
  });

  it.each([
    ["non-native consultation", [{ ...consultation, state: "snapshot", billing_status_at_snapshot: "Pending" }, medication]],
    ["missing consultation label", [{ ...consultation, service_display: null }, medication]],
    ["unknown lab with free medication", [consultation, { ...lab, state: "unknown" }, freeMedication]],
    ["missing service label", [consultation, { ...lab, service_display: null }, medication]],
    ["missing service quantity", [consultation, { ...lab, quantity: null }, medication]],
    ["non-pending lab", [consultation, { ...lab, billing_status_at_snapshot: "Invoiced" }, medication]],
    ["missing consultation", [lab, medication]],
    ["duplicate consultation", [consultation, consultation, medication]],
    ["non-unit consultation", [{ ...consultation, quantity: 2 }, medication]],
    ["missing medication UOM", [consultation, { ...medication, stock_uom: "" }]],
    ["fractional medication", [consultation, { ...medication, quantity: 1.5 }]],
  ] satisfies [string, PrivateBillingSnapshot["rows"]][])("does not request a mixed estimate for %s", async (_label, rows) => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message: { state: "unavailable" } }));
    const incomplete = { ...mixed, rows };

    await expect(reviewPrivateBillingEstimate(incomplete, new AbortController().signal)).rejects.toThrow("Handoff unavailable");
    expect(fetchMock).not.toHaveBeenCalled();
    expect(canReviewPrivateBillingEstimate?.(incomplete)).toBe(false);
  });

  it("posts only the appointment number and returns both medications and fractional lab in snapshot order", async () => {
    const signal = new AbortController().signal;
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message: mixedReady }));

    await expect(reviewPrivateBillingEstimate(mixed, signal)).resolves.toEqual(mixedReady);
    expect(fetchMock).toHaveBeenCalledExactlyOnceWith(
      "/api/method/clinic_ui.api.cashier_billing_handoff.estimate",
      expect.objectContaining({
        method: "POST", signal,
        headers: expect.objectContaining({ "X-Frappe-CSRF-Token": "csrf" }),
        body: '{"appointment_number":"APPT-1"}',
      }),
    );
  });

  it.each([
    ["reordered duplicate medication", { ...mixedReady, rows: [consultationEstimate, fractionalLabEstimate, secondMedicationEstimate, medicationEstimate] }],
    ["changed UOM", { ...mixedReady, rows: [...mixedReady.rows.slice(0, 3), { ...secondMedicationEstimate, stock_uom: "Box" }] }],
    ["missing UOM", { ...mixedReady, rows: [...mixedReady.rows.slice(0, 3), { ...secondMedicationEstimate, stock_uom: undefined }] }],
    ["private MR field", { ...mixedReady, rows: [...mixedReady.rows.slice(0, 3), { ...secondMedicationEstimate, medication_request: "MR-1" }] }],
    ["private field on message", { ...mixedReady, patient: "PAT-1" }],
    ["preview basis on mixed estimate", { ...mixedReady, basis: "native_mapping" }],
    ["partial service estimate", ready],
    ["wrong appointment", { ...mixedReady, appointment_number: "APPT-2" }],
    ["mismatched unit amount", { ...mixedReady, rows: [{ ...consultationEstimate, amount: "149.00" }, ...mixedReady.rows.slice(1)] }],
  ])("rejects a mixed estimate response with %s", async (_label, message) => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message }));

    await expect(reviewPrivateBillingEstimate(mixed, new AbortController().signal)).rejects.toThrow();
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("rejects private data outside the mixed estimate message", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message: mixedReady, patient: "PAT-1" }));

    await expect(reviewPrivateBillingEstimate(mixed, new AbortController().signal)).rejects.toThrow();
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("returns unavailable for mixed estimates without retry or fallback", async () => {
    const message = { state: "unavailable" };
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message }));

    await expect(reviewPrivateBillingEstimate(mixed, new AbortController().signal)).resolves.toEqual(message);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("posts only the appointment number once and preserves unknown consultation status and money strings", async () => {
    const signal = new AbortController().signal;
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message: ready }));

    expect(reviewPrivateBillingEstimate).toBeTypeOf("function");
    await expect(reviewPrivateBillingEstimate(snapshot, signal)).resolves.toEqual(ready);
    expect(fetchMock).toHaveBeenCalledExactlyOnceWith(
      "/api/method/clinic_ui.api.cashier_billing_handoff.estimate",
      expect.objectContaining({
        method: "POST", signal,
        headers: expect.objectContaining({ "X-Frappe-CSRF-Token": "csrf" }),
        body: '{"appointment_number":"APPT-1"}',
      }),
    );
  });

  it("returns unavailable without retry or fallback", async () => {
    const message = { state: "unavailable" };
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message }));

    await expect(reviewPrivateBillingEstimate(snapshot, new AbortController().signal)).resolves.toEqual(message);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it.each([
    ["unavailable extra field", { state: "unavailable", rows: [] }],
    ["ready extra field", { ...ready, extra: true }],
    ["wrong currency", { ...ready, currency: "USD" }],
    ["wrong appointment", { ...ready, appointment_number: "APPT-2" }],
    ["wrong row count", { ...ready, rows: [consultationEstimate] }],
    ["wrong row order", { ...ready, rows: [labEstimate, consultationEstimate] }],
    ["row extra field", { ...ready, rows: [{ ...consultationEstimate, extra: true }, labEstimate] }],
    ["changed kind", { ...ready, rows: [{ ...consultationEstimate, kind: "lab" }, labEstimate] }],
    ["changed label", { ...ready, rows: [{ ...consultationEstimate, service_display: "Other" }, labEstimate] }],
    ["changed quantity", { ...ready, rows: [{ ...consultationEstimate, quantity: 2 }, labEstimate] }],
    ["changed status", { ...ready, rows: [{ ...consultationEstimate, billing_status_at_snapshot: "Pending" }, labEstimate] }],
    ["changed state", { ...ready, rows: [consultationEstimate, { ...labEstimate, state: "unknown" }] }],
    ["numeric rate", { ...ready, rows: [{ ...consultationEstimate, rate: 150 }, labEstimate] }],
    ["noncanonical amount", { ...ready, rows: [{ ...consultationEstimate, amount: "0150.00" }, labEstimate] }],
    ["unequal canonical rate and amount", { ...ready, rows: [{ ...consultationEstimate, amount: "149.99" }, labEstimate] }],
    ["zero total", { ...ready, grand_total: "0.00" }],
    ["negative total", { ...ready, grand_total: "-150.01" }],
    ["one fraction digit", { ...ready, grand_total: "150.1" }],
    ["trailing line break", { ...ready, grand_total: "150.01\n" }],
  ])("rejects %s without retry or fallback", async (_label, message) => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message }));

    await expect(reviewPrivateBillingEstimate(snapshot, new AbortController().signal)).rejects.toThrow();
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it.each([
    { ...consultation, service_display: null },
    { ...consultation, quantity: null },
    { ...consultation, state: "snapshot" as const },
  ])("rejects incomplete estimate rows even if the snapshot matches", async (incomplete) => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({
      message: { ...ready, rows: [{ ...consultationEstimate, ...incomplete }, labEstimate] },
    }));

    await expect(reviewPrivateBillingEstimate(
      { ...snapshot, rows: [incomplete, lab] }, new AbortController().signal,
    )).rejects.toThrow();
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it.each([401, 403])("preserves HandoffDenied on HTTP %i", async (status) => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response(null, { status }));

    await expect(reviewPrivateBillingEstimate(snapshot, new AbortController().signal)).rejects.toBeInstanceOf(HandoffDenied);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });
});
