import { webcrypto } from "node:crypto";
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { ROUTES } from "../../app/routes";
import { useSession } from "../../app/SessionProvider";
import { LOCALE_KEY } from "../../i18n/locale-storage";
import { server } from "../../test/msw/server";
import { NATIVE_BOOTSTRAP } from "../../test/network-spy";
import { renderWithFixtures } from "../../test/render";
import { setClinicRequestContext } from "../../transport/native/frappe";
import {
  mapPurchaseReceiptFromOrder,
  readNativeProcurementDraft,
  readPurchaseOrderReceiptSource,
} from "../../transport/native/native-procurement-mapping";
import { PoReceiptError } from "../../transport/native/po-receipts";
import { readPurchasePermission } from "../../transport/native/purchase-permission";
import { clearNativeCsrfToken } from "../../transport/native/session";
import { PharmacyReceivePage } from "./PharmacyReceivePage";

vi.mock("../../transport/native/native-procurement-mapping");
vi.mock("../../transport/native/purchase-permission");
const invoice = vi.hoisted(() => ({ preview: vi.fn(), save: vi.fn(), read: vi.fn() }));
vi.mock("../../transport/native/supplier-invoices", () => ({
  previewSupplierInvoice: invoice.preview,
  saveSupplierInvoice: invoice.save,
  readSupplierInvoice: invoice.read,
  SupplierInvoiceError: class extends Error {},
}));
const { preview, save, status, submit } = vi.hoisted(() => ({
  preview: vi.fn(), save: vi.fn(), status: vi.fn(), submit: vi.fn(),
}));
vi.mock("../../transport/native/po-receipts", async (importOriginal) => ({
  ...await importOriginal<typeof import("../../transport/native/po-receipts")>(),
  previewPoReceipt: preview,
  savePoReceipt: save,
  readPoReceipt: status,
  submitPoReceipt: submit,
}));
vi.mock("./NativeReceiptWorkspace", () => ({
  NativeReceiptWorkspace: () => <h2>Existing receipt workspace</h2>,
}));
vi.mock("./NativeReceiptItems", () => ({
  NativeReceiptItems: () => <h2>Legacy receipt items</h2>,
}));

const read = vi.mocked(readPurchaseOrderReceiptSource);
const permission = vi.mocked(readPurchasePermission);
const map = vi.mocked(mapPurchaseReceiptFromOrder);
const snapshot = vi.mocked(readNativeProcurementDraft);
const source = {
  purchaseOrder: "PO-1",
  supplier: "SUP-NATIVE",
  items: [
    { lineId: "LINE-1", itemCode: "GAUZE", label: "Warehouse order" },
    { lineId: "LINE-2", itemCode: "GAUZE" },
  ],
};
const title = "Prepare receipt from purchase order";
const draft = { doctype: "Purchase Receipt", docstatus: 0 } as const;
const base = {
  purchase_order: "PO-1", purchase_order_item: "LINE-2", po_modified: "po-version",
  company: "Clinic", supplier: "SUP-NATIVE", item_code: "GAUZE",
};
const availability = {
  ...base, name: null, modified: null, supplier_delivery_note: null, docstatus: 0,
  qty: 1.25, warehouse: "WH-NATIVE", uom: "Box", can_submit: false,
};
const saved = {
  ...availability, name: "PR-1", modified: "draft-version", supplier_delivery_note: "DN-1",
  qty: 0.5, can_submit: true,
};
const receiptInput = { ...base, supplier_delivery_note: "DN-1", qty: 0.5, warehouse: "WH-NATIVE" };
const manual = { ...availability, batch_mode: "manual", rate: 12.5, currency: "THB" };
const lotMethod = "/api/method/clinic_ui.api.purchase_receipts.";
const linkedDraft = {
  ...base, name: "PR-MANUAL", version: "lot-version", docstatus: 0, supplier_delivery_note: "DN-1",
  warehouse: manual.warehouse, stock_uom: manual.uom, currency: manual.currency, rate: manual.rate,
  qty: manual.qty, net_total: 15.625, grand_total: 15.625, posting_date: "2026-12-31",
  can_save: true, can_submit: true,
  lots: [{ batch_no: "LOT-A", qty: 0.75, expiry_date: null }, { batch_no: "LOT-B", qty: 0.5, expiry_date: null }],
};

beforeEach(() => {
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  localStorage.setItem(LOCALE_KEY, "en");
  vi.resetAllMocks();
  read.mockResolvedValue(source);
  permission.mockResolvedValue(true);
  map.mockResolvedValue(draft);
  snapshot.mockReturnValue({ items: [{
    purchase_order: "PO-1", purchase_order_item: "LINE-2", item_code: "GAUZE",
    qty: 1.25, uom: "Box", warehouse: "WH-NATIVE",
  }] });
});

afterEach(() => {
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
  clearNativeCsrfToken();
  localStorage.removeItem(LOCALE_KEY);
});

function SessionReady() {
  const { status } = useSession();
  return status === "authenticated" ? <output>Native session authenticated</output> : null;
}

