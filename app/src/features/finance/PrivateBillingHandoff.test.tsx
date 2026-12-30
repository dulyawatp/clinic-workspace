import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { ROUTES } from "../../app/routes";
import { useSession } from "../../app/SessionProvider";
import { LOCALE_KEY } from "../../i18n/locale-storage";
import { server } from "../../test/msw/server";
import { NATIVE_BOOTSTRAP, nativeSession } from "../../test/network-spy";
import { renderWithDataRouter } from "../../test/render";
import * as privateBilling from "../../transport/native/private-billing-handoff";
import { clearNativeCsrfToken } from "../../transport/native/session";
import { DoctorBillingHandoff } from "./DoctorBillingHandoff";
import { NativeCashierInvoicesPage } from "./NativeCashierInvoicesPage";

const read = "/api/method/clinic_ui.api.cashier_billing_handoff.read";
const queue = "/api/method/clinic_ui.api.cashier_billing_handoff.queue";
const estimate = "/api/method/clinic_ui.api.cashier_billing_handoff.estimate";
const preview = "/api/method/clinic_ui.api.cashier_billing_handoff.preview";
const issue = "/api/method/clinic_ui.api.cashier_billing_handoff.issue";
const issueStatus = "/api/method/clinic_ui.api.cashier_billing_handoff.issue_status";
const publish = "/api/method/clinic_ui.api.cashier_billing_handoff.publish";
const invoices = "/api/resource/Sales%20Invoice";
const number = "APT-011";
const focused = `${ROUTES.invoices}?view=billing-handoff`;
const openQueue = "Load billing handoffs";
const second = "APT-012";
const issueReview = "a7".repeat(32);
const issued = {
  state: "issued", appointment_number: number, invoice: "SINV-011",
  currency: "THB", grand_total: "139.10",
};
function snapshot(appointment_number = number, service_display = "Complete Blood Count") {
  return {
    state: "ready", appointment_number,
    rows: [{ kind: "lab", service_display, quantity: 1,
      billing_status_at_snapshot: "Pending", state: "snapshot" }],
  };
}
const consultationRow = {
  kind: "consultation", service_display: "Clinic consultation", quantity: 1,
  billing_status_at_snapshot: null, state: "unknown",
};
const medicationRow = {
  kind: "medication", service_display: "Paracetamol 500 mg", quantity: 12,
  billing_status_at_snapshot: "Pending", state: "snapshot", stock_uom: "Tablet",
};
function medicationSnapshot(appointment_number = number) {
  return {
    ...snapshot(appointment_number),
    rows: [consultationRow, medicationRow, { ...medicationRow, quantity: 3, state: "no_charge" }],
  };
}
function mixedSnapshot(appointment_number = number) {
  const source = medicationSnapshot(appointment_number);
  return {
    ...source,
    rows: [
      ...source.rows,
      { ...snapshot().rows[0]!, quantity: 1.5 },
    ],
  };
}
function pricedMixedSnapshot() {
  const source = mixedSnapshot();
  const prices = [
    { rate: "500.00", amount: "500.00" },
    { rate: "10.00", amount: "120.00" },
    { rate: "0.00", amount: "0.00" },
    { rate: "101.24", amount: "151.86" },
  ];
  return {
    ...source, currency: "THB",
    rows: source.rows.map((row, index) => ({ ...row, ...prices[index] })),
    grand_total: "771.86",
  };
}
function pricedSnapshot(source = snapshot()) {
  return {
    ...source, currency: "THB",
    rows: source.rows.map((row) => ({ ...row, rate: "125.50", amount: "125.50" })),
    grand_total: "125.50",
  };
}
function previewSnapshot() {
  return {
    ...pricedSnapshot(), basis: "native_mapping",
    rows: snapshot().rows.map((row) => ({ ...row, rate: "130.00", amount: "130.00" })),
    grand_total: "139.10",
  };
}
function previewMixedSnapshot() {
  const source = pricedMixedSnapshot();
  return {
    ...source, basis: "native_mapping",
    rows: source.rows.map((row, index) => index === 3 ? { ...row, rate: "102.00", amount: "153.00" } : row),
    grand_total: "773.00",
  };
}
const procedureLabels = ["ทำแผลที่แขน", "ทำแผลที่ขา"] as const;
function procedureSnapshot(mixed: boolean) {
  const source = snapshot();
  const [labRow] = source.rows;
  if (!labRow) throw new Error("Expected lab snapshot row");
  const lab = { ...labRow, quantity: mixed ? 1.5 : 1 };
  return {
    ...source,
    rows: [
      consultationRow, lab, ...(mixed ? [medicationRow] : []),
      // These requests use one Item upstream; the wire projection omits that Item.
      ...procedureLabels.map((service_display) => ({ ...lab, kind: "procedure", service_display, quantity: 1 })),
    ],
  };
}
function pricedProcedureSnapshot(mixed: boolean) {
  const source = procedureSnapshot(mixed);
  const rates = ["500.00", mixed ? "101.24" : "125.50", ...(mixed ? ["10.00"] : []), "350.00", "620.00"];
  const amounts = ["500.00", mixed ? "151.86" : "125.50", ...(mixed ? ["120.00"] : []), "350.00", "620.00"];
  return {
    ...source, currency: "THB",
    rows: source.rows.map((row, index) => ({ ...row, rate: rates[index], amount: amounts[index] })),
    grand_total: mixed ? "1741.86" : "1595.50",
  };
}
function queueReply(numbers: string[], truncated = false) {
  return { state: "ready", items: numbers.map((appointment_number) => ({
    appointment_number, rows: snapshot(appointment_number, "QUEUE ONLY").rows,
  })), limit: 50, truncated };
}
function cashier(path = focused, refresh = false) {
  return renderWithDataRouter([{ path: ROUTES.invoices, element: <>
    {refresh && <RefreshSession />}
    <NativeCashierInvoicesPage />
  </> }],
    { role: "CAS", initialEntries: [path] });
}
function RefreshSession() {
  const { refresh } = useSession();
  return <button type="button" onClick={() => void refresh()}>Refresh session</button>;
}
function doctor() {
  server.use(http.get(NATIVE_BOOTSTRAP, () => nativeSession("DOC", {})));
  return renderWithDataRouter(
    [{ path: ROUTES.home, element: <DoctorBillingHandoff appointmentNumber={number} /> }],
    { role: "DOC", initialEntries: [ROUTES.home] },
  );
}
beforeEach(() => {
  localStorage.setItem(LOCALE_KEY, "en");
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  server.use(
    http.get(NATIVE_BOOTSTRAP, () => nativeSession("CAS", {})),
    http.get(invoices, () => HttpResponse.json({ data: [] })),
    http.post(queue, () => HttpResponse.json({
      message: queueReply([number, second]),
    })),
  );
});
afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllEnvs();
  clearNativeCsrfToken();
  sessionStorage.clear();
  localStorage.removeItem(LOCALE_KEY);
});

it("keeps the default invoice list and enters an explicit, no-background-fetch view", async () => {
  const fetch = vi.spyOn(globalThis, "fetch");
  const user = userEvent.setup();
  cashier(ROUTES.invoices);
  expect(await screen.findByRole("table", { name: "Unpaid invoices" })).toBeVisible();
  expect(screen.queryByRole("textbox", { name: "Appointment number" })).toBeNull();
  expect(fetch.mock.calls.filter(([url]) => String(url).startsWith(invoices))).toHaveLength(1);
  fetch.mockClear();
  await user.click(screen.getByRole("link", { name: "Billing handoff queue" }));
  expect(screen.getByRole("button", { name: openQueue })).toBeVisible();
  expect(screen.queryByRole("table", { name: "Unpaid invoices" })).toBeNull();
  expect(fetch).not.toHaveBeenCalled();
});

it("loads the queue explicitly and posts only the selected number for the snapshot", async () => {
  const fetch = vi.spyOn(globalThis, "fetch");
  const requests: unknown[] = [];
  server.use(http.post(queue, async ({ request }) => {
    requests.push([await request.json(), request.headers.get("X-Clinic-Workspace"),
      request.headers.get("X-Frappe-CSRF-Token")]);
    return HttpResponse.json({ message: queueReply([number]) });
  }));
  server.use(http.post(read, async ({ request }) => {
    requests.push([await request.json(), request.headers.get("X-Clinic-Workspace"),
      request.headers.get("X-Frappe-CSRF-Token")]);
    return HttpResponse.json({ message: snapshot() });
  }));
  cashier();
  const user = userEvent.setup();
  const load = await screen.findByRole("button", { name: openQueue });
  expect(requests).toEqual([]);
  await user.click(load);
  await user.click(await screen.findByRole("button", { name: `Open handoff for ${number}` }));
  expect(await screen.findByText("Complete Blood Count")).toBeVisible();
  expect(screen.getByText("1", { selector: "td" })).toBeVisible();
  expect(screen.queryByText("QUEUE ONLY")).toBeNull();
  expect(screen.getByText(/not a current invoice or amount due/i)).toBeVisible();
  expect(requests).toEqual([[{}, "CAS", "native-csrf"], [{ appointment_number: number }, "CAS", "native-csrf"]]);
  expect(fetch.mock.calls.map(([url, init]) => [url, init?.method ?? "GET"])).toEqual([
    [NATIVE_BOOTSTRAP, "GET"], [queue, "POST"], [read, "POST"],
  ]);
});

it("uses Thai lookup and snapshot labels while preserving the catalogue name", async () => {
  localStorage.setItem(LOCALE_KEY, "th");
  server.use(http.post(read, () => HttpResponse.json({ message: snapshot() })));
  cashier();
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "โหลดรายการส่งต่อค่าบริการ" }));
  await user.click(await screen.findByRole("button", { name: `เปิดข้อมูลนัด ${number}` }));
  expect(await screen.findByText("Complete Blood Count")).toBeVisible();
  expect(screen.getByText("รอดำเนินการ")).toBeVisible();
  expect(screen.getByText("ข้อมูลค่าตรวจแพทย์และ Lab ณ เวลาที่ส่งเท่านั้น ไม่ใช่ใบแจ้งหนี้ปัจจุบันหรือยอดที่ต้องชำระ")).toBeVisible();
  expect(screen.getByText("ยังไม่ได้ยืนยันราคาและยอดรวม")).toBeVisible();
});

