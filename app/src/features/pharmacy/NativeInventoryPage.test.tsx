import { webcrypto } from "node:crypto";
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { ROUTES } from "../../app/routes";
import { useSession } from "../../app/SessionProvider";
import { SURFACE_ROUTES } from "../../app/surface-routes";
import { LOCALE_KEY } from "../../i18n/locale-storage";
import { installDialogMethods } from "../../test/dialog";
import { server } from "../../test/msw/server";
import { NATIVE_BOOTSTRAP, nativeSession } from "../../test/network-spy";
import { renderWithDataRouter } from "../../test/render";
import { clearNativeCsrfToken } from "../../transport/native/session";

const batchRecords = [
  { name: "PCM-P6L042", batch_id: "P6L042", item: "PARACETAMOL-500MG-TAB", expiry_date: "2027-02-28", disabled: 0 },
  { name: "AMX-A7P193", batch_id: "A7P193", item: "AMOXICILLIN-500MG-CAP", expiry_date: "2027-09-30", disabled: 1 },
  { name: "NS-S8H071", batch_id: "S8H071", item: "SODIUM-CHLORIDE-09-100ML", expiry_date: "2028-06-30", disabled: 0 },
];
const balance = { name: "BIN-88", item_code: "PARACETAMOL-500MG-TAB", warehouse: "Main Pharmacy - CL", stock_uom: "Tablet", actual_qty: 125.5, projected_qty: 125.5 };
const reorderLevels = [{
  warehouse: "Main Pharmacy - CL", warehouse_group: "Main Pharmacy - CL",
  warehouse_reorder_level: 20, warehouse_reorder_qty: 20, material_request_type: "Purchase",
}];
const movement = {
  name: "SLE-204", item_code: "PARACETAMOL-500MG-TAB", warehouse: "Main Pharmacy - CL",
  posting_date: "2026-11-20", posting_time: "09:42:11", actual_qty: -2.5,
  qty_after_transaction: 125.5, voucher_type: "Stock Entry", voucher_no: "MAT-STE-2026-00061", is_cancelled: 0,
};

function rows(doctype: string, data: unknown[]) {
  server.use(http.get(`/api/resource/${encodeURIComponent(doctype)}`, () => HttpResponse.json({ data })));
  if (doctype === "Bin") {
    server.use(http.get("/api/resource/Item/:item", () => HttpResponse.json({ data: { reorder_levels: reorderLevels } })));
  }
}

function open(path: string, withSessionChange = false) {
  const route = SURFACE_ROUTES.find((candidate) => candidate.path === path)!;
  return renderWithDataRouter([{
    path,
    element: <>{withSessionChange && <SessionChange />}{route.element}</>,
  }], { initialEntries: [path], role: "PHA" });
}

function SessionChange() {
  const { refresh } = useSession();
  return <button type="button" onClick={() => { void refresh(); }}>Change session</button>;
}

beforeEach(() => {
  localStorage.setItem(LOCALE_KEY, "en");
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  server.use(http.get(NATIVE_BOOTSTRAP, () => nativeSession("PHA")),
    http.post("/api/method/clinic_ui.api.inventory.stock_item_setup_options", () => HttpResponse.json({
      message: { item_groups: [], uoms: [], can_create: false, item_defaults: null, batch_tracking_available: false },
    })));
});

afterEach(() => {
  vi.unstubAllEnvs();
  vi.restoreAllMocks();
  clearNativeCsrfToken();
  localStorage.removeItem(LOCALE_KEY);
});

it.each([
  [ROUTES.pharmacyItems, "Medicines, supplies & services"],
  [ROUTES.pharmacyBatches, "Positive physical stock batches"],
  [ROUTES.pharmacyBalances, "Item–location stock & thresholds"],
  [ROUTES.pharmacyMovements, "Immutable ledger"],
])("keeps fixture content and makes no native read at %s in fixture mode", async (path, caption) => {
  vi.stubEnv("VITE_CLINIC_NATIVE", "0");
  const fetchSpy = vi.spyOn(globalThis, "fetch");
  server.use(http.get("/api/resource/:doctype", () => HttpResponse.json({ data: [] })));
  open(path);
  expect(await screen.findByRole("table", { name: caption })).toBeVisible();
  expect(screen.getByText("Demo data", { exact: true })).toBeVisible();
  expect(screen.queryByRole("button", { name: "Set up product" })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: medicationAction })).not.toBeInTheDocument();
  expect(fetchSpy.mock.calls.map(([url, options]) => [String(url), options?.method ?? "GET"]))
    .toEqual([["/api/session", "GET"]]);
});

const productAPI = "/api/method/clinic_ui.api.inventory.";
function enrolledPharmacy() {
  server.use(http.get(NATIVE_BOOTSTRAP, async () => {
    const { message } = await nativeSession("PHA").json();
    return HttpResponse.json({ message: { ...message, eligibleWorkspaces: ["PHA"] } });
  }));
}

it("shows only one product setup after authorized options resolve, and restores focus when closed", async () => {
  const restore = installDialogMethods();
  try {
    enrolledPharmacy();
    rows("Item", []);
    let release!: () => void;
    const delayed = new Promise<void>((resolve) => { release = resolve; });
    const requested = vi.fn();
    server.use(http.post(`${productAPI}stock_item_setup_options`, async ({ request }) => {
      requested(await request.json());
      await delayed;
      return HttpResponse.json({ message: { item_groups: ["Supplies"], uoms: ["Box"], can_create: true,
        item_defaults: { is_stock_item: true, is_purchase_item: false, is_sales_item: true, has_batch_no: false,
          has_expiry_date: false, shelf_life_in_days: 0 }, batch_tracking_available: true } });
    }));
    open(ROUTES.pharmacyItems);
    await waitFor(() => expect(requested).toHaveBeenCalledOnce());
    expect(screen.queryByRole("button", { name: "Set up product" })).not.toBeInTheDocument();
    release();
    const trigger = await screen.findByRole("button", { name: "Set up product" });
    expect(requested).toHaveBeenCalledExactlyOnceWith({ unified: true });
    expect(screen.getAllByRole("button", { name: "Set up product" })).toHaveLength(1);
    expect(screen.queryByRole("button", { name: "New stock item" })).not.toBeInTheDocument();
    const user = userEvent.setup();
    await user.click(trigger);
    const dialog = within(screen.getByRole("dialog", { name: "Set up product" }));
    expect(dialog.queryByLabelText("Product use")).not.toBeInTheDocument();
    expect(dialog.getByLabelText("Maintain Stock")).toBeChecked();
    expect(dialog.getByLabelText("Allow Purchase")).not.toBeChecked();
    expect(dialog.getByLabelText("Allow Sales")).toBeChecked();
    expect(dialog.queryByLabelText(/selling price/i)).not.toBeInTheDocument();
    await user.click(dialog.getByRole("button", { name: "Close" }));
    expect(trigger).toHaveFocus();
  } finally { restore(); }
});

