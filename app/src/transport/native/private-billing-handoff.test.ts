import { HttpResponse, http } from "msw";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { server } from "../../test/msw/server";
import { NATIVE_BOOTSTRAP, nativeSession } from "../../test/network-spy";
import { setClinicRequestContext } from "./frappe";
import {
  listPrivateBillingHandoffs,
  previewPrivateBillingInvoice,
  readPrivateBillingHandoff,
  reviewPrivateBillingEstimate,
} from "./private-billing-handoff";
import { clearNativeCsrfToken, fetchNativeSession } from "./session";

const appointment = "APT-SYNTHETIC";
const rpc = "/api/method/clinic_ui.api.cashier_billing_handoff.";
const procedure = {
  kind: "procedure",
  service_display: "ทำแผลที่แขน",
  quantity: 1,
  billing_status_at_snapshot: "Pending",
  state: "snapshot",
};
const consultation = {
  kind: "consultation",
  service_display: "Consultation",
  quantity: 1,
  billing_status_at_snapshot: null,
  state: "unknown",
};

beforeEach(async () => {
  server.use(http.get(NATIVE_BOOTSTRAP, () => nativeSession("CAS", {})));
  await fetchNativeSession();
  setClinicRequestContext({ workspace: "CAS", sessionEpoch: "native-epoch" });
});

afterEach(() => {
  clearNativeCsrfToken();
  setClinicRequestContext(undefined);
});

function serveSnapshot(rows: unknown[]) {
  const item = { appointment_number: appointment, rows };
  server.use(
    http.post(`${rpc}read`, () =>
      HttpResponse.json({ message: { state: "ready", ...item } }),
    ),
    http.post(`${rpc}queue`, () =>
      HttpResponse.json({
        message: { state: "ready", items: [item], limit: 50, truncated: false },
      }),
    ),
  );
}

it("accepts distinct procedure labels from a mixed snapshot in read and queue", async () => {
  // The two procedure requests share an Item upstream; the projection deliberately
  // contains neither Item nor request identities and must preserve both rows.
  const rows = [
    consultation,
    {
      ...procedure,
      kind: "lab",
      service_display: "Blood count",
      quantity: 1.5,
    },
    {
      ...procedure,
      kind: "medication",
      service_display: "Paracetamol",
      quantity: 4,
      stock_uom: "Tablet",
    },
    procedure,
    { ...procedure, service_display: "ทำแผลที่ขา" },
    {
      ...procedure,
      service_display: null,
      quantity: null,
      billing_status_at_snapshot: null,
      state: "unknown",
    },
  ];
  serveSnapshot(rows);
  const { signal } = new AbortController();
  await expect(readPrivateBillingHandoff(appointment, signal)).resolves.toEqual(
    {
      state: "ready",
      appointment_number: appointment,
      rows,
    },
  );
  await expect(listPrivateBillingHandoffs(signal)).resolves.toEqual({
    numbers: [appointment],
    truncated: false,
  });
});

it.each([
  ["format control", { ...procedure, service_display: "ทำ\u200Bแผล" }],
  ["C1 control", { ...procedure, service_display: "Wound\u0085care" }],
  [
    "private use character",
    { ...procedure, service_display: "Wound\uE000care" },
  ],
  ["unpaired surrogate", { ...procedure, service_display: "Wound\ud800care" }],
  ["newline", { ...procedure, service_display: "ทำแผล\nที่แขน" }],
  ["opening angle bracket", { ...procedure, service_display: "A < B" }],
  ["closing angle bracket", { ...procedure, service_display: "A > B" }],
  ["surrounding whitespace", { ...procedure, service_display: " Wound care" }],
  ["blank name", { ...procedure, service_display: " " }],
  [
    "more than 140 code points",
    { ...procedure, service_display: "𠀀".repeat(141) },
  ],
  [
    "plus in lab label",
    { ...procedure, kind: "lab", service_display: "A + B" },
  ],
  [
    "more than eight words in lab label",
    { ...procedure, kind: "lab", service_display: "Lab A B C D E F G H" },
  ],
  [
    "more than 80 code points in lab label",
    { ...procedure, kind: "lab", service_display: "A".repeat(81) },
  ],
  ["Thai mark in consultation", { ...procedure, kind: "consultation" }],
  ["Thai mark in lab", { ...procedure, kind: "lab" }],
  [
    "Thai mark in medication",
    { ...procedure, kind: "medication", stock_uom: "Tablet" },
  ],
  ["stock unit", { ...procedure, stock_uom: "Session" }],
  ["internal request ID", { ...procedure, source_ref: "SR-SYNTHETIC" }],
  ["multiple sessions", { ...procedure, quantity: 2 }],
  ["null quantity in snapshot", { ...procedure, quantity: null }],
] as const)("rejects %s in shared snapshot rows", async (_case, row) => {
  serveSnapshot(row.kind === "medication" ? [consultation, row] : [row]);
  const { signal } = new AbortController();
  await expect(
    readPrivateBillingHandoff(appointment, signal),
  ).rejects.toMatchObject({ name: "ZodError" });
  await expect(listPrivateBillingHandoffs(signal)).rejects.toMatchObject({
    name: "ZodError",
  });
});

