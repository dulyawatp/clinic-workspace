import { createHash, webcrypto } from "node:crypto";
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { ROUTES } from "../../app/routes";
import { LOCALE_KEY } from "../../i18n/locale-storage";
import { server } from "../../test/msw/server";
import { NATIVE_BOOTSTRAP } from "../../test/network-spy";
import { renderWithDataRouter } from "../../test/render";
import { PharmacyReceivePage } from "./PharmacyReceivePage";
import { receiptDraftGuardKeys } from "./receipt-write-intent";

vi.mock("./NativeDeliveryWorkspace", async (importOriginal) => {
  const { NativeDeliveryWorkspace } = await importOriginal<typeof import("./NativeDeliveryWorkspace")>();
  const { useLayoutEffect, useRef } = await import("react");
  function ExactReceipt({ name }: { name: string }) {
    const heading = useRef<HTMLHeadingElement>(null);
    useLayoutEffect(() => { heading.current?.focus(); }, []);
    return <h2 ref={heading} tabIndex={-1}>Delivery receipt {name}</h2>;
  }
  return {
    NativeDeliveryWorkspace: ({ receiptName }: { receiptName?: string }) => receiptName === undefined
      ? <NativeDeliveryWorkspace /> : <ExactReceipt name={receiptName} />,
  };
});


const method = "/api/method/clinic_ui.api.purchase_receipts.";
const path = ROUTES.pharmacyReceive;
const name = "PR-FICTIONAL";
const postedName = "MAT-PRE-2026-00001";
const gauze = { item_code: "GAUZE-BOX", item_name: "Sterile gauze", qty: 3, uom: "Box" };
const summary = {
  name, docstatus: 0, supplier: "Clinic Supply", supplier_name: null, supplier_delivery_note: "DELIVERY-4",
  warehouse: { kind: "single", name: "Main stores" }, posting_date: "2026-11-30",
  currency: "THB", grand_total: 87.39, items: [gauze],
};
const review = {
  name, docstatus: 0, version: "draft-v1", company: "Clinic Co", supplier: summary.supplier,
  supplier_delivery_note: summary.supplier_delivery_note, warehouse: "Main stores",
  item_code: "GAUZE-BOX", stock_uom: "Box", qty: 3, rate: 29.13, currency: "THB",
  net_total: 87.39, grand_total: 87.39, can_submit: true,
};
const posted = { ...review, docstatus: 1, version: "posted-v2", can_submit: false };
const splitReview = {
  ...review, qty: 10, posting_date: "2026-11-30", purchase_order: null, purchase_order_item: null, can_save: true,
  lots: [
    { batch_no: "LOT-A", qty: 6, expiry_date: "2030-03-01" },
    { batch_no: "LOT-B", qty: 4, expiry_date: "2030-04-01" },
  ],
};
const master = "/api/method/clinic_ui.api.receipt_batch_master.";
const lotVersion = "a".repeat(64);
const masterRow = { name: "LOT-A", item: review.item_code, batch_id: "LOT-A", expiry_date: "2030-03-01",
  manufacturing_date: "2029-03-01", disabled: false, version: lotVersion };
const masterPolicy = { name: review.item_code, has_batch_no: true, has_expiry_date: true,
  shelf_life_in_days: 30, naming: "manual", can_create: true };
const reply = (message: unknown) => HttpResponse.json({ message });
const open = (search = "") => renderWithDataRouter(
  [{ path, element: <PharmacyReceivePage /> }, { path: ROUTES.home, element: <h2>Home</h2> }],
  { initialEntries: [path + search], role: "PHA", sessionMode: "live" },
);
const detail = (value = review, state = "available", matches = false) => reply({
  summary: { ...summary, name: value.name, docstatus: value.docstatus }, review: value, review_state: state,
  items: [{ ...gauze, matches_query: matches }],
});
const rowName = (id: string) => new RegExp(` ${id}$`);

function splitHandlers(get: () => typeof splitReview, available: unknown = true, getModified?: () => string) {
  server.use(
    http.post(`${method}receipt_detail`, () => {
      const current = get();
      return reply({ summary: { ...summary, posting_date: current.posting_date, docstatus: current.docstatus }, review: null, review_state: "unsupported",
        items: [{ ...gauze, qty: current.qty, matches_query: true }], lot_review_available: available,
        ...(getModified && current.docstatus === 1 && {
          invoice_source: { receipt: name, receipt_modified: getModified() },
        }),
      });
    }),
    http.post(`${method}lot_status`, async ({ request }) => {
      expect(await request.json()).toEqual({ name });
      return reply(get());
    }),
  );
}

beforeEach(() => {
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  vi.stubGlobal("crypto", webcrypto);
  localStorage.setItem(LOCALE_KEY, "en");
  server.use(http.get(NATIVE_BOOTSTRAP, () => reply({
    mode: "live", sessionEpoch: "fictional-receipts-epoch", csrfToken: "native-csrf",
    user: { id: "fictional-pharmacy", displayName: "Fictional Pharmacy", roles: ["PHA"] },
    eligibleWorkspaces: ["PHA"], capabilities: { "write.stock.receive": "enabled" },
  })));
});

afterEach(() => {
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
  localStorage.clear();
});

it("opens_all_and_refines", async () => {
  const requests: unknown[] = [];
  let unavailable = false;
  let allowFirstPage: () => void = () => {};
  const firstPage = new Promise<void>((resolve) => { allowFirstPage = resolve; });
  server.use(http.post(`${method}list_receipts`, async ({ request }) => {
    const body = await request.json() as { status: string; query: string; offset: number };
    requests.push(body);
    await firstPage;
    if (unavailable) return new HttpResponse(null, { status: 503 });
    return reply(body.status === "all" && !body.query
      ? { rows: [summary], next_offset: null }
      : { rows: [], next_offset: body.status === "all" && body.offset === 0 ? 25 : null });
  }));
  const { router } = open();
  const user = userEvent.setup();
  expect(await screen.findByRole("button", { name: "All receipts" })).toHaveAttribute("aria-pressed", "true");
  expect(screen.getByRole("status")).toHaveTextContent("Loading receipts");
  expect(screen.getByRole("link", { name: "New receipt" })).toHaveAttribute("href", `${path}?view=new`);
  allowFirstPage();
  const search = screen.getByRole("searchbox", { name: "Search item name or code" });
  await screen.findByRole("link", { name: rowName(name) });
  await user.type(search, "Clinic Supply");
  expect(requests).toEqual([{ status: "all", query: "", offset: 0 }]);
  await user.click(screen.getByRole("button", { name: "Search" }));
  expect(await screen.findByText("No matches on this page.")).toBeVisible();
  expect(router.state.location.search).toBe("");
  await user.click(screen.getByRole("button", { name: "Next" }));
  expect(await screen.findByText("No matches on this page.")).toBeVisible();
  expect(screen.getByRole("button", { name: "Next" })).toBeDisabled();
  await user.click(screen.getByRole("button", { name: "Drafts" }));
  expect(await screen.findByText("No receipts match this search.")).toBeVisible();
  await waitFor(() => expect(requests.at(-1)).toEqual({ status: "draft", query: "Clinic Supply", offset: 0 }));
  await user.clear(search);
  await user.click(screen.getByRole("button", { name: "Search" }));
  expect(await screen.findByText("No receipts in this view yet.")).toBeVisible();
  unavailable = true;
  await user.click(screen.getByRole("button", { name: "Posted" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Receipts are unavailable.");
});

it("opens_and_returns_without_writing", async () => {
  const writes = vi.fn();
  const reads: unknown[] = [];
  server.use(
    http.post(`${method}list_receipts`, async ({ request }) => {
      const { offset } = await request.json() as { offset: number };
      return reply(offset === 0 ? { rows: [], next_offset: 25 }
        : { rows: [{ ...summary, name: postedName, docstatus: 1 }], next_offset: null });
    }),
    http.post(`${method}receipt_detail`, async ({ request }) => {
      const body = await request.json() as { name: string };
      reads.push(body);
      return detail(body.name === postedName ? { ...posted, name: postedName } : review, "available", true);
    }),
    http.post(`${method}create_draft`, writes),
    http.post(`${method}submit`, writes),
  );
  const { router } = open();
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "Posted" }));
  await user.type(screen.getByRole("searchbox"), "gauze");
  await user.type(screen.getByRole("textbox", { name: "Supplier name or ID" }), "Clinic");
  await user.click(screen.getByRole("button", { name: "Search" }));
  await user.click(await screen.findByRole("button", { name: "Next" }));
  const row = await screen.findByRole("link", { name: rowName(postedName) });
  await user.click(row);
  expect(await screen.findByRole("heading", { name: "Posted · Read-only" })).toBeVisible();
  expect(router.state.location.search).toBe(`?receipt=${postedName}`);
  expect(screen.queryByRole("button", { name: "Post receipt" })).not.toBeInTheDocument();
  await user.click(screen.getByRole("link", { name: "Back to receipts" }));
  expect(await screen.findByRole("link", { name: rowName(postedName) })).toHaveFocus();
  expect(screen.getByRole("searchbox")).toHaveValue("gauze");
  expect(screen.getByRole("textbox", { name: "Supplier name or ID" })).toHaveValue("Clinic");
  expect(screen.getByRole("button", { name: "Posted" })).toHaveAttribute("aria-pressed", "true");
  expect(screen.getByRole("button", { name: "Previous" })).toBeEnabled();
  await user.click(screen.getByRole("link", { name: rowName(postedName) }));
  await screen.findByRole("heading", { name: "Posted · Read-only" });
  await act(() => router.navigate(-1));
  expect(await screen.findByRole("link", { name: rowName(postedName) })).toHaveFocus();
  expect(reads).toEqual([{ name: postedName, query: "gauze" }, { name: postedName, query: "gauze" }]);
  expect(writes).not.toHaveBeenCalled();
});

