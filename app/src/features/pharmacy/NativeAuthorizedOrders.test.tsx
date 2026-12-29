import { webcrypto } from "node:crypto";
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { ROUTES } from "../../app/routes";
import { useSession } from "../../app/SessionProvider";
import { LOCALE_KEY } from "../../i18n/locale-storage";
import { server } from "../../test/msw/server";
import { NATIVE_BOOTSTRAP, nativeSession } from "../../test/network-spy";
import { renderWithDataRouter } from "../../test/render";
import { clearNativeCsrfToken } from "../../transport/native/session";
import { PharmacyPage } from "./PharmacyPage";

const listEndpoint = "/api/method/clinic_ui.api.dispensing.authorized_orders";
const detailEndpoint = "/api/method/clinic_ui.api.dispensing.review_order";
const preparationEndpoint = "/api/method/clinic_ui.api.dispensing.review_preparation";
const pickEndpoint = "/api/method/clinic_ui.api.dispensing.review_pick";
const confirmEndpoint = "/api/method/clinic_ui.api.dispensing.confirm_pick";
const recoveryEndpoint = "/api/method/clinic_ui.api.dispensing.review_pick_recovery";
const confirmRecoveryEndpoint = "/api/method/clinic_ui.api.dispensing.confirm_pick_recovery";
const row = { request: "MR-A", version: "2026-12-20 06:00:00", company: "Clinic A", medication: "Demo medication", item_code: "ITEM-A" };
const detail = {
  ...row, patient: "DEMO-PATIENT", patient_name: "Demo Person", quantity: 12, dosage: "DEMO-DOSE",
  dosage_form: "DEMO-FORM", period: "DEMO-PERIOD", comment: null, stock_uom: "DEMO-STOCK-UOM",
};
const preparation = {
  request: row.request, version: row.version, company: row.company, item_code: row.item_code,
  quantity: detail.quantity, stock_uom: detail.stock_uom, state: "unpicked",
  balances: [{ warehouse: "Demo Warehouse", actual_qty: 3.5 }],
};
const page = (items: unknown[], has_more = false, manual_review = false) =>
  HttpResponse.json({ message: { items, has_more, manual_review } });
const loadName = "Load authorized orders";
const reviewName = "Review order MR-A";
const checkName = "Check preparation";
const lotPreview = [{
  batch_no: "LOT-ALPHA", expiry_date: "2027-01-13", available_qty: 20, outstanding_qty: 11, pickable_qty: 9,
}, {
  batch_no: "LOT-BETA", expiry_date: null, available_qty: 15, outstanding_qty: 0, pickable_qty: 15,
}];
const recoveryReview = "Review Pick List recovery";
const recoveryCheck = "I checked this exact Pick List and want to continue.";

function recoveryFixture(state: "draft" | "submitted", options: {
  batch?: string;
  mismatch?: boolean;
  mismatchBatch?: boolean;
  denied?: boolean;
  uncertain?: boolean;
  repick?: boolean;
} = {}) {
  const { balances: _, state: __, ...identity } = preparation;
  const action = state === "draft" ? "delete" : "cancel";
  const proposal = {
    ...identity, warehouse: "Recovery Warehouse", pick: "EXACT-PICK", pick_version: "pick-revision",
    batch_no: options.mismatchBatch ? "DIFFERENT-LOT" : options.batch ?? null,
    action: options.mismatch ? (action === "delete" ? "cancel" : "delete") : action,
    review_token: "b".repeat(64),
  };
  let current: string = state;
  const writes = vi.fn();
  server.use(
    http.post(listEndpoint, () => page([row, { ...row, request: "MR-B" }])),
    http.post(detailEndpoint, () => HttpResponse.json({ message: detail })),
    http.post(preparationEndpoint, () => HttpResponse.json({ message: {
      ...preparation, state: current,
      balances: current === "unpicked" ? [{ warehouse: "Recovery Warehouse", actual_qty: 12 }] : [],
      ...(current !== "unpicked" && options.batch ? { batch_no: options.batch, expiry_date: "2026-12-01" } : {}),
    } })),
    // The ordinary inspection may fail when the lot has expired or stock is no longer available.
    http.post(pickEndpoint, async ({ request }) => {
      expect(await request.json()).toEqual({
        request: row.request, version: row.version, warehouse: null, ...(options.batch ? { batch_no: options.batch } : {}),
      });
      return new HttpResponse(null, { status: 503 });
    }),
    http.post(recoveryEndpoint, async ({ request }) => {
      expect(await request.json()).toEqual({ request: row.request, version: row.version });
      return options.denied ? new HttpResponse(null, { status: 403 }) : HttpResponse.json({ message: proposal });
    }),
    http.post(confirmRecoveryEndpoint, async ({ request }) => {
      writes(await request.json());
      if (options.uncertain) return HttpResponse.error();
      if (options.repick) current = "unpicked";
      return HttpResponse.json({ message: { request: row.request, version: row.version, action, status: "acknowledged" } });
    }),
  );
  return { writes, action };
}

function RefreshSession() {
  const { refresh } = useSession();
  return <button type="button" onClick={() => void refresh()}>Change session</button>;
}

function open() {
  renderWithDataRouter([{ path: ROUTES.pharmacy, element: <><RefreshSession /><PharmacyPage /></> }],
    { initialEntries: [ROUTES.pharmacy], role: "PHA" });
}

beforeEach(() => {
  vi.stubGlobal("crypto", webcrypto);
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  localStorage.setItem(LOCALE_KEY, "en");
  server.use(http.get(NATIVE_BOOTSTRAP, () => nativeSession("PHA")));
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
  vi.restoreAllMocks();
  clearNativeCsrfToken();
  localStorage.removeItem(LOCALE_KEY);
});

const groupUnits = /I checked that the prescribed unit matches the stock unit one-to-one/;
const groupPicked = /I physically picked the full quantity shown/;
const groupAcknowledged = "Confirmation received. Recheck preparation to verify what was saved.";
const groupExpired = "Could not verify your session. Sign in again to view authorized orders.";
const visitGroupA = "0123456789abcdef".repeat(4);
const visitGroupB = "fedcba9876543210".repeat(4);

