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
const receipt = "/api/method/clinic_ui.api.purchase_receipts.";
const reply = (message: unknown) => HttpResponse.json({ message });
const item = { code: "SETUP-1", name: "Receiving supply", group: "Supplies", uom: "Box",
  tracking: "batch", track_expiry: true } as const;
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
    http.post(`${inventory}stock_item_setup_options`, () => reply({ item_groups: ["Supplies"], uoms: ["Box"], can_create: true })),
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
  const trigger = await screen.findByRole("button", { name: "New stock item" });
  await user.click(trigger);
  return { trigger, user, dialog: within(screen.getByRole("dialog", { name: "New stock item" })) };
}

async function fill(user: ReturnType<typeof userEvent.setup>, dialog: ReturnType<typeof within>, tracked: boolean) {
  await user.type(dialog.getByLabelText("Item code"), item.code);
  await user.type(dialog.getByLabelText("Item name"), item.name);
  await user.selectOptions(dialog.getByLabelText("Item group"), item.group);
  await user.selectOptions(dialog.getByLabelText("Stock unit"), item.uom);
  if (tracked) {
    await user.click(dialog.getByLabelText("Batch-tracked"));
    await user.click(dialog.getByLabelText("Track expiry"));
  }
}

it("does not retry uncertain setup, even after a miss and reopening; requires a matching exact snapshot", async () => {
  const ordinary = { ...item, tracking: "ordinary", track_expiry: false };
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
  await user.click(dialog.getByRole("button", { name: "Create stock item" }));
  const notice = await dialog.findByRole("alert");
  expect(notice).toHaveTextContent("Creation wasn’t confirmed");
  expect(notice).toHaveFocus();
  expect(dialog.getByLabelText("Item name")).toHaveValue(item.name);
  await user.click(dialog.getByRole("button", { name: "Check exact item" }));
  await dialog.findByText("Couldn’t verify an exact match yet. Check the item again later. No creation was retried.");
  await user.click(dialog.getByRole("button", { name: "Close" }));
  expect(trigger).toHaveFocus();
  await user.click(trigger);
  const reopened = within(screen.getByRole("dialog", { name: "New stock item" }));
  await fill(user, reopened, false);
  await user.click(reopened.getByRole("button", { name: "Create stock item" }));
  readback = { ...ordinary, name: "Different item" };
  await user.click(await reopened.findByRole("button", { name: "Check exact item" }));
  await reopened.findByText("Couldn’t verify an exact match yet. Check the item again later. No creation was retried.");
  readback = ordinary;
  await user.click(reopened.getByRole("button", { name: "Check exact item" }));
  expect(await reopened.findByText("Stock item SETUP-1 verified.")).toBeVisible();
  expect(create).toHaveBeenCalledExactlyOnceWith(ordinary);
  expect(status.mock.calls).toEqual([[{ code: item.code }], [{ code: item.code }], [{ code: item.code }]]);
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
  await user.click(dialog.getByRole("button", { name: "Create stock item" }));
  await waitFor(() => expect(create).toHaveBeenCalledExactlyOnceWith(item));
  setClinicRequestContext({ workspace: "PHA", sessionEpoch: "different-epoch" });
  release();
  expect(await dialog.findByRole("alert")).toHaveTextContent("Your Pharmacy session changed.");
  expect(dialog.getByLabelText("Item code")).toHaveValue(item.code);
  expect(dialog.getByLabelText("Track expiry")).toBeChecked();
  expect(dialog.getByRole("button", { name: "Create stock item" })).toBeDisabled();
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
  await user.click(dialog.getByRole("button", { name: "Create stock item" }));
  expect(await dialog.findByRole("alert")).toHaveTextContent("You don’t have permission to create this stock item.");
  expect(dialog.getByLabelText("Item name")).toHaveValue(item.name);
  expect(dialog.getByLabelText("Stock unit")).toHaveValue(item.uom);
  expect(dialog.getByRole("button", { name: "Create stock item" })).toBeDisabled();
  expect(dialog.queryByRole("button", { name: "Check exact item" })).not.toBeInTheDocument();
  expect(create).toHaveBeenCalledOnce();
});

it.each([true, false])("reads native batch-create grant only after verified tracked setup (granted: %s)", async (canCreate) => {
  const creates = vi.fn();
  const policy = vi.fn();
  const lotCreates = vi.fn();
  const written = new Map<string, string>();
  server.use(
    http.post(`${inventory}create_stock_item`, async ({ request }) => { creates(await request.json()); return reply(item); }),
    http.post(`${batches}lots`, async ({ request }) => {
      policy(await request.json());
      return reply({ item: { name: item.code, has_batch_no: true, has_expiry_date: true, shelf_life_in_days: 0,
        naming: "manual", can_create: canCreate }, rows: [], next_offset: null });
    }),
    http.post(`${receipt}lot_options`, async ({ request }) => {
      const query = await request.json() as { query: string };
      return reply({ item_code: item.code, stock_uom: item.uom, has_more: false,
        lots: written.has(query.query) ? [{ name: query.query, expiry_date: written.get(query.query) }] : [] });
    }),
    http.post(`${batches}create_lot`, async ({ request }) => {
      const input = await request.json() as { item: string; batch_id: string; expiry_date: string };
      lotCreates(input);
      written.set(input.batch_id, input.expiry_date);
      const version = "e".repeat(64);
      return reply({ batch: { ...input, name: input.batch_id, version, disabled: 0 }, version, can_delete: false });
    }),
  );
  const { dialog, user } = await open();
  await fill(user, dialog, true);
  expect(dialog.queryByRole("button", { name: "Add batch" })).not.toBeInTheDocument();
  expect(policy).not.toHaveBeenCalled();
  await user.click(dialog.getByRole("button", { name: "Create stock item" }));
  expect(await dialog.findByText("Stock item SETUP-1 verified.")).toBeVisible();
  if (canCreate) {
    for (const batchId of ["LOT-1", "LOT-2"]) {
      await user.click(await dialog.findByRole("button", { name: "Add batch" }));
      await user.type(dialog.getByLabelText("Lot ID"), batchId);
      await user.type(dialog.getByLabelText("Expiry date"), "2027-01-03");
      await user.click(dialog.getByRole("button", { name: "Create batch" }));
      expect(await dialog.findByText(`Batch ${batchId} verified. It hasn’t been added to a receipt.`)).toBeVisible();
    }
    expect(lotCreates.mock.calls).toEqual(["LOT-1", "LOT-2"].map((batch_id) =>
      [{ item: item.code, batch_id, expiry_date: "2027-01-03" }]));
  } else {
    await dialog.findByText("Batch setup isn’t available for this item.");
    expect(dialog.queryByRole("button", { name: "Add batch" })).not.toBeInTheDocument();
    expect(lotCreates).not.toHaveBeenCalled();
  }
  expect(dialog.queryByRole("button", { name: /delete|edit/i })).not.toBeInTheDocument();
  expect(creates).toHaveBeenCalledExactlyOnceWith(item);
  expect(policy).toHaveBeenCalledExactlyOnceWith({ item: item.code });
});