it("finds the exact delivery among duplicate-looking results by item and supplier", async () => {
  const searches: unknown[] = [];
  const second = "PR-FICTIONAL-2";
  server.use(http.post(`${method}list_receipts`, async ({ request }) => {
    const body = await request.json();
    searches.push(body);
    return reply({ rows: searches.length === 1 ? [] : [
      { ...summary, supplier_name: "Clinic Supply North" },
      { ...summary, name: second, supplier_name: "Clinic Supply North", supplier_delivery_note: "DELIVERY-9",
        posting_date: "2026-11-29", items: [{ ...gauze, qty: 9 }] },
    ], next_offset: null });
  }));
  const { router } = open();
  const user = userEvent.setup();
  await screen.findByText("No receipts in this view yet.");
  await user.type(screen.getByRole("searchbox"), " sterile ");
  await user.type(screen.getByRole("textbox", { name: "Supplier name or ID" }), " North ");
  await user.click(screen.getByRole("button", { name: "Search" }));
  const results = await screen.findAllByRole("link", { name: /^Clinic Supply North PR-FICTIONAL/ });
  expect(searches.at(-1)).toEqual({ status: "all", query: "sterile", supplier: "North", offset: 0 });
  expect(router.state.location.search).toBe("");
  expect(results[1]).toHaveAttribute("href", `${path}?receipt=${second}`);
  const firstRow = within(screen.getByText("DELIVERY-4").closest("li")!);
  const secondRow = within(screen.getByText("DELIVERY-9").closest("li")!);
  expect(firstRow.getByText("Sterile gauze")).toBeVisible();
  expect(firstRow.getByText("3 Box")).toBeVisible();
  expect(secondRow.getByText("Sterile gauze")).toBeVisible();
  expect(secondRow.getByText("9 Box")).toBeVisible();
  expect(secondRow.getByText("29/11/2026")).toBeVisible();
});

it("keeps supplier-only empty windows navigable without claiming no final matches", async () => {
  server.use(http.post(`${method}list_receipts`, async ({ request }) => {
    const { supplier, offset } = await request.json() as { supplier?: string; offset: number };
    return reply({ rows: [], next_offset: supplier && offset === 0 ? 25 : null });
  }));
  open();
  const user = userEvent.setup();
  await screen.findByText("No receipts in this view yet.");
  await user.type(screen.getByRole("textbox", { name: "Supplier name or ID" }), "North");
  await user.click(screen.getByRole("button", { name: "Search" }));
  expect(await screen.findByText("No matches on this page.")).toBeVisible();
  expect(screen.getByRole("button", { name: "Next" })).toBeEnabled();
  expect(screen.queryByText("No receipts match this search.")).not.toBeInTheDocument();
});

it("keeps every permitted unsupported detail line and highlights only server-selected matches", async () => {
  server.use(http.post(`${method}receipt_detail`, () => reply({
    summary, review: null, review_state: "unsupported", items: [
      { ...gauze, matches_query: true },
      { item_code: "GAUZE-ROLL", item_name: "Rolled gauze", qty: 1.25, uom: "Roll", matches_query: false },
      { item_code: "TAPE", item_name: null, qty: null, uom: null, matches_query: false },
    ],
  })));
  open(`?receipt=${name}`);
  expect(await screen.findByRole("heading", { name: "Draft · Read-only" })).toBeVisible();
  const items = within(screen.getByRole("list", { name: "Receipt items" }));
  expect(within(items.getByRole("mark")).getByText("Sterile gauze")).toBeVisible();
  expect(items.getByRole("mark")).toHaveTextContent("GAUZE-BOX");
  expect(items.getByText("Rolled gauze").closest("mark")).toBeNull();
  expect(items.getByText("1.25 Roll")).toBeVisible();
  expect(items.getByText("TAPE")).toBeVisible();
  expect(items.getAllByRole("listitem")).toHaveLength(3);
  expect(screen.queryByRole("button", { name: "Post receipt" })).not.toBeInTheDocument();
});

it("opens the exact hinted delivery receipt by keyboard and preserves Back to receipts focus", async () => {
  const user = userEvent.setup();
  server.use(
    http.post(`${method}list_receipts`, () => reply({ rows: [summary], next_offset: null })),
    http.post(`${method}receipt_detail`, () => reply({
      summary, review: null, review_state: "unsupported", items: [{ ...gauze, matches_query: false }],
      delivery_review_available: true,
    })),
  );
  open();
  const row = await screen.findByRole("link", { name: rowName(name) });
  await user.click(row);
  const heading = await screen.findByRole("heading", { name: "Draft · Read-only" });
  expect(heading).toHaveFocus();
  expect(screen.queryByRole("heading", { name: `Delivery receipt ${name}` })).not.toBeInTheDocument();
  await user.tab();
  expect(screen.getByRole("button", { name: "Open delivery receipt" })).toHaveFocus();
  await user.keyboard("{Enter}");
  expect(await screen.findByRole("heading", { name: `Delivery receipt ${name}` })).toHaveFocus();
  await user.click(screen.getByRole("link", { name: "Back to receipts" }));
  expect(await screen.findByRole("link", { name: rowName(name) })).toHaveFocus();
});

it.each([undefined, false, "true", 1])("does not offer the delivery handoff for hint %s", async (hint) => {
  server.use(http.post(`${method}receipt_detail`, () => reply({
    summary, review: null, review_state: "unsupported", items: [{ ...gauze, matches_query: false }],
    ...(hint === undefined ? {} : { delivery_review_available: hint }),
  })));
  open(`?receipt=${name}`);
  expect(await screen.findByRole("heading", { name: "Draft · Read-only" })).toHaveFocus();
  expect(screen.getByText("Sterile gauze")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Open delivery receipt" })).not.toBeInTheDocument();
});

it("highlights the permitted identity once in a reopened draft, before its guarded action", async () => {
  server.use(
    http.post(`${method}list_receipts`, () => reply({ rows: [summary], next_offset: null })),
    http.post(`${method}receipt_detail`, () => detail(review, "available", true)),
  );
  open();
  const user = userEvent.setup();
  await user.type(await screen.findByRole("searchbox"), "sterile");
  await user.click(screen.getByRole("button", { name: "Search" }));
  await user.click(await screen.findByRole("link", { name: rowName(name) }));
  const action = await screen.findByRole("button", { name: "Post receipt" });
  const match = screen.getByRole("mark");
  expect(match).toHaveTextContent("Sterile gauze");
  expect(match).toHaveTextContent("GAUZE-BOX");
  expect(screen.getAllByText("GAUZE-BOX")).toHaveLength(1);
  expect(match.compareDocumentPosition(action) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
});

it("rejects malformed list item and detail-match projections", async () => {
  server.use(
    http.post(`${method}list_receipts`, () => reply({
      rows: [{ ...summary, items: [{ ...gauze, qty: "3" }] }], next_offset: null,
    })),
    http.post(`${method}receipt_detail`, () => reply({
      summary, review: null, review_state: "unsupported", items: [{ ...gauze, matches_query: "yes" }],
    })),
  );
  const { router } = open();
  expect(await screen.findByRole("alert")).toHaveTextContent("Receipts are unavailable.");
  await act(() => router.navigate(`${path}?receipt=${name}`));
  expect(await screen.findByRole("alert")).toHaveTextContent("This receipt is unavailable.");
});

it("does not substitute another receipt for a mismatched exact link", async () => {
  server.use(http.post(`${method}receipt_detail`, () => detail()));
  open("?receipt=PR-MISSING");
  expect(await screen.findByRole("alert")).toHaveTextContent("This receipt is unavailable.");
  expect(screen.queryByText(name)).not.toBeInTheDocument();
});

it("changes 6 + 4 to 7 + 3 and reopens the same native draft without posting", async () => {
  let current = splitReview;
  const writes = vi.fn();
  splitHandlers(() => current);
  server.use(http.post(`${method}save_lot_draft`, async ({ request }) => {
    const body = await request.json();
    writes(body);
    current = { ...current, version: "draft-v2", lots: [
      { ...current.lots[0]!, qty: 7 }, { ...current.lots[1]!, qty: 3 },
    ] };
    return reply(current);
  }));
  const { router } = open(`?receipt=${name}`);
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "Edit lots" }));
  const quantities = screen.getAllByRole("spinbutton");
  await user.clear(quantities[0]!);
  await user.type(quantities[0]!, "7");
  expect(screen.getByRole("button", { name: "Save draft" })).toBeDisabled();
  await user.clear(quantities[1]!);
  await user.type(quantities[1]!, "3");
  expect(screen.queryByRole("button", { name: "Post receipt" })).not.toBeInTheDocument();
  expect(writes).not.toHaveBeenCalled();
  await user.click(screen.getByRole("button", { name: "Save draft" }));
  await screen.findByText("7 Box");
  expect(writes).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({
    name, version: "draft-v1", qty: 10, lots: [{ batch_no: "LOT-A", qty: 7 }, { batch_no: "LOT-B", qty: 3 }],
  }));
  await act(() => router.navigate(path));
  await act(() => router.navigate(`${path}?receipt=${name}`));
  expect(await screen.findByText("7 Box")).toBeVisible();
  expect(screen.getByText("3 Box")).toBeVisible();
  expect(screen.getByText(name, { selector: "bdi" })).toBeVisible();
});