it.each([
  {
    locale: "en", load: openQueue, open: `Open handoff for ${number}`, kind: "Procedure order",
    explanation: "This shows billing information at handoff, including procedure orders. It is not a current invoice or amount due.",
  },
  {
    locale: "th", load: "โหลดรายการส่งต่อค่าบริการ", open: `เปิดข้อมูลนัด ${number}`, kind: "คำขอหัตถการ",
    explanation: "ข้อมูลค่าบริการ ณ เวลาที่ส่ง รวมถึงคำขอหัตถการ ไม่ใช่ใบแจ้งหนี้ปัจจุบันหรือยอดที่ต้องชำระ",
  },
])("shows the procedure snapshot label and explanation in $locale", async ({ locale, load, open, kind, explanation }) => {
  localStorage.setItem(LOCALE_KEY, locale);
  const fetch = vi.spyOn(globalThis, "fetch");
  const source = snapshot();
  const name = "ทำแผลที่แขน";
  server.use(http.post(read, () => HttpResponse.json({ message: {
    ...source,
    rows: [...source.rows, { ...source.rows[0], kind: "procedure", service_display: name }],
  } })));
  cashier();
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: load }));
  await user.click(await screen.findByRole("button", { name: open }));

  expect(within(await screen.findByRole("row", { name: new RegExp(name) })).getByRole("cell", { name: kind })).toBeVisible();
  expect(screen.getByText(explanation)).toBeVisible();
  expect(fetch.mock.calls.map(([url]) => url)).toEqual([NATIVE_BOOTSTRAP, queue, read]);
});

it.each([
  {
    locale: "en", load: openQueue, open: `Open handoff for ${number}`, previewAction: "Preview invoice",
    caption: "Invoice preview lines", review: "Review and issue invoice", confirm: "Confirm and issue invoice",
  },
  {
    locale: "th", load: "โหลดรายการส่งต่อค่าบริการ", open: `เปิดข้อมูลนัด ${number}`, previewAction: "ดูตัวอย่างใบแจ้งหนี้",
    caption: "รายการในตัวอย่างใบแจ้งหนี้", review: "ทบทวนก่อนออกใบแจ้งหนี้", confirm: "ยืนยันออกใบแจ้งหนี้",
  },
])("renders exact native procedure names as text in $locale", async ({ locale, load, open, previewAction, caption, review, confirm }) => {
  localStorage.setItem(LOCALE_KEY, locale);
  const names = ["ทำแผลที่แขน  + dressing (left/right) 10% &lt;em&gt;", "𠀀".repeat(140)];
  const source = procedureSnapshot(false);
  const rows = source.rows.filter((row) => row.kind === "procedure")
    .map((row, index) => ({ ...row, service_display: names[index] }));
  server.use(
    http.post(queue, () => HttpResponse.json({ message: {
      ...queueReply([number]), items: [{ appointment_number: number, rows }],
    } })),
    http.post(read, () => HttpResponse.json({ message: { ...source, rows } })),
    http.post(preview, () => HttpResponse.json({ message: {
      ...source, basis: "native_mapping", currency: "THB", grand_total: "420.00", issue_review: issueReview,
      rows: rows.map((row) => ({ ...row, rate: "210.00", amount: "210.00" })),
    } })),
    http.post(issue, () => HttpResponse.error()),
    http.post(issueStatus, () => HttpResponse.json({ message: { ...issued, grand_total: "420.00" } })),
  );
  cashier();
  const user = userEvent.setup();
  const exact = { normalizer: (text: string) => text };
  await user.click(await screen.findByRole("button", { name: load }));
  await user.click(await screen.findByRole("button", { name: open }));
  for (const name of names) expect(await screen.findByText(name, exact)).toBeVisible();
  await user.click(screen.getByRole("button", { name: previewAction }));
  const table = await screen.findByRole("table", { name: caption });
  for (const name of names) expect(within(table).getByText(name, exact)).toBeVisible();
  expect(table.querySelector("em")).toBeNull();
  await user.click(screen.getByRole("button", { name: review }));
  await user.click(screen.getByRole("button", { name: confirm }));
  expect(await screen.findByText(issued.invoice)).toBeVisible();
  for (const name of names) expect(screen.getByText(name, exact)).toBeVisible();
});

it("shows the Thai no-charge label before either pricing action", async () => {
  localStorage.setItem(LOCALE_KEY, "th");
  const fetch = vi.spyOn(globalThis, "fetch");
  server.use(http.post(read, () => HttpResponse.json({ message: mixedSnapshot() })));
  cashier();
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "โหลดรายการส่งต่อค่าบริการ" }));
  await user.click(await screen.findByRole("button", { name: `เปิดข้อมูลนัด ${number}` }));
  expect(await screen.findByText("12 Tablet")).toBeVisible();
  expect(screen.getByText("ไม่คิดเงิน")).toBeVisible();
  const pending = screen.getByRole("row", { name: /12 Tablet/ });
  expect(within(pending).getByText("ยา")).toBeVisible();
  expect(within(pending).getByText("รอดำเนินการ")).toBeVisible();
  expect(within(screen.getByRole("row", { name: /Complete Blood Count/ })).getByText("1.5")).toBeVisible();
  const review = within(screen.getByRole("region", { name: "ข้อมูล ณ เวลาที่ส่ง" }));
  expect(review.getByRole("button", { name: "ตรวจราคาประเมิน" })).toBeEnabled();
  expect(review.getByRole("button", { name: "ดูตัวอย่างใบแจ้งหนี้" })).toBeEnabled();
  expect(review.queryByRole("columnheader", { name: "ราคาต่อหน่วย (บาท)" })).toBeNull();
  expect(review.queryByText("ยอดรวมโดยประมาณ")).toBeNull();
  expect(fetch.mock.calls.map(([url]) => url)).toEqual([NATIVE_BOOTSTRAP, queue, read]);
});

it.each([
  {
    locale: "en", mixed: false, recover: true, load: openQueue, open: `Open handoff for ${number}`,
    estimate: "Review estimate", preview: "Preview invoice", previewTitle: "Unsaved invoice preview",
    review: "Review and issue invoice", confirm: "Confirm and issue invoice", kind: "Procedure order",
    unit: "THB", table: "Billing source snapshot", estimateTotal: "1595.50", previewTotal: "1600.50",
    note: "An invoice does not confirm that a procedure was performed.", noPayment: "No payment was taken.",
  },
  {
    locale: "th", mixed: true, recover: false, load: "โหลดรายการส่งต่อค่าบริการ", open: `เปิดข้อมูลนัด ${number}`,
    estimate: "ตรวจราคาประเมิน", preview: "ดูตัวอย่างใบแจ้งหนี้", previewTitle: "ตัวอย่างใบแจ้งหนี้ที่ยังไม่ได้บันทึก",
    review: "ทบทวนก่อนออกใบแจ้งหนี้", confirm: "ยืนยันออกใบแจ้งหนี้", kind: "คำขอหัตถการ",
    unit: "บาท", table: "ข้อมูลค่าบริการ ณ เวลาที่ส่ง", estimateTotal: "1741.86", previewTotal: "1746.86",
    note: "ใบแจ้งหนี้ไม่ได้ยืนยันว่าทำหัตถการแล้ว", noPayment: "ยังไม่ได้รับชำระเงิน",
  },
])("reviews distinct procedure prices and explicitly issues in $locale", async (labels) => {
  localStorage.setItem(LOCALE_KEY, labels.locale);
  const fetch = vi.spyOn(globalThis, "fetch");
  const requests: unknown[] = [];
  const priced = pricedProcedureSnapshot(labels.mixed);
  const receipt = { ...issued, grand_total: labels.previewTotal };
  server.use(
    http.post(read, () => HttpResponse.json({ message: procedureSnapshot(labels.mixed) })),
    http.post(estimate, () => HttpResponse.json({ message: priced })),
    http.post(preview, () => HttpResponse.json({ message: {
      ...priced, basis: "native_mapping", issue_review: issueReview, grand_total: labels.previewTotal,
      rows: priced.rows.map((row) => row.service_display === procedureLabels[1]
        ? { ...row, rate: "625.00", amount: "625.00" } : row),
    } })),
    http.post(issue, async ({ request }) => {
      requests.push(await request.json());
      return labels.recover ? HttpResponse.error() : HttpResponse.json({ message: receipt });
    }),
    http.post(issueStatus, async ({ request }) => {
      requests.push(await request.json());
      return HttpResponse.json({ message: receipt });
    }),
  );
  cashier();
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: labels.load }));
  await user.click(await screen.findByRole("button", { name: labels.open }));
  await user.click(await screen.findByRole("button", { name: labels.estimate }));
  expect((await screen.findByText(labels.estimateTotal)).closest("dd")).toHaveTextContent(`${labels.estimateTotal} ${labels.unit}`);
  const snapshotTable = within(screen.getByRole("table", { name: labels.table }));
  function expectProcedureRow(table: ReturnType<typeof within>, name: string, price: string, showStatus = false) {
    const row = table.getByRole("row", { name: new RegExp(name) });
    const status = labels.locale === "th" ? "รอดำเนินการ" : "Pending";
    expect(within(row).getAllByRole("cell").map((cell) => cell.textContent))
      .toEqual([labels.kind, name, "1", ...(showStatus ? [status] : []), price, price]);
  }
  expectProcedureRow(snapshotTable, procedureLabels[0], "350.00", true);
  expectProcedureRow(snapshotTable, procedureLabels[1], "620.00", true);
  await user.click(screen.getByRole("button", { name: labels.preview }));
  const nativePreview = within(await screen.findByRole("region", { name: labels.previewTitle }));
  expectProcedureRow(nativePreview, procedureLabels[0], "350.00");
  expectProcedureRow(nativePreview, procedureLabels[1], "625.00");
  await user.click(screen.getByRole("button", { name: labels.review }));
  expect(screen.getByText(labels.note)).toBeVisible();
  expect(screen.getAllByText(labels.previewTotal).at(-1)?.parentElement)
    .toHaveTextContent(`${labels.previewTotal} ${labels.unit}`);
  expect(fetch.mock.calls.map(([url]) => url)).toEqual([NATIVE_BOOTSTRAP, queue, read, estimate, preview]);
  await user.click(screen.getByRole("button", { name: labels.confirm }));
  const result = (await screen.findByText(issued.invoice)).closest('[role="status"]');
  expect(result).toHaveTextContent(`${labels.previewTotal} ${labels.unit}`);
  expect(result).toHaveTextContent(labels.noPayment);
  const body = { appointment_number: number, issue_review: issueReview };
  expect(requests).toEqual(labels.recover ? [body, body] : [body]);
  await user.click(screen.getByRole("button", { name: labels.open }));
  await screen.findByText(procedureLabels[0]);
  expect(screen.queryByRole("button", { name: labels.preview })).not.toBeInTheDocument();
  expect(fetch.mock.calls.map(([url]) => url)).toEqual([
    NATIVE_BOOTSTRAP, queue, read, estimate, preview, issue, ...(labels.recover ? [issueStatus] : []), read,
  ]);
});