async function enterManualLots(user: ReturnType<typeof userEvent.setup>) {
  vi.stubGlobal("crypto", webcrypto);
  read.mockResolvedValue({ ...source, company: base.company, modified: base.po_modified });
  preview.mockResolvedValue(manual);
  server.use(http.post(`${lotMethod}lot_options`, () => HttpResponse.json({ message: {
    item_code: base.item_code, stock_uom: manual.uom,
    lots: [{ name: "LOT-A", expiry_date: null }, { name: "LOT-B", expiry_date: null }], has_more: false,
  } })));
  open();
  const panel = await findSource(user);
  await user.selectOptions(panel.getByLabelText("Purchase order line"), base.purchase_order_item);
  await user.type(panel.getByLabelText("Supplier delivery note"), "DN-1");
  await user.click(panel.getByRole("button", { name: "Prepare review" }));
  expect(await panel.findByText("THB 12.5")).toBeVisible();
  expect(preview).toHaveBeenCalledExactlyOnceWith(base, expect.any(AbortSignal));
  expect(panel.queryByText(/ERPNext assigns the batch/)).not.toBeInTheDocument();
  await user.click(panel.getByRole("button", { name: "Add lot" }));
  await user.click(await panel.findByRole("button", { name: /^LOT-A/ }));
  const first = panel.getByRole("spinbutton", { name: /assigned quantity/i });
  await user.clear(first);
  await user.type(first, "0.75");
  expect(panel.getByRole("button", { name: "Review draft" })).toBeDisabled();
  await user.click(panel.getByRole("button", { name: "Add lot" }));
  await user.click(await panel.findByRole("button", { name: /^LOT-B/ }));
  await user.click(panel.getByRole("button", { name: "Review draft" }));
  return panel;
}

it("saves the selected duplicate line and posts only after separate confirmation", async () => {
  const writes = vi.fn();
  const posts = vi.fn();
  server.use(
    http.post(`${lotMethod}save_lot_draft`, async ({ request }) => {
      writes(await request.json());
      return HttpResponse.json({ message: linkedDraft });
    }),
    http.post(`${lotMethod}submit_lot_draft`, async ({ request }) => {
      posts(await request.json());
      return HttpResponse.json({ message: {
        ...linkedDraft, docstatus: 1, version: "posted", po_modified: "po-updated", can_save: false, can_submit: false,
      } });
    }),
  );
  const user = userEvent.setup();
  const panel = await enterManualLots(user);
  expect(writes).not.toHaveBeenCalled();
  await user.click(panel.getByRole("button", { name: "Save draft" }));
  await user.click(await panel.findByRole("button", { name: "Review posting" }));
  expect(panel.getByText("Posting adds the quantities shown above to their assigned lots.")).toBeVisible();
  expect(writes).toHaveBeenCalledExactlyOnceWith({
    ...base, supplier_delivery_note: "DN-1", warehouse: manual.warehouse, stock_uom: manual.uom,
    qty: manual.qty, rate: manual.rate, lots: [{ batch_no: "LOT-A", qty: 0.75 }, { batch_no: "LOT-B", qty: 0.5 }],
  });
  expect(posts).not.toHaveBeenCalled();
  expect(save).not.toHaveBeenCalled();
  expect(submit).not.toHaveBeenCalled();
  await user.click(panel.getByRole("button", { name: "Confirm and post receipt" }));
  expect(await panel.findByRole("heading", { name: "Posted · Read-only" })).toBeVisible();
  expect(posts).toHaveBeenCalledExactlyOnceWith({ name: linkedDraft.name, version: linkedDraft.version });
});

it("checks a lost save by exact delivery and child without offering a second write", async () => {
  const writes = vi.fn();
  const checks = vi.fn();
  server.use(
    http.post(`${lotMethod}save_lot_draft`, () => { writes(); return HttpResponse.error(); }),
    http.post(`${lotMethod}lot_status`, async ({ request }) => {
      checks(await request.json());
      return HttpResponse.json({ message: {
        ...linkedDraft, purchase_order_item: checks.mock.calls.length === 1 ? "LINE-1" : base.purchase_order_item,
        po_modified: "read-revision", can_save: false, can_submit: false,
      } });
    }),
  );
  const user = userEvent.setup();
  const panel = await enterManualLots(user);
  await user.click(panel.getByRole("button", { name: "Save draft" }));
  expect(await panel.findByText(/Draft save couldn’t be confirmed/)).toBeVisible();
  expect(panel.getByLabelText("Purchase order line")).toBeDisabled();
  const check = panel.getByRole("button", { name: "Find receipt by delivery reference" });
  await user.click(check);
  expect(await panel.findByRole("alert")).toHaveTextContent(/Draft save couldn’t be confirmed/);
  expect(panel.queryByText(linkedDraft.name)).not.toBeInTheDocument();
  await user.click(check);
  expect(await panel.findByRole("heading", { name: "Draft · Read-only" })).toBeVisible();
  expect(checks.mock.calls).toEqual(Array.from({ length: 2 }, () => [{
    company: base.company, supplier: base.supplier, supplier_delivery_note: "DN-1",
    purchase_order: base.purchase_order, purchase_order_item: base.purchase_order_item, po_modified: base.po_modified,
  }]));
  for (const action of ["Save draft", "Edit lots", "Review posting", "Confirm and post receipt"])
    expect(panel.queryByRole("button", { name: action })).not.toBeInTheDocument();
  expect(writes).toHaveBeenCalledTimes(1);
});