it("does not edit a legacy lot draft while a competing delivery writer holds the canonical lock", async () => {
  const request = vi.fn(async (_name: string, _options: LockOptions, callback: (lock: null) => Promise<unknown>) =>
    callback(null));
  vi.stubGlobal("navigator", new Proxy(navigator, {
    get: (target, key) => key === "locks" ? { request } : Reflect.get(target, key, target),
  }));
  splitHandlers(() => splitReview);
  const saves = vi.fn(() => reply(splitReview));
  server.use(http.post(`${method}save_lot_draft`, saves));
  open(`?receipt=${name}`);
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "Edit lots" }));
  const quantities = screen.getAllByRole("spinbutton");
  await user.clear(quantities[0]!);
  await user.type(quantities[0]!, "7");
  await user.clear(quantities[1]!);
  await user.type(quantities[1]!, "3");
  await user.click(screen.getByRole("button", { name: "Save draft" }));
  await screen.findByText(/saved draft couldn’t be confirmed/i);
  expect(request).toHaveBeenCalledWith(receiptDraftGuardKeys(splitReview)[0],
    expect.objectContaining({ mode: "exclusive" }), expect.any(Function));
  expect(saves).not.toHaveBeenCalled();
});

it("blocks empty and partial working copies, then checks exact receipt after a lost edit response", async () => {
  let current = splitReview;
  const writes = vi.fn();
  const deletes = vi.fn();
  splitHandlers(() => current);
  server.use(
    http.post(`${master}delete_lot`, () => { deletes(); return reply({ deleted: true, name: "LOT-A" }); }),
    http.post(`${method}save_lot_draft`, async ({ request }) => {
      writes(await request.json());
      current = { ...current, version: "draft-v2", qty: 6, lots: [current.lots[0]!] };
      return HttpResponse.error();
    }),
  );
  open(`?receipt=${name}`);
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "Edit lots" }));
  await user.click(screen.getAllByRole("button", { name: "Remove from receipt" })[1]!);
  expect(screen.getByText("4 Box still to assign")).toBeVisible();
  expect(screen.getByRole("button", { name: "Save draft" })).toBeDisabled();
  await user.click(screen.getByRole("button", { name: "Remove from receipt" }));
  expect(screen.getByText("0 of 10 Box assigned")).toBeVisible();
  expect(screen.getByRole("button", { name: "Save draft" })).toBeDisabled();
  expect(screen.queryByRole("button", { name: /change received quantity to/i })).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Undo" }));
  await user.click(screen.getByRole("button", { name: "Change received quantity to 6 Box" }));
  await user.click(screen.getByRole("button", { name: "Confirm quantity change" }));
  await user.click(screen.getByRole("button", { name: "Save draft" }));
  await user.click(await screen.findByRole("button", { name: "Check saved draft" }));
  expect(await screen.findByRole("button", { name: "Edit lots" })).toBeVisible();
  expect(screen.getByText("6 of 6 Box assigned")).toBeVisible();
  expect(deletes).not.toHaveBeenCalled();
  expect(writes).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ name, qty: 6, lots: [{ batch_no: "LOT-A", qty: 6 }] }));
});

it("blocks stale edits until a fresh exact-ID read and never resends the mutation", async () => {
  let current = splitReview;
  const writes = vi.fn();
  splitHandlers(() => current);
  server.use(http.post(`${method}save_lot_draft`, () => {
    writes();
    current = { ...current, version: "draft-other" };
    return HttpResponse.json({ code: "STALE_VERSION" }, { status: 409 });
  }));
  open(`?receipt=${name}`);
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "Edit lots" }));
  await user.click(screen.getAllByRole("button", { name: "Remove from receipt" })[1]!);
  await user.click(screen.getByRole("button", { name: "Change received quantity to 6 Box" }));
  await user.click(screen.getByRole("button", { name: "Confirm quantity change" }));
  await user.click(screen.getByRole("button", { name: "Save draft" }));
  const reload = await screen.findByRole("button", { name: "Reload saved receipt" });
  expect(screen.getByRole("alert")).toHaveTextContent("This receipt changed");
  expect(screen.queryByRole("button", { name: "Post receipt" })).not.toBeInTheDocument();
  expect(screen.getByText("6 of 6 Box assigned")).toBeVisible();
  await user.click(reload);
  expect(await screen.findByText("10 of 10 Box assigned")).toBeVisible();
  expect(writes).toHaveBeenCalledTimes(1);
});

it.each([false, "true"])("does not infer lot review availability from %s", async (available) => {
  splitHandlers(() => splitReview, available);
  const status = vi.fn();
  server.use(http.post(`${method}lot_status`, () => { status(); return reply(splitReview); }));
  open(`?receipt=${name}`);
  await screen.findByText(/outside Clinic’s posting workflow/);
  expect(screen.queryByRole("button", { name: "Edit lots" })).not.toBeInTheDocument();
  expect(status).not.toHaveBeenCalled();
});

it("keeps posted lot receipts read-only", async () => {
  splitHandlers(() => ({ ...splitReview, docstatus: 1, can_save: false, can_submit: false }));
  open(`?receipt=${name}`);
  expect(await screen.findByRole("heading", { name: "Posted · Read-only" })).toBeVisible();
  expect(screen.getByText("10 of 10 Box assigned")).toBeVisible();
  for (const action of ["Edit lots", "Add lot", "Post receipt", "Delete lot record"]) {
    expect(screen.queryByRole("button", { name: action })).not.toBeInTheDocument();
  }
});

it("does not mount lot editing for an incomplete PO-linked snapshot", async () => {
  splitHandlers(() => splitReview);
  server.use(http.post(`${method}lot_status`, () =>
    reply({ ...splitReview, purchase_order: "PO-SYNTHETIC", purchase_order_item: "PO-LINE-SYNTHETIC" })));
  open(`?receipt=${name}`);
  expect(await screen.findByRole("alert")).toHaveTextContent(/lot assignments aren’t available/i);
  expect(screen.queryByRole("button", { name: "Edit lots" })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Post receipt" })).not.toBeInTheDocument();
});

it("labels a linked draft editable when native review permits corrective edits but not posting", async () => {
  const persisted = {
    ...splitReview, purchase_order: "PO-SYNTHETIC", purchase_order_item: "PO-LINE-2", po_modified: "po-reduced",
    can_save: true, can_submit: false,
  };
  splitHandlers(() => splitReview);
  server.use(http.post(`${method}lot_status`, () => reply(persisted)));
  open(`?receipt=${name}`);
  const user = userEvent.setup();
  expect(await screen.findByRole("heading", { name: "Draft · Editable" })).toBeVisible();
  expect(screen.queryByRole("heading", { name: "Draft · Read-only" })).not.toBeInTheDocument();
  await user.click(await screen.findByRole("button", { name: "Edit lots" }));
  expect(screen.getByRole("button", { name: "Save draft" })).toBeDisabled();
  expect(screen.queryByRole("button", { name: "Review posting" })).not.toBeInTheDocument();
});

it("shows the approved Thai allowance message when posting a reopened PO lot draft", async () => {
  localStorage.setItem(LOCALE_KEY, "th");
  splitHandlers(() => splitReview);
  const posts = vi.fn();
  server.use(
    http.post(`${method}lot_status`, () => reply({
      ...splitReview, purchase_order: "PO-SYNTHETIC", purchase_order_item: "PO-LINE-2", po_modified: "po-v1",
    })),
    http.post(`${method}submit_lot_draft`, async ({ request }) => {
      posts(await request.json());
      return HttpResponse.json({ code: "OVER_RECEIPT_ALLOWANCE" }, { status: 417 });
    }),
  );
  open(`?receipt=${name}`);
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "ตรวจทานเพื่อยืนยันใบรับ" }));
  await user.click(screen.getByRole("button", { name: "ยืนยันใบรับและรับเข้าสต็อก" }));
  expect((await screen.findByRole("alert")).textContent).toBe("จำนวนรับสินค้าเกินเกณฑ์ที่ ERPNext อนุญาต");
  expect(posts).toHaveBeenCalledExactlyOnceWith({ name, version: splitReview.version });
  expect(screen.queryByRole("button", { name: "ยืนยันใบรับและรับเข้าสต็อก" })).not.toBeInTheDocument();
});