it("exposes no setup action when unified create is denied", async () => {
  enrolledPharmacy();
  rows("Item", []);
  const checked = vi.fn();
  server.use(http.post(`${productAPI}stock_item_setup_options`, () => {
    checked();
    return HttpResponse.json({ message: { item_groups: ["Supplies"], uoms: ["Box"], can_create: false,
      item_defaults: null, batch_tracking_available: false } });
  }));
  open(ROUTES.pharmacyItems);
  await waitFor(() => expect(checked).toHaveBeenCalledOnce());
  expect(screen.queryByRole("button", { name: "Set up product" })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "New stock item" })).not.toBeInTheDocument();
});

const medicationOptions = {
  price_list: "Clinic selling", currency: "THB", item_groups: ["Medicines"], uoms: ["Tablet", "mg"],
  medication_classes: ["Synthetic class"], dosage_forms: ["Tablet"],
};
const medicationInput = {
  code: "RX-TEST", name: "Fictional medicine", group: "Medicines", uom: "Tablet",
  price_list: "Clinic selling", rate: 32.5, is_medication: true,
  medication_class: "Synthetic class", strength: 10, strength_uom: "mg", dosage_form: "Tablet",
};
const medicationReceipt = { item_code: "RX-TEST", medication: "MED-TEST", item_price: "PRICE-TEST" };
const medicationAction = "Set up medication";

const trackingOptions = { batch_tracking_available: true, expiry_tracking_available: true };
const lotLabel = "Track lot numbers";
const expiryLabel = "Track expiry dates";
const shelfLifeLabel = "Shelf life (days)";

function mockMedicationOptions(tracking: Partial<typeof trackingOptions> = {}) {
  rows("Item", []);
  enrolledPharmacy();
  server.use(http.get(`${productAPI}product_setup_options`, () => HttpResponse.json({ message: { ...medicationOptions, ...tracking } })));
}

async function fillMedication(user: ReturnType<typeof userEvent.setup>, drawer: ReturnType<typeof within>) {
  await user.type(drawer.getByLabelText("Product code"), medicationInput.code);
  await user.type(drawer.getByLabelText("Product name"), medicationInput.name);
  await user.selectOptions(drawer.getByLabelText("Product group"), medicationInput.group);
  await user.selectOptions(drawer.getByLabelText("Stock unit"), medicationInput.uom);
  await user.type(drawer.getByLabelText("Selling price per stock unit"), "32.5");
  await user.selectOptions(drawer.getByLabelText("Medication class"), medicationInput.medication_class);
  await user.type(drawer.getByLabelText("Strength"), "10");
  await user.selectOptions(drawer.getByLabelText("Strength unit"), medicationInput.strength_uom);
  await user.selectOptions(drawer.getByLabelText("Dosage form"), medicationInput.dosage_form);
}

function mockStockOptions() {
  server.use(http.post(`${productAPI}stock_item_setup_options`, () => HttpResponse.json({
    message: { item_groups: ["Supplies"], uoms: ["Box"], can_create: true,
      item_defaults: { is_stock_item: true, is_purchase_item: true, is_sales_item: false, has_batch_no: false,
        has_expiry_date: false, shelf_life_in_days: 0 }, batch_tracking_available: false },
  })));
}

afterEach(() => {
  for (const key of Object.keys(localStorage).filter((key) => key.startsWith("clinic.product-setup.pending."))) {
    localStorage.removeItem(key);
  }
});

it("sets up an orderable medication beside the purchase-only stock action and restores focus", async () => {
  const restore = installDialogMethods();
  try {
    mockMedicationOptions();
    mockStockOptions();
    const write = vi.fn();
    let saved = false;
    server.use(http.get("/api/resource/Item", () => HttpResponse.json({ data: saved ? [{
      name: "RX-TEST", item_code: "RX-TEST", item_name: "Fictional medicine", stock_uom: "Tablet",
      is_stock_item: 1, disabled: 0, has_batch_no: 0,
    }] : [] })), http.post(`${productAPI}create_product`, async ({ request }) => {
      write(await request.json(), request.headers.get("X-Clinic-Workspace"), request.headers.get("X-Frappe-CSRF-Token"));
      saved = true;
      return HttpResponse.json({ message: medicationReceipt });
    }));
    open(ROUTES.pharmacyItems);
    const user = userEvent.setup();
    const stock = await screen.findByRole("button", { name: "Set up product" });
    const trigger = await screen.findByRole("button", { name: medicationAction });
    await user.click(stock);
    const stockDrawer = within(screen.getByRole("dialog", { name: "Set up product" }));
    expect(stockDrawer.getByLabelText("Allow Purchase")).toBeChecked();
    expect(stockDrawer.getByLabelText("Allow Sales")).not.toBeChecked();
    await user.click(stockDrawer.getByRole("button", { name: "Close" }));
    expect(stock).toHaveFocus();
    await user.tab();
    expect(trigger).toHaveFocus();
    await user.keyboard("{Enter}");
    const drawer = within(screen.getByRole("dialog", { name: medicationAction }));
    expect(drawer.getByRole("button", { name: "Close" })).toHaveFocus();
    await user.tab();
    expect(drawer.getByLabelText("Product code")).toHaveFocus();
    expect(drawer.queryByRole("checkbox")).not.toBeInTheDocument();
    await fillMedication(user, drawer);
    await user.click(drawer.getByRole("button", { name: "Create medication" }));
    const confirmation = await drawer.findByRole("status");
    expect(confirmation).toHaveTextContent(/MED-TEST.*RX-TEST/);
    expect(confirmation).toHaveTextContent(/does not add stock/i);
    expect(confirmation).toHaveFocus();
    expect(write).toHaveBeenCalledExactlyOnceWith(medicationInput, "PHA", "native-csrf");
    await user.click(drawer.getByRole("button", { name: "Close" }));
    expect(trigger).toHaveFocus();
    expect(await screen.findByRole("button", { name: "Edit item RX-TEST" })).toBeVisible();
  } finally { restore(); }
});

