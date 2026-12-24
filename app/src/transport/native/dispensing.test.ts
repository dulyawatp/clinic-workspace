import { afterEach, describe, expect, it, vi } from "vitest";
import {
  checkDispensingRelease, confirmDispensingAuthorization, confirmDispensingRelease, confirmPaidHandover,
  readPaidHandoverStatus, reviewDispensingAuthorization, reviewDispensingRelease, reviewPaidHandover,
} from "./dispensing";
import { setClinicRequestContext } from "./frappe";
import { nativeCsrfToken } from "./session";

vi.mock("./session", () => ({ nativeCsrfToken: vi.fn(() => "csrf") }));

const ready = {
  state: "ready",
  appointment_number: "APPT-1",
  request: "MR-1",
  version: "2026-12-20 12:34:56.123456",
  medication: "Sample Medication",
  item_code: "ITEM-1",
  recipients: ["pharmacy-a@example.test", "pharmacy-b@example.test"],
};
const unavailable = { state: "unavailable" };
const evidence = {
  appointment_number: ready.appointment_number, request: ready.request, version: ready.version,
  medication: ready.medication, item_code: ready.item_code, recipients: ready.recipients,
};
const identity = { appointment_number: ready.appointment_number, request: ready.request, version: ready.version };

const authorization = {
  ...ready, quantity: 12, dosage: "1 tablet", dosage_form: "Tablet", period: "5 days",
  comment: "Line 1\nLine 2", review_token: "a".repeat(64),
};