it("edits the exact PO child, then requires fresh review when the revision is stale or access is revoked", async () => {
  const persisted = { ...splitReview, purchase_order: "PO-SYNTHETIC", purchase_order_item: "PO-LINE-2", po_modified: "po-v1" };
  const writes = vi.fn();
  splitHandlers(() => splitReview);
  let revoked = false;
  server.use(
    http.post(`${method}lot_status`, () => revoked
      ? HttpResponse.json({ code: "PERMISSION_DENIED" }, { status: 403 }) : reply(persisted)),
    http.post(`${method}save_lot_draft`, async ({ request }) => {
      writes(await request.json());
      return HttpResponse.json({ code: "STALE_VERSION" }, { status: 409 });
    }),
  );
  open(`?receipt=${name}`);
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "Edit lots" }));
  expect(screen.getByText(persisted.purchase_order_item)).toBeVisible();
  const quantities = screen.getAllByRole("spinbutton");
  const [first, second] = quantities;
  if (!first || !second) throw new Error("Expected both lot quantities");
  await user.clear(first);
  await user.type(first, "5");
  expect(screen.getByRole("button", { name: "Save draft" })).toBeDisabled();
  await user.clear(second);
  await user.type(second, "5");
  await user.click(screen.getByRole("button", { name: "Save draft" }));
  expect(await screen.findByRole("alert")).toHaveTextContent(/changed/i);
  expect(writes).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({
    name, version: persisted.version, purchase_order: persisted.purchase_order,
    purchase_order_item: persisted.purchase_order_item, po_modified: persisted.po_modified,
    lots: [{ batch_no: "LOT-A", qty: 5 }, { batch_no: "LOT-B", qty: 5 }],
  }));
  revoked = true;
  await user.click(screen.getByRole("button", { name: "Reload saved receipt" }));
  expect(await screen.findByRole("alert")).toHaveTextContent(/lot assignments aren’t available/i);
  expect(screen.queryByText(persisted.purchase_order_item)).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Review posting" })).not.toBeInTheDocument();
  expect(writes).toHaveBeenCalledTimes(1);
});

it.each([
  [{ code: "OPERATION_CONFLICT" }, /may be linked to another record/],
  [{ code: "STALE_VERSION" }, /lot record changed/],
  [{ message: { code: "OPERATION_CONFLICT" } }, /may be linked to another record/],
  [{ message: "old untyped conflict" }, /open its details again to check what changed/i],
])("opens separate Batch details and resolves exact delete denial (%j)", async (response, outcome) => {
  splitHandlers(() => splitReview);
  const deletes = vi.fn();
  server.use(
    http.post(`${method}lot_options`, () => reply({ item_code: review.item_code, stock_uom: "Box",
      lots: [{ name: "LOT-A", expiry_date: "2030-03-01" }], has_more: false })),
    http.post(`${master}lots`, () => reply({ item: { ...masterPolicy, can_create: false,
      has_expiry_date: null, shelf_life_in_days: null }, rows: [], next_offset: null })),
    http.post(`${master}lot_detail`, () => reply({ batch: masterRow, version: lotVersion, can_delete: true })),
    http.post(`${master}delete_lot`, async ({ request }) => {
      deletes(await request.json());
      return HttpResponse.json(response, { status: 409 });
    }),
  );
  open(`?receipt=${name}`);
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "Edit lots" }));
  await user.click(screen.getByRole("button", { name: "Add lot" }));
  await user.click(await screen.findByRole("button", { name: "Lot record details for LOT-A" }));
  await user.click(await screen.findByRole("button", { name: "Delete lot record" }));
  expect(screen.getByText(/Delete lot LOT-A for item GAUZE-BOX/)).toBeVisible();
  await user.click(screen.getAllByRole("button", { name: "Cancel" })[0]!);
  expect(deletes).not.toHaveBeenCalled();
  await user.click(screen.getByRole("button", { name: "Delete lot record" }));
  await user.click(screen.getByRole("button", { name: "Confirm lot record deletion" }));
  expect(await screen.findByText(outcome)).toBeVisible();
  expect(deletes).toHaveBeenCalledExactlyOnceWith({ name: "LOT-A", item: review.item_code, version: lotVersion });
  expect(screen.getByText("10 of 10 Box assigned")).toBeVisible();
});

it("checks native date policy and does not overwrite a lot with a different expiry", async () => {
  splitHandlers(() => splitReview);
  const creates = vi.fn();
  server.use(
    http.post(`${method}lot_options`, () => reply({ item_code: review.item_code, stock_uom: "Box",
      lots: [{ name: "LOT-A", expiry_date: "2030-03-01" }], has_more: false })),
    http.post(`${master}lots`, () => reply({ item: masterPolicy, rows: [masterRow], next_offset: null })),
    http.post(`${master}create_lot`, () => { creates(); return reply(null); }),
  );
  open(`?receipt=${name}`);
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "Edit lots" }));
  await user.click(screen.getByRole("button", { name: "Add lot" }));
  await user.click(await screen.findByRole("button", { name: "Create lot" }));
  await user.type(await screen.findByLabelText("Lot ID"), "LOT-A");
  expect(screen.getByLabelText("Manufacture date")).not.toBeRequired();
  fireEvent.change(screen.getByLabelText("Manufacture date"), { target: { value: "2029-03-01" } });
  fireEvent.change(screen.getByLabelText("Expiry date"), { target: { value: "2030-03-02" } });
  await user.click(screen.getByRole("button", { name: "Create and use lot" }));
  expect(await screen.findByText(/already has a different expiry/)).toBeVisible();
  expect(creates).not.toHaveBeenCalled();
  expect(screen.getByText("Expiry: 2030-03-01")).toBeInTheDocument();
});

it("never enables Batch creation on masked policy or describes hidden expiry as absent", async () => {
  splitHandlers(() => splitReview);
  server.use(
    http.post(`${method}lot_options`, () => reply({ item_code: review.item_code, stock_uom: "Box",
      lots: [{ name: "LOT-RESTRICTED", expiry_date: null }], has_more: false })),
    http.post(`${master}lots`, () => reply({ item: { ...masterPolicy, has_expiry_date: null },
      rows: [], next_offset: null })),
  );
  open(`?receipt=${name}`);
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "Edit lots" }));
  await user.click(screen.getByRole("button", { name: "Add lot" }));
  expect(await screen.findByRole("button", { name: /LOT-RESTRICTED.*Expiry unavailable/ })).toBeEnabled();
  expect(screen.queryByRole("button", { name: "Create lot" })).not.toBeInTheDocument();
});

it.each(["has_more", "may_have_more"])("keeps an empty bounded lookup truthful and finds an exact permitted lot (%s)", async (hint) => {
  splitHandlers(() => splitReview);
  const lookups = vi.fn();
  server.use(
    http.post(`${master}lots`, () => reply({ item: { ...masterPolicy, can_create: false }, rows: [], next_offset: null })),
    http.post(`${method}lot_options`, async ({ request }) => {
      expect(new URL(request.url).search).toBe("");
      const input = await request.json() as { query?: string; exact?: boolean };
      lookups(input);
      return reply({ item_code: review.item_code, stock_uom: "Box", has_more: false,
        ...(input.exact ? { lots: [{ name: "LOT-BEYOND-WINDOW", expiry_date: null }] } : { lots: [], [hint]: true }) });
    }),
  );
  open(`?receipt=${name}`);
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "Edit lots" }));
  await user.click(screen.getByRole("button", { name: "Add lot" }));
  expect(await screen.findByText(/enter the full lot ID/i)).toBeVisible();
  expect(screen.queryByText(/no matching lots available/i)).not.toBeInTheDocument();
  await user.type(screen.getByRole("searchbox"), "LOT-BEYOND-WINDOW{Enter}");
  expect(await screen.findByRole("button", { name: /LOT-BEYOND-WINDOW.*Expiry unavailable/ })).toBeVisible();
  expect(lookups).toHaveBeenLastCalledWith({ item_code: review.item_code, query: "LOT-BEYOND-WINDOW", exact: true });
});