it("reopens an already posted manual receipt from a Completed order without preview or writes", async () => {
  const checks = vi.fn();
  const writes = vi.fn();
  read.mockResolvedValue({ ...source, company: base.company, modified: "po-completed" });
  server.use(
    http.post(`${lotMethod}lot_status`, async ({ request }) => {
      checks(await request.json());
      return HttpResponse.json({ message: {
        ...linkedDraft, docstatus: 1, version: "posted", po_modified: "po-completed", can_save: false, can_submit: false,
      } });
    }),
    http.post(`${lotMethod}save_lot_draft`, () => { writes(); return HttpResponse.error(); }),
    http.post(`${lotMethod}submit_lot_draft`, () => { writes(); return HttpResponse.error(); }),
  );
  const user = userEvent.setup();
  open();
  const panel = await findSource(user);
  await user.selectOptions(panel.getByLabelText("Purchase order line"), base.purchase_order_item);
  await user.type(panel.getByLabelText("Supplier delivery note"), "DN-1");
  await user.click(panel.getByRole("button", { name: "Find saved lot receipt" }));
  expect(await panel.findByRole("heading", { name: "Posted · Read-only" })).toBeVisible();
  expect(panel.getByText(linkedDraft.name)).toBeVisible();
  expect(checks).toHaveBeenCalledExactlyOnceWith({
    company: base.company, supplier: base.supplier, supplier_delivery_note: "DN-1",
    purchase_order: base.purchase_order, purchase_order_item: base.purchase_order_item, po_modified: "po-completed",
  });
  for (const action of ["Save draft", "Edit lots", "Review posting", "Confirm and post receipt"])
    expect(panel.queryByRole("button", { name: action })).not.toBeInTheDocument();
  for (const call of [permission, preview, map, status, save, submit, writes]) expect(call).not.toHaveBeenCalled();
});

it("does not replay a lost linked submit and confirms only exact posted readback with an advanced PO revision", async () => {
  const writes = vi.fn();
  const posts = vi.fn();
  const checks = vi.fn();
  server.use(
    http.post(`${lotMethod}save_lot_draft`, () => { writes(); return HttpResponse.json({ message: linkedDraft }); }),
    http.post(`${lotMethod}submit_lot_draft`, async ({ request }) => {
      posts(await request.json());
      return HttpResponse.error();
    }),
    http.post(`${lotMethod}lot_status`, async ({ request }) => {
      checks(await request.json());
      return HttpResponse.json({ message: {
        ...linkedDraft, docstatus: 1, version: "posted", po_modified: "po-advanced", can_save: false, can_submit: false,
        purchase_order_item: checks.mock.calls.length === 1 ? "LINE-1" : linkedDraft.purchase_order_item,
      } });
    }),
  );
  const user = userEvent.setup();
  const panel = await enterManualLots(user);
  await user.click(panel.getByRole("button", { name: "Save draft" }));
  await user.click(await panel.findByRole("button", { name: "Review posting" }));
  await user.click(panel.getByRole("button", { name: "Confirm and post receipt" }));
  const check = await panel.findByRole("button", { name: "Check receipt status" });
  expect(panel.getByLabelText("Purchase order line")).toBeDisabled();
  expect(panel.queryByRole("button", { name: "Review posting" })).not.toBeInTheDocument();
  await user.click(check);
  await waitFor(() => {
    expect(checks).toHaveBeenCalledTimes(1);
    expect(check).toBeEnabled();
  });
  expect(panel.getByRole("alert")).toBeVisible();
  expect(panel.queryByRole("heading", { name: "Posted · Read-only" })).not.toBeInTheDocument();
  await user.click(check);
  expect(await panel.findByRole("heading", { name: "Posted · Read-only" })).toBeVisible();
  expect(writes).toHaveBeenCalledTimes(1);
  expect(posts).toHaveBeenCalledExactlyOnceWith({ name: linkedDraft.name, version: linkedDraft.version });
  expect(checks.mock.calls).toEqual([[{ name: linkedDraft.name }], [{ name: linkedDraft.name }]]);
  expect(panel.queryByRole("button", { name: "Confirm and post receipt" })).not.toBeInTheDocument();
});

it.each([
  [409, "STALE_VERSION", /The purchase order changed/],
  [403, "PERMISSION_DENIED", /Access to this receipt action was denied/],
] as const)("requires a fresh review after a %s linked save response", async (status, code, notice) => {
  const writes = vi.fn();
  server.use(http.post(`${lotMethod}save_lot_draft`, () => {
    writes();
    return HttpResponse.json({ code }, { status });
  }));
  const user = userEvent.setup();
  const panel = await enterManualLots(user);
  await user.click(panel.getByRole("button", { name: "Save draft" }));
  expect(await panel.findByRole("alert")).toHaveTextContent(notice);
  expect(panel.getByRole("button", { name: "Find purchase order" })).toBeEnabled();
  for (const action of ["Save draft", "Edit draft", "Review posting"])
    expect(panel.queryByRole("button", { name: action })).not.toBeInTheDocument();
  expect(writes).toHaveBeenCalledTimes(1);
});

function open({
  query = "", role = "PHA", enrolled = true,
}: { query?: string; role?: "PHA" | "MGR"; enrolled?: boolean } = {}) {
  server.use(http.get(NATIVE_BOOTSTRAP, () => HttpResponse.json({ message: {
    mode: "live",
    sessionEpoch: "po-review-epoch",
    user: { id: "receipt-review@example.test", displayName: "Receipt reviewer", roles: [role] },
    ...(enrolled ? { eligibleWorkspaces: ["PHA", "MGR"] } : {}),
    capabilities: {},
    csrfToken: "native-csrf",
  } })));
  return renderWithFixtures(<><SessionReady /><PharmacyReceivePage /></>, {
    role,
    sessionMode: "live",
    path: ROUTES.pharmacyReceive + query,
  });
}