it.each([
  ["draft", "Delete Pick List draft", "LOT-A"],
  ["submitted", "Cancel submitted Pick List", undefined],
] as const)("recovers an exact %s Pick List without depending on stock inspection", async (state, buttonName, batch) => {
  const { writes, action } = recoveryFixture(state, { batch, repick: true });
  const { user, check } = await openOrderReview();
  expect(screen.queryByRole("button", { name: recoveryReview })).not.toBeInTheDocument();
  await user.click(check);
  if (batch) expect(await screen.findByText("2026-12-01")).toBeVisible();
  await user.click(await screen.findByRole("button", { name: "Inspect Pick List" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Could not verify Pick List details");
  await user.click(screen.getByRole("checkbox", { name: "Select order MR-A" }));
  await user.click(screen.getByRole("checkbox", { name: "Select order MR-B" }));
  await user.click(screen.getByRole("button", { name: recoveryReview }));
  const panel = within(await screen.findByRole("region", { name: buttonName }));
  for (const fact of ["EXACT-PICK", "ITEM-A", "Recovery Warehouse", "12 DEMO-STOCK-UOM", ...(batch ? [batch] : [])]) {
    expect(panel.getByText(fact)).toBeVisible();
  }
  expect(panel.queryByText("Lot", { exact: true }) !== null).toBe(Boolean(batch));
  expect(panel.queryByText("pick-revision")).not.toBeInTheDocument();
  const confirm = panel.getByRole("button", { name: buttonName });
  expect(confirm).toBeDisabled();
  expect(writes).not.toHaveBeenCalled();
  await user.click(panel.getByRole("checkbox", { name: recoveryCheck }));
  await user.click(confirm);
  expect(await screen.findByText("Recovery confirmed. Check preparation again before picking.")).toBeVisible();
  expect(writes).toHaveBeenCalledExactlyOnceWith({
    request: row.request, version: row.version, pick: "EXACT-PICK", pick_version: "pick-revision", action,
    review_token: "b".repeat(64),
  });
  expect(screen.queryByText("EXACT-PICK")).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Inspect Pick List" })).not.toBeInTheDocument();
  expect(screen.getByRole("checkbox", { name: "Select order MR-A" })).not.toBeChecked();
  expect(screen.getByRole("checkbox", { name: "Select order MR-B" })).not.toBeChecked();
  await user.click(screen.getByRole("button", { name: "Recheck preparation" }));
  expect(await screen.findByRole("combobox", { name: "Picking warehouse" })).toBeEnabled();
  expect(screen.queryByRole("button", { name: recoveryReview })).not.toBeInTheDocument();
});

it("reopens a tracked draft using the persisted lot with no warehouse or lot selector", async () => {
  const reads = vi.fn();
  const allocation = { batch_no: "PERSISTED-LOT", expiry_date: "2027-01-13" };
  pickingOrders(() => "draft");
  server.use(
    http.post(preparationEndpoint, () => HttpResponse.json({ message: {
      ...preparation, state: "draft", balances: [], ...allocation,
    } })),
    http.post(pickEndpoint, async ({ request }) => {
      reads(await request.json());
      return HttpResponse.json({ message: { ...draft, ...allocation } });
    }),
  );
  const { user, check } = await openOrderReview();
  await user.click(check);
  expect(await screen.findByText("PERSISTED-LOT")).toBeVisible();
  await user.click(screen.getByRole("button", { name: "Inspect Pick List" }));
  const review = within(await screen.findByRole("region", { name: "Pick List review" }));
  expect(review.getByText("PERSISTED-LOT")).toBeVisible();
  expect(review.getByText("2027-01-13")).toBeVisible();
  expect(review.getByRole("button", { name: "Submit Pick List" })).toBeDisabled();
  expect(screen.queryByRole("combobox")).not.toBeInTheDocument();
  expect(reads).toHaveBeenCalledExactlyOnceWith({
    request: row.request, version: row.version, warehouse: null, batch_no: "PERSISTED-LOT",
  });
});

it.each([{ mismatch: true }, { denied: true }, { batch: "PERSISTED-LOT", mismatchBatch: true }])(
  "does not show an unauthorized or mismatched recovery proposal: %j", async (options) => {
    const { writes } = recoveryFixture("draft", options);
    const { user, check } = await openOrderReview();
    await user.click(check);
    await user.click(await screen.findByRole("button", { name: recoveryReview }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Could not verify Pick List recovery.");
    expect(screen.queryByText("EXACT-PICK")).not.toBeInTheDocument();
    expect(screen.queryByText("DIFFERENT-LOT")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Delete Pick List draft" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Cancel submitted Pick List" })).not.toBeInTheDocument();
    expect(writes).not.toHaveBeenCalled();
  },
);

it("does not resend uncertain recovery after closing and freshly reviewing the same Pick List", async () => {
  const { writes } = recoveryFixture("draft", { uncertain: true });
  const { user, check } = await openOrderReview();
  await user.click(check);
  await user.click(await screen.findByRole("button", { name: recoveryReview }));
  await user.click(await screen.findByRole("checkbox", { name: recoveryCheck }));
  await user.click(screen.getByRole("button", { name: "Delete Pick List draft" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Could not verify whether recovery was saved.");
  expect(screen.queryByRole("button", { name: recoveryReview })).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Close review" }));
  await user.click(screen.getByRole("button", { name: reviewName }));
  await user.click(await screen.findByRole("button", { name: checkName }));
  await user.click(await screen.findByRole("button", { name: recoveryReview }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Do not confirm recovery for this Pick List again.");
  expect(screen.queryByText("EXACT-PICK")).not.toBeInTheDocument();
  expect(writes).toHaveBeenCalledTimes(1);
});

function groupedOrders(options: {
  drafts?: boolean;
  loseWrite?: boolean;
  expiredAt?: "order" | "preparation" | "pick";
  visitGroups?: Record<string, string>;
} = {}) {
  const rows = ["MR-A", "MR-B", "MR-C", "MR-D", "MR-E"].map((request) => ({ ...row, request }));
  const reviewRequests: string[] = [];
  const writes: unknown[] = [];
  server.use(
    http.post(listEndpoint, () => page(rows)),
    http.post(detailEndpoint, async ({ request }) => {
      const body = await request.json() as { request: string; version: string };
      reviewRequests.push(body.request);
      expect(body).toEqual({ request: body.request, version: row.version });
      if (body.request === "MR-B" && options.expiredAt === "order") return new HttpResponse(null, { status: 401 });
      return HttpResponse.json({ message: {
        ...detail, request: body.request,
        visit_group: options.visitGroups ? options.visitGroups[body.request] : visitGroupA,
        ...(body.request === "MR-D" ? { patient: "OTHER-PATIENT", patient_name: "Other Person" } : {}),
      } });
    }),
    http.post(preparationEndpoint, async ({ request }) => {
      const { request: name } = await request.json() as { request: string };
      if (name === "MR-B" && options.expiredAt === "preparation") return new HttpResponse(null, { status: 401 });
      const isDraft = options.drafts && name !== "MR-C";
      return HttpResponse.json({ message: {
        ...preparation, request: name, state: isDraft ? "draft" : "unpicked",
        balances: isDraft ? [] : [{ warehouse: "Front shelf", actual_qty: name === "MR-E" ? 2 : 20 }],
      } });
    }),
    http.post(pickEndpoint, async ({ request }) => {
      const { request: name, warehouse } = await request.json() as { request: string; warehouse: string | null };
      if (name === "MR-B" && options.expiredAt === "pick") return new HttpResponse(null, { status: 401 });
      const { balances: _, ...identity } = preparation;
      const isDraft = options.drafts && name !== "MR-C";
      expect(warehouse).toBe(isDraft ? null : "Front shelf");
      return HttpResponse.json({ message: {
        ...identity, request: name, warehouse: "Front shelf", state: isDraft ? "draft" : "unpicked",
        pick: isDraft ? `PICK-${name}` : null, pick_version: isDraft ? "draft-version" : null,
        review_token: "a".repeat(64),
      } });
    }),
    http.post(confirmEndpoint, async ({ request }) => {
      const body = await request.json() as
        { selections: { request: string; action: string }[] } | { request: string; version: string; action: string };
      writes.push(body);
      if (options.loseWrite) return HttpResponse.error();
      if (!("selections" in body)) return HttpResponse.json({
        message: { status: "acknowledged", request: body.request, version: body.version, action: body.action },
      });
      const [first] = body.selections;
      if (!first) return HttpResponse.error();
      return HttpResponse.json({ message: {
        status: "acknowledged", requests: body.selections.map((selection) => selection.request),
        action: first.action,
      } });
    }),
  );
  return { rows, reviewRequests, writes };
}

async function startGrouped(names: string[]) {
  const user = userEvent.setup();
  const queue = within(await screen.findByRole("region", { name: "Authorized orders" }));
  if (queue.queryByRole("button", { name: loadName })) await user.click(queue.getByRole("button", { name: loadName }));
  for (const name of names) await user.click(await queue.findByRole("checkbox", { name: `Select order ${name}` }));
  await user.click(queue.getByRole("button", { name: "Review selected orders" }));
  return { user, queue };
}

async function openGrouped(names: string[]) {
  const { user, queue } = await startGrouped(names);
  const panel = within(await queue.findByRole("region", { name: "Group preparation" }));
  return { user, panel };
}

it("requires an explicit warehouse then lot even when only one lot can cover the order, and rejects substitution", async () => {
  const picks = vi.fn();
  server.use(
    http.post(listEndpoint, () => page([row])),
    http.post(detailEndpoint, () => HttpResponse.json({ message: detail })),
    http.post(preparationEndpoint, () => HttpResponse.json({ message: {
      ...preparation,
      balances: [
        { warehouse: "Tracked warehouse", actual_qty: 90, lots: lotPreview },
        { warehouse: "Second warehouse", actual_qty: 91, lots: null },
      ],
    } })),
    http.post(pickEndpoint, async ({ request }) => {
      picks(await request.json());
      const { balances: _, ...identity } = preparation;
      return HttpResponse.json({ message: {
        ...identity, warehouse: "Tracked warehouse", pick: null, pick_version: null, review_token: "a".repeat(64),
        batch_no: "LOT-ALPHA", expiry_date: "2027-01-13",
      } });
    }),
  );
  const { user, check } = await openOrderReview();
  await user.click(check);
  const preview = within(await screen.findByRole("region", { name: "Lot availability preview" }));
  for (const text of [
    "Tracked warehouse", "Second warehouse", "LOT-ALPHA", "LOT-BETA", "2027-01-13", "No expiry date",
    "20 DEMO-STOCK-UOM", "11 DEMO-STOCK-UOM", "9 DEMO-STOCK-UOM", "3 DEMO-STOCK-UOM",
  ]) expect(preview.getByText(text)).toBeVisible();
  for (const label of ["Available after reservations", "In open picks", "Pickable", "Shortage"]) {
    expect(preview.getAllByText(label)).toHaveLength(lotPreview.length);
  }
  expect(preview.getAllByText("Physical warehouse stock")).toHaveLength(2);
  expect(preview.getAllByText("90 DEMO-STOCK-UOM")).toHaveLength(1);
  expect(preview.getAllByText("91 DEMO-STOCK-UOM")).toHaveLength(1);
  const warehouse = screen.getByRole("combobox", { name: "Picking warehouse" });
  expect(warehouse).toHaveValue("");
  expect(within(warehouse).getByRole("option", { name: "Second warehouse" })).toBeDisabled();
  expect(screen.queryByRole("combobox", { name: "Lot" })).not.toBeInTheDocument();
  await user.selectOptions(warehouse, "Tracked warehouse");
  const lot = screen.getByRole("combobox", { name: "Lot" });
  const review = screen.getByRole("button", { name: "Review draft proposal" });
  expect(lot).toHaveValue("");
  expect(within(lot).getByRole("option", { name: "LOT-ALPHA" })).toBeDisabled();
  expect(review).toBeDisabled();
  expect(picks).not.toHaveBeenCalled();
  await user.selectOptions(lot, "LOT-BETA");
  await user.click(review);
  expect(await screen.findByRole("alert")).toHaveTextContent(/may have changed/i);
  expect(picks).toHaveBeenCalledExactlyOnceWith({
    request: row.request, version: row.version, warehouse: "Tracked warehouse", batch_no: "LOT-BETA",
  });
  expect(screen.queryByRole("button", { name: "Save Pick List draft" })).not.toBeInTheDocument();
});

it("clears prior review and confirmation on lot and warehouse changes, then saves only the freshly reviewed lot", async () => {
  const lots = ["LOT-BETA", "LOT-GAMMA"].map((batch_no) => ({
    batch_no, expiry_date: "2027-02-13", available_qty: 30, outstanding_qty: 0, pickable_qty: 30,
  }));
  const writes = vi.fn();
  server.use(
    http.post(listEndpoint, () => page([row])),
    http.post(detailEndpoint, () => HttpResponse.json({ message: detail })),
    http.post(preparationEndpoint, () => HttpResponse.json({ message: {
      ...preparation,
      balances: ["First warehouse", "Second warehouse"].map((warehouse) => ({ warehouse, actual_qty: 60, lots })),
    } })),
    http.post(pickEndpoint, async ({ request }) => {
      const { batch_no, warehouse } = await request.json() as { batch_no: string; warehouse: string };
      const { balances: _, ...identity } = preparation;
      return HttpResponse.json({ message: {
        ...identity, warehouse, batch_no, expiry_date: lots.find((lot) => lot.batch_no === batch_no)?.expiry_date,
        pick: null, pick_version: null, review_token: "d".repeat(64),
      } });
    }),
    http.post(confirmEndpoint, async ({ request }) => {
      writes(await request.json());
      return HttpResponse.json({ message: { request: row.request, version: row.version, action: "create", status: "acknowledged" } });
    }),
  );
  const { user, check } = await openOrderReview();
  await user.click(check);
  const warehouse = await screen.findByRole("combobox", { name: "Picking warehouse" });
  await user.selectOptions(warehouse, "First warehouse");
  await user.selectOptions(screen.getByRole("combobox", { name: "Lot" }), "LOT-BETA");
  await user.click(screen.getByRole("button", { name: "Review draft proposal" }));
  await user.click(await screen.findByRole("checkbox", { name: unitCheck }));
  expect(screen.getByRole("button", { name: "Save Pick List draft" })).toBeEnabled();
  await user.selectOptions(screen.getByRole("combobox", { name: "Lot" }), "LOT-GAMMA");
  expect(screen.queryByRole("region", { name: "Pick List review" })).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Review draft proposal" }));
  expect(await screen.findByRole("checkbox", { name: unitCheck })).not.toBeChecked();
  await user.selectOptions(warehouse, "Second warehouse");
  expect(screen.getByRole("combobox", { name: "Lot" })).toHaveValue("");
  expect(screen.getByRole("button", { name: "Review draft proposal" })).toBeDisabled();
  expect(writes).not.toHaveBeenCalled();
  await user.selectOptions(screen.getByRole("combobox", { name: "Lot" }), "LOT-GAMMA");
  await user.click(screen.getByRole("button", { name: "Review draft proposal" }));
  const review = within(await screen.findByRole("region", { name: "Pick List review" }));
  expect(review.getByText("LOT-GAMMA")).toBeVisible();
  expect(review.getByText("2027-02-13")).toBeVisible();
  await user.click(review.getByRole("checkbox", { name: unitCheck }));
  await user.click(review.getByRole("button", { name: "Save Pick List draft" }));
  expect(await screen.findByText(groupAcknowledged)).toBeVisible();
  expect(writes).toHaveBeenCalledExactlyOnceWith({
    request: row.request, version: row.version, warehouse: "Second warehouse",
    batch_no: "LOT-GAMMA", action: "create", review_token: "d".repeat(64),
  });
});

it.each([
  [null, "Lot availability could not be verified."],
  [[], "No eligible lots are visible in this warehouse."],
] as const)("keeps a tracked order read-only when lots is %j", async (lots, message) => {
  server.use(
    http.post(listEndpoint, () => page([row])),
    http.post(detailEndpoint, () => HttpResponse.json({ message: detail })),
    http.post(preparationEndpoint, () => HttpResponse.json({ message: {
      ...preparation, balances: [{ warehouse: "Tracked warehouse", actual_qty: 90, lots }],
    } })),
  );
  const { user, check } = await openOrderReview();
  await user.click(check);
  expect(await screen.findByText(message)).toBeVisible();
  expect(screen.queryByText("No visible warehouse has enough stock for the full prescribed quantity.")).not.toBeInTheDocument();
  expect(within(screen.getByRole("combobox", { name: "Picking warehouse" }))
    .getByRole("option", { name: "Tracked warehouse" })).toBeDisabled();
});

it("groups tracked lot previews without including tracked orders alongside an ordinary draft", async () => {
  const { writes } = groupedOrders();
  const pickReads: string[] = [];
  server.use(
    http.post(preparationEndpoint, async ({ request }) => {
      const { request: name } = await request.json() as { request: string };
      const lots = name === "MR-A" ? lotPreview : name === "MR-B" ? null : name === "MR-C" ? [] : undefined;
      return HttpResponse.json({ message: {
        ...preparation, request: name, balances: [{ warehouse: "Front shelf", actual_qty: 90, lots }],
      } });
    }),
    http.post(pickEndpoint, async ({ request }) => {
      const { request: name } = await request.json() as { request: string };
      pickReads.push(name);
      const { balances: _, ...identity } = preparation;
      return HttpResponse.json({ message: {
        ...identity, request: name, warehouse: "Front shelf",
        pick: null, pick_version: null, review_token: "a".repeat(64),
      } });
    }),
  );
  open();
  const { user, panel } = await openGrouped(["MR-A", "MR-B", "MR-C", "MR-E"]);
  expect(await panel.findByText("LOT-ALPHA")).toBeVisible();
  expect(panel.getByText("3 DEMO-STOCK-UOM")).toBeVisible();
  expect(panel.getByText("Lot availability could not be verified.")).toBeVisible();
  expect(panel.getByText("No eligible lots are visible in this warehouse.")).toBeVisible();
  for (const name of ["MR-A", "MR-B", "MR-C"]) {
    const tracked = within(panel.getByRole("row", { name: new RegExp(`${name} Demo medication`) }));
    expect(tracked.getAllByText("Physical warehouse stock")).toHaveLength(1);
    expect(tracked.getAllByText("90 DEMO-STOCK-UOM")).toHaveLength(1);
    const warehouse = panel.getByRole("combobox", { name: `Warehouse for ${name}` });
    expect(warehouse).toHaveValue("");
    if (name !== "MR-A") expect(within(warehouse).getByRole("option", { name: "Front shelf" })).toBeDisabled();
    expect(panel.queryByRole("checkbox", { name: `Include order ${name}` })).not.toBeInTheDocument();
  }
  await user.selectOptions(panel.getByRole("combobox", { name: "Warehouse for MR-E" }), "Front shelf");
  await panel.findByRole("checkbox", { name: "Include order MR-E" });
  await user.click(panel.getByRole("button", { name: "Select all ready" }));
  expect(panel.getByText("1 selected for this action")).toBeVisible();
  await user.click(panel.getByRole("checkbox", { name: groupUnits }));
  await user.click(panel.getByRole("button", { name: "Create draft" }));
  await panel.findByText(groupAcknowledged);
  expect(pickReads).toEqual(["MR-E"]);
  expect(writes).toEqual([{
    request: "MR-E", version: row.version, warehouse: "Front shelf", action: "create", review_token: "a".repeat(64),
  }]);
});

it.each([90, 23])("checks combined tracked demand against per-lot and physical Bin bounds (Bin %i)", async (actual_qty) => {
  const { writes } = groupedOrders();
  const lots = ["LOT-BETA", "LOT-GAMMA"].map((batch_no) => ({
    batch_no, expiry_date: "2027-02-13", available_qty: 15, outstanding_qty: 0, pickable_qty: 15,
  }));
  const reads = vi.fn();
  server.use(
    http.post(preparationEndpoint, async ({ request }) => {
      const { request: name } = await request.json() as { request: string };
      return HttpResponse.json({ message: {
        ...preparation, request: name, balances: [{ warehouse: "Front shelf", actual_qty, lots }],
      } });
    }),
    http.post(pickEndpoint, async ({ request }) => {
      const body = await request.json() as { request: string; batch_no: string };
      reads(body);
      const { balances: _, ...identity } = preparation;
      const lot = lots.find(({ batch_no }) => batch_no === body.batch_no);
      return HttpResponse.json({ message: {
        ...identity, request: body.request, warehouse: "Front shelf",
        pick: null, pick_version: null, review_token: "a".repeat(64),
        batch_no: lot?.batch_no, expiry_date: lot?.expiry_date,
      } });
    }),
  );
  open();
  const { user, panel } = await openGrouped(["MR-A", "MR-B"]);
  const firstWarehouse = await panel.findByRole("combobox", { name: "Warehouse for MR-A" });
  expect(panel.getByRole("button", { name: "Select all ready" })).toBeDisabled();
  await user.selectOptions(firstWarehouse, "Front shelf");
  await user.selectOptions(panel.getByRole("combobox", { name: "Warehouse for MR-B" }), "Front shelf");
  for (const name of ["MR-A", "MR-B"]) expect(panel.getByRole("combobox", { name: `Lot for ${name}` })).toHaveValue("");
  expect(reads).not.toHaveBeenCalled();
  for (const name of ["MR-A", "MR-B"]) {
    await user.selectOptions(panel.getByRole("combobox", { name: `Lot for ${name}` }), "LOT-BETA");
    await panel.findByRole("checkbox", { name: `Include order ${name}` });
  }
  await user.click(panel.getByRole("button", { name: "Select all ready" }));
  expect(panel.getByRole("alert")).toHaveTextContent(/not enough stock/i);
  expect(panel.getByRole("button", { name: "Create drafts" })).toBeDisabled();
  await user.selectOptions(panel.getByRole("combobox", { name: "Lot for MR-B" }), "LOT-GAMMA");
  const second = await panel.findByRole("checkbox", { name: "Include order MR-B" });
  expect(panel.getByRole("checkbox", { name: "Include order MR-A" })).toBeChecked();
  expect(second).not.toBeChecked();
  await user.click(second);
  if (actual_qty === 23) {
    expect(panel.getByRole("alert")).toHaveTextContent(/not enough stock/i);
    expect(panel.getByRole("button", { name: "Create drafts" })).toBeDisabled();
  } else {
    expect(panel.queryByRole("alert")).not.toBeInTheDocument();
    const check = panel.getByRole("checkbox", { name: groupUnits });
    await user.click(check);
    expect(panel.getByRole("button", { name: "Create drafts" })).toBeEnabled();
    await user.selectOptions(panel.getByRole("combobox", { name: "Lot for MR-B" }), "LOT-BETA");
    expect(panel.getByRole("checkbox", { name: groupUnits })).not.toBeChecked();
    expect(panel.getByRole("checkbox", { name: "Include order MR-A" })).toBeChecked();
  }
  expect(writes).toHaveLength(0);
});

it("creates drafts in one POST for a reviewed subset, leaving other patients and shortages pending", async () => {
  const { rows, reviewRequests, writes } = groupedOrders();
  open();
  const { user, panel } = await openGrouped(rows.map(({ request }) => request));
  expect(await panel.findByText("Different patient or clinic — review separately.")).toBeVisible();
  expect(panel.getByText("Not enough stock in one warehouse.")).toBeVisible();
  expect(panel.queryByText("Other Person")).not.toBeInTheDocument();
  expect(reviewRequests).toEqual(["MR-A", "MR-B", "MR-C", "MR-D", "MR-E"]);
  expect(panel.getByRole("button", { name: "Create drafts" })).toBeDisabled();
  for (const name of ["MR-A", "MR-B", "MR-C"]) {
    await user.selectOptions(panel.getByRole("combobox", { name: `Warehouse for ${name}` }), "Front shelf");
    expect(await panel.findByRole("checkbox", { name: `Include order ${name}` })).toBeEnabled();
  }
  expect(writes).toHaveLength(0);
  await user.click(panel.getByRole("button", { name: "Select all ready" }));
  const confirmed = panel.getByRole("checkbox", { name: groupUnits });
  expect(confirmed).not.toBeChecked();
  await user.click(panel.getByRole("button", { name: "Create drafts" }));
  expect(writes).toHaveLength(0);
  await user.click(confirmed);
  await user.click(panel.getByRole("checkbox", { name: "Include order MR-B" }));
  expect(confirmed).not.toBeChecked();
  expect(panel.getByText("2 selected for this action")).toBeVisible();
  expect(panel.getByText(/The system checks the total when you confirm/)).toBeVisible();
  const order = within(panel.getByRole("row", { name: /MR-A Demo medication/ }));
  expect(order.getByText("ITEM-A")).toBeVisible();
  expect(order.getByText("Clinic A")).toBeVisible();
  await user.click(confirmed);
  await user.click(panel.getByRole("button", { name: "Create drafts" }));
  expect(await panel.findByText(groupAcknowledged)).toBeVisible();
  expect(writes).toEqual([{ selections: ["MR-A", "MR-C"].map((request) => ({
    request, version: row.version, warehouse: "Front shelf", action: "create", review_token: "a".repeat(64),
  })) }]);
  expect(panel.getByText("Different patient or clinic — review separately.")).toBeVisible();
});

it("only includes existing drafts in submit mode and blocks an uncertain replay after hiding the tab", async () => {
  const visibility = vi.spyOn(document, "visibilityState", "get").mockReturnValue("visible");
  const { writes } = groupedOrders({ drafts: true, loseWrite: true });
  open();
  let { user, panel } = await openGrouped(["MR-A", "MR-B", "MR-C"]);
  await panel.findByRole("combobox", { name: "Warehouse for MR-C" });
  await user.selectOptions(panel.getByRole("combobox", { name: "Batch action" }), "submit");
  expect(panel.getByText("PICK-MR-A")).toBeVisible();
  await user.click(panel.getByRole("button", { name: "Select all ready" }));
  expect(panel.getByText("2 selected for this action")).toBeVisible();
  expect(panel.queryByRole("checkbox", { name: "Include order MR-C" })).not.toBeInTheDocument();
  const confirmed = panel.getByRole("checkbox", { name: groupPicked });
  expect(confirmed).not.toBeChecked();
  expect(panel.getByRole("button", { name: "Submit existing drafts" })).toBeDisabled();
  await user.click(confirmed);
  await user.selectOptions(panel.getByRole("combobox", { name: "Batch action" }), "create");
  await user.selectOptions(panel.getByRole("combobox", { name: "Batch action" }), "submit");
  await user.click(panel.getByRole("button", { name: "Select all ready" }));
  expect(panel.getByRole("checkbox", { name: groupPicked })).not.toBeChecked();
  await user.click(panel.getByRole("checkbox", { name: groupPicked }));
  await user.click(panel.getByRole("button", { name: "Submit existing drafts" }));
  expect(await panel.findByText("Result unknown. Check preparation again before any further action.")).toBeVisible();
  expect(writes).toEqual([{ selections: ["MR-A", "MR-B"].map((request) => ({
    request, version: row.version, warehouse: "Front shelf", action: "submit", review_token: "a".repeat(64),
  })) }]);
  visibility.mockReturnValue("hidden");
  fireEvent(document, new Event("visibilitychange"));
  expect(screen.queryByRole("region", { name: "Group preparation" })).not.toBeInTheDocument();
  visibility.mockReturnValue("visible");
  ({ user, panel } = await openGrouped(["MR-A", "MR-B"]));
  await panel.findByText("PICK-MR-A");
  await user.selectOptions(panel.getByRole("combobox", { name: "Batch action" }), "submit");
  expect(panel.getByRole("button", { name: "Select all ready" })).toBeDisabled();
  expect(panel.getByRole("button", { name: "Submit existing drafts" })).toBeDisabled();
  expect(writes).toHaveLength(1);
});

it("returns focus to the selected-order review control without losing the editable selection", async () => {
  groupedOrders({ drafts: true });
  open();
  const { user, panel } = await openGrouped(["MR-A", "MR-B"]);
  await panel.findByText("PICK-MR-A");
  await user.click(panel.getByRole("button", { name: "Close group review" }));
  const trigger = screen.getByRole("button", { name: "Review selected orders" });
  expect(trigger).toBeEnabled();
  expect(trigger).toHaveFocus();
  expect(screen.getByRole("checkbox", { name: "Select order MR-A" })).toBeChecked();
});

it("uses the single confirmation when only one reviewed order is ready", async () => {
  const { writes } = groupedOrders();
  open();
  const { user, panel } = await openGrouped(["MR-A", "MR-E"]);
  expect(await panel.findByText("Not enough stock in one warehouse.")).toBeVisible();
  await user.selectOptions(panel.getByRole("combobox", { name: "Warehouse for MR-A" }), "Front shelf");
  await user.click(await panel.findByRole("checkbox", { name: "Include order MR-A" }));
  expect(panel.queryByText(/The system checks the total when you confirm/)).not.toBeInTheDocument();
  expect(panel.getByRole("button", { name: /^Create draft$/ })).toBeDisabled();
  expect(panel.getByRole("checkbox", { name: groupUnits })).not.toBeChecked();
  await user.click(panel.getByRole("checkbox", { name: groupUnits }));
  await user.click(panel.getByRole("button", { name: /^Create draft$/ }));
  expect(await panel.findByText(groupAcknowledged)).toBeVisible();
  expect(writes).toEqual([{
    request: "MR-A", version: row.version, warehouse: "Front shelf", action: "create", review_token: "a".repeat(64),
  }]);
});

it.each(["order", "preparation", "pick"] as const)("stops the batch after a later %s review expires", async (expiredAt) => {
  const { reviewRequests, writes } = groupedOrders({ drafts: true, expiredAt });
  open();
  await startGrouped(["MR-A", "MR-B", "MR-C"]);
  expect(await screen.findByText(groupExpired)).toBeVisible();
  expect(screen.queryByRole("region", { name: "Group preparation" })).not.toBeInTheDocument();
  expect(reviewRequests).toEqual(["MR-A", "MR-B"]);
  expect(writes).toHaveLength(0);
});

it("clears already-ready proposals when a later warehouse review expires", async () => {
  const { writes } = groupedOrders({ expiredAt: "pick" });
  open();
  const { user, panel } = await openGrouped(["MR-A", "MR-B"]);
  await user.selectOptions(await panel.findByRole("combobox", { name: "Warehouse for MR-A" }), "Front shelf");
  await user.click(await panel.findByRole("checkbox", { name: "Include order MR-A" }));
  await user.selectOptions(panel.getByRole("combobox", { name: "Warehouse for MR-B" }), "Front shelf");
  expect(await screen.findByText(groupExpired)).toBeVisible();
  expect(screen.queryByRole("region", { name: "Group preparation" })).not.toBeInTheDocument();
  expect(writes).toHaveLength(0);
});

it.each([
  [visitGroupA, visitGroupB], [visitGroupA, ""],
])("keeps same-patient rows pending when encounter evidence differs or is missing on one row", async (first, third) => {
  groupedOrders({ visitGroups: { ...(first ? { "MR-A": first, "MR-B": first } : {}), ...(third ? { "MR-C": third } : {}) } });
  open();
  const { panel } = await openGrouped(["MR-A", "MR-B", "MR-C"]);
  expect(await panel.findByText("Same visit could not be verified — review separately.")).toBeVisible();
  expect(panel.getByRole("combobox", { name: "Warehouse for MR-A" })).toBeEnabled();
  expect(panel.getByRole("combobox", { name: "Warehouse for MR-B" })).toBeEnabled();
  expect(panel.queryByRole("combobox", { name: "Warehouse for MR-C" })).not.toBeInTheDocument();
});

it("does not write a batch when two same-patient orders lack visit-group evidence", async () => {
  const { writes } = groupedOrders({ drafts: true, visitGroups: {} });
  open();
  const { user, panel } = await openGrouped(["MR-A", "MR-B"]);
  await panel.findByRole("combobox", { name: "Batch action" });
  await user.selectOptions(panel.getByRole("combobox", { name: "Batch action" }), "submit");
  await user.click(panel.getByRole("button", { name: "Select all ready" }));
  const confirmation = panel.getByRole("checkbox", { name: groupPicked });
  await user.click(confirmation);
  await user.click(panel.getByRole("button", { name: "Submit existing drafts" }));
  expect(writes).toHaveLength(0);
  expect(panel.getAllByText("Same visit could not be verified — review separately.")).toHaveLength(2);
  expect(confirmation).toBeDisabled();
});

it.each([
  ["en", "Authorized orders", loadName, "Review order", "Order review", "Close review", "Prescribed quantity", "Stock unit of measure",
    "Medication order comment", "No comment on this medication order.", "",
    "The stock unit is shown for reference. No conversion has been made from the prescribed quantity."],
  ["th", "คำสั่งยาที่ได้รับอนุญาต", "โหลดคำสั่งยาที่ได้รับอนุญาต", "ตรวจสอบคำสั่งยา", "รายละเอียดคำสั่งยา", "ปิดรายละเอียด", "จำนวนที่สั่ง", "หน่วยนับในคลัง",
    "หมายเหตุในคำสั่งยา", "ไม่มีหมายเหตุในคำสั่งยานี้", " \t\n\u00a0 ",
    "แสดงหน่วยนับในคลังเพื่อใช้อ้างอิงเท่านั้น ยังไม่ได้แปลงจำนวนที่สั่งเป็นหน่วยนับในคลัง"],
] as const)("loads a read-only queue and discloses patient details only for explicit review in %s", async (
  locale, title, load, review, details, close, quantity, stockUom, commentLabel, noComment, blankComment, noConversion,
) => {
  localStorage.setItem(LOCALE_KEY, locale);
  const fetchSpy = vi.spyOn(globalThis, "fetch");
  const nonemptyComment = "  Demo comment\n<keep as text>  ";
  server.use(http.post(listEndpoint, () => page([row, { ...row, request: "MR-B" }])),
    http.post(detailEndpoint, async ({ request }) => {
      const { request: orderId } = await request.json() as { request: string };
      return HttpResponse.json({
        message: { ...detail, request: orderId, comment: orderId === "MR-B" ? nonemptyComment : blankComment },
      });
    }));
  open();
  const region = within(await screen.findByRole("region", { name: title }));
  const calls = () => fetchSpy.mock.calls.filter(([url]) => url === listEndpoint || url === detailEndpoint);
  expect(calls()).toHaveLength(0);
  const user = userEvent.setup();
  await user.click(region.getByRole("button", { name: load }));
  const trigger = await region.findByRole("button", { name: `${review} MR-A` });
  expect(region.getByRole("button", { name: `${review} MR-B` })).toBeVisible();
  expect(region.queryByText(detail.patient_name)).not.toBeInTheDocument();
  expect(calls()).toHaveLength(1);
  await user.click(trigger);
  const reviewRegion = within(await region.findByRole("region", { name: details }));
  for (const text of [detail.patient, detail.patient_name, detail.dosage, detail.dosage_form, quantity, stockUom,
    detail.stock_uom, noComment, noConversion]) {
    expect(await reviewRegion.findByText(text)).toBeVisible();
  }
  expect(reviewRegion.getByText(commentLabel, { selector: "dt" })).toBeVisible();
  expect(reviewRegion.getAllByRole("button")).toEqual([
    reviewRegion.getByRole("button", { name: close }),
    reviewRegion.getByRole("button", { name: locale === "en" ? checkName : "ตรวจสอบการจัดยา" }),
  ]);
  expect(reviewRegion.queryByRole("link")).not.toBeInTheDocument();
  expect(calls()).toEqual([
    [listEndpoint, expect.objectContaining({ method: "POST", body: '{"offset":0}' })],
    [detailEndpoint, expect.objectContaining({
      method: "POST", body: JSON.stringify({ request: row.request, version: row.version }),
      credentials: "same-origin", cache: "no-store", headers: expect.objectContaining({
        "X-Clinic-Workspace": "PHA", "X-Clinic-Session-Epoch": "native-epoch", "X-Frappe-CSRF-Token": "native-csrf",
      }),
    })],
  ]);
  await user.click(reviewRegion.getByRole("button", { name: close }));
  expect(region.queryByText(detail.patient_name)).not.toBeInTheDocument();
  expect(region.queryByRole("region", { name: details })).not.toBeInTheDocument();
  expect(trigger).toHaveFocus();
  await user.click(region.getByRole("button", { name: `${review} MR-B` }));
  const secondReview = within(await region.findByRole("region", { name: details }));
  expect(secondReview.getByText(commentLabel, { selector: "dt" })).toBeVisible();
  const displayedComment = secondReview.getByText(/Demo comment/);
  expect(displayedComment).toBeVisible();
  expect(displayedComment.textContent).toBe(nonemptyComment);
  expect(secondReview.queryByText(noComment)).not.toBeInTheDocument();
});

it("separates manual review from empty and pages by candidate offset", async () => {
  const offsets: number[] = [];
  server.use(http.post(listEndpoint, async ({ request }) => {
    const { offset } = await request.json() as { offset: number };
    offsets.push(offset);
    return offset === 0 ? page([], true, true) : page([]);
  }));
  open();
  const user = userEvent.setup();
  const region = within(await screen.findByRole("region", { name: "Authorized orders" }));
  await user.click(region.getByRole("button", { name: loadName }));
  expect(await region.findByText(/some orders need manual review/i)).toBeVisible();
  expect(region.queryByText(/no authorized orders on this page/i)).not.toBeInTheDocument();
  await user.click(region.getByRole("button", { name: "Next page" }));
  expect(await region.findByText(/no authorized orders on this page/i)).toBeVisible();
  expect(offsets).toEqual([0, 20]);
});

it.each([
  ["stale", () => HttpResponse.json({ message: { ...detail, version: "new-version" } }), /order may have changed/i],
  ["denied", () => new HttpResponse(null, { status: 403 }), /could not verify access.*order is still current/i],
  ["error", () => new HttpResponse(null, { status: 500 }), /could not load order details/i],
  ["lost", () => HttpResponse.error(), /connection lost/i],
] as const)("does not display patient details after a %s review", async (_kind, send, message) => {
  server.use(http.post(listEndpoint, () => page([row])), http.post(detailEndpoint, send));
  open();
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: loadName }));
  await user.click(await screen.findByRole("button", { name: reviewName }));
  expect(await screen.findByText(message)).toBeVisible();
  expect(screen.queryByText(detail.patient_name)).not.toBeInTheDocument();
});

it("aborts a pending detail and clears the queue on tab hide without reloading", async () => {
  const visibility = vi.spyOn(document, "visibilityState", "get").mockReturnValue("visible");
  const fetchSpy = vi.spyOn(globalThis, "fetch");
  let finish!: () => void;
  const gate = new Promise<void>((resolve) => { finish = resolve; });
  server.use(http.post(listEndpoint, () => page([row])), http.post(detailEndpoint, async () => {
    await gate;
    return HttpResponse.json({ message: detail });
  }));
  open();
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: loadName }));
  await user.click(await screen.findByRole("button", { name: reviewName }));
  const signal = fetchSpy.mock.calls.find(([url]) => url === detailEndpoint)?.[1]?.signal;
  visibility.mockReturnValue("hidden");
  fireEvent(document, new Event("visibilitychange"));
  expect(signal?.aborted).toBe(true);
  await act(async () => finish());
  visibility.mockReturnValue("visible");
  fireEvent(document, new Event("visibilitychange"));
  expect(screen.queryByText(detail.patient_name)).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: reviewName })).not.toBeInTheDocument();
  expect(fetchSpy.mock.calls.filter(([url]) => url === listEndpoint || url === detailEndpoint)).toHaveLength(2);
});