it("preserves exact native procedure names through queue, read, estimate and preview", async () => {
  const names = [
    "Wound care + dressing",
    "Wound care  (left/right) 10%",
    "ทำแผลที่แขน",
    "One two three four five six seven eight nine",
    "A".repeat(81),
    "𠀀".repeat(140),
    "Cafe\u0301 &lt;em&gt;",
  ];
  const rows = names.map((service_display) => ({
    ...procedure,
    service_display,
  }));
  serveSnapshot(rows);
  const { signal } = new AbortController();
  await expect(listPrivateBillingHandoffs(signal)).resolves.toEqual({
    numbers: [appointment],
    truncated: false,
  });
  const snapshot = await readPrivateBillingHandoff(appointment, signal);
  expect(snapshot).toEqual({
    state: "ready",
    appointment_number: appointment,
    rows,
  });
  if (snapshot.state !== "ready") throw new Error("Expected ready snapshot");
  const priced = {
    ...snapshot,
    currency: "THB",
    grand_total: "1470.00",
    rows: rows.map((row) => ({ ...row, rate: "210.00", amount: "210.00" })),
  };
  const preview = { ...priced, basis: "native_mapping" };
  server.use(
    http.post(`${rpc}estimate`, () => HttpResponse.json({ message: priced })),
    http.post(`${rpc}preview`, () => HttpResponse.json({ message: preview })),
  );
  await expect(reviewPrivateBillingEstimate(snapshot, signal)).resolves.toEqual(
    priced,
  );
  await expect(previewPrivateBillingInvoice(snapshot, signal)).resolves.toEqual(
    preview,
  );
});

it("reads a procedure plus non-unit lab without medication but sends no pricing requests", async () => {
  const rows = [
    procedure,
    {
      ...procedure,
      kind: "lab",
      service_display: "Blood count",
      quantity: 1.5,
    },
  ];
  serveSnapshot(rows);
  const { signal } = new AbortController();
  await expect(listPrivateBillingHandoffs(signal)).resolves.toEqual({
    numbers: [appointment],
    truncated: false,
  });
  const snapshot = await readPrivateBillingHandoff(appointment, signal);
  expect(snapshot).toEqual({
    state: "ready",
    appointment_number: appointment,
    rows,
  });
  if (snapshot.state !== "ready") throw new Error("Expected ready snapshot");
  const fetch = vi.spyOn(globalThis, "fetch");
  try {
    await expect(
      reviewPrivateBillingEstimate(snapshot, signal),
    ).rejects.toThrow("Handoff unavailable");
    await expect(
      previewPrivateBillingInvoice(snapshot, signal),
    ).rejects.toThrow("Handoff unavailable");
    expect(fetch).not.toHaveBeenCalled();
  } finally {
    fetch.mockRestore();
  }
});

it.each([
  ["issue request ID", { source_ref: "SR-PRIVATE" }],
  ["Item ID", { item_ref: "ITEM-PRIVATE" }],
  ["clinical notes", { notes: "PRIVATE NOTE" }],
  ["stock unit", { stock_uom: "Session" }],
  ["unsafe markup", { service_display: "<em>Wound care</em>" }],
  ["different Thai catalogue label", { service_display: "ทำแผลที่ขา" }],
  ["different quantity", { quantity: 2 }],
  ["unknown status", { state: "unknown", billing_status_at_snapshot: null }],
  ["billed procedure", { billing_status_at_snapshot: "Invoiced" }],
  ["no-charge inference", { rate: "0.00", amount: "0.00" }],
  ["mismatched single-session price", { amount: "210.01" }],
] as const)(
  "rejects a priced procedure carrying %s for estimate and preview",
  async (_case, change) => {
    serveSnapshot([procedure]);
    const { signal } = new AbortController();
    const snapshot = await readPrivateBillingHandoff(appointment, signal);
    if (snapshot.state !== "ready") throw new Error("Expected ready snapshot");
    const message = {
      ...snapshot,
      currency: "THB",
      grand_total: "210.00",
      rows: [{ ...procedure, rate: "210.00", amount: "210.00", ...change }],
    };
    server.use(
      http.post(`${rpc}estimate`, () => HttpResponse.json({ message })),
      http.post(`${rpc}preview`, () =>
        HttpResponse.json({ message: { ...message, basis: "native_mapping" } }),
      ),
    );
    await expect(
      reviewPrivateBillingEstimate(snapshot, signal),
    ).rejects.toThrow();
    await expect(
      previewPrivateBillingInvoice(snapshot, signal),
    ).rejects.toThrow();
  },
);