it.each([false, true])("withholds the whole review for an unknown procedure (medication: %s)", async (mixed) => {
  const fetch = vi.spyOn(globalThis, "fetch");
  const source = procedureSnapshot(mixed);
  server.use(http.post(read, () => HttpResponse.json({ message: {
    ...source,
    rows: source.rows.map((row) => row.service_display === procedureLabels[1]
      ? { ...row, state: "unknown", quantity: null, billing_status_at_snapshot: null } : row),
  } })));
  cashier();
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: openQueue }));
  await user.click(await screen.findByRole("button", { name: `Open handoff for ${number}` }));
  expect(await screen.findByText(procedureLabels[1])).toBeVisible();
  expect(screen.getByText("Estimate and invoice preview are unavailable for this visit.")).toBeVisible();
  expect(screen.queryByRole("button", { name: "Review estimate" })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Preview invoice" })).not.toBeInTheDocument();
  expect(fetch.mock.calls.map(([url]) => url)).toEqual([NATIVE_BOOTSTRAP, queue, read]);
});

it("keeps the queue usable when a procedure visit has a non-unit lab without medication", async () => {
  const fetch = vi.spyOn(globalThis, "fetch");
  const source = procedureSnapshot(false);
  const unsupported = { ...source, rows: source.rows.map((row) => row.kind === "lab" ? { ...row, quantity: 1.5 } : row) };
  const unrelated = snapshot(second, "Unrelated lab");
  server.use(
    http.post(queue, () => HttpResponse.json({ message: {
      ...queueReply([]),
      items: [unsupported, unrelated].map(({ appointment_number, rows }) => ({ appointment_number, rows })),
    } })),
    http.post(read, async ({ request }) => {
      const body = await request.json() as { appointment_number: string };
      return HttpResponse.json({ message: body.appointment_number === number ? unsupported : unrelated });
    }),
    http.post(estimate, () => HttpResponse.json({ message: pricedSnapshot(unrelated) })),
  );
  cashier();
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: openQueue }));
  await user.click(await screen.findByRole("button", { name: `Open handoff for ${number}` }));
  expect(await screen.findByText(procedureLabels[0])).toBeVisible();
  expect(screen.getByText(procedureLabels[1])).toBeVisible();
  const lab = within(screen.getByRole("row", { name: /Complete Blood Count/ }));
  expect(lab.getByRole("cell", { name: "1.5" })).toBeVisible();
  expect(screen.getByText("Estimate and invoice preview are unavailable for this visit.")).toBeVisible();
  expect(screen.queryByRole("button", { name: "Review estimate" })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Preview invoice" })).not.toBeInTheDocument();
  expect(fetch.mock.calls.map(([url]) => url)).toEqual([NATIVE_BOOTSTRAP, queue, read]);

  await user.click(screen.getByRole("button", { name: `Open handoff for ${second}` }));
  expect(await screen.findByText("Unrelated lab")).toBeVisible();
  await user.click(screen.getByRole("button", { name: "Review estimate" }));
  expect((await screen.findByText("125.50", { selector: "dd bdi" })).closest("dd")).toHaveTextContent("125.50 THB");
  expect(fetch.mock.calls.map(([url]) => url)).toEqual([NATIVE_BOOTSTRAP, queue, read, read, estimate]);
});

it.each(["missing price", "swapped procedure rows"])("does not offer procedure issue for %s", async (scenario) => {
  const fetch = vi.spyOn(globalThis, "fetch");
  const source = pricedProcedureSnapshot(false);
  server.use(
    http.post(read, () => HttpResponse.json({ message: procedureSnapshot(false) })),
    http.post(preview, () => HttpResponse.json({ message: scenario === "missing price" ? { state: "unavailable" } : {
      ...source, basis: "native_mapping", issue_review: issueReview,
      rows: [...source.rows.slice(0, -2), ...source.rows.slice(-2).reverse()],
    } })),
  );
  cashier();
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: openQueue }));
  await user.click(await screen.findByRole("button", { name: `Open handoff for ${number}` }));
  await user.click(await screen.findByRole("button", { name: "Preview invoice" }));
  expect(await screen.findByText("Invoice preview unavailable.")).toBeVisible();
  expect(screen.queryByRole("button", { name: "Review and issue invoice" })).not.toBeInTheDocument();
  expect(fetch.mock.calls.map(([url]) => url)).toEqual([NATIVE_BOOTSTRAP, queue, read, preview]);
});

it.each([
  { reason: "stale review", status: 409 },
  { reason: "access revoked", status: 403 },
])("does not replay procedure issue after $reason", async ({ status }) => {
  const fetch = vi.spyOn(globalThis, "fetch");
  server.use(
    http.post(read, () => HttpResponse.json({ message: procedureSnapshot(false) })),
    http.post(preview, () => HttpResponse.json({ message: {
      ...pricedProcedureSnapshot(false), basis: "native_mapping", issue_review: issueReview,
    } })),
    http.post(issue, () => new HttpResponse(null, { status })),
    http.post(issueStatus, () => HttpResponse.json({ message: { state: "unavailable" } })),
  );
  cashier();
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: openQueue }));
  await user.click(await screen.findByRole("button", { name: `Open handoff for ${number}` }));
  await user.click(await screen.findByRole("button", { name: "Preview invoice" }));
  await user.click(await screen.findByRole("button", { name: "Review and issue invoice" }));
  await user.click(screen.getByRole("button", { name: "Confirm and issue invoice" }));
  expect(await screen.findByText(/check the invoice list and do not issue again/i)).toBeVisible();
  expect(screen.queryByRole("button", { name: "Confirm and issue invoice" })).not.toBeInTheDocument();
  expect(screen.queryByText("Invoice issued")).not.toBeInTheDocument();
  expect(fetch.mock.calls.map(([url]) => url)).toEqual([
    NATIVE_BOOTSTRAP, queue, read, preview, issue, ...(status === 409 ? [issueStatus] : []),
  ]);
});

it("accepts mixed Lab quantities, keeps duplicate medication rows distinct, and clears prior pricing", async () => {
  const fetch = vi.spyOn(globalThis, "fetch");
  const source = medicationSnapshot(second);
  const lab = snapshot().rows[0]!;
  const mixed = { ...source, rows: [
    ...source.rows,
    { ...lab, quantity: 2 },
    { ...lab, service_display: "Glucose", quantity: 1.5 },
    { ...lab, service_display: "Serum test", quantity: 1e-21 },
    { ...lab, service_display: "Lipid Panel", quantity: null, state: "unknown" },
  ] };
  const { appointment_number, rows } = mixed;
  const queued = queueReply([number]);
  server.use(
    http.post(queue, () => HttpResponse.json({ message: {
      ...queued, items: [...queued.items, { appointment_number, rows }],
    } })),
    http.post(read, async ({ request }) => {
      const body = await request.json() as { appointment_number: string };
      return HttpResponse.json({ message: body.appointment_number === second ? mixed : snapshot() });
    }),
    http.post(estimate, () => HttpResponse.json({ message: pricedSnapshot() })),
    http.post(preview, () => HttpResponse.json({ message: previewSnapshot() })),
  );
  cashier();
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: openQueue }));
  await user.click(await screen.findByRole("button", { name: `Open handoff for ${number}` }));
  expect(screen.queryByText("Paracetamol 500 mg")).toBeNull();
  await user.click(await screen.findByRole("button", { name: "Review estimate" }));
  expect(await screen.findByText("Estimated total")).toBeVisible();
  await user.click(screen.getByRole("button", { name: "Preview invoice" }));
  expect(await screen.findByText("Unsaved invoice preview")).toBeVisible();
  await user.click(screen.getByRole("button", { name: `Open handoff for ${second}` }));

  const details = screen.getByRole("region", { name: "Handoff snapshot" });
  const table = await within(details).findByRole("table", { name: "Billing source snapshot" });
  const contents = within(table).getAllByRole("row").slice(1)
    .map((row) => within(row).getAllByRole("cell").map((cell) => cell.textContent));
  expect(contents).toEqual([
    ["Consultation", "Clinic consultation", "1", "Unknown"],
    ["Medication", "Paracetamol 500 mg", "12 Tablet", "Pending"],
    ["Medication", "Paracetamol 500 mg", "3 Tablet", "No charge"],
    ["Lab", "Complete Blood Count", "2", "Pending"],
    ["Lab", "Glucose", "1.5", "Pending"],
    ["Lab", "Serum test", "1e-21", "Pending"],
    ["Lab", "Lipid Panel", "Unknown", "Unknown"],
  ]);
  expect(screen.getByText("No charge")).toBeVisible();
  expect(within(details).getByText("Estimate and invoice preview are unavailable for this visit.")).toBeVisible();
  expect(within(details).queryByRole("button")).toBeNull();
  expect(details).not.toHaveTextContent(/Estimated total|Unsaved invoice preview|125\.50|139\.10|THB|฿/);
  expect(fetch.mock.calls.map(([url]) => url)).toEqual([NATIVE_BOOTSTRAP, queue, read, estimate, preview, read]);
});

