import { act, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { useState } from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { ROUTES } from "../../app/routes";
import { LOCALE_KEY } from "../../i18n/locale-storage";
import { server } from "../../test/msw/server";
import { NATIVE_BOOTSTRAP, nativeSession } from "../../test/network-spy";
import { renderWithDataRouter } from "../../test/render";
import { clearNativeCsrfToken } from "../../transport/native/session";
import { CashierSelectedVisitSources } from "./CashierSelectedVisitSources";

const SOURCE_REVIEW = "/api/method/clinic_ui.api.cashier_appointment_billing.source_review";
const TEST_SELECTION = "APP-001";
const scope = ["consultation", "linked_encounter_labs"];

function complete(appointment_number = TEST_SELECTION, suffix = "A") {
  return {
    appointment_number, state: "unknown", completeness: "complete_within_scope", scope,
    sources: [
      { kind: "consultation", reference_type: "Patient Appointment", reference: appointment_number,
        qty: 1, status: "unknown" },
      { kind: "lab", reference_type: "Service Request", reference: `SR-${suffix}`,
        qty: 2.5, qty_invoiced: 0, lifecycle_status: "active-Request Status",
        billing_status: "Pending", practitioner_ref: "HP-PRIVATE",
        item_ref: `ITEM-${suffix}`, template_ref: `TPL-${suffix}`, status: "unknown" },
    ],
  };
}

function open(element = <CashierSelectedVisitSources appointmentNumber={TEST_SELECTION} />) {
  return renderWithDataRouter(
    [{ path: ROUTES.cashier, element }],
    { initialEntries: [ROUTES.cashier], role: "CAS" },
  );
}

beforeEach(() => {
  localStorage.setItem(LOCALE_KEY, "en");
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  server.use(http.get(NATIVE_BOOTSTRAP, () => nativeSession("CAS", {})));
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllEnvs();
  clearNativeCsrfToken();
  localStorage.removeItem(LOCALE_KEY);
});

it("posts only the selected appointment number with native CSRF and retains unknown-state source facts", async () => {
  const fetch = vi.spyOn(globalThis, "fetch");
  const received: unknown[] = [];
  server.use(http.post(SOURCE_REVIEW, async ({ request }) => {
    received.push([
      await request.json(),
      request.headers.get("X-Frappe-CSRF-Token"),
      request.headers.get("X-Clinic-Workspace"),
      request.headers.get("X-Clinic-Session-Epoch"),
    ]);
    return HttpResponse.json({ message: complete() });
  }));
  open();
  expect(await screen.findByText(/financial status could not be confirmed/i)).toBeVisible();
  expect(screen.getByText("TPL-A")).toBeVisible();
  expect(screen.getByText("ITEM-A")).toBeVisible();
  expect(screen.getByText("2.5")).toBeVisible();
  expect(screen.getByText("Pending")).toBeVisible();
  expect(screen.getByText("Active")).toBeVisible();
  expect(screen.queryByText("HP-PRIVATE")).not.toBeInTheDocument();
  expect(screen.getByRole("definition")).toHaveTextContent(TEST_SELECTION);
  expect(screen.queryByRole("button")).not.toBeInTheDocument();
  expect(received).toEqual([[{ appointment_number: TEST_SELECTION }, "native-csrf", "CAS", "native-epoch"]]);
  expect(fetch.mock.calls.map(([url, init]) => [url, init?.method ?? "GET"])).toEqual([
    [NATIVE_BOOTSTRAP, "GET"],
    [SOURCE_REVIEW, "POST"],
  ]);
});

it("shows Thai review labels and localized native statuses without dropping source IDs", async () => {
  localStorage.setItem(LOCALE_KEY, "th");
  server.use(http.post(SOURCE_REVIEW, () => HttpResponse.json({ message: complete() })));
  open();
  expect(await screen.findByText("TPL-A")).toBeVisible();
  expect(screen.getByText("ITEM-A")).toBeVisible();
  expect(screen.getByText("รอดำเนินการ")).toBeVisible();
  expect(screen.getByText("ใช้งานอยู่")).toBeVisible();
  expect(screen.getByText(/ยังยืนยันสถานะค่าบริการไม่ได้/)).toBeVisible();
});

const { appointment_number: oldEcho, ...replyWithoutNumber } = complete();
it.each([
  ["wrong echoed number", complete("APP-999")],
  ["differently cased echoed number", complete(TEST_SELECTION.toLowerCase())],
  ["legacy reference key instead of the number", { ...replyWithoutNumber, appointment_ref: oldEcho }],
  ["legacy reference key in addition to the number", { ...complete(), appointment_ref: oldEcho }],
  ["consultation from another appointment", {
    ...complete(),
    sources: [{ ...complete().sources[0], reference: "APP-999" }],
  }],
  ["unsupported scope", { ...complete(), scope: [...scope, "medications"] }],
  ["priced response", { ...complete(), grand_total: 1 }],
  ["unverified rows", { ...complete(), completeness: "unknown" }],
])("rejects %s without displaying facts", async (_label, message) => {
  server.use(http.post(SOURCE_REVIEW, () => HttpResponse.json({ message })));
  open();
  expect(await screen.findByText("Appointment source review unavailable.")).toBeVisible();
  expect(screen.queryByRole("table")).not.toBeInTheDocument();
});

it("distinguishes unavailable provenance from an empty review", async () => {
  server.use(http.post(SOURCE_REVIEW, () => HttpResponse.json({
    message: { appointment_number: TEST_SELECTION, state: "unknown", completeness: "unknown", scope, sources: [] },
  })));
  open();
  expect(await screen.findByText(/could not verify the sources/i)).toBeVisible();
  expect(screen.queryByText(/no consultation or lab/i)).not.toBeInTheDocument();
});

it("shows no items only when the server confirms completeness within scope", async () => {
  server.use(http.post(SOURCE_REVIEW, () => HttpResponse.json({
    message: { appointment_number: TEST_SELECTION, state: "none", completeness: "complete_within_scope", scope, sources: [] },
  })));
  open();
  expect(await screen.findByText(/no consultation or lab/i)).toBeVisible();
  expect(screen.queryByText(/could not verify/i)).not.toBeInTheDocument();
});

it.each([
  [403, "Appointment source review not permitted."],
  [503, "Appointment source review unavailable."],
])("handles HTTP %s without displaying server error details", async (status, notice) => {
  server.use(http.post(SOURCE_REVIEW, () => HttpResponse.json({ message: "Confidential details" }, { status })));
  open();
  expect(await screen.findByText(notice)).toBeVisible();
  expect(screen.queryByText("Confidential details")).not.toBeInTheDocument();
  expect(screen.queryByText(TEST_SELECTION)).not.toBeInTheDocument();
});

it("suppresses a stale source reply after changing the selected appointment", async () => {
  const user = userEvent.setup();
  let finishOld!: () => void;
  const pending = new Promise<void>((resolve) => { finishOld = resolve; });
  const numbers: string[] = [];
  let oldSignal: AbortSignal | undefined;
  server.use(http.post(SOURCE_REVIEW, async ({ request }) => {
    const { appointment_number } = await request.json() as { appointment_number: string };
    numbers.push(appointment_number);
    if (appointment_number === TEST_SELECTION) {
      oldSignal = request.signal;
      await pending;
      return HttpResponse.json({ message: complete(appointment_number, "OLD") });
    }
    return HttpResponse.json({ message: complete(appointment_number, "NEW") });
  }));
  function Host() {
    const [selected, setSelected] = useState(TEST_SELECTION);
    return <>
      <button type="button" onClick={() => setSelected("APP-002")}>Switch selection</button>
      <CashierSelectedVisitSources appointmentNumber={selected} />
    </>;
  }
  open(<Host />);
  try {
    await waitFor(() => expect(numbers).toEqual([TEST_SELECTION]));
    await user.click(screen.getByRole("button", { name: "Switch selection" }));
    expect(await screen.findByText("TPL-NEW")).toBeVisible();
    expect(oldSignal?.aborted).toBe(true);
  } finally {
    await act(async () => finishOld());
  }
  expect(numbers).toEqual([TEST_SELECTION, "APP-002"]);
  expect(screen.queryByText("TPL-OLD")).not.toBeInTheDocument();
});

it("does not request source review for a non-Cashier session", async () => {
  const fetch = vi.spyOn(globalThis, "fetch");
  server.use(http.get(NATIVE_BOOTSTRAP, () => nativeSession("DOC", {})));
  open();
  expect(await screen.findByText(/not permitted/i)).toBeVisible();
  expect(fetch.mock.calls.map(([url]) => url)).toEqual([NATIVE_BOOTSTRAP]);
});

it("does not send a sealed appointment alias as a native number", async () => {
  const fetch = vi.spyOn(globalThis, "fetch");
  const alias = `wsa1_${"a".repeat(32)}_${"b".repeat(16)}_${"c".repeat(16)}`;
  open(<CashierSelectedVisitSources appointmentNumber={alias} />);
  expect(await screen.findByText("Appointment source review unavailable.")).toBeVisible();
  expect(screen.queryByText(alias)).not.toBeInTheDocument();
  expect(fetch.mock.calls.map(([url]) => url)).toEqual([NATIVE_BOOTSTRAP]);
});
