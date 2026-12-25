import { afterEach, expect, it, vi } from "vitest";
import * as orders from "./authorizedOrders";
import { readAuthorizedOrders, reviewAuthorizedOrder, reviewPreparation } from "./authorizedOrders";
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
const balance = { warehouse: "Demo Warehouse", actual_qty: 3.5 };
const preparation = {
  request: "MR-A", version: "2026-12-20 06:00:00", company: "Clinic A", item_code: "ITEM-A",
  quantity: 12, stock_uom: "DEMO-STOCK-UOM", state: "unpicked", balances: [balance],
};
const signal = () => new AbortController().signal;
const token = "a".repeat(64);
const { balances: _balances, ...pickIdentity } = preparation;
const proposal = {
  ...pickIdentity, state: "unpicked" as const, warehouse: "Demo Warehouse", pick: null, pick_version: null, review_token: token,
};
const draft = { ...proposal, state: "draft" as const, pick: "PICK-1", pick_version: "draft-version" };
const submitted = { ...draft, state: "submitted" as const, pick_version: "submitted-version", review_token: null };
const selectedLot = { batch_no: "ล็อต ก-๑", expiry_date: "2028-02-29" };
const invalidLots = [
  { batch_no: selectedLot.batch_no }, { expiry_date: null },
  { ...selectedLot, batch_no: null }, { ...selectedLot, batch_no: `${selectedLot.batch_no} ` },
  { ...selectedLot, expiry_date: "2027-02-29" }, { ...selectedLot, expiry_date: "0000-01-01" },
];

const peer = { ...proposal, request: "MR-B", review_token: "b".repeat(64) };
const { state: _draftState, ...pickFields } = draft;
const recovery = { ...pickFields, batch_no: "LOT-1", action: "delete" as const };

it.each(["delete", "cancel"] as const)("reviews and confirms only the selected pick: %s", async (action) => {
  const message = { ...recovery, action };
  const { request, version, pick, pick_version, review_token } = message;
  const fetch = vi.spyOn(globalThis, "fetch")
    .mockResolvedValueOnce(Response.json({ message }))
    .mockResolvedValueOnce(Response.json({ message: { request, version, action, status: "acknowledged" } }));
  expect(await orders.reviewPickRecovery(detail, signal())).toEqual({ state: "ready", proposal: message });
  expect(await orders.confirmPickRecovery(message, signal())).toEqual({ state: "acknowledged" });
  expect(fetch).toHaveBeenNthCalledWith(1, "/api/method/clinic_ui.api.dispensing.review_pick_recovery",
    expect.objectContaining({ method: "POST", body: JSON.stringify({ request, version }) }));
  expect(fetch).toHaveBeenNthCalledWith(2, "/api/method/clinic_ui.api.dispensing.confirm_pick_recovery",
    expect.objectContaining({ method: "POST", body: JSON.stringify({ request, version, pick, pick_version, action, review_token }) }));
});

it("refuses stale or overbroad recovery proposals and never retries uncertain deletion", async () => {
  const fetch = vi.spyOn(globalThis, "fetch")
    .mockResolvedValueOnce(Response.json({ message: { ...recovery, quantity: 1 } }))
    .mockResolvedValueOnce(Response.json({ message: { ...recovery, ...patient } }))
    .mockRejectedValueOnce(new TypeError("Failed to fetch"));
  expect(await orders.reviewPickRecovery(detail, signal())).toEqual({ state: "stale" });
  expect(await orders.reviewPickRecovery(detail, signal())).toEqual({ state: "unavailable" });
  expect(await orders.confirmPickRecovery(recovery, signal())).toEqual({ state: "lost" });
  expect(fetch).toHaveBeenCalledTimes(3);
});

it("accepts opaque visit-group evidence on an exact order review", async () => {
  const reviewed = { ...detail, visit_group: "c".repeat(64) };
  vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message: reviewed }));
  await expect(reviewAuthorizedOrder(row, signal())).resolves.toEqual({ state: "ready", order: reviewed });
});