async function findSource(user: ReturnType<typeof userEvent.setup>) {
  const panel = within(await screen.findByRole("region", { name: title }));
  expect(read).not.toHaveBeenCalled();
  expect(map).not.toHaveBeenCalled();
  await user.type(panel.getByLabelText("Purchase order number"), "  PO-1  ");
  await user.click(panel.getByRole("button", { name: "Find purchase order" }));
  expect(await panel.findByText("SUP-NATIVE")).toBeVisible();
  return panel;
}

it("uses the exact selected native line even for duplicate item codes, and displays only mapped review facts", async () => {
  const user = userEvent.setup();
  let finishPermission!: (allowed: boolean) => void;
  permission.mockImplementationOnce(() => new Promise((resolve) => { finishPermission = resolve; }));
  open();
  expect(await screen.findByRole("heading", { name: "Existing receipt workspace" })).toBeVisible();
  const panel = await findSource(user);
  expect(read).toHaveBeenCalledExactlyOnceWith("PO-1", expect.any(AbortSignal));
  const lines = panel.getByLabelText("Purchase order line");
  expect(within(lines).getByRole("option", { name: /Line 1 · GAUZE · Warehouse order/ })).toBeVisible();
  await user.selectOptions(lines, within(lines).getByRole("option", { name: "Line 2 · GAUZE" }));
  expect(map).not.toHaveBeenCalled();
  const prepare = panel.getByRole("button", { name: "Prepare review" });
  await user.click(prepare);
  try {
    expect(permission).toHaveBeenCalledExactlyOnceWith("Purchase Receipt", "create", undefined, expect.any(AbortSignal));
    expect(map).not.toHaveBeenCalled();
  } finally {
    finishPermission(true);
  }
  expect(await panel.findByText("WH-NATIVE")).toBeVisible();
  expect(map).toHaveBeenCalledExactlyOnceWith("PO-1", "LINE-2", expect.any(AbortSignal));
  expect(panel.getByText("1.25")).toBeVisible();
  expect(panel.getByText("Box")).toBeVisible();
  expect(panel.getByText("Not saved or received into stock")).toBeVisible();
  expect(panel.queryByRole("button", { name: /save|submit|receive stock/i })).not.toBeInTheDocument();

  await user.selectOptions(lines, "LINE-1");
  expect(panel.queryByText("WH-NATIVE")).not.toBeInTheDocument();
  expect(map).toHaveBeenCalledTimes(1);
});

it("does not call the mapper without an explicit native create allow", async () => {
  const user = userEvent.setup();
  permission.mockResolvedValue(false);
  open();
  const panel = await findSource(user);
  await user.selectOptions(panel.getByLabelText("Purchase order line"), "LINE-2");
  await user.click(panel.getByRole("button", { name: "Prepare review" }));
  expect(await panel.findByRole("alert")).toHaveTextContent("Could not confirm permission to prepare a purchase receipt.");
  expect(map).not.toHaveBeenCalled();
  expect(snapshot).not.toHaveBeenCalled();
});

async function findVersionedSource(user: ReturnType<typeof userEvent.setup>) {
  const versioned = { ...source, company: "Clinic", modified: "po-version" };
  read.mockResolvedValue(versioned);
  preview.mockResolvedValue(availability);
  save.mockResolvedValue(saved);
  submit.mockResolvedValue({ ...saved, docstatus: 1, modified: "posted-version", can_submit: false });
  open();
  const panel = await findSource(user);
  await user.selectOptions(panel.getByLabelText("Purchase order line"), "LINE-2");
  return panel;
}

async function reviewPartialQuantity(user: ReturnType<typeof userEvent.setup>, panel: ReturnType<typeof within>) {
  await user.click(panel.getByRole("button", { name: "Prepare review" }));
  expect(await panel.findByText("WH-NATIVE")).toBeVisible();
  expect(panel.getByText("1.25")).toBeVisible();
  expect(panel.getByText("Box")).toBeVisible();
  await user.type(panel.getByLabelText("Supplier delivery note"), " DN-1 ");
  await user.type(panel.getByLabelText("Quantity received"), "0.5");
  await user.click(panel.getByRole("button", { name: "Review draft" }));
}

it("saves the reviewed partial quantity for exactly the selected line, then posts only after separate confirmation", async () => {
  const user = userEvent.setup();
  const panel = await findVersionedSource(user);
  expect(preview).not.toHaveBeenCalled();
  expect(panel.queryByRole("button", { name: "Save draft" })).not.toBeInTheDocument();
  await reviewPartialQuantity(user, panel);
  expect(preview).toHaveBeenCalledExactlyOnceWith(base, expect.any(AbortSignal));
  expect(map).not.toHaveBeenCalled();
  expect(save).not.toHaveBeenCalled();
  expect(panel.queryByLabelText(/batch/i)).not.toBeInTheDocument();
  await user.click(panel.getByRole("button", { name: "Save draft" }));
  expect(await panel.findByRole("status")).toHaveTextContent("Draft saved. Stock has not changed.");
  expect(save).toHaveBeenCalledExactlyOnceWith(receiptInput);
  expect(submit).not.toHaveBeenCalled();
  await user.click(panel.getByRole("button", { name: "Review posting" }));
  expect(submit).not.toHaveBeenCalled();
  await user.click(panel.getByRole("button", { name: "Confirm and post receipt" }));
  expect(await panel.findByRole("status")).toHaveTextContent("Receipt posted. Stock has been updated.");
  expect(submit).toHaveBeenCalledExactlyOnceWith({ ...receiptInput, name: "PR-1", modified: "draft-version" });
  expect(panel.queryByRole("button", { name: /save draft|review posting|confirm and post receipt/i })).not.toBeInTheDocument();
});