it.each([
  { mode: "ordinary", tracking: { batch_tracking_available: false, expiry_tracking_available: true }, expected: {} },
  { mode: "off", tracking: trackingOptions, expected: {} },
  { mode: "lot-only", tracking: { batch_tracking_available: true, expiry_tracking_available: false }, expected: { has_batch_no: true } },
  { mode: "positive shelf life", tracking: trackingOptions, days: "90",
    expected: { has_batch_no: true, has_expiry_date: true, shelf_life_in_days: 90 } },
  { mode: "manual expiry", tracking: trackingOptions, days: "0",
    expected: { has_batch_no: true, has_expiry_date: true, shelf_life_in_days: 0 } },
  { mode: "expiry turned off", tracking: trackingOptions, days: "90", expected: { has_batch_no: true } },
  { mode: "lot turned off", tracking: trackingOptions, days: "90", expected: {} },
])("sends only active tracking fields for $mode medication", async ({ mode, tracking, days, expected }) => {
  const restore = installDialogMethods();
  try {
    mockMedicationOptions(tracking);
    const write = vi.fn();
    server.use(http.post(`${productAPI}create_product`, async ({ request }) => {
      write(await request.json());
      return HttpResponse.json({ message: medicationReceipt });
    }));
    open(ROUTES.pharmacyItems);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: medicationAction }));
    const drawer = within(screen.getByRole("dialog", { name: medicationAction }));
    expect(drawer.queryByRole("checkbox", { name: expiryLabel })).not.toBeInTheDocument();
    if (tracking.batch_tracking_available) {
      const lot = drawer.getByRole("checkbox", { name: lotLabel });
      expect(lot).not.toBeChecked();
      if (mode !== "off") await user.click(lot);
      if (days !== undefined) {
        const expiry = drawer.getByRole("checkbox", { name: expiryLabel });
        expect(expiry).not.toBeChecked();
        await user.click(expiry);
        const shelfLife = drawer.getByRole("spinbutton", { name: shelfLifeLabel });
        expect(shelfLife).toHaveValue(null);
        await user.type(shelfLife, days);
        if (mode === "expiry turned off" || mode === "lot turned off") {
          await user.click(mode === "expiry turned off" ? expiry : lot);
          expect(drawer.queryByRole("spinbutton", { name: shelfLifeLabel })).not.toBeInTheDocument();
          if (mode === "lot turned off") {
            expect(drawer.queryByRole("checkbox", { name: expiryLabel })).not.toBeInTheDocument();
            await user.click(lot);
            expect(drawer.getByRole("checkbox", { name: expiryLabel })).not.toBeChecked();
          }
          await user.click(drawer.getByRole("checkbox", { name: expiryLabel }));
          expect(drawer.getByRole("spinbutton", { name: shelfLifeLabel })).toHaveValue(null);
          await user.click(mode === "expiry turned off" ? drawer.getByRole("checkbox", { name: expiryLabel }) : lot);
        }
      } else {
        expect(drawer.queryByRole("checkbox", { name: expiryLabel })).not.toBeInTheDocument();
      }
    } else {
      expect(drawer.queryByRole("checkbox", { name: lotLabel })).not.toBeInTheDocument();
    }
    await fillMedication(user, drawer);
    await user.click(drawer.getByRole("button", { name: "Create medication" }));
    expect(await drawer.findByRole("status")).toHaveTextContent(/does not add stock/i);
    expect(write).toHaveBeenCalledExactlyOnceWith({ ...medicationInput, ...expected });
    const body = write.mock.calls[0]?.[0];
    if (mode === "expiry turned off" || mode === "lot turned off") {
      expect(body).not.toHaveProperty("shelf_life_in_days");
    }
  } finally { restore(); }
});

it("blocks blank, negative and fractional shelf life when expiry is on", async () => {
  const restore = installDialogMethods();
  try {
    mockMedicationOptions(trackingOptions);
    const write = vi.fn();
    server.use(http.post(`${productAPI}create_product`, () => {
      write();
      return HttpResponse.json({ message: medicationReceipt });
    }));
    open(ROUTES.pharmacyItems);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: medicationAction }));
    const drawer = within(screen.getByRole("dialog", { name: medicationAction }));
    await user.click(drawer.getByRole("checkbox", { name: lotLabel }));
    await user.click(drawer.getByRole("checkbox", { name: expiryLabel }));
    await fillMedication(user, drawer);
    const shelfLife = drawer.getByRole("spinbutton", { name: shelfLifeLabel });
    for (const invalid of ["", "-1", "1.5"]) {
      await user.clear(shelfLife);
      if (invalid) await user.type(shelfLife, invalid);
      expect(shelfLife).toBeInvalid();
      await user.click(drawer.getByRole("button", { name: "Create medication" }));
      expect(write).not.toHaveBeenCalled();
    }
    await user.clear(shelfLife);
    await user.type(shelfLife, "0");
    expect(shelfLife).toBeValid();
    await user.click(drawer.getByRole("button", { name: "Create medication" }));
    expect(await drawer.findByRole("status")).toBeVisible();
    expect(write).toHaveBeenCalledOnce();
  } finally { restore(); }
});

it.each([expiryLabel, lotLabel])("clears the shelf life error when turning off %s", async (label) => {
  const restore = installDialogMethods();
  try {
    mockMedicationOptions(trackingOptions);
    open(ROUTES.pharmacyItems);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: medicationAction }));
    const drawer = within(screen.getByRole("dialog", { name: medicationAction }));
    await user.click(drawer.getByRole("checkbox", { name: lotLabel }));
    await user.click(drawer.getByRole("checkbox", { name: expiryLabel }));
    await fillMedication(user, drawer);
    const formId = drawer.getByRole("button", { name: "Create medication" }).getAttribute("form");
    const form = formId && document.getElementById(formId);
    if (!(form instanceof HTMLFormElement)) throw new Error("Medication form not found");
    // Exercise the submit guard directly, without native constraint validation.
    fireEvent.submit(form);
    expect(drawer.getByRole("alert")).toHaveTextContent(/whole number of days, 0 or more/i);
    await user.click(drawer.getByRole("checkbox", { name: label }));
    expect(drawer.queryByRole("alert")).not.toBeInTheDocument();
  } finally { restore(); }
});

it.each([
  new HttpResponse(null, { status: 403 }),
  new HttpResponse(null, { status: 503 }),
  HttpResponse.json({ message: { ...medicationOptions, medication_classes: [] } }),
  HttpResponse.json({ message: { ...medicationOptions, dosage_forms: [] } }),
])("does not offer medication setup when native options are unavailable (%#)", async (options) => {
  const checked = vi.fn();
  const fetchSpy = vi.spyOn(globalThis, "fetch");
  rows("Item", []);
  enrolledPharmacy();
  mockStockOptions();
  server.use(http.get(`${productAPI}product_setup_options`, () => {
    checked();
    return options;
  }));
  open(ROUTES.pharmacyItems);
  expect(await screen.findByRole("button", { name: "Set up product" })).toBeVisible();
  await waitFor(() => expect(checked).toHaveBeenCalledOnce());
  const optionsIndex = fetchSpy.mock.calls.findIndex(([url]) => url === `${productAPI}product_setup_options`);
  await act(async () => { await fetchSpy.mock.results[optionsIndex]!.value; });
  expect(screen.queryByRole("button", { name: medicationAction })).not.toBeInTheDocument();
});