it("withholds both pricing actions when a mixed handoff with free medication has an unknown lab", async () => {
  const mixed = medicationSnapshot();
  const source = { ...mixed, rows: [...mixed.rows, {
    ...snapshot().rows[0]!, quantity: null, billing_status_at_snapshot: null, state: "unknown",
  }] };
  const fetch = vi.spyOn(globalThis, "fetch");
  server.use(http.post(read, () => HttpResponse.json({ message: source })));
  cashier();
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: openQueue }));
  await user.click(await screen.findByRole("button", { name: `Open handoff for ${number}` }));
  const details = screen.getByRole("region", { name: "Handoff snapshot" });
  expect(await within(details).findByRole("table", { name: "Billing source snapshot" })).toBeVisible();
  expect(within(details).queryByRole("button")).toBeNull();
  expect(fetch.mock.calls.map(([url]) => url)).toEqual([NATIVE_BOOTSTRAP, queue, read]);
});

it("shows each source line in order and does not turn uncertainty into a charge decision", async () => {
  const knownLab = snapshot().rows[0];
  server.use(http.post(read, () => HttpResponse.json({ message: {
    ...snapshot(),
    rows: [
      { kind: "consultation", service_display: "Clinic consultation", quantity: 1,
        billing_status_at_snapshot: null, state: "unknown" },
      knownLab,
      { ...knownLab, service_display: null, quantity: null, state: "unknown" },
      { ...knownLab, service_display: "Lipid Panel", billing_status_at_snapshot: "Partly Invoiced" },
    ],
  } })));
  cashier();
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: openQueue }));
  await user.click(await screen.findByRole("button", { name: `Open handoff for ${number}` }));
  const review = screen.getByRole("region", { name: "Handoff snapshot" });
  const table = await within(review).findByRole("table", { name: "Billing source snapshot" });
  const rows = within(table).getAllByRole("row").slice(1);
  const contents = rows.map((row) => within(row).getAllByRole("cell").map((cell) => cell.textContent));
  expect(contents).toEqual([
    ["Consultation", "Clinic consultation", "1", "Unknown"],
    ["Lab", "Complete Blood Count", "1", "Pending"],
    ["Lab", "Unknown", "Unknown", "Unknown"],
    ["Lab", "Lipid Panel", "1", "Partly invoiced"],
  ]);
  expect(within(review).getByText("Prices and total not confirmed")).toBeVisible();
  expect(within(review).getByText(/unknown status does not mean there is no charge/i)).toBeVisible();
  expect(within(review).getAllByRole("button").map((button) => button.textContent)).toEqual([
    "Review estimate", "Preview invoice",
  ]);
  expect(review).not.toHaveTextContent(/฿|THB|\b0\.00\b/);
});

it("requests one native estimate only on explicit action and displays each returned rate, amount and total", async () => {
  const fetch = vi.spyOn(globalThis, "fetch");
  const source = snapshot();
  const lab = source.rows[0]!;
  const consult = { ...lab, kind: "consultation", service_display: "Clinic consultation",
    billing_status_at_snapshot: null, state: "unknown" };
  const requests: unknown[] = [];
  let release!: () => void;
  const waiting = new Promise<void>((resolve) => { release = resolve; });
  server.use(
    http.post(read, () => HttpResponse.json({ message: { ...source, rows: [consult, lab] } })),
    http.post(estimate, async ({ request }) => {
      requests.push([await request.json(), request.headers.get("X-Clinic-Workspace"),
        request.headers.get("X-Frappe-CSRF-Token")]);
      await waiting;
      return HttpResponse.json({ message: {
        ...pricedSnapshot(source), rows: [
          { ...consult, rate: "249.99", amount: "249.99" },
          { ...lab, rate: "125.50", amount: "125.50" },
        ], grand_total: "375.49",
      } });
    }),
  );
  cashier();
  const user = userEvent.setup();
  try {
    await user.click(await screen.findByRole("button", { name: openQueue }));
    await user.click(await screen.findByRole("button", { name: `Open handoff for ${number}` }));
    const action = await screen.findByRole("button", { name: "Review estimate" });
    expect(fetch.mock.calls.map(([url]) => url)).toEqual([NATIVE_BOOTSTRAP, queue, read]);
    await user.dblClick(action);
    expect(await screen.findByText("Checking estimate…")).toBeVisible();
    await waitFor(() => expect(requests).toEqual([[{ appointment_number: number }, "CAS", "native-csrf"]]));
  } finally {
    await act(async () => release());
  }
  const review = screen.getByRole("region", { name: "Handoff snapshot" });
  expect(await within(review).findByText("Estimate only")).toBeVisible();
  const table = within(review).getByRole("table", { name: "Billing source snapshot" });
  const rows = within(table).getAllByRole("row").slice(1);
  expect(rows.map((row) => within(row).getAllByRole("cell").map((cell) => cell.textContent))).toEqual([
    ["Consultation", "Clinic consultation", "1", "Unknown", "249.99", "249.99"],
    ["Lab", "Complete Blood Count", "1", "Pending", "125.50", "125.50"],
  ]);
  expect(within(review).getByText("Billable items are estimated at selling prices before taxes and discounts.")).toBeVisible();
  expect(within(review).getByText("375.49", { exact: false })).toBeVisible();
  expect(within(review).getByText(/not a current invoice or amount due/i)).toBeVisible();
  expect(within(review).queryByText("Prices and total not confirmed")).toBeNull();
  expect(within(review).getAllByRole("button").map((button) => button.textContent)).toEqual([
    "Review estimate", "Preview invoice",
  ]);
  expect(fetch.mock.calls.map(([url, init]) => [url, init?.method ?? "GET"])).toEqual([
    [NATIVE_BOOTSTRAP, "GET"], [queue, "POST"], [read, "POST"], [estimate, "POST"],
  ]);
});

it("shows a Thai estimate without replacing the status at handoff", async () => {
  localStorage.setItem(LOCALE_KEY, "th");
  server.use(
    http.post(read, () => HttpResponse.json({ message: snapshot() })),
    http.post(estimate, () => HttpResponse.json({ message: pricedSnapshot() })),
  );
  cashier();
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "โหลดรายการส่งต่อค่าบริการ" }));
  await user.click(await screen.findByRole("button", { name: `เปิดข้อมูลนัด ${number}` }));
  await user.click(await screen.findByRole("button", { name: "ตรวจราคาประเมิน" }));
  expect(await screen.findByText("ราคาประเมินเท่านั้น")).toBeVisible();
  expect(screen.getByText("ประเมินเฉพาะรายการที่คิดเงินตามราคาขายก่อนภาษีและส่วนลด")).toBeVisible();
  expect(screen.getByRole("columnheader", { name: "ราคาต่อหน่วย (บาท)" })).toBeVisible();
  expect(screen.getByText("รอดำเนินการ")).toBeVisible();
  expect(screen.queryByText("ยังไม่ได้ยืนยันราคาและยอดรวม")).toBeNull();
});

it.each([
  { locale: "en", load: openQueue, open: `Open handoff for ${number}`, review: "Review estimate",
    title: "Estimate only", notice: /not a current invoice or amount due/i, total: "Estimated total",
    rate: "Rate (THB)", unit: "THB",
    kinds: ["Consultation", "Medication", "Lab"], unknown: "Unknown", pending: "Pending", noCharge: "No charge" },
  { locale: "th", load: "โหลดรายการส่งต่อค่าบริการ", open: `เปิดข้อมูลนัด ${number}`, review: "ตรวจราคาประเมิน",
    title: "ราคาประเมินเท่านั้น", notice: /ไม่ใช่ใบแจ้งหนี้ปัจจุบันหรือยอดที่ต้องชำระ/, total: "ยอดรวมโดยประมาณ",
    rate: "ราคาต่อหน่วย (บาท)", unit: "บาท",
    kinds: ["ค่าตรวจแพทย์", "ยา", "Lab"], unknown: "ไม่ทราบ", pending: "รอดำเนินการ", noCharge: "ไม่คิดเงิน" },
])("reviews a mixed visit with free medication only on request ($locale)", async ({
  locale, load, open, review, title, notice, total, rate, unit, kinds, unknown, pending, noCharge,
}) => {
  localStorage.setItem(LOCALE_KEY, locale);
  const fetch = vi.spyOn(globalThis, "fetch");
  const requests: unknown[] = [];
  server.use(
    http.post(read, () => HttpResponse.json({ message: mixedSnapshot() })),
    http.post(estimate, async ({ request }) => {
      requests.push(await request.json());
      return HttpResponse.json({ message: pricedMixedSnapshot() });
    }),
  );
  cashier();
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: load }));
  await user.click(await screen.findByRole("button", { name: open }));
  expect(await screen.findByText("12 Tablet")).toBeVisible();
  expect(screen.queryByRole("columnheader", { name: rate })).toBeNull();
  expect(fetch.mock.calls.map(([url]) => url)).toEqual([NATIVE_BOOTSTRAP, queue, read]);
  await user.click(await screen.findByRole("button", { name: review }));

  expect(await screen.findByText(title)).toBeVisible();
  expect(screen.getByText(notice)).toBeVisible();
  const table = screen.getByRole("columnheader", { name: rate }).closest("table")!;
  const rows = within(table).getAllByRole("row").slice(1);
  expect(rows.map((row) => within(row).getAllByRole("cell").map((cell) => cell.textContent))).toEqual([
    [kinds[0], "Clinic consultation", "1", unknown, "500.00", "500.00"],
    [kinds[1], "Paracetamol 500 mg", "12 Tablet", pending, "10.00", "120.00"],
    [kinds[1], "Paracetamol 500 mg", "3 Tablet", noCharge, "0.00", "0.00"],
    [kinds[2], "Complete Blood Count", "1.5", pending, "101.24", "151.86"],
  ]);
  expect(screen.getByText(total).nextElementSibling).toHaveTextContent(`771.86 ${unit}`);
  expect(requests).toEqual([{ appointment_number: number }]);
  expect(fetch.mock.calls.map(([url]) => url)).toEqual([NATIVE_BOOTSTRAP, queue, read, estimate]);
});

