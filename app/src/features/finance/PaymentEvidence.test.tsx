import { act, fireEvent, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { ROUTES } from "../../app/routes";
import { LOCALE_KEY } from "../../i18n/locale-storage";
import { server } from "../../test/msw/server";
import { NATIVE_BOOTSTRAP } from "../../test/network-spy";
import { renderWithDataRouter } from "../../test/render";
import { clearNativeCsrfToken } from "../../transport/native/session";
import { PaymentsPage } from "./PaymentsPage";

const invoices = ["INV-EVIDENCE-1", "INV-EVIDENCE-2"];
const salesInvoice = "/api/resource/Sales%20Invoice";
const attachPath = "/api/method/clinic_ui.api.payment_evidence.attach";
const evidenceName = "Payment images (optional)";
const receiptName = "Open receipt (new tab)";
const paymentId = (invoice: string) => `PE-${invoice}`;
const confirm = () => screen.getByRole("button", { name: "Confirm full payment" });
const panel = () => within(screen.getByRole("region", { name: evidenceName }));
const slip = () => within(panel().getByRole("group", { name: "Transfer slip" }));
const photo = () => within(panel().getByRole("group", { name: "Payment photo" }));
const attachSlip = () => slip().getByRole("button", { name: "Attach transfer slip" });
const attachPhoto = () => photo().getByRole("button", { name: "Attach payment photo" });
const input = (kind: "slip" | "photo") =>
  kind === "slip" ? slip().getByLabelText("Choose transfer slip") : photo().getByLabelText("Choose payment photo");
const image = () => new File(["image contents"], "private-patient-name.png", { type: "image/png" });
const pick = (kind: "slip" | "photo", file = image()) => fireEvent.change(input(kind), { target: { files: [file] } });

function invoiceRow(name: string) {
  return {
    name, docstatus: 1, status: "Unpaid", customer: "CUSTOMER-1", company: "Clinic",
    posting_date: "2026-12-21", currency: "THB", total: 100, discount_amount: 0,
    net_total: 100, total_taxes_and_charges: 0, grand_total: 100, outstanding_amount: 100,
    items: [{ item_name: "Consultation", qty: 1, uom: "Nos", rate: 100, amount: 100, net_amount: 100 }],
    taxes: [],
  };
}

function deferred() {
  let release!: () => void;
  const promise = new Promise<void>((resolve) => { release = resolve; });
  return { promise, release };
}

function setup({ receiptWait = Promise.resolve(), validReceipt = true } = {}) {
  const payments: string[] = [];
  server.use(
    http.get(NATIVE_BOOTSTRAP, () => HttpResponse.json({
      message: {
        mode: "live", sessionEpoch: "native-epoch",
        user: { id: "native|cas", displayName: "Native CAS", roles: ["CAS"] },
        capabilities: { "write.payment.receive": "enabled" },
        csrfToken: "native-csrf",
        paymentSettlement: "full_balance_v1",
      },
    })),
    http.get(salesInvoice, () => HttpResponse.json({ data: invoices.map(invoiceRow) })),
    ...invoices.flatMap((invoice) => [
      http.get(`${salesInvoice}/${invoice}`, () => HttpResponse.json({ data: invoiceRow(invoice) })),
      http.get(`/api/resource/Payment%20Entry/${paymentId(invoice)}`, async () => {
        await receiptWait;
        return HttpResponse.json({ data: {
          name: validReceipt ? paymentId(invoice) : "PE-mismatched",
          docstatus: 1, payment_type: "Receive", mode_of_payment: "Cash",
          party_type: "Customer", party: "CUSTOMER-1", company: "Clinic",
          paid_from_account_currency: "THB", paid_to_account_currency: "THB",
          paid_amount: 100, received_amount: 100,
          references: [{ reference_doctype: "Sales Invoice", reference_name: invoice, allocated_amount: 100 }],
        } });
      }),
    ]),
    http.post("/api/method/clinic_ui.api.finance_write.receive_payment", async ({ request }) => {
      const { invoice } = await request.json() as { invoice: string };
      payments.push(invoice);
      return HttpResponse.json({ message: { payment: paymentId(invoice), invoice, status: "received", outstanding: 0 } });
    }),
  );
  renderWithDataRouter(
    [{ path: ROUTES.payments, element: <PaymentsPage /> }],
    { initialEntries: [ROUTES.payments], role: "CAS" },
  );
  return payments;
}

async function select(index = 0) {
  await userEvent.click(await screen.findByRole("button", { name: `Select ${invoices[index]}` }));
}

async function confirmAndVerify(index = 0) {
  await select(index);
  await userEvent.click(confirm());
  return screen.findByRole("link", { name: receiptName });
}

beforeEach(() => {
  localStorage.setItem(LOCALE_KEY, "en");
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
});

afterEach(() => {
  vi.unstubAllEnvs();
  vi.restoreAllMocks();
  clearNativeCsrfToken();
  localStorage.removeItem(LOCALE_KEY);
  localStorage.removeItem("clinic.finance-write.pending.payment_receive");
  sessionStorage.removeItem("clinic.workspace");
});

it.each([true, false])("reveals optional images only after a matching receipt (%s)", async (validReceipt) => {
  const receipt = deferred();
  setup({ receiptWait: receipt.promise, validReceipt });
  await select();
  const currentPanel = () => screen.queryByRole("region", { name: evidenceName });
  expect(currentPanel()).toBeNull();
  await userEvent.click(confirm());
  await screen.findByText("Checking receipt…");
  expect(currentPanel()).toBeNull();
  receipt.release();
  if (!validReceipt) {
    await screen.findByText("Receipt unavailable.");
    expect(currentPanel()).toBeNull();
    return;
  }
  await screen.findByRole("link", { name: receiptName });
  expect(currentPanel()).not.toBeNull();
  expect(currentPanel()?.closest("form")).toBeNull();
  expect(input("slip")).not.toBeRequired();
  expect(input("photo")).not.toBeRequired();
  expect(attachSlip()).toBeDisabled();
  expect(attachPhoto()).toBeDisabled();
});

it("only posts explicitly, once per kind, with neither kind required", async () => {
  const calls: unknown[] = [];
  const fetchNative = globalThis.fetch;
  // Inspect the real multipart body before MSW/Undici consume jsdom's file stream.
  vi.spyOn(globalThis, "fetch").mockImplementation((request, init) => {
    if (request !== attachPath) return fetchNative(request, init);
    const data = init?.body as FormData;
    const kind = data.get("kind");
    calls.push([data.get("payment"), data.get("invoice"), kind]);
    return Promise.resolve(Response.json({ message: { state: "attached", kind } }));
  });
  const payments = setup();
  await confirmAndVerify();
  const file = image();
  pick("slip", file);
  expect(confirm()).toBeDisabled();
  expect(attachSlip()).toBeEnabled();
  expect(attachPhoto()).toBeDisabled();
  expect(document.body).not.toHaveTextContent(file.name);
  await userEvent.click(slip().getByRole("button", { name: "Clear selection" }));
  expect(attachSlip()).toBeDisabled();
  pick("slip", file);
  expect(calls).toEqual([]);
  await userEvent.click(attachSlip());
  await slip().findByText("Attached.");
  expect(attachSlip()).toBeDisabled();
  pick("photo");
  await userEvent.click(attachPhoto());
  await photo().findByText("Attached.");
  expect(attachPhoto()).toBeDisabled();
  expect(calls).toEqual([
    ["PE-INV-EVIDENCE-1", "INV-EVIDENCE-1", "slip"],
    ["PE-INV-EVIDENCE-1", "INV-EVIDENCE-1", "photo"],
  ]);
  expect(payments).toEqual(["INV-EVIDENCE-1"]);
});

it.each([
  ["non-image", new File(["data"], "invalid.gif", { type: "image/gif" })],
  ["oversized image", new File([new Uint8Array(5 * 1024 * 1024 + 1)], "large.png", { type: "image/png" })],
  ["empty image", new File([], "empty.jpg", { type: "image/jpeg" })],
])("blocks an invalid upload (%s) without affecting the other image", async (_label, invalidFile) => {
  setup();
  await confirmAndVerify();
  pick("slip");
  pick("slip", invalidFile);
  expect(slip().getByRole("alert")).toHaveTextContent("Choose a JPEG or PNG image up to 5 MiB.");
  expect(attachSlip()).toBeDisabled();
  pick("photo");
  expect(attachPhoto()).toBeEnabled();
});

it("keeps payment and receipt intact after an uncertain upload", async () => {
  let uploads = 0;
  const response = deferred();
  server.use(http.post(attachPath, async () => {
    uploads++;
    await response.promise;
    return HttpResponse.json({ exception: "private native error" }, { status: 500 });
  }));
  const payments = setup();
  const receipt = await confirmAndVerify();
  const href = receipt.getAttribute("href");
  pick("slip");
  pick("photo");
  const submit = attachSlip();
  await userEvent.click(submit);
  expect(submit).toBeDisabled();
  expect(attachPhoto()).toBeEnabled();
  response.release();
  expect(await slip().findByRole("alert")).toHaveTextContent("Could not confirm attachment. Payment is already recorded.");
  expect(document.body).not.toHaveTextContent("private native error");
  expect(screen.getByRole("link", { name: receiptName })).toHaveAttribute("href", href);
  expect(confirm()).toBeDisabled();
  await userEvent.click(submit);
  expect(uploads).toBe(1);
  expect(payments).toEqual(["INV-EVIDENCE-1"]);
});

it("discards selected files and ignores an old completion when switching invoices", async () => {
  const fetcher = vi.spyOn(globalThis, "fetch");
  const response = deferred();
  const started = deferred();
  server.use(http.post(attachPath, async () => {
    started.release();
    await response.promise;
    return HttpResponse.json({ message: { state: "attached", kind: "slip" } });
  }));
  setup();
  await confirmAndVerify();
  pick("slip");
  pick("photo");
  await userEvent.click(attachSlip());
  await started.promise;
  const signal = fetcher.mock.calls.find(([url]) => url === attachPath)?.[1]?.signal;
  expect(signal?.aborted).toBe(false);
  await select(1);
  expect(signal?.aborted).toBe(true);
  expect(screen.queryByRole("region", { name: evidenceName })).toBeNull();
  await userEvent.click(confirm());
  await screen.findByRole("link", { name: receiptName });
  await act(async () => { response.release(); });
  expect(attachSlip()).toBeDisabled();
  expect(attachPhoto()).toBeDisabled();
  expect(panel().queryByText("Attached.")).toBeNull();
});

it("clears unsent images and keeps a canceled upload locked when the tab is hidden", async () => {
  const fetcher = vi.spyOn(globalThis, "fetch");
  const visibility = vi.spyOn(document, "visibilityState", "get").mockReturnValue("visible");
  const response = deferred();
  const started = deferred();
  server.use(http.post(attachPath, async () => {
    started.release();
    await response.promise;
    return HttpResponse.json({ message: { state: "attached", kind: "slip" } });
  }));
  setup();
  await confirmAndVerify();
  pick("slip");
  pick("photo");
  await userEvent.click(attachSlip());
  await started.promise;
  const signal = fetcher.mock.calls.find(([url]) => url === attachPath)?.[1]?.signal;
  visibility.mockReturnValue("hidden");
  fireEvent(document, new Event("visibilitychange"));
  expect(signal?.aborted).toBe(true);
  visibility.mockReturnValue("visible");
  fireEvent(document, new Event("visibilitychange"));
  await act(async () => { response.release(); });
  expect(attachSlip()).toBeDisabled();
  expect(attachPhoto()).toBeDisabled();
  expect(slip().getByRole("alert")).toHaveTextContent("Could not confirm attachment.");
  expect(screen.getByRole("link", { name: receiptName })).toBeVisible();
});