it("uses Thai copy for the dedicated medication form", async () => {
  const restore = installDialogMethods();
  try {
    localStorage.setItem(LOCALE_KEY, "th");
    mockMedicationOptions(trackingOptions);
    open(ROUTES.pharmacyItems);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "ตั้งค่ายา" }));
    const drawer = within(screen.getByRole("dialog", { name: "ตั้งค่ายา" }));
    expect(drawer.getByRole("group", { name: "รายละเอียดยา" })).toBeVisible();
    expect(drawer.getByRole("button", { name: "สร้างรายการยา" })).toBeVisible();
    await user.click(drawer.getByRole("checkbox", { name: "ติดตามหมายเลขล็อต" }));
    await user.click(drawer.getByRole("checkbox", { name: "ติดตามวันหมดอายุ" }));
    expect(drawer.getByRole("spinbutton", { name: "อายุยา (วัน)" })).toHaveAccessibleDescription(/0.*กรอกวันหมดอายุเอง/);
    expect(drawer.getByText(/ระบุหมายเลขล็อตและวันหมดอายุจริงตอนรับสินค้า/)).toBeVisible();
  } finally { restore(); }
});

it("aborts pending medication options on session renewal and ignores late availability", async () => {
  let release!: () => void;
  const delayed = new Promise<void>((resolve) => { release = resolve; });
  try {
    mockMedicationOptions();
    let previousSignal: AbortSignal | undefined;
    server.use(http.get(`${productAPI}product_setup_options`, async ({ request }) => {
      previousSignal = request.signal;
      await delayed;
      return HttpResponse.json({ message: medicationOptions });
    }));
    open(ROUTES.pharmacyItems, true);
    await waitFor(() => expect(previousSignal).toBeDefined());
    expect(screen.queryByRole("button", { name: medicationAction })).not.toBeInTheDocument();
    const checked = vi.fn();
    server.use(http.get(NATIVE_BOOTSTRAP, async () => {
      const { message } = await nativeSession("PHA").json();
      return HttpResponse.json({ message: { ...message, sessionEpoch: "renewed-epoch", eligibleWorkspaces: ["PHA"] } });
    }), http.get(`${productAPI}product_setup_options`, () => {
      checked();
      return HttpResponse.json({ message: { ...medicationOptions, dosage_forms: [] } });
    }));
    await userEvent.setup().click(screen.getByRole("button", { name: "Change session" }));
    await waitFor(() => expect(checked).toHaveBeenCalledOnce());
    expect(previousSignal?.aborted).toBe(true);
    await act(async () => { release(); });
    expect(screen.queryByRole("button", { name: medicationAction })).not.toBeInTheDocument();
  } finally { release(); }
});

it.each(["duplicate", "lost", "item-only", "wrong-code"] as const)("never replays medication creation after %s", async (mode) => {
  const restore = installDialogMethods();
  try {
    mockMedicationOptions(trackingOptions);
    const writes = vi.fn();
    server.use(
      http.get("/api/resource/Item", ({ request }) => HttpResponse.json({
        data: new URL(request.url).searchParams.get("filters") === '{"item_code":"RX-TEST"}'
          ? [{ item_code: "RX-TEST", item_name: "Existing item", stock_uom: "Tablet" }] : [],
      })),
      http.post(`${productAPI}create_product`, async ({ request }) => {
        writes(await request.json());
        if (mode === "duplicate") return new HttpResponse(null, { status: 409 });
        if (mode === "lost") return HttpResponse.error();
        return HttpResponse.json({ message: mode === "item-only" ? { ...medicationReceipt, medication: null }
          : { ...medicationReceipt, item_code: "DIFFERENT" } });
      }),
    );
    open(ROUTES.pharmacyItems);
    const user = userEvent.setup();
    const trigger = await screen.findByRole("button", { name: medicationAction });
    await user.click(trigger);
    let drawer = within(screen.getByRole("dialog", { name: medicationAction }));
    await fillMedication(user, drawer);
    await user.click(drawer.getByRole("checkbox", { name: lotLabel }));
    await user.click(drawer.getByRole("checkbox", { name: expiryLabel }));
    await user.type(drawer.getByRole("spinbutton", { name: shelfLifeLabel }), "0");
    await user.click(drawer.getByRole("button", { name: "Create medication" }));
    const alert = await drawer.findByRole("alert");
    expect(alert).toHaveTextContent(mode === "duplicate" ? /code already exists/i : /couldn’t be confirmed/i);
    expect(alert).toHaveFocus();
    expect(drawer.getByRole("button", { name: "Create medication" })).toBeDisabled();
    if (mode !== "duplicate") expect(drawer.getByRole("checkbox", { name: lotLabel })).toBeDisabled();
    await user.click(drawer.getByRole("button", { name: "Check catalog" }));
    expect(await drawer.findByRole("status")).toHaveTextContent(/does not confirm medication setup/i);
    expect(drawer.queryByText(/MED-TEST/)).not.toBeInTheDocument();
    if (mode !== "duplicate") {
      await user.click(drawer.getByRole("button", { name: "Close" }));
      await user.click(trigger);
      drawer = within(screen.getByRole("dialog", { name: medicationAction }));
      await fillMedication(user, drawer);
      await user.click(drawer.getByRole("button", { name: "Create medication" }));
      expect(await drawer.findByRole("alert")).toHaveTextContent(/do not submit this code again/i);
    }
    expect(writes).toHaveBeenCalledExactlyOnceWith({
      ...medicationInput, has_batch_no: true, has_expiry_date: true, shelf_life_in_days: 0,
    });
  } finally { restore(); }
});

