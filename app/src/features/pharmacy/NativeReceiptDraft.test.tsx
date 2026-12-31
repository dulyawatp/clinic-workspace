import { webcrypto } from "node:crypto";
import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { ROUTES } from "../../app/routes";
import { LOCALE_KEY } from "../../i18n/locale-storage";
import { setClinicRequestContext } from "../../transport/native/frappe";
import { server } from "../../test/msw/server";
import { NATIVE_BOOTSTRAP } from "../../test/network-spy";
import { renderWithFixtures } from "../../test/render";
import { NativeReceiptDraft } from "./NativeReceiptDraft";
import { PharmacyReceivePage } from "./PharmacyReceivePage";
import { receiptDraftGuardKeys } from "./receipt-write-intent";

beforeEach(() => {
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  vi.stubGlobal("crypto", webcrypto);
  localStorage.setItem(LOCALE_KEY, "en");
  server.use(http.get(NATIVE_BOOTSTRAP, () => HttpResponse.json({ message: {
    mode: "live", sessionEpoch: "fictional-receive-epoch", csrfToken: "native-csrf",
    user: { id: "fictional-staff", displayName: "Fictional Pharmacy", roles: ["PHA"] },
    eligibleWorkspaces: ["PHA"], capabilities: { "write.stock.receive": "enabled" },
  } })));
});
afterEach(() => {
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
  localStorage.clear();
});

function open() {
  return renderWithFixtures(<PharmacyReceivePage />, { role: "PHA", sessionMode: "live", path: `${ROUTES.pharmacyReceive}?view=new` });
}

it("never exposes legacy direct stock posting in an enrolled workspace", async () => {
  server.use(http.post("/api/method/clinic_ui.api.purchase_receipts.options", () => new HttpResponse(null, { status: 403 })));
  open();
  expect(await screen.findByRole("searchbox", { name: "Item code or name" })).toBeVisible();
  expect(await screen.findByText("Access to this receipt action was denied.")).toBeVisible();
  expect(screen.queryByRole("button", { name: "Save draft for review" })).not.toBeInTheDocument();
  expect(screen.queryByTestId("stock-write-form")).not.toBeInTheDocument();
});

const method = "/api/method/clinic_ui.api.purchase_receipts.";
const input = {
  company: "Clinic Co", supplier: "Clinic Supply", supplier_delivery_note: "DELIVERY-4",
  item_code: "GAUZE-BOX", stock_uom: "Box", warehouse: "Main stores", qty: 3, rate: 29.13,
};
const receipt = {
  ...input, name: "PR-FICTIONAL", version: "draft-v1", docstatus: 0, currency: "THB",
  net_total: 87.39, grand_total: 87.39, can_submit: true,
};
const submitted = { ...receipt, version: "posted-v2", docstatus: 1, can_submit: false };
const reply = (message: unknown) => HttpResponse.json({ message });

function options({ batch = 0, allowed = true, lotCapability, companies = [{ name: input.company, currency: "THB" }],
  supplierCreation = false, suppliers = () => [input.supplier], findSuppliers = suppliers }: {
  batch?: number; allowed?: boolean; lotCapability?: unknown;
  companies?: Array<{ name: string; currency: string }>;
  supplierCreation?: boolean | null | object; suppliers?: () => string[]; findSuppliers?: () => string[];
} = {}) {
  server.use(
    http.get("/api/resource/Item", () => HttpResponse.json({ data: [{
      name: input.item_code, item_code: input.item_code, item_name: "Fictional gauze",
      stock_uom: "Box", has_batch_no: batch, disabled: 0, is_stock_item: 1,
    }] })),
    http.post(`${method}options`, () => reply({
      companies, suppliers: suppliers().map((name) => ({ name })),
      ...(supplierCreation !== false && { supplier_creation: supplierCreation === true
        ? { supplier_types: ["Company", "Individual"], default_supplier_type: "Company" } : supplierCreation }),
      items: [{ name: input.item_code, stock_uom: input.stock_uom }], can_create: allowed,
      ...(lotCapability !== undefined && { can_assign_receipt_lots: lotCapability }),
      warehouses: [{ name: input.warehouse, company: input.company }, { name: "Other company stores", company: "Other" }],
    })),
    http.post(`${method}search_suppliers`, async ({ request }) => {
      const { query, exact } = await request.json() as { query: string; exact: boolean };
      return reply({ suppliers: findSuppliers().filter((name) => exact ? name === query : name.startsWith(query)).map((name) => ({ name })),
        has_more: false });
    }),
  );
}

async function selectItem(user: ReturnType<typeof userEvent.setup>) {
  await user.type(await screen.findByRole("searchbox", { name: "Item code or name" }), "GAUZE");
  await user.click(screen.getByRole("button", { name: "Search" }));
  await user.click(await screen.findByRole("button", { name: /Fictional gauze/ }));
}

async function enterDelivery(user: ReturnType<typeof userEvent.setup>) {
  await user.selectOptions(await screen.findByLabelText("Supplier", { exact: true }), input.supplier);
  await user.type(screen.getByLabelText("Delivery reference"), input.supplier_delivery_note);
}

async function fillDraft(user: ReturnType<typeof userEvent.setup>) {
  await selectItem(user);
  await enterDelivery(user);
  await user.selectOptions(screen.getByLabelText("Warehouse", { exact: true }), input.warehouse);
  expect(screen.queryByRole("option", { name: "Other company stores" })).not.toBeInTheDocument();
  await user.type(screen.getByLabelText("Quantity (Box)"), "3");
  const rate = screen.getByLabelText("Purchase cost per Box (THB)");
  expect(rate).toHaveValue(null);
  await user.type(rate, String(input.rate));
}

it("does not create through legacy fallback while another writer holds the canonical draft lock", async () => {
  const request = vi.fn(async (_name: string, _options: LockOptions, callback: (lock: null) => Promise<unknown>) =>
    callback(null));
  vi.stubGlobal("navigator", new Proxy(navigator, {
    get: (target, key) => key === "locks" ? { request } : Reflect.get(target, key, target),
  }));
  options();
  const creates = vi.fn(() => reply(receipt));
  server.use(http.post(`${method}create_draft`, creates));
  const user = userEvent.setup();
  open();
  await fillDraft(user);
  await user.click(screen.getByRole("button", { name: "Save draft for review" }));
  await screen.findByText(/draft save couldn’t be confirmed/i);
  expect(request).toHaveBeenCalledWith(receiptDraftGuardKeys(input)[0], expect.objectContaining({ mode: "exclusive" }),
    expect.any(Function));
  expect(creates).not.toHaveBeenCalled();
});

