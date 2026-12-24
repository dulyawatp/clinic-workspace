import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { ROUTES } from "../../app/routes";
import { LOCALE_KEY } from "../../i18n/locale-storage";
import { server } from "../../test/msw/server";
import { NATIVE_BOOTSTRAP } from "../../test/network-spy";
import { renderWithFixtures } from "../../test/render";
import { clearNativeCsrfToken } from "../../transport/native/session";
import { PharmacyPurchasingPage } from "./PharmacyPurchasingPage";

const ACTIONS = "/api/method/clinic_ui.api.purchase_order_actions.";
const PERMISSION = "/api/method/frappe.client.has_permission";
const VIEW = "/api/method/clinic_ui.api.purchase_write.view";
const draft = {
  purchase_order: "PO-1",
  docstatus: 0,
  modified: "reviewed-1",
  supplier: "SUP-1",
  items: [{ line_id: "LINE-1", item_code: "ITEM-1", qty: 2, rate: 12 }],
};

beforeEach(() => {
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  localStorage.setItem(LOCALE_KEY, "en");
});
afterEach(() => {
  vi.unstubAllEnvs();
  clearNativeCsrfToken();
  localStorage.removeItem(LOCALE_KEY);
});

function open(edit = true, submit = true) {
  server.use(http.get(NATIVE_BOOTSTRAP, () => HttpResponse.json({ message: {
    mode: "live",
    sessionEpoch: "enrolled-pha",
    user: { id: "pha@example.test", displayName: "Pharmacy", roles: ["PHA"] },
    eligibleWorkspaces: ["PHA"],
    capabilities: {
      "write.purchase_order.edit": edit ? "enabled" : "read_only",
      "write.purchase_order.submit": submit ? "enabled" : "read_only",
    },
    csrfToken: "native-csrf",
  } })));
  renderWithFixtures(<PharmacyPurchasingPage />, {
    path: ROUTES.pharmacyPurchasing,
    role: "PHA",
  });
}

async function load(user: ReturnType<typeof userEvent.setup>) {
  const panel = within(await screen.findByTestId("enrolled-purchase-order-actions"));
  await user.type(panel.getByLabelText("Purchase order number"), "  PO-1  ");
  await user.click(panel.getByRole("button", { name: "Load draft" }));
  expect(await panel.findByText("SUP-1")).toBeVisible();
  return panel;
}