it("does not publish a delayed duplicate lookup for code A after code B is submitted", async () => {
  const restore = installDialogMethods();
  let release!: () => void;
  const delayed = new Promise<void>((resolve) => { release = resolve; });
  const lookupA = '{"item_code":"RX-TEST"}';
  try {
    mockMedicationOptions();
    const writes: string[] = [];
    const started = vi.fn();
    server.use(
      http.post(`${productAPI}create_product`, async ({ request }) => {
        const { code } = await request.json() as { code: string };
        writes.push(code);
        return new HttpResponse(null, { status: 409 });
      }),
      http.get("/api/resource/Item", async ({ request }) => {
        const filter = new URL(request.url).searchParams.get("filters");
        if (filter === lookupA) {
          started();
          await delayed;
          return HttpResponse.json({ data: [{ item_code: "RX-TEST", item_name: "Existing item A", stock_uom: "Tablet" }] });
        }
        return HttpResponse.json({ data: filter === '{"item_code":"RX-OTHER"}'
          ? [{ item_code: "RX-OTHER", item_name: "Existing item B", stock_uom: "Tablet" }] : [] });
      }),
    );
    const fetchSpy = vi.spyOn(globalThis, "fetch");
    open(ROUTES.pharmacyItems);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: medicationAction }));
    const drawer = within(screen.getByRole("dialog", { name: medicationAction }));
    await fillMedication(user, drawer);
    await user.click(drawer.getByRole("button", { name: "Create medication" }));
    await user.click(await drawer.findByRole("button", { name: "Check catalog" }));
    await waitFor(() => expect(started).toHaveBeenCalledOnce());
    const lookupIndex = fetchSpy.mock.calls.findIndex(([url]) => String(url).includes(encodeURIComponent(lookupA)));
    const pending = fetchSpy.mock.results[lookupIndex]!.value;
    const code = drawer.getByLabelText("Product code");
    await user.clear(code);
    await user.type(code, "RX-OTHER");
    await user.click(drawer.getByRole("button", { name: "Create medication" }));
    expect(await drawer.findByRole("alert")).toHaveTextContent(/code already exists/i);
    expect(writes).toEqual(["RX-TEST", "RX-OTHER"]);

    await act(async () => {
      release();
      await Promise.allSettled([pending]);
    });
    expect(drawer.queryByText(/Existing item A/)).not.toBeInTheDocument();
    await user.click(drawer.getByRole("button", { name: "Check catalog" }));
    expect(await drawer.findByRole("status")).toHaveTextContent(/RX-OTHER.*Existing item B/);
  } finally { release(); restore(); }
});

it("drops an in-flight medication result on actor change and never repeats the write", async () => {
  const restore = installDialogMethods();
  let release!: () => void;
  const delayed = new Promise<void>((resolve) => { release = resolve; });
  try {
    mockMedicationOptions();
    const writes = vi.fn();
    const replacement = vi.fn();
    server.use(http.post(`${productAPI}create_product`, async () => {
      writes();
      await delayed;
      return HttpResponse.json({ message: medicationReceipt });
    }));
    open(ROUTES.pharmacyItems, true);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: medicationAction }));
    const drawer = within(screen.getByRole("dialog", { name: medicationAction }));
    await fillMedication(user, drawer);
    await user.click(drawer.getByRole("button", { name: "Create medication" }));
    await waitFor(() => expect(writes).toHaveBeenCalledOnce());
    server.use(http.get(NATIVE_BOOTSTRAP, async () => {
      const { message } = await nativeSession("PHA").json();
      return HttpResponse.json({ message: { ...message, sessionEpoch: "replacement-epoch",
        eligibleWorkspaces: ["PHA"], user: { ...message.user, id: "pharmacy-replacement" } } });
    }), http.get(`${productAPI}product_setup_options`, () => {
      replacement();
      return HttpResponse.json({ message: { ...medicationOptions, dosage_forms: [] } });
    }));
    fireEvent.click(screen.getByRole("button", { name: "Change session" }));
    await waitFor(() => expect(replacement).toHaveBeenCalledOnce());
    expect(screen.queryByRole("dialog", { name: medicationAction })).not.toBeInTheDocument();
    await act(async () => { release(); });
    expect(screen.queryByRole("button", { name: medicationAction })).not.toBeInTheDocument();
    expect(screen.queryByText(/MED-TEST/)).not.toBeInTheDocument();
    expect(writes).toHaveBeenCalledOnce();
  } finally { release(); restore(); }
});

const product = { code: "TEST-SUPPLY", name: "Fictional supply", group: "Supplies", uom: "Box" };
const persistedItem = {
  code: product.code, name: "Saved fictional supply", group: "Supplies", uom: "Box",
  version: "saved-v1", can_edit_item: true, item_groups: ["Supplies", "Dressings"],
  prices_available: true, prices_has_more: false, next_price_cursor: null as string | null,
  prices: [{ id: "PRICE-SELL", version: "price-v1", price_list: "Clinic selling", currency: "THB", uom: "Box",
    rate: 20, can_edit: true, selling: true, buying: false, valid_from: "2026-11-01", valid_upto: "2026-11-30" }],
};

it("adds a selling price later from the existing linked prices view", async () => {
  const restore = installDialogMethods();
  try {
    vi.stubGlobal("crypto", webcrypto);
    enrolledPharmacy();
    let added = false;
    const price = { item_code: product.code, price_list: "Clinic selling", price_list_rate: -2 };
    const write = vi.fn();
    rows("Item", [{ name: product.code, item_code: product.code, item_name: product.name, stock_uom: product.uom,
      is_stock_item: 1, disabled: 0, has_batch_no: 0 }]);
    server.use(
      http.post(`${productAPI}product_detail`, () => HttpResponse.json({
        message: { ...persistedItem, prices: added ? persistedItem.prices : [] },
      })),
      http.post(`${productAPI}stock_item_price_options`, async ({ request }) => {
        expect(await request.json()).toEqual({ item_code: product.code });
        return HttpResponse.json({ message: { price_lists: [{ name: price.price_list, currency: "THB" }], default_price_list: null } });
      }),
      http.post(`${productAPI}create_stock_item_price`, async ({ request }) => {
        write(await request.json());
        added = true;
        return HttpResponse.json({ message: { ...price, item_price: "PRICE-SELL", currency: "THB" } });
      }),
    );
    open(ROUTES.pharmacyItems);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Edit item TEST-SUPPLY" }));
    const editor = within(screen.getByRole("dialog", { name: "Edit item" }));
    const name = await editor.findByLabelText("Product name");
    await user.clear(name);
    await user.type(name, "Unsaved item edit");
    await user.click(await editor.findByRole("button", { name: "Add selling price" }));
    expect(editor.getByLabelText("Price List")).toHaveValue("");
    expect(editor.getByLabelText("Price List")).toHaveFocus();
    await user.selectOptions(editor.getByLabelText("Price List"), price.price_list);
    await user.type(editor.getByLabelText("Rate"), "-2");
    await user.click(editor.getByRole("button", { name: "Save selling price" }));
    expect(await editor.findByRole("button", { name: "Open price PRICE-SELL" })).toBeVisible();
    expect(name).toHaveValue("Unsaved item edit");
    expect(write).toHaveBeenCalledExactlyOnceWith(price);
  } finally { restore(); vi.unstubAllGlobals(); }
});