it("looks up a delivery note before preview, without creating or posting a receipt", async () => {
  const user = userEvent.setup();
  const panel = await findVersionedSource(user);
  status.mockResolvedValue({ ...saved, can_submit: false });
  await user.type(panel.getByLabelText("Supplier delivery note"), " DN-1 ");
  await user.click(panel.getByRole("button", { name: "Check receipt status" }));
  expect(await panel.findByText("PR-1")).toBeVisible();
  expect(status).toHaveBeenCalledExactlyOnceWith({ ...base, supplier_delivery_note: "DN-1" }, expect.any(AbortSignal));
  expect(preview).not.toHaveBeenCalled();
  expect(save).not.toHaveBeenCalled();
  expect(submit).not.toHaveBeenCalled();
  expect(panel.queryByRole("button", { name: "Review posting" })).not.toBeInTheDocument();
});

it("locks source and dispatch during a save and keeps the same delivery note locked on an unknown result", async () => {
  const user = userEvent.setup();
  const panel = await findVersionedSource(user);
  let fail!: (reason: unknown) => void;
  save.mockImplementationOnce(() => new Promise((_, reject) => { fail = reject; }));
  status.mockResolvedValueOnce(null)
    .mockResolvedValueOnce({ ...saved, qty: 0.75 })
    .mockResolvedValueOnce({ ...saved, warehouse: "WH-OTHER" })
    .mockResolvedValueOnce({ ...saved, uom: "Pack" })
    .mockResolvedValueOnce(saved);
  await reviewPartialQuantity(user, panel);
  const saveButton = panel.getByRole("button", { name: "Save draft" });
  await user.dblClick(saveButton);
  expect(save).toHaveBeenCalledTimes(1);
  expect(saveButton).toBeDisabled();
  expect(panel.getByLabelText("Purchase order number")).toBeDisabled();
  expect(panel.getByLabelText("Purchase order line")).toBeDisabled();
  await act(async () => fail(Object.assign(new Error("lost response"), { kind: "uncertain" })));
  expect(await panel.findByRole("alert")).toHaveTextContent(/check receipt status/i);
  expect(panel.getByLabelText("Supplier delivery note")).toBeDisabled();
  for (const _ of ["missing", "quantity mismatch", "warehouse mismatch", "unit mismatch"]) {
    await user.click(panel.getByRole("button", { name: "Check receipt status" }));
    expect(await panel.findByRole("alert")).toHaveTextContent(/still unknown/i);
    expect(panel.getByLabelText("Purchase order line")).toBeDisabled();
    expect(panel.queryByText("PR-1")).not.toBeInTheDocument();
  }
  await user.click(panel.getByRole("button", { name: "Check receipt status" }));
  expect(await panel.findByText("PR-1")).toBeVisible();
  expect(save).toHaveBeenCalledTimes(1);
  expect(submit).not.toHaveBeenCalled();
});

it("requires the same posted name and reviewed values after an unknown posting result", async () => {
  const user = userEvent.setup();
  const panel = await findVersionedSource(user);
  const reviewed = { ...saved, qty: 6 };
  const posted = { ...reviewed, docstatus: 1, modified: "posted-version", can_submit: false };
  status.mockResolvedValueOnce(reviewed).mockResolvedValueOnce(reviewed)
    .mockResolvedValueOnce({ ...posted, name: "PR-2" })
    .mockResolvedValueOnce({ ...posted, qty: 5 })
    .mockResolvedValueOnce({ ...posted, warehouse: "WH-OTHER" })
    .mockResolvedValueOnce({ ...posted, uom: "Pack" })
    .mockResolvedValueOnce(posted);
  submit.mockRejectedValueOnce(new Error("lost response"));
  await user.type(panel.getByLabelText("Supplier delivery note"), "DN-1");
  await user.click(panel.getByRole("button", { name: "Check receipt status" }));
  await user.click(await panel.findByRole("button", { name: "Review posting" }));
  await user.click(panel.getByRole("button", { name: "Confirm and post receipt" }));
  expect(await panel.findByRole("alert")).toHaveTextContent(/result unknown/i);
  for (const _ of ["draft", "receipt mismatch", "quantity mismatch", "warehouse mismatch", "unit mismatch"]) {
    await user.click(panel.getByRole("button", { name: "Check receipt status" }));
    expect(await panel.findByRole("alert")).toHaveTextContent(/still unknown/i);
    expect(panel.queryByRole("button", { name: "Review posting" })).not.toBeInTheDocument();
    expect(panel.getByLabelText("Purchase order line")).toBeDisabled();
  }
  await user.click(panel.getByRole("button", { name: "Check receipt status" }));
  expect(await panel.findByRole("status")).toHaveTextContent(/receipt posted/i);
  expect(submit).toHaveBeenCalledExactlyOnceWith({ ...receiptInput, qty: 6, name: saved.name, modified: saved.modified });
});

