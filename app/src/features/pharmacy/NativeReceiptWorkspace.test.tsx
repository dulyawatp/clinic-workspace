import { createHash, webcrypto } from "node:crypto";
import { act, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { ROUTES } from "../../app/routes";
import { LOCALE_KEY } from "../../i18n/locale-storage";
import { server } from "../../test/msw/server";
import { NATIVE_BOOTSTRAP } from "../../test/network-spy";
import { renderWithDataRouter } from "../../test/render";
import { PharmacyReceivePage } from "./PharmacyReceivePage";

const method = "/api/method/clinic_ui.api.purchase_receipts.";
const path = ROUTES.pharmacyReceive;
const name = "PR-FICTIONAL";
const postedName = "MAT-PRE-2026-00001";
const summary = {
  name, docstatus: 0, supplier: "Clinic Supply", supplier_delivery_note: "DELIVERY-4",
  warehouse: { kind: "single", name: "Main stores" }, posting_date: "2026-11-30",
  currency: "THB", grand_total: 87.39,
};
const review = {
  name, docstatus: 0, version: "draft-v1", company: "Clinic Co", supplier: summary.supplier,
  supplier_delivery_note: summary.supplier_delivery_note, warehouse: "Main stores",
  item_code: "GAUZE-BOX", stock_uom: "Box", qty: 3, rate: 29.13, currency: "THB",
  net_total: 87.39, grand_total: 87.39, can_submit: true,
};
const posted = { ...review, docstatus: 1, version: "posted-v2", can_submit: false };
const reply = (message: unknown) => HttpResponse.json({ message });
const open = (search = "") => renderWithDataRouter(
  [{ path, element: <PharmacyReceivePage /> }], { initialEntries: [path + search], role: "PHA", sessionMode: "live" },
);
const detail = (value = review, state = "available") => reply({
  summary: { ...summary, name: value.name, docstatus: value.docstatus }, review: value, review_state: state,
});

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
  const search = screen.getByRole("searchbox", { name: "Receipt ID, supplier or delivery reference" });
  allowFirstPage();
  await screen.findByRole("link", { name });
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
  server.use(
    http.post(`${method}list_receipts`, async ({ request }) => {
      const { offset } = await request.json() as { offset: number };
      return reply(offset === 0 ? { rows: [], next_offset: 25 }
        : { rows: [{ ...summary, name: postedName, docstatus: 1 }], next_offset: null });
    }),
    http.post(`${method}receipt_detail`, async ({ request }) => {
      const body = await request.json() as { name: string };
      return detail(body.name === postedName ? { ...posted, name: postedName } : review);
    }),
    http.post(`${method}create_draft`, writes),
    http.post(`${method}submit`, writes),
  );
  const { router } = open();
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "Posted" }));
  await user.type(screen.getByRole("searchbox"), "Clinic Supply");
  await user.click(screen.getByRole("button", { name: "Search" }));
  await user.click(await screen.findByRole("button", { name: "Next" }));
  const row = await screen.findByRole("link", { name: postedName });
  await user.click(row);
  expect(await screen.findByRole("heading", { name: "Posted · Read-only" })).toBeVisible();
  expect(router.state.location.search).toBe(`?receipt=${postedName}`);
  expect(screen.queryByRole("button", { name: "Post receipt" })).not.toBeInTheDocument();
  await user.click(screen.getByRole("link", { name: "Back to receipts" }));
  expect(await screen.findByRole("link", { name: postedName })).toHaveFocus();
  expect(screen.getByRole("searchbox")).toHaveValue("Clinic Supply");
  expect(screen.getByRole("button", { name: "Posted" })).toHaveAttribute("aria-pressed", "true");
  await user.click(screen.getByRole("link", { name: postedName }));
  await screen.findByRole("heading", { name: "Posted · Read-only" });
  await act(() => router.navigate(-1));
  expect(await screen.findByRole("link", { name: postedName })).toHaveFocus();
  expect(writes).not.toHaveBeenCalled();
});

it("does not substitute another receipt for a mismatched exact link", async () => {
  server.use(http.post(`${method}receipt_detail`, () => detail()));
  open("?receipt=PR-MISSING");
  expect(await screen.findByRole("alert")).toHaveTextContent("This receipt is unavailable.");
  expect(screen.queryByText(name)).not.toBeInTheDocument();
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
  await user.click(await screen.findByRole("link", { name }));
  await user.click(await screen.findByRole("button", { name: "Post receipt" }));
  expect(await screen.findByRole("heading", { name: "Posted · Read-only" })).toBeVisible();
  expect(submissions).toEqual([{ name, version: review.version }]);
  await user.click(screen.getByRole("link", { name: "Back to receipts" }));
  expect(await screen.findByText("No receipts in this view yet.")).toBeVisible();
  expect(screen.getByRole("heading", { name: "Receipts" })).toHaveFocus();
  await user.click(screen.getByRole("button", { name: "Posted" }));
  expect(await screen.findByRole("link", { name })).toBeVisible();
});

it.each([
  ["unsupported", /outside Clinic’s posting workflow/],
  ["unavailable", /Full review isn’t available here/],
] as const)("keeps %s summary-only drafts visible without a post action", async (state, explanation) => {
  server.use(http.post(`${method}receipt_detail`, () => reply({
    summary: { ...summary, warehouse: { kind: "multiple" } }, review: null, review_state: state,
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
      summary: fractional, review: null, review_state: "unsupported",
    })),
  );
  open();
  const user = userEvent.setup();
  expect(await screen.findByText("KWD 87.395")).toBeVisible();
  await user.click(screen.getByRole("link", { name }));
  expect(await screen.findByRole("heading", { name: "Draft · Read-only" })).toBeVisible();
  expect(screen.getByText("KWD 87.395")).toBeVisible();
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