it("does not clear another writer's draft guard after a rejected legacy create", async () => {
  const request = vi.fn(async (name: string, _options: LockOptions, callback: (lock: Lock) => Promise<unknown>) =>
    callback({ name, mode: "exclusive" }));
  vi.stubGlobal("navigator", new Proxy(navigator, {
    get: (target, key) => key === "locks" ? { request } : Reflect.get(target, key, target),
  }));
  options();
  const [key] = receiptDraftGuardKeys(input);
  let original: string | null = null;
  server.use(http.post(`${method}create_draft`, () => {
    original = localStorage.getItem(key);
    localStorage.setItem(key, "delivery-v2:other-writer");
    return new HttpResponse(null, { status: 417 });
  }));
  const user = userEvent.setup();
  open();
  await fillDraft(user);
  await user.click(screen.getByRole("button", { name: "Save draft for review" }));
  await screen.findByText(/draft save couldn’t be confirmed/i);
  expect(original).toMatch(/^legacy-draft-v2:[0-9a-f-]{36}:[0-9a-f]{64}:intent-v1:[0-9a-f]{64}$/);
  expect(localStorage.getItem(key)).toBe("delivery-v2:other-writer");
});

it.each(["own", "other actor", "anonymous", "delivery", "contended"] as const)(
  "recovers wrapped legacy fingerprint only for the matching actor with an available lock (%s)", async (mode) => {
    let contended = false;
    const request = vi.fn(async (name: string, _options: LockOptions, callback: (lock: Lock | null) => Promise<unknown>) =>
      callback(contended ? null : { name, mode: "exclusive" }));
    vi.stubGlobal("navigator", new Proxy(navigator, {
      get: (target, key) => key === "locks" ? { request } : Reflect.get(target, key, target),
    }));
    options();
    const create = vi.fn(() => HttpResponse.error());
    server.use(http.post(`${method}create_draft`, create), http.post(`${method}status`, () => reply(receipt)));
    const user = userEvent.setup();
    const { unmount } = open();
    await fillDraft(user);
    await user.click(screen.getByRole("button", { name: "Save draft for review" }));
    await screen.findByText(/draft save couldn’t be confirmed/i);
    const [key] = receiptDraftGuardKeys(input);
    const original = localStorage.getItem(key)!;
    expect(original).toMatch(/^legacy-draft-v2:/);
    const marker = mode === "other actor" ? original.replace(/:[0-9a-f]{64}:/, `:${"0".repeat(64)}:`)
      : mode === "anonymous" ? "1" : mode === "delivery" ? "delivery-v2:other-writer" : original;
    localStorage.setItem(key, marker);
    contended = mode === "contended";
    unmount();
    open();
    await fillDraft(user);
    await user.click(screen.getByRole("button", { name: "Find receipt by delivery reference" }));
    if (mode === "own") {
      await screen.findByRole("region", { name: "Review saved receipt" });
      expect(localStorage.getItem(key)).toBeNull();
    } else {
      await screen.findByText(/draft save couldn’t be confirmed/i);
      expect(localStorage.getItem(key)).toBe(marker);
    }
    expect(create).toHaveBeenCalledTimes(1);
  },
);

it.each([false, null, { supplier_types: ["Company"], default_supplier_type: "Other" }])(
  "leaves the authorized supplier selector usable without valid supplier setup (%j)", async (supplierCreation) => {
    options({ supplierCreation });
    open();
    await enterDelivery(userEvent.setup());
    expect(screen.queryByRole("button", { name: "Add supplier" })).not.toBeInTheDocument();
    expect(screen.getByLabelText("Supplier", { exact: true })).toHaveValue(input.supplier);
  },
);

it.each(["created", "existing"] as const)("selects only the exact %s supplier after options refresh", async (status) => {
  const supplierName = "Clinic Supplies";
  let authorized = false;
  let release!: () => void;
  const pending = new Promise<void>((resolve) => { release = resolve; });
  const writes = vi.fn();
  const draft = vi.fn();
  options({ supplierCreation: true, findSuppliers: () => [input.supplier, ...(authorized ? [supplierName] : [])] });
  server.use(
    http.post(`${method}create_supplier`, async ({ request }) => {
      writes(await request.json());
      await pending;
      authorized = true;
      return reply({ status, supplier: { name: supplierName, supplier_name: supplierName } });
    }),
    http.post(`${method}create_draft`, () => { draft(); return reply(receipt); }),
  );
  open();
  const user = userEvent.setup();
  await fillDraft(user);
  await user.click(screen.getByRole("button", { name: "Add supplier" }));
  const name = screen.getByRole("textbox", { name: "Supplier name" });
  expect(name).toHaveFocus();
  await user.type(name, "Clinic Suppl");
  expect(screen.getByRole("button", { name: input.supplier })).toBeVisible();
  expect(screen.getByLabelText("Supplier", { exact: true })).toHaveValue(input.supplier);
  await user.type(name, "ies");
  await user.keyboard("{Enter}");
  expect(writes).not.toHaveBeenCalled();
  const saveSupplier = screen.getByRole("button", { name: "Save supplier" });
  await vi.waitFor(() => expect(saveSupplier).toBeEnabled());
  saveSupplier.focus();
  await user.keyboard("{Enter}{Enter}");
  await vi.waitFor(() => expect(writes).toHaveBeenCalledExactlyOnceWith({ supplier_name: supplierName, supplier_type: "Company" }));
  expect(draft).not.toHaveBeenCalled();
  release();
  expect(await screen.findByText(status === "created" ? "Supplier added and selected." : "Existing supplier selected.")).toBeVisible();
  expect(screen.getByLabelText("Supplier", { exact: true })).toHaveFocus();
  expect(screen.getByLabelText("Supplier", { exact: true })).toHaveValue(supplierName);
  expect(screen.getByLabelText("Delivery reference")).toHaveValue(input.supplier_delivery_note);
  expect(screen.getByLabelText("Warehouse", { exact: true })).toHaveValue(input.warehouse);
  expect(screen.getByLabelText("Quantity (Box)")).toHaveValue(input.qty);
  expect(screen.getByLabelText("Purchase cost per Box (THB)")).toHaveValue(input.rate);
});

