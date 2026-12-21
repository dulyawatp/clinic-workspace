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

it.each([
  ["en", "Authorized orders", loadName, "Review order", "Order review", "Close review", "Prescribed quantity", "Stock unit of measure", "No instructions provided."],
  ["th", "คำสั่งยาที่ได้รับอนุญาต", "โหลดคำสั่งยาที่ได้รับอนุญาต", "ตรวจสอบคำสั่งยา", "รายละเอียดคำสั่งยา", "ปิดรายละเอียด", "จำนวนที่สั่ง", "หน่วยนับในคลัง", "ไม่ได้ระบุคำแนะนำ"],
] as const)("loads a read-only queue and discloses patient details only for explicit review in %s", async (
  locale, title, load, review, details, close, quantity, stockUom, noInstructions,
) => {
  localStorage.setItem(LOCALE_KEY, locale);
  const fetchSpy = vi.spyOn(globalThis, "fetch");
  server.use(http.post(listEndpoint, () => page([row, { ...row, request: "MR-B" }])),
    http.post(detailEndpoint, () => HttpResponse.json({ message: detail })));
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
  for (const text of [detail.patient, detail.patient_name, detail.dosage_form, quantity, stockUom, detail.stock_uom, noInstructions]) {
    expect(await reviewRegion.findByText(text)).toBeVisible();
  }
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
