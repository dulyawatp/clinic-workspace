import { webcrypto } from "node:crypto";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { ROUTES } from "../../app/routes";
import { LOCALE_KEY } from "../../i18n/locale-storage";
import { installDialogMethods } from "../../test/dialog";
import { server } from "../../test/msw/server";
import { NATIVE_BOOTSTRAP } from "../../test/network-spy";
import { renderWithDataRouter } from "../../test/render";
import { setClinicRequestContext } from "../../transport/native/frappe";
import { NativeInventoryPage } from "./NativeInventoryPage";

const inventory = "/api/method/clinic_ui.api.inventory.";
const batches = "/api/method/clinic_ui.api.receipt_batch_master.";
const reply = (message: unknown) => HttpResponse.json({ message });
const item_defaults = { is_stock_item: true, is_sales_item: true, is_purchase_item: true, has_batch_no: false,
  has_expiry_date: false, shelf_life_in_days: 0 };
const ordinary = { code: "SETUP-1", name: "Receiving supply", group: "Supplies", uom: "Box", ...item_defaults };
const item = { ...ordinary, has_batch_no: true, has_expiry_date: true, is_sales_item: false };
const actor = { id: "stock-setup-pharmacy", displayName: "Pharmacy", roles: ["PHA"] };
const route = ROUTES.pharmacyItems;
let restore: () => void;

beforeEach(() => {
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  vi.stubGlobal("crypto", webcrypto);
  vi.stubGlobal("navigator", new Proxy(navigator, {
    get: (target, key) => key === "locks" ? {
      request: async (name: string, _: LockOptions, work: (lock: Lock) => Promise<unknown>) =>
        work({ name, mode: "exclusive" }),
    } : Reflect.get(target, key, target),
  }));
  localStorage.setItem(LOCALE_KEY, "en");
  restore = installDialogMethods();
  server.use(
    http.get(NATIVE_BOOTSTRAP, () => reply({ mode: "live", csrfToken: "csrf", sessionEpoch: "setup-epoch",
      user: actor, eligibleWorkspaces: ["PHA"], capabilities: {} })),
    http.get("/api/resource/Item", () => HttpResponse.json({ data: [] })),
    http.post(`${inventory}stock_item_setup_options`, () => reply({ item_groups: ["Supplies"], uoms: ["Box"], can_create: true,
      item_defaults, batch_tracking_available: true })),
    http.post(`${inventory}stock_item_price_options`, () => reply({ price_lists: [], default_price_list: null })),
  );
});

afterEach(() => {
  restore();
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
  localStorage.clear();
});

async function open() {
  renderWithDataRouter([{ path: route, element: <NativeInventoryPage kind="items" /> }],
    { initialEntries: [route], role: "PHA", sessionMode: "live" });
  const user = userEvent.setup();
  const trigger = await screen.findByRole("button", { name: "Set up product" });
  await user.click(trigger);
  return { trigger, user, dialog: within(screen.getByRole("dialog", { name: "Set up product" })) };
}

async function fill(user: ReturnType<typeof userEvent.setup>, dialog: ReturnType<typeof within>, tracked: boolean) {
  await user.type(dialog.getByLabelText("Item code"), item.code);
  await user.type(dialog.getByLabelText("Item name"), item.name);
  await user.selectOptions(dialog.getByLabelText("Item group"), item.group);
  await user.selectOptions(dialog.getByLabelText("Stock unit"), item.uom);
  if (tracked) {
    await user.click(dialog.getByLabelText("Has Batch No"));
    await user.click(dialog.getByLabelText("Has Expiry Date"));
    await user.click(dialog.getByLabelText("Allow Sales"));
  }
}