it.each(["F".repeat(64), "f".repeat(63), `${"f".repeat(64)}\n`, null])("rejects malformed visit-group evidence (%j)", async (visit_group) => {
  vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message: { ...detail, visit_group } }));
  await expect(reviewAuthorizedOrder(row, signal())).resolves.toEqual({ state: "unavailable" });
});

it("sends exactly one confirm POST with the chosen requests in order", async () => {
  const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({
    message: { status: "acknowledged", requests: ["MR-B", "MR-A"], action: "create" },
  }));
  await expect(orders.confirmPickBatch([peer, proposal], "create", signal())).resolves.toEqual({ state: "acknowledged" });
  expect(fetch).toHaveBeenCalledExactlyOnceWith("/api/method/clinic_ui.api.dispensing.confirm_pick", expect.objectContaining({
    method: "POST",
    body: JSON.stringify({ selections: [
      { request: peer.request, version: peer.version, warehouse: peer.warehouse, action: "create", review_token: peer.review_token },
      { request: proposal.request, version: proposal.version, warehouse: proposal.warehouse, action: "create", review_token: token },
    ] }),
  }));
});

it("preserves grouped order and sends lot evidence only for tracked selections", async () => {
  const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({
    message: { status: "acknowledged", requests: [peer.request, proposal.request], action: "create" },
  }));
  await expect(orders.confirmPickBatch([peer, { ...proposal, ...selectedLot }], "create", signal()))
    .resolves.toEqual({ state: "acknowledged" });
  expect(fetch).toHaveBeenCalledExactlyOnceWith("/api/method/clinic_ui.api.dispensing.confirm_pick", expect.objectContaining({
    method: "POST",
    body: JSON.stringify({ selections: [
      { request: peer.request, version: peer.version, warehouse: peer.warehouse, action: "create", review_token: peer.review_token },
      { request: proposal.request, version: proposal.version, warehouse: proposal.warehouse, action: "create",
        review_token: token, batch_no: selectedLot.batch_no },
    ] }),
  }));
});

it.each([
  [proposal], [proposal, proposal], [proposal, { ...draft, request: "MR-B" }],
  Array.from({ length: 21 }, (_, i) => ({ ...proposal, request: `MR-${i}` })),
].map((selections) => ({ selections })))("rejects invalid grouped selections before sending", async ({ selections }) => {
  const fetch = vi.spyOn(globalThis, "fetch");
  await expect(orders.confirmPickBatch(selections, "create", signal())).resolves.toEqual({ state: "unavailable" });
  expect(fetch).not.toHaveBeenCalled();
});

it.each([
  { requests: ["MR-B", "MR-A"], action: "create" },
  { requests: ["MR-A", "MR-B"], action: "submit" },
  { requests: ["MR-A", "MR-X"], action: "create" },
])("does not accept or replay a mismatched grouped acknowledgement (%j)", async (ack) => {
  const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({
    message: { status: "acknowledged", ...ack },
  }));
  await expect(orders.confirmPickBatch([proposal, peer], "create", signal())).resolves.toEqual({ state: "stale" });
  expect(fetch).toHaveBeenCalledTimes(1);
});

afterEach(() => {
  setClinicRequestContext(undefined);
  vi.mocked(nativeCsrfToken).mockReturnValue("csrf");
  vi.restoreAllMocks();
});