it("shows every local supplier match without hiding choices in the existing selector", async () => {
  const suppliers = Array.from({ length: 14 }, (_, number) => `Sample Supply ${number + 1}`);
  options({ supplierCreation: true, suppliers: () => suppliers });
  open();
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "Add supplier" }));
  await user.type(screen.getByRole("textbox", { name: "Supplier name" }), "Sample Supply");
  const matches = within(screen.getByRole("list", { name: "Matching suppliers" }));
  expect(matches.getAllByRole("button")).toHaveLength(14);
  expect(matches.getByRole("button", { name: suppliers[13] })).toBeVisible();
  expect(within(screen.getByLabelText("Supplier", { exact: true })).getByRole("option", { name: suppliers[13] })).toBeInTheDocument();
});

it("pages supplier namesakes and saves only the explicitly selected ID without create rights", async () => {
  const lookup = vi.fn();
  const choices = vi.fn();
  const writes = vi.fn();
  const draft = vi.fn();
  const name = "SUP-026";
  options();
  server.use(
    http.post(`${method}options`, async ({ request }) => {
      choices(await request.json());
      return reply({
        companies: [{ name: input.company, currency: "THB" }], suppliers: [{ name: input.supplier }],
        suppliers_has_more: true, supplier_creation: null, can_create: true,
        items: [{ name: input.item_code, stock_uom: input.stock_uom }],
        warehouses: [{ name: input.warehouse, company: input.company }],
      });
    }),
    http.post(`${method}search_suppliers`, async ({ request }) => {
      const body = await request.json() as { offset?: number };
      lookup(body);
      return body.offset === 25 ? reply({ suppliers: [
        { name: "SUP-025", supplier_name: "Remote Supply" },
        { name, supplier_name: "Remote Supply" },
      ], has_more: false }) : reply({
        suppliers: [{ name: "SUP-001", supplier_name: "Remote Supply" }], has_more: true,
      });
    }),
    http.post(`${method}create_supplier`, () => { writes(); return HttpResponse.error(); }),
    http.post(`${method}create_draft`, async ({ request }) => {
      draft(await request.json());
      return reply({ ...receipt, supplier: name });
    }),
  );
  open();
  const user = userEvent.setup();
  await fillDraft(user);
  expect(choices).toHaveBeenCalledWith({ company: input.company, supplier_limit: 25 });
  expect(screen.queryByRole("button", { name: "Add supplier" })).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Find supplier" }));
  const search = screen.getByRole("textbox", { name: "Supplier name or ID" });
  expect(search).toHaveFocus();
  await user.type(search, "Remote Supply");
  await user.keyboard("{Enter}");
  await screen.findByRole("button", { name: "Remote Supply — SUP-001" });
  await user.click(screen.getByTestId("supplier-search-next"));
  await screen.findByRole("button", { name: "Remote Supply — SUP-025" });
  expect(search).toHaveValue("Remote Supply");
  const select = screen.getByRole("combobox", { name: "Supplier" });
  expect(select).toHaveValue(input.supplier);
  expect(writes).not.toHaveBeenCalled();
  expect(draft).not.toHaveBeenCalled();
  await user.click(screen.getByTestId("supplier-search-prev"));
  await screen.findByRole("button", { name: "Remote Supply — SUP-001" });
  await user.click(screen.getByTestId("supplier-search-next"));
  await user.click(await screen.findByRole("button", { name: "Remote Supply — SUP-026" }));
  expect(lookup.mock.calls).toEqual([
    [{ query: "Remote Supply", exact: false, offset: 0 }],
    [{ query: "Remote Supply", exact: false, offset: 25 }],
    [{ query: "Remote Supply", exact: false, offset: 0 }],
    [{ query: "Remote Supply", exact: false, offset: 25 }],
  ]);
  expect(select).toHaveFocus();
  expect(select).toHaveValue(name);
  expect(screen.getByLabelText("Delivery reference")).toHaveValue(input.supplier_delivery_note);
  await user.click(screen.getByRole("button", { name: "Save draft for review" }));
  expect(await screen.findByRole("heading", { name: "Draft · Stock unchanged" })).toBeVisible();
  expect(draft).toHaveBeenCalledExactlyOnceWith({ ...input, supplier: name });
});

it.each([
  { names: [] }, { names: ["Wrong ID"] }, { names: ["New Supply", "New Supply"] }, { names: ["New Supply"], more: true },
])(
  "does not select a confirmed supplier after an exact miss or collision (%j)", async ({ names, more = false }) => {
    const writes = vi.fn();
    const reads = vi.fn();
    options({ supplierCreation: true });
    server.use(
      http.post(`${method}create_supplier`, () => {
        writes();
        return reply({ status: "created", supplier: { name: "New Supply", supplier_name: "New Supply" } });
      }),
      http.post(`${method}search_suppliers`, async ({ request }) => {
        reads(await request.json());
        return reply({ suppliers: names.map((name) => ({ name })), has_more: more });
      }),
    );
    open();
    const user = userEvent.setup();
    await enterDelivery(user);
    await user.click(screen.getByRole("button", { name: "Add supplier" }));
    await user.type(screen.getByRole("textbox", { name: "Supplier name" }), "New Supply");
    await user.click(screen.getByRole("button", { name: "Save supplier" }));
    expect(await screen.findByText(/isn’t available in your choices/i)).toBeVisible();
    expect(reads).toHaveBeenCalledExactlyOnceWith({ query: "New Supply", exact: true });
    expect(screen.getByRole("combobox", { name: "Supplier" })).toHaveValue(input.supplier);
    expect(screen.queryByRole("button", { name: "Save supplier" })).not.toBeInTheDocument();
    expect(writes).toHaveBeenCalledTimes(1);
  },
);

it("sends literal wildcard punctuation through assisted supplier search", async () => {
  const lookup = vi.fn();
  const query = "Remote_Supply%\\";
  options();
  server.use(http.post(`${method}search_suppliers`, async ({ request }) => {
    lookup(await request.json());
    return reply({ suppliers: [{ name: "SUP-91", supplier_name: "Remote_Supply%\\ Labs" }], has_more: false });
  }));
  open();
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "Find supplier" }));
  await user.type(screen.getByRole("textbox", { name: "Supplier name or ID" }), query);
  await user.keyboard("{Enter}");
  expect(await screen.findByRole("button", { name: "Remote_Supply%\\ Labs — SUP-91" })).toBeVisible();
  expect(lookup).toHaveBeenCalledExactlyOnceWith({ query, exact: false, offset: 0 });
});