it("clears already visible patient details when the tab hides and keeps them cleared on return", async () => {
  const visibility = vi.spyOn(document, "visibilityState", "get").mockReturnValue("visible");
  const fetchSpy = vi.spyOn(globalThis, "fetch");
  server.use(http.post(listEndpoint, () => page([row])),
    http.post(detailEndpoint, () => HttpResponse.json({ message: detail })));
  open();
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: loadName }));
  await user.click(await screen.findByRole("button", { name: reviewName }));
  expect(await screen.findByText(detail.patient_name)).toBeVisible();
  expect(screen.getByText(detail.patient)).toBeVisible();

  visibility.mockReturnValue("hidden");
  fireEvent(document, new Event("visibilitychange"));
  expect(screen.queryByRole("region", { name: "Order review" })).not.toBeInTheDocument();
  expect(screen.queryByText(detail.patient_name)).not.toBeInTheDocument();
  expect(screen.queryByText(detail.patient)).not.toBeInTheDocument();

  visibility.mockReturnValue("visible");
  fireEvent(document, new Event("visibilitychange"));
  expect(screen.getByRole("button", { name: loadName })).toBeVisible();
  expect(screen.queryByRole("button", { name: reviewName })).not.toBeInTheDocument();
  expect(screen.queryByText(detail.patient_name)).not.toBeInTheDocument();
  expect(fetchSpy.mock.calls.filter(([url]) => url === listEndpoint || url === detailEndpoint)).toHaveLength(2);
});