it.each([[proposal.warehouse, proposal], [null, draft], [null, submitted]] as const)(
  "reviews one exact Pick List proposal with warehouse %s", async (warehouse, message) => {
    setClinicRequestContext({ workspace: "PHA", sessionEpoch: "current" });
    const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message }));
    expect(typeof orders.reviewPick).toBe("function");
    await expect(orders.reviewPick(detail, warehouse, signal())).resolves.toEqual({ state: "ready", proposal: message });
    expect(fetch).toHaveBeenCalledExactlyOnceWith("/api/method/clinic_ui.api.dispensing.review_pick",
      expect.objectContaining({
        method: "POST", body: JSON.stringify({ request: row.request, version: row.version, warehouse }),
        cache: "no-store", credentials: "same-origin", headers: expect.objectContaining({
          "X-Clinic-Workspace": "PHA", "X-Clinic-Session-Epoch": "current", "X-Frappe-CSRF-Token": "csrf",
        }),
      }));
  },
);

it.each([[proposal.warehouse, proposal, selectedLot.expiry_date], [null, draft, null], [null, submitted, null]] as const)(
  "reviews exact selected lot for warehouse %s", async (warehouse, reviewed, expiry_date) => {
    const message = { ...reviewed, ...selectedLot, expiry_date };
    const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message }));
    await expect(orders.reviewPick(detail, warehouse, signal(), selectedLot.batch_no))
      .resolves.toEqual({ state: "ready", proposal: message });
    expect(fetch).toHaveBeenCalledExactlyOnceWith("/api/method/clinic_ui.api.dispensing.review_pick",
      expect.objectContaining({
        method: "POST", body: JSON.stringify({ request: row.request, version: row.version, warehouse, batch_no: selectedLot.batch_no }),
      }));
  },
);

it.each([
  [proposal, selectedLot.batch_no],
  [{ ...proposal, ...selectedLot }, undefined],
  [{ ...proposal, ...selectedLot }, "OTHER"],
  [{ ...draft, ...selectedLot }, undefined],
  [draft, selectedLot.batch_no],
] as const)("rejects unrequested, missing or different lot (%j)", async (message, batchNo) => {
  vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message }));
  await expect(orders.reviewPick(detail, message.state === "unpicked" ? message.warehouse : null, signal(), batchNo))
    .resolves.toEqual({ state: "stale" });
});

it.each(["", `${selectedLot.batch_no} `, "A\u0000B"])("does not send inexact lot identity (%j)", async (batchNo) => {
  const fetch = vi.spyOn(globalThis, "fetch");
  await expect(orders.reviewPick(detail, proposal.warehouse, signal(), batchNo)).resolves.toEqual({ state: "unavailable" });
  expect(fetch).not.toHaveBeenCalled();
});

it.each(invalidLots)("rejects malformed Pick List lot (%j)", async (lot) => {
  vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message: { ...proposal, ...lot } }));
  await expect(orders.reviewPick(detail, proposal.warehouse, signal(), selectedLot.batch_no))
    .resolves.toEqual({ state: "unavailable" });
});

it.each([
  [{ patient: "PRIVATE" }, "unavailable"], [{ state: "manual_review" }, "unavailable"],
  [{ pick: "PICK-1" }, "unavailable"], [{ pick_version: "old" }, "unavailable"],
  [{ review_token: null }, "unavailable"], [{ review_token: "A".repeat(64) }, "unavailable"],
  [{ review_token: `${token}\n` }, "unavailable"], [{ quantity: 0.5 }, "unavailable"],
  [{ request: "MR-B" }, "stale"], [{ version: "changed" }, "stale"],
  [{ company: "Other" }, "stale"], [{ item_code: "Other" }, "stale"], [{ stock_uom: "Other" }, "stale"],
  [{ quantity: 13 }, "stale"], [{ warehouse: "Different Warehouse" }, "stale"],
] as const)("rejects malformed or mismatched Pick List proposal (%j)", async (changes, state) => {
  vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message: { ...proposal, ...changes } }));
  expect(typeof orders.reviewPick).toBe("function");
  await expect(orders.reviewPick(detail, proposal.warehouse, signal())).resolves.toEqual({ state });
});

it.each([
  { ...draft, pick: "" }, { ...draft, pick_version: null }, { ...submitted, review_token: token },
])("rejects invalid existing Pick List evidence (%j)", async (message) => {
  vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message }));
  expect(typeof orders.reviewPick).toBe("function");
  await expect(orders.reviewPick(detail, null, signal())).resolves.toEqual({ state: "unavailable" });
});