it("does not retry uncertain setup, even after a miss and reopening; requires a matching exact snapshot", async () => {
  const input = ordinary;
  const create = vi.fn();
  const status = vi.fn();
  let readback: unknown = null;
  server.use(
    http.post(`${inventory}create_stock_item`, async ({ request }) => {
      create(await request.json());
      return HttpResponse.error();
    }),
    http.post(`${inventory}stock_item_setup_status`, async ({ request }) => {
      status(await request.json());
      return reply(readback);
    }),
  );
  const { trigger, dialog, user } = await open();
  await fill(user, dialog, false);
  await user.click(dialog.getByRole("button", { name: "Save Item" }));
  const notice = await dialog.findByRole("alert");
  expect(notice).toHaveTextContent("Creation wasn’t confirmed");
  expect(notice).toHaveFocus();
  expect(dialog.getByLabelText("Item name")).toHaveValue(item.name);
  await user.click(dialog.getByRole("button", { name: "Check exact item" }));
  await dialog.findByText("Couldn’t verify an exact match yet. Check the item again later. No creation was retried.");
  await user.click(dialog.getByRole("button", { name: "Close" }));
  expect(trigger).toHaveFocus();
  await user.click(trigger);
  const reopened = within(screen.getByRole("dialog", { name: "Set up product" }));
  await fill(user, reopened, false);
  await user.type(reopened.getByLabelText("Item name"), " changed");
  await user.click(reopened.getByRole("button", { name: "Save Item" }));
  expect(await reopened.findByRole("alert")).toHaveTextContent("Match the original setup details");
  expect(reopened.queryByRole("button", { name: "Check exact item" })).not.toBeInTheDocument();
  await user.clear(reopened.getByLabelText("Item name"));
  await user.type(reopened.getByLabelText("Item name"), item.name);
  await user.click(reopened.getByRole("button", { name: "Save Item" }));
  readback = { ...ordinary, name: "Different item" };
  await user.click(await reopened.findByRole("button", { name: "Check exact item" }));
  await reopened.findByText("Couldn’t verify an exact match yet. Check the item again later. No creation was retried.");
  readback = ordinary;
  await user.click(reopened.getByRole("button", { name: "Check exact item" }));
  expect(await reopened.findByText("Stock item SETUP-1 verified.")).toBeVisible();
  expect(create).toHaveBeenCalledExactlyOnceWith(input);
  expect(status.mock.calls).toEqual([[{ item: input }], [{ item: input }], [{ item: input }]]);
});

it("locks stale setup without losing entries or accepting a late success", async () => {
  const create = vi.fn();
  let release!: () => void;
  const delayed = new Promise<void>((resolve) => { release = resolve; });
  server.use(http.post(`${inventory}create_stock_item`, async ({ request }) => {
    create(await request.json());
    await delayed;
    return reply(item);
  }));
  const { dialog, user } = await open();
  await fill(user, dialog, true);
  await user.click(dialog.getByRole("button", { name: "Save Item" }));
  await waitFor(() => expect(create).toHaveBeenCalledExactlyOnceWith(item));
  setClinicRequestContext({ workspace: "PHA", sessionEpoch: "different-epoch" });
  release();
  expect(await dialog.findByRole("alert")).toHaveTextContent("Your Pharmacy session changed.");
  expect(dialog.getByLabelText("Item code")).toHaveValue(item.code);
  expect(dialog.getByLabelText("Has Expiry Date")).toBeChecked();
  expect(dialog.getByRole("button", { name: "Save Item" })).toBeDisabled();
  expect(dialog.queryByRole("button", { name: "Add batch" })).not.toBeInTheDocument();
  expect(dialog.queryByText("Stock item SETUP-1 verified.")).not.toBeInTheDocument();
});

it("leaves entered setup fields intact on native create denial", async () => {
  const create = vi.fn();
  server.use(http.post(`${inventory}create_stock_item`, async ({ request }) => {
    create(await request.json());
    return HttpResponse.json({ code: "FORBIDDEN" }, { status: 403 });
  }));
  const { dialog, user } = await open();
  await fill(user, dialog, false);
  await user.click(dialog.getByRole("button", { name: "Save Item" }));
  expect(await dialog.findByRole("alert")).toHaveTextContent("You don’t have permission to create this stock item.");
  expect(dialog.getByLabelText("Item name")).toHaveValue(item.name);
  expect(dialog.getByLabelText("Stock unit")).toHaveValue(item.uom);
  expect(dialog.getByRole("button", { name: "Save Item" })).toBeDisabled();
  expect(dialog.queryByRole("button", { name: "Check exact item" })).not.toBeInTheDocument();
  expect(create).toHaveBeenCalledOnce();
});

it("controls visibility through native stock settings, while allowing independent purchase and sales flags", async () => {
  const create = vi.fn();
  const input = { ...ordinary, is_stock_item: false, is_purchase_item: false, is_sales_item: false };
  server.use(
    http.post(`${inventory}stock_item_setup_options`, () => reply({ item_groups: ["Supplies"], uoms: ["Box"], can_create: true,
      item_defaults, batch_tracking_available: false })),
    http.post(`${inventory}create_stock_item`, async ({ request }) => {
      create(await request.json());
      return reply(input);
    }),
  );
  const { dialog, user } = await open();
  expect(dialog.queryByLabelText("Has Batch No")).not.toBeInTheDocument();
  expect(dialog.queryByLabelText("Product use")).not.toBeInTheDocument();
  expect(dialog.queryByLabelText(/medication/i)).not.toBeInTheDocument();
  await fill(user, dialog, false);
  await user.click(dialog.getByLabelText("Maintain Stock"));
  await user.click(dialog.getByLabelText("Allow Purchase"));
  await user.click(dialog.getByLabelText("Allow Sales"));
  await user.click(dialog.getByRole("button", { name: "Save Item" }));
  expect(await dialog.findByText("Stock item SETUP-1 verified.")).toBeVisible();
  expect(create).toHaveBeenCalledExactlyOnceWith(input);
});

