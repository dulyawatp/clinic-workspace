import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { Link } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { ROUTES } from "../../app/routes";
import { useSession } from "../../app/SessionProvider";
import { LOCALE_KEY } from "../../i18n/locale-storage";
import { server } from "../../test/msw/server";
import { NATIVE_BOOTSTRAP, nativeSession } from "../../test/network-spy";
import { renderWithDataRouter } from "../../test/render";
import * as financeWrite from "../../transport/native/finance-write";
import { PayableInvoiceReadError as ReadError } from "../../transport/native/payable-invoice";
import { clearNativeCsrfToken } from "../../transport/native/session";
import { PaymentsPage } from "./PaymentsPage";
import { postedInvoicePaymentLink } from "./posted-invoice-payment";

const { list } = vi.hoisted(() => ({ list: vi.fn() }));

const SALES_INVOICE = "/api/resource/Sales%20Invoice";
const SEARCH_INVOICE = "/api/method/clinic_ui.api.payable_invoice.search";
const RECEIVE = "/api/method/clinic_ui.api.finance_write.receive_payment";
const TRANSFER_OPTIONS = "/api/method/clinic_ui.api.payment_settings.transfer_options";
const ACK = "/api/method/clinic_ui.api.finance_write.ack";
const PAYMENT_LOCK = "clinic.finance-write.pending.payment_receive";
const PAYMENT_ID = "PE-TEST-1";
const PAYMENT_ENTRY = `/api/resource/Payment%20Entry/${PAYMENT_ID}`;
const RECEIPT_NAME = "Open receipt (new tab)";
const HISTORY = "/api/method/clinic_ui.api.payment_receipt.history";
const EVIDENCE = "/api/method/clinic_ui.api.payment_evidence.attach";
const HISTORY_PAYMENT = "PE-PRIOR-SHIFT";
const HISTORY_INVOICE = "INV-PRIOR-SHIFT";
const historyRow = {
  payment: HISTORY_PAYMENT, invoice: HISTORY_INVOICE, posting_date: "2026-12-26",
  customer: "Prior shift billing customer", mode: "Cash", amount: 150, currency: "THB", can_attach: true,
};
const otherHistoryRow = {
  ...historyRow, payment: "PE-OTHER", invoice: "INV-OTHER", customer: "Other billing customer", can_attach: false,
};
const history = () => within(screen.getByRole("region", { name: "Receipt history" }));
const historyEvidence = () => within(screen.getByRole("region", { name: "Payment images (optional)" }));
const searchHistory = () => history().getByRole("button", { name: "Search receipts" });
const selectReceipt = (id: string) => history().findByRole("button", { name: `Select receipt ${id}` });
const historyPage = (items = [historyRow, otherHistoryRow], has_more = false) =>
  HttpResponse.json({ message: { items, has_more } });

vi.mock("../../transport/native/payable-invoice", async (importOriginal) => ({
  ...await importOriginal<typeof import("../../transport/native/payable-invoice")>(),
  listNativePayableInvoices: list,
}));

const thb = {
  id: "ACC-SINV-2026-00143",
  customer: "CUST-00814",
  customerName: "Arun Health Benefits",
  postingDate: "2026-11-18",
  currency: "THB",
  total: 3500,
  outstanding: 2850.5,
};
const usd = {
  id: "ACC-SINV-2026-00146",
  customer: "CUST-00853",
  customerName: "Pacific Visitor Care",
  postingDate: "2026-11-20",
  currency: "USD",
  total: 160,
  outstanding: 85.5,
};
const anotherThb = {
  ...thb,
  id: "ACC-SINV-2026-00145",
  customer: "CUST-00824",
  customerName: "Siam Family Cover",
};

function RefreshSession() {
  const { refresh, session, authGeneration } = useSession();
  return (
    <>
      <button type="button" onClick={() => void refresh()}>Refresh session</button>
      <span hidden data-testid="cashier-test-session" data-generation={authGeneration}>
        {session?.eligibleWorkspaces?.join("|")}
      </span>
    </>
  );
}

function open(path: string = ROUTES.payments) {
  return renderWithDataRouter(
    [
      { path: ROUTES.payments, element: <><RefreshSession /><PaymentsPage /></> },
      { path: "/receipt-test-away", element: <p>Outside cashier</p> },
    ],
    { initialEntries: [path], role: "CAS" },
  );
}

const currency = () => screen.getByRole("combobox", { name: "Currency" });
const selectInvoice = (id: string) =>
  screen.findByRole("button", { name: `Select ${id}` });
const review = () => within(screen.getByRole("region", { name: "Payment review" }));
const confirm = () => review().getByRole("button", { name: "Confirm full payment" });

function optIn({
  marker = "full_balance_v1",
  capability = "enabled",
  role = "CAS",
  sessionEpoch = "native-epoch",
  eligibleWorkspaces,
}: { marker?: unknown; capability?: unknown; role?: string; sessionEpoch?: string; eligibleWorkspaces?: string[] } = {}) {
  server.use(http.get(NATIVE_BOOTSTRAP, () => HttpResponse.json({
    message: {
      mode: "live", sessionEpoch,
      user: { id: "native|cas", displayName: "Native CAS", roles: [role] },
      capabilities: { "write.payment.receive": capability },
      csrfToken: "native-csrf",
      paymentSettlement: marker,
      eligibleWorkspaces,
    },
  })));
}

function detail(overrides: Record<string, unknown> = {}) {
  return HttpResponse.json({ data: {
    name: thb.id, docstatus: 1, status: "Unpaid", customer: thb.customer, company: "Clinic",
    posting_date: thb.postingDate, currency: thb.currency, total: thb.total, discount_amount: 0,
    net_total: thb.total, total_taxes_and_charges: 0, grand_total: thb.total,
    outstanding_amount: thb.outstanding,
    items: [{ item_name: "Consultation", qty: 1, uom: "Nos", rate: thb.total, amount: thb.total, net_amount: thb.total }],
    taxes: [],
    ...overrides,
  } });
}

function received() {
  return HttpResponse.json({
    message: { payment: PAYMENT_ID, invoice: thb.id, status: "received", outstanding: 0 },
  });
}

const allocation = { reference_doctype: "Sales Invoice", reference_name: thb.id, allocated_amount: thb.outstanding };

function receipt(mode = "Cash", overrides: Record<string, unknown> = {}) {
  return HttpResponse.json({ data: {
    name: PAYMENT_ID,
    party_type: "Customer", party: thb.customer, company: "Clinic",
    docstatus: 1,
    payment_type: "Receive",
    mode_of_payment: mode,
    paid_from_account_currency: thb.currency,
    paid_to_account_currency: thb.currency,
    paid_amount: thb.outstanding,
    received_amount: thb.outstanding,
    references: [allocation],
    ...overrides,
  } });
}

function setupReceiptFlow() {
  optIn();
  list.mockResolvedValue({ rows: [thb, anotherThb], hasMore: false });
  server.use(
    http.get(`${SALES_INVOICE}/${thb.id}`, () => detail()),
    http.post(RECEIVE, received),
  );
}

const transferChoice = { name: "BANK-2", label: "Clinic receiving bank", revision: "bank-revision-2" };
const transferReceipt = { bank_account: "BANK-2", reference_no: "TX-123", reference_date: "2026-12-22" };
const method = () => review().getByRole("combobox", { name: "Payment method" });
const bank = () => review().getByRole("combobox", { name: "Receiving bank account" });
const transferDate = () => review().getByLabelText("Transfer date");
const transferReference = () => review().getByRole("textbox", { name: "Transfer reference" });
const transferConfirm = () => review().getByRole("button", { name: "Confirm bank transfer" });
const choices = (destinations = [transferChoice]) => HttpResponse.json({
  message: { today: "2026-12-23", destinations },
});

async function selectTransfer() {
  open();
  const user = userEvent.setup();
  await user.click(await selectInvoice(thb.id));
  await user.selectOptions(method(), "transfer");
  return user;
}

async function fillTransfer(user: ReturnType<typeof userEvent.setup>) {
  await user.selectOptions(bank(), "BANK-2");
  fireEvent.change(transferDate(), { target: { value: "2026-12-22" } });
  await user.type(transferReference(), "  TX-123  ");
}

