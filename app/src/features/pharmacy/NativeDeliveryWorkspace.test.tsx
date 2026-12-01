import { webcrypto } from "node:crypto";
import { act, fireEvent, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { ROUTES } from "../../app/routes";
import { LOCALE_KEY } from "../../i18n/locale-storage";
import { server } from "../../test/msw/server";
import { NATIVE_BOOTSTRAP } from "../../test/network-spy";
import { renderWithDataRouter } from "../../test/render";
import { setClinicRequestContext } from "../../transport/native/frappe";
import { PharmacyReceivePage } from "./PharmacyReceivePage";
import { receiptDraftGuardKeys } from "./receipt-write-intent";

const method = "/api/method/clinic_ui.api.purchase_receipts.";
const path = ROUTES.pharmacyReceive;
const key = { company: "Clinic Co", supplier: "Supply Co", supplier_delivery_note: "DN-7" };
const options = {
  companies: [{ name: "Clinic Co", currency: "THB" }, { name: "Other Co", currency: "THB" }],
  suppliers: [{ name: "Supply Co" }], items: [], can_create: true,
  warehouses: [{ name: "Main stores", company: "Clinic Co" }, { name: "Other store", company: "Other Co" }],
};
const lines = [
  { line_id: "ROW-A", item_code: "PLAIN", stock_uom: "Box", qty: 5, rate: 2, allocation_state: "not_required", lots: [] },
  { line_id: "ROW-B", item_code: "TRACKED", stock_uom: "Box", qty: 10, rate: 3, allocation_state: "unallocated", lots: [] },
];
const review = {
  ...key, name: "PR-7", warehouse: "Main stores", currency: "THB", posting_date: "2026-12-01",
  net_total: 40, grand_total: 40, items: lines, docstatus: 0, can_save: false, can_submit: false,
  version: "a".repeat(64),
};
const reply = (message: unknown) => HttpResponse.json({ message });
const open = () => renderWithDataRouter([{ path, element: <PharmacyReceivePage /> }],
  { initialEntries: [`${path}?view=new`], role: "PHA", sessionMode: "live" });
const held = new Set<string>();
let locksAvailable = true;
const locks = {
  request: vi.fn(async (name: string, _: LockOptions, callback: (lock: Lock | null) => Promise<unknown>) => {
    if (held.has(name)) return callback(null);
    held.add(name);
    try { return await callback({ name, mode: "exclusive" }); }
    finally { held.delete(name); }
  }),
};
const setOptions = (can_record_delivery?: unknown) =>
  server.use(http.post(`${method}options`, () => reply({ ...options, can_record_delivery })));

async function header() {
  await screen.findByRole("button", { name: "Record delivery" });
  fireEvent.change(screen.getByLabelText("Supplier’s delivery reference"), { target: { value: "DN-7" } });
  fireEvent.change(screen.getByLabelText("Supplier", { exact: true }), { target: { value: "Supply Co" } });
  fireEvent.change(screen.getByLabelText("Company", { exact: true }), { target: { value: "Clinic Co" } });
  fireEvent.change(screen.getByLabelText("Destination warehouse"), { target: { value: "Main stores" } });
}

async function mixed() {
  await header();
  const user = userEvent.setup();
  await user.click(screen.getByRole("button", { name: "Add item" }));
  await user.type(screen.getByRole("searchbox", { name: "Item code or name" }), "box");
  await user.click(screen.getByRole("button", { name: "Search" }));
  const choose = await screen.findByRole("button", { name: /Plain gauze/ });
  await user.click(choose);
  const add = screen.queryByRole("button", { name: /Tracked gauze/ });
  if (!add) {
    await user.click(screen.getByRole("button", { name: "Add item" }));
  }
  await user.click(await screen.findByRole("button", { name: /Tracked gauze/ }));
  const qtys = screen.getAllByRole("spinbutton", { name: "Received quantity (Box)" });
  const rates = screen.getAllByRole("spinbutton", { name: /Unit purchase cost/ });
  fireEvent.change(qtys[0]!, { target: { value: "5" } });
  fireEvent.change(qtys[1]!, { target: { value: "10" } });
  fireEvent.change(rates[0]!, { target: { value: "2" } });
  fireEvent.change(rates[1]!, { target: { value: "3" } });
  return user;
}

beforeEach(() => {
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  vi.stubGlobal("crypto", webcrypto);
  vi.stubGlobal("navigator", new Proxy(navigator, {
    get: (target, key) => key === "locks" ? (locksAvailable ? locks : undefined) : Reflect.get(target, key, target),
  }));
  locksAvailable = true;
  locks.request.mockClear();
  held.clear();
  localStorage.setItem(LOCALE_KEY, "en");
  server.use(
    http.get(NATIVE_BOOTSTRAP, () => reply({
      mode: "live", sessionEpoch: "delivery-epoch", csrfToken: "native-csrf",
      user: { id: "delivery-pharmacy", displayName: "Pharmacy", roles: ["PHA"] },
      eligibleWorkspaces: ["PHA"], capabilities: { "write.stock.receive": "enabled" },
    })),
    http.get("/api/resource/Item", () => HttpResponse.json({ data: [
      { name: "PLAIN", item_code: "PLAIN", item_name: "Plain gauze", stock_uom: "Box", disabled: 0,
        is_stock_item: 1, has_batch_no: 0 },
      { name: "TRACKED", item_code: "TRACKED", item_name: "Tracked gauze", stock_uom: "Box", disabled: 0,
        is_stock_item: 1, has_batch_no: 1 },
    ] })),
  );
});

afterEach(() => {
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  localStorage.clear();
});

it.each([undefined, false, "true"])("retains legacy entry for capability %s", async (capability) => {
  setOptions(capability);
  const save = vi.fn();
  const check = vi.fn();
  server.use(http.post(`${method}save_delivery_draft`, save), http.post(`${method}delivery_status`, check));
  open();
  await screen.findByRole("searchbox", { name: "Item code or name" });
  expect(screen.queryByRole("button", { name: "Record delivery" })).not.toBeInTheDocument();
  expect(save).not.toHaveBeenCalled();
  expect(check).not.toHaveBeenCalled();
});

it("does not switch an already interactive legacy entry after options fail", async () => {
  const calls = vi.fn(() => new HttpResponse(null, { status: 503 }));
  server.use(http.post(`${method}options`, calls));
  open();
  const legacySearch = await screen.findByRole("searchbox", { name: "Item code or name" });
  fireEvent.change(legacySearch, { target: { value: "gauze" } });
  const later = vi.fn(() => reply({ ...options, can_record_delivery: true }));
  server.use(http.post(`${method}options`, later));
  fireEvent.change(legacySearch, { target: { value: "gauze box" } });
  expect(legacySearch).toHaveValue("gauze box");
  expect(screen.queryByRole("button", { name: "Record delivery" })).not.toBeInTheDocument();
  expect(calls).toHaveBeenCalled();
  expect(later).not.toHaveBeenCalled();
});

it("records one mixed native draft and does not silently move rows to another company", async () => {
  setOptions(true);
  const requests: unknown[] = [];
  server.use(http.post(`${method}save_delivery_draft`, async ({ request }) => {
    expect(request.headers.get("X-Clinic-Workspace")).toBe("PHA");
    expect(request.headers.get("X-Clinic-Session-Epoch")).toBe("delivery-epoch");
    expect(Object.keys(localStorage).some((name) => name.startsWith("clinic.receipt.draft."))).toBe(true);
    requests.push(await request.json());
    return reply(review);
  }));
  open();
  await mixed();
  fireEvent.change(screen.getByLabelText("Company", { exact: true }), { target: { value: "Other Co" } });
  expect(screen.getByLabelText("Company", { exact: true })).toHaveValue("Clinic Co");
  const record = screen.getByRole("button", { name: "Record delivery" });
  fireEvent.click(record);
  fireEvent.click(record);
  await screen.findByRole("heading", { name: "Receipt PR-7" });
  const unload = new Event("beforeunload", { cancelable: true });
  window.dispatchEvent(unload);
  expect(unload.defaultPrevented).toBe(false);
  expect(requests).toEqual([{ ...key, warehouse: "Main stores", items: [
    { line_id: null, item_code: "PLAIN", qty: 5, rate: 2, lots: [] },
    { line_id: null, item_code: "TRACKED", qty: 10, rate: 3, lots: [] },
  ] }]);
});

it("keeps mismatched empty tracking uncertain and requires deliberate two-step recovery after reload", async () => {
  setOptions(true);
  const save = vi.fn(() => reply({ ...review, items: [lines[0], { ...lines[1], allocation_state: "not_required" }] }));
  const reads: unknown[] = [];
  server.use(http.post(`${method}save_delivery_draft`, save),
    http.post(`${method}delivery_status`, async ({ request }) => {
      reads.push(await request.json());
      return reply(review);
    }));
  const { unmount } = open();
  const user = await mixed();
  await user.click(screen.getByRole("button", { name: "Record delivery" }));
  await screen.findByText(/The result is unknown/);
  expect(screen.queryByRole("heading", { name: "Receipt PR-7" })).not.toBeInTheDocument();
  unmount();
  open();
  await header();
  expect(reads).toEqual([]);
  await user.click(screen.getByRole("button", { name: "Check delivery reference" }));
  await screen.findByRole("button", { name: "Review exact receipt PR-7" });
  expect(screen.queryByRole("heading", { name: "Receipt PR-7" })).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Review exact receipt PR-7" }));
  await screen.findByRole("heading", { name: "Receipt PR-7" });
  expect(reads).toEqual([key, { name: "PR-7" }]);
  expect(save).toHaveBeenCalledTimes(1);
});

it("does not send a draft when durable storage is unavailable", async () => {
  setOptions(true);
  const save = vi.fn(() => reply(review));
  server.use(http.post(`${method}save_delivery_draft`, save));
  open();
  const user = await mixed();
  vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => { throw new Error("storage"); });
  await user.click(screen.getByRole("button", { name: "Record delivery" }));
  await waitFor(() => expect(screen.getByText(/Browser storage is unavailable/)).toBeVisible());
  expect(save).not.toHaveBeenCalled();
});