it("blocks zero, reviews 6 against a remainder of 5, and shows a definite native posting rejection", async () => {
  const user = userEvent.setup();
  const panel = await findVersionedSource(user);
  preview.mockResolvedValueOnce({ ...availability, qty: 5 });
  save.mockResolvedValueOnce({ ...saved, qty: 6 });
  submit.mockRejectedValueOnce(new PoReceiptError("rejected"));
  await user.click(panel.getByRole("button", { name: "Prepare review" }));
  const quantity = await panel.findByLabelText("Quantity received");
  expect(panel.getByText("5")).toBeVisible();
  await user.type(panel.getByLabelText("Supplier delivery note"), "DN-1");
  await user.type(quantity, "0");
  const review = panel.getByRole("button", { name: "Review draft" });
  expect(review).toBeDisabled();
  expect(quantity).toHaveAttribute("aria-invalid", "true");
  await user.clear(quantity);
  await user.type(quantity, "6");
  expect(review).toBeEnabled();
  expect(quantity).not.toHaveAttribute("max");
  expect(quantity).toHaveAccessibleDescription(/ERPNext checks how much can be received when you post/);
  await user.click(review);
  expect(panel.getByText("5")).toBeVisible();
  expect(panel.getByText("6")).toBeVisible();
  expect(save).not.toHaveBeenCalled();
  await user.click(panel.getByRole("button", { name: "Save draft" }));
  await user.click(await panel.findByRole("button", { name: "Review posting" }));
  expect(panel.getByText(/ERPNext checks how much can be received when you post/)).toBeVisible();
  expect(save).toHaveBeenCalledExactlyOnceWith({ ...receiptInput, qty: 6 });
  expect(submit).not.toHaveBeenCalled();
  await user.click(panel.getByRole("button", { name: "Confirm and post receipt" }));
  expect(await panel.findByRole("alert")).toHaveTextContent("ERPNext did not post the receipt.");
  expect(submit).toHaveBeenCalledExactlyOnceWith({ ...receiptInput, qty: 6, name: saved.name, modified: saved.modified });
  expect(panel.queryByRole("button", { name: "Confirm and post receipt" })).not.toBeInTheDocument();
});

it("shows the specific allowance rejection from the automatic native submit without retrying", async () => {
  const writes = vi.fn();
  const actual = await vi.importActual<typeof import("../../transport/native/po-receipts")>(
    "../../transport/native/po-receipts",
  );
  server.use(http.post("/api/method/clinic_ui.api.po_receipts.submit", async ({ request }) => {
    writes(await request.json());
    return HttpResponse.json({ code: "OVER_RECEIPT_ALLOWANCE" }, { status: 417 });
  }));
  const user = userEvent.setup();
  const panel = await findVersionedSource(user);
  await screen.findByText("Native session authenticated");
  status.mockResolvedValueOnce(saved);
  submit.mockImplementationOnce(actual.submitPoReceipt);
  await user.type(panel.getByLabelText("Supplier delivery note"), "DN-1");
  await user.click(panel.getByRole("button", { name: "Check receipt status" }));
  await user.click(await panel.findByRole("button", { name: "Review posting" }));
  await user.click(panel.getByRole("button", { name: "Confirm and post receipt" }));
  expect(await panel.findByRole("alert")).toHaveTextContent(/^The received quantity exceeds what ERPNext allows\.$/);
  expect(writes).toHaveBeenCalledExactlyOnceWith({ ...receiptInput, name: saved.name, modified: saved.modified });
  expect(submit).toHaveBeenCalledTimes(1);
  expect(status).toHaveBeenCalledTimes(1);
  expect(panel.queryByRole("button", { name: "Confirm and post receipt" })).not.toBeInTheDocument();
});

it("does not preview a versioned line without an explicit native create allow", async () => {
  const user = userEvent.setup();
  permission.mockResolvedValue(false);
  const panel = await findVersionedSource(user);
  await user.click(panel.getByRole("button", { name: "Prepare review" }));
  expect(await panel.findByRole("alert")).toHaveTextContent(/permission/i);
  expect(preview).not.toHaveBeenCalled();
  expect(map).not.toHaveBeenCalled();
});

it("aborts an in-flight status lookup when its receipt scope unmounts", async () => {
  const user = userEvent.setup();
  const versioned = { ...source, company: "Clinic", modified: "po-version" };
  read.mockResolvedValue(versioned);
  let finish!: (result: typeof saved) => void;
  status.mockImplementationOnce(() => new Promise((resolve) => { finish = resolve; }));
  const { unmount } = open();
  const panel = await findSource(user);
  await user.selectOptions(panel.getByLabelText("Purchase order line"), "LINE-2");
  await user.type(panel.getByLabelText("Supplier delivery note"), "DN-1");
  await user.click(panel.getByRole("button", { name: "Check receipt status" }));
  const signal: AbortSignal = status.mock.calls[0]?.[1];
  expect(signal.aborted).toBe(false);
  unmount();
  expect(signal.aborted).toBe(true);
  await act(async () => finish(saved));
  expect(save).not.toHaveBeenCalled();
  expect(submit).not.toHaveBeenCalled();
});