it("requires an explicit bank, a nonblank reference and a date no later than site today", async () => {
  setupReceiptFlow();
  let lookup: unknown;
  const posts: unknown[] = [];
  server.use(
    http.post(TRANSFER_OPTIONS, async ({ request }) => {
      lookup = await request.json();
      return choices();
    }),
    http.post(RECEIVE, async ({ request }) => { posts.push(await request.json()); return received(); }),
    http.get(PAYMENT_ENTRY, () => receipt("Wire Transfer", transferReceipt)),
  );
  const user = await selectTransfer();
  await review().findByRole("option", { name: transferChoice.label });
  expect(lookup).toEqual({ invoice: thb.id });
  expect(bank()).toHaveValue("");
  await user.type(transferReference(), "  ");
  fireEvent.change(transferDate(), { target: { value: "2026-12-24" } });
  await user.selectOptions(bank(), "BANK-2");
  expect(transferConfirm()).toBeDisabled();
  fireEvent.change(transferDate(), { target: { value: "2026-12-22" } });
  expect(transferConfirm()).toBeDisabled();
  await user.type(transferReference(), "TX-123  ");
  fireEvent.change(transferDate(), { target: { value: "2026-12-24" } });
  expect(transferConfirm()).toBeDisabled();
  fireEvent.change(transferDate(), { target: { value: "" } });
  expect(transferConfirm()).toBeDisabled();
  fireEvent.change(transferDate(), { target: { value: "2026-12-22" } });
  expect(transferConfirm()).toBeEnabled();
  await user.click(transferConfirm());
  await screen.findByRole("link", { name: RECEIPT_NAME });
  expect(posts).toEqual([{
    operation_key: expect.any(String), invoice: thb.id, amount: thb.outstanding,
    allocations: [{ invoice: thb.id, amount: thb.outstanding }],
    mode_of_payment: "Wire Transfer", destination: "BANK-2", destination_revision: "bank-revision-2",
    reference_no: "TX-123", reference_date: "2026-12-22",
  }]);
  expect(screen.getByRole("region", { name: "Payment images (optional)" })).toBeInTheDocument();
});

it("clears transfer inputs when the payment mode or selected invoice changes", async () => {
  setupReceiptFlow();
  server.use(http.post(TRANSFER_OPTIONS, () => choices()));
  const user = await selectTransfer();
  await review().findByRole("option", { name: transferChoice.label });
  await fillTransfer(user);
  await user.selectOptions(method(), "card");
  expect(review().getByRole("textbox", { name: "Card terminal reference" })).toHaveValue("");
  await user.selectOptions(method(), "transfer");
  await review().findByRole("option", { name: transferChoice.label });
  expect(bank()).toHaveValue("");
  expect(transferDate()).toHaveValue("");
  expect(transferReference()).toHaveValue("");
  await fillTransfer(user);
  await user.click(await selectInvoice(anotherThb.id));
  await user.selectOptions(method(), "transfer");
  await review().findByRole("option", { name: transferChoice.label });
  expect(bank()).toHaveValue("");
  expect(transferDate()).toHaveValue("");
  expect(transferReference()).toHaveValue("");
});

it("ignores transfer options arriving after the invoice changes", async () => {
  setupReceiptFlow();
  let resolveOld!: () => void;
  let started!: () => void;
  const pending = new Promise<void>((resolve) => { resolveOld = resolve; });
  const requestStarted = new Promise<void>((resolve) => { started = resolve; });
  server.use(http.post(TRANSFER_OPTIONS, async ({ request }) => {
    const { invoice } = await request.json() as { invoice: string };
    if (invoice === thb.id) {
      started();
      await pending;
      return choices();
    }
    return choices([{ name: "BANK-3", label: "Other receiving bank", revision: "bank-revision-3" }]);
  }));
  const user = await selectTransfer();
  await requestStarted;
  await user.click(await selectInvoice(anotherThb.id));
  await user.selectOptions(method(), "transfer");
  await review().findByRole("option", { name: "Other receiving bank" });
  await act(async () => { resolveOld(); });
  expect(review().queryByRole("option", { name: transferChoice.label })).toBeNull();
  expect(bank()).toHaveValue("");
});

it.each([200, 403])("does not substitute cash when transfer is unavailable (%s)", async (status) => {
  setupReceiptFlow();
  const posts: unknown[] = [];
  server.use(
    http.post(TRANSFER_OPTIONS, () => status === 200 ? choices([]) : new HttpResponse(null, { status })),
    http.post(RECEIVE, async ({ request }) => { posts.push(await request.json()); return received(); }),
  );
  const user = await selectTransfer();
  await review().findByText(/Bank transfer is unavailable/);
  expect(method()).toHaveValue("transfer");
  expect(transferConfirm()).toBeDisabled();
  expect(posts).toEqual([]);
  await user.selectOptions(method(), "card");
  await user.type(review().getByRole("textbox", { name: "Card terminal reference" }), "CARD-1");
  expect(confirm()).toBeEnabled();
  await user.selectOptions(method(), "cash");
  await user.click(confirm());
  await waitFor(() => expect(posts).toEqual([expect.objectContaining({ mode_of_payment: "Cash" })]));
});

it.each(["receipt", "evidence"])("does not collect again after %s failure", async (failure) => {
  setupReceiptFlow();
  let posts = 0;
  let release!: () => void;
  const pending = new Promise<void>((resolve) => { release = resolve; });
  server.use(
    http.post(TRANSFER_OPTIONS, () => choices()),
    http.post(RECEIVE, async () => { posts++; await pending; return received(); }),
    http.get(PAYMENT_ENTRY, () => receipt("Wire Transfer", {
      ...transferReceipt, ...(failure === "receipt" ? { bank_account: "OTHER" } : {}),
    })),
  );
  const user = await selectTransfer();
  await review().findByRole("option", { name: transferChoice.label });
  await fillTransfer(user);
  const button = transferConfirm();
  const form = button.closest("form")!;
  act(() => { fireEvent.submit(form); fireEvent.submit(form); });
  await waitFor(() => expect(posts).toBe(1));
  expect(button).toBeDisabled();
  release();
  if (failure === "receipt") {
    await review().findByText("Receipt unavailable.");
    expect(screen.queryByRole("link", { name: RECEIPT_NAME })).toBeNull();
    expect(screen.queryByRole("region", { name: "Payment images (optional)" })).toBeNull();
  } else {
    const fetchNative = globalThis.fetch;
    vi.spyOn(globalThis, "fetch").mockImplementation((request, init) =>
      request === "/api/method/clinic_ui.api.payment_evidence.attach"
        ? Promise.resolve(new Response(null, { status: 500 }))
        : fetchNative(request, init));
    await screen.findByRole("link", { name: RECEIPT_NAME });
    await user.upload(screen.getByLabelText("Choose transfer slip"), new File(["data"], "slip.png", { type: "image/png" }));
    await user.click(screen.getByRole("button", { name: "Attach transfer slip" }));
    await screen.findByText(/could not confirm/i);
    expect(screen.getByRole("link", { name: RECEIPT_NAME })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Choose payment photo" })).toBeEnabled();
  }
  fireEvent.submit(form);
  expect(posts).toBe(1);
});

it.each([
  { pharmacy: true, result: "verified" },
  { pharmacy: false, result: "verified" },
  { pharmacy: true, result: "denied" },
  { pharmacy: true, result: "mismatched" },
])("offers Pharmacy navigation only after receipt verification ($pharmacy, $result)", async ({ pharmacy, result }) => {
  setupReceiptFlow();
  const workspaces = pharmacy ? ["CAS", "PHA"] : ["CAS"];
  const selections: string[] = [];
  let payments = 0;
  let release!: () => void;
  const pending = new Promise<void>((resolve) => { release = resolve; });
  server.use(
    http.get(NATIVE_BOOTSTRAP, ({ request }) => {
      const role = new URL(request.url).searchParams.get("workspace");
      if (role) selections.push(role);
      return HttpResponse.json({ message: {
        mode: "live", sessionEpoch: "native-epoch", csrfToken: "native-csrf",
        user: { id: "native|cas", displayName: "Native CAS", roles: [role ?? "CAS"] },
        eligibleWorkspaces: workspaces, capabilities: { "write.payment.receive": "enabled" },
        paymentSettlement: "full_balance_v1",
      } });
    }),
    http.post(RECEIVE, () => { payments++; return received(); }),
    http.get(PAYMENT_ENTRY, async () => {
      await pending;
      if (result === "denied") return new HttpResponse(null, { status: 403 });
      return receipt("Cash", result === "mismatched" ? { name: "PE-other" } : {});
    }),
  );
  const user = userEvent.setup();
  open();
  await user.click(await selectInvoice(thb.id));
  const shortcut = () => screen.queryByRole("button", { name: "Open Pharmacy" });
  expect(shortcut()).toBeNull();
  await user.click(confirm());
  await review().findByText("Payment received. Payment ID: PE-TEST-1.");
  expect(shortcut()).toBeNull();
  release();
  if (result === "verified") await review().findByRole(pharmacy ? "button" : "link", { name: RECEIPT_NAME });
  else await review().findByText("Receipt unavailable.");
  if (pharmacy && result === "verified") {
    await user.click(screen.getByRole("button", { name: "Open Pharmacy" }));
    await waitFor(() => expect(selections).toEqual(["PHA"]));
  } else {
    expect(shortcut()).toBeNull();
  }
  expect(payments).toBe(1);
});

beforeEach(() => {
  localStorage.setItem(LOCALE_KEY, "en");
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  server.use(http.get(NATIVE_BOOTSTRAP, () => nativeSession("CAS", {
    "write.payment.receive": "enabled",
  })));
  list.mockReset();
});

afterEach(() => {
  vi.unstubAllEnvs();
  vi.restoreAllMocks();
  clearNativeCsrfToken();
  localStorage.removeItem(LOCALE_KEY);
  localStorage.removeItem(PAYMENT_LOCK);
  sessionStorage.removeItem("clinic.workspace");
});

it("searches receipts explicitly, opens the exact selected receipt and leaves the unpaid draft in place", async () => {
  setupReceiptFlow();
  const requests: unknown[] = [];
  const writes = vi.fn(received);
  const prints = vi.fn((_request: Request) => new HttpResponse(
    `<h1>Payment receipt</h1><p>Payment: ${HISTORY_PAYMENT}</p><p>Invoice: ${HISTORY_INVOICE}</p>` +
    "<p>Date: 2026-12-26</p><p>Mode: Cash</p><p>Amount: 150 USD</p>",
    { headers: { "Content-Type": "text/html; charset=utf-8" } },
  ));
  server.use(
    http.post(HISTORY, async ({ request }) => {
      const payload = await request.json();
      requests.push(payload);
      return historyPage([{ ...historyRow, currency: "USD" }, otherHistoryRow], requests.length === 1);
    }),
    http.get("/api/method/clinic_ui.api.payment_receipt.print_receipt", ({ request }) => prints(request)),
    http.post(RECEIVE, writes),
  );
  const doc = document.implementation.createHTMLDocument();
  vi.spyOn(window, "open").mockReturnValue({
    document: doc, location: { href: "about:blank" }, opener: window, closed: false, close: vi.fn(),
  } as unknown as Window);
  open();
  const user = userEvent.setup();
  await user.click(await selectInvoice(thb.id));
  await user.selectOptions(method(), "card");
  const draft = review().getByLabelText("Card terminal reference");
  await user.type(draft, "CARD-DRAFT");
  const query = history().getByRole("searchbox");
  await user.type(query, " Prior shift ");
  fireEvent.change(history().getByLabelText("Receipt date (optional)"), { target: { value: "2026-12-26" } });
  expect(requests).toEqual([]);
  await user.click(searchHistory());
  await user.click(await selectReceipt(otherHistoryRow.payment));
  expect(screen.queryByRole("region", { name: "Payment images (optional)" })).toBeNull();
  await user.click(await selectReceipt(HISTORY_PAYMENT));
  expect(history().getByText("Prior shift billing customer")).toBeInTheDocument();
  expect(history().getByText("USD 150.00")).toBeInTheDocument();
  expect(history().getByText("THB 150.00")).toBeInTheDocument();
  expect(history().queryByRole("button", { name: /confirm .*payment|collect/i })).toBeNull();
  await user.click(history().getByRole("button", { name: RECEIPT_NAME }));
  await waitFor(() => expect(doc.body.textContent).toContain(`Invoice: ${HISTORY_INVOICE}`));
  expect(prints).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({
    url: new URL(`/api/method/clinic_ui.api.payment_receipt.print_receipt?payment=${HISTORY_PAYMENT}`, window.location.origin).href,
  }));
  await user.type(query, "not submitted");
  await user.click(history().getByRole("button", { name: "Next" }));
  await waitFor(() => expect(requests).toEqual([
    { query: "Prior shift", date: "2026-12-26", offset: 0 },
    { query: "Prior shift", date: "2026-12-26", offset: 20 },
  ]));
  expect(review().getByLabelText("Card terminal reference")).toBe(draft);
  expect(draft).toHaveValue("CARD-DRAFT");
  expect(writes).not.toHaveBeenCalled();
});