it("survives unknown Batch deletion across reopen and only reads on an explicit check", async () => {
  splitHandlers(() => splitReview);
  const details = vi.fn();
  const deletes = vi.fn();
  let hidden = false;
  server.use(
    http.post(`${method}lot_options`, () => reply({ item_code: review.item_code, stock_uom: "Box",
      lots: [{ name: "LOT-A", expiry_date: "2030-03-01" }], has_more: false })),
    http.post(`${master}lots`, () => reply({ item: { ...masterPolicy, can_create: false }, rows: [], next_offset: null })),
    http.post(`${master}lot_detail`, async ({ request }) => {
      details(await request.json());
      return hidden ? HttpResponse.json({ code: "FORBIDDEN" }, { status: 403 }) :
        reply({ batch: masterRow, version: lotVersion, can_delete: true });
    }),
    http.post(`${master}delete_lot`, () => { deletes(); return HttpResponse.error(); }),
  );
  const { router } = open(`?receipt=${name}`);
  const user = userEvent.setup();
  const openDetails = async () => {
    await user.click(await screen.findByRole("button", { name: "Edit lots" }));
    await user.click(screen.getByRole("button", { name: "Add lot" }));
    await user.click(await screen.findByRole("button", { name: "Lot record details for LOT-A" }));
  };
  await openDetails();
  await user.click(await screen.findByRole("button", { name: "Delete lot record" }));
  await user.click(screen.getByRole("button", { name: "Confirm lot record deletion" }));
  await screen.findByRole("button", { name: "Check lot record" });
  const guard = Object.keys(localStorage).find((key) => key.startsWith("clinic.receipt.batch.delete."));
  expect(guard).toMatch(/^clinic\.receipt\.batch\.delete\.[a-f0-9]{64}$/);
  await act(() => router.navigate(path));
  await act(() => router.navigate(`${path}?receipt=${name}`));
  await openDetails();
  const check = await screen.findByRole("button", { name: "Check lot record" });
  expect(screen.queryByRole("button", { name: "Delete lot record" })).not.toBeInTheDocument();
  expect(details).toHaveBeenCalledExactlyOnceWith({ name: "LOT-A" });
  hidden = true;
  await user.click(check);
  expect(await screen.findByText(/doesn’t confirm deletion/i)).toBeVisible();
  expect(details).toHaveBeenCalledTimes(2);
  expect(deletes).toHaveBeenCalledTimes(1);
  expect(localStorage.getItem(guard!)).toBe("1");
});

it.each(["lost", "duplicate", "confirmed", "signed native dates"] as const)("checks exact batch eligibility after %s create, never silently replays", async (outcome) => {
  splitHandlers(() => splitReview);
  const exact = vi.fn();
  const saves = vi.fn();
  const details = vi.fn();
  const creates = vi.fn();
  const lotId = outcome === "confirmed" ? "ล็อต-ย้ำ" : "LOT-NEW";
  const batch = { ...masterRow, name: lotId, batch_id: lotId, expiry_date: "2030-07-01", disabled: null };
  let exists = false;
  server.use(
    http.post(`${method}lot_options`, async ({ request }) => {
      const input = await request.json() as { item_code: string; query?: string; exact?: boolean };
      if (input.exact) exact(input);
      return reply({ item_code: review.item_code, stock_uom: "Box",
        lots: exists ? [{ name: lotId, expiry_date: "2030-07-01" }] : [], has_more: false });
    }),
    http.post(`${master}lots`, () => reply({
      item: { ...masterPolicy, shelf_life_in_days: outcome === "signed native dates" ? -30 : 0 }, rows: [], next_offset: null,
    })),
    http.post(`${master}create_lot`, async ({ request }) => {
      creates(await request.json());
      exists = true;
      return outcome === "lost" ? HttpResponse.error() :
        outcome === "duplicate" ? HttpResponse.json({ code: "OPERATION_CONFLICT" }, { status: 409 }) :
          reply({ batch, version: lotVersion, can_delete: false });
    }),
    http.post(`${master}lot_detail`, async ({ request }) => {
      details(await request.json());
      return reply({ batch, version: lotVersion, can_delete: false });
    }),
    http.post(`${method}save_lot_draft`, () => { saves(); return reply(splitReview); }),
  );
  open(`?receipt=${name}`);
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "Edit lots" }));
  await user.click(screen.getAllByRole("button", { name: "Remove from receipt" })[1]!);
  await user.click(screen.getByRole("button", { name: "Add lot" }));
  await user.click(await screen.findByRole("button", { name: "Create lot" }));
  await user.type(screen.getByLabelText("Lot ID"), `${lotId}\u200b`);
  if (outcome === "signed native dates") {
    expect(screen.getByLabelText("Manufacture date")).not.toBeRequired();
    expect(screen.getByLabelText("Expiry date")).not.toBeRequired();
  } else {
    expect(screen.getByLabelText("Expiry date")).toBeRequired();
    fireEvent.change(screen.getByLabelText("Expiry date"), { target: { value: "2030-07-01" } });
  }
  await user.click(screen.getByRole("button", { name: "Create and use lot" }));
  expect(await screen.findByText(/This lot couldn’t be created. Check the lot ID and dates./)).toBeVisible();
  expect(creates).not.toHaveBeenCalled();
  expect(exact).not.toHaveBeenCalled();
  await user.clear(screen.getByLabelText("Lot ID"));
  await user.type(screen.getByLabelText("Lot ID"), lotId);
  await user.click(screen.getByRole("button", { name: "Create and use lot" }));
  if (outcome === "lost" || outcome === "duplicate") {
    const check = await screen.findByRole("button", { name: "Check lot record" });
    expect(details).not.toHaveBeenCalled();
    await user.click(check);
    const use = await screen.findByRole("button", { name: "Use existing lot" });
    expect(screen.getByText(new RegExp(`Found lot ${lotId}`))).toBeVisible();
    expect(screen.getByRole("button", { name: "Save draft" })).toBeDisabled();
    await user.click(use);
    expect(details).toHaveBeenCalledExactlyOnceWith({ name: lotId });
  } else {
    expect(details).not.toHaveBeenCalled();
  }
  await waitFor(() => expect(screen.getByRole("button", { name: "Save draft" })).toBeEnabled());
  expect(exact).toHaveBeenCalledTimes(2);
  expect(exact).toHaveBeenLastCalledWith({ item_code: review.item_code, query: lotId, exact: true });
  expect(creates).toHaveBeenCalledExactlyOnceWith({
    item: review.item_code, batch_id: lotId, ...(outcome !== "signed native dates" && { expiry_date: "2030-07-01" }),
  });
  expect(saves).not.toHaveBeenCalled();
});

it.each(["lost", "already posted"])("never replays a %s lot post and checks the exact saved allocations", async (outcome) => {
  let current = splitReview;
  let modified = "2026-12-07 10:00:00.123456";
  splitHandlers(() => current, true, () => modified);
  const submits = vi.fn();
  const preview = vi.fn();
  server.use(
    http.post(`${method}submit_lot_draft`, async ({ request }) => {
      submits(await request.json());
      current = { ...current, docstatus: 1, can_save: false, can_submit: false, version: "posted-v2" };
      return outcome === "lost" ? HttpResponse.error() :
        HttpResponse.json({ code: "STALE_VERSION" }, { status: 409 });
    }),
    http.post(`${invoiceMethod}preview`, async ({ request }) => {
      preview(await request.json());
      return reply(null);
    }),
  );
  const { router } = open(`?receipt=${name}`);
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "Post receipt" }));
  await screen.findByRole("button", { name: "Check receipt status" });
  expect(screen.queryByRole("button", { name: "Edit lots" })).not.toBeInTheDocument();
  const postKey = guard("post", [name]);
  const marker = localStorage.getItem(postKey);
  expect(marker).toMatch(/^lot-post(?:-409)?-v1:[a-f0-9]{64}:[a-f0-9]{64}$/);
  current = { ...current, lots: [{ ...current.lots[0]!, qty: 7 }, { ...current.lots[1]!, qty: 3 }] };
  await act(() => router.navigate(path));
  await act(() => router.navigate(`${path}?receipt=${name}`));
  expect(await screen.findByText(/earlier posting attempt hasn’t been verified/)).toBeVisible();
  expect(screen.queryByRole("region", invoicePanel)).not.toBeInTheDocument();
  const check = screen.getByRole("button", { name: "Check receipt status" });
  await user.click(check);
  expect(await screen.findByRole("alert")).toHaveTextContent(/posting couldn’t be confirmed/i);
  expect(localStorage.getItem(postKey)).toBe(marker);
  expect(screen.queryByRole("button", { name: "Post receipt" })).not.toBeInTheDocument();
  expect(screen.queryByRole("region", invoicePanel)).not.toBeInTheDocument();
  current = { ...current, lots: splitReview.lots };
  modified = "2026-12-07 10:00:01.123456";
  await user.click(check);
  const panel = within(await screen.findByRole("region", invoicePanel));
  expect(localStorage.getItem(postKey)).toBeNull();
  expect(screen.getByRole("heading", { name: "Posted · Read-only" })).toBeVisible();
  expect(submits).toHaveBeenCalledExactlyOnceWith({ name, version: splitReview.version });
  await user.click(panel.getByRole("button", { name: "Preview supplier invoice" }));
  await waitFor(() => expect(preview).toHaveBeenCalledExactlyOnceWith({ receipt: name, receipt_modified: modified }));
});