it("keeps the second same-SKU order in review when the first response arrives late", async () => {
  const secondRow = { ...row, request: "MR-B", version: "2026-12-20 06:01:00" };
  const secondDetail = { ...detail, ...secondRow, patient: "DEMO-PATIENT-B", patient_name: "Demo Person B" };
  const calls: unknown[] = [];
  let finishFirst!: (response: Response) => void;
  const delayedFirst = new Promise<Response>((resolve) => { finishFirst = resolve; });
  const fetch = globalThis.fetch;
  vi.spyOn(globalThis, "fetch").mockImplementation((input, init) => {
    if (input !== detailEndpoint) return fetch(input, init);
    const body = JSON.parse(String(init?.body)) as { request: string };
    calls.push(body);
    // Resolve the first response even if the caller has cancelled its request.
    if (body.request === "MR-A") return delayedFirst;
    return Promise.resolve(Response.json({ message: secondDetail }));
  });
  server.use(http.post(listEndpoint, () => page([row, secondRow])));
  open();
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: loadName }));
  await user.click(await screen.findByRole("button", { name: reviewName }));
  await user.click(screen.getByRole("button", { name: "Review order MR-B" }));
  const review = within(screen.getByRole("region", { name: "Order review" }));
  expect(await review.findByText(secondDetail.patient_name)).toBeVisible();
  expect(calls).toEqual([
    { request: "MR-A", version: "2026-12-20 06:00:00" },
    { request: "MR-B", version: "2026-12-20 06:01:00" },
  ]);

  await act(async () => finishFirst(Response.json({ message: detail })));
  const currentReview = within(screen.getByRole("region", { name: "Order review" }));
  expect(currentReview.getByText(secondDetail.patient_name)).toBeVisible();
  expect(currentReview.getByText(secondDetail.patient)).toBeVisible();
  expect(screen.queryByText(detail.patient_name)).not.toBeInTheDocument();
  expect(screen.queryByText(detail.patient)).not.toBeInTheDocument();
});