it("discards stale history when the authenticated session changes", async () => {
  optIn();
  list.mockResolvedValue({ rows: [], hasMore: false });
  let release!: () => void;
  const pending = new Promise<void>((resolve) => { release = resolve; });
  const search = vi.fn(async () => { await pending; return historyPage(); });
  server.use(http.post(HISTORY, search));
  const user = userEvent.setup();
  open();
  await screen.findByRole("region", { name: "Receipt history" });
  await user.type(history().getByRole("searchbox"), HISTORY_PAYMENT);
  await user.click(searchHistory());
  await waitFor(() => expect(search).toHaveBeenCalledTimes(1));
  optIn({ sessionEpoch: "new-epoch" });
  await user.click(screen.getByRole("button", { name: "Refresh session" }));
  await waitFor(() => expect(history().getByRole("searchbox")).toHaveValue(""));
  await act(async () => release());
  expect(history().queryByText(HISTORY_PAYMENT)).not.toBeInTheDocument();
  expect(search).toHaveBeenCalledTimes(1);
});

it("keeps an in-flight collection mounted while using receipt history", async () => {
  setupReceiptFlow();
  let release!: () => void;
  const pending = new Promise<void>((resolve) => { release = resolve; });
  const collect = vi.fn(async () => { await pending; return received(); });
  server.use(
    http.post(RECEIVE, collect),
    http.get(PAYMENT_ENTRY, () => receipt()),
    http.post(HISTORY, () => historyPage()),
  );
  const user = userEvent.setup();
  open();
  await user.click(await selectInvoice(thb.id));
  const paymentButton = confirm();
  await user.click(paymentButton);
  try {
    await waitFor(() => expect(collect).toHaveBeenCalledTimes(1));
    await user.click(searchHistory());
    await user.click(await selectReceipt(HISTORY_PAYMENT));
    expect(confirm()).toBe(paymentButton);
    expect(paymentButton).toBeDisabled();
  } finally {
    release();
  }
  await review().findByText("Payment received. Payment ID: PE-TEST-1.");
  expect(collect).toHaveBeenCalledTimes(1);
});

it("does not retry or forget an uncertain history upload on search or receipt switch", async () => {
  optIn();
  list.mockResolvedValue({ rows: [], hasMore: false });
  let release!: () => void;
  const pending = new Promise<void>((resolve) => { release = resolve; });
  const uploads: FormData[] = [];
  let canAttach = true;
  server.use(http.post(HISTORY, () => historyPage([{ ...historyRow, can_attach: canAttach }, otherHistoryRow])));
  const fetchNative = globalThis.fetch;
  vi.spyOn(globalThis, "fetch").mockImplementation(async (request, init) => {
    if (request !== EVIDENCE) return fetchNative(request, init);
    uploads.push(init?.body as FormData);
    await pending;
    return new Response(null, { status: 500 });
  });
  const user = userEvent.setup();
  open();
  await screen.findByRole("region", { name: "Receipt history" });
  await user.click(searchHistory());
  await user.click(await selectReceipt(HISTORY_PAYMENT));
  await user.upload(historyEvidence().getByLabelText("Choose transfer slip"), new File(["data"], "slip.png", { type: "image/png" }));
  await user.click(historyEvidence().getByRole("button", { name: "Attach transfer slip" }));
  await waitFor(() => expect(uploads).toHaveLength(1));
  expect(uploads[0]?.get("payment")).toBe(HISTORY_PAYMENT);
  expect(uploads[0]?.get("invoice")).toBe(HISTORY_INVOICE);
  await user.click(await selectReceipt(otherHistoryRow.payment));
  canAttach = false;
  await user.click(searchHistory());
  await user.click(await selectReceipt(HISTORY_PAYMENT));
  expect(screen.queryByRole("region", { name: "Payment images (optional)" })).toBeNull();
  canAttach = true;
  await user.click(searchHistory());
  await user.click(await selectReceipt(HISTORY_PAYMENT));
  expect(historyEvidence().getByRole("button", { name: "Choose transfer slip" })).toBeDisabled();
  release();
  await historyEvidence().findByText(/could not confirm/i);
  expect(historyEvidence().getByRole("button", { name: "Choose transfer slip" })).toBeDisabled();
  expect(historyEvidence().getByRole("button", { name: "Choose payment photo" })).toBeEnabled();
  expect(uploads).toHaveLength(1);
});