it.each([
  ["OPERATION_CONFLICT", 10],
  ["STALE_VERSION", 8],
] as const)("requires exact check and explicit fresh review after %s without resubmitting", async (code, qty) => {
  let current = splitReview;
  splitHandlers(() => current);
  const submits = vi.fn();
  server.use(http.post(`${method}submit_lot_draft`, async ({ request }) => {
    submits(await request.json());
    current = { ...current, qty, version: "later-opaque-signed-version",
      lots: qty === 10 ? splitReview.lots : [{ ...current.lots[0]!, qty: 5 }, { ...current.lots[1]!, qty: 3 }] };
    return HttpResponse.json({ code }, { status: 409 });
  }));
  open(`?receipt=${name}`);
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "Post receipt" }));
  const check = await screen.findByRole("button", { name: "Check receipt status" });
  expect(screen.queryByRole("button", { name: "Post receipt" })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Review current draft" })).not.toBeInTheDocument();
  await user.click(check);
  const rereview = await screen.findByRole("button", { name: "Review current draft" });
  expect(screen.getByText(`${qty} of ${qty} Box assigned`)).toBeVisible();
  if (qty === 8) expect(screen.getByText("5 Box")).toBeVisible();
  expect(screen.queryByRole("button", { name: "Edit lots" })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Post receipt" })).not.toBeInTheDocument();
  expect(localStorage.getItem(guard("post", [name]))).toMatch(/^lot-post-409-v1:/);
  await user.click(rereview);
  expect(await screen.findByRole("button", { name: "Edit lots" })).toBeVisible();
  expect(screen.getByRole("button", { name: "Post receipt" })).toBeVisible();
  expect(localStorage.getItem(guard("post", [name]))).toBeNull();
  expect(submits).toHaveBeenCalledExactlyOnceWith({ name, version: splitReview.version });
});

it("does not unlock an authorized draft after an unknown network response", async () => {
  splitHandlers(() => splitReview);
  const submits = vi.fn();
  server.use(http.post(`${method}submit_lot_draft`, () => { submits(); return HttpResponse.error(); }));
  open(`?receipt=${name}`);
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "Post receipt" }));
  await user.click(await screen.findByRole("button", { name: "Check receipt status" }));
  expect(await screen.findByRole("alert")).toHaveTextContent(/posting couldn’t be confirmed/i);
  expect(screen.queryByRole("button", { name: "Review current draft" })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Edit lots" })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Post receipt" })).not.toBeInTheDocument();
  expect(localStorage.getItem(guard("post", [name]))).toMatch(/^lot-post-v1:/);
  expect(submits).toHaveBeenCalledTimes(1);
});

it("keeps the current item identity after reviewing a draft changed during a posting conflict", async () => {
  let current = splitReview;
  splitHandlers(() => current);
  server.use(http.post(`${method}submit_lot_draft`, () => {
    current = { ...current, item_code: "CURRENT-ITEM", version: "current-draft" };
    return HttpResponse.json({ code: "STALE_VERSION" }, { status: 409 });
  }));
  open(`?receipt=${name}`);
  const user = userEvent.setup();
  expect(await screen.findByText("Sterile gauze")).toBeVisible();
  await user.click(screen.getByRole("button", { name: "Post receipt" }));
  await user.click(await screen.findByRole("button", { name: "Check receipt status" }));
  await user.click(await screen.findByRole("button", { name: "Review current draft" }));
  expect(screen.getByText("CURRENT-ITEM")).toBeVisible();
  expect(screen.queryByText("Sterile gauze")).not.toBeInTheDocument();
});

function guard(kind: string, parts: string[]) {
  let hash = 0xcbf29ce484222325n;
  for (const char of JSON.stringify(parts.map((part) => part.toUpperCase()))) {
    hash = BigInt.asUintN(64, (hash ^ BigInt(char.codePointAt(0)!)) * 0x100000001b3n);
  }
  return `clinic.receipt.${kind}.${hash.toString(16)}`;
}

it("resumed_review_preserves_guards", async () => {
  const delivery = [review.company, review.supplier, review.supplier_delivery_note];
  const draftKey = guard("draft", delivery);
  const postKey = guard("post", [name]);
  localStorage.setItem(draftKey, "intent-v1:mismatched");
  localStorage.setItem(postKey, "1");
  let status = review;
  server.use(
    http.post(`${method}receipt_detail`, () => detail()),
    http.post(`${method}status`, async ({ request }) => {
      const body = await request.json() as { name?: string };
      return reply(body.name ? status : review);
    }),
  );
  open(`?receipt=${name}`);
  const user = userEvent.setup();
  expect(await screen.findByRole("heading", { name: "Posting unconfirmed" })).toBeVisible();
  expect(screen.queryByText(/stock unchanged|hasn’t added stock/i)).not.toBeInTheDocument();
  for (const fact of ["Quantity", "Warehouse", "Unit purchase cost", "Receipt total"]) {
    expect(screen.getByText(fact, { selector: "dt" })).toBeVisible();
  }
  const recheck = await screen.findByRole("button", { name: "Check saved draft" });
  expect(screen.queryByRole("button", { name: "Post receipt" })).not.toBeInTheDocument();
  expect(localStorage.getItem(draftKey)).toBe("intent-v1:mismatched");
  const fingerprint = createHash("sha256").update(JSON.stringify([
    ...delivery, review.item_code, review.stock_uom, review.warehouse, review.currency, review.qty, review.rate,
  ])).digest("hex");
  localStorage.setItem(draftKey, `intent-v1:${fingerprint}`);
  await user.click(recheck);
  await waitFor(() => expect(localStorage.getItem(draftKey)).toBeNull());
  const check = await screen.findByRole("button", { name: "Check receipt status" });
  await waitFor(() => expect(check).toBeEnabled());
  status = { ...posted, name: "PR-WRONG" };
  await user.click(check);
  await screen.findByRole("alert");
  expect(localStorage.getItem(postKey)).toBe("1");
  expect(screen.queryByRole("button", { name: "Post receipt" })).not.toBeInTheDocument();
  status = posted;
  await user.click(check);
  expect(await screen.findByRole("heading", { name: "Posted · Read-only" })).toBeVisible();
  expect(screen.getByText(name, { selector: "bdi" })).toBeVisible();
  expect(localStorage.getItem(postKey)).toBeNull();
});

it.each(["stale", "unsupported"])("does not enable posting on %s review disposition", async (state) => {
  server.use(http.post(`${method}receipt_detail`, () => detail(review, state)));
  open(`?receipt=${name}`);
  expect(await screen.findByRole("heading", {
    name: state === "stale" ? "Draft · Stock unchanged" : "Draft · Read-only",
  })).toBeVisible();
  expect(screen.queryByRole("button", { name: "Post receipt" })).not.toBeInTheDocument();
});

