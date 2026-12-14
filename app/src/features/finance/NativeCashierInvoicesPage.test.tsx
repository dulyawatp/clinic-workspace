import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { ROUTES } from "../../app/routes";
import { useSession } from "../../app/SessionProvider";
import { LOCALE_KEY } from "../../i18n/locale-storage";
import { server } from "../../test/msw/server";
import { NATIVE_BOOTSTRAP, nativeSession } from "../../test/network-spy";
import { renderWithDataRouter } from "../../test/render";
import { NativeCashierInvoicesPage } from "./NativeCashierInvoicesPage";
import { NativeCashierPaymentPage } from "./NativeCashierPaymentPage";

const resource = "/api/resource/Sales%20Invoice";
const posted = "/api/method/clinic_ui.api.cashier_appointment_billing.posted";
const row = (name: string) => ({
  name, customer: "CUST-1", posting_date: "2026-11-28", currency: "THB",
  grand_total: 90, outstanding_amount: 90, docstatus: 1,
});
const detail = (name: string) => ({ data: {
  ...row(name), status: "Unpaid", company: "Clinic", total: 100, discount_amount: 10,
  net_total: 90, total_taxes_and_charges: 0,
  items: [{ item_name: "Consultation", qty: 1, uom: "Nos", rate: 100, amount: 100, net_amount: 90 }],
  taxes: [],
} });

const stored = {
  state: "ready", scope: "single_invoice", currency: "USD",
  lines: [
    { kind: "consultation", item_code: "CONSULT-01", qty: 1, rate: 120, amount: 115.75, discount_percentage: 2.5, discount_amount: 3 },
    { kind: "lab", item_code: "LAB-01", qty: 2.5, rate: 40, amount: 98.25, discount_percentage: 0, discount_amount: 1.25 },
    { kind: "procedure", item_code: "PROC-01", qty: 2.5, rate: 40, amount: 98.25, discount_percentage: 0, discount_amount: 1.25 },
    { kind: "medication", item_code: "MED-01", qty: 2.5, rate: 40, amount: 98.25, discount_percentage: 0, discount_amount: 1.25 },
    { kind: "lab", item_code: "LAB-02", qty: 2.5, rate: 40, amount: 98.25, discount_percentage: 0, discount_amount: 1.25 },
    { kind: "lab", item_code: "LAB-03", qty: 1, rate: 25, amount: 25, discount_percentage: 0, discount_amount: 0 },
  ],
  net_total: 211.25, taxes_and_charges: 7.95, grand_total: 220.15, outstanding_amount: 0,
};

function serveDetails() {
  server.use(http.get(`${resource}/:id`, ({ params }) => HttpResponse.json(detail(String(params.id)))));
}

const viewInvoice = (name: string) =>
  screen.findByRole("button", { name: `View invoice details for ${name}` });

function open() {
  return renderWithDataRouter(
    [
      { path: ROUTES.invoices, element: <><RefreshSession /><NativeCashierInvoicesPage /></> },
      { path: ROUTES.payments, element: <NativeCashierPaymentPage /> },
    ],
    { initialEntries: [ROUTES.invoices], role: "CAS" },
  );
}

function RefreshSession() {
  const { refresh } = useSession();
  return <button type="button" onClick={() => void refresh()}>Refresh session</button>;
}

beforeEach(() => {
  localStorage.setItem(LOCALE_KEY, "en");
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  server.use(
    http.get(NATIVE_BOOTSTRAP, () => nativeSession("CAS", { "write.invoice.submit": "read_only" })),
    http.get(resource, () => HttpResponse.json({ data: [row("SINV-1"), row("SINV-2")] })),
    http.get(posted, () => HttpResponse.json({ message: { state: "unavailable" } })),
  );
});

afterEach(() => {
  vi.unstubAllEnvs();
  vi.restoreAllMocks();
  localStorage.removeItem(LOCALE_KEY);
});

function enablePayment() {
  server.use(http.get(NATIVE_BOOTSTRAP, () => HttpResponse.json({
    message: {
      mode: "live", sessionEpoch: "payable-epoch",
      user: { id: "native|cas", displayName: "Native CAS", roles: ["CAS"] },
      capabilities: { "write.payment.receive": "enabled", "write.invoice.submit": "read_only" },
      csrfToken: "native-csrf", paymentSettlement: "full_balance_v1",
    },
  })));
}

