import { act, fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { ROUTES } from "../../app/routes";
import { LOCALE_KEY } from "../../i18n/locale-storage";
import { LocaleProvider } from "../../i18n/LocaleProvider";
import { server } from "../../test/msw/server";
import { NATIVE_BOOTSTRAP } from "../../test/network-spy";
import { renderWithDataRouter } from "../../test/render";
import * as nativeSession from "../../transport/native/session";
import { PaymentEvidence, PaymentEvidenceScope } from "./PaymentEvidence";
import { PaymentsPage } from "./PaymentsPage";

const invoices = ["INV-EVIDENCE-1", "INV-EVIDENCE-2"] as const;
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

function holdSlipUpload() {
  const response = deferred();
  const fetchNative = globalThis.fetch;
  const upload = vi.fn(async (_init?: RequestInit) => {
    await response.promise;
    return Response.json({ message: { state: "attached", kind: "slip" } });
  });
  // Keep the real transport's multipart request pending at fetch. Node's
  // Undici can reject forwarded jsdom FormData before an MSW handler replies.
  vi.spyOn(globalThis, "fetch").mockImplementation((request, init) =>
    request === attachPath ? upload(init) : fetchNative(request, init));
  return {
    response,
    signal: () => {
      expect(upload).toHaveBeenCalledTimes(1);
      const init = upload.mock.calls[0]?.[0];
      expect(init?.method).toBe("POST");
      const body = init?.body as FormData;
      expect(body.get("payment")).toBe(paymentId(invoices[0]));
      expect(body.get("invoice")).toBe(invoices[0]);
      expect(body.get("kind")).toBe("slip");
      expect(init?.signal?.aborted).toBe(false);
      return init?.signal;
    },
  };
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
  nativeSession.clearNativeCsrfToken();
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

it("restores only tracked upload status, not an unsubmitted file from a previous panel", async () => {
  vi.spyOn(nativeSession, "nativeCsrfToken").mockReturnValue("csrf");
  const request = vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(new Response(null, { status: 500 }));
  const sessionUser = {};
  const panelFor = (invoice?: string) => (
    <LocaleProvider initial="en">
      <PaymentEvidenceScope sessionUser={sessionUser} authGeneration={1}>
        {invoice && <PaymentEvidence key={invoice} payment="PE-1" invoice={invoice} />}
      </PaymentEvidenceScope>
    </LocaleProvider>
  );
  const view = render(panelFor("INV-1"));
  pick("photo");
  expect(attachPhoto()).toBeEnabled();
  pick("slip");
  await userEvent.click(attachSlip());
  expect(await slip().findByRole("alert")).toHaveTextContent(/could not confirm/i);
  view.rerender(panelFor("INV-2"));
  expect(slip().queryByRole("alert")).toBeNull();
  expect(slip().getByRole("button", { name: "Choose transfer slip" })).toBeEnabled();
  view.rerender(panelFor("INV-1"));
  expect(slip().getByRole("alert")).toHaveTextContent(/could not confirm/i);
  expect(slip().getByRole("button", { name: "Choose transfer slip" })).toBeDisabled();
  expect(photo().getByRole("button", { name: "Choose payment photo" })).toBeEnabled();
  expect(attachPhoto()).toBeDisabled();
  expect(request).toHaveBeenCalledTimes(1);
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
  const upload = holdSlipUpload();
  setup();
  await confirmAndVerify();
  pick("slip");
  pick("photo");
  await userEvent.click(attachSlip());
  expect(slip().getByRole("status")).toHaveTextContent("Attaching…");
  const signal = upload.signal();
  await select(1);
  expect(signal?.aborted).toBe(true);
  expect(screen.queryByRole("region", { name: evidenceName })).toBeNull();
  await userEvent.click(confirm());
  await screen.findByRole("link", { name: receiptName });
  await act(async () => { upload.response.release(); });
  expect(attachSlip()).toBeDisabled();
  expect(attachPhoto()).toBeDisabled();
  expect(panel().queryByText("Attached.")).toBeNull();
});

it("clears unsent images and keeps a canceled upload locked when the tab is hidden", async () => {
  const visibility = vi.spyOn(document, "visibilityState", "get").mockReturnValue("visible");
  const upload = holdSlipUpload();
  setup();
  await confirmAndVerify();
  pick("slip");
  pick("photo");
  await userEvent.click(attachSlip());
  expect(slip().getByRole("status")).toHaveTextContent("Attaching…");
  const signal = upload.signal();
  visibility.mockReturnValue("hidden");
  fireEvent(document, new Event("visibilitychange"));
  expect(signal?.aborted).toBe(true);
  visibility.mockReturnValue("visible");
  fireEvent(document, new Event("visibilitychange"));
  await act(async () => { upload.response.release(); });
  expect(attachSlip()).toBeDisabled();
  expect(attachPhoto()).toBeDisabled();
  expect(slip().getByRole("alert")).toHaveTextContent("Could not confirm attachment.");
  expect(screen.getByRole("link", { name: receiptName })).toBeVisible();
});