it("allows correction after definite validation rejection but never unlocks an uncertain missing attempt", async () => {
  setOptions(true);
  let code = 417;
  const attempts: string[] = [];
  const save = vi.fn(() => {
    const guard = Object.keys(localStorage).find((name) => name.startsWith("clinic.receipt.draft."));
    attempts.push(guard ? (localStorage.getItem(guard) ?? "") : "");
    return new HttpResponse(null, { status: code });
  });
  const status = vi.fn(() => reply(null));
  server.use(http.post(`${method}save_delivery_draft`, save), http.post(`${method}delivery_status`, status));
  const { unmount } = open();
  const user = await mixed();
  await user.click(screen.getByRole("button", { name: "Record delivery" }));
  await screen.findByText(/This draft was not accepted/);
  expect(screen.getByRole("button", { name: "Record delivery" })).toBeEnabled();
  code = 503;
  await user.click(screen.getByRole("button", { name: "Record delivery" }));
  await screen.findByText(/The result is unknown/);
  unmount();
  open();
  await mixed();
  await user.click(screen.getByRole("button", { name: "Check delivery reference" }));
  await screen.findByText(/No receipt was found/);
  expect(screen.getByRole("button", { name: "Record delivery" })).toBeDisabled();
  expect(save).toHaveBeenCalledTimes(2);
  expect(attempts[0]).not.toBe(attempts[1]);
  expect(status).toHaveBeenCalledTimes(1);
});