it.each(["saved", "stale", "unknown", "rejected"] as const)("edits the same existing SKU without a price projection (%s)", async (outcome) => {
  const restore = installDialogMethods();
  const read = vi.fn();
  const write = vi.fn();
  const create = vi.fn();
  const saved = { ...persistedItem, prices_available: false, prices: [] };
  const next = { ...saved, name: "New item name", version: "saved-v2" };
  let current = saved;
  rows("Item", [{ name: "NATIVE-ID", item_code: product.code, item_name: saved.name, stock_uom: "Box",
    is_stock_item: 1, disabled: 0, has_batch_no: 0 }]);
  server.use(
    http.post(`${productAPI}product_detail`, async ({ request }) => {
      read(await request.json());
      return HttpResponse.json({ message: current });
    }),
    http.post(`${productAPI}create_product`, create),
    http.post(`${productAPI}update_product`, async ({ request }) => {
      write(await request.json());
      if (outcome === "unknown") { current = { ...saved, name: next.name }; return HttpResponse.error(); }
      if (outcome === "stale") { current = next; return new HttpResponse(null, { status: 409 }); }
      if (outcome === "rejected") return new HttpResponse(null, { status: 417 });
      current = next;
      return HttpResponse.json({ message: next });
    }),
  );
  try {
    open(ROUTES.pharmacyItems);
    const user = userEvent.setup();
    const edit = await screen.findByRole("button", { name: "Edit item TEST-SUPPLY" });
    await user.click(edit);
    const editor = within(screen.getByRole("dialog", { name: "Edit item" }));
    const name = await editor.findByLabelText("Product name");
    expect(name).toHaveValue(saved.name);
    expect(editor.getByText("Linked prices couldn’t be loaded.")).toBeVisible();
    expect(editor.queryByLabelText("Rate")).not.toBeInTheDocument();
    expect(editor.queryByLabelText(/stock unit|quantity/i)).not.toBeInTheDocument();
    await user.clear(name);
    await user.type(name, next.name);
    await user.click(editor.getByRole("button", { name: "Save item details" }));
    if (outcome === "saved") {
      expect(await editor.findByText("Item changes saved.")).toBeVisible();
      await user.click(editor.getByRole("button", { name: "Close" }));
      expect(edit).toHaveFocus();
      await user.click(edit);
      expect(await within(screen.getByRole("dialog", { name: "Edit item" })).findByLabelText("Product name")).toHaveValue(next.name);
    } else {
      const message = outcome === "stale" ? /changed since you opened it/i : outcome === "unknown"
        ? /save couldn’t be confirmed/i : /changes weren’t saved/i;
      expect(await editor.findByText(message)).toBeVisible();
      expect(name).toHaveValue(next.name);
      expect(editor.queryByText("Item changes saved.")).not.toBeInTheDocument();
      if (outcome !== "rejected") {
        expect(editor.getByRole("button", { name: "Save item details" })).toBeDisabled();
        await user.click(editor.getByRole("button", { name: "Check saved item" }));
        expect(await editor.findByText(outcome === "stale" ? /newer saved version/i : message)).toBeVisible();
        expect(name).toHaveValue(next.name);
        expect(editor.queryByText("Item changes saved.")).not.toBeInTheDocument();
      }
    }
    expect(write).toHaveBeenCalledExactlyOnceWith({ code: product.code, version: saved.version, changes: { name: next.name } });
    expect(read).toHaveBeenCalledWith({ code: product.code });
    expect(create).not.toHaveBeenCalled();
  } finally {
    restore();
    for (const key of Object.keys(localStorage).filter((key) => key.startsWith("clinic.product-edit.pending."))) localStorage.removeItem(key);
  }
});

it.each(["saved", "stale", "unknown"] as const)("saves only the selected linked price on a later page (%s)", async (mode) => {
  const restore = installDialogMethods();
  const selected = { ...persistedItem.prices[0]!, id: "PRICE-SPECIAL", customer: "Example Customer", uom: null };
  const other = { ...selected, id: "PRICE-READONLY", can_edit: false };
  const initial = { ...persistedItem, prices_has_more: true, next_price_cursor: "page-2" };
  let prices = [selected, other];
  const update = vi.fn();
  rows("Item", [{ name: "NATIVE-ID", item_code: product.code, item_name: initial.name, stock_uom: "Box",
    is_stock_item: 1, disabled: 0, has_batch_no: 0 }]);
  server.use(
    http.post(`${productAPI}product_detail`, async ({ request }) => {
      const body: unknown = await request.json();
      if (typeof body === "object" && body !== null && "price_cursor" in body) {
        expect(body).toEqual({ code: product.code, price_cursor: "page-2" });
        return HttpResponse.json({ message: { ...persistedItem, prices } });
      }
      expect(body).toEqual({ code: product.code });
      return HttpResponse.json({ message: initial });
    }),
    http.post(`${productAPI}update_product`, async ({ request }) => {
      update(await request.json());
      if (mode === "unknown") { prices = [other]; return HttpResponse.error(); }
      prices = [other, { ...selected, rate: 24.125, version: "price-v2" }];
      return mode === "stale" ? new HttpResponse(null, { status: 409 }) : HttpResponse.json({ message: initial });
    }),
  );
  try {
    open(ROUTES.pharmacyItems);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Edit item TEST-SUPPLY" }));
    const editor = within(screen.getByRole("dialog", { name: "Edit item" }));
    const name = await editor.findByLabelText("Product name");
    await user.clear(name);
    await user.type(name, "Unsaved item name");
    expect(editor.queryByLabelText("Rate")).not.toBeInTheDocument();
    await user.click(editor.getByRole("button", { name: "Load more selling prices" }));
    await user.click(await editor.findByRole("button", { name: "Open price PRICE-READONLY" }));
    expect(editor.queryByRole("button", { name: "Save price" })).not.toBeInTheDocument();
    await user.click(editor.getByRole("button", { name: "Back to item" }));
    await user.click(editor.getByRole("button", { name: "Open price PRICE-SPECIAL" }));
    const rate = editor.getByLabelText("Rate");
    expect(editor.getByText("Example Customer")).toBeVisible();
    expect(rate).toHaveValue(20);
    await user.clear(rate);
    await user.type(rate, "24.125");
    await user.click(editor.getByRole("button", { name: "Save price" }));
    if (mode === "saved") {
      expect(await editor.findByText("Price saved.")).toBeVisible();
      await user.click(editor.getByRole("button", { name: "Back to item" }));
      expect(editor.getByLabelText("Product name")).toHaveValue("Unsaved item name");
    } else {
      await user.click(await editor.findByRole("button", { name: "Check saved price" }));
      if (mode === "stale") expect(await editor.findByText(/newer saved version/)).toBeVisible();
      else {
        expect(await editor.findByText(/This price is not in the linked list/)).toBeVisible();
        prices = [other, { ...selected, rate: 24.125 }];
        await user.click(editor.getByRole("button", { name: "Check saved price" }));
        expect(await editor.findByText(/No newer version of this price/)).toBeVisible();
        prices = [other, { ...selected, rate: 24.125, version: "price-v2" }];
        await user.click(editor.getByRole("button", { name: "Check saved price" }));
        expect(await editor.findByText(/newer saved version/)).toBeVisible();
      }
      expect(rate).toHaveValue(24.125);
      expect(editor.getByRole("button", { name: "Save price" })).toBeDisabled();
      expect(editor.queryByText("Price saved.")).not.toBeInTheDocument();
    }
    expect(update).toHaveBeenCalledExactlyOnceWith({ code: product.code, price_id: selected.id, version: selected.version, changes: { rate: 24.125 } });
  } finally {
    restore();
    for (const key of Object.keys(localStorage).filter((key) => key.startsWith("clinic.product-edit.pending."))) localStorage.removeItem(key);
  }
});