it("offers an explicit payment link for matching posted details without an extra lookup until clicked", async () => {
  enablePayment();
  serveDetails();
  const reads: (string | number)[][][] = [];
  server.use(http.get(resource, ({ request }) => {
    const filters: (string | number)[][] = JSON.parse(new URL(request.url).searchParams.get("filters")!);
    reads.push(filters);
    return HttpResponse.json({ data: filters.some(([field]) => field === "name")
      ? [{ ...row("SINV-1"), is_return: 0, status: "Unpaid", outstanding_amount: 80 }]
      : [row("SINV-1"), row("SINV-2")] });
  }));
  open();
  await userEvent.click(await viewInvoice("SINV-1"));

  const link = await screen.findByRole("link", { name: "Open payment" });
  expect(link).toHaveAttribute("href", `${ROUTES.payments}?review=posted`);
  expect(reads).toHaveLength(1);
  await userEvent.click(link);

  expect(await screen.findByDisplayValue(/THB\s*80\.00/)).toBeVisible();
  expect(reads).toHaveLength(2);
  expect(reads[1]).toContainEqual(["name", "=", "SINV-1"]);
  expect(screen.getByRole("button", { name: "Confirm full payment" })).toBeEnabled();
});

it.each([
  { outstanding_amount: 0 }, { outstanding_amount: 45 }, { currency: "USD" }, { status: "Paid" },
])("does not offer payment for stale or non-payable posted detail: %o", async (override) => {
  enablePayment();
  const response = detail("SINV-1");
  server.use(http.get(`${resource}/SINV-1`, () =>
    HttpResponse.json({ data: { ...response.data, ...override } })));
  open();
  await userEvent.click(await viewInvoice("SINV-1"));
  expect(await screen.findByRole("region", { name: "Invoice details: SINV-1" })).toBeVisible();
  expect(screen.queryByRole("link", { name: "Open payment" })).not.toBeInTheDocument();
});

it("shows selected native posted discount without submit permission or write requests", async () => {
  const requests: string[] = [];
  server.use(http.get(`${resource}/:id`, ({ params }) => {
    requests.push(String(params.id));
    return HttpResponse.json(detail(String(params.id)));
  }));
  const fetchSpy = vi.spyOn(globalThis, "fetch");
  open();
  await userEvent.click(await screen.findByRole("button", { name: "View invoice details for SINV-1" }));
  const region = await screen.findByRole("region", { name: "Invoice details: SINV-1" });
  expect(within(region).getByText("Discount").nextElementSibling).toHaveTextContent("10.00");
  expect(within(region).getByText("Outstanding").nextElementSibling).toHaveTextContent("90.00");
  expect(requests).toEqual(["SINV-1"]);
  expect(within(region).queryByRole("button")).not.toBeInTheDocument();
  expect(screen.queryByRole("link", { name: "Open payment" })).not.toBeInTheDocument();
  expect(fetchSpy.mock.calls.every(([url, init]) =>
    (init?.method ?? "GET") === "GET" && !String(url).includes("/api/method/clinic_ui.api.finance_write"))).toBe(true);
});

it("fails closed for denied and mismatched native details", async () => {
  server.use(http.get(`${resource}/:id`, ({ params }) =>
    params.id === "SINV-1" ? new HttpResponse(null, { status: 403 }) : HttpResponse.json(detail("OTHER"))));
  open();
  await userEvent.click(await screen.findByRole("button", { name: "View invoice details for SINV-1" }));
  expect(await screen.findByText("You do not have permission to view these invoice details.")).toBeVisible();
  await userEvent.click(screen.getByRole("button", { name: "View invoice details for SINV-2" }));
  expect(await screen.findByText("Could not load invoice details.")).toBeVisible();
  expect(screen.queryByRole("region", { name: /Invoice details:/ })).not.toBeInTheDocument();
});

it("ignores an obsolete detail response after selecting another invoice", async () => {
  let resolveFirst!: (response: Response) => void;
  server.use(http.get(`${resource}/:id`, ({ params }) =>
    params.id === "SINV-1"
      ? new Promise<Response>((resolve) => { resolveFirst = resolve; })
      : HttpResponse.json(detail("SINV-2"))));
  open();
  await userEvent.click(await screen.findByRole("button", { name: "View invoice details for SINV-1" }));
  await userEvent.click(screen.getByRole("button", { name: "View invoice details for SINV-2" }));
  expect(await screen.findByRole("region", { name: "Invoice details: SINV-2" })).toBeVisible();
  await act(async () => { resolveFirst(HttpResponse.json(detail("SINV-1"))); });
  expect(screen.queryByRole("region", { name: "Invoice details: SINV-1" })).not.toBeInTheDocument();
  expect(screen.getByRole("region", { name: "Invoice details: SINV-2" })).toBeVisible();
});