it("freezes uncertain rows and business reference, including equivalent Unicode, until an explicit blank reset", async () => {
  setOptions(true);
  const save = vi.fn(() => new HttpResponse(null, { status: 503 }));
  server.use(http.post(`${method}save_delivery_draft`, save));
  open();
  const user = await mixed();
  const reference = screen.getByLabelText("Supplier’s delivery reference");
  fireEvent.change(reference, { target: { value: "DN-é" } });
  await user.click(screen.getByRole("button", { name: "Record delivery" }));
  await screen.findByText(/The result is unknown/);
  expect(reference).toBeDisabled();
  expect(screen.getAllByLabelText("Received quantity (Box)", { selector: "input" })[0]).toBeDisabled();
  expect(screen.getByRole("button", { name: "Check delivery reference" })).toBeEnabled();
  expect(screen.getByRole("button", { name: "Record delivery" })).toBeDisabled();
  vi.spyOn(window, "confirm").mockReturnValue(true);
  await user.click(screen.getByRole("button", { name: "Start a fresh draft" }));
  expect(reference).toHaveValue("");
  expect(screen.queryByRole("spinbutton", { name: "Received quantity (Box)" })).not.toBeInTheDocument();
  await header();
  fireEvent.change(reference, { target: { value: "DN-e\u0301" } });
  await screen.findByText(/The result is unknown/);
  expect(screen.getByRole("button", { name: "Record delivery" })).toBeDisabled();
  expect(save).toHaveBeenCalledTimes(1);
});

