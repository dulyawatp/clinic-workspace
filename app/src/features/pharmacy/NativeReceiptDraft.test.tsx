import { webcrypto } from "node:crypto";
import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { ROUTES } from "../../app/routes";
import { LOCALE_KEY } from "../../i18n/locale-storage";
import { server } from "../../test/msw/server";
import { NATIVE_BOOTSTRAP } from "../../test/network-spy";
import { renderWithFixtures } from "../../test/render";
import { PharmacyReceivePage } from "./PharmacyReceivePage";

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

function options({ batch = 0, allowed = true } = {}) {
  server.use(
    http.get("/api/resource/Item", () => HttpResponse.json({ data: [{
      name: input.item_code, item_code: input.item_code, item_name: "Fictional gauze",
      stock_uom: "Box", has_batch_no: batch, disabled: 0, is_stock_item: 1,
    }] })),
    http.post(`${method}options`, () => reply({
      companies: [{ name: input.company, currency: "THB" }], suppliers: [{ name: input.supplier }],
      items: [{ name: input.item_code, stock_uom: input.stock_uom }], can_create: allowed,
      warehouses: [{ name: input.warehouse, company: input.company }, { name: "Other company stores", company: "Other" }],
    })),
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

it.each(["normal", "lost draft", "lost post"] as const)("uses persisted receipt review and read-only recovery (%s)", async (scenario) => {
  options();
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
    await user.click(screen.getByRole("button", { name: "Find receipt by delivery reference" }));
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

it("explains that the form does not support batch-tracked items", async () => {
  options({ batch: 1 });
  open();
  await selectItem(userEvent.setup());
  expect(await screen.findByText(/batch-tracked items aren’t supported/i)).toBeVisible();
  expect(screen.queryByRole("button", { name: "Save draft for review" })).not.toBeInTheDocument();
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