it.each([[proposal, "create"], [draft, "submit"]] as const)(
  "sends only exact confirmation fields for %j (%s)", async (reviewed, action) => {
    const { request, version, warehouse, review_token } = reviewed;
    const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({
      message: { request, version, action, status: "acknowledged" },
    }));
    expect(typeof orders.confirmPick).toBe("function");
    await expect(orders.confirmPick(reviewed, action, signal())).resolves.toEqual({ state: "acknowledged" });
    expect(fetch).toHaveBeenCalledExactlyOnceWith("/api/method/clinic_ui.api.dispensing.confirm_pick",
      expect.objectContaining({ method: "POST", body: JSON.stringify({ request, version, warehouse, action, review_token }) }));
  },
);

it.each([[proposal, "create"], [draft, "submit"]] as const)(
  "confirms %s tracked pick using batch number, not expiry or private fields", async (reviewed, action) => {
    const { request, version, warehouse, review_token } = reviewed;
    const { batch_no } = selectedLot;
    const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({
      message: { request, version, action, status: "acknowledged" },
    }));
    await expect(orders.confirmPick({ ...reviewed, ...selectedLot }, action, signal())).resolves.toEqual({ state: "acknowledged" });
    expect(fetch).toHaveBeenCalledExactlyOnceWith("/api/method/clinic_ui.api.dispensing.confirm_pick",
      expect.objectContaining({ method: "POST", body: JSON.stringify({ request, version, warehouse, action, review_token, batch_no }) }));
  },
);

it("does not confirm a partial lot pair individually or in a group", async () => {
  const fetch = vi.spyOn(globalThis, "fetch");
  const partial = { ...proposal, batch_no: selectedLot.batch_no };
  await expect(orders.confirmPick(partial, "create", signal())).resolves.toEqual({ state: "unavailable" });
  await expect(orders.confirmPickBatch([peer, partial], "create", signal())).resolves.toEqual({ state: "unavailable" });
  expect(fetch).not.toHaveBeenCalled();
});

it("does not retry a lost confirmation or trust malformed, stale, or replaced-session acknowledgements", async () => {
  const ack = { request: row.request, version: row.version, action: "create", status: "acknowledged" };
  setClinicRequestContext({ workspace: "PHA", sessionEpoch: "first" });
  const fetch = vi.spyOn(globalThis, "fetch")
    .mockRejectedValueOnce(new TypeError("Failed to fetch"))
    .mockResolvedValueOnce(Response.json({ message: { ...ack, pick: "PICK-1" } }))
    .mockResolvedValueOnce(Response.json({ message: { ...ack, version: "changed" } }))
    .mockImplementationOnce(async () => {
      setClinicRequestContext({ workspace: "PHA", sessionEpoch: "second" });
      return Response.json({ message: ack });
    });
  expect(typeof orders.confirmPick).toBe("function");
  await expect(orders.confirmPick(proposal, "create", signal())).resolves.toEqual({ state: "lost" });
  expect(fetch).toHaveBeenCalledTimes(1);
  await expect(orders.confirmPick(proposal, "create", signal())).resolves.toEqual({ state: "unavailable" });
  await expect(orders.confirmPick(proposal, "create", signal())).resolves.toEqual({ state: "stale" });
  await expect(orders.confirmPick(proposal, "create", signal())).resolves.toEqual({ state: "unavailable" });
  expect(fetch).toHaveBeenCalledTimes(4);
});

