import { act, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { Link, Route, Routes } from "react-router-dom";
import { ROUTES } from "../../app/routes";
import { useSession } from "../../app/SessionProvider";
import { LOCALE_KEY } from "../../i18n/locale-storage";
import { server } from "../../test/msw/server";
import { NATIVE_BOOTSTRAP } from "../../test/network-spy";
import { renderWithFixtures } from "../../test/render";
import { setClinicRequestContext } from "../../transport/native/frappe";
import { PharmacyReceivePage } from "./PharmacyReceivePage";
import { SupplierInvoiceDraft } from "./SupplierInvoiceDraft";

const { detail, methods, submit, pay, status, preview, save, SettlementError } = vi.hoisted(() => ({
  detail: vi.fn(), methods: vi.fn(), submit: vi.fn(), pay: vi.fn(), status: vi.fn(),
  preview: vi.fn(), save: vi.fn(),
  SettlementError: class extends Error {
    constructor(readonly kind: "denied" | "rejected") { super(kind); }
  },
}));
vi.mock("../../transport/native/supplier-settlement", () => ({
  readSupplierInvoiceDetail: detail, readSupplierMethods: methods, submitSupplierInvoice: submit,
  paySupplier: pay, readSupplierPayment: status, SupplierSettlementError: SettlementError,
}));
vi.mock("../../transport/native/supplier-invoices", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../transport/native/supplier-invoices")>()),
  previewSupplierInvoice: preview, saveSupplierInvoice: save, readSupplierInvoice: vi.fn(),
  SupplierInvoiceError: class extends Error {},
}));
vi.mock("./NativeReceiptWorkspace", () => ({ NativeReceiptWorkspace: () => null }));

const draft = {
  invoice: "PINV-1", modified: "draft-v1", docstatus: 0, company: "Clinic", supplier: "SUP-X",
  bill_no: "BILL-99", bill_date: "2026-12-16", receipt: "PR-1", receipt_item: "PRI-1",
  item_code: "GAUZE", uom: "Box", qty: 2, rate: 50, grand_total: 100, currency: "THB",
  outstanding: null, can_submit: true, can_pay: false,
};
const posted = { ...draft, docstatus: 1, modified: "posted-v2", outstanding: 100, can_submit: false, can_pay: true };
const partial = {
  invoice: "PINV-1", modified: "posted-v2", outstanding: 100, method: "Bank", account: "Bank - CL",
  amount: 40, date: "2026-12-16", reference: "REF-1",
};
const recorded = { ...partial, modified: "paid-v3", outstanding: 57.25, payment: "PAY-1" };
const title = "Supplier invoices and payments";

beforeEach(() => {
  vi.resetAllMocks();
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  localStorage.setItem(LOCALE_KEY, "en");
  detail.mockResolvedValue(draft);
  methods.mockResolvedValue([{ method: "Bank", account: "Bank - CL" }]);
  submit.mockResolvedValue(posted);
  pay.mockResolvedValue(recorded);
});
afterEach(() => {
  vi.unstubAllEnvs();
  localStorage.removeItem(LOCALE_KEY);
});
function AuthenticatedDraft() {
  const { status: auth } = useSession();
  return auth === "authenticated"
    ? <SupplierInvoiceDraft source={{ receipt: "PR-1", receipt_modified: "receipt-version" }} onLock={() => {}} />
    : null;
}
function open(query = "", includeDraft = false, epoch = "settle-epoch") {
  server.use(http.get(NATIVE_BOOTSTRAP, () => HttpResponse.json({ message: {
    mode: "live", sessionEpoch: epoch, csrfToken: "csrf",
    user: { id: "pharmacy@example.test", displayName: "Pharmacy", roles: ["PHA"] },
    eligibleWorkspaces: ["PHA"], capabilities: {},
  } })));
  return renderWithFixtures(<>
    <Link to="/elsewhere">Leave receive page</Link>
    <Link to={ROUTES.pharmacyReceive}>Return to receive page</Link>
    <Routes>
      <Route path={ROUTES.pharmacyReceive} element={<PharmacyReceivePage />} />
      <Route path="/elsewhere" element={<p>Outside receive page</p>} />
    </Routes>
    {includeDraft && <AuthenticatedDraft />}
  </>, { role: "PHA", sessionMode: "live", path: ROUTES.pharmacyReceive + query });
}
async function find(user: ReturnType<typeof userEvent.setup>) {
  const panel = within(await screen.findByRole("region", { name: title }));
  await user.type(panel.getByLabelText("Purchase invoice number"), "  PINV-1  ");
  await user.click(panel.getByRole("button", { name: "Find purchase invoice" }));
  expect(detail).toHaveBeenCalledWith({ invoice: "PINV-1" }, expect.any(AbortSignal));
  await panel.findByText("BILL-99");
  return panel;
}
async function reviewPayment(user: ReturnType<typeof userEvent.setup>, panel: ReturnType<typeof within>, amount = "40") {
  await user.click(await panel.findByRole("button", { name: "Record payment already made" }));
  await user.selectOptions(await panel.findByLabelText("Payment method"), "Bank");
  expect(panel.getByText("Bank - CL")).toBeVisible();
  await user.type(panel.getByLabelText("Amount paid"), amount);
  await user.type(panel.getByLabelText("Payment date"), "2026-12-16");
  await user.type(panel.getByLabelText("External payment reference"), " REF-1 ");
  await user.click(panel.getByRole("button", { name: "Review payment record" }));
}