it("holds a cross-tab lock through dispatch and does not clear a replaced marker after rejection", async () => {
  setOptions(true);
  let release = () => {};
  const pending = new Promise<void>((resolve) => { release = resolve; });
  const save = vi.fn(async () => {
    await pending;
    return new HttpResponse(null, { status: 417 });
  });
  server.use(http.post(`${method}save_delivery_draft`, save));
  open();
  const user = await mixed();
  await user.click(screen.getByRole("button", { name: "Record delivery" }));
  await waitFor(() => expect(save).toHaveBeenCalledTimes(1));
  const [name] = locks.request.mock.calls[0] ?? [];
  expect(name).toBeTruthy();
  await locks.request(name!, { ifAvailable: true }, async (lock) => expect(lock).toBeNull());
  const guard = Object.keys(localStorage).find((name) => name.startsWith("clinic.receipt.draft."));
  expect(guard).toBeTruthy();
  localStorage.setItem(guard!, "other-owned-marker");
  await act(async () => { release(); await pending; });
  await screen.findByText(/The result is unknown/);
  expect(localStorage.getItem(guard!)).toBe("other-owned-marker");
  expect(save).toHaveBeenCalledTimes(1);
});

it("fails closed when cross-tab locks are unavailable", async () => {
  setOptions(true);
  locksAvailable = false;
  const save = vi.fn(() => reply(review));
  server.use(http.post(`${method}save_delivery_draft`, save));
  open();
  const user = await mixed();
  await user.click(screen.getByRole("button", { name: "Record delivery" }));
  await screen.findByText(/Cross-tab protection is unavailable/);
  expect(save).not.toHaveBeenCalled();
});

it("cannot dispatch when another tab holds a canonical lock before its marker is stored", async () => {
  setOptions(true);
  const save = vi.fn(() => reply(review));
  server.use(http.post(`${method}save_delivery_draft`, save));
  open();
  const user = await mixed();
  const [canonical] = receiptDraftGuardKeys(key);
  held.add(canonical);
  await user.click(screen.getByRole("button", { name: "Record delivery" }));
  await screen.findByText(/The result is unknown/);
  expect(localStorage.getItem(canonical)).toBeNull();
  expect(save).not.toHaveBeenCalled();
});

it("revalidates request context after asynchronous lock acquisition", async () => {
  setOptions(true);
  let release = () => {};
  const awaited = new Promise<void>((resolve) => { release = resolve; });
  locks.request.mockImplementationOnce(async (name, _, callback) => {
    await awaited;
    return callback({ name, mode: "exclusive" });
  });
  const save = vi.fn(() => reply(review));
  server.use(http.post(`${method}save_delivery_draft`, save));
  open();
  const user = await mixed();
  await user.click(screen.getByRole("button", { name: "Record delivery" }));
  await waitFor(() => expect(locks.request).toHaveBeenCalledTimes(1));
  await act(async () => {
    setClinicRequestContext({ workspace: "PHA", sessionEpoch: "stale-before-lock" });
    release();
    await awaited;
  });
  expect(localStorage.getItem(receiptDraftGuardKeys(key)[0])).toBeNull();
  expect(save).not.toHaveBeenCalled();
});