it("does not send confirmations for submitted proposals or the wrong action", async () => {
  const fetch = vi.spyOn(globalThis, "fetch");
  expect(typeof orders.confirmPick).toBe("function");
  await expect(orders.confirmPick(submitted, "submit", signal())).resolves.toEqual({ state: "unavailable" });
  await expect(orders.confirmPick(draft, "create", signal())).resolves.toEqual({ state: "unavailable" });
  expect(fetch).not.toHaveBeenCalled();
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

it("reviews preparation with one scoped POST containing only request and version", async () => {
  setClinicRequestContext({ workspace: "PHA", sessionEpoch: "current" });
  const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message: preparation }));
  await expect(reviewPreparation(detail, signal())).resolves.toEqual({ state: "ready", preparation });
  expect(fetch).toHaveBeenCalledTimes(1);
  expect(fetch).toHaveBeenNthCalledWith(1, "/api/method/clinic_ui.api.dispensing.review_preparation",
    expect.objectContaining({
      method: "POST", body: '{"request":"MR-A","version":"2026-12-20 06:00:00"}',
      cache: "no-store", credentials: "same-origin", headers: expect.objectContaining({
        "X-Clinic-Workspace": "PHA", "X-Clinic-Session-Epoch": "current", "X-Frappe-CSRF-Token": "csrf",
      }),
    }));
});

it.each([["draft", selectedLot.expiry_date], ["submitted", null]] as const)(
  "preserves stored lot and expiry for %s preparation", async (state, expiry_date) => {
    const message = { ...preparation, state, balances: [], ...selectedLot, expiry_date };
    vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message }));
    await expect(reviewPreparation(detail, signal())).resolves.toEqual({ state: "ready", preparation: message });
  },
);

it.each(invalidLots)("rejects malformed stored preparation lot (%j)", async (lot) => {
  const message = { ...preparation, state: "draft", balances: [], ...lot };
  vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message }));
  await expect(reviewPreparation(detail, signal())).resolves.toEqual({ state: "unavailable" });
});

it.each(["unpicked", "manual_review"])("rejects stored lot on %s preparation", async (state) => {
  const message = { ...preparation, state, balances: [], ...selectedLot };
  vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message }));
  await expect(reviewPreparation(detail, signal())).resolves.toEqual({ state: "unavailable" });
});

const lotPreview = {
  batch_no: "LOT-A", expiry_date: "2028-02-29", available_qty: 4.25, outstanding_qty: 5, pickable_qty: 0,
};

it("preserves unavailable, empty and populated lot evidence without a lot count limit", async () => {
  const tracked = {
    ...preparation,
    balances: [
      { ...balance, lots: null },
      { ...balance, warehouse: "WH-B", lots: [] },
      { ...balance, warehouse: "WH-C", lots: Array.from({ length: 25 }, (_, i) => ({
        ...lotPreview, batch_no: `LOT-${i}`,
      })) },
      { ...balance, warehouse: "WH-D", lots: [
        { ...lotPreview, batch_no: "LOT-0", expiry_date: null, available_qty: 0 },
      ] },
    ],
  };
  vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message: tracked }));
  await expect(reviewPreparation(detail, signal())).resolves.toEqual({ state: "ready", preparation: tracked });
});

it.each([
  ["non-array lots", {}],
  ["null entry", [null]],
  ["duplicate lots", [lotPreview, lotPreview]],
  ["private field", [{ ...lotPreview, patient: "PRIVATE" }]],
  ["inexact batch", [{ ...lotPreview, batch_no: "LOT-A " }]],
  ["missing expiry", [{ ...lotPreview, expiry_date: undefined }]],
  ["impossible date", [{ ...lotPreview, expiry_date: "2027-02-29" }]],
  ["compact date", [{ ...lotPreview, expiry_date: "20280229" }]],
  ["datetime", [{ ...lotPreview, expiry_date: "2028-02-29T00:00:00" }]],
  ["year zero", [{ ...lotPreview, expiry_date: "0000-01-01" }]],
  ["boolean quantity", [{ ...lotPreview, available_qty: false }]],
  ["negative quantity", [{ ...lotPreview, outstanding_qty: -1 }]],
  ["string quantity", [{ ...lotPreview, pickable_qty: "0" }]],
  ["pickable above available", [{ ...lotPreview, available_qty: 0.5, pickable_qty: 1 }]],
  ["pickable above actual", [{ ...lotPreview, pickable_qty: 4 }]],
])("rejects malformed lot evidence: %s", async (_label, lots) => {
  const message = { ...preparation, balances: [{ ...balance, lots }] };
  vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message }));
  await expect(reviewPreparation(detail, signal())).resolves.toEqual({ state: "unavailable" });
});