it.each([
  { path: estimate, action: "Review estimate", total: "Estimated total", mixed: pricedMixedSnapshot,
    followUp: (source: ReturnType<typeof snapshot>) => pricedSnapshot(source), mixedTotal: "771.86",
    request: "reviewPrivateBillingEstimate" },
  { path: preview, action: "Preview invoice", total: "Invoice preview total", mixed: previewMixedSnapshot,
    followUp: (source: ReturnType<typeof snapshot>) => ({ ...pricedSnapshot(source), basis: "native_mapping" }),
    mixedTotal: "773.00", request: "previewPrivateBillingInvoice" },
] as const)("ignores a successful mixed $action response that arrives after switching visits", async (pricing) => {
  let release!: () => void;
  const waiting = new Promise<void>((resolve) => { release = resolve; });
  let firstSignal: AbortSignal | undefined;
  const reviewPricing = privateBilling[pricing.request];
  let firstPricing: ReturnType<typeof reviewPricing> | undefined;
  const reviewSpy = vi.spyOn(privateBilling, pricing.request).mockImplementation((source, signal) => {
    if (source.appointment_number !== number) return reviewPricing(source, signal);
    firstSignal = signal;
    // Let the first request finish even after the component aborts its signal.
    firstPricing = reviewPricing(source, new AbortController().signal);
    return firstPricing;
  });
  server.use(
    http.post(read, async ({ request }) => {
      const { appointment_number } = await request.json() as { appointment_number: string };
      return HttpResponse.json({ message: appointment_number === number
        ? mixedSnapshot() : snapshot(second, "Follow-up lab") });
    }),
    http.post(pricing.path, async ({ request }) => {
      const { appointment_number } = await request.json() as { appointment_number: string };
      if (appointment_number === second) {
        return HttpResponse.json({ message: pricing.followUp(snapshot(second, "Follow-up lab")) });
      }
      await waiting;
      return HttpResponse.json({ message: pricing.mixed() });
    }),
  );
  cashier();
  const user = userEvent.setup();
  try {
    await user.click(await screen.findByRole("button", { name: openQueue }));
    await user.click(await screen.findByRole("button", { name: `Open handoff for ${number}` }));
    await user.click(await screen.findByRole("button", { name: pricing.action }));
    await waitFor(() => expect(firstPricing).toBeDefined());
    await user.click(screen.getByRole("button", { name: `Open handoff for ${second}` }));
    expect(firstSignal?.aborted).toBe(true);
    expect(await screen.findByText("Follow-up lab")).toBeVisible();
    await user.click(screen.getByRole("button", { name: pricing.action }));
    expect((await screen.findByText(pricing.total)).nextElementSibling).toHaveTextContent("125.50 THB");

    await act(async () => {
      release();
      expect(await firstPricing).toMatchObject({ state: "ready", appointment_number: number, grand_total: pricing.mixedTotal });
    });
    const details = screen.getByRole("region", { name: "Handoff snapshot" });
    expect(details).not.toHaveTextContent(/Paracetamol|771\.86|773\.00|500\.00/);
    expect(within(details).getByText(pricing.total).nextElementSibling).toHaveTextContent("125.50 THB");
  } finally {
    release();
    reviewSpy.mockRestore();
  }
});

const pricingActions = [
  { path: estimate, action: "Review estimate", title: "Estimate only", total: "125.50", unavailable: "Estimate unavailable.", reply: pricedSnapshot },
  { path: preview, action: "Preview invoice", title: "Unsaved invoice preview", total: "139.10", unavailable: "Invoice preview unavailable.", reply: previewSnapshot },
];

it.each([
  { locale: "en", load: openQueue, open: `Open handoff for ${number}`, action: "Preview invoice",
    title: "Unsaved invoice preview", total: "Invoice preview total", unit: "THB",
    notice: /No invoice was issued.*not an amount due.*no payment was taken/i,
    kinds: ["Consultation", "Medication", "Lab"], noCharge: "No charge" },
  { locale: "th", load: "โหลดรายการส่งต่อค่าบริการ", open: `เปิดข้อมูลนัด ${number}`, action: "ดูตัวอย่างใบแจ้งหนี้",
    title: "ตัวอย่างใบแจ้งหนี้ที่ยังไม่ได้บันทึก", total: "ยอดรวมในตัวอย่างใบแจ้งหนี้", unit: "บาท",
    notice: /ยังไม่ได้ออกใบแจ้งหนี้.*ไม่ใช่ยอดที่ต้องชำระ.*ยังไม่ได้รับชำระเงิน/,
    kinds: ["ค่าตรวจแพทย์", "ยา", "Lab"], noCharge: "ไม่คิดเงิน" },
])("previews a mixed visit with free medication without first estimating or charging it ($locale)", async ({
  locale, load, open, action, title, total, unit, notice, kinds, noCharge,
}) => {
  localStorage.setItem(LOCALE_KEY, locale);
  const fetch = vi.spyOn(globalThis, "fetch");
  const requests: unknown[] = [];
  server.use(
    http.post(read, () => HttpResponse.json({ message: mixedSnapshot() })),
    http.post(preview, async ({ request }) => {
      requests.push(await request.json());
      return HttpResponse.json({ message: previewMixedSnapshot() });
    }),
  );
  cashier();
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: load }));
  await user.click(await screen.findByRole("button", { name: open }));
  const button = await screen.findByRole("button", { name: action });
  expect(screen.queryByRole("region", { name: title })).toBeNull();
  expect(fetch.mock.calls.map(([url]) => url)).toEqual([NATIVE_BOOTSTRAP, queue, read]);
  await user.click(button);

  const result = await screen.findByRole("region", { name: title });
  expect(within(result).getByText(notice)).toBeVisible();
  const lines = within(result).getByRole("table");
  const rows = within(lines).getAllByRole("row").slice(1);
  expect(rows.map((row) => within(row).getAllByRole("cell").map((cell) => cell.textContent))).toEqual([
    [kinds[0], "Clinic consultation", "1", "500.00", "500.00"],
    [kinds[1], "Paracetamol 500 mg", "12 Tablet", "10.00", "120.00"],
    [kinds[1], `Paracetamol 500 mg ${noCharge}`, "3 Tablet", "0.00", "0.00"],
    [kinds[2], "Complete Blood Count", "1.5", "102.00", "153.00"],
  ]);
  expect(within(rows[2]!).getByText(noCharge)).toBeVisible();
  expect(within(result).getByText(total).nextElementSibling).toHaveTextContent(`773.00 ${unit}`);
  expect(requests).toEqual([{ appointment_number: number }]);
  expect(fetch.mock.calls.map(([url]) => url)).toEqual([NATIVE_BOOTSTRAP, queue, read, preview]);
});

it("shows a separate native invoice preview only on explicit action without issuing an invoice or taking payment", async () => {
  const fetch = vi.spyOn(globalThis, "fetch");
  const requests: unknown[] = [];
  let release!: () => void;
  const waiting = new Promise<void>((resolve) => { release = resolve; });
  server.use(
    http.post(read, () => HttpResponse.json({ message: snapshot() })),
    http.post(estimate, () => HttpResponse.json({ message: pricedSnapshot() })),
    http.post(preview, async ({ request }) => {
      requests.push([await request.json(), request.headers.get("X-Clinic-Workspace"),
        request.headers.get("X-Frappe-CSRF-Token")]);
      await waiting;
      return HttpResponse.json({ message: previewSnapshot() });
    }),
  );
  cashier();
  const user = userEvent.setup();
  try {
    await user.click(await screen.findByRole("button", { name: openQueue }));
    await user.click(await screen.findByRole("button", { name: `Open handoff for ${number}` }));
    await user.click(await screen.findByRole("button", { name: "Review estimate" }));
    expect(await screen.findByText("Estimate only")).toBeVisible();
    const action = screen.getByRole("button", { name: "Preview invoice" });
    expect(fetch.mock.calls.map(([url]) => url)).toEqual([NATIVE_BOOTSTRAP, queue, read, estimate]);
    await user.dblClick(action);
    expect(await screen.findByText("Preparing invoice preview…")).toBeVisible();
    expect(action).toHaveAttribute("aria-disabled", "true");
    expect(action).toHaveFocus();
    await waitFor(() => expect(requests).toEqual([[{ appointment_number: number }, "CAS", "native-csrf"]]));
  } finally {
    await act(async () => release());
  }
  const result = await screen.findByRole("region", { name: "Unsaved invoice preview" });
  expect(within(result).getByText(/ERPNext.*not a final validation/)).toBeVisible();
  expect(within(result).getByText(/No invoice was issued.*not an amount due.*no payment was taken/i)).toBeVisible();
  expect(within(result).getByText("Invoice preview total")).toBeVisible();
  expect(within(result).getByText("139.10")).toBeVisible();
  expect(screen.queryByRole("button", { name: "Review and issue invoice" })).not.toBeInTheDocument();
  const lines = within(result).getByRole("table", { name: "Invoice preview lines" });
  expect(within(lines).getAllByRole("cell").map((cell) => cell.textContent)).toEqual([
    "Lab", "Complete Blood Count", "1", "130.00", "130.00",
  ]);
  expect(screen.getByText("Estimate only")).toBeVisible();
  expect(screen.getByText("Estimated total")).toBeVisible();
  expect(fetch.mock.calls.map(([url, init]) => [url, init?.method ?? "GET"])).toEqual([
    [NATIVE_BOOTSTRAP, "GET"], [queue, "POST"], [read, "POST"], [estimate, "POST"], [preview, "POST"],
  ]);
});