it.each([
  { first: "immediate", acknowledgement: "unconfirmed" },
  { first: "history", acknowledgement: "attached" },
] as const)("shares receipt evidence when $first starts first ($acknowledgement)", async ({ first, acknowledgement }) => {
  setupReceiptFlow();
  const sameReceipt = { ...historyRow, payment: PAYMENT_ID, invoice: thb.id, amount: thb.outstanding, currency: "THB" };
  server.use(
    http.get(PAYMENT_ENTRY, () => receipt()),
    http.post(HISTORY, () => historyPage([sameReceipt, otherHistoryRow])),
  );
  let respond!: (response: Response) => void;
  const pending = new Promise<Response>((resolve) => { respond = resolve; });
  const upload = vi.fn(() => pending);
  const fetchNative = globalThis.fetch;
  vi.spyOn(globalThis, "fetch").mockImplementation((request, init) =>
    request === EVIDENCE ? upload() : fetchNative(request, init));
  const user = userEvent.setup();
  const { router } = open();
  await user.click(await selectInvoice(thb.id));
  await user.click(confirm());
  await review().findByRole("link", { name: RECEIPT_NAME });
  await user.click(searchHistory());
  await user.click(await selectReceipt(PAYMENT_ID));

  const panels = () => screen.getAllByRole("region", { name: "Payment images (optional)" }).map((panel) => within(panel));
  const chooseSlip = (panel: ReturnType<typeof within>) => panel.getByLabelText("Choose transfer slip");
  const attachSlip = (panel: ReturnType<typeof within>) => panel.getByRole("button", { name: "Attach transfer slip" });
  const slip = new File(["image"], "private.png", { type: "image/png" });
  const [immediate, historical] = panels();
  if (!immediate || !historical) throw new Error("Expected both evidence panels");
  await user.upload(chooseSlip(immediate), slip);
  await user.upload(chooseSlip(historical), slip);
  const buttons = [attachSlip(immediate), attachSlip(historical)];
  for (const button of buttons) expect(button).toBeEnabled();
  if (first === "history") buttons.reverse();
  act(() => {
    buttons.forEach((button) => { fireEvent.click(button); });
  });
  expect(upload).toHaveBeenCalledTimes(1);
  for (const panel of panels()) {
    expect(panel.getByText("Attaching…")).toBeInTheDocument();
    expect(panel.getByRole("button", { name: "Choose transfer slip" })).toBeDisabled();
    expect(panel.getByRole("button", { name: "Choose payment photo" })).toBeEnabled();
  }
  await user.click(await selectReceipt(otherHistoryRow.payment));
  await user.click(await selectReceipt(PAYMENT_ID));
  expect(panels().at(-1)?.getByText("Attaching…")).toBeInTheDocument();
  await act(async () => respond(acknowledgement === "attached"
    ? Response.json({ message: { state: "attached", kind: "slip" } })
    : new Response(null, { status: 500 })));
  const outcome = acknowledgement === "attached" ? "Attached." : /could not confirm/i;
  for (const panel of panels()) {
    expect(panel.getByText(outcome)).toBeInTheDocument();
    expect(attachSlip(panel)).toBeDisabled();
  }
  expect(upload).toHaveBeenCalledTimes(1);

  await act(async () => { await router.navigate("/receipt-test-away"); });
  await act(async () => { await router.navigate(ROUTES.payments); });
  await user.click(searchHistory());
  await user.click(await selectReceipt(PAYMENT_ID));
  expect(historyEvidence().getByText(outcome)).toBeInTheDocument();
  expect(attachSlip(historyEvidence())).toBeDisabled();

  optIn({ sessionEpoch: "new-epoch" });
  await user.click(screen.getByRole("button", { name: "Refresh session" }));
  await waitFor(() => expect(history().queryByText(PAYMENT_ID)).not.toBeInTheDocument());
  await user.click(searchHistory());
  await user.click(await selectReceipt(PAYMENT_ID));
  expect(historyEvidence().queryByText(outcome)).toBeNull();
  expect(historyEvidence().getByRole("button", { name: "Choose transfer slip" })).toBeEnabled();
  expect(attachSlip(historyEvidence())).toBeDisabled();
  expect(upload).toHaveBeenCalledTimes(1);
});

it("keeps an aborted receipt upload locked when reopening cashier in the same session", async () => {
  optIn({ eligibleWorkspaces: ["CAS"] });
  vi.spyOn(document, "visibilityState", "get").mockReturnValue("visible");
  list.mockResolvedValue({ rows: [], hasMore: false });
  server.use(http.post(HISTORY, () => historyPage()));
  let respond!: (response: Response) => void;
  const pending = new Promise<Response>((resolve) => { respond = resolve; });
  const upload = vi.fn((_signal?: AbortSignal | null) => pending);
  const fetchNative = globalThis.fetch;
  vi.spyOn(globalThis, "fetch").mockImplementation((request, init) =>
    request === EVIDENCE ? upload(init?.signal) : fetchNative(request, init));
  const user = userEvent.setup();
  const { router } = open();
  await screen.findByRole("region", { name: "Receipt history" });
  async function selectPastReceipt() {
    await user.click(searchHistory());
    await user.click(await selectReceipt(HISTORY_PAYMENT));
  }
  await selectPastReceipt();
  await user.upload(historyEvidence().getByLabelText("Choose transfer slip"), new File(["image"], "private.png", { type: "image/png" }));
  await user.click(historyEvidence().getByRole("button", { name: "Attach transfer slip" }));
  expect(upload).toHaveBeenCalledTimes(1);
  const generation = screen.getByTestId("cashier-test-session").getAttribute("data-generation");
  optIn({ eligibleWorkspaces: ["CAS", "PHA"] });
  fireEvent.focus(window);
  await waitFor(() => expect(screen.getByTestId("cashier-test-session")).toHaveTextContent("CAS|PHA"));
  expect(screen.getByTestId("cashier-test-session")).toHaveAttribute("data-generation", generation);
  expect(historyEvidence().getByText("Attaching…")).toBeInTheDocument();
  await act(async () => { await router.navigate("/receipt-test-away"); });
  expect(screen.getByText("Outside cashier")).toBeInTheDocument();
  expect(upload.mock.calls[0]?.[0]?.aborted).toBe(true);
  await act(async () => { await router.navigate(ROUTES.payments); });
  await selectPastReceipt();
  expect(historyEvidence().getByText(/could not confirm/i)).toBeInTheDocument();
  expect(historyEvidence().getByRole("button", { name: "Choose transfer slip" })).toBeDisabled();

  optIn({ sessionEpoch: "new-epoch" });
  await user.click(screen.getByRole("button", { name: "Refresh session" }));
  await waitFor(() => expect(history().queryByText(HISTORY_PAYMENT)).not.toBeInTheDocument());
  await selectPastReceipt();
  await act(async () => respond(Response.json({ message: { state: "attached", kind: "slip" } })));
  expect(historyEvidence().queryByText("Attached.")).not.toBeInTheDocument();
  expect(historyEvidence().getByRole("button", { name: "Choose transfer slip" })).toBeEnabled();
  expect(upload).toHaveBeenCalledTimes(1);
});

function openFromPostedInvoice({ generationOffset = 0, marker }: { generationOffset?: number; marker?: string } = {}) {
  list.mockResolvedValue({ rows: [], hasMore: false });
  function PostedInvoiceSource() {
    const { status, authGeneration } = useSession();
    if (status !== "authenticated") return null;
    const link = postedInvoicePaymentLink(usd, authGeneration + generationOffset);
    return <Link
      {...link}
      state={marker === undefined ? link.state : { ...link.state, marker }}
    >
      Open payment
    </Link>;
  }
  return renderWithDataRouter([
    { path: ROUTES.home, element: <PostedInvoiceSource /> },
    { path: ROUTES.payments, element: <><RefreshSession /><PaymentsPage /></> },
  ], { initialEntries: [ROUTES.home], role: "CAS" });
}

it("opens review for only the confirmed invoice and never submits automatically", async () => {
  optIn();
  const fetchSpy = vi.spyOn(globalThis, "fetch");
  server.use(http.get(SALES_INVOICE, () => HttpResponse.json({ data: [{
    name: usd.id, customer: usd.customer, customer_name: usd.customerName,
    posting_date: usd.postingDate, currency: "USD", grand_total: 160,
    outstanding_amount: 82.5, docstatus: 1, is_return: 0, status: "Unpaid",
  }] })));
  const { router } = openFromPostedInvoice();
  await userEvent.click(await screen.findByRole("link", { name: "Open payment" }));

  expect(await screen.findByDisplayValue(/USD\s*82\.50/)).toBeVisible();
  expect(confirm()).toBeEnabled();
  expect(screen.queryByRole("search", { name: "" })).not.toBeInTheDocument();
  expect(list).not.toHaveBeenCalled();
  expect(router.state.location.pathname).toBe(ROUTES.payments);
  expect(router.state.location.search).toBe("?review=posted");
  expect(router.state.location.state).toEqual({
    marker: expect.stringMatching(/^posted-invoice-payment:/),
    authGeneration: expect.any(Number), id: usd.id, currency: usd.currency,
  });
  expect(fetchSpy.mock.calls.every(([, init]) => !init?.method || init.method === "GET")).toBe(true);
});

it.each([200, 403])("never falls back to the invoice list when exact lookup fails (%i)", async (code) => {
  optIn();
  const read = vi.fn(() => HttpResponse.json({ data: [] }, { status: code }));
  server.use(http.get(SALES_INVOICE, read));
  openFromPostedInvoice();
  await userEvent.click(await screen.findByRole("link", { name: "Open payment" }));

  expect(await screen.findByRole("alert")).toBeVisible();
  expect(screen.queryByRole("button", { name: "Confirm full payment" })).not.toBeInTheDocument();
  expect(screen.queryByRole("search", { name: "" })).not.toBeInTheDocument();
  expect(read).toHaveBeenCalledTimes(1);
  expect(list).not.toHaveBeenCalled();
});