it("rejects lot quantities that overflow a finite number", async () => {
  const message = { ...preparation, balances: [{ ...balance, lots: [lotPreview] }] };
  const body = JSON.stringify({ message }).replace('"available_qty":4.25', '"available_qty":1e309');
  vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response(body));
  await expect(reviewPreparation(detail, signal())).resolves.toEqual({ state: "unavailable" });
});

it.each([
  [2, 4, 1, false],
  [2, 2, Number.MIN_VALUE, false],
  [2, 4, Number.MIN_VALUE, false],
  [4, 3, 2, false],
  [0.3, 0.2, 0.10000000000000002, false],
  [1, Number.MIN_VALUE, 1, false],
  [2, 4, 0, true],
  [2, 2, 0, true],
  [4, 3, 1, true],
  [0.3, 0.2, 0.1, true],
  [3e-10, 2e-10, 1e-10, true],
])("caps lot pickable at decimal remainder (%s, %s, %s, %s)", async (available, outstanding, pickable, allowed) => {
  const lot = { ...lotPreview, available_qty: available, outstanding_qty: outstanding, pickable_qty: pickable };
  const message = { ...preparation, balances: [{ ...balance, actual_qty: 5, lots: [lot] }] };
  vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message }));
  await expect(reviewPreparation(detail, signal())).resolves.toEqual(
    allowed ? { state: "ready", preparation: message } : { state: "unavailable" },
  );
});

it("keeps all authorized warehouse balances beyond the order page size", async () => {
  const balances = Array.from({ length: 25 }, (_, i) => ({ ...balance, warehouse: `WH-${i}` }));
  const message = { ...preparation, balances };
  vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message }));
  await expect(reviewPreparation(detail, signal())).resolves.toEqual({ state: "ready", preparation: message });
});

it("rejects mixed tracked and untracked warehouse balances", async () => {
  const message = { ...preparation, balances: [balance, { ...balance, warehouse: "WH-B", lots: null }] };
  vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message }));
  await expect(reviewPreparation(detail, signal())).resolves.toEqual({ state: "unavailable" });
});

it.each([
  ["patient field", { patient: "PRIVATE" }],
  ["unknown state", { state: "picked" }],
  ["string quantity", { quantity: "12" }],
  ["missing balances", { balances: undefined }],
  ["extra balance field", { balances: [{ ...balance, reserved_qty: 2 }] }],
  ["duplicate warehouse", { balances: [balance, { ...balance, actual_qty: 4 }] }],
  ["blank warehouse", { balances: [{ ...balance, warehouse: " " }] }],
  ["string balance", { balances: [{ ...balance, actual_qty: "3.5" }] }],
  ["zero balance", { balances: [{ ...balance, actual_qty: 0 }] }],
  ["negative balance", { balances: [{ ...balance, actual_qty: -1 }] }],
  ["draft stock", { state: "draft" }],
  ["submitted stock", { state: "submitted" }],
  ["manual-review stock", { state: "manual_review" }],
])("rejects malformed preparation: %s", async (_label, changes) => {
  vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message: { ...preparation, ...changes } }));
  await expect(reviewPreparation(detail, signal())).resolves.toEqual({ state: "unavailable" });
});

it("rejects actual stock that overflows a finite number", async () => {
  const body = JSON.stringify({ message: preparation }).replace('"actual_qty":3.5', '"actual_qty":1e309');
  vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response(body));
  await expect(reviewPreparation(detail, signal())).resolves.toEqual({ state: "unavailable" });
});