it("clears open patient details on session replacement without reloading", async () => {
  let epoch = "original";
  const list = vi.fn(() => page([row]));
  server.use(http.get(NATIVE_BOOTSTRAP, async () => {
    const { message } = await nativeSession("PHA").json();
    return HttpResponse.json({ message: { ...message, sessionEpoch: epoch } });
  }), http.post(listEndpoint, list), http.post(detailEndpoint, () => HttpResponse.json({ message: detail })));
  open();
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: loadName }));
  await user.click(await screen.findByRole("button", { name: reviewName }));
  expect(await screen.findByText(detail.patient_name)).toBeVisible();
  epoch = "replacement";
  await user.click(screen.getByRole("button", { name: "Change session" }));
  await waitFor(() => expect(screen.queryByText(detail.patient_name)).not.toBeInTheDocument());
  expect(await screen.findByRole("button", { name: loadName })).toBeVisible();
  expect(list).toHaveBeenCalledTimes(1);
});

it("does not offer or call the queue outside the current Pharmacy workspace", async () => {
  const fetchSpy = vi.spyOn(globalThis, "fetch");
  server.use(http.get(NATIVE_BOOTSTRAP, () => nativeSession("DOC")));
  open();
  expect(await screen.findByText("Permission denied")).toBeVisible();
  expect(screen.queryByRole("button", { name: loadName })).not.toBeInTheDocument();
  expect(fetchSpy.mock.calls.filter(([url]) => url === listEndpoint || url === detailEndpoint)).toHaveLength(0);
});

