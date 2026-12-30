import { http, HttpResponse } from "msw";
import { afterEach, beforeEach, expect, it } from "vitest";
import { server } from "../../test/msw/server";
import { NATIVE_BOOTSTRAP, nativeSession } from "../../test/network-spy";
import { setClinicRequestContext } from "./frappe";
import { listPrivateBillingHandoffs, readPrivateBillingHandoff } from "./private-billing-handoff";
import { clearNativeCsrfToken, fetchNativeSession } from "./session";

const appointment = "APT-SYNTHETIC";
const rpc = "/api/method/clinic_ui.api.cashier_billing_handoff.";
const procedure = {
  kind: "procedure", service_display: "ทำแผลที่แขน", quantity: 1,
  billing_status_at_snapshot: "Pending", state: "snapshot",
};
const consultation = {
  kind: "consultation", service_display: "Consultation", quantity: 1,
  billing_status_at_snapshot: null, state: "unknown",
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
    http.post(`${rpc}read`, () => HttpResponse.json({ message: { state: "ready", ...item } })),
    http.post(`${rpc}queue`, () => HttpResponse.json({
      message: { state: "ready", items: [item], limit: 50, truncated: false },
    })),
  );
}

it("accepts distinct procedure labels from a mixed snapshot in read and queue", async () => {
  // The two procedure requests share an Item upstream; the projection deliberately
  // contains neither Item nor request identities and must preserve both rows.
  const rows = [
    consultation,
    { ...procedure, kind: "lab", service_display: "Blood count", quantity: 1.5 },
    { ...procedure, kind: "medication", service_display: "Paracetamol", quantity: 4, stock_uom: "Tablet" },
    procedure,
    { ...procedure, service_display: "ทำแผลที่ขา" },
    { ...procedure, service_display: null, quantity: null, billing_status_at_snapshot: null, state: "unknown" },
  ];
  serveSnapshot(rows);
  const { signal } = new AbortController();
  await expect(readPrivateBillingHandoff(appointment, signal)).resolves.toEqual({
    state: "ready", appointment_number: appointment, rows,
  });
  await expect(listPrivateBillingHandoffs(signal)).resolves.toEqual({
    numbers: [appointment], truncated: false,
  });
});

it.each([
  ["non-Thai combining mark", { ...procedure, service_display: "Cafe\u0301" }],
  ["format control", { ...procedure, service_display: "ทำ\u200Bแผล" }],
  ["newline", { ...procedure, service_display: "ทำแผล\nที่แขน" }],
  ["too many words", { ...procedure, service_display: "ทำ แผล ที่ แขน 1 2 3 4 5" }],
  ["more than 80 code points", { ...procedure, service_display: "ก่".repeat(41) }],
  ["Thai mark in consultation", { ...procedure, kind: "consultation" }],
  ["Thai mark in lab", { ...procedure, kind: "lab" }],
  ["Thai mark in medication", { ...procedure, kind: "medication", stock_uom: "Tablet" }],
  ["stock unit", { ...procedure, stock_uom: "Session" }],
  ["internal request ID", { ...procedure, source_ref: "SR-SYNTHETIC" }],
  ["multiple sessions", { ...procedure, quantity: 2 }],
  ["null quantity in snapshot", { ...procedure, quantity: null }],
] as const)("rejects %s in shared snapshot rows", async (_case, row) => {
  serveSnapshot(row.kind === "medication" ? [consultation, row] : [row]);
  const { signal } = new AbortController();
  await expect(readPrivateBillingHandoff(appointment, signal)).rejects.toMatchObject({ name: "ZodError" });
  await expect(listPrivateBillingHandoffs(signal)).rejects.toMatchObject({ name: "ZodError" });
});