it("blocks a deployed decomposed alias without rewriting or removing its value", async () => {
  setOptions(true);
  const save = vi.fn(() => reply(review));
  server.use(http.post(`${method}save_delivery_draft`, save),
    http.post(`${method}delivery_status`, () => reply(null)));
  const parts = [key.company, key.supplier, "DN-e\u0301"].map((part) => part.toUpperCase());
  let hash = 0xcbf29ce484222325n;
  for (const char of JSON.stringify(parts)) {
    hash = BigInt.asUintN(64, (hash ^ BigInt(char.codePointAt(0)!)) * 0x100000001b3n);
  }
  const legacyAlias = `clinic.receipt.draft.${hash.toString(16)}`;
  localStorage.setItem(legacyAlias, "lot-intent-v1:old");
  open();
  const user = await mixed();
  fireEvent.change(screen.getByLabelText("Supplier’s delivery reference"), { target: { value: "DN-é" } });
  expect(screen.getByRole("button", { name: "Record delivery" })).toBeDisabled();
  await user.click(screen.getByRole("button", { name: "Check delivery reference" }));
  await screen.findByText(/No receipt was found/);
  expect(localStorage.getItem(legacyAlias)).toBe("lot-intent-v1:old");
  expect(save).not.toHaveBeenCalled();
});

it("blocks mixed historical aliases when only the reference is retyped in another Unicode form", async () => {
  const company = "Cli\u0301nic Co";
  server.use(http.post(`${method}options`, () => reply({
    ...options, can_record_delivery: true,
    companies: [...options.companies, { name: company, currency: "THB" }],
  })));
  let hash = 0xcbf29ce484222325n;
  for (const char of JSON.stringify([company, key.supplier, "DN-é"].map((part) => part.toUpperCase()))) {
    hash = BigInt.asUintN(64, (hash ^ BigInt(char.codePointAt(0)!)) * 0x100000001b3n);
  }
  const alias = `clinic.receipt.draft.${hash.toString(16)}`;
  localStorage.setItem(alias, "lot-intent-v1:mixed");
  open();
  await header();
  fireEvent.change(screen.getByLabelText("Company", { exact: true }), { target: { value: company } });
  fireEvent.change(screen.getByLabelText("Supplier’s delivery reference"), { target: { value: "DN-e\u0301" } });
  await screen.findByText(/The result is unknown/);
  expect(localStorage.getItem(alias)).toBe("lot-intent-v1:mixed");
});

it("warns before dirty Back or browser unload and restores list focus after deliberate discard", async () => {
  setOptions(true);
  server.use(http.post(`${method}list_receipts`, () => reply({ rows: [], next_offset: null })));
  renderWithDataRouter([{ path, element: <PharmacyReceivePage /> }],
    { initialEntries: [path], role: "PHA", sessionMode: "live" });
  const user = userEvent.setup();
  await user.click(await screen.findByRole("link", { name: "New receipt" }));
  await mixed();
  const confirm = vi.spyOn(window, "confirm").mockReturnValueOnce(false).mockReturnValueOnce(true);
  const unload = new Event("beforeunload", { cancelable: true });
  window.dispatchEvent(unload);
  expect(unload.defaultPrevented).toBe(true);
  await user.click(screen.getByRole("link", { name: "Back to receipts" }));
  expect(screen.getAllByRole("spinbutton", { name: "Received quantity (Box)" })[0]).toHaveValue(5);
  await user.click(screen.getByRole("link", { name: "Back to receipts" }));
  expect(await screen.findByRole("link", { name: "New receipt" })).toHaveFocus();
  expect(confirm).toHaveBeenCalledTimes(2);
});

it("preserves the durable guard and never accepts a response after the request epoch changes", async () => {
  setOptions(true);
  let release = () => {};
  const pending = new Promise<void>((resolve) => { release = resolve; });
  const save = vi.fn(async () => {
    await pending;
    return reply(review);
  });
  server.use(http.post(`${method}save_delivery_draft`, save));
  open();
  const user = await mixed();
  await user.click(screen.getByRole("button", { name: "Record delivery" }));
  await waitFor(() => expect(save).toHaveBeenCalledTimes(1));
  await act(async () => {
    setClinicRequestContext({ workspace: "PHA", sessionEpoch: "replacement-epoch" });
    release();
    await pending;
  });
  expect(screen.queryByRole("heading", { name: "Receipt PR-7" })).not.toBeInTheDocument();
  expect(Object.keys(localStorage).some((name) => name.startsWith("clinic.receipt.draft."))).toBe(true);
});