it.each([
  [ROUTES.pharmacyItems, "Item", "Stock items"],
  [ROUTES.pharmacyBatches, "Batch", "Batch records"],
  [ROUTES.pharmacyBalances, "Bin", "Balances by warehouse"],
  [ROUTES.pharmacyMovements, "Stock Ledger Entry", "Stock ledger"],
])("makes only the expected read requests at %s in native mode", async (path, doctype, caption) => {
  const fetchSpy = vi.spyOn(globalThis, "fetch");
  rows(doctype, []);
  open(path);
  expect(await screen.findByRole("table", { name: caption })).toBeVisible();
  expect(fetchSpy.mock.calls.map(([url, options]) => [String(url).split("?")[0], options?.method ?? "GET"]))
    .toEqual([
      [NATIVE_BOOTSTRAP, "GET"],
      [`/api/resource/${encodeURIComponent(doctype)}`, "GET"],
    ]);
});

it("shows stock item master fields and never a fixture balance", async () => {
  rows("Item", [{ name: "IV-SALINE", item_code: "NS-100ML", item_name: "Normal saline 100 mL", stock_uom: "Bag", disabled: 0, is_stock_item: 1, has_batch_no: 1 }]);
  open(ROUTES.pharmacyItems);
  const row = within(await screen.findByRole("row", { name: /NS-100ML/ }));
  for (const value of ["Normal saline 100 mL", "Bag", "Yes", "Enabled"]) {
    expect(row.getByText(value)).toBeVisible();
  }
  expect(row.getByRole("button", { name: "Edit item NS-100ML" })).toBeVisible();
  expect(screen.queryByRole("columnheader", { name: "On hand" })).not.toBeInTheDocument();
  expect(screen.queryByText("Demo data", { exact: true })).not.toBeInTheDocument();
});

it("shows each batch's item, expiry and record status without implying stock", async () => {
  rows("Batch", batchRecords);
  open(ROUTES.pharmacyBatches);
  for (const batch of batchRecords) {
    const row = within(await screen.findByRole("row", { name: new RegExp(batch.batch_id) }));
    expect(row.getByRole("cell", { name: batch.item })).toBeVisible();
    expect(row.getByRole("cell", { name: batch.expiry_date })).toBeVisible();
    expect(row.getByRole("cell", { name: batch.disabled ? "Disabled" : "Enabled" })).toBeVisible();
  }
  expect(screen.getByText(/does not show warehouse stock/i)).toBeVisible();
  expect(screen.queryByRole("columnheader", { name: /warehouse|quantity/i })).not.toBeInTheDocument();
  expect(screen.queryByText("Demo data", { exact: true })).not.toBeInTheDocument();
});

it("shows an empty live batch list without substituting demo lots", async () => {
  rows("Batch", []);
  open(ROUTES.pharmacyBatches);
  expect(await screen.findByText("No batch records found.")).toBeVisible();
  expect(screen.getAllByRole("row")).toHaveLength(2);
  expect(screen.queryByText("Demo data", { exact: true })).not.toBeInTheDocument();
});

it("shows the recorded actual balance and unit, not available stock", async () => {
  rows("Bin", [{ ...balance, projected_qty: 10 }]);
  open(ROUTES.pharmacyBalances);
  const row = within(await screen.findByRole("row", { name: /PARACETAMOL-500MG-TAB/ }));
  for (const value of ["Main Pharmacy - CL", "Tablet", "125.5"]) {
    expect(row.getByRole("cell", { name: value })).toBeVisible();
  }
  expect(row.getByRole("cell", { name: "20" })).toBeVisible();
  expect(row.getByRole("cell", { name: "Low stock" })).toBeVisible();
  expect(screen.getByRole("columnheader", { name: "Actual quantity" })).toBeVisible();
  expect(screen.getByRole("columnheader", { name: "Reorder level" })).toBeVisible();
  expect(screen.getByRole("columnheader", { name: "Low-stock status" })).toBeVisible();
  expect(screen.getByText(/not available or usable stock/i)).toBeVisible();
  expect(screen.queryByText("Demo data", { exact: true })).not.toBeInTheDocument();
});

it("marks an unreadable reorder setting unavailable instead of inferring stock status", async () => {
  rows("Bin", [balance]);
  server.use(http.get("/api/resource/Item/:item", () => HttpResponse.json({ data: { reorder_levels: null } })));
  open(ROUTES.pharmacyBalances);
  const row = within(await screen.findByRole("row", { name: /PARACETAMOL-500MG-TAB/ }));
  expect(row.getAllByRole("cell").at(-1)).toHaveTextContent("Unavailable");
});

it("does not treat a zero-level and zero-quantity reorder row as active", async () => {
  rows("Bin", [{ ...balance, projected_qty: 0 }]);
  server.use(http.get("/api/resource/Item/:item", () => HttpResponse.json({
    data: { reorder_levels: [{
      ...reorderLevels[0], warehouse_reorder_level: 0, warehouse_reorder_qty: 0,
    }] },
  })));
  open(ROUTES.pharmacyBalances);
  const row = within(await screen.findByRole("row", { name: /PARACETAMOL-500MG-TAB/ }));
  expect(row.getAllByRole("cell").at(-2)).toHaveTextContent("Not configured");
  expect(row.getAllByRole("cell").at(-1)).toHaveTextContent("No reorder level");
});