it("cancels a superseded exact search and only renders the latest response", async () => {
  const user = userEvent.setup();
  let finishFirst!: (result: typeof source) => void;
  read.mockImplementationOnce(() => new Promise((resolve) => { finishFirst = resolve; }))
    .mockResolvedValueOnce({ ...source, purchaseOrder: "PO-2", supplier: "SUP-2" });
  open();
  const panel = within(await screen.findByRole("region", { name: title }));
  const input = panel.getByLabelText("Purchase order number");
  const find = panel.getByRole("button", { name: "Find purchase order" });
  await user.type(input, "PO-1");
  await user.click(find);
  const signal = read.mock.calls[0]?.[1];
  await user.clear(input);
  expect(signal?.aborted).toBe(true);
  await user.type(input, "PO-2");
  await user.click(find);
  expect(await panel.findByText("SUP-2")).toBeVisible();
  await act(async () => { finishFirst(source); });
  expect(panel.queryByText("SUP-NATIVE")).not.toBeInTheDocument();
  expect(map).not.toHaveBeenCalled();
});

it.each([
  ["alternate PO route", { query: "?po=PO-1" }],
  ["new receipt / repeat delivery", { query: "?view=new" }],
  ["receipt detail", { query: "?receipt=PR-1" }],
  ["legacy Pharmacy", { enrolled: false }],
  ["selected Manager", { role: "MGR" }],
] as const)("does not mount on %s", async (_, options) => {
  open(options);
  await screen.findByText("Native session authenticated");
  expect(screen.queryByRole("region", { name: title })).not.toBeInTheDocument();
  expect(read).not.toHaveBeenCalled();
});

it("does not mount on the fixture page", async () => {
  vi.stubEnv("VITE_CLINIC_NATIVE", "0");
  renderWithFixtures(<PharmacyReceivePage />, { role: "PHA", path: ROUTES.pharmacyReceive });
  await screen.findByTestId("pharmacy-receive");
  expect(screen.queryByRole("region", { name: title })).not.toBeInTheDocument();
  expect(read).not.toHaveBeenCalled();
});

const invoiceSource = { receipt: "PR-1", receipt_modified: "posted-version" };
const invoiceFacts = {
  ...invoiceSource, receipt_item: "PRI-1", company: "Clinic", supplier: "SUP-NATIVE",
  item_code: "GAUZE", qty: 0.5, rate: 80, grand_total: 40, currency: "THB",
};
const invoiceInput = { ...invoiceFacts, bill_no: "BILL-1", bill_date: "2026-12-16" };
const invoiceDraft = { ...invoiceInput, uom: "Box", name: "PINV-1", modified: "invoice-version", docstatus: 0 };
const invoiceTitle = "Supplier invoice draft";

async function openInvoice(user: ReturnType<typeof userEvent.setup>) {
  const panel = await findVersionedSource(user);
  const posted = { ...saved, docstatus: 1, modified: "posted-version", can_submit: false };
  status.mockResolvedValueOnce(saved).mockResolvedValueOnce(posted);
  await user.type(panel.getByLabelText("Supplier delivery note"), "DN-1");
  await user.click(panel.getByRole("button", { name: "Check receipt status" }));
  await panel.findByText("PR-1");
  expect(panel.queryByRole("region", { name: invoiceTitle })).not.toBeInTheDocument();
  await user.click(panel.getByRole("button", { name: "Review posting" }));
  await user.click(panel.getByRole("button", { name: "Confirm and post receipt" }));
  return { panel, draft: within(await panel.findByRole("region", { name: invoiceTitle })) };
}

async function enterBill(user: ReturnType<typeof userEvent.setup>, draft: ReturnType<typeof within>) {
  invoice.preview.mockResolvedValue({
    ...invoiceFacts, uom: "Box", name: null, modified: null, docstatus: 0, bill_no: null, bill_date: null,
  });
  await user.click(draft.getByRole("button", { name: "Preview supplier invoice" }));
  expect(invoice.preview).toHaveBeenCalledWith(invoiceSource, expect.any(AbortSignal));
  await user.type(await draft.findByLabelText("Supplier bill number"), " BILL-1 ");
  await user.type(draft.getByLabelText("Supplier bill date"), "2026-12-16");
}

it("shows native invoice facts and saves only after reviewing and confirming the unpaid draft", async () => {
  const user = userEvent.setup();
  const { draft } = await openInvoice(user);
  invoice.save.mockResolvedValue(invoiceDraft);
  await enterBill(user, draft);
  for (const fact of ["PR-1", "THB", "SUP-NATIVE", "GAUZE", "Box", "0.5", "80", "40"]) {
    expect(draft.getByText(fact)).toBeVisible();
  }
  expect(draft.queryByRole("button", { name: "Confirm and save draft" })).not.toBeInTheDocument();
  await user.click(draft.getByRole("button", { name: "Review invoice draft" }));
  expect(draft.getByRole("heading", { name: "Review bill details" })).toHaveFocus();
  expect(invoice.save).not.toHaveBeenCalled();
  expect(draft.getByText("BILL-1")).toBeVisible();
  await user.click(draft.getByRole("button", { name: "Confirm and save draft" }));
  expect(invoice.save).toHaveBeenCalledExactlyOnceWith(invoiceInput);
  expect(await draft.findByText("PINV-1")).toBeVisible();
  expect(draft.getByRole("status")).toHaveTextContent(/unpaid draft/i);
  expect(draft.queryByRole("button", { name: /save draft|submit|pay invoice/i })).not.toBeInTheDocument();
});