it.each([
  { request: "MR-B" }, { version: "changed" }, { company: "Other" }, { item_code: "Other" },
  { quantity: 13 }, { stock_uom: "Other" },
])("rejects preparation that does not match the reviewed detail (%j)", async (changes) => {
  vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message: { ...preparation, ...changes } }));
  await expect(reviewPreparation(detail, signal())).resolves.toEqual({ state: "stale" });
});

it("discards an in-flight preparation response when the session changes", async () => {
  setClinicRequestContext({ workspace: "PHA", sessionEpoch: "first" });
  const fetch = vi.spyOn(globalThis, "fetch").mockImplementationOnce(async () => {
    setClinicRequestContext({ workspace: "PHA", sessionEpoch: "second" });
    return Response.json({ message: preparation });
  });
  await expect(reviewPreparation(detail, signal())).resolves.toEqual({ state: "unavailable" });
  expect(fetch).toHaveBeenCalledTimes(1);
});

it("reviews one exact target request and version without reading the queue", async () => {
  setClinicRequestContext({ workspace: "PHA", sessionEpoch: "current" });
  const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message: detail }));
  const target = { request: row.request, version: row.version };
  expect(typeof orders.reviewTargetOrder).toBe("function");
  await expect(orders.reviewTargetOrder(target, signal())).resolves.toEqual({ state: "ready", order: detail });
  expect(fetch).toHaveBeenCalledExactlyOnceWith("/api/method/clinic_ui.api.dispensing.review_order",
    expect.objectContaining({
      method: "POST", body: JSON.stringify({ request: target.request, version: target.version }),
      cache: "no-store", credentials: "same-origin", headers: expect.objectContaining({
        "X-Clinic-Workspace": "PHA", "X-Clinic-Session-Epoch": "current", "X-Frappe-CSRF-Token": "csrf",
      }),
    }));
});

it.each([
  [{ request: "MR-B" }, "stale"], [{ version: "changed" }, "stale"],
])("rejects a target review that returns another identity or version (%j)", async (changes, state) => {
  vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message: { ...detail, ...changes } }));
  const target = { request: row.request, version: row.version };
  expect(typeof orders.reviewTargetOrder).toBe("function");
  await expect(orders.reviewTargetOrder(target, signal())).resolves.toEqual({ state });
});

it.each([
  { email: "private@example.test" }, { quantity: 0 }, { comment: false }, { stock_uom: " " },
])("rejects extra or malformed target detail fields (%j)", async (changes) => {
  vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message: { ...detail, ...changes } }));
  const target = { request: row.request, version: row.version };
  expect(typeof orders.reviewTargetOrder).toBe("function");
  await expect(orders.reviewTargetOrder(target, signal())).resolves.toEqual({ state: "unavailable" });
});

it.each([
  { request: "", version: row.version }, { request: " MR-A", version: row.version },
  { request: row.request, version: "x".repeat(141) }, { request: "MR-A\n", version: row.version },
])("does not send an invalid target (%j)", async (target) => {
  const fetch = vi.spyOn(globalThis, "fetch");
  expect(typeof orders.reviewTargetOrder).toBe("function");
  await expect(orders.reviewTargetOrder(target, signal())).resolves.toEqual({ state: "unavailable" });
  expect(fetch).not.toHaveBeenCalled();
});

it("surfaces a denied target review without retrying or reading the queue", async () => {
  const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response(null, { status: 403 }));
  const target = { request: row.request, version: row.version };
  expect(typeof orders.reviewTargetOrder).toBe("function");
  await expect(orders.reviewTargetOrder(target, signal())).resolves.toEqual({ state: "denied" });
  expect(fetch).toHaveBeenCalledTimes(1);
  expect(fetch).toHaveBeenCalledWith("/api/method/clinic_ui.api.dispensing.review_order", expect.anything());
});