it.each(["lost", "mismatched"])("keeps stock unconfirmed until exact status after a %s submit response", async (scenario) => {
  let release: () => void = () => {};
  const response = new Promise<void>((resolve) => { release = resolve; });
  const submits: unknown[] = [];
  const checks: unknown[] = [];
  server.use(
    http.post(`${method}receipt_detail`, () => detail()),
    http.post(`${method}submit`, async ({ request }) => {
      submits.push(await request.json());
      await response;
      return scenario === "lost" ? HttpResponse.error() : reply({ ...posted, name: "PR-WRONG" });
    }),
    http.post(`${method}status`, async ({ request }) => {
      checks.push(await request.json());
      return reply(posted);
    }),
  );
  open(`?receipt=${name}`);
  const user = userEvent.setup();
  expect(await screen.findByRole("heading", { name: "Draft · Stock unchanged" })).toBeVisible();
  await user.click(await screen.findByRole("button", { name: "Post receipt" }));
  try {
    expect(screen.getByRole("heading", { name: "Posting receipt…" })).toBeVisible();
    expect(screen.queryByText(/stock unchanged|hasn’t added stock/i)).not.toBeInTheDocument();
    expect(screen.getByText("GAUZE-BOX")).toBeVisible();
  } finally {
    release();
  }
  expect(await screen.findByRole("heading", { name: "Posting unconfirmed" })).toBeVisible();
  expect(screen.queryByText(/stock unchanged|hasn’t added stock/i)).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Post receipt" })).not.toBeInTheDocument();
  expect(checks).toEqual([]);
  await user.click(screen.getByRole("button", { name: "Check receipt status" }));
  expect(await screen.findByRole("heading", { name: "Posted · Read-only" })).toBeVisible();
  expect(submits).toEqual([{ name, version: review.version }]);
  expect(checks).toEqual([{ name }]);
});

it("posts the same reopened ID and refreshes Drafts and Posted on return", async () => {
  let current = review;
  const submissions: unknown[] = [];
  server.use(
    http.post(`${method}list_receipts`, async ({ request }) => {
      const { status } = await request.json() as { status: string };
      const matches = status === "all" || current.docstatus === (status === "draft" ? 0 : 1);
      return reply({ rows: matches ? [{ ...summary, docstatus: current.docstatus }] : [], next_offset: null });
    }),
    http.post(`${method}receipt_detail`, () => detail(current)),
    http.post(`${method}submit`, async ({ request }) => {
      submissions.push(await request.json());
      current = posted;
      return reply(posted);
    }),
  );
  open();
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "Drafts" }));
  await user.click(await screen.findByRole("link", { name: rowName(name) }));
  await user.click(await screen.findByRole("button", { name: "Post receipt" }));
  expect(await screen.findByRole("heading", { name: "Posted · Read-only" })).toBeVisible();
  expect(submissions).toEqual([{ name, version: review.version }]);
  await user.click(screen.getByRole("link", { name: "Back to receipts" }));
  expect(await screen.findByText("No receipts in this view yet.")).toBeVisible();
  expect(screen.getByRole("heading", { name: "Receipts" })).toHaveFocus();
  await user.click(screen.getByRole("button", { name: "Posted" }));
  expect(await screen.findByRole("link", { name: rowName(name) })).toBeVisible();
});

it.each([
  ["unsupported", /outside Clinic’s posting workflow/],
  ["unavailable", /Full review isn’t available here/],
] as const)("keeps %s summary-only drafts visible without a post action", async (state, explanation) => {
  server.use(http.post(`${method}receipt_detail`, () => reply({
    summary: { ...summary, warehouse: { kind: "multiple" } }, review: null, review_state: state, items: [],
  })));
  open(`?receipt=${name}`);
  expect(await screen.findByRole("heading", { name: "Draft · Read-only" })).toBeVisible();
  expect(screen.getByText(name)).toBeVisible();
  expect(screen.getByText("Multiple warehouses")).toBeVisible();
  expect(screen.getByText(explanation)).toBeVisible();
  expect(screen.queryByRole("button", { name: "Post receipt" })).not.toBeInTheDocument();
});

it("preserves native fractional precision in list and summary-only detail totals", async () => {
  const fractional = { ...summary, currency: "KWD", grand_total: 87.395 };
  server.use(
    http.post(`${method}list_receipts`, () => reply({ rows: [fractional], next_offset: null })),
    http.post(`${method}receipt_detail`, () => reply({
      summary: fractional, review: null, review_state: "unsupported", items: [],
    })),
  );
  open();
  const user = userEvent.setup();
  expect(await screen.findByText("KWD 87.395")).toBeVisible();
  await user.click(screen.getByRole("link", { name: rowName(name) }));
  expect(await screen.findByRole("heading", { name: "Draft · Read-only" })).toBeVisible();
  expect(screen.getByText("KWD 87.395")).toBeVisible();
});

const invoiceSource = { receipt: name, receipt_modified: "2026-12-07 10:00:00.123456" };
const invoiceMethod = "/api/method/clinic_ui.api.supplier_invoices.";
const postedLots = { ...splitReview, ...posted, can_save: false, qty: splitReview.qty };
const invoicePanel = { name: "Supplier invoice draft" };

function postedDetail(overrides: Record<string, unknown> = {}) {
  return reply({
    summary: { ...summary, docstatus: 1 }, items: [{ ...gauze, matches_query: false }],
    review: null, review_state: "unsupported", invoice_source: invoiceSource, ...overrides,
  });
}

it.each(["summary", "direct review", "lot review"])("shares one invoice draft on posted %s detail", async (variant) => {
  const preview = vi.fn();
  server.use(
    http.post(`${method}receipt_detail`, () => postedDetail(
      variant === "direct review" ? { review: posted, review_state: "available" } :
        variant === "lot review" ? {
          lot_review_available: true, items: [{ ...gauze, qty: postedLots.qty, matches_query: true }],
        } : {},
    )),
    http.post(`${method}lot_status`, () => reply(postedLots)),
    http.post(`${invoiceMethod}preview`, async ({ request }) => {
      preview(await request.json());
      return reply(null);
    }),
  );
  open(`?receipt=${name}`);
  const panel = within(await screen.findByRole("region", invoicePanel));
  expect(preview).not.toHaveBeenCalled();
  await userEvent.setup().click(panel.getByRole("button", { name: "Preview supplier invoice" }));
  await waitFor(() => expect(preview).toHaveBeenCalledExactlyOnceWith(invoiceSource));
});

it.each([
  ["absent source", { invoice_source: undefined }],
  ["wrong source", { invoice_source: { ...invoiceSource, receipt: "PR-OTHER" } }],
  ["mismatched direct review", { review: { ...posted, item_code: "OTHER" }, review_state: "available" }],
  ["mismatched lot review", { lot_review_available: true }],
  ["unavailable lot review", { lot_review_available: true }],
] as const)("does not offer invoice draft with %s", async (scenario, overrides) => {
  server.use(
    http.post(`${method}receipt_detail`, () => postedDetail(overrides)),
    http.post(`${method}lot_status`, () => reply(scenario === "unavailable lot review" ? null : postedLots)),
  );
  open(`?receipt=${name}`);
  expect(await screen.findByRole("heading", { name: "Posted · Read-only" })).toBeVisible();
  if ("lot_review_available" in overrides) expect(screen.getByRole("button", { name: "Try again" })).toBeVisible();
  expect(screen.queryByRole("region", invoicePanel)).not.toBeInTheDocument();
});

it("withholds invoice while an earlier lot posting is unconfirmed", async () => {
  const postKey = guard("post", [name]);
  localStorage.setItem(postKey, `lot-post-v1:${"a".repeat(64)}:${"b".repeat(64)}`);
  server.use(
    http.post(`${method}receipt_detail`, () => postedDetail({
      lot_review_available: true, items: [{ ...gauze, qty: postedLots.qty, matches_query: true }],
    })),
    http.post(`${method}lot_status`, () => reply(postedLots)),
  );
  open(`?receipt=${name}`);
  expect(await screen.findByText(/earlier posting attempt hasn’t been verified/)).toBeVisible();
  expect(screen.queryByRole("region", invoicePanel)).not.toBeInTheDocument();
});