async function openOrderReview() {
  open();
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: loadName }));
  await user.click(await screen.findByRole("button", { name: reviewName }));
  const check = await screen.findByRole("button", { name: checkName });
  return { user, check };
}

it("only shows stock after an explicit check and distinguishes it from dosage and reservations", async () => {
  const fetch = vi.spyOn(globalThis, "fetch");
  server.use(http.post(listEndpoint, () => page([row])),
    http.post(detailEndpoint, () => HttpResponse.json({ message: detail })),
    http.post(preparationEndpoint, () => HttpResponse.json({ message: preparation })));
  const { user, check } = await openOrderReview();
  const calls = () => fetch.mock.calls.filter(([url]) => url === preparationEndpoint);
  expect(calls()).toHaveLength(0);
  expect(screen.queryByText("Demo Warehouse")).not.toBeInTheDocument();
  await user.click(check);
  expect(await screen.findByText("Demo Warehouse")).toBeVisible();
  expect(screen.getByText(`3.5 ${detail.stock_uom}`)).toBeVisible();
  expect(screen.getByText(detail.dosage)).toBeVisible();
  expect(screen.getByText(/actual stock balances are not reservations/i)).toBeVisible();
  expect(calls()).toHaveLength(1);
});

it.each([
  ["unpicked", /no visible positive stock balance/i],
  ["draft", /draft pick list exists/i],
  ["submitted", /submitted pick list exists/i],
  ["manual_review", /preparation needs manual review/i],
] as const)("shows %s without inferring available stock", async (state, label) => {
  server.use(http.post(listEndpoint, () => page([row])),
    http.post(detailEndpoint, () => HttpResponse.json({ message: detail })),
    http.post(preparationEndpoint, () => HttpResponse.json({ message: { ...preparation, state, balances: [] } })));
  const { user, check } = await openOrderReview();
  await user.click(check);
  expect(await screen.findByText(label)).toBeVisible();
  expect(screen.queryByText("Actual stock by warehouse")).not.toBeInTheDocument();
  if (state !== "unpicked") expect(screen.queryByText(/no visible positive stock balance/i)).not.toBeInTheDocument();
});

it("keeps order detail open when inspection fails without retrying", async () => {
  const fetch = vi.spyOn(globalThis, "fetch");
  server.use(http.post(listEndpoint, () => page([row])),
    http.post(detailEndpoint, () => HttpResponse.json({ message: detail })),
    http.post(preparationEndpoint, () => new HttpResponse(null, { status: 500 })));
  const { user, check } = await openOrderReview();
  await user.click(check);
  expect(await screen.findByText(/could not check preparation/i)).toBeVisible();
  expect(screen.getByText(detail.patient_name)).toBeVisible();
  expect(screen.getByRole("button", { name: "Close review" })).toBeEnabled();
  expect(fetch.mock.calls.filter(([url]) => url === preparationEndpoint)).toHaveLength(1);
});

it("ignores an aborted preparation response after switching to another order with the same SKU", async () => {
  const secondRow = { ...row, request: "MR-B" };
  const secondDetail = { ...detail, ...secondRow, patient_name: "Demo Person B" };
  let finish!: (response: Response) => void;
  const delayed = new Promise<Response>((resolve) => { finish = resolve; });
  const fetch = globalThis.fetch;
  const spy = vi.spyOn(globalThis, "fetch").mockImplementation((input, init) => {
    if (input !== preparationEndpoint) return fetch(input, init);
    if (JSON.parse(String(init?.body)).request === "MR-A") return delayed;
    return Promise.resolve(Response.json({ message: { ...preparation, request: "MR-B", state: "draft", balances: [] } }));
  });
  server.use(http.post(listEndpoint, () => page([row, secondRow])),
    http.post(detailEndpoint, async ({ request }) => {
      const { request: id } = await request.json() as { request: string };
      return HttpResponse.json({ message: id === "MR-A" ? detail : secondDetail });
    }));
  const { user, check } = await openOrderReview();
  await user.click(check);
  const firstSignal = spy.mock.calls.find(([url]) => url === preparationEndpoint)?.[1]?.signal;
  expect(firstSignal?.aborted).toBe(false);
  await user.click(screen.getByRole("button", { name: "Review order MR-B" }));
  expect(firstSignal?.aborted).toBe(true);
  expect(await screen.findByText(secondDetail.patient_name)).toBeVisible();
  await user.click(screen.getByRole("button", { name: checkName }));
  expect(await screen.findByText(/draft pick list exists/i)).toBeVisible();
  await act(async () => finish(Response.json({ message: preparation })));
  expect(screen.getByText(/draft pick list exists/i)).toBeVisible();
  expect(screen.queryByText("Demo Warehouse")).not.toBeInTheDocument();
});