it("issues once only after explicit review and confirmation, and shows the returned invoice without taking payment", async () => {
  const fetch = vi.spyOn(globalThis, "fetch");
  const requests: unknown[] = [];
  let release!: () => void;
  const waiting = new Promise<void>((resolve) => { release = resolve; });
  server.use(
    http.post(read, () => HttpResponse.json({ message: snapshot() })),
    http.post(preview, () => HttpResponse.json({ message: { ...previewSnapshot(), issue_review: issueReview } })),
    http.post(issue, async ({ request }) => {
      requests.push([await request.json(), request.headers.get("X-Clinic-Workspace"),
        request.headers.get("X-Clinic-Session-Epoch"), request.headers.get("X-Frappe-CSRF-Token")]);
      await waiting;
      return HttpResponse.json({ message: issued });
    }),
  );
  cashier();
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: openQueue }));
  await user.click(await screen.findByRole("button", { name: `Open handoff for ${number}` }));
  await user.click(await screen.findByRole("button", { name: "Preview invoice" }));
  try {
    await user.click(await screen.findByRole("button", { name: "Review and issue invoice" }));
    const review = screen.getByRole("region", { name: "Review invoice before issuing" });
    expect(review).toHaveTextContent(/APT-011.*139.10 THB.*does not take payment/);
    await user.click(within(review).getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("button", { name: "Confirm and issue invoice" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Review and issue invoice" }));
    expect(fetch.mock.calls.map(([url]) => url)).toEqual([NATIVE_BOOTSTRAP, queue, read, preview]);
    await user.dblClick(screen.getByRole("button", { name: "Confirm and issue invoice" }));
    await waitFor(() => expect(requests).toEqual([[{ appointment_number: number, issue_review: issueReview },
      "CAS", "native-epoch", "native-csrf"]]));
    expect(screen.queryByText(issued.invoice)).not.toBeInTheDocument();
  } finally {
    await act(async () => release());
  }
  expect(await screen.findByText(issued.invoice)).toBeVisible();
  expect(screen.getByText("No payment was taken.")).toBeVisible();
  expect(screen.queryByText("Unsaved invoice preview")).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Review and issue invoice" })).not.toBeInTheDocument();
  expect(fetch.mock.calls.map(([url]) => url)).toEqual([NATIVE_BOOTSTRAP, queue, read, preview, issue]);
});

it("reads issue status once with the exact confirmed body after an ambiguous issue", async () => {
  const fetch = vi.spyOn(globalThis, "fetch");
  const requests: unknown[] = [];
  server.use(
    http.post(read, () => HttpResponse.json({ message: snapshot() })),
    http.post(preview, () => HttpResponse.json({ message: { ...previewSnapshot(), issue_review: issueReview } })),
    http.post(issue, async ({ request }) => {
      requests.push(await request.json());
      return HttpResponse.json({ message: { code: "WRITE_UNCERTAIN" } }, { status: 409 });
    }),
    http.post(issueStatus, async ({ request }) => {
      requests.push([await request.json(), request.headers.get("X-Clinic-Workspace"),
        request.headers.get("X-Clinic-Session-Epoch"), request.headers.get("X-Frappe-CSRF-Token")]);
      return HttpResponse.json({ message: issued });
    }),
  );
  cashier();
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: openQueue }));
  await user.click(await screen.findByRole("button", { name: `Open handoff for ${number}` }));
  await user.click(await screen.findByRole("button", { name: "Preview invoice" }));
  await user.click(await screen.findByRole("button", { name: "Review and issue invoice" }));
  await user.click(screen.getByRole("button", { name: "Confirm and issue invoice" }));
  expect(await screen.findByText(issued.invoice)).toBeVisible();
  expect(screen.getByText("No payment was taken.")).toBeVisible();
  const body = { appointment_number: number, issue_review: issueReview };
  expect(requests).toEqual([body, [body, "CAS", "native-epoch", "native-csrf"]]);
  expect(fetch.mock.calls.map(([url, init]) => [url, init?.method ?? "GET"])).toEqual([
    [NATIVE_BOOTSTRAP, "GET"], [queue, "POST"], [read, "POST"], [preview, "POST"],
    [issue, "POST"], [issueStatus, "POST"],
  ]);
});

it.each([
  { reason: "lost response", reply: () => HttpResponse.error() },
  { reason: "service unavailable", reply: () => HttpResponse.json({ message: issued }, { status: 503 }) },
  { reason: "wrong appointment", reply: () => HttpResponse.json({ message: { ...issued, appointment_number: second } }) },
  { reason: "wrong total", reply: () => HttpResponse.json({ message: { ...issued, grand_total: "139.11" } }) },
  { reason: "wrong currency", reply: () => HttpResponse.json({ message: { ...issued, currency: "USD" } }) },
  { reason: "wrong state", reply: () => HttpResponse.json({ message: { ...issued, state: "ready" } }) },
  { reason: "blank invoice", reply: () => HttpResponse.json({ message: { ...issued, invoice: "  " } }) },
  { reason: "padded invoice", reply: () => HttpResponse.json({ message: { ...issued, invoice: " SINV-011 " } }) },
  { reason: "extra message field", reply: () => HttpResponse.json({ message: { ...issued, extra: "unexpected" } }) },
  { reason: "unavailable status", reply: () => HttpResponse.json({ message: { state: "unavailable" } }) },
])("does not show or retry an unconfirmed issue when status is also invalid ($reason)", async ({ reply }) => {
  const fetch = vi.spyOn(globalThis, "fetch");
  server.use(
    http.post(read, () => HttpResponse.json({ message: snapshot() })),
    http.post(preview, () => HttpResponse.json({ message: { ...previewSnapshot(), issue_review: issueReview } })),
    http.post(issue, reply),
    http.post(issueStatus, reply),
  );
  cashier();
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: openQueue }));
  await user.click(await screen.findByRole("button", { name: `Open handoff for ${number}` }));
  await user.click(await screen.findByRole("button", { name: "Preview invoice" }));
  await user.click(await screen.findByRole("button", { name: "Review and issue invoice" }));
  await user.click(screen.getByRole("button", { name: "Confirm and issue invoice" }));
  const notice = /Cannot confirm the issue result.*do not issue again/i;
  expect(await screen.findByText(notice)).toBeVisible();
  expect(screen.queryByText(issued.invoice)).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: `Open handoff for ${number}` }));
  expect(await screen.findByText(notice)).toBeVisible();
  expect(screen.queryByRole("button", { name: /Preview invoice|Confirm and issue invoice|Review and issue invoice/ })).not.toBeInTheDocument();
  expect(fetch.mock.calls.map(([url]) => url)).toEqual([NATIVE_BOOTSTRAP, queue, read, preview, issue, issueStatus, read]);
});

it.each(["A".repeat(64), `${issueReview}\n`, "a7"])("does not allow issuing with a malformed review reference", async (issue_review) => {
  server.use(
    http.post(read, () => HttpResponse.json({ message: snapshot() })),
    http.post(preview, () => HttpResponse.json({ message: { ...previewSnapshot(), issue_review } })),
  );
  cashier();
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: openQueue }));
  await user.click(await screen.findByRole("button", { name: `Open handoff for ${number}` }));
  await user.click(await screen.findByRole("button", { name: "Preview invoice" }));
  expect(await screen.findByText("Invoice preview unavailable.")).toBeVisible();
  expect(screen.queryByRole("button", { name: "Review and issue invoice" })).not.toBeInTheDocument();
});

it("reviews and confirms a mixed visit in Thai using the preview total", async () => {
  localStorage.setItem(LOCALE_KEY, "th");
  server.use(
    http.post(read, () => HttpResponse.json({ message: mixedSnapshot() })),
    http.post(preview, () => HttpResponse.json({ message: { ...previewMixedSnapshot(), issue_review: issueReview } })),
    http.post(issue, () => HttpResponse.json({ message: { ...issued, grand_total: "773.00" } })),
  );
  cashier();
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "โหลดรายการส่งต่อค่าบริการ" }));
  await user.click(await screen.findByRole("button", { name: `เปิดข้อมูลนัด ${number}` }));
  await user.click(await screen.findByRole("button", { name: "ดูตัวอย่างใบแจ้งหนี้" }));
  await user.click(await screen.findByRole("button", { name: "ทบทวนก่อนออกใบแจ้งหนี้" }));
  const review = screen.getByRole("region", { name: "ตรวจสอบก่อนออกใบแจ้งหนี้" });
  expect(within(review).getByRole("heading")).toHaveFocus();
  expect(review).toHaveTextContent(/APT-011.*773.00 บาท.*จะไม่รับชำระเงิน/);
  await user.click(within(review).getByRole("button", { name: "ยืนยันออกใบแจ้งหนี้" }));
  expect(await screen.findByText(issued.invoice)).toBeVisible();
});