it.each([1, 21])("edits the last of %i lines and submits the saved revision", async (count) => {
  const user = userEvent.setup();
  const order = {
    ...draft,
    items: Array.from({ length: count }, (_, index) => ({
      line_id: `LINE-${index + 1}`,
      item_code: `ITEM-${index + 1}`,
      qty: index + 2,
      rate: index + 12,
    })),
  };
  const saved = {
    ...order,
    modified: "reviewed-2",
    items: order.items.map((line) =>
      line.line_id === `LINE-${count}` ? { ...line, qty: 3, rate: 15 } : line,
    ),
  };
  const effects: unknown[] = [];
  let release!: () => void;
  const pending = new Promise<void>((resolve) => { release = resolve; });
  server.use(
    http.get(`${ACTIONS}form`, ({ request }) => {
      effects.push(["load", new URL(request.url).searchParams.get("purchase_order")]);
      return HttpResponse.json({ message: order });
    }),
    http.get(PERMISSION, async ({ request }) => {
      const query = new URL(request.url).searchParams;
      effects.push([query.get("perm_type"), query.get("doctype"), query.get("docname")]);
      if (query.get("perm_type") === "write") await pending;
      return HttpResponse.json({ message: { has_permission: true } });
    }),
    http.post(`${ACTIONS}save`, async ({ request }) => {
      effects.push(["save", await request.json()]);
      return HttpResponse.json({ message: saved });
    }),
    http.post(`${ACTIONS}submit`, async ({ request }) => {
      effects.push(["submit", await request.json()]);
      return HttpResponse.json({ message: { purchase_order: "PO-1", modified: "submitted", docstatus: 1 } });
    }),
  );
  open();
  const panel = await load(user);
  expect(panel.getByText(`LINE-${count}`)).toBeVisible();
  expect(panel.getByText(`ITEM-${count}`)).toBeVisible();
  expect(screen.queryByTestId("purchase-submit-form")).not.toBeInTheDocument();
  const qty = panel.getByRole("spinbutton", { name: `Quantity (LINE-${count})` });
  const rate = panel.getByRole("spinbutton", { name: `Rate (LINE-${count})` });
  expect(qty).toHaveValue(count + 1);
  expect(rate).toHaveValue(count + 11);
  await user.clear(qty);
  await user.type(qty, "3");
  await user.clear(rate);
  await user.type(rate, "15");
  const submit = panel.getByRole("button", { name: "Submit reviewed draft" });
  expect(submit).toBeDisabled();
  try {
    await user.click(panel.getByRole("button", { name: "Save draft changes" }));
    expect(submit).toBeDisabled();
    expect(effects).not.toContainEqual(["save", expect.anything()]);
  } finally {
    release();
  }
  expect(await panel.findByText("Draft changes saved.")).toBeVisible();
  await user.click(submit);
  expect(await panel.findByText("Purchase order PO-1 submitted.")).toBeVisible();
  expect(panel.queryByRole("spinbutton")).not.toBeInTheDocument();
  expect(effects).toEqual([
    ["load", "PO-1"],
    ["write", "Purchase Order", "PO-1"],
    [
      "save",
      {
        purchase_order: "PO-1",
        modified: "reviewed-1",
        items: saved.items.map(({ line_id, qty, rate }) => ({
          line_id,
          qty,
          rate,
        })),
      },
    ],
    ["submit", "Purchase Order", "PO-1"],
    ["submit", { purchase_order: "PO-1", modified: "reviewed-2" }],
  ]);
});

it("keeps submit-only review read-only and does not post when named submit is denied", async () => {
  const user = userEvent.setup();
  const mutation = vi.fn(() => HttpResponse.json({ message: {} }));
  server.use(
    http.get(`${ACTIONS}form`, () => HttpResponse.json({ message: draft })),
    http.get(PERMISSION, () => HttpResponse.json({ message: { has_permission: false } })),
    http.post(`${ACTIONS}submit`, mutation),
  );
  open(false);
  const panel = await load(user);
  expect(panel.queryByRole("button", { name: "Save draft changes" })).not.toBeInTheDocument();
  expect(panel.queryByRole("spinbutton")).not.toBeInTheDocument();
  await user.click(panel.getByRole("button", { name: "Submit reviewed draft" }));
  expect(await panel.findByText("You don’t have permission for this purchase order action.")).toBeVisible();
  expect(mutation).not.toHaveBeenCalled();
});

it.each([
  ["conflict", () => HttpResponse.json({ code: "STALE_VERSION" }, { status: 409 })],
  ["uncertain", () => HttpResponse.json({ message: {} })],
] as const)("holds writes after a %s save result without automatically retrying", async (kind, reply) => {
  const user = userEvent.setup();
  const read = vi.fn(() => HttpResponse.json({ message: draft }));
  const mutation = vi.fn(() => reply());
  server.use(
    http.get(`${ACTIONS}form`, read),
    http.get(PERMISSION, () => HttpResponse.json({ message: { has_permission: true } })),
    http.post(`${ACTIONS}save`, mutation),
  );
  open();
  const panel = await load(user);
  const qty = panel.getByRole("spinbutton", { name: "Quantity (LINE-1)" });
  await user.clear(qty);
  await user.type(qty, "3");
  const save = panel.getByRole("button", { name: "Save draft changes" });
  await user.click(save);

  const alert = await panel.findByRole("alert");
  expect(alert).toHaveTextContent(kind === "conflict" ? "Reload the draft" : "Result unknown");
  expect(save).toBeDisabled();
  expect(panel.getByRole("button", { name: "Submit reviewed draft" })).toBeDisabled();
  expect(mutation).toHaveBeenCalledTimes(1);
  expect(read).toHaveBeenCalledTimes(1);
  if (kind === "conflict") {
    await user.click(panel.getByRole("button", { name: "Reload draft" }));
    expect(await panel.findByRole("spinbutton", { name: "Quantity (LINE-1)" })).toHaveValue(2);
    expect(read).toHaveBeenCalledTimes(2);
  } else {
    expect(panel.getByRole("button", { name: "Load draft" })).toBeDisabled();
  }
});