it("marks multiple active direct reorder rows unavailable rather than picking one", async () => {
  rows("Bin", [{ ...balance, projected_qty: 0 }]);
  server.use(http.get("/api/resource/Item/:item", () => HttpResponse.json({
    data: { reorder_levels: [
      ...reorderLevels,
      { ...reorderLevels[0], material_request_type: "Transfer" },
    ] },
  })));
  open(ROUTES.pharmacyBalances);
  const row = within(await screen.findByRole("row", { name: /PARACETAMOL-500MG-TAB/ }));
  expect(row.getAllByRole("cell").at(-2)).toHaveTextContent("Unavailable");
  expect(row.getAllByRole("cell").at(-1)).toHaveTextContent("Unavailable");
});

it("keeps ledger quantities signed and separate from post-movement balances and sample operations", async () => {
  rows("Stock Ledger Entry", [movement, { ...movement, name: "SLE-205", actual_qty: 4, qty_after_transaction: 129.5, voucher_no: "MAT-STE-2026-00062" }]);
  open(ROUTES.pharmacyMovements);
  const outgoing = within(await screen.findByRole("row", { name: /MAT-STE-2026-00061/ }));
  expect(outgoing.getByRole("cell", { name: "-2.5" })).toBeVisible();
  expect(outgoing.getByRole("cell", { name: "125.5" })).toBeVisible();
  expect(outgoing.getByText("2026-11-20 09:42:11")).toBeVisible();
  expect(outgoing.getByText("Stock Entry")).toBeVisible();
  expect(within(screen.getByRole("row", { name: /MAT-STE-2026-00062/ })).getByRole("cell", { name: "+4" })).toBeVisible();
  expect(screen.getByText(/item’s stock unit/i)).toBeVisible();
  expect(screen.queryByTestId("stock-write-form")).not.toBeInTheDocument();
  expect(screen.queryByText("Demo data", { exact: true })).not.toBeInTheDocument();
});

it("keeps independently enabled movement write forms when the ledger is denied", async () => {
  server.use(
    http.get(NATIVE_BOOTSTRAP, () => nativeSession("PHA", { "write.stock.transfer": "enabled", "write.stock.adjust": "enabled" })),
    http.get("/api/resource/Stock%20Ledger%20Entry", () => new HttpResponse(null, { status: 403 })),
  );
  open(ROUTES.pharmacyMovements);
  expect(await screen.findByRole("alert")).toHaveTextContent("You don’t have permission to view these inventory records.");
  expect(screen.getAllByTestId("stock-write-form")).toHaveLength(2);
  expect(screen.queryByRole("table")).not.toBeInTheDocument();
  expect(screen.queryByText("Demo data", { exact: true })).not.toBeInTheDocument();
});

it("treats a malformed actual quantity as unavailable and offers a read retry", async () => {
  rows("Bin", [{ ...balance, actual_qty: "0" }]);
  open(ROUTES.pharmacyBalances);
  expect(await screen.findByRole("alert")).toHaveTextContent("Inventory records are unavailable.");
  expect(screen.queryByRole("table")).not.toBeInTheDocument();
  expect(screen.queryByText("Demo data", { exact: true })).not.toBeInTheDocument();
  rows("Bin", [balance]);
  await userEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(await screen.findByRole("cell", { name: "125.5" })).toBeVisible();
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});

it("pages 25 rows, hides the sentinel and reads the previous page again", async () => {
  const offsets: string[] = [];
  const pageOne = Array.from({ length: 26 }, (_, i) => ({ ...batchRecords[0], name: `batch-${i}`, batch_id: `BATCH-${i}` }));
  server.use(http.get("/api/resource/Batch", ({ request }) => {
    const offset = new URL(request.url).searchParams.get("limit_start");
    offsets.push(offset!);
    return HttpResponse.json({ data: offset === "0" ? pageOne : [pageOne[25]] });
  }));
  open(ROUTES.pharmacyBatches);
  expect(await screen.findByRole("cell", { name: "BATCH-24" })).toBeVisible();
  expect(screen.getAllByRole("row")).toHaveLength(26);
  expect(screen.queryByRole("cell", { name: "BATCH-25" })).not.toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Next" }));
  expect(await screen.findByRole("cell", { name: "BATCH-25" })).toBeVisible();
  expect(screen.queryByRole("cell", { name: "BATCH-24" })).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Next" })).toBeDisabled();
  await userEvent.click(screen.getByRole("button", { name: "Previous" }));
  expect(await screen.findByRole("cell", { name: "BATCH-24" })).toBeVisible();
  expect(offsets).toEqual(["0", "25", "0"]);
});

it("clears old rows and ignores a pending page when the session changes", async () => {
  let release!: () => void;
  const slow = new Promise<void>((resolve) => { release = resolve; });
  let pending: AbortSignal | undefined;
  let replacement = false;
  server.use(
    http.get(NATIVE_BOOTSTRAP, () => nativeSession(replacement ? "ADM" : "PHA")),
    http.get("/api/resource/Batch", async ({ request }) => {
      if (new URL(request.url).searchParams.get("limit_start") === "25") {
        pending = request.signal;
        await slow;
        return HttpResponse.json({ data: [batchRecords[1]] });
      }
      return HttpResponse.json({ data: replacement ? [batchRecords[2]] :
        Array.from({ length: 26 }, (_, i) => ({ ...batchRecords[0], name: `batch-${i}`, batch_id: `OLD-${i}` })) });
    }),
  );
  open(ROUTES.pharmacyBatches, true);
  expect(await screen.findByRole("cell", { name: "OLD-0" })).toBeVisible();
  await userEvent.click(screen.getByRole("button", { name: "Next" }));
  await waitFor(() => expect(pending).toBeDefined());
  expect(screen.getByText("Loading…")).toBeVisible();
  expect(screen.queryByText("OLD-0")).not.toBeInTheDocument();
  replacement = true;
  await userEvent.click(screen.getByRole("button", { name: "Change session" }));
  expect(await screen.findByRole("cell", { name: "S8H071" })).toBeVisible();
  expect(pending?.aborted).toBe(true);
  await act(async () => { release(); });
  expect(screen.queryByText("A7P193")).not.toBeInTheDocument();
  expect(screen.getByRole("cell", { name: "S8H071" })).toBeVisible();
});