it.each(["close", "refresh", "tab hide", "session replacement"] as const)(
  "clears visible stock after %s without replaying the check", async (action) => {
    const visibility = vi.spyOn(document, "visibilityState", "get").mockReturnValue("visible");
    const fetch = vi.spyOn(globalThis, "fetch");
    let epoch = "original";
    server.use(http.get(NATIVE_BOOTSTRAP, async () => {
      const { message } = await nativeSession("PHA").json();
      return HttpResponse.json({ message: { ...message, sessionEpoch: epoch } });
    }), http.post(listEndpoint, () => page([row])),
    http.post(detailEndpoint, () => HttpResponse.json({ message: detail })),
    http.post(preparationEndpoint, () => HttpResponse.json({ message: preparation })));
    const { user, check } = await openOrderReview();
    await user.click(check);
    expect(await screen.findByText("Demo Warehouse")).toBeVisible();
    if (action === "tab hide") {
      visibility.mockReturnValue("hidden");
      fireEvent(document, new Event("visibilitychange"));
      expect(screen.queryByText("Demo Warehouse")).not.toBeInTheDocument();
      visibility.mockReturnValue("visible");
      fireEvent(document, new Event("visibilitychange"));
    } else if (action === "session replacement") {
      epoch = "replacement";
      await user.click(screen.getByRole("button", { name: "Change session" }));
      expect(await screen.findByRole("button", { name: loadName })).toBeVisible();
    } else if (action === "refresh") {
      await user.click(screen.getByRole("button", { name: "Refresh authorized orders" }));
      expect(await screen.findByRole("button", { name: reviewName })).toBeVisible();
    } else {
      await user.click(screen.getByRole("button", { name: "Close review" }));
    }
    expect(screen.queryByText("Demo Warehouse")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: checkName })).not.toBeInTheDocument();
    expect(fetch.mock.calls.filter(([url]) => url === preparationEndpoint)).toHaveLength(1);
  },
);

const warehouse = "Full-count Warehouse";
const token = "a".repeat(64);
const pick = {
  request: row.request, version: row.version, company: row.company, item_code: row.item_code,
  quantity: detail.quantity, stock_uom: detail.stock_uom, warehouse,
};
const unpicked = { ...pick, state: "unpicked", pick: null, pick_version: null, review_token: token };
const draft = { ...pick, state: "draft", pick: "PICK-1", pick_version: "draft-version", review_token: "b".repeat(64) };
const submitted = { ...draft, state: "submitted", pick_version: "submitted-version", review_token: null };
const previewName = "Review draft proposal";
const inspectName = "Inspect Pick List";
const unitCheck = /one-to-one.*full quantity/i;
const physicalCheck = /physically picked.*full quantity/i;
const saveName = "Save Pick List draft";
const submitName = "Submit Pick List";
const recheckName = "Recheck preparation";

function pickingOrders(prepState = () => "unpicked") {
  server.use(http.post(listEndpoint, () => page([row])),
    http.post(detailEndpoint, () => HttpResponse.json({ message: detail })),
    http.post(preparationEndpoint, () => {
      const state = prepState();
      return HttpResponse.json({ message: {
        ...preparation, state, balances: state === "unpicked" ? [
          ...preparation.balances, { warehouse, actual_qty: pick.quantity },
        ] : [],
      } });
    }));
}

async function previewUnpicked(user: ReturnType<typeof userEvent.setup>) {
  const select = await screen.findByRole("combobox", { name: "Picking warehouse" });
  const preview = screen.getByRole("button", { name: previewName });
  expect(preview).toBeDisabled();
  expect(within(select).queryByRole("option", { name: /Demo Warehouse/ })).not.toBeInTheDocument();
  await user.selectOptions(select, warehouse);
  await user.click(preview);
}

it("requires explicit review and confirmation for each write, then verifies submitted state read-only", async () => {
  let state = "unpicked";
  const reads: unknown[] = [];
  const writes: unknown[] = [];
  let releaseSave!: () => void;
  const saving = new Promise<void>((resolve) => { releaseSave = resolve; });
  pickingOrders(() => state);
  server.use(http.post(pickEndpoint, async ({ request }) => {
    reads.push(await request.json());
    return HttpResponse.json({ message: state === "unpicked" ? unpicked : state === "draft" ? draft : submitted });
  }), http.post(confirmEndpoint, async ({ request }) => {
    const body = await request.json() as { action: "create" | "submit" };
    writes.push(body);
    if (body.action === "create") await saving;
    state = body.action === "create" ? "draft" : "submitted";
    return HttpResponse.json({ message: { request: pick.request, version: pick.version, action: body.action, status: "acknowledged" } });
  }));
  const { user, check } = await openOrderReview();
  await user.click(check);
  expect(reads).toEqual([]);
  await previewUnpicked(user);
  const review = within(await screen.findByRole("region", { name: "Pick List review" }));
  for (const value of [pick.company, pick.request, pick.item_code, `${pick.quantity} ${pick.stock_uom}`, warehouse]) {
    expect(review.getByText(value)).toBeVisible();
  }
  const units = review.getByRole("checkbox", { name: unitCheck });
  const save = review.getByRole("button", { name: saveName });
  expect(units).not.toBeChecked();
  expect(save).toBeDisabled();
  expect(writes).toEqual([]);
  await user.click(units);
  await user.dblClick(save);
  await waitFor(() => expect(writes).toHaveLength(1));
  expect(screen.queryByRole("region", { name: "Pick List review" })).not.toBeInTheDocument();
  await act(async () => releaseSave());
  const recheck = await screen.findByRole("button", { name: recheckName });
  expect(screen.queryByText(draft.pick)).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: submitName })).not.toBeInTheDocument();
  expect(reads).toHaveLength(1);
  await user.click(recheck);
  await user.click(await screen.findByRole("button", { name: inspectName }));
  expect(await screen.findByText(draft.pick)).toBeVisible();
  const physical = screen.getByRole("checkbox", { name: physicalCheck });
  const submit = screen.getByRole("button", { name: submitName });
  expect(physical).not.toBeChecked();
  expect(submit).toBeDisabled();
  expect(writes).toHaveLength(1);
  await user.click(physical);
  await user.dblClick(submit);
  await user.click(await screen.findByRole("button", { name: recheckName }));
  await user.click(await screen.findByRole("button", { name: inspectName }));
  const verified = within(await screen.findByRole("region", { name: "Pick List review" }));
  expect(verified.getByText(draft.pick)).toBeVisible();
  expect(verified.getByText(/submitted.*preparation only/i)).toBeVisible();
  expect(verified.queryByRole("button")).not.toBeInTheDocument();
  expect(verified.queryByRole("checkbox")).not.toBeInTheDocument();
  expect(reads).toEqual([
    { request: pick.request, version: pick.version, warehouse },
    { request: pick.request, version: pick.version, warehouse: null },
    { request: pick.request, version: pick.version, warehouse: null },
  ]);
  expect(writes).toEqual([
    { request: pick.request, version: pick.version, warehouse, action: "create", review_token: token },
    { request: pick.request, version: pick.version, warehouse, action: "submit", review_token: draft.review_token },
  ]);
});

it("allows explicit recovery of a new draft that reuses an acknowledged deleted Pick List number", async () => {
  let state = "unpicked";
  const ordinaryWrites = vi.fn();
  const recoveryWrites = vi.fn();
  const currentDraft = () => ({
    ...draft, pick_version: ordinaryWrites.mock.calls.length === 1 ? draft.pick_version : "reused-number-revision",
  });
  pickingOrders(() => state);
  server.use(
    http.post(pickEndpoint, () => HttpResponse.json({ message: state === "unpicked" ? unpicked : currentDraft() })),
    http.post(confirmEndpoint, async ({ request }) => {
      const body = await request.json() as { action: "create" };
      ordinaryWrites(body.action);
      state = "draft";
      return HttpResponse.json({ message: { request: row.request, version: row.version, action: body.action, status: "acknowledged" } });
    }),
    http.post(recoveryEndpoint, () => {
      const { state: _state, ...facts } = currentDraft();
      return HttpResponse.json({ message: { ...facts, action: "delete", batch_no: null } });
    }),
    http.post(confirmRecoveryEndpoint, async ({ request }) => {
      recoveryWrites(await request.json());
      state = "unpicked";
      return HttpResponse.json({ message: { request: row.request, version: row.version, action: "delete", status: "acknowledged" } });
    }),
  );
  const { user, check } = await openOrderReview();
  await user.click(check);
  await previewUnpicked(user);
  await user.click(await screen.findByRole("checkbox", { name: unitCheck }));
  await user.click(screen.getByRole("button", { name: saveName }));
  await screen.findByText(groupAcknowledged);
  await user.click(screen.getByRole("button", { name: recheckName }));
  await user.click(await screen.findByRole("button", { name: recoveryReview }));
  await user.click(await screen.findByRole("checkbox", { name: recoveryCheck }));
  await user.click(screen.getByRole("button", { name: "Delete Pick List draft" }));
  await screen.findByText("Recovery confirmed. Check preparation again before picking.");
  expect(screen.queryByRole("combobox", { name: "Picking warehouse" })).not.toBeInTheDocument();
  expect(ordinaryWrites).toHaveBeenCalledTimes(1);
  await user.click(screen.getByRole("button", { name: recheckName }));
  await previewUnpicked(user);
  await user.click(await screen.findByRole("checkbox", { name: unitCheck }));
  await user.click(screen.getByRole("button", { name: saveName }));
  await screen.findByText(groupAcknowledged);
  expect(ordinaryWrites).toHaveBeenCalledTimes(2);
  await user.click(screen.getByRole("button", { name: recheckName }));
  await user.click(await screen.findByRole("button", { name: recoveryReview }));
  const second = within(await screen.findByRole("region", { name: "Delete Pick List draft" }));
  expect(second.getByText(draft.pick)).toBeVisible();
  const confirm = second.getByRole("button", { name: "Delete Pick List draft" });
  expect(confirm).toBeDisabled();
  expect(recoveryWrites).toHaveBeenCalledTimes(1);
  await user.click(second.getByRole("checkbox", { name: recoveryCheck }));
  await user.click(confirm);
  await screen.findByText("Recovery confirmed. Check preparation again before picking.");
  expect(recoveryWrites.mock.calls.map(([body]) => [body.pick, body.pick_version])).toEqual([
    [draft.pick, draft.pick_version],
    [draft.pick, "reused-number-revision"],
  ]);
});