it("returns focus to the existing selector when a denied add is canceled", async () => {
  options({ supplierCreation: true });
  server.use(http.post(`${method}create_supplier`, () => new HttpResponse(null, { status: 403 })));
  open();
  const user = userEvent.setup();
  await enterDelivery(user);
  await user.click(screen.getByRole("button", { name: "Add supplier" }));
  await user.type(screen.getByRole("textbox", { name: "Supplier name" }), "Denied Supply");
  await user.click(screen.getByRole("button", { name: "Save supplier" }));
  expect(await screen.findByText(/don’t have permission to add/i)).toBeVisible();
  await user.click(screen.getByRole("button", { name: "Cancel" }));
  expect(screen.queryByRole("button", { name: "Add supplier" })).not.toBeInTheDocument();
  expect(screen.getByLabelText("Supplier", { exact: true })).toHaveFocus();
  expect(screen.getByLabelText("Supplier", { exact: true })).toHaveValue(input.supplier);
});

it.each([{ name: "Wrong Supply" }, { supplier_name: "Wrong Supply" }, { supplier_name: null }])(
  "treats a mismatched supplier confirmation as unknown (%j)", async (mismatch) => {
    const supplierName = "New Supply";
    const writes = vi.fn();
    const reads = vi.fn();
    options({ supplierCreation: true, suppliers: () => {
      reads();
      return [input.supplier, "Wrong Supply"];
    } });
    server.use(http.post(`${method}create_supplier`, () => {
      writes();
      return reply({ status: "created", supplier: { name: supplierName, supplier_name: supplierName, ...mismatch } });
    }));
    open();
    const user = userEvent.setup();
    await enterDelivery(user);
    reads.mockClear();
    await user.click(screen.getByRole("button", { name: "Add supplier" }));
    await user.type(screen.getByRole("textbox", { name: "Supplier name" }), supplierName);
    await user.click(screen.getByRole("button", { name: "Save supplier" }));
    expect(await screen.findByText(/couldn’t confirm.*supplier/i)).toBeVisible();
    expect(screen.getByLabelText("Supplier", { exact: true })).toHaveValue(input.supplier);
    expect(screen.queryByRole("button", { name: "Save supplier" })).not.toBeInTheDocument();
    expect(reads).not.toHaveBeenCalled();
    expect(writes).toHaveBeenCalledTimes(1);
  },
);

it("skips only the unrepresentable legacy supplier row and keeps valid Thai marks", async () => {
  const thai = "น้ำใส ซัพพลาย";
  const unrepresentable = "Legacy\u200BSupply";
  options({ supplierCreation: true, suppliers: () => [unrepresentable, thai] });
  open();
  const select = await screen.findByRole("combobox", { name: "Supplier" });
  expect(within(select).getByRole("option", { name: thai })).toBeInTheDocument();
  expect(within(select).queryByRole("option", { name: unrepresentable })).not.toBeInTheDocument();
  expect(select).toHaveValue("");
  expect(screen.getByRole("button", { name: "Add supplier" })).toBeVisible();
});

it("keeps an uncertain supplier save read-only when reopened and requires intentional selection", async () => {
  const supplierName = "Fictional New Supply";
  let authorized = false;
  const writes = vi.fn();
  const reads = vi.fn();
  const alternate = `${supplierName} Archive`;
  options({ supplierCreation: true });
  server.use(
    http.post(`${method}create_supplier`, () => {
      writes();
      authorized = true;
      return HttpResponse.error();
    }),
    http.post(`${method}search_suppliers`, async ({ request }) => {
      const body = await request.json() as { query: string; exact: boolean };
      reads(body);
      const found = authorized ? [supplierName, alternate] : [];
      return reply({ suppliers: found.filter((name) => body.exact ? name === body.query : name.startsWith(body.query))
        .map((name) => ({ name })), has_more: false });
    }),
  );
  open();
  const user = userEvent.setup();
  await fillDraft(user);
  await user.click(screen.getByRole("button", { name: "Add supplier" }));
  await user.type(screen.getByRole("textbox", { name: "Supplier name" }), supplierName);
  await user.click(screen.getByRole("button", { name: "Save supplier" }));
  expect(await screen.findByText(/couldn’t confirm.*supplier/i)).toBeVisible();
  await user.click(screen.getByRole("button", { name: "Cancel" }));
  await user.click(screen.getByRole("button", { name: "Check suppliers" }));
  expect(screen.queryByRole("button", { name: "Save supplier" })).not.toBeInTheDocument();
  expect(writes).toHaveBeenCalledTimes(1);
  await user.click(screen.getByRole("button", { name: "Cancel" }));
  await user.click(screen.getByRole("button", { name: "Find supplier" }));
  await user.type(screen.getByRole("textbox", { name: "Supplier name or ID" }), alternate);
  await user.keyboard("{Enter}");
  await user.click(await screen.findByRole("button", { name: alternate }));
  expect(screen.getByLabelText("Supplier", { exact: true })).toHaveValue(alternate);
  await user.click(screen.getByRole("button", { name: "Check suppliers" }));
  expect(screen.getByRole("textbox", { name: "Supplier ID" })).toHaveValue(supplierName);
  await user.click(screen.getByRole("button", { name: "Refresh suppliers" }));
  expect(screen.getByLabelText("Supplier", { exact: true })).toHaveValue(alternate);
  await user.click(await screen.findByRole("button", { name: supplierName }));
  expect(screen.getByLabelText("Supplier", { exact: true })).toHaveValue(supplierName);
  expect(screen.queryByText("Supplier added and selected.")).not.toBeInTheDocument();
  expect(writes).toHaveBeenCalledTimes(1);
  expect(reads.mock.calls).toEqual([[{ query: alternate, exact: false, offset: 0 }], [{ query: supplierName, exact: true }]]);
});