it.each(["appointment", "session"].flatMap((scope) =>
  ["late issue success", "late issue failure", "late status success"].map((phase) => ({ scope, phase })),
))("ignores $phase after changing $scope", async ({ scope, phase }) => {
  const fetch = vi.spyOn(globalThis, "fetch");
  const failure = () => HttpResponse.json({ message: { code: "WRITE_UNCERTAIN" } }, { status: 409 });
  let requestPending = false;
  let release!: () => void;
  const waiting = new Promise<void>((resolve) => { release = resolve; });
  server.use(
    http.post(read, async ({ request }) => {
      const body = await request.json() as { appointment_number: string };
      return HttpResponse.json({ message: snapshot(body.appointment_number) });
    }),
    http.post(preview, () => HttpResponse.json({ message: { ...previewSnapshot(), issue_review: issueReview } })),
    http.post(issue, async () => {
      if (phase === "late status success") return failure();
      requestPending = true;
      await waiting;
      return phase === "late issue failure" ? failure() : HttpResponse.json({ message: issued });
    }),
    http.post(issueStatus, async () => {
      requestPending = true;
      await waiting;
      return HttpResponse.json({ message: issued });
    }),
  );
  cashier(focused, true);
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: openQueue }));
  await user.click(await screen.findByRole("button", { name: `Open handoff for ${number}` }));
  await user.click(await screen.findByRole("button", { name: "Preview invoice" }));
  await user.click(await screen.findByRole("button", { name: "Review and issue invoice" }));
  try {
    await user.click(screen.getByRole("button", { name: "Confirm and issue invoice" }));
    await waitFor(() => expect(requestPending).toBe(true));
    if (phase === "late status success") expect(screen.getByText("Checking whether the invoice was issued…")).toBeVisible();
    if (scope === "session") {
      server.use(http.get(NATIVE_BOOTSTRAP, () => HttpResponse.json({ message: {
        mode: "live", sessionEpoch: "replacement-epoch",
        user: { id: "native|cas", displayName: "Cashier", roles: ["CAS"] },
        capabilities: {}, csrfToken: "next-csrf",
      } })));
      await user.click(screen.getByRole("button", { name: "Refresh session" }));
      await waitFor(() => expect(screen.queryByRole("button", { name: `Open handoff for ${number}` })).not.toBeInTheDocument());
      await user.click(await screen.findByRole("button", { name: openQueue }));
    } else {
      await user.click(screen.getByRole("button", { name: `Open handoff for ${second}` }));
      expect(await screen.findByText("Complete Blood Count")).toBeVisible();
    }
  } finally {
    await act(async () => release());
  }
  expect(screen.queryByText(issued.invoice)).not.toBeInTheDocument();
  expect(fetch.mock.calls.filter(([url]) => url === issue)).toHaveLength(1);
  expect(fetch.mock.calls.filter(([url]) => url === issueStatus)).toHaveLength(phase === "late status success" ? 1 : 0);
  await user.click(await screen.findByRole("button", { name: `Open handoff for ${number}` }));
  expect(await screen.findByText(/do not issue again/i)).toBeVisible();
  expect(screen.queryByRole("button", { name: "Preview invoice" })).not.toBeInTheDocument();
});

it("does not request status after a denied issue", async () => {
  const fetch = vi.spyOn(globalThis, "fetch");
  server.use(
    http.post(read, () => HttpResponse.json({ message: snapshot() })),
    http.post(preview, () => HttpResponse.json({ message: { ...previewSnapshot(), issue_review: issueReview } })),
    http.post(issue, () => new HttpResponse(null, { status: 401 })),
  );
  cashier();
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: openQueue }));
  await user.click(await screen.findByRole("button", { name: `Open handoff for ${number}` }));
  await user.click(await screen.findByRole("button", { name: "Preview invoice" }));
  await user.click(await screen.findByRole("button", { name: "Review and issue invoice" }));
  await user.click(screen.getByRole("button", { name: "Confirm and issue invoice" }));
  expect(await screen.findByText(/cannot confirm the issue result/i)).toBeVisible();
  expect(fetch.mock.calls.map(([url]) => url)).toEqual([NATIVE_BOOTSTRAP, queue, read, preview, issue]);
});

it("labels the native draft and its total in Thai without replacing the handoff status", async () => {
  localStorage.setItem(LOCALE_KEY, "th");
  server.use(
    http.post(read, () => HttpResponse.json({ message: snapshot() })),
    http.post(preview, () => HttpResponse.json({ message: previewSnapshot() })),
  );
  cashier();
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "โหลดรายการส่งต่อค่าบริการ" }));
  await user.click(await screen.findByRole("button", { name: `เปิดข้อมูลนัด ${number}` }));
  await user.click(await screen.findByRole("button", { name: "ดูตัวอย่างใบแจ้งหนี้" }));
  const result = await screen.findByRole("region", { name: "ตัวอย่างใบแจ้งหนี้ที่ยังไม่ได้บันทึก" });
  expect(within(result).getByText("ยอดรวมในตัวอย่างใบแจ้งหนี้")).toBeVisible();
  expect(within(result).getByText(/ยังไม่ได้ตรวจสอบขั้นสุดท้าย/)).toBeVisible();
  expect(within(result).getByText(/ยังไม่ได้ออกใบแจ้งหนี้.*ไม่ใช่ยอดที่ต้องชำระ.*ยังไม่ได้รับชำระเงิน/)).toBeVisible();
  expect(screen.getByText("รอดำเนินการ")).toBeVisible();
});

it.each(pricingActions.flatMap((pricing) => [200, 403, 503].map((status) => ({ ...pricing, status }))))(
  "clears $action results on a new request, does not retry, and bounds failures ($status)",
  async ({ path, action, title, total, unavailable, reply, status }) => {
    let calls = 0;
    server.use(
      http.post(read, () => HttpResponse.json({ message: snapshot() })),
      http.post(path, () => HttpResponse.json({
        message: ++calls === 1 ? reply() : { state: "unavailable" },
      }, { status: calls === 1 ? 200 : status })),
    );
    cashier();
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: openQueue }));
    await user.click(await screen.findByRole("button", { name: `Open handoff for ${number}` }));
    await user.click(await screen.findByRole("button", { name: action }));
    expect(await screen.findByText(title)).toBeVisible();
    await user.click(screen.getByRole("button", { name: action }));
    expect(await screen.findByText(status === 403 ? "Handoff access not permitted." : unavailable)).toBeVisible();
    expect(screen.queryByText(title)).toBeNull();
    expect(screen.queryByText(total, { exact: false })).toBeNull();
    expect(screen.queryByText("Complete Blood Count") === null).toBe(status === 403);
    expect(calls).toBe(2);
  },
);

it.each(pricingActions.flatMap((pricing) => ["appointment", "queue", "account"].map((scope) => ({ ...pricing, scope }))))(
  "aborts and ignores $action after changing $scope", async ({ path, action, title, total, reply, scope }) => {
    let signal: AbortSignal | undefined;
    let release!: () => void;
    const waiting = new Promise<void>((resolve) => { release = resolve; });
    server.use(
      http.post(read, async ({ request }) => {
        const { appointment_number } = await request.json() as { appointment_number: string };
        return HttpResponse.json({ message: snapshot(appointment_number) });
      }),
      http.post(path, async ({ request }) => {
        signal = request.signal;
        await waiting;
        return HttpResponse.json({ message: reply() });
      }),
    );
    cashier(focused, scope === "account");
    const user = userEvent.setup();
    try {
      await user.click(await screen.findByRole("button", { name: openQueue }));
      await user.click(await screen.findByRole("button", { name: `Open handoff for ${number}` }));
      await user.click(await screen.findByRole("button", { name: action }));
      await waitFor(() => expect(signal).toBeDefined());
      if (scope === "account") {
        server.use(http.get(NATIVE_BOOTSTRAP, () => HttpResponse.json({ message: {
          mode: "live", sessionEpoch: "next-cashier",
          user: { id: "native|next-cas", displayName: "Next Cashier", roles: ["CAS"] },
          capabilities: {}, csrfToken: "next-csrf",
        } })));
        await user.click(screen.getByRole("button", { name: "Refresh session" }));
      } else {
        await user.click(screen.getByRole("button", { name: scope === "queue" ? openQueue : `Open handoff for ${second}` }));
      }
      await waitFor(() => expect(signal?.aborted).toBe(true));
    } finally {
      await act(async () => release());
    }
    expect(screen.queryByText(title)).toBeNull();
    expect(screen.queryByText(total, { exact: false })).toBeNull();
  },
);

it("does not render lookup or send finance calls for a non-Cashier session", async () => {
  const fetch = vi.spyOn(globalThis, "fetch");
  server.use(http.get(NATIVE_BOOTSTRAP, () => nativeSession("DOC", {})));
  cashier();
  expect(await screen.findByText("Handoff access not permitted.")).toBeVisible();
  expect(screen.queryByRole("textbox")).toBeNull();
  expect(screen.queryByRole("button", { name: openQueue })).toBeNull();
  expect(fetch.mock.calls.map(([url]) => url)).toEqual([NATIVE_BOOTSTRAP]);
});

it.each([
  [200, queueReply([]), "No handoffs are available in this queue."],
  [200, queueReply([], true), "Could not load the billing queue."],
  [200, { ...queueReply([]), items: [{ appointment_number: number, user: "PRIVATE" }] }, "Could not load the billing queue."],
  [403, { detail: "PRIVATE" }, "Handoff access not permitted."],
  [503, { detail: "PRIVATE" }, "Could not load the billing queue."],
] as const)("handles empty, bounded, malformed or denied queue responses without record leakage (%s)", async (status, message, notice) => {
  server.use(http.post(queue, () => HttpResponse.json({ message }, { status })));
  cashier();
  await userEvent.click(await screen.findByRole("button", { name: openQueue }));
  expect(await screen.findByText(notice, { exact: false })).toBeVisible();
  expect(screen.queryByText("PRIVATE")).toBeNull();
  expect(screen.queryByRole("table")).toBeNull();
});

it("warns when the queue is truncated and still permits explicit selection", async () => {
  server.use(http.post(queue, () => HttpResponse.json({
    message: queueReply(Array.from({ length: 50 }, (_, index) => `APT-LIMIT-${index}`), true),
  })));
  cashier();
  await userEvent.click(await screen.findByRole("button", { name: openQueue }));
  expect(await screen.findByText("Showing 50 appointments. More handoffs are available in this queue.")).toBeVisible();
  expect(screen.getByRole("button", { name: "Open handoff for APT-LIMIT-49" })).toBeVisible();
});