it("retains a long-tail supplier for recovery after later searches, with exact-only wildcard handling", async () => {
  const searches: unknown[] = [];
  const recovery: unknown[] = [];
  server.use(
    http.post(`${method}options`, () => reply({ ...options, can_record_delivery: true, suppliers_has_more: true })),
    http.post(`${method}search_suppliers`, async ({ request }) => {
      const body = await request.json();
      searches.push(body);
      if (searches.length === 1) return reply({ suppliers: [{ name: "Long-tail Supply" }], has_more: true });
      return reply({ suppliers: [{ name: "Similar Supplier" }], has_more: false });
    }),
    http.post(`${method}delivery_status`, async ({ request }) => {
      recovery.push(await request.json());
      return reply(null);
    }),
  );
  open();
  await header();
  const user = userEvent.setup();
  const search = screen.getByRole("searchbox", { name: "Supplier ID" });
  fireEvent.change(search, { target: { value: "Long-tail" } });
  await user.click(screen.getByRole("button", { name: "Search suppliers" }));
  await screen.findByText(/More suppliers match/);
  expect(screen.getByRole("combobox", { name: "Supplier" })).toHaveValue("Supply Co");
  await user.click(await screen.findByRole("button", { name: "Long-tail Supply" }));
  expect(screen.getByRole("combobox", { name: "Supplier" })).toHaveValue("Long-tail Supply");
  fireEvent.change(search, { target: { value: "Native_%\\Supply" } });
  await user.click(screen.getByRole("button", { name: "Search suppliers" }));
  await screen.findByText(/No available suppliers match/);
  expect(screen.queryByRole("button", { name: "Similar Supplier" })).not.toBeInTheDocument();
  expect(screen.getByLabelText("Supplier’s delivery reference")).toHaveValue("DN-7");
  expect(screen.getByRole("combobox", { name: "Supplier" })).toHaveValue("Long-tail Supply");
  await user.click(screen.getByRole("button", { name: "Check delivery reference" }));
  await screen.findByText(/No receipt was found/);
  expect(searches).toEqual([
    { query: "Long-tail", exact: false },
    { query: "Native_%\\Supply", exact: true },
  ]);
  expect(recovery).toEqual([{ ...key, supplier: "Long-tail Supply" }]);
});

it.each([undefined, false])("does not offer or call supplier lookup when has_more is %s", async (suppliers_has_more) => {
  const search = vi.fn();
  server.use(
    http.post(`${method}options`, () => reply({ ...options, can_record_delivery: true, suppliers_has_more })),
    http.post(`${method}search_suppliers`, search),
  );
  open();
  await header();
  expect(screen.queryByRole("button", { name: "Search suppliers" })).not.toBeInTheDocument();
  expect(search).not.toHaveBeenCalled();
});

it("ignores superseded supplier results without changing selected supplier", async () => {
  let release = () => {};
  const older = new Promise<void>((resolve) => { release = resolve; });
  const search = vi.fn(async ({ request }: { request: Request }) => {
    const body = await request.json() as { query: string };
    if (body.query === "Old") {
      await older;
      return reply({ suppliers: [{ name: "Old Supplier" }] });
    }
    return reply({ suppliers: [{ name: "New Supplier" }] });
  });
  server.use(
    http.post(`${method}options`, () => reply({ ...options, can_record_delivery: true, suppliers_has_more: true })),
    http.post(`${method}search_suppliers`, search),
  );
  open();
  await header();
  const user = userEvent.setup();
  const input = screen.getByRole("searchbox", { name: "Supplier ID" });
  fireEvent.change(input, { target: { value: "Old" } });
  await user.click(screen.getByRole("button", { name: "Search suppliers" }));
  await waitFor(() => expect(search).toHaveBeenCalledTimes(1));
  fireEvent.change(input, { target: { value: "New" } });
  await user.click(screen.getByRole("button", { name: "Search suppliers" }));
  await screen.findByRole("button", { name: "New Supplier" });
  await act(async () => { release(); await older; });
  expect(screen.queryByRole("button", { name: "Old Supplier" })).not.toBeInTheDocument();
  expect(screen.getByRole("combobox", { name: "Supplier" })).toHaveValue("Supply Co");
});