it("locks receipt source and bill details across duplicate clicks and unresolved exact readback", async () => {
  const user = userEvent.setup();
  const { panel, draft } = await openInvoice(user);
  let rejectSave!: (reason: unknown) => void;
  invoice.save.mockImplementationOnce(() => new Promise((_, reject) => { rejectSave = reject; }));
  invoice.read.mockResolvedValueOnce(null)
    .mockResolvedValueOnce({ ...invoiceDraft, docstatus: 1, receipt: "PR-OTHER" })
    .mockResolvedValueOnce({ ...invoiceDraft, bill_date: "2026-12-15" })
    .mockResolvedValueOnce({ ...invoiceDraft, grand_total: 41 })
    .mockResolvedValueOnce({ ...invoiceDraft, uom: "Pack" })
    .mockResolvedValueOnce(invoiceDraft);
  await enterBill(user, draft);
  await user.click(draft.getByRole("button", { name: "Review invoice draft" }));
  await user.dblClick(draft.getByRole("button", { name: "Confirm and save draft" }));
  expect(invoice.save).toHaveBeenCalledTimes(1);
  expect(panel.getByLabelText("Purchase order number")).toBeDisabled();
  expect(panel.getByLabelText("Purchase order line")).toBeDisabled();
  await act(async () => rejectSave(new Error("lost response")));
  expect(await draft.findByRole("alert")).toHaveTextContent(/save result unknown/i);
  for (let attempt = 0; attempt < 5; attempt++) {
    await user.click(draft.getByRole("button", { name: "Check invoice status" }));
    expect(await draft.findByRole("alert")).toHaveTextContent(/still unknown/i);
    expect(panel.getByLabelText("Purchase order number")).toBeDisabled();
    expect(draft.queryByRole("button", { name: /review invoice draft|confirm and save draft/i })).not.toBeInTheDocument();
  }
  await user.click(draft.getByRole("button", { name: "Check invoice status" }));
  expect(await draft.findByText("PINV-1")).toBeVisible();
  expect(invoice.read).toHaveBeenLastCalledWith(invoiceInput, expect.any(AbortSignal));
  expect(invoice.save).toHaveBeenCalledTimes(1);
  expect(panel.getByLabelText("Purchase order number")).toBeEnabled();
});

it("recovers the existing draft from the same posted receipt and bill after remount", async () => {
  const user = userEvent.setup();
  const { panel, draft } = await openInvoice(user);
  invoice.save.mockResolvedValue(invoiceDraft);
  invoice.read.mockResolvedValueOnce({ ...invoiceDraft, receipt_item: "PRI-OTHER" }).mockResolvedValueOnce(invoiceDraft);
  await enterBill(user, draft);
  await user.click(draft.getByRole("button", { name: "Review invoice draft" }));
  await user.click(draft.getByRole("button", { name: "Confirm and save draft" }));
  await draft.findByText("PINV-1");
  const order = panel.getByLabelText("Purchase order number");
  await user.clear(order);
  expect(panel.queryByRole("region", { name: invoiceTitle })).not.toBeInTheDocument();
  await user.type(order, "PO-1");
  await user.click(panel.getByRole("button", { name: "Find purchase order" }));
  await user.selectOptions(await panel.findByLabelText("Purchase order line"), "LINE-2");
  status.mockResolvedValueOnce({ ...saved, docstatus: 1, modified: "posted-version", can_submit: false });
  await user.type(panel.getByLabelText("Supplier delivery note"), "DN-1");
  await user.click(panel.getByRole("button", { name: "Check receipt status" }));
  const remounted = within(await panel.findByRole("region", { name: invoiceTitle }));
  await enterBill(user, remounted);
  await user.click(remounted.getByRole("button", { name: "Check invoice status" }));
  expect(await remounted.findByRole("alert")).toHaveTextContent(/no matching/i);
  await user.click(remounted.getByRole("button", { name: "Check invoice status" }));
  expect(await remounted.findByText("PINV-1")).toBeVisible();
  expect(invoice.read).toHaveBeenLastCalledWith(invoiceInput, expect.any(AbortSignal));
  expect(invoice.save).toHaveBeenCalledTimes(1);
});

it("shows an exact submitted invoice on status lookup and prevents saving it again", async () => {
  const user = userEvent.setup();
  const { draft } = await openInvoice(user);
  invoice.read.mockResolvedValue({ ...invoiceDraft, docstatus: 1 });
  await enterBill(user, draft);
  await user.click(draft.getByRole("button", { name: "Check invoice status" }));
  expect(await draft.findByText("PINV-1")).toBeVisible();
  expect(draft.getByRole("status")).toHaveTextContent(/already submitted/i);
  expect(draft.getByRole("status")).not.toHaveTextContent(/draft saved|paid|amount owed/i);
  expect(draft.queryByText("Grand total")).not.toBeInTheDocument();
  expect(draft.queryByRole("button", { name: /review invoice draft|confirm and save draft|submit|payment/i })).not.toBeInTheDocument();
  expect(invoice.save).not.toHaveBeenCalled();
});

it("will not save a reviewed invoice after the active session changes", async () => {
  const user = userEvent.setup();
  const { draft } = await openInvoice(user);
  await enterBill(user, draft);
  await user.click(draft.getByRole("button", { name: "Review invoice draft" }));
  setClinicRequestContext({ workspace: "PHA", sessionEpoch: "changed" });
  await user.click(draft.getByRole("button", { name: "Confirm and save draft" }));
  expect(await draft.findByRole("alert")).toHaveTextContent(/session changed/i);
  expect(invoice.save).not.toHaveBeenCalled();
});