it.each([["lost", () => HttpResponse.error()], ["stale", () => new HttpResponse(null, { status: 409 })]] as const)(
  "requires readback and never rearms the same action after a %s confirmation", async (_kind, send) => {
    const fetch = vi.spyOn(globalThis, "fetch");
    pickingOrders();
    server.use(http.post(pickEndpoint, () => HttpResponse.json({ message: unpicked })), http.post(confirmEndpoint, send));
    const { user, check } = await openOrderReview();
    await user.click(check);
    await previewUnpicked(user);
    await user.click(await screen.findByRole("checkbox", { name: unitCheck }));
    await user.click(screen.getByRole("button", { name: saveName }));
    const recheck = await screen.findByRole("button", { name: recheckName });
    expect(await screen.findByText(/could not verify what was saved/i)).toBeVisible();
    expect(screen.queryByRole("region", { name: "Pick List review" })).not.toBeInTheDocument();
    expect(fetch.mock.calls.filter(([url]) => url === pickEndpoint)).toHaveLength(1);
    expect(fetch.mock.calls.filter(([url]) => url === preparationEndpoint)).toHaveLength(1);
    await user.click(recheck);
    expect(await screen.findByText(/do not send this confirmation again/i)).toBeVisible();
    expect(screen.queryByRole("button", { name: saveName })).not.toBeInTheDocument();
    expect(fetch.mock.calls.filter(([url]) => url === confirmEndpoint)).toHaveLength(1);
  },
);

it("does not rearm an uncertain create after closing and reopening the same order", async () => {
  const writes = vi.fn(() => HttpResponse.error());
  pickingOrders();
  server.use(http.post(pickEndpoint, () => HttpResponse.json({ message: unpicked })), http.post(confirmEndpoint, writes));
  const { user, check } = await openOrderReview();
  await user.click(check);
  await previewUnpicked(user);
  await user.click(await screen.findByRole("checkbox", { name: unitCheck }));
  await user.click(screen.getByRole("button", { name: saveName }));
  await screen.findByText(/could not verify what was saved/i);
  await user.click(screen.getByRole("button", { name: "Close review" }));
  await user.click(screen.getByRole("button", { name: reviewName }));
  const reopened = await screen.findByRole("region", { name: "Order review" });
  expect(within(reopened).queryByRole("region", { name: "Pick List review" })).not.toBeInTheDocument();
  await user.click(await within(reopened).findByRole("button", { name: recheckName }));
  expect(await screen.findByText(/do not send this confirmation again/i)).toBeVisible();
  expect(screen.queryByRole("button", { name: previewName })).not.toBeInTheDocument();
  expect(writes).toHaveBeenCalledTimes(1);
});

it("shows a freshly read draft but blocks repeat submit after an uncertain submit", async () => {
  pickingOrders(() => "draft");
  const writes = vi.fn(() => HttpResponse.error());
  server.use(http.post(pickEndpoint, () => HttpResponse.json({ message: draft })), http.post(confirmEndpoint, writes));
  const { user, check } = await openOrderReview();
  await user.click(check);
  await user.click(await screen.findByRole("button", { name: inspectName }));
  await user.click(await screen.findByRole("checkbox", { name: physicalCheck }));
  await user.click(screen.getByRole("button", { name: submitName }));
  await user.click(await screen.findByRole("button", { name: recheckName }));
  await user.click(await screen.findByRole("button", { name: inspectName }));
  const review = within(await screen.findByRole("region", { name: "Pick List review" }));
  expect(review.getByText(draft.pick)).toBeVisible();
  expect(review.getByText(/do not send this confirmation again/i)).toBeVisible();
  expect(review.queryByRole("button", { name: submitName })).not.toBeInTheDocument();
  expect(writes).toHaveBeenCalledTimes(1);
});

it("blocks create when an attempted submit is followed by unpicked evidence", async () => {
  let state = "draft";
  pickingOrders(() => state);
  const writes = vi.fn(() => HttpResponse.error());
  server.use(http.post(pickEndpoint, () => HttpResponse.json({ message: draft })), http.post(confirmEndpoint, writes));
  const { user, check } = await openOrderReview();
  await user.click(check);
  await user.click(await screen.findByRole("button", { name: inspectName }));
  await user.click(await screen.findByRole("checkbox", { name: physicalCheck }));
  await user.click(screen.getByRole("button", { name: submitName }));
  state = "unpicked";
  await user.click(await screen.findByRole("button", { name: recheckName }));
  expect(await screen.findByText(/do not send this confirmation again/i)).toBeVisible();
  expect(screen.queryByRole("button", { name: previewName })).not.toBeInTheDocument();
  expect(writes).toHaveBeenCalledTimes(1);
});

it("clears clinical details on hide but preserves attempted-action suppression until session replacement", async () => {
  let epoch = "original";
  server.use(http.get(NATIVE_BOOTSTRAP, async () => {
    const { message } = await nativeSession("PHA").json();
    return HttpResponse.json({ message: { ...message, sessionEpoch: epoch } });
  }));
  const visibility = vi.spyOn(document, "visibilityState", "get").mockReturnValue("visible");
  pickingOrders();
  const writes = vi.fn(() => HttpResponse.error());
  server.use(http.post(pickEndpoint, () => HttpResponse.json({ message: unpicked })), http.post(confirmEndpoint, writes));
  const { user, check } = await openOrderReview();
  await user.click(check);
  await previewUnpicked(user);
  await user.click(await screen.findByRole("checkbox", { name: unitCheck }));
  await user.click(screen.getByRole("button", { name: saveName }));
  await screen.findByText(/could not verify what was saved/i);
  visibility.mockReturnValue("hidden");
  fireEvent(document, new Event("visibilitychange"));
  expect(screen.queryByText(detail.patient_name)).not.toBeInTheDocument();
  expect(screen.queryByText(row.request)).not.toBeInTheDocument();
  expect(screen.queryByRole("region", { name: "Pick List review" })).not.toBeInTheDocument();
  visibility.mockReturnValue("visible");
  fireEvent(document, new Event("visibilitychange"));
  await user.click(screen.getByRole("button", { name: loadName }));
  await user.click(await screen.findByRole("button", { name: reviewName }));
  await user.click(await screen.findByRole("button", { name: recheckName }));
  expect(await screen.findByText(/do not send this confirmation again/i)).toBeVisible();
  expect(screen.queryByRole("button", { name: previewName })).not.toBeInTheDocument();

  epoch = "replacement";
  await user.click(screen.getByRole("button", { name: "Change session" }));
  await user.click(await screen.findByRole("button", { name: loadName }));
  await user.click(await screen.findByRole("button", { name: reviewName }));
  await user.click(await screen.findByRole("button", { name: checkName }));
  expect(await screen.findByRole("combobox", { name: "Picking warehouse" })).toBeVisible();
  expect(writes).toHaveBeenCalledTimes(1);
});

it("replaces the older draft status when fresh inspection confirms submission", async () => {
  pickingOrders(() => "draft");
  server.use(http.post(pickEndpoint, () => HttpResponse.json({ message: submitted })));
  const { user, check } = await openOrderReview();
  await user.click(check);
  expect(await screen.findByText(/draft pick list exists/i)).toBeVisible();
  await user.click(screen.getByRole("button", { name: inspectName }));
  const review = within(await screen.findByRole("region", { name: "Pick List review" }));
  expect(review.getByText(/submitted.*preparation only/i)).toBeVisible();
  expect(screen.queryByText(/draft pick list exists/i)).not.toBeInTheDocument();
  expect(review.queryByRole("button", { name: submitName })).not.toBeInTheDocument();
});

it("does not offer native picking for a manual-review preparation", async () => {
  pickingOrders(() => "manual_review");
  const { user, check } = await openOrderReview();
  await user.click(check);
  expect(await screen.findByText(/preparation needs manual review/i)).toBeVisible();
  expect(screen.queryByRole("button", { name: inspectName })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: previewName })).not.toBeInTheDocument();
  expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
});

it("drops a pending preview and patient details on tab hide even if a response arrives", async () => {
  const visibility = vi.spyOn(document, "visibilityState", "get").mockReturnValue("visible");
  let finish!: (response: Response) => void;
  const response = new Promise<Response>((resolve) => { finish = resolve; });
  const fetch = globalThis.fetch;
  const spy = vi.spyOn(globalThis, "fetch").mockImplementation((input, init) =>
    input === pickEndpoint ? response : fetch(input, init));
  pickingOrders();
  const { user, check } = await openOrderReview();
  await user.click(check);
  await previewUnpicked(user);
  visibility.mockReturnValue("hidden");
  fireEvent(document, new Event("visibilitychange"));
  expect(spy.mock.calls.find(([url]) => url === pickEndpoint)?.[1]?.signal?.aborted).toBe(true);
  await act(async () => finish(Response.json({ message: unpicked })));
  visibility.mockReturnValue("visible");
  fireEvent(document, new Event("visibilitychange"));
  expect(screen.queryByRole("region", { name: "Pick List review" })).not.toBeInTheDocument();
  expect(screen.queryByText(detail.patient_name)).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: loadName })).toBeVisible();
  expect(spy.mock.calls.filter(([url]) => url === confirmEndpoint)).toHaveLength(0);
});