it("retries only the exact read after a confirmed supplier cannot be refreshed", async () => {
  const supplierName = "New Supply";
  const writes = vi.fn();
  let refreshAvailable = false;
  options({ supplierCreation: true });
  server.use(http.post(`${method}create_supplier`, () => {
    writes();
    server.use(http.post(`${method}search_suppliers`, () => refreshAvailable
      ? reply({ suppliers: [{ name: supplierName }], has_more: false }) : new HttpResponse(null, { status: 503 })));
    return reply({ status: "created", supplier: { name: supplierName, supplier_name: supplierName } });
  }));
  open();
  const user = userEvent.setup();
  await fillDraft(user);
  await user.click(screen.getByRole("button", { name: "Add supplier" }));
  await user.type(screen.getByRole("textbox", { name: "Supplier name" }), supplierName);
  await user.click(screen.getByRole("button", { name: "Save supplier" }));
  expect(await screen.findByText(/couldn’t refresh suppliers/i)).toBeVisible();
  expect(screen.queryByRole("button", { name: "Save supplier" })).not.toBeInTheDocument();
  expect(screen.getByLabelText("Supplier", { exact: true })).toHaveValue(input.supplier);
  refreshAvailable = true;
  await user.click(screen.getByRole("button", { name: "Refresh suppliers" }));
  expect(await screen.findByText("Supplier added and selected.")).toBeVisible();
  expect(screen.getByLabelText("Supplier", { exact: true })).toHaveValue(supplierName);
  expect(writes).toHaveBeenCalledTimes(1);
});

it.each(["company", "actor"] as const)("never selects a late supplier into a changed %s", async (scope) => {
  let release!: () => void;
  let started!: () => void;
  const pending = new Promise<void>((resolve) => { release = resolve; });
  const entered = new Promise<void>((resolve) => { started = resolve; });
  const reads = vi.fn();
  options();
  server.use(
    http.post(`${method}options`, async ({ request }) => {
      const company = await request.json();
      reads(company);
      return reply({
        companies: [{ name: input.company, currency: "THB" }, { name: "Other", currency: "THB" }],
        suppliers: [{ name: input.supplier }, ...("Other" === (company as { company?: string }).company ? [{ name: "Late Supply" }] : [])],
        items: [], warehouses: [], can_create: true,
        supplier_creation: { supplier_types: ["Company"], default_supplier_type: "Company" },
      });
    }),
    http.post(`${method}create_supplier`, async () => {
      started();
      await pending;
      return reply({ status: "created", supplier: { name: "Late Supply", supplier_name: "Late Supply" } });
    }),
  );
  open();
  const user = userEvent.setup();
  await user.selectOptions(await screen.findByLabelText("Company", { exact: true }), input.company);
  await user.click(await screen.findByRole("button", { name: "Add supplier" }));
  await user.type(screen.getByRole("textbox", { name: "Supplier name" }), "Late Supply");
  await user.click(screen.getByRole("button", { name: "Save supplier" }));
  await entered;
  if (scope === "company") {
    await user.selectOptions(screen.getByLabelText("Company", { exact: true }), "Other");
    await vi.waitFor(() => expect(reads).toHaveBeenCalledWith({ company: "Other", supplier_limit: 25 }));
  } else setClinicRequestContext({ workspace: "PHA", sessionEpoch: "different-actor" });
  release();
  const available = scope === "company" ? "Check suppliers" : "Cancel";
  expect(await screen.findByRole("button", { name: available })).toBeEnabled();
  expect(screen.getByLabelText("Supplier", { exact: true })).not.toHaveValue("Late Supply");
  expect(screen.queryByText("Supplier added and selected.")).not.toBeInTheDocument();
  expect(reads.mock.calls.filter(([body]) => body.company === input.company)).toHaveLength(1);
});

it("keeps item search out of the receipt tab path until staff choose to change it", async () => {
  options();
  open();
  const user = userEvent.setup();
  await fillDraft(user);

  expect(screen.queryByRole("searchbox")).not.toBeInTheDocument();
  expect(screen.queryByRole("list", { name: "Matching stock items" })).not.toBeInTheDocument();
  const change = screen.getByRole("button", { name: "Change item" });
  change.focus();
  await user.tab();
  expect(screen.getByRole("combobox", { name: "Company" })).toHaveFocus();
  await user.tab({ shift: true });
  await user.keyboard("{Enter}");
  const search = screen.getByRole("searchbox", { name: "Item code or name" });
  expect(search).toHaveFocus();
  await user.keyboard("{Enter}");
  await user.click(await screen.findByRole("button", { name: /Fictional gauze/ }));

  expect(screen.getByRole("button", { name: "Change item" })).toHaveFocus();
  expect(screen.getByLabelText("Supplier", { exact: true })).toHaveValue(input.supplier);
  expect(screen.getByLabelText("Delivery reference")).toHaveValue(input.supplier_delivery_note);
  expect(screen.getByLabelText("Warehouse", { exact: true })).toHaveValue(input.warehouse);
  expect(screen.getByLabelText("Quantity (Box)")).toHaveValue(input.qty);
  expect(screen.getByLabelText("Purchase cost per Box (THB)")).toHaveValue(input.rate);
});

it("groups delivery paperwork separately from stock fields and gives draft save priority", async () => {
  options();
  open();
  await fillDraft(userEvent.setup());
  const delivery = within(screen.getByRole("group", { name: "Delivery" }));
  expect(delivery.getByLabelText("Company", { exact: true })).toHaveValue(input.company);
  expect(delivery.getByLabelText("Supplier", { exact: true })).toHaveValue(input.supplier);
  expect(delivery.getByLabelText("Delivery reference")).toHaveValue(input.supplier_delivery_note);
  const line = within(screen.getByRole("group", { name: "Stock line" }));
  expect(line.getByLabelText("Warehouse", { exact: true })).toHaveValue(input.warehouse);
  expect(line.getByLabelText("Quantity (Box)")).toHaveValue(input.qty);
  expect(line.getByLabelText("Purchase cost per Box (THB)")).toHaveValue(input.rate);
  expect(screen.getByRole("button", { name: "Save draft for review" })).toHaveClass("pc-button--primary");
  expect(screen.getByRole("button", { name: "Find receipt by delivery reference" })).not.toHaveClass("pc-button--primary");
});