it("discards pending detail on pagination", async () => {
  let resolveDetail!: (response: Response) => void;
  server.use(
    http.get(resource, ({ request }) => HttpResponse.json({ data:
      new URL(request.url).searchParams.get("limit_start") === "0"
        ? Array.from({ length: 26 }, (_, index) => row(`SINV-${index + 1}`))
        : [row("SINV-27")],
    })),
    http.get(`${resource}/:id`, () => new Promise<Response>((resolve) => { resolveDetail = resolve; })),
  );
  open();
  await userEvent.click(await screen.findByRole("button", { name: "View invoice details for SINV-1" }));
  await userEvent.click(screen.getByRole("button", { name: "Next" }));
  expect(await screen.findByText("SINV-27")).toBeVisible();
  await act(async () => { resolveDetail(HttpResponse.json(detail("SINV-1"))); });
  expect(screen.queryByRole("region", { name: /Invoice details:/ })).not.toBeInTheDocument();
});

it("discards pending detail when cashier authorization changes", async () => {
  let resolveDetail!: (response: Response) => void;
  server.use(http.get(`${resource}/:id`, () =>
    new Promise<Response>((resolve) => { resolveDetail = resolve; })));
  open();
  await userEvent.click(await screen.findByRole("button", { name: "View invoice details for SINV-1" }));
  server.use(http.get(NATIVE_BOOTSTRAP, () => nativeSession("DOC", {})));
  await userEvent.click(screen.getByRole("button", { name: "Refresh session" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("permission to view unpaid invoices");
  await act(async () => { resolveDetail(HttpResponse.json(detail("SINV-1"))); });
  expect(screen.queryByRole("region", { name: /Invoice details:/ })).not.toBeInTheDocument();
});

it("reads only the selected posted invoice and displays mixed stored charges in wire order", async () => {
  serveDetails();
  const requests: Array<{ query: [string, string][]; workspace: string | null; epoch: string | null }> = [];
  server.use(http.get(posted, ({ request }) => {
    requests.push({
      query: [...new URL(request.url).searchParams],
      workspace: request.headers.get("X-Clinic-Workspace"),
      epoch: request.headers.get("X-Clinic-Session-Epoch"),
    });
    return HttpResponse.json({ message: stored });
  }));
  const { router } = open();
  const button = await viewInvoice("SINV-1");
  expect(requests).toEqual([]);
  await userEvent.click(button);
  const panel = await screen.findByRole("region", { name: "Stored appointment charges" });
  expect(within(panel).getByText(/this invoice only.*visit may have other charges/i)).toBeVisible();
  const lines = within(panel).getByRole("table", { name: "Posted charge lines" });
  expect(within(lines).getByRole("row", { name: "Consultation · CONSULT-01 1 120 USD 115.75 USD 2.5% 3 USD" })).toBeVisible();
  expect(within(lines).getByRole("row", { name: "Laboratory · LAB-01 2.5 40 USD 98.25 USD 0% 1.25 USD" })).toBeVisible();
  expect(within(lines).getByRole("row", { name: "Procedure · PROC-01 2.5 40 USD 98.25 USD 0% 1.25 USD" })).toBeVisible();
  expect(within(lines).getByRole("row", { name: "Medication charge · MED-01 2.5 40 USD 98.25 USD 0% 1.25 USD" })).toBeVisible();
  expect(within(lines).getByRole("row", { name: "Laboratory · LAB-02 2.5 40 USD 98.25 USD 0% 1.25 USD" })).toBeVisible();
  expect(within(lines).getByRole("row", { name: "Laboratory · LAB-03 1 25 USD 25 USD 0% 0 USD" })).toBeVisible();
  expect(within(lines).getAllByRole("row").slice(1).map((row) =>
    within(row).getAllByRole("cell")[0]?.textContent)).toEqual([
    "Consultation · CONSULT-01",
    "Laboratory · LAB-01",
    "Procedure · PROC-01",
    "Medication charge · MED-01",
    "Laboratory · LAB-02",
    "Laboratory · LAB-03",
  ]);
  for (const [label, value] of [
    ["Stored net total", "211.25 USD"],
    ["Stored taxes and charges", "7.95 USD"],
    ["Stored grand total", "220.15 USD"],
    ["Stored outstanding balance", "0 USD"],
  ]) {
    expect(within(panel).getByText(label as string).nextElementSibling).toHaveTextContent(value as string);
  }
  expect(within(panel).queryByText(/\b(paid|dispensed)\b/i)).not.toBeInTheDocument();
  expect(within(panel).queryByRole("button")).not.toBeInTheDocument();
  expect(requests).toEqual([{ query: [["invoice_id", "SINV-1"]], workspace: "CAS", epoch: "native-epoch" }]);
  expect(router.state.location).toMatchObject({ pathname: ROUTES.invoices, search: "", hash: "" });
});

it.each([
  ["unsupported", () => HttpResponse.json({ message: { state: "unavailable" } })],
  ["denied", () => new HttpResponse(null, { status: 403 })],
  ["undeployed", () => new HttpResponse(null, { status: 404 })],
  ["malformed", () => HttpResponse.json({ message: { ...stored, outstanding_amount: null } })],
  ["missing item code", () => HttpResponse.json({ message: {
    ...stored, lines: stored.lines.map((line, index) => index === 1 ? { ...line, item_code: undefined } : line),
  } })],
  ["malformed item code", () => HttpResponse.json({ message: {
    ...stored, lines: stored.lines.map((line, index) => index === 1 ? { ...line, item_code: "LAB\n02" } : line),
  } })],
  ["unsupported charge kind", () => HttpResponse.json({ message: {
    ...stored, lines: stored.lines.map((line, index) => index === 2 ? { ...line, kind: "unknown" } : line),
  } })],
] as const)("shows one generic message for %s stored charges without substituting invoice detail amounts", async (_case, reply) => {
  serveDetails();
  server.use(http.get(posted, () => reply()));
  open();
  await userEvent.click(await viewInvoice("SINV-1"));
  const panel = await screen.findByRole("region", { name: "Stored appointment charges" });
  expect(await within(panel).findByText("Stored appointment charges unavailable.")).toBeVisible();
  expect(within(panel).queryByRole("table")).not.toBeInTheDocument();
  expect(screen.getByRole("region", { name: "Invoice details: SINV-1" })).toBeVisible();
});

it("abandons pending stored charges on invoice selection and on sign-out", async () => {
  serveDetails();
  const pending: Record<string, (response: Response) => void> = {};
  server.use(http.get(posted, ({ request }) =>
    new Promise<Response>((resolve) => {
      const id = new URL(request.url).searchParams.get("invoice_id");
      if (id) pending[id] = resolve;
    })));
  const fetchSpy = vi.spyOn(globalThis, "fetch");
  open();

  const select = async (id: string) => {
    await userEvent.click(await viewInvoice(id));
    expect(await screen.findByText("Loading stored appointment charges…")).toBeVisible();
    await waitFor(() => expect(pending[id]).toBeDefined());
    return fetchSpy.mock.calls.find(([url]) => String(url) === `${posted}?invoice_id=${id}`)?.[1]?.signal;
  };
  const first = await select("SINV-1");
  const second = await select("SINV-2");
  expect(first?.aborted).toBe(true);
  await act(async () => { pending["SINV-1"]?.(HttpResponse.json({ message: stored })); });
  expect(screen.queryByRole("table", { name: "Posted charge lines" })).not.toBeInTheDocument();

  server.use(http.get(NATIVE_BOOTSTRAP, () => new HttpResponse(null, { status: 401 })));
  await userEvent.click(screen.getByRole("button", { name: "Refresh session" }));
  await waitFor(() => expect(second?.aborted).toBe(true));
  await act(async () => { pending["SINV-2"]?.(HttpResponse.json({ message: stored })); });
  expect(screen.queryByRole("region", { name: "Stored appointment charges" })).not.toBeInTheDocument();
});

it("does not request stored charges when detail is not a submitted invoice", async () => {
  server.use(http.get(`${resource}/:id`, () => HttpResponse.json({
    data: { ...detail("SINV-1").data, docstatus: 0 },
  })));
  const fetchSpy = vi.spyOn(globalThis, "fetch");
  open();
  await userEvent.click(await viewInvoice("SINV-1"));
  expect(await screen.findByText("Could not load invoice details.")).toBeVisible();
  expect(fetchSpy.mock.calls.some(([url]) => String(url).startsWith(posted))).toBe(false);
});

it("does not fetch invoice details or stored charges outside Cashier", async () => {
  server.use(http.get(NATIVE_BOOTSTRAP, () => nativeSession("DOC", {})));
  const fetchSpy = vi.spyOn(globalThis, "fetch");
  open();
  expect(await screen.findByRole("alert")).toHaveTextContent("permission to view unpaid invoices");
  expect(fetchSpy.mock.calls.some(([url]) =>
    String(url).startsWith(posted) || String(url).startsWith(resource))).toBe(false);
});