it("reviews and submits the exact draft only after confirmation", async () => {
  const user = userEvent.setup();
  open();
  const panel = await find(user);
  expect(panel.getByText("PR-1")).toBeVisible();
  expect(panel.queryByRole("button", { name: "Record payment already made" })).not.toBeInTheDocument();
  await user.click(panel.getByRole("button", { name: "Review invoice submission" }));
  expect(submit).not.toHaveBeenCalled();
  await user.click(panel.getByRole("button", { name: "Confirm and submit invoice" }));
  expect(submit).toHaveBeenCalledExactlyOnceWith({ invoice: "PINV-1", modified: "draft-v1" });
  expect(await panel.findByText("Outstanding balance")).toBeVisible();
});

it.each(["submit", "pay"] as const)("keeps in-flight %s locked across route remount and recovers only by exact lookup", async (write) => {
  const user = userEvent.setup();
  const payCase = write === "pay";
  let finish!: (result: unknown) => void;
  (payCase ? pay : submit).mockImplementationOnce(() => new Promise((resolve) => { finish = resolve; }));
  if (payCase) {
    detail.mockResolvedValue(posted);
    status.mockResolvedValueOnce({ ...recorded, account: "Other" }).mockResolvedValueOnce(recorded);
  } else {
    detail.mockResolvedValueOnce(draft).mockResolvedValueOnce(draft).mockResolvedValueOnce(posted);
  }
  open();
  const first = await find(user);
  if (payCase) await reviewPayment(user, first);
  else await user.click(first.getByRole("button", { name: "Review invoice submission" }));
  await user.click(first.getByRole("button", { name: payCase ? "Confirm and record payment" : "Confirm and submit invoice" }));
  await user.click(screen.getByRole("link", { name: "Leave receive page" }));
  expect(screen.queryByRole("region", { name: title })).not.toBeInTheDocument();
  await user.click(screen.getByRole("link", { name: "Return to receive page" }));
  const returned = within(await screen.findByRole("region", { name: title }));
  expect(returned.getByLabelText("Purchase invoice number")).toBeDisabled();
  expect(returned.getByLabelText("Purchase invoice number")).toHaveValue("PINV-1");
  expect(returned.queryByRole("button", { name: /confirm and/i })).not.toBeInTheDocument();
  expect(payCase ? status : detail).toHaveBeenCalledTimes(payCase ? 0 : 1);
  await act(async () => finish(payCase ? recorded : posted));
  const check = returned.getByRole("button", { name: payCase ? "Check payment status" : "Check invoice submission" });
  expect(check).toBeEnabled();
  await user.click(check);
  expect(await returned.findByRole("alert")).toHaveTextContent(/still unknown/i);
  expect(returned.getByRole("button", { name: "Find purchase invoice" })).toBeDisabled();
  await user.click(check);
  expect(await returned.findByText(payCase ? "PAY-1" : "Outstanding balance")).toBeVisible();
  expect(payCase ? status : detail).toHaveBeenLastCalledWith(payCase ? partial : { invoice: "PINV-1" }, expect.any(AbortSignal));
  expect(payCase ? pay : submit).toHaveBeenCalledTimes(1);
});