it.each(["normal", "lost draft", "lost post"] as const)("uses persisted receipt review and read-only recovery (%s)", async (scenario) => {
  options({ supplierCreation: true });
  const create = vi.fn();
  const post = vi.fn();
  const status = vi.fn();
  server.use(
    http.post(`${method}create_draft`, async ({ request }) => {
      expect(request.headers.get("X-Frappe-CSRF-Token")).toBe("native-csrf");
      expect(request.headers.get("X-Clinic-Workspace")).toBe("PHA");
      create(await request.json());
      return scenario === "lost draft" ? HttpResponse.error() : reply(receipt);
    }),
    http.post(`${method}submit`, async ({ request }) => {
      post(await request.json());
      return scenario === "lost post" ? HttpResponse.error() : reply(submitted);
    }),
    http.post(`${method}status`, async ({ request }) => {
      const body = await request.json();
      status(body);
      return reply(scenario === "lost post" && status.mock.calls.length > 1 ? submitted : receipt);
    }),
  );
  open();
  const user = userEvent.setup();
  await fillDraft(user);
  expect(create).not.toHaveBeenCalled();
  await user.click(screen.getByRole("button", { name: "Save draft for review" }));
  if (scenario === "lost draft") {
    expect(await screen.findByText(/draft save couldn’t be confirmed/i)).toBeVisible();
    expect(screen.queryByRole("button", { name: "Save draft for review" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Add supplier" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Change item" })).toBeDisabled();
    expect(screen.queryByRole("searchbox")).not.toBeInTheDocument();
    const recovery = screen.getByRole("button", { name: "Find receipt by delivery reference" });
    expect(recovery).toHaveClass("pc-button--primary");
    await user.click(recovery);
    expect(status).toHaveBeenCalledExactlyOnceWith({
      company: input.company, supplier: input.supplier, supplier_delivery_note: input.supplier_delivery_note,
    });
  }
  const review = within(await screen.findByRole("region", { name: "Review saved receipt" }));
  expect(review.getByText("PR-FICTIONAL")).toBeVisible();
  expect(review.getByText(/29\.13/)).toBeVisible();
  expect(review.getAllByText(/87\.39/)).toHaveLength(2);
  if (scenario === "lost draft") {
    expect(review.getByRole("heading", { name: "Draft · Stock not verified" })).toBeVisible();
    expect(review.queryByText("This draft hasn’t added stock.")).not.toBeInTheDocument();
  } else {
    expect(review.getByRole("heading", { name: "Draft · Stock unchanged" })).toBeVisible();
    expect(review.getByText("This draft hasn’t added stock.")).toBeVisible();
  }
  expect(post).not.toHaveBeenCalled();
  const postButton = review.getByRole("button", { name: "Post receipt" });
  await user.dblClick(postButton);
  if (scenario === "lost post") {
    const check = await screen.findByRole("button", { name: "Check receipt status" });
    expect(review.getByRole("heading", { name: "Posting unconfirmed" })).toBeVisible();
    expect(review.queryByText(/stock unchanged|hasn’t added stock/i)).not.toBeInTheDocument();
    await user.click(check);
    expect(await screen.findByText(/posting couldn’t be confirmed/i)).toBeVisible();
    expect(screen.queryByRole("button", { name: "Post receipt" })).not.toBeInTheDocument();
    await user.click(check);
    expect(status.mock.calls).toEqual([[{ name: receipt.name }], [{ name: receipt.name }]]);
  }
  const done = within(await screen.findByRole("region", { name: "Receipt posted" }));
  expect(done.getByText("PR-FICTIONAL")).toBeVisible();
  expect(done.getByText("Main stores")).toBeVisible();
  expect(done.getByText("3 Box")).toBeVisible();
  expect(create).toHaveBeenCalledExactlyOnceWith(input);
  expect(post).toHaveBeenCalledExactlyOnceWith({ name: receipt.name, version: receipt.version });
});

it.each([undefined, false, "true"])("leaves the legacy batch-tracked item UX on an unverified gate (%s)", async (lotCapability) => {
  options({ batch: 1, lotCapability });
  const lookup = vi.fn();
  server.use(http.post(`${method}lot_options`, () => { lookup(); return reply(null); }));
  open();
  await selectItem(userEvent.setup());
  expect(await screen.findByText(/batch-tracked items aren’t supported/i)).toBeVisible();
  expect(screen.queryByRole("button", { name: "Save draft for review" })).not.toBeInTheDocument();
  expect(lookup).not.toHaveBeenCalled();
});

it("creates a standalone split only after explicit receipt save, with no implicit Batch writes", async () => {
  options({ batch: 1, lotCapability: true });
  const create = vi.fn();
  const masterWrite = vi.fn();
  const lot = { name: "LOT-A", expiry_date: "2030-03-01" };
  server.use(
    http.post(`${method}lot_options`, () => reply({ item_code: input.item_code, stock_uom: input.stock_uom,
      has_more: false, lots: [lot] })),
    http.post("/api/method/clinic_ui.api.receipt_batch_master.lots", () => HttpResponse.json({ code: "FORBIDDEN" }, { status: 403 })),
    http.post("/api/method/clinic_ui.api.receipt_batch_master.create_lot", () => { masterWrite(); return reply(null); }),
    http.post("/api/method/clinic_ui.api.receipt_batch_master.delete_lot", () => { masterWrite(); return reply(null); }),
    http.post(`${method}save_lot_draft`, async ({ request }) => {
      create(await request.json());
      return reply({ ...receipt, posting_date: "2026-12-01", purchase_order: null, purchase_order_item: null, can_save: true,
        lots: [{ batch_no: lot.name, qty: input.qty, expiry_date: lot.expiry_date }] });
    }),
  );
  const user = userEvent.setup();
  open();
  await fillDraft(user);
  expect(screen.getByRole("button", { name: "Save draft for review" })).toBeDisabled();
  await user.click(screen.getByRole("button", { name: "Add lot" }));
  expect(screen.queryByRole("button", { name: "Create lot" })).not.toBeInTheDocument();
  await user.click(await screen.findByRole("button", { name: /LOT-A.*2030-03-01/ }));
  expect(create).not.toHaveBeenCalled();
  expect(screen.queryByRole("button", { name: "Create lot" })).not.toBeInTheDocument();
  expect(screen.getByText("3 of 3 Box assigned")).toBeVisible();
  await user.click(screen.getByRole("button", { name: "Save draft for review" }));
  expect(await screen.findByText(receipt.name, { selector: "bdi" })).toBeVisible();
  expect(screen.getByText("3 of 3 Box assigned")).toBeVisible();
  expect(screen.getByText("01/12/2026")).toHaveAttribute("datetime", "2026-12-01");
  expect(create).toHaveBeenCalledExactlyOnceWith({ ...input, lots: [{ batch_no: lot.name, qty: 3 }] });
  expect(masterWrite).not.toHaveBeenCalled();
});

function mockExistingLot() {
  const lot = { name: "LOT-A", expiry_date: "2030-03-01" };
  server.use(
    http.post(`${method}lot_options`, () => reply({ item_code: input.item_code, stock_uom: input.stock_uom,
      has_more: false, lots: [lot] })),
    http.post("/api/method/clinic_ui.api.receipt_batch_master.lots", () => HttpResponse.json({ code: "FORBIDDEN" }, { status: 403 })),
  );
  return lot;
}