describe("grouped paid handover", () => {
  const selection = { request: "MR-2", review_token: "b".repeat(64) };
  const other = { request: "MR-1", review_token: "a".repeat(64) };
  const evidence = { invoice: "SI-1", selections: [selection, other] };
  const lookup = { invoice: "SI-1", requests: ["MR-2", "MR-1"] };
  const delivered = { ...lookup, state: "delivered", delivery_note: "DN-1" };
  const row = { ...selection, patient_name: "Demo Patient", medication: "Demo Medication", item_code: "ITEM-A",
    quantity: 2, stock_uom: "Unit", warehouse: "Demo Warehouse" };
  const lot = { batch_no: "ล็อต ก-๑", expiry_date: "2028-02-29" };

  it("reviews mixed lot evidence and confirms using only ordered tokens", async () => {
    const signal = new AbortController().signal;
    const message = { state: "ready", invoice: evidence.invoice, rows: [
      { ...row, ...lot }, { ...row, ...other },
      { ...row, request: "MR-3", ...lot, expiry_date: null },
    ] };
    const fetchMock = vi.spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(Response.json({ message }))
      .mockResolvedValueOnce(Response.json({ message: delivered }));
    await expect(reviewPaidHandover(evidence.invoice, signal)).resolves.toEqual(message);
    await expect(confirmPaidHandover(evidence, signal)).resolves.toEqual(delivered);
    expect(fetchMock).toHaveBeenNthCalledWith(1, "/api/method/clinic_ui.api.dispensing.review_handover",
      expect.objectContaining({ method: "POST", signal, body: JSON.stringify({ invoice: evidence.invoice }) }));
    expect(fetchMock).toHaveBeenNthCalledWith(2, "/api/method/clinic_ui.api.dispensing.confirm_handover",
      expect.objectContaining({ method: "POST", signal, body: JSON.stringify(evidence) }));
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it.each([
    { batch_no: lot.batch_no }, { expiry_date: null }, { ...lot, batch_no: null },
    { ...lot, batch_no: `${lot.batch_no} ` }, { ...lot, expiry_date: "2027-02-29" },
    { ...lot, expiry_date: "2028-02-29T00:00:00" }, { ...lot, expiry_date: "0000-01-01" },
    { ...lot, pick: "PRIVATE" },
  ])("rejects malformed or overbroad handover lot (%j)", async (fields) => {
    const message = { state: "ready", invoice: evidence.invoice, rows: [{ ...row, ...fields }] };
    vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message }));
    await expect(reviewPaidHandover(evidence.invoice, new AbortController().signal)).resolves.toEqual(unavailable);
  });

  it("rejects lot fields in single or grouped confirmation evidence", async () => {
    const signal = new AbortController().signal;
    const invoice = evidence.invoice;
    const trackedSelection = { ...selection, ...lot };
    const fetchMock = vi.spyOn(globalThis, "fetch");
    await expect(confirmPaidHandover({ invoice, ...trackedSelection }, signal)).resolves.toEqual({ state: "rejected" });
    await expect(confirmPaidHandover({ invoice, selections: [trackedSelection, other] }, signal))
      .resolves.toEqual({ state: "rejected" });
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("posts the ordered selections and reads back using only the ordered request identifiers", async () => {
    const signal = new AbortController().signal;
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async () => Response.json({ message: delivered }));
    await expect(confirmPaidHandover(evidence, signal)).resolves.toEqual(delivered);
    await expect(readPaidHandoverStatus(lookup, signal)).resolves.toEqual(delivered);
    expect(fetchMock).toHaveBeenNthCalledWith(1, "/api/method/clinic_ui.api.dispensing.confirm_handover",
      expect.objectContaining({ method: "POST", signal, body: JSON.stringify(evidence) }));
    expect(fetchMock).toHaveBeenNthCalledWith(2, "/api/method/clinic_ui.api.dispensing.handover_status",
      expect.objectContaining({ method: "POST", signal, body: JSON.stringify(lookup) }));
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it.each([
    { requests: ["MR-1", "MR-2"] },
    { requests: ["MR-2"] },
    { requests: ["MR-2", "MR-2"] },
    { invoice: "SI-2" },
    { requests: undefined, request: "MR-2" },
    { request: "MR-2" },
  ])("does not accept mismatched grouped delivery evidence (%j)", async (changes) => {
    const signal = new AbortController().signal;
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async () =>
      Response.json({ message: { ...delivered, ...changes } }));
    await expect(confirmPaidHandover(evidence, signal)).resolves.toEqual(unavailable);
    await expect(readPaidHandoverStatus(lookup, signal)).resolves.toEqual(unavailable);
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it("does not post duplicate grouped request identifiers", async () => {
    const signal = new AbortController().signal;
    const fetchMock = vi.spyOn(globalThis, "fetch");
    await expect(confirmPaidHandover({ ...evidence, selections: [selection, selection] }, signal))
      .resolves.toEqual({ state: "rejected" });
    await expect(readPaidHandoverStatus({ ...lookup, requests: ["MR-2", "MR-2"] }, signal))
      .resolves.toEqual(unavailable);
    expect(fetchMock).not.toHaveBeenCalled();
  });
});

it("reviews authorization with only appointment and request and confirms only the exact seven fields", async () => {
  setClinicRequestContext({ workspace: "DOC", sessionEpoch: "epoch" });
  const signal = new AbortController().signal;
  const submitted = { ...identity, state: "submitted" };
  const fetchMock = vi.spyOn(globalThis, "fetch")
    .mockResolvedValueOnce(Response.json({ message: authorization }))
    .mockResolvedValueOnce(Response.json({ message: submitted }));
  await expect(reviewDispensingAuthorization("APPT-1", "MR-1", signal)).resolves.toEqual(authorization);
  await expect(confirmDispensingAuthorization(authorization, signal)).resolves.toEqual(submitted);
  expect(fetchMock).toHaveBeenCalledTimes(2);
  for (const [index, method, body] of [
    [1, "review_authorization", { appointment_number: "APPT-1", request: "MR-1" }],
    [2, "confirm_authorization", { ...evidence, review_token: authorization.review_token }],
  ] as const) {
    expect(fetchMock).toHaveBeenNthCalledWith(index, `/api/method/clinic_ui.api.dispensing.${method}`,
      expect.objectContaining({
        method: "POST", signal, cache: "no-store", credentials: "same-origin",
        body: JSON.stringify(body),
        headers: expect.objectContaining({
          "X-Frappe-CSRF-Token": "csrf", "X-Clinic-Workspace": "DOC", "X-Clinic-Session-Epoch": "epoch",
        }),
      }));
  }
});

it.each([
  { quantity: 0 },
  { quantity: 1.5 },
  { dosage: " dosage " },
  { comment: { html: "wrong type" } },
  { recipients: [ready.recipients[1], ready.recipients[0]] },
  { recipients: [ready.recipients[0], ready.recipients[0]] },
  { review_token: "A".repeat(64) },
  { raw_marker: "hidden" },
])("fails closed on malformed authorization details (%j)", async (changes) => {
  const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(
    Response.json({ message: { ...authorization, ...changes } }),
  );
  await expect(reviewDispensingAuthorization("APPT-1", "MR-1", new AbortController().signal)).resolves.toEqual(unavailable);
  expect(fetchMock).toHaveBeenCalledTimes(1);
});

it("allows a newer version only from a fresh authenticated status read, not from a write acknowledgement", async () => {
  const signal = new AbortController().signal;
  const newer = { ...identity, version: "new-version" };
  const recorded = { ...newer, state: "recorded" };
  const fetchMock = vi.spyOn(globalThis, "fetch")
    .mockResolvedValueOnce(Response.json({ message: { ...newer, state: "submitted" } }))
    .mockResolvedValueOnce(Response.json({ message: recorded }));
  await expect(confirmDispensingAuthorization(authorization, signal)).resolves.toEqual(unavailable);
  expect(fetchMock).toHaveBeenCalledTimes(1);
  await expect(reviewDispensingAuthorization("APPT-1", "MR-1", signal)).resolves.toEqual(recorded);
  expect(fetchMock).toHaveBeenCalledTimes(2);
});

describe("dispensing confirmation and readback", () => {
  it.each([
    ["confirm_release", confirmDispensingRelease, "submitted"],
    ["release_status", checkDispensingRelease, "access_present"],
    ["release_status", checkDispensingRelease, "manual_review"],
  ] as const)("posts exact ordered evidence once to %s (%s)", async (method, send, state) => {
    setClinicRequestContext({ workspace: "DOC", sessionEpoch: "epoch" });
    const signal = new AbortController().signal;
    const message = { ...identity, state };
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message }));
    await expect(send(evidence, signal)).resolves.toEqual(message);
    expect(fetchMock).toHaveBeenCalledExactlyOnceWith(`/api/method/clinic_ui.api.dispensing.${method}`,
      expect.objectContaining({
        method: "POST", signal, cache: "no-store", credentials: "same-origin",
        body: JSON.stringify(evidence),
        headers: expect.objectContaining({
          "X-Frappe-CSRF-Token": "csrf", "X-Clinic-Workspace": "DOC", "X-Clinic-Session-Epoch": "epoch",
        }),
      }));
  });

  it.each([
    { state: "access_present" },
    { appointment_number: "OTHER" },
    { request: "OTHER" },
    { version: "other" },
    { patient: "DEMO" },
  ])("rejects a malformed or mismatched acknowledgement: %j", async (overrides) => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(
      Response.json({ message: { ...identity, state: "submitted", ...overrides } }),
    );
    await expect(confirmDispensingRelease(evidence, new AbortController().signal)).resolves.toEqual(unavailable);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("does not retry a lost confirmation or accept a check from a stale session", async () => {
    setClinicRequestContext({ workspace: "DOC", sessionEpoch: "first" });
    const signal = new AbortController().signal;
    const fetchMock = vi.spyOn(globalThis, "fetch").mockRejectedValueOnce(new TypeError("Failed to fetch"))
      .mockImplementationOnce(async () => {
        setClinicRequestContext({ workspace: "DOC", sessionEpoch: "second" });
        return Response.json({ message: { ...identity, state: "access_present" } });
      });
    await expect(confirmDispensingRelease(evidence, signal)).resolves.toEqual(unavailable);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    await expect(checkDispensingRelease(evidence, signal)).resolves.toEqual(unavailable);
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it("does not interpret a confirmation acknowledgement or generic denial as a readback", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(Response.json({ message: { ...identity, state: "submitted" } }))
      .mockResolvedValueOnce(new Response(null, { status: 403 }));
    const signal = new AbortController().signal;
    await expect(checkDispensingRelease(evidence, signal)).resolves.toEqual(unavailable);
    await expect(confirmDispensingRelease(evidence, signal)).resolves.toEqual(unavailable);
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });
});

afterEach(() => {
  setClinicRequestContext(undefined);
  vi.restoreAllMocks();
});

describe("dispensing release review transport", () => {
  it("posts only the exact appointment and request to the scoped review endpoint once", async () => {
    setClinicRequestContext({ workspace: "DOC", sessionEpoch: "epoch" });
    const signal = new AbortController().signal;
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(
      Response.json({ message: ready, metadata: true }),
    );

    await expect(reviewDispensingRelease("APPT-1", "MR-1", signal)).resolves.toEqual(ready);
    expect(fetchMock).toHaveBeenCalledExactlyOnceWith(
      "/api/method/clinic_ui.api.dispensing.review_release",
      expect.objectContaining({
        method: "POST",
        signal,
        mode: "same-origin",
        redirect: "error",
        headers: expect.objectContaining({
          "content-type": "application/json",
          "X-Frappe-CSRF-Token": "csrf",
          "X-Clinic-Workspace": "DOC",
          "X-Clinic-Session-Epoch": "epoch",
        }),
        body: '{"appointment_number":"APPT-1","request":"MR-1"}',
      }),
    );
  });

  it.each([
    ["server unavailable", { message: unavailable }],
    ["missing envelope", ready],
    ["extra message field", { message: { ...ready, patient: "PAT-1" } }],
    ["wrong appointment", { message: { ...ready, appointment_number: "APPT-2" } }],
    ["wrong request", { message: { ...ready, request: "MR-2" } }],
    ["missing version", { message: { ...ready, version: undefined } }],
    ["blank version", { message: { ...ready, version: " " } }],
    ["nonstring medication", { message: { ...ready, medication: 1 } }],
    ["empty item code", { message: { ...ready, item_code: "" } }],
    ["empty roster", { message: { ...ready, recipients: [] } }],
    ["duplicate recipient", { message: { ...ready, recipients: [ready.recipients[0], ready.recipients[0]] } }],
    ["blank recipient", { message: { ...ready, recipients: [" "] } }],
    ["padded recipient", { message: { ...ready, recipients: [` ${ready.recipients[0]}`] } }],
    ["recipient with formatting control", { message: { ...ready, recipients: ["pharmacy\u200d@example.test"] } }],
    ["recipient with C1 control", { message: { ...ready, recipients: ["pharmacy\u0085@example.test"] } }],
    ["unnamed recipient", { message: { ...ready, recipients: [{ user: ready.recipients[0] }] } }],
  ])("maps %s to unavailable without retry or fallback", async (_label, payload) => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json(payload));

    await expect(reviewDispensingRelease("APPT-1", "MR-1", new AbortController().signal)).resolves.toEqual(unavailable);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it.each([
    ["ASCII limit", "a".repeat(140)],
    ["astral limit", "𐐀".repeat(140)],
    ["internal formatting and C1 controls", "A\u200d\u0085B"],
    ["edge BOM", "\ufeffA\ufeff"],
  ])("accepts Python-compatible identifiers at %s", async (_label, value) => {
    const message = { ...ready, appointment_number: value, request: value, medication: value, item_code: value };
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message }));

    await expect(reviewDispensingRelease(value, value, new AbortController().signal)).resolves.toEqual(message);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it.each([
    ["141 ASCII code points", "a".repeat(141)],
    ["141 astral code points", "𐐀".repeat(141)],
    ["edge NEL", "\u0085A"],
    ["edge space", "A "],
    ["C0", "A\u001fB"],
    ["DEL", "A\u007fB"],
  ])("does not send either identifier containing %s", async (_label, value) => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message: ready }));
    const signal = new AbortController().signal;

    await expect(reviewDispensingRelease(value, "MR-1", signal)).resolves.toEqual(unavailable);
    await expect(reviewDispensingRelease("APPT-1", value, signal)).resolves.toEqual(unavailable);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it.each([
    ["medication", "a".repeat(141)],
    ["item_code", "𐐀".repeat(141)],
    ["medication", "A\u007fB"],
    ["item_code", "A\u0085"],
  ])("rejects an invalid wire identifier in %s", async (field, value) => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(
      Response.json({ message: { ...ready, [field]: value } }),
    );

    await expect(reviewDispensingRelease("APPT-1", "MR-1", new AbortController().signal)).resolves.toEqual(unavailable);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it.each([
    ["forbidden", () => Response.json({ message: ready }, { status: 403 })],
    ["server error", () => new Response(null, { status: 500 })],
    ["invalid JSON", () => new Response("{")],
  ])("maps %s to unavailable without retry", async (_label, response) => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(response());

    await expect(reviewDispensingRelease("APPT-1", "MR-1", new AbortController().signal)).resolves.toEqual(unavailable);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("maps a network failure to unavailable without retry", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockRejectedValue(new Error("Network down"));

    await expect(reviewDispensingRelease("APPT-1", "MR-1", new AbortController().signal)).resolves.toEqual(unavailable);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("does not send a review without native CSRF", async () => {
    vi.mocked(nativeCsrfToken).mockReturnValueOnce(null);
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message: ready }));

    await expect(reviewDispensingRelease("APPT-1", "MR-1", new AbortController().signal)).resolves.toEqual(unavailable);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it.each([["", "MR-1"], ["APPT-1", " "]])("does not send an unscoped review (%j, %j)", async (appointment, request) => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message: ready }));

    await expect(reviewDispensingRelease(appointment, request, new AbortController().signal)).resolves.toEqual(unavailable);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("does not send a review when already aborted", async () => {
    const controller = new AbortController();
    controller.abort();
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message: ready }));

    await expect(reviewDispensingRelease("APPT-1", "MR-1", controller.signal)).resolves.toEqual(unavailable);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("discards a ready response if cancelled while reading the body", async () => {
    const controller = new AbortController();
    const response = new Response();
    vi.spyOn(response, "json").mockImplementation(async () => {
      controller.abort();
      return { message: ready };
    });
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(response);

    await expect(reviewDispensingRelease("APPT-1", "MR-1", controller.signal)).resolves.toEqual(unavailable);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it.each([
    { workspace: "DOC", sessionEpoch: "next" },
    { workspace: "PHA", sessionEpoch: "epoch" },
  ] as const)("discards a ready response when context changes to %j during body consumption", async (next) => {
    setClinicRequestContext({ workspace: "DOC", sessionEpoch: "epoch" });
    const response = new Response();
    const readBody = vi.spyOn(response, "json").mockImplementation(async () => {
      setClinicRequestContext(next);
      return { message: ready };
    });
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(response);

    await expect(reviewDispensingRelease("APPT-1", "MR-1", new AbortController().signal)).resolves.toEqual(unavailable);
    expect(readBody).toHaveBeenCalledTimes(1);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });
});