it("does not reuse an unresolved write in a different authenticated session", async () => {
  const user = userEvent.setup();
  let fail!: (reason: Error) => void;
  submit.mockImplementationOnce(() => new Promise((_, reject) => { fail = reject; }));
  const first = open();
  const initial = await find(user);
  await user.click(initial.getByRole("button", { name: "Review invoice submission" }));
  await user.click(initial.getByRole("button", { name: "Confirm and submit invoice" }));
  first.unmount();
  open("", false, "different-epoch");
  const different = within(await screen.findByRole("region", { name: title }));
  expect(different.getByLabelText("Purchase invoice number")).toBeEnabled();
  expect(different.getByLabelText("Purchase invoice number")).toHaveValue("");
  await act(async () => fail(new Error("lost response")));
  expect(different.getByLabelText("Purchase invoice number")).toBeEnabled();
  expect(different.queryByRole("button", { name: "Check invoice submission" })).not.toBeInTheDocument();
  expect(submit).toHaveBeenCalledTimes(1);
});

it.each([["submit", "rejected"], ["pay", "denied"]] as const)(
  "releases a detached %s once ERPNext definitively marks it %s",
  async (write, kind) => {
    const user = userEvent.setup();
    const payCase = write === "pay";
    let fail!: (reason: Error) => void;
    const dispatch = payCase ? pay : submit;
    dispatch.mockImplementationOnce(() => new Promise((_, reject) => { fail = reject; }));
    if (payCase) detail.mockResolvedValue(posted);
    open();
    const panel = await find(user);
    if (payCase) await reviewPayment(user, panel);
    else await user.click(panel.getByRole("button", { name: "Review invoice submission" }));
    await user.click(panel.getByRole("button", { name: payCase ? "Confirm and record payment" : "Confirm and submit invoice" }));
    await user.click(screen.getByRole("link", { name: "Leave receive page" }));
    if (payCase) {
      await user.click(screen.getByRole("link", { name: "Return to receive page" }));
      expect(within(await screen.findByRole("region", { name: title })).getByLabelText("Purchase invoice number")).toBeDisabled();
    }
    await act(async () => fail(new SettlementError(kind)));
    if (!payCase) await user.click(screen.getByRole("link", { name: "Return to receive page" }));
    const returned = within(await screen.findByRole("region", { name: title }));
    const search = returned.getByLabelText("Purchase invoice number");
    expect(search).toBeEnabled();
    expect(returned.queryByRole("button", { name: /check (?:invoice submission|payment status)/i })).not.toBeInTheDocument();
    await user.type(search, "PINV-1");
    await user.click(returned.getByRole("button", { name: "Find purchase invoice" }));
    expect(await returned.findByText("BILL-99")).toBeVisible();
    expect(dispatch).toHaveBeenCalledTimes(1);
    expect(status).not.toHaveBeenCalled();
  },
);

it.each([["partial", "40", 57.25], ["full", "100", 0]])(
  "records %s external payment and displays native outstanding", async (_, amount, outstanding) => {
    const user = userEvent.setup();
    detail.mockResolvedValue(posted);
    pay.mockResolvedValue({ ...recorded, amount: Number(amount), outstanding });
    open();
    const panel = await find(user);
    await reviewPayment(user, panel, amount);
    expect(pay).not.toHaveBeenCalled();
    expect(panel.getByText(/does not transfer money/i)).toBeVisible();
    await user.click(panel.getByRole("button", { name: "Confirm and record payment" }));
    expect(pay).toHaveBeenCalledExactlyOnceWith({ ...partial, amount: Number(amount) });
    expect(await panel.findByText("PAY-1")).toBeVisible();
    expect(panel.getByText("Outstanding balance").parentElement).toHaveTextContent(`${outstanding} THB`);
    if (!outstanding) expect(panel.queryByRole("button", { name: "Record payment already made" })).not.toBeInTheDocument();
  },
);