it.each([
  { code: "VALIDATION_ERROR", expected: "ERPNext did not post the receipt. Check its status before reviewing it again." },
  { code: "OVER_RECEIPT_ALLOWANCE", expected: "The received quantity exceeds what ERPNext allows." },
])("reviews 6 against 5 with a matching lot split and handles native $code", async ({ code, expected }) => {
  const lot = mockExistingLot();
  const source = { purchase_order: "PO-1", purchase_order_item: "PO-ROW-2", po_modified: "po-version" };
  const entered = { ...input, ...source, qty: 6, lots: [{ batch_no: lot.name, qty: 6 }] };
  const saves = vi.fn();
  const posts = vi.fn();
  server.use(
    http.post(`${method}save_lot_draft`, async ({ request }) => {
      saves(await request.json());
      return reply({
        ...receipt, ...entered, can_save: true, posting_date: "2026-12-31",
        net_total: 174.78, grand_total: 174.78, lots: [{ ...entered.lots[0], expiry_date: lot.expiry_date }],
      });
    }),
    http.post(`${method}submit_lot_draft`, async ({ request }) => {
      posts(await request.json());
      return HttpResponse.json({ code }, { status: 417 });
    }),
  );
  const user = userEvent.setup();
  renderWithFixtures(<NativeReceiptDraft poPreview={{
    ...input, ...source, qty: 5, uom: input.stock_uom, batch_mode: "manual", currency: "THB",
    name: null, modified: null, supplier_delivery_note: null, docstatus: 0, can_submit: false,
  }} initialReference={input.supplier_delivery_note} lockItem={vi.fn()} />, { role: "PHA", sessionMode: "live" });
  const quantity = screen.getByLabelText("Quantity received");
  expect(quantity).toHaveValue(5);
  expect(screen.getByText("5 Box")).toBeVisible();
  await user.click(screen.getByRole("button", { name: "Add lot" }));
  await user.click(await screen.findByRole("button", { name: /LOT-A.*2030-03-01/ }));
  const review = screen.getByRole("button", { name: "Review draft" });
  expect(review).toBeEnabled();
  await user.clear(quantity);
  await user.type(quantity, "0");
  expect(review).toBeDisabled();
  expect(quantity).toHaveAttribute("aria-invalid", "true");
  await user.clear(quantity);
  await user.type(quantity, "6");
  expect(quantity).toHaveAttribute("aria-invalid", "false");
  expect(review).toBeDisabled();
  const assigned = screen.getByRole("spinbutton", { name: /assigned quantity/i });
  await user.clear(assigned);
  await user.type(assigned, "6");
  expect(review).toBeEnabled();
  expect(quantity).not.toHaveAttribute("max");
  expect(quantity).toHaveAccessibleDescription(/ERPNext checks how much can be received when you post/);
  await user.click(review);
  expect(saves).not.toHaveBeenCalled();
  await user.click(screen.getByRole("button", { name: "Save draft" }));
  const saved = within(await screen.findByRole("region", { name: "Review saved receipt" }));
  expect(saved.getByText("6 Box", { selector: ".receipt-review-facts bdi" })).toBeVisible();
  expect(saved.getByText("6 of 6 Box assigned")).toBeVisible();
  expect(saved.getAllByText("THB 174.78")).toHaveLength(2);
  expect(saves).toHaveBeenCalledExactlyOnceWith(entered);
  await user.click(saved.getByRole("button", { name: "Review posting" }));
  expect(saved.getByText(/ERPNext checks how much can be received when you post/)).toBeVisible();
  expect(posts).not.toHaveBeenCalled();
  await user.click(saved.getByRole("button", { name: "Confirm and post receipt" }));
  expect((await saved.findByRole("alert")).textContent).toBe(expected);
  expect(posts).toHaveBeenCalledExactlyOnceWith({ name: receipt.name, version: receipt.version });
  expect(saved.queryByRole("button", { name: "Confirm and post receipt" })).not.toBeInTheDocument();
});

it("discards the old quantity, lot rows and delivery reference when switching companies", async () => {
  options({ batch: 1, lotCapability: true, companies: [
    { name: input.company, currency: "THB" }, { name: "Other", currency: "THB" },
  ] });
  mockExistingLot();
  const saves = vi.fn();
  server.use(http.post(`${method}save_lot_draft`, () => { saves(); return reply(null); }));
  const user = userEvent.setup();
  open();
  const company = await screen.findByLabelText("Company", { exact: true });
  await user.selectOptions(company, input.company);
  await selectItem(user);
  await enterDelivery(user);
  await user.type(await screen.findByLabelText("Quantity (Box)"), "3");
  await user.click(screen.getByRole("button", { name: "Add lot" }));
  await user.click(await screen.findByRole("button", { name: /LOT-A.*2030-03-01/ }));
  expect(screen.getByText("3 of 3 Box assigned")).toBeVisible();
  await user.selectOptions(company, "Other");
  expect(await screen.findByLabelText("Quantity (Box)")).toHaveValue(null);
  expect(screen.getByLabelText("Delivery reference")).toHaveValue("");
  expect(screen.getByText("0 of 0 Box assigned")).toBeVisible();
  expect(screen.queryByText("LOT-A")).not.toBeInTheDocument();
  expect(saves).not.toHaveBeenCalled();
});