it.each([
  [200, { state: "unavailable" }, "No handoff is available for this lookup."],
  [403, { state: "denied", detail: "PRIVATE" }, "Handoff access not permitted."],
  [503, { detail: "PRIVATE" }, "Could not load the handoff."],
  [200, snapshot("APT-999", "PRIVATE"), "Could not load the handoff."],
  [200, { ...snapshot(number, "PRIVATE"), patient: "SECRET" }, "Could not load the handoff."],
] as const)("keeps lookup outcome %s private and does not expose unverified facts", async (status, message, notice) => {
  server.use(http.post(read, () => HttpResponse.json({ message }, { status })));
  cashier();
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: openQueue }));
  await user.click(await screen.findByRole("button", { name: `Open handoff for ${number}` }));
  expect(await screen.findByText(notice)).toBeVisible();
  expect(screen.queryByText(/PRIVATE|SECRET/)).toBeNull();
  expect(screen.queryByRole("table", { name: "Billing source snapshot" })).toBeNull();
});

it.each([
  ["service-only Lab quantity of 2", [{ ...snapshot().rows[0], quantity: 2 }]],
  ["service-only Lab quantity of 1.5", [{ ...snapshot().rows[0], quantity: 1.5 }]],
  ["mixed consultation quantity of 2", [{ ...consultationRow, quantity: 2 }, medicationRow]],
  ["mixed Lab quantity of 0", [consultationRow, medicationRow, { ...snapshot().rows[0], quantity: 0 }]],
  ["mixed Lab quantity over the safe bound", [consultationRow, medicationRow, { ...snapshot().rows[0], quantity: 9007199254740992 }]],
  ["mixed known Lab with null quantity", [consultationRow, medicationRow, { ...snapshot().rows[0], quantity: null }]],
  ["missing consultation", [medicationRow]],
  ["duplicate consultation", [consultationRow, consultationRow, medicationRow]],
  ["missing stock unit", [consultationRow, { ...medicationRow, stock_uom: undefined }]],
  ["unsafe stock unit", [consultationRow, { ...medicationRow, stock_uom: "Pack<script>" }]],
  ["unsafe catalogue label", [consultationRow, { ...medicationRow, service_display: "Name\u200B" }]],
  ["zero quantity", [consultationRow, { ...medicationRow, quantity: 0 }]],
  ["fractional quantity", [consultationRow, { ...medicationRow, quantity: 1.5 }]],
  ["unsafe quantity", [consultationRow, { ...medicationRow, quantity: 9007199254740992 }]],
  ["non-Pending status", [consultationRow, { ...medicationRow, billing_status_at_snapshot: "Invoiced" }]],
  ["unknown medication", [consultationRow, { ...medicationRow, state: "unknown" }]],
  ["extra medication field", [consultationRow, { ...medicationRow, instructions: "PRIVATE" }]],
] as const)("rejects %s in both read and queue", async (_case, rows) => {
  server.use(http.post(read, () => HttpResponse.json({ message: { ...snapshot(), rows } })));
  cashier();
  const user = userEvent.setup();
  const load = await screen.findByRole("button", { name: openQueue });
  await user.click(load);
  await user.click(await screen.findByRole("button", { name: `Open handoff for ${number}` }));
  expect(await screen.findByText("Could not load the handoff.")).toBeVisible();
  expect(screen.queryByRole("table", { name: "Billing source snapshot" })).toBeNull();

  server.use(http.post(queue, () => HttpResponse.json({ message: {
    ...queueReply([]), items: [{ appointment_number: number, rows }],
  } })));
  await user.click(load);
  expect(await screen.findByText("Could not load the billing queue. Try loading it again.")).toBeVisible();
  expect(screen.queryByRole("table")).toBeNull();
  expect(screen.queryByText(/Paracetamol|PRIVATE/)).toBeNull();
});

it("clears a stale handoff while switching appointment numbers", async () => {
  let finish!: () => void;
  const waiting = new Promise<void>((resolve) => { finish = resolve; });
  let oldSignal: AbortSignal | undefined;
  server.use(http.post(read, async ({ request }) => {
    const { appointment_number } = await request.json() as { appointment_number: string };
    if (appointment_number === number) {
      oldSignal = request.signal;
      await waiting;
      return HttpResponse.json({ message: snapshot(number, "Stale Lab") });
    }
    return HttpResponse.json({ message: snapshot(appointment_number, "New Lab") });
  }));
  cashier();
  const user = userEvent.setup();
  try {
    await user.click(await screen.findByRole("button", { name: openQueue }));
    await user.click(await screen.findByRole("button", { name: `Open handoff for ${number}` }));
    await waitFor(() => expect(oldSignal).toBeDefined());
    await user.click(screen.getByRole("button", { name: `Open handoff for ${second}` }));
    expect(await screen.findByText("New Lab")).toBeVisible();
    expect(oldSignal?.aborted).toBe(true);
  } finally {
    await act(async () => finish());
  }
  expect(screen.queryByText("Stale Lab")).toBeNull();
});

it.each([401, 403])("clears all previously listed appointments when selected read returns %s", async (status) => {
  server.use(http.post(read, () => HttpResponse.json({ message: "PRIVATE" }, { status })));
  cashier();
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: openQueue }));
  const first = await screen.findByRole("button", { name: `Open handoff for ${number}` });
  expect(screen.getByRole("button", { name: `Open handoff for ${second}` })).toBeVisible();
  await user.click(first);
  expect(await screen.findByText("Handoff access not permitted.")).toBeVisible();
  expect(screen.queryByRole("table", { name: "Appointments with handoffs" })).toBeNull();
  expect(screen.queryByRole("region", { name: "Handoff snapshot" })).toBeNull();
  expect(screen.queryByText(number)).toBeNull();
  expect(screen.queryByText(second)).toBeNull();
  expect(screen.queryByText("PRIVATE")).toBeNull();
});

it("clears the queue and aborts a pending snapshot when another Cashier signs in", async () => {
  let finish!: () => void;
  const waiting = new Promise<void>((resolve) => { finish = resolve; });
  let oldSignal: AbortSignal | undefined;
  server.use(http.post(read, async ({ request }) => {
    oldSignal = request.signal;
    await waiting;
    return HttpResponse.json({ message: snapshot(number, "Prior Session Lab") });
  }));
  cashier(focused, true);
  const user = userEvent.setup();
  try {
    await user.click(await screen.findByRole("button", { name: openQueue }));
    await user.click(await screen.findByRole("button", { name: `Open handoff for ${number}` }));
    await waitFor(() => expect(oldSignal).toBeDefined());
    server.use(http.get(NATIVE_BOOTSTRAP, () => HttpResponse.json({ message: {
      mode: "live", sessionEpoch: "next-epoch",
      user: { id: "native|next-cas", displayName: "Next Cashier", roles: ["CAS"] },
      capabilities: {}, csrfToken: "next-token",
    } })));
    await user.click(screen.getByRole("button", { name: "Refresh session" }));
    await waitFor(() => expect(oldSignal?.aborted).toBe(true));
  } finally {
    await act(async () => finish());
  }
  expect(screen.queryByRole("button", { name: `Open handoff for ${number}` })).toBeNull();
  expect(screen.queryByText("Prior Session Lab")).toBeNull();
});

it.each([
  {
    locale: "en", action: "Publish billing handoff", queued: "Handoff published to the company billing queue.",
    explanation: "Publishing shares the current consultation, lab, medication and submitted procedure orders with authorized cashiers in the company. It does not issue an invoice or change the encounter.",
  },
  {
    locale: "th", action: "ส่งเข้าคิวค่าบริการ", queued: "ส่งข้อมูลเข้าคิวค่าบริการของบริษัทแล้ว",
    explanation: "การส่งต่อจะแชร์ข้อมูลค่าตรวจ รายการแล็บ รายการยา และคำขอหัตถการที่ส่งแล้วให้แคชเชียร์ที่มีสิทธิ์ในบริษัท โดยไม่ออกใบแจ้งหนี้หรือแก้ไขบันทึกการตรวจ",
  },
])("publishes only after deliberate Doctor action and explains the invoice boundary in $locale", async ({ locale, action, queued, explanation }) => {
  localStorage.setItem(LOCALE_KEY, locale);
  const fetch = vi.spyOn(globalThis, "fetch");
  const requests: unknown[] = [];
  server.use(http.post(publish, async ({ request }) => {
    requests.push([await request.json(), request.headers.get("X-Clinic-Workspace"),
      request.headers.get("X-Frappe-CSRF-Token")]);
    return HttpResponse.json({ message: { appointment_number: number, state: "published", outcome: "created" } });
  }));
  doctor();
  const user = userEvent.setup();
  const publishButton = await screen.findByRole("button", { name: action });
  expect(screen.getByText(explanation)).toBeVisible();
  expect(screen.queryByRole("textbox")).toBeNull();
  expect(requests).toEqual([]);
  await user.click(publishButton);
  expect(await screen.findByText(queued, { selector: '[role="status"]' })).toBeVisible();
  expect(screen.getByText(number)).toBeVisible();
  expect(requests).toEqual([[{ appointment_number: number }, "DOC", "native-csrf"]]);
  expect(fetch.mock.calls.map(([url, init]) => [url, init?.method ?? "GET"])).toEqual([
    [NATIVE_BOOTSTRAP, "GET"], [publish, "POST"],
  ]);
});

it("locks uncertain Doctor publish across remount and never persists the number or recipient in plain text", async () => {
  let publishes = 0;
  server.use(http.post(publish, () => {
    publishes++;
    return HttpResponse.json({ message: { secret: "PRIVATE" } }, { status: 403 });
  }));
  const first = doctor();
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "Publish billing handoff" }));
  expect(await screen.findByText(/check the company billing queue/i)).toBeVisible();
  expect(screen.queryByText("PRIVATE")).toBeNull();
  expect(screen.queryByRole("button", { name: "Publish billing handoff" })).toBeNull();
  expect(JSON.stringify(sessionStorage)).not.toMatch(/APT-011|cashier@example\.test/);
  first.unmount();
  doctor();
  expect(await screen.findByText(/check the company billing queue/i)).toBeVisible();
  expect(screen.queryByRole("button", { name: "Publish billing handoff" })).toBeNull();
  expect(publishes).toBe(1);
});