it("reviews each multiline receipt row and reconciles a lost invoice save only against the exact reviewed lines", async () => {
  const first = { receipt_item: "PRI-1", item_code: "GAUZE-BOX", qty: 3, uom: "Box", rate: 29.13 };
  const second = { receipt_item: "PRI-2", item_code: "GAUZE-BOX", qty: 7, uom: "Pack", rate: 11.25 };
  const third = { receipt_item: "PRI-3", item_code: "BANDAGE", qty: 1, uom: "Roll", rate: 12 };
  const items = [first, second, third];
  const invoiceHeader = {
    ...invoiceSource, company: review.company, supplier: review.supplier, currency: "THB", grand_total: 160, docstatus: 0,
  };
  const input = { ...invoiceSource, company: invoiceHeader.company, supplier: invoiceHeader.supplier, currency: invoiceHeader.currency,
    grand_total: invoiceHeader.grand_total, items, bill_no: "MULTI-BILL", bill_date: "2026-12-16" };
  const save = vi.fn();
  const status = vi.fn();
  let previewShape: typeof first | { items: typeof items } = first;
  let lookup = { ...invoiceHeader, name: "PINV-MULTI", modified: "invoice-v1", bill_no: input.bill_no, bill_date: input.bill_date,
    items: [first, { ...second, uom: "Bag" }, third] };
  server.use(
    http.post(`${method}receipt_detail`, () => postedDetail({
      items: items.map(({ item_code, qty, uom }) => ({ item_code, item_name: null, qty, uom, matches_query: false })),
    })),
    http.post(`${invoiceMethod}preview`, () => reply({
      ...invoiceHeader, name: null, modified: null, bill_no: null, bill_date: null, ...previewShape,
    })),
    http.post(`${invoiceMethod}save`, async ({ request }) => {
      save(await request.json());
      return HttpResponse.error();
    }),
    http.post(`${invoiceMethod}status`, async ({ request }) => {
      status(await request.json());
      return reply(lookup);
    }),
  );
  open(`?receipt=${name}`);
  const user = userEvent.setup();
  const panel = within(await screen.findByRole("region", invoicePanel));
  const preview = panel.getByRole("button", { name: "Preview supplier invoice" });
  for (const mismatched of [
    first,
    { items: [first, second] },
    { items: [second, first, third] },
    { items: [first, { ...second, qty: 0 }, third] },
    { items: [first, { ...second, qty: 8 }, third] },
    { items: [first, { ...second, item_code: "OTHER" }, third] },
    { items: [first, { ...second, uom: "Bag" }, third] },
  ]) {
    previewShape = mismatched;
    await user.click(preview);
    expect(await panel.findByRole("alert")).toHaveTextContent("Could not preview");
    expect(panel.queryByLabelText("Supplier bill number")).not.toBeInTheDocument();
  }
  previewShape = { items };
  await user.click(preview);
  await user.type(await panel.findByLabelText("Supplier bill number"), input.bill_no);
  await user.type(panel.getByLabelText("Supplier bill date"), input.bill_date);
  await user.click(panel.getByRole("button", { name: "Review invoice draft" }));
  const rows = within(panel.getByRole("list", { name: "Receipt items" })).getAllByRole("listitem");
  expect(rows).toHaveLength(3);
  expect(rows[0]).toHaveTextContent(/GAUZE-BOX.*3.*Box.*29\.13/);
  expect(rows[1]).toHaveTextContent(/GAUZE-BOX.*7.*Pack.*11\.25/);
  expect(rows[2]).toHaveTextContent(/BANDAGE.*1.*Roll.*12/);
  expect(panel.getByText("160")).toBeVisible();
  await user.click(panel.getByRole("button", { name: "Confirm and save draft" }));
  expect(await panel.findByRole("alert")).toHaveTextContent("Save result unknown.");
  await user.click(panel.getByRole("button", { name: "Check invoice status" }));
  expect(await panel.findByRole("alert")).toHaveTextContent("Save result still unknown.");
  expect(panel.queryByRole("button", { name: "Confirm and save draft" })).not.toBeInTheDocument();
  lookup = { ...lookup, items };
  await user.click(panel.getByRole("button", { name: "Check invoice status" }));
  expect(await panel.findByText("PINV-MULTI")).toBeVisible();
  expect(save).toHaveBeenCalledExactlyOnceWith(input);
  expect(status.mock.calls).toEqual([[input], [input]]);
});

it("rejects multiline preview for a one-line receipt without changing native remaining quantity", async () => {
  const remaining = { receipt_item: "PRI-1", item_code: gauze.item_code, qty: 1, uom: "Box", rate: 29.13 };
  const header = { ...invoiceSource, company: review.company, supplier: review.supplier, currency: "THB", grand_total: 29.13,
    docstatus: 0, name: null, modified: null, bill_no: null, bill_date: null };
  let previewShape: typeof remaining | { items: typeof remaining[] } = {
    items: [remaining, { ...remaining, receipt_item: "PRI-2" }],
  };
  server.use(
    http.post(`${method}receipt_detail`, () => postedDetail()),
    http.post(`${invoiceMethod}preview`, () => reply({ ...header, ...previewShape })),
  );
  open(`?receipt=${name}`);
  const user = userEvent.setup();
  const panel = within(await screen.findByRole("region", invoicePanel));
  const preview = panel.getByRole("button", { name: "Preview supplier invoice" });
  await user.click(preview);
  expect(await panel.findByRole("alert")).toHaveTextContent("Could not preview");
  previewShape = remaining;
  await user.click(preview);
  expect(await panel.findByLabelText("Supplier bill number")).toBeVisible();
  expect(panel.getByText("1")).toBeVisible();
});

it.each(["leave for home", "revisit details through browser history", "check invoice status"])(
  "keeps local source locked but lets staff %s after an uncertain invoice save", async (next) => {
  const invoice = {
    ...invoiceSource, receipt_item: "PRI-FICTIONAL", company: review.company, supplier: review.supplier,
    item_code: review.item_code, currency: review.currency, qty: review.qty, rate: review.rate,
    grand_total: review.grand_total, uom: review.stock_uom, docstatus: 0,
  };
  const save = vi.fn();
  const status = vi.fn();
  let confirmed = false;
  server.use(
    http.post(`${method}receipt_detail`, () => postedDetail({ delivery_review_available: true })),
    http.post(`${method}list_receipts`, () => reply({ rows: [], next_offset: null })),
    http.post(`${invoiceMethod}preview`, () => reply({
      ...invoice, name: null, modified: null, bill_no: null, bill_date: null,
    })),
    http.post(`${invoiceMethod}save`, () => { save(); return HttpResponse.error(); }),
    http.post(`${invoiceMethod}status`, async ({ request }) => {
      status(await request.json());
      return reply(confirmed ? { ...invoice, name: "PINV-FICTIONAL", modified: "invoice-version",
        bill_no: "BILL-1", bill_date: "2026-12-16" } : null);
    }),
  );
  const { router } = open(`?receipt=${name}`);
  const user = userEvent.setup();
  const panel = within(await screen.findByRole("region", invoicePanel));
  await user.click(panel.getByRole("button", { name: "Preview supplier invoice" }));
  await user.type(await panel.findByLabelText("Supplier bill number"), "BILL-1");
  await user.type(panel.getByLabelText("Supplier bill date"), "2026-12-16");
  await user.click(panel.getByRole("button", { name: "Review invoice draft" }));
  await user.click(panel.getByRole("button", { name: "Confirm and save draft" }));
  expect(await panel.findByRole("alert")).toHaveTextContent("Save result unknown.");
  expect(screen.getByRole("button", { name: "Open delivery receipt" })).toBeDisabled();
  await user.click(screen.getByRole("link", { name: "Back to receipts" }));
  expect(router.state.location.search).toBe(`?receipt=${name}`);

  if (next === "leave for home") {
    await act(() => router.navigate(ROUTES.home));
    expect(router.state.location.pathname).toBe(ROUTES.home);
    expect(screen.getByRole("heading", { name: "Home" })).toBeVisible();
    expect(save).toHaveBeenCalledTimes(1);
    expect(status).not.toHaveBeenCalled();
    return;
  }

  if (next === "revisit details through browser history") {
    await act(() => router.navigate(path));
    await screen.findByRole("heading", { name: "Receipts" });
    await act(() => router.navigate(-1));
    await screen.findByRole("region", invoicePanel);
    expect(screen.getByRole("button", { name: "Open delivery receipt" })).toBeEnabled();
    expect(save).toHaveBeenCalledTimes(1);
    return;
  }

  expect(fireEvent(window, new Event("beforeunload", { cancelable: true }))).toBe(true);

  const check = panel.getByRole("button", { name: "Check invoice status" });
  await user.click(check);
  expect(await panel.findByText(/Save result still unknown/)).toBeVisible();
  expect(panel.queryByRole("button", { name: "Confirm and save draft" })).not.toBeInTheDocument();

  confirmed = true;
  await user.click(check);
  expect(await panel.findByText("PINV-FICTIONAL")).toBeVisible();
  expect(save).toHaveBeenCalledTimes(1);
  expect(status).toHaveBeenCalledTimes(2);
  expect(screen.getByRole("button", { name: "Open delivery receipt" })).toBeEnabled();
  expect(fireEvent(window, new Event("beforeunload", { cancelable: true }))).toBe(true);
  await user.click(screen.getByRole("link", { name: "Back to receipts" }));
  expect(await screen.findByRole("heading", { name: "Receipts" })).toBeVisible();
});

it("keeps an explicit purchase-order route separate from native receipt browsing", async () => {
  const browse = vi.fn(() => reply({ rows: [], next_offset: null }));
  const receiptDetail = vi.fn(() => detail());
  server.use(http.post(`${method}list_receipts`, browse), http.post(`${method}receipt_detail`, receiptDetail));
  open(`?po=PO-FICTIONAL&receipt=${name}`);
  expect(await screen.findByRole("heading", { name: "PO & receipt sources" })).toBeVisible();
  expect(screen.queryByRole("button", { name: "All receipts" })).not.toBeInTheDocument();
  expect(browse).not.toHaveBeenCalled();
  expect(receiptDetail).not.toHaveBeenCalled();
});