it("shows delivery-key discovery read-only until an intentional exact open gets fresh authority", async () => {
  options({ batch: 1, lotCapability: true });
  const lot = mockExistingLot();
  const writes = vi.fn();
  const reads = vi.fn();
  const discovered = { ...receipt, posting_date: "2026-12-01", purchase_order: null, purchase_order_item: null, can_save: true,
    lots: [{ batch_no: lot.name, qty: input.qty, expiry_date: lot.expiry_date }] };
  server.use(
    http.get(NATIVE_BOOTSTRAP, () => reply({
      mode: "live", sessionEpoch: "fictional-receive-epoch", csrfToken: "native-csrf",
      user: { id: "fictional-staff", displayName: "Fictional Pharmacy", roles: ["PHA"] },
      eligibleWorkspaces: ["PHA"], capabilities: {},
    })),
    http.post(`${method}save_lot_draft`, () => { writes(); return HttpResponse.error(); }),
    http.post(`${method}lot_status`, async ({ request }) => {
      const body = await request.json() as { name?: string };
      reads(body);
      return reply(body.name ? { ...discovered, version: "new-exact-version", can_save: false, can_submit: false } : discovered);
    }),
  );
  const user = userEvent.setup();
  open();
  await fillDraft(user);
  await user.click(screen.getByRole("button", { name: "Add lot" }));
  await user.click(await screen.findByRole("button", { name: /LOT-A.*2030-03-01/ }));
  await user.click(screen.getByRole("button", { name: "Save draft for review" }));
  await screen.findByText(/draft save couldn’t be confirmed/i);
  await user.click(screen.getByRole("button", { name: "Find receipt by delivery reference" }));
  const openReceipt = await screen.findByRole("button", { name: "Open receipt" });
  expect(screen.getByText(/Found receipt PR-FICTIONAL/)).toBeVisible();
  expect(screen.getByText("01/12/2026")).toBeVisible();
  expect(reads).toHaveBeenCalledExactlyOnceWith({
    company: input.company, supplier: input.supplier, supplier_delivery_note: input.supplier_delivery_note,
  });
  expect(screen.queryByRole("button", { name: "Post receipt" })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Edit lots" })).not.toBeInTheDocument();
  await user.click(openReceipt);
  expect(await screen.findByText("3 of 3 Box assigned")).toBeVisible();
  expect(screen.getByText("01/12/2026")).toBeVisible();
  expect(reads).toHaveBeenCalledTimes(2);
  expect(reads).toHaveBeenLastCalledWith({ name: receipt.name });
  expect(screen.queryByRole("button", { name: "Post receipt" })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Edit lots" })).not.toBeInTheDocument();
  expect(writes).toHaveBeenCalledTimes(1);
});

it("keeps a lost draft locked across remount and rejects a different delivery identity", async () => {
  options();
  const create = vi.fn(() => HttpResponse.error());
  const status = vi.fn(() => reply({ ...receipt, supplier_delivery_note: "UNRELATED" }));
  server.use(http.post(`${method}create_draft`, create), http.post(`${method}status`, status));
  const user = userEvent.setup();
  const { unmount } = open();
  await fillDraft(user);
  await user.click(screen.getByRole("button", { name: "Save draft for review" }));
  await screen.findByText(/draft save couldn’t be confirmed/i);
  unmount();
  open();
  await fillDraft(user);
  await user.click(screen.getByRole("button", { name: "Save draft for review" }));
  await screen.findByText(/draft save couldn’t be confirmed/i);
  await user.click(screen.getByRole("button", { name: "Find receipt by delivery reference" }));
  expect(await screen.findByText(/receipt details couldn’t be loaded/i)).toBeVisible();
  expect(screen.queryByText("PR-FICTIONAL")).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Post receipt" })).not.toBeInTheDocument();
  expect(create).toHaveBeenCalledTimes(1);
  expect(status).toHaveBeenCalledTimes(1);
});

it.each([{ qty: 9 }, { rate: 29.125 }])("keeps a mismatched create acknowledgement locked (%j)", async (mismatch) => {
  options();
  const create = vi.fn(() => reply({ ...receipt, ...mismatch }));
  const post = vi.fn();
  server.use(http.post(`${method}create_draft`, create), http.post(`${method}submit`, post));
  open();
  const user = userEvent.setup();
  await fillDraft(user);
  await user.click(screen.getByRole("button", { name: "Save draft for review" }));
  expect(await screen.findByText(/draft save couldn’t be confirmed/i)).toBeVisible();
  expect(screen.queryByRole("region", { name: "Review saved receipt" })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Post receipt" })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Save draft for review" })).not.toBeInTheDocument();
  const key = Object.keys(localStorage).find((key) => key.startsWith("clinic.receipt.draft."));
  expect(localStorage.getItem(key!)).toMatch(/^intent-v1:[0-9a-f]{64}$/);
  expect(create).toHaveBeenCalledTimes(1);
  expect(post).not.toHaveBeenCalled();
});

it.each(["match", "quantity", "rate", "legacy", "lookup only", "conflict"] as const)(
  "compares immutable saved draft intent after remount (%s)", async (scenario) => {
    options();
    const create = vi.fn(() => scenario === "conflict" ? new HttpResponse(null, { status: 409 }) : HttpResponse.error());
    const post = vi.fn();
    const candidate = { ...receipt, rate: input.rate, qty: scenario === "quantity" ? 9 : input.qty };
    if (scenario === "rate") candidate.rate = 29.125;
    server.use(
      http.post(`${method}create_draft`, create),
      http.post(`${method}status`, async ({ request }) => {
        expect(await request.json()).toEqual({
          company: input.company, supplier: input.supplier, supplier_delivery_note: input.supplier_delivery_note,
        });
        return reply(candidate);
      }),
      http.post(`${method}submit`, post),
    );
    const user = userEvent.setup();
    if (scenario !== "lookup only") {
      const { unmount } = open();
      await fillDraft(user);
      await user.click(screen.getByRole("button", { name: "Save draft for review" }));
      await screen.findByText(scenario === "conflict" ? /has changed or already exists/i : /draft save couldn’t be confirmed/i);
      const key = Object.keys(localStorage).find((key) => key.startsWith("clinic.receipt.draft."));
      if (scenario === "conflict") expect(key).toBeUndefined();
      else {
        expect(key).toBeDefined();
        expect(localStorage.getItem(key!)).toMatch(/^intent-v1:[0-9a-f]{64}$/);
        if (scenario === "legacy") localStorage.setItem(key!, "1");
      }
      unmount();
    }
    open();
    // After refresh staff can look up by delivery identity alone.
    await enterDelivery(user);
    await user.click(screen.getByRole("button", { name: "Find receipt by delivery reference" }));
    if (["match", "lookup only", "conflict"].includes(scenario)) {
      const review = within(await screen.findByRole("region", { name: "Review saved receipt" }));
      expect(review.getByRole("button", { name: "Post receipt" })).toBeEnabled();
      expect(Object.keys(localStorage).some((key) => key.startsWith("clinic.receipt.draft."))).toBe(false);
    } else {
      expect(await screen.findByText(/draft save couldn’t be confirmed/i)).toBeVisible();
      expect(screen.queryByRole("region", { name: "Review saved receipt" })).not.toBeInTheDocument();
      expect(screen.queryByRole("button", { name: "Post receipt" })).not.toBeInTheDocument();
      expect(Object.keys(localStorage).some((key) => key.startsWith("clinic.receipt.draft."))).toBe(true);
    }
    expect(create).toHaveBeenCalledTimes(scenario === "lookup only" ? 0 : 1);
    expect(post).not.toHaveBeenCalled();
  },
);