it.each([30, -30])("shows shelf life only for batches with expiry and carries %i days exactly", async (days) => {
  const create = vi.fn();
  const input = { ...item, shelf_life_in_days: days };
  server.use(
    http.post(`${inventory}create_stock_item`, async ({ request }) => {
      create(await request.json());
      return reply(input);
    }),
    http.post(`${batches}lots`, () => new HttpResponse(null, { status: 403 })),
  );
  const { dialog, user } = await open();
  expect(dialog.queryByLabelText("Has Expiry Date")).not.toBeInTheDocument();
  expect(dialog.queryByLabelText("Shelf Life In Days")).not.toBeInTheDocument();
  await fill(user, dialog, true);
  const life = dialog.getByLabelText("Shelf Life In Days");
  expect(life).not.toBeRequired();
  await user.type(life, String(days));
  await user.click(dialog.getByRole("button", { name: "Save Item" }));
  expect(await dialog.findByText("Stock item SETUP-1 verified.")).toBeVisible();
  expect(create).toHaveBeenCalledExactlyOnceWith(input);
});

it("clears only the batch flag when Maintain Stock is turned off, retaining hidden expiry and shelf life", async () => {
  const create = vi.fn();
  const defaults = { ...item_defaults, has_batch_no: true, has_expiry_date: true, shelf_life_in_days: 30 };
  const input = { ...ordinary, ...defaults, is_stock_item: false, has_batch_no: false, shelf_life_in_days: 12 };
  server.use(
    http.post(`${inventory}stock_item_setup_options`, () => reply({ item_groups: ["Supplies"], uoms: ["Box"], can_create: true,
      item_defaults: defaults, batch_tracking_available: true })),
    http.post(`${inventory}create_stock_item`, async ({ request }) => {
      create(await request.json());
      return reply(input);
    }),
  );
  const { dialog, user } = await open();
  await fill(user, dialog, false);
  expect(dialog.getByLabelText("Has Batch No")).toBeChecked();
  expect(dialog.getByLabelText("Has Expiry Date")).toBeChecked();
  const shelfLife = dialog.getByLabelText("Shelf Life In Days");
  expect(shelfLife).toHaveValue(30);
  await user.clear(shelfLife);
  await user.type(shelfLife, "12");
  await user.click(dialog.getByLabelText("Maintain Stock"));
  expect(dialog.queryByLabelText("Has Batch No")).not.toBeInTheDocument();
  expect(dialog.queryByLabelText("Has Expiry Date")).not.toBeInTheDocument();
  expect(dialog.queryByLabelText("Shelf Life In Days")).not.toBeInTheDocument();
  await user.click(dialog.getByRole("button", { name: "Save Item" }));
  await waitFor(() => expect(create).toHaveBeenCalledExactlyOnceWith(input));
});

it("verifies tracked Item setup without offering or checking Batch creation", async () => {
  const creates = vi.fn();
  const policy = vi.fn();
  const lotCreates = vi.fn();
  server.use(
    http.post(`${inventory}create_stock_item`, async ({ request }) => { creates(await request.json()); return reply(item); }),
    http.post(`${batches}lots`, async ({ request }) => {
      policy(await request.json());
      return reply({ item: { name: item.code, has_batch_no: true, has_expiry_date: true, shelf_life_in_days: 0,
        naming: "manual", can_create: true }, rows: [], next_offset: null });
    }),
    http.post(`${batches}create_lot`, () => {
      lotCreates();
      return HttpResponse.error();
    }),
  );
  const { dialog, user } = await open();
  await fill(user, dialog, true);
  expect(dialog.queryByRole("button", { name: "Add batch" })).not.toBeInTheDocument();
  expect(policy).not.toHaveBeenCalled();
  await user.click(dialog.getByRole("button", { name: "Save Item" }));
  expect(await dialog.findByText("Stock item SETUP-1 verified.")).toBeVisible();
  expect(dialog.queryByRole("button", { name: "Add batch" })).not.toBeInTheDocument();
  expect(dialog.queryByRole("button", { name: /delete|edit/i })).not.toBeInTheDocument();
  expect(creates).toHaveBeenCalledExactlyOnceWith(item);
  expect(policy).not.toHaveBeenCalled();
  expect(lotCreates).not.toHaveBeenCalled();
});