it("locks lookup and payment dispatch until recovery confirms the exact reference", async () => {
  const user = userEvent.setup();
  detail.mockResolvedValue(posted);
  let reject!: (error: Error) => void;
  pay.mockImplementationOnce(() => new Promise((_, fail) => { reject = fail; }));
  status.mockResolvedValueOnce(null).mockResolvedValueOnce({ ...recorded, reference: "WRONG" })
    .mockResolvedValueOnce(recorded);
  open();
  const panel = await find(user);
  await reviewPayment(user, panel);
  await user.dblClick(panel.getByRole("button", { name: "Confirm and record payment" }));
  expect(pay).toHaveBeenCalledTimes(1);
  expect(panel.getByLabelText("Purchase invoice number")).toBeDisabled();
  await act(async () => reject(new Error("lost response")));
  for (const _ of [null, "mismatch"]) {
    await user.click(panel.getByRole("button", { name: "Check payment status" }));
    expect(await panel.findByRole("alert")).toHaveTextContent(/still unknown/i);
    expect(panel.getByRole("button", { name: "Find purchase invoice" })).toBeDisabled();
  }
  await user.click(panel.getByRole("button", { name: "Check payment status" }));
  expect(await panel.findByText("PAY-1")).toBeVisible();
  expect(status).toHaveBeenLastCalledWith(partial, expect.any(AbortSignal));
  expect(pay).toHaveBeenCalledTimes(1);
});

it("holds an unknown submission until the same invoice is confirmed submitted", async () => {
  const user = userEvent.setup();
  submit.mockRejectedValueOnce(new Error("lost response"));
  detail.mockResolvedValueOnce(draft).mockResolvedValueOnce(draft)
    .mockResolvedValueOnce({ ...posted, invoice: "PINV-OTHER" }).mockResolvedValueOnce(posted);
  open();
  const panel = await find(user);
  await user.click(panel.getByRole("button", { name: "Review invoice submission" }));
  await user.click(panel.getByRole("button", { name: "Confirm and submit invoice" }));
  for (const _ of ["draft", "mismatch"]) {
    await user.click(await panel.findByRole("button", { name: "Check invoice submission" }));
    expect(await panel.findByRole("alert")).toHaveTextContent(/still unknown/i);
    expect(panel.getByLabelText("Purchase invoice number")).toBeDisabled();
  }
  await user.click(panel.getByRole("button", { name: "Check invoice submission" }));
  expect(await panel.findByText("Outstanding balance")).toBeVisible();
  expect(detail).toHaveBeenLastCalledWith({ invoice: "PINV-1" }, expect.any(AbortSignal));
  expect(submit).toHaveBeenCalledTimes(1);
});

it("reviews all invoice rows and keeps a lost submission locked until exact multiline readback", async () => {
  const { receipt_item, item_code, qty, uom, rate, ...header } = draft;
  const first = { receipt_item, item_code, qty, uom, rate };
  const second = { receipt_item: "PRI-2", item_code, qty: 7, uom: "Pack", rate: 11.25 };
  const items = [first, second];
  const bill = { ...header, items, grand_total: 173 };
  const submitted = { ...bill, items: items.map((item) => ({ ...item })), modified: posted.modified,
    docstatus: 1, outstanding: 173, can_submit: false, can_pay: true };
  submit.mockRejectedValueOnce(new Error("lost response"));
  detail.mockResolvedValueOnce(bill)
    .mockResolvedValueOnce({ ...submitted, items: [first, { ...second, rate: 12.25 }] })
    .mockResolvedValueOnce({ ...submitted, modified: bill.modified })
    .mockResolvedValueOnce(submitted);
  open();
  const user = userEvent.setup();
  const panel = await find(user);
  await user.click(panel.getByRole("button", { name: "Review invoice submission" }));
  const rows = within(panel.getByRole("list", { name: "Receipt items" })).getAllByRole("listitem");
  expect(rows).toHaveLength(2);
  expect(rows[0]).toHaveTextContent(/GAUZE.*2 Box.*50 THB/);
  expect(rows[1]).toHaveTextContent(/GAUZE.*7 Pack.*11\.25 THB/);
  expect(panel.getByText("173 THB")).toBeVisible();
  second.rate = 12.25;
  await user.click(panel.getByRole("button", { name: "Confirm and submit invoice" }));
  for (const _ of ["changed line", "stale version"]) {
    await user.click(await panel.findByRole("button", { name: "Check invoice submission" }));
    expect(await panel.findByRole("alert")).toHaveTextContent(/still unknown/i);
    expect(panel.queryByRole("button", { name: "Confirm and submit invoice" })).not.toBeInTheDocument();
  }
  await user.click(panel.getByRole("button", { name: "Check invoice submission" }));
  expect(await panel.findByText("Outstanding balance")).toBeVisible();
  expect(submit).toHaveBeenCalledExactlyOnceWith({ invoice: bill.invoice, modified: bill.modified });
});