it("observes the exact PO after an uncertain submit without claiming success or unlocking writes", async () => {
  const user = userEvent.setup();
  const mutation = vi.fn(() => HttpResponse.json({ message: {} }));
  const views: Array<string | null> = [];
  server.use(
    http.get(`${ACTIONS}form`, () => HttpResponse.json({ message: draft })),
    http.get(PERMISSION, () => HttpResponse.json({ message: { has_permission: true } })),
    http.post(`${ACTIONS}submit`, mutation),
    http.get(VIEW, ({ request }) => {
      views.push(new URL(request.url).searchParams.get("purchase_order_id"));
      return HttpResponse.json({ message: {
        purchase_order: { purchase_order_id: "PO-1", status: "To Receive and Bill", docstatus: 1 },
      } });
    }),
  );
  open();
  const panel = await load(user);
  const submit = panel.getByRole("button", { name: "Submit reviewed draft" });
  await user.click(submit);
  expect(await panel.findByRole("alert")).toHaveTextContent("Result unknown");
  expect(views).toEqual([]);

  await user.click(panel.getByRole("button", { name: "Check current status" }));
  expect(await panel.findByText("Current state of PO-1: Submitted. This does not confirm the earlier request.")).toBeVisible();
  expect(panel.getByRole("alert")).toHaveTextContent("Result unknown");
  expect(panel.queryByText("Purchase order PO-1 submitted.")).not.toBeInTheDocument();
  expect(submit).toBeDisabled();
  expect(panel.getByRole("button", { name: "Save draft changes" })).toBeDisabled();
  expect(mutation).toHaveBeenCalledTimes(1);
  expect(views).toEqual(["PO-1"]);
});

it("can leave a stale PO after a refused reload without carrying its draft into another target", async () => {
  const user = userEvent.setup();
  const reads: Array<string | null> = [];
  const mutation = vi.fn(() => HttpResponse.json({ code: "STALE_VERSION" }, { status: 409 }));
  server.use(
    http.get(`${ACTIONS}form`, ({ request }) => {
      const target = new URL(request.url).searchParams.get("purchase_order");
      reads.push(target);
      if (target === "PO-2") return HttpResponse.json({ message: { ...draft, purchase_order: "PO-2", supplier: "SUP-2" } });
      if (reads.length > 1) return HttpResponse.json({ code: "STALE_VERSION" }, { status: 409 });
      return HttpResponse.json({ message: draft });
    }),
    http.get(PERMISSION, () => HttpResponse.json({ message: { has_permission: true } })),
    http.post(`${ACTIONS}submit`, mutation),
  );
  open();
  const panel = await load(user);
  await user.click(panel.getByRole("button", { name: "Submit reviewed draft" }));
  expect(await panel.findByRole("alert")).toHaveTextContent("Reload the draft");
  await user.click(panel.getByRole("button", { name: "Reload draft" }));
  expect(await panel.findByRole("alert")).toHaveTextContent("Reload the draft");
  await user.click(panel.getByRole("button", { name: "Choose another purchase order" }));

  const target = panel.getByLabelText("Purchase order number");
  expect(target).toHaveValue("");
  expect(panel.queryByText("SUP-1")).not.toBeInTheDocument();
  expect(panel.queryByRole("button", { name: "Submit reviewed draft" })).not.toBeInTheDocument();
  await user.type(target, "PO-2");
  await user.click(panel.getByRole("button", { name: "Load draft" }));
  expect(await panel.findByText("SUP-2")).toBeVisible();
  expect(mutation).toHaveBeenCalledTimes(1);
  expect(reads).toEqual(["PO-1", "PO-1", "PO-2"]);
});