it.each([
  { generationOffset: -1 },
  { marker: "posted-invoice-payment:old" },
  { marker: "malformed-marker" },
])("rejects invalid posted-review state without any invoice lookup (%o)", async (options) => {
  optIn();
  const fetchSpy = vi.spyOn(globalThis, "fetch");
  openFromPostedInvoice(options);
  await userEvent.click(await screen.findByRole("link", { name: "Open payment" }));

  expect(await screen.findByRole("alert")).toHaveTextContent("This invoice is unavailable");
  expect(screen.queryByRole("search", { name: "" })).not.toBeInTheDocument();
  expect(list).not.toHaveBeenCalled();
  expect(fetchSpy.mock.calls.some(([url]) => String(url).startsWith(SALES_INVOICE))).toBe(false);
});

it.each(["", `&invoice=${thb.id}`])("fails closed when the posted-review URL opens without state (%s)", async (extraQuery) => {
  optIn();
  list.mockResolvedValue({ rows: [thb], hasMore: false });
  const fetchSpy = vi.spyOn(globalThis, "fetch");
  open(`${ROUTES.payments}?review=posted${extraQuery}`);

  expect(await screen.findByRole("alert")).toHaveTextContent("This invoice is unavailable");
  expect(screen.queryByRole("search", { name: "" })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Confirm full payment" })).not.toBeInTheDocument();
  expect(list).not.toHaveBeenCalled();
  expect(fetchSpy.mock.calls.some(([url]) => String(url).startsWith(SALES_INVOICE))).toBe(false);
});

it("ignores an in-flight exact response after the auth generation changes", async () => {
  optIn();
  let respond!: (response: Response) => void;
  const read = vi.fn(() => new Promise<Response>((resolve) => { respond = resolve; }));
  server.use(http.get(SALES_INVOICE, read));
  openFromPostedInvoice();
  await userEvent.click(await screen.findByRole("link", { name: "Open payment" }));
  await waitFor(() => expect(read).toHaveBeenCalledTimes(1));

  optIn({ sessionEpoch: "new-native-epoch" });
  await userEvent.click(screen.getByRole("button", { name: "Refresh session" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("This invoice is unavailable");
  await act(async () => respond(HttpResponse.json({ data: [{
    name: usd.id, customer: usd.customer, posting_date: usd.postingDate, currency: usd.currency,
    grand_total: usd.total, outstanding_amount: usd.outstanding, docstatus: 1, is_return: 0, status: "Unpaid",
  }] })));

  expect(screen.queryByRole("button", { name: "Confirm full payment" })).not.toBeInTheDocument();
  expect(read).toHaveBeenCalledTimes(1);
  expect(list).not.toHaveBeenCalled();
});

it("treats invoice and marker query parameters as search only, not a payment handoff", async () => {
  optIn();
  list.mockResolvedValue({ rows: [thb], hasMore: false });
  open(`${ROUTES.payments}?invoice=${thb.id}&kind=posted-invoice-payment&currency=THB`);

  expect(await selectInvoice(thb.id)).toHaveAttribute("aria-pressed", "false");
  expect(confirm()).toBeDisabled();
  expect(list).toHaveBeenCalledWith({ currency: "THB", search: thb.id, offset: 0 }, expect.any(AbortSignal));
});

it("keeps the fixture payment route local without a Sales Invoice read or a write", async () => {
  vi.stubEnv("VITE_CLINIC_NATIVE", "0");
  const fetchSpy = vi.spyOn(globalThis, "fetch");
  open();

  expect(await screen.findByRole("table", { name: "Linked posted payments & receipts" })).toBeVisible();
  expect(screen.getByText("Demo data", { exact: true })).toBeVisible();
  expect(list).not.toHaveBeenCalled();
  expect(fetchSpy.mock.calls.map(([url, init]) => [url, init?.method ?? "GET"]))
    .toEqual([["/api/session", "GET"]]);
});

it("makes only bootstrap and a Sales Invoice GET on the native CAS route", async () => {
  const { listNativePayableInvoices } = await vi.importActual<
    typeof import("../../transport/native/payable-invoice")
  >("../../transport/native/payable-invoice");
  list.mockImplementationOnce(listNativePayableInvoices);
  server.use(http.get(SALES_INVOICE, () => HttpResponse.json({ data: [{
    name: thb.id,
    customer: thb.customer,
    customer_name: thb.customerName,
    posting_date: thb.postingDate,
    currency: thb.currency,
    grand_total: thb.total,
    outstanding_amount: thb.outstanding,
    docstatus: 1,
  }] })));
  const fetchSpy = vi.spyOn(globalThis, "fetch");
  const user = userEvent.setup();
  open();

  await user.click(await selectInvoice(thb.id));
  const confirm = review().getByRole("button", { name: "Confirm full payment" });
  expect(confirm).toBeDisabled();
  await user.click(confirm);
  expect(fetchSpy.mock.calls.map(([url, init]) => [String(url).split("?")[0], init?.method ?? "GET"]))
    .toEqual([[NATIVE_BOOTSTRAP, "GET"], [SALES_INVOICE, "GET"]]);
});

it.each([true, false])("keeps the native CAS search policy (customer name enabled: %s) when clearing selection", async (customerNameSearch) => {
  const { listNativePayableInvoices } = await vi.importActual<
    typeof import("../../transport/native/payable-invoice")
  >("../../transport/native/payable-invoice");
  list.mockImplementation(listNativePayableInvoices);
  const row = (invoice: typeof thb) => ({
    name: invoice.id, customer: invoice.customer, customer_name: invoice.customerName,
    posting_date: invoice.postingDate, currency: invoice.currency, grand_total: invoice.total,
    outstanding_amount: invoice.outstanding, docstatus: 1,
  });
  const term = customerNameSearch ? "Family Cover" : anotherThb.customer;
  server.use(
    http.get(SALES_INVOICE, ({ request }) => HttpResponse.json({
      data: new URL(request.url).searchParams.has("or_filters") ? [] : [row(thb)],
    })),
    http.post(SEARCH_INVOICE, async ({ request }) => {
      const body = await request.json() as { search: string };
      const data = body.search === term ? [{
        ...row(anotherThb), customer_name: customerNameSearch ? anotherThb.customerName : "XXXXXXXX",
      }] : [];
      return HttpResponse.json({ message: { data, customerNameSearch } });
    }),
  );
  const fetchSpy = vi.spyOn(globalThis, "fetch");
  const user = userEvent.setup();
  const defaultLabel = "Invoice number, customer name or customer ID";
  const idsLabel = "Invoice number or customer ID";
  const input = () => screen.getByRole("searchbox", { name: customerNameSearch ? defaultLabel : idsLabel });
  open();
  await user.click(await selectInvoice(thb.id));
  await user.type(screen.getByRole("searchbox", { name: defaultLabel }), `${term}{Enter}`);

  const candidate = await selectInvoice(anotherThb.id);
  expect(candidate).toHaveAttribute("aria-pressed", "false");
  expect(confirm()).toBeDisabled();
  if (customerNameSearch) expect(screen.getByText(anotherThb.customerName)).toBeVisible();
  else expect(screen.queryByText(anotherThb.customerName)).not.toBeInTheDocument();
  await user.click(candidate);
  await user.clear(input());
  await user.type(input(), "{Enter}");

  expect(await selectInvoice(thb.id)).toHaveAttribute("aria-pressed", "false");
  expect(input()).toHaveValue("");
  expect(confirm()).toBeDisabled();
  expect(fetchSpy.mock.calls.map(([url, init]) => [String(url).split("?")[0], init?.method ?? "GET"]))
    .toEqual([[NATIVE_BOOTSTRAP, "GET"], [SALES_INVOICE, "GET"], [SEARCH_INVOICE, "POST"], [SALES_INVOICE, "GET"]]);
});

it("keeps the last explicit search policy through errors but does not carry it to a new auth generation", async () => {
  optIn();
  list.mockResolvedValueOnce({ rows: [thb], hasMore: false })
    .mockResolvedValueOnce({ rows: [thb], hasMore: false, customerNameSearch: false })
    .mockRejectedValueOnce(new ReadError("unavailable"))
    .mockResolvedValueOnce({ rows: [thb], hasMore: false, customerNameSearch: true })
    .mockResolvedValueOnce({ rows: [thb], hasMore: false, customerNameSearch: false })
    .mockResolvedValueOnce({ rows: [anotherThb], hasMore: false });
  const user = userEvent.setup();
  const defaultLabel = "Invoice number, customer name or customer ID";
  const idsLabel = "Invoice number or customer ID";
  open();
  await selectInvoice(thb.id);
  await user.type(screen.getByRole("searchbox", { name: defaultLabel }), `${thb.id}{Enter}`);
  await user.type(await screen.findByRole("searchbox", { name: idsLabel }), "{Enter}");
  expect(await screen.findByRole("alert")).toBeVisible();
  await user.type(screen.getByRole("searchbox", { name: idsLabel }), "{Enter}");
  await screen.findByRole("searchbox", { name: defaultLabel });
  await user.type(screen.getByRole("searchbox", { name: defaultLabel }), "{Enter}");
  await screen.findByRole("searchbox", { name: idsLabel });

  optIn({ sessionEpoch: "new-search-epoch" });
  await user.click(screen.getByRole("button", { name: "Refresh session" }));
  await selectInvoice(anotherThb.id);
  expect(screen.getByRole("searchbox", { name: defaultLabel })).toHaveValue("");
});

it.each([
  { marker: "full_balance_v2" },
  { marker: "full_balance_v1 " },
  { marker: true },
  { capability: "read_only" },
  { capability: null },
])("keeps payment read-only unless both exact signals are present (%j)", async (signal) => {
  optIn(signal);
  list.mockResolvedValue({ rows: [thb], hasMore: false });
  const fetchSpy = vi.spyOn(globalThis, "fetch");
  const user = userEvent.setup();
  open();
  await user.click(await selectInvoice(thb.id));
  expect(confirm()).toBeDisabled();
  await user.click(confirm());
  expect(fetchSpy.mock.calls.map(([url]) => url)).toEqual([NATIVE_BOOTSTRAP]);
});

it.each(["Cash", "Credit Card"])("rechecks and posts exactly one confirmed full %s settlement", async (mode) => {
  optIn();
  list.mockResolvedValue({ rows: [thb], hasMore: false });
  const calls: string[] = [];
  const writes: Record<string, unknown>[] = [];
  let release!: () => void;
  const delayed = new Promise<void>((resolve) => { release = resolve; });
  server.use(
    http.get(`${SALES_INVOICE}/${thb.id}`, async () => {
      calls.push("detail");
      await delayed;
      return detail();
    }),
    http.post(RECEIVE, async ({ request }) => {
      calls.push("receive");
      writes.push(await request.json() as Record<string, unknown>);
      return received();
    }),
    http.get(PAYMENT_ENTRY, () => {
      calls.push("receipt");
      return receipt(mode);
    }),
  );
  const user = userEvent.setup();
  open();
  await user.click(await selectInvoice(thb.id));
  if (mode === "Credit Card") {
    await user.selectOptions(review().getByLabelText("Payment method"), mode);
    expect(confirm()).toBeDisabled();
    await user.type(review().getByLabelText("Card terminal reference"), "TERM-492218");
  }
  expect(confirm()).toBeEnabled();
  const form = confirm().closest("form")!;
  act(() => {
    fireEvent.submit(form);
    fireEvent.submit(form);
  });
  await waitFor(() => expect(calls).toEqual(["detail"]));
  await act(async () => release());
  expect(await review().findByText("Payment received. Payment ID: PE-TEST-1.")).toHaveAttribute("role", "status");
  const print = await review().findByRole("link", { name: RECEIPT_NAME });
  expect(print).toHaveAttribute("href", `/api/method/clinic_ui.api.payment_receipt.print_receipt?payment=${PAYMENT_ID}`);
  expect(print).toHaveAttribute("target", "_blank");
  expect(print).toHaveAttribute("rel", "noopener noreferrer");
  expect(calls).toEqual(["detail", "receive", "receipt"]);
  expect(writes).toEqual([
    {
      operation_key: expect.any(String),
      invoice: thb.id,
      mode_of_payment: mode,
      amount: thb.outstanding,
      allocations: [{ invoice: thb.id, amount: thb.outstanding }],
      ...(mode === "Credit Card" ? { reference_no: "TERM-492218" } : {}),
    },
  ]);
  expect(confirm()).toBeDisabled();
});

it.each([
  { name: "PE-other" },
  { docstatus: 0 },
  { docstatus: 2 },
  { payment_type: "Pay" },
  { party_type: "Supplier" },
  { party: "WRONG-CUSTOMER" },
  { company: "Other Clinic" },
  { mode_of_payment: "Credit Card" },
  { paid_from_account_currency: "USD" },
  { paid_to_account_currency: "USD" },
  { paid_amount: thb.outstanding + 0.01 },
  { received_amount: String(thb.outstanding) },
  { references: [] },
  { references: [allocation, allocation] },
  { references: [{ ...allocation, reference_doctype: "Purchase Invoice" }] },
  { references: [{ ...allocation, reference_name: anotherThb.id }] },
  { references: [{ ...allocation, allocated_amount: thb.outstanding - 0.01 }] },
])("preserves confirmation but refuses a mismatched or malformed receipt (%j)", async (overrides) => {
  setupReceiptFlow();
  server.use(http.get(PAYMENT_ENTRY, () => receipt("Cash", overrides)));
  const user = userEvent.setup();
  open();
  await user.click(await selectInvoice(thb.id));
  await user.click(confirm());
  expect(await review().findByText("Receipt unavailable.")).toBeVisible();
  expect(review().getByText("Payment received. Payment ID: PE-TEST-1.")).toBeVisible();
  expect(review().queryByRole("link", { name: RECEIPT_NAME })).not.toBeInTheDocument();
  expect(confirm()).toBeDisabled();
});

it("keeps a denied receipt distinct from confirmed payment and does not read it again or post again", async () => {
  setupReceiptFlow();
  const getReceipt = vi.fn(() => new HttpResponse(null, { status: 403 }));
  server.use(http.get(PAYMENT_ENTRY, getReceipt));
  const fetchSpy = vi.spyOn(globalThis, "fetch");
  const user = userEvent.setup();
  open();
  await user.click(await selectInvoice(thb.id));
  await user.click(confirm());
  expect(await review().findByText("Receipt unavailable.")).toBeVisible();
  expect(review().getByText("Payment received. Payment ID: PE-TEST-1.")).toBeVisible();
  expect(review().queryByRole("link", { name: RECEIPT_NAME })).not.toBeInTheDocument();
  await user.click(confirm());
  expect(getReceipt).toHaveBeenCalledTimes(1);
  expect(fetchSpy.mock.calls.map(([url, init]) => [url, init?.method ?? "GET"])).toEqual([
    [NATIVE_BOOTSTRAP, "GET"],
    [`${SALES_INVOICE}/${thb.id}`, "GET"],
    [RECEIVE, "POST"],
    [PAYMENT_ENTRY, "GET"],
  ]);
});

it("does not read the receipt or show confirmation when payment response is malformed", async () => {
  setupReceiptFlow();
  const read = vi.fn(() => receipt());
  server.use(
    http.post(RECEIVE, () => HttpResponse.json({ message: { status: "received" } })),
    http.get(PAYMENT_ENTRY, read),
  );
  const user = userEvent.setup();
  open();
  await user.click(await selectInvoice(thb.id));
  await user.click(confirm());
  expect(await review().findByRole("alert")).toHaveTextContent(/outcome is uncertain/i);
  expect(confirm()).toBeDisabled();
  expect(read).not.toHaveBeenCalled();
  expect(review().queryByText(/Payment ID/)).not.toBeInTheDocument();
  expect(review().queryByRole("link", { name: RECEIPT_NAME })).not.toBeInTheDocument();
});

it.each(["invoice", "auth epoch"])("cancels a pending receipt and hides it after changing %s", async (change) => {
  setupReceiptFlow();
  let release!: () => void;
  const pending = new Promise<void>((resolve) => { release = resolve; });
  const read = vi.fn(async () => {
    await pending;
    return receipt();
  });
  server.use(http.get(PAYMENT_ENTRY, read));
  const fetchSpy = vi.spyOn(globalThis, "fetch");
  const user = userEvent.setup();
  open();
  await user.click(await selectInvoice(thb.id));
  await user.click(confirm());
  await waitFor(() => expect(read).toHaveBeenCalledTimes(1));
  expect(review().getByText("Payment received. Payment ID: PE-TEST-1.")).toBeVisible();
  expect(review().queryByRole("link", { name: RECEIPT_NAME })).not.toBeInTheDocument();
  const signal = fetchSpy.mock.calls.find(([url]) => url === PAYMENT_ENTRY)?.[1]?.signal;
  if (change === "auth epoch") {
    optIn({ sessionEpoch: "replacement-epoch" });
    await user.click(screen.getByRole("button", { name: "Refresh session" }));
    await waitFor(() => expect(list).toHaveBeenCalledTimes(2));
  }
  await user.click(await selectInvoice(anotherThb.id));
  expect(signal?.aborted).toBe(true);
  await act(async () => release());
  expect(review().getByText(anotherThb.customer)).toBeVisible();
  expect(review().queryByRole("link", { name: RECEIPT_NAME })).not.toBeInTheDocument();
  expect(review().queryByText("Receipt unavailable.")).not.toBeInTheDocument();
});

it.each([
  { outstanding_amount: 2800 },
  { customer: "OTHER-CUSTOMER" },
  { outstanding_amount: 2850.5001 },
  { outstanding_amount: 0 },
  { currency: "USD" },
  { status: "Paid" },
  { status: "Cancelled" },
  { docstatus: 0 },
  { name: anotherThb.id },
])("stops before posting when recheck fails or invoice changed (%j)", async (changed) => {
  optIn();
  list.mockResolvedValue({ rows: [thb], hasMore: false });
  server.use(http.get(`${SALES_INVOICE}/${thb.id}`, () => detail(changed)));
  const fetchSpy = vi.spyOn(globalThis, "fetch");
  const user = userEvent.setup();
  open();
  await user.click(await selectInvoice(thb.id));
  await user.click(confirm());
  expect(await review().findByRole("alert")).toHaveTextContent(/refresh.*review/i);
  expect(confirm()).toBeDisabled();
  expect(fetchSpy.mock.calls.map(([url]) => url)).toEqual([NATIVE_BOOTSTRAP, `${SALES_INVOICE}/${thb.id}`]);
  await user.click(review().getByRole("button", { name: "Refresh invoices" }));
  await user.click(await selectInvoice(thb.id));
  expect(list).toHaveBeenCalledTimes(2);
  expect(confirm()).toBeEnabled();
});

it("does not reuse a stale invoice snapshot after switching the selection away and back", async () => {
  optIn();
  list.mockResolvedValue({ rows: [thb, anotherThb], hasMore: false });
  const read = vi.fn(() => detail({ outstanding_amount: 2800 }));
  server.use(http.get(`${SALES_INVOICE}/${thb.id}`, read));
  const user = userEvent.setup();
  open();
  await user.click(await selectInvoice(thb.id));
  await user.click(confirm());
  await review().findByRole("alert");
  await user.click(await selectInvoice(anotherThb.id));
  expect(confirm()).toBeEnabled();
  await user.click(await selectInvoice(thb.id));
  expect(confirm()).toBeDisabled();
  expect(review().getByRole("alert")).toHaveTextContent(/refresh.*review/i);
  expect(read).toHaveBeenCalledTimes(1);
});

it("persists the uncertain stop across remount and does not dispatch a retry", async () => {
  optIn();
  list.mockResolvedValue({ rows: [thb], hasMore: false });
  const post = vi.fn(() => HttpResponse.error());
  const ack = vi.fn();
  const readReceipt = vi.fn(() => receipt());
  server.use(
    http.get(`${SALES_INVOICE}/${thb.id}`, () => detail()),
    http.post(RECEIVE, post),
    http.post(ACK, ack),
    http.get(PAYMENT_ENTRY, readReceipt),
  );
  const user = userEvent.setup();
  const first = open();
  await user.click(await selectInvoice(thb.id));
  await user.click(confirm());
  expect(await review().findByRole("alert")).toHaveTextContent("The outcome is uncertain. Do not retry");
  expect(confirm()).toBeDisabled();
  first.unmount();
  open();
  await user.click(await selectInvoice(thb.id));
  expect(review().getByRole("alert")).toHaveTextContent("The outcome is uncertain. Do not retry");
  expect(confirm()).toBeDisabled();
  await user.click(confirm());
  expect(post).toHaveBeenCalledTimes(1);
  expect(ack).not.toHaveBeenCalled();
  expect(readReceipt).not.toHaveBeenCalled();
});

it("cancels an old balance check when another invoice is selected", async () => {
  optIn();
  list.mockResolvedValue({ rows: [thb, anotherThb], hasMore: false });
  let release!: () => void;
  const pending = new Promise<void>((resolve) => { release = resolve; });
  const read = vi.fn(async () => {
    await pending;
    return detail();
  });
  const post = vi.fn(received);
  server.use(http.get(`${SALES_INVOICE}/${thb.id}`, read), http.post(RECEIVE, post));
  const fetchSpy = vi.spyOn(globalThis, "fetch");
  const user = userEvent.setup();
  open();
  await user.click(await selectInvoice(thb.id));
  await user.click(confirm());
  await waitFor(() => expect(read).toHaveBeenCalledTimes(1));
  const signal = fetchSpy.mock.calls.find(([url]) => url === `${SALES_INVOICE}/${thb.id}`)?.[1]?.signal;
  await user.click(await selectInvoice(anotherThb.id));
  expect(signal?.aborted).toBe(true);
  await act(async () => release());
  expect(review().getByText(anotherThb.customer)).toBeVisible();
  expect(post).not.toHaveBeenCalled();
});

it("suppresses a confirmed result from a previous invoice", async () => {
  optIn();
  list.mockResolvedValue({ rows: [thb, anotherThb], hasMore: false });
  let release!: () => void;
  const pending = new Promise<void>((resolve) => { release = resolve; });
  const post = vi.fn(async () => {
    await pending;
    return received();
  });
  const ack = vi.fn(() => HttpResponse.json({ message: { acknowledged: true } }));
  const readReceipt = vi.fn(() => receipt());
  server.use(
    http.get(`${SALES_INVOICE}/${thb.id}`, () => detail()),
    http.post(RECEIVE, post),
    http.post(ACK, ack),
    http.get(PAYMENT_ENTRY, readReceipt),
  );
  const user = userEvent.setup();
  open();
  await user.click(await selectInvoice(thb.id));
  await user.click(confirm());
  await waitFor(() => expect(post).toHaveBeenCalledTimes(1));
  await user.click(await selectInvoice(anotherThb.id));
  await act(async () => release());
  await waitFor(() => {
    expect(ack).not.toHaveBeenCalled();
    expect(localStorage.getItem(PAYMENT_LOCK)).toBeNull();
  });
  expect(review().getByText(anotherThb.customer)).toBeVisible();
  expect(screen.queryByText(/PE-TEST-1/)).not.toBeInTheDocument();
  expect(readReceipt).not.toHaveBeenCalled();
  expect(confirm()).toBeEnabled();
});

it("retains the uncertain lock when the auth epoch changes before a dispatched payment returns", async () => {
  optIn();
  list.mockResolvedValue({ rows: [thb, anotherThb], hasMore: false });
  let release!: () => void;
  const pending = new Promise<void>((resolve) => { release = resolve; });
  const post = vi.fn(async () => {
    await pending;
    return received();
  });
  const ack = vi.fn(() => HttpResponse.json({ message: { acknowledged: true } }));
  const readReceipt = vi.fn(() => receipt());
  const receive = vi.spyOn(financeWrite, "receivePayment");
  server.use(
    http.get(`${SALES_INVOICE}/${thb.id}`, () => detail()),
    http.post(RECEIVE, post),
    http.post(ACK, ack),
    http.get(PAYMENT_ENTRY, readReceipt),
  );
  const user = userEvent.setup();
  open();
  await user.click(await selectInvoice(thb.id));
  await user.click(confirm());
  await waitFor(() => expect(post).toHaveBeenCalledTimes(1));
  const outcome = receive.mock.results[0]!.value;

  optIn({ sessionEpoch: "replacement-epoch" });
  await user.click(screen.getByRole("button", { name: "Refresh session" }));
  await waitFor(() => expect(list).toHaveBeenCalledTimes(2));
  expect(review().queryByText(thb.customer)).not.toBeInTheDocument();
  expect(review().getByText("Select an invoice to review the full amount due.")).toBeVisible();

  await act(async () => {
    release();
    await expect(outcome).rejects.toMatchObject({ code: "uncertain" });
  });
  await user.click(await selectInvoice(anotherThb.id));
  expect(review().getByText(anotherThb.customer)).toBeVisible();
  expect(review().getByRole("alert")).toHaveTextContent("The outcome is uncertain. Do not retry");
  expect(confirm()).toBeDisabled();
  await user.click(confirm());
  expect(post).toHaveBeenCalledTimes(1);
  expect(ack).not.toHaveBeenCalled();
  expect(readReceipt).not.toHaveBeenCalled();
  expect(localStorage.getItem(PAYMENT_LOCK)).toBe("1");
  expect(screen.queryByText(/PE-TEST-1/)).not.toBeInTheDocument();
  expect(review().queryByRole("link", { name: RECEIPT_NAME })).not.toBeInTheDocument();
});

it("defaults to THB, discovers eligible currencies on demand, and resets review at each currency change", async () => {
  list.mockImplementation(async ({ currency }) => ({
    rows: currency === "THB" ? [thb, anotherThb] : currency === "USD" ? [usd] : [thb, usd],
    hasMore: false,
  }));
  const user = userEvent.setup();
  open();
  const button = await selectInvoice(thb.id);
  expect(currency()).toHaveValue("THB");
  expect(list).toHaveBeenCalledWith({ currency: "THB", search: "", offset: 0 }, expect.any(AbortSignal));
  expect(within(currency()).queryByRole("option", { name: "USD" })).not.toBeInTheDocument();
  expect(await selectInvoice(anotherThb.id)).toBeVisible();
  const row = within(screen.getByRole("row", { name: new RegExp(thb.id) }));
  expect(row.getByText(thb.customerName)).toBeVisible();
  expect(row.getByText(thb.customer)).toBeVisible();
  expect(row.getByRole("cell", { name: "Patient details unavailable" })).toBeVisible();
  expect(row.getByText(thb.postingDate)).toBeVisible();
  expect(row.getByText("THB 2,850.50")).toBeVisible();
  await user.click(button);
  expect(review().getByText("Patient details unavailable")).toBeVisible();
  await user.selectOptions(currency(), "All currencies");
  expect(review().queryByText(thb.customer)).not.toBeInTheDocument();
  await selectInvoice(usd.id);
  expect(list).toHaveBeenLastCalledWith({ currency: undefined, search: "", offset: 0 }, expect.any(AbortSignal));
  await user.selectOptions(currency(), "USD");
  await user.click(await selectInvoice(usd.id));
  expect(review().getByText("Patient details unavailable")).toBeVisible();
  expect(review().getByRole("textbox", { name: "Full amount due" })).toHaveValue("USD\u00a085.50");
});

it("keeps billing identity separate from unavailable patient details and never dispatches payment", async () => {
  list.mockResolvedValue({ rows: [thb, anotherThb], hasMore: false });
  const fetchSpy = vi.spyOn(globalThis, "fetch");
  const user = userEvent.setup();
  open();
  await user.click(await selectInvoice(thb.id));
  expect(review().getByText(thb.customerName)).toBeVisible();
  expect(review().getByText(thb.customer)).toBeVisible();
  expect(review().getByText("Patient").nextElementSibling).toHaveTextContent(/^Patient details unavailable$/);
  expect(review().getByText("THB 3,500.00")).toBeVisible();
  expect(review().getByLabelText("Full amount due")).toHaveAttribute("readonly");
  expect(review().queryByLabelText("Card terminal reference")).not.toBeInTheDocument();
  const method = review().getByLabelText("Payment method");
  expect(within(method).getAllByRole("option").map((option) => option.textContent))
    .toEqual(["Cash", "Credit Card"]);
  await user.selectOptions(method, "Credit Card");
  const terminal = review().getByLabelText("Card terminal reference");
  expect(terminal).toBeRequired();
  await user.type(terminal, "TERM-492218");
  await user.keyboard("{Enter}");
  const confirm = review().getByRole("button", { name: "Confirm full payment" });
  expect(confirm).toBeDisabled();
  expect(confirm).toHaveAccessibleDescription(/full-balance settlement.*same currency/i);
  await user.click(confirm);
  await user.click(await selectInvoice(anotherThb.id));
  expect(review().getByText(anotherThb.customer)).toBeVisible();
  expect(review().getByText("Patient details unavailable")).toBeVisible();
  expect(review().queryByText(thb.customer)).not.toBeInTheDocument();
  expect(review().queryByText(/TERM-492218/)).not.toBeInTheDocument();
  expect(screen.queryByTestId("payment-write-form")).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: RECEIPT_NAME })).not.toBeInTheDocument();
  expect(screen.queryByText("Demo data", { exact: true })).not.toBeInTheDocument();
  expect(fetchSpy.mock.calls.map(([url, init]) => [url, init?.method ?? "GET"]))
    .toEqual([[NATIVE_BOOTSTRAP, "GET"]]);
});

it("pages bounded results and searches server-side using invoice ID or billing customer", async () => {
  const batch = Array.from({ length: 25 }, (_, index) => ({
    ...thb, id: `ACC-SINV-2026-00${201 + index}`,
  }));
  list.mockImplementation(async ({ search, offset }) => ({
    rows: search === anotherThb.customer ? [anotherThb] : search === thb.id ? [thb] : offset ? [anotherThb] : batch,
    hasMore: !search && !offset,
  }));
  const user = userEvent.setup();
  open();
  await selectInvoice(batch[24]!.id);
  await user.click(screen.getByRole("button", { name: "Next" }));
  await user.click(await selectInvoice(anotherThb.id));
  expect(list).toHaveBeenLastCalledWith({ currency: "THB", search: "", offset: 25 }, expect.any(AbortSignal));
  const search = screen.getByRole("searchbox", { name: "Invoice number, customer name or customer ID" });
  await user.type(search, `${anotherThb.customer}{Enter}`);
  await selectInvoice(anotherThb.id);
  expect(list).toHaveBeenLastCalledWith({ currency: "THB", search: anotherThb.customer, offset: 0 }, expect.any(AbortSignal));
  expect(review().queryByText(anotherThb.customer)).not.toBeInTheDocument();
  await user.clear(search);
  await user.type(search, `${thb.id}{Enter}`);
  await selectInvoice(thb.id);
  expect(list).toHaveBeenLastCalledWith({ currency: "THB", search: thb.id, offset: 0 }, expect.any(AbortSignal));
});

it("distinguishes an empty THB list from a denied read and never substitutes demo records", async () => {
  list.mockResolvedValueOnce({ rows: [], hasMore: false })
    .mockRejectedValueOnce(new ReadError("permission"));
  open();
  expect(await screen.findByText("No unpaid submitted invoices match.")).toBeVisible();
  await userEvent.selectOptions(currency(), "All currencies");
  expect(await screen.findByRole("alert")).toHaveTextContent("You don’t have permission to view unpaid invoices.");
  expect(screen.queryByRole("table")).not.toBeInTheDocument();
  expect(screen.queryByText("Demo data", { exact: true })).not.toBeInTheDocument();
});

it("does not read invoices for a native user without the cashier role", async () => {
  optIn({ role: "ADM" });
  const fetchSpy = vi.spyOn(globalThis, "fetch");
  open();
  expect(await screen.findByRole("alert")).toHaveTextContent("You don’t have permission to view unpaid invoices.");
  expect(list).not.toHaveBeenCalled();
  expect(fetchSpy.mock.calls.map(([url, init]) => [url, init?.method ?? "GET"]))
    .toEqual([[NATIVE_BOOTSTRAP, "GET"]]);
});

it("aborts and ignores stale filter results and clears all invoice state on session revocation", async () => {
  let release!: (outcome: { rows: (typeof usd)[]; hasMore: boolean }) => void;
  const slow = new Promise((resolve) => { release = resolve; });
  list.mockResolvedValue({ rows: [thb], hasMore: false }).mockReturnValueOnce(slow);
  const user = userEvent.setup();
  open();
  await waitFor(() => expect(list).toHaveBeenCalledTimes(1));
  const old = list.mock.calls[0]![1] as AbortSignal;
  await user.selectOptions(currency(), "All currencies");
  await user.click(await selectInvoice(thb.id));
  expect(old.aborted).toBe(true);
  await act(async () => release({ rows: [usd], hasMore: false }));
  expect(screen.queryByRole("button", { name: `Select ${usd.id}` })).not.toBeInTheDocument();
  expect(within(currency()).queryByRole("option", { name: "USD" })).not.toBeInTheDocument();
  server.use(http.get(NATIVE_BOOTSTRAP, () => nativeSession("ADM")));
  await user.click(screen.getByRole("button", { name: "Refresh session" }));
  expect(await screen.findByRole("alert")).toBeVisible();
  expect(screen.queryByText(thb.customer)).not.toBeInTheDocument();
  expect(screen.queryByRole("table")).not.toBeInTheDocument();
});

it("drops discovered currencies and an in-flight page on a new auth generation", async () => {
  let release!: (outcome: { rows: (typeof usd)[]; hasMore: boolean }) => void;
  const slow = new Promise((resolve) => { release = resolve; });
  list.mockResolvedValueOnce({ rows: [], hasMore: false })
    .mockResolvedValueOnce({ rows: [usd], hasMore: true })
    .mockReturnValueOnce(slow)
    .mockResolvedValueOnce({ rows: [thb], hasMore: false });
  const user = userEvent.setup();
  open();
  await screen.findByText("No unpaid submitted invoices match.");
  await user.selectOptions(currency(), "All currencies");
  await user.click(await selectInvoice(usd.id));
  expect(within(currency()).getByRole("option", { name: "USD" })).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Next" }));
  await waitFor(() => expect(list).toHaveBeenCalledTimes(3));
  const pending = list.mock.calls[2]![1] as AbortSignal;
  await user.click(screen.getByRole("button", { name: "Refresh session" }));
  await selectInvoice(thb.id);
  expect(pending.aborted).toBe(true);
  await act(async () => release({ rows: [usd], hasMore: false }));
  expect(currency()).toHaveValue("THB");
  expect(within(currency()).queryByRole("option", { name: "USD" })).not.toBeInTheDocument();
  expect(review().queryByText(usd.id)).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: `Select ${usd.id}` })).not.toBeInTheDocument();
});