it("uses existing Thai receipt item labels for each settlement row", async () => {
  const { receipt_item, item_code, qty, uom, rate, ...header } = draft;
  const first = { receipt_item, item_code, qty, uom, rate };
  detail.mockResolvedValueOnce({ ...header, items: [first, { ...first, receipt_item: "PRI-2", uom: "Pack" }] });
  localStorage.setItem(LOCALE_KEY, "th");
  open("?invoice=PINV-1");
  const rows = within(await screen.findByRole("list", { name: "สินค้าในใบรับ" })).getAllByRole("listitem");
  expect(rows).toHaveLength(2);
  expect(rows[0]).toHaveTextContent(/สินค้า.*GAUZE.*จำนวน.*2 Box.*ราคาต่อหน่วย.*50 THB/);
  expect(rows[1]).toHaveTextContent(/สินค้า.*GAUZE.*จำนวน.*2 Pack.*ราคาต่อหน่วย.*50 THB/);
});

it("blocks a reviewed payment after the active session changes", async () => {
  const user = userEvent.setup();
  detail.mockResolvedValue(posted);
  open();
  const panel = await find(user);
  await reviewPayment(user, panel);
  setClinicRequestContext({ workspace: "PHA", sessionEpoch: "changed" });
  await user.click(panel.getByRole("button", { name: "Confirm and record payment" }));
  expect(await panel.findByRole("alert")).toHaveTextContent(/session changed/i);
  expect(pay).not.toHaveBeenCalled();
});

it("links a saved draft to exact invoice lookup without resetting an unknown write", async () => {
  const user = userEvent.setup();
  const source = { receipt: "PR-1", receipt_modified: "receipt-version" };
  const invoice = { ...source, ...draft };
  preview.mockResolvedValue({ ...invoice, name: null, modified: null, bill_no: null, bill_date: null });
  save.mockResolvedValue({ ...invoice, name: "PINV-2", bill_no: "OTHER-BILL" });
  submit.mockRejectedValueOnce(new Error("lost response"));
  open("", true);
  const panel = await find(user);
  await user.click(panel.getByRole("button", { name: "Review invoice submission" }));
  await user.click(panel.getByRole("button", { name: "Confirm and submit invoice" }));
  await panel.findByRole("button", { name: "Check invoice submission" });
  const draftPanel = within(screen.getByRole("region", { name: "Supplier invoice draft" }));
  await user.click(draftPanel.getByRole("button", { name: "Preview supplier invoice" }));
  await user.type(await draftPanel.findByLabelText("Supplier bill number"), "OTHER-BILL");
  await user.type(draftPanel.getByLabelText("Supplier bill date"), "2026-12-16");
  await user.click(draftPanel.getByRole("button", { name: "Review invoice draft" }));
  await user.click(draftPanel.getByRole("button", { name: "Confirm and save draft" }));
  await user.click(await draftPanel.findByRole("link", { name: "Open purchase invoice" }));
  expect(panel.getByRole("button", { name: "Check invoice submission" })).toBeVisible();
  expect(detail).toHaveBeenCalledTimes(1);
  detail.mockResolvedValueOnce(posted).mockResolvedValueOnce({ ...draft, invoice: "PINV-2" });
  await user.click(panel.getByRole("button", { name: "Check invoice submission" }));
  await panel.findByText("Outstanding balance");
  await user.click(draftPanel.getByRole("link", { name: "Open purchase invoice" }));
  expect(detail).toHaveBeenLastCalledWith({ invoice: "PINV-2" }, expect.any(AbortSignal));
});
