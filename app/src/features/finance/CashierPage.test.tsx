import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { ROUTES } from "../../app/routes";
import { LOCALE_KEY } from "../../i18n/locale-storage";
import { server } from "../../test/msw/server";
import { NATIVE_BOOTSTRAP, nativeSession } from "../../test/network-spy";
import { renderWithDataRouter } from "../../test/render";
import { clearNativeCsrfToken } from "../../transport/native/session";
import { CashierPage } from "./CashierPage";
import { InvoicesPage } from "./InvoicesPage";
import { PaymentsPage } from "./PaymentsPage";

const SALES_INVOICE = "/api/resource/Sales%20Invoice";
const QUEUE = "/api/method/clinic_ui.api.cashier_appointment_billing.queue";
const REVIEW = "/api/method/clinic_ui.api.cashier_appointment_billing.review";
const visits = [
  { appointment_ref: "visit-a", appointment_date: "2026-12-08", appointment_time: "09:00", patient_label: "Patient A" },
  { appointment_ref: "visit-b", appointment_date: "2026-12-08", appointment_time: "10:00", patient_label: null },
];
const consult = { kind: "consultation", label: "Consultation", qty: 1, rate: 200, amount: 200 };
const lab = { kind: "lab", label: "Laboratory", qty: 2, rate: 125.625, amount: 251.25 };

function ready(appointment_ref: string, lines = [consult, lab]) {
  return { appointment_ref, state: "ready", lines, currency: "THB",
    net_total: 450.55, taxes_and_charges: 32.5, grand_total: 483.15 };
}

function serveVisits() {
  server.use(http.get(QUEUE, () => HttpResponse.json({ message: { rows: visits, next_offset: null } })));
}

function open() {
  return renderWithDataRouter(
    [
      { path: ROUTES.cashier, element: <CashierPage /> },
      { path: ROUTES.invoices, element: <InvoicesPage /> },
      { path: ROUTES.payments, element: <PaymentsPage /> },
    ],
    { initialEntries: [ROUTES.cashier], role: "CAS" },
  );
}

beforeEach(() => {
  localStorage.setItem(LOCALE_KEY, "en");
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  server.use(
    http.get(NATIVE_BOOTSTRAP, () => nativeSession("CAS", {})),
    http.get(QUEUE, () => HttpResponse.json({ message: { rows: [], next_offset: null } })),
    http.get(SALES_INVOICE, () =>
      HttpResponse.json({
        data: [
          {
            name: "LIVE-SINV-01",
            customer: "LIVE-CUST-01",
            posting_date: "2026-11-20",
            currency: "THB",
            grand_total: 500,
            outstanding_amount: 400,
            docstatus: 1,
          },
        ],
      }),
    ),
  );
});

afterEach(() => {
  vi.unstubAllEnvs();
  vi.restoreAllMocks();
  clearNativeCsrfToken();
  localStorage.removeItem(LOCALE_KEY);
});

it("offers real billing destinations and shows no demo data or fabricated totals on native CAS-01", async () => {
  const user = userEvent.setup();
  const fetchSpy = vi.spyOn(globalThis, "fetch");
  open();

  expect(
    screen.getByRole("heading", { name: "Pending bills", level: 1 }),
  ).toBeVisible();
  expect(screen.getByText("Shift totals and collections")).toBeVisible();
  expect(screen.getByText("Completed visits awaiting billing")).toBeVisible();
  expect(screen.getAllByText("Unavailable")).toHaveLength(2);
  expect(
    screen.queryByText("Demo data", { exact: true }),
  ).not.toBeInTheDocument();
  expect(screen.queryByRole("table")).not.toBeInTheDocument();
  expect(screen.queryByRole("button")).not.toBeInTheDocument();
  expect(await screen.findByText("No appointments returned.")).toBeVisible();
  expect(
    fetchSpy.mock.calls.map(([url, init]) => [String(url).split("?")[0], init?.method ?? "GET"]),
  ).toEqual([[NATIVE_BOOTSTRAP, "GET"], [QUEUE, "GET"]]);

  const invoices = screen.getByRole("link", { name: "Unpaid invoices" });
  expect(invoices).toHaveAttribute("href", ROUTES.invoices);
  expect(screen.getByRole("link", { name: "Payments" })).toHaveAttribute(
    "href",
    ROUTES.payments,
  );
  await user.click(invoices);

  const table = await screen.findByRole("table", { name: "Unpaid invoices" });
  expect(within(table).getByText("LIVE-SINV-01")).toBeVisible();
  expect(
    fetchSpy.mock.calls.map(([url, init]) => [
      String(url).split("?")[0],
      init?.method ?? "GET",
    ]),
  ).toEqual([
    [NATIVE_BOOTSTRAP, "GET"],
    [QUEUE, "GET"],
    [SALES_INVOICE, "GET"],
  ]);
});

it("reviews only the chosen appointment and preserves different line compositions with the same server totals", async () => {
  const user = userEvent.setup();
  serveVisits();
  const requests: Array<{ url: string; body: unknown; csrf: string | null }> = [];
  server.use(http.post(REVIEW, async ({ request }) => {
    const body = await request.json() as { appointment_ref: string };
    requests.push({ url: request.url, body, csrf: request.headers.get("X-Frappe-CSRF-Token") });
    return HttpResponse.json({ message: body.appointment_ref === "visit-a"
      ? ready("visit-a")
      : ready("visit-b", [{ ...lab, qty: 3, rate: 150.25, amount: 450.75 }]) });
  }));
  const { router } = open();

  const first = await screen.findByRole("button", { name: /Review charges.*Patient A/ });
  expect(requests).toEqual([]);
  first.focus();
  await user.keyboard("{Enter}");
  const heading = await screen.findByRole("heading", { name: "Review charges" });
  const review = screen.getByRole("region", { name: "Review charges" });
  const amounts = await within(review).findByRole("table", { name: "Reviewed charges" });
  expect(heading).toHaveFocus();
  expect(within(amounts).getByRole("row", { name: "Consultation 1 200 THB 200 THB" })).toBeVisible();
  expect(within(amounts).getByRole("row", { name: "Laboratory 2 125.625 THB 251.25 THB" })).toBeVisible();
  expect(within(review).getByText("450.55 THB")).toBeVisible();
  expect(within(review).getByText("32.5 THB")).toBeVisible();
  expect(within(review).getByText("483.15 THB")).toBeVisible();
  expect(within(review).getByText(/not issued or paid/i)).toBeVisible();
  expect(within(review).getAllByRole("button").map((button) => button.textContent)).toEqual(["Close review"]);

  await user.click(within(review).getByRole("button", { name: "Close review" }));
  expect(first).toHaveFocus();
  await user.click(screen.getByRole("button", { name: /Review charges.*10:00/ }));
  const second = await screen.findByRole("row", { name: "Laboratory 3 150.25 THB 450.75 THB" });
  expect(second).toBeVisible();
  expect(screen.queryByText("Consultation")).not.toBeInTheDocument();
  expect(screen.getByText("483.15 THB")).toBeVisible();
  expect(router.state.location).toMatchObject({ pathname: ROUTES.cashier, search: "", hash: "" });
  expect(requests).toEqual(visits.map(({ appointment_ref }) => ({
    url: new URL(REVIEW, window.location.origin).href,
    body: { appointment_ref },
    csrf: "native-csrf",
  })));
});

it.each([
  ["unsupported", () => HttpResponse.json({ message: { appointment_ref: "visit-a", state: "unavailable" } })],
  ["denied", () => new HttpResponse(null, { status: 403 })],
  ["undeployed", () => new HttpResponse(null, { status: 404 })],
  ["missing totals", () => HttpResponse.json({ message: { ...ready("visit-a"), taxes_and_charges: null } })],
  ["wrong appointment", () => HttpResponse.json({ message: ready("visit-b") })],
] as const)("shows a %s review as unavailable with no financial figures", async (_case, reply) => {
  const user = userEvent.setup();
  serveVisits();
  server.use(http.post(REVIEW, () => reply()));
  open();
  await user.click(await screen.findByRole("button", { name: /Review charges.*Patient A/ }));
  expect(await screen.findByText("Appointment review unavailable.")).toBeVisible();
  expect(screen.queryByRole("table", { name: "Reviewed charges" })).not.toBeInTheDocument();
  expect(screen.queryByText(/THB/)).not.toBeInTheDocument();
  expect(screen.getByRole("link", { name: "Unpaid invoices" })).toBeVisible();
  expect(screen.getByRole("link", { name: "Payments" })).toBeVisible();
});

it.each([403, 404])("keeps a queue HTTP %s unavailable, not empty", async (status) => {
  server.use(http.get(QUEUE, () => new HttpResponse(null, { status })));
  open();
  expect(await screen.findByText("Appointment queue unavailable.")).toBeVisible();
  expect(screen.queryByText("No appointments returned.")).not.toBeInTheDocument();
  expect(screen.getByRole("link", { name: "Unpaid invoices" })).toBeVisible();
});

it("replaces an in-flight review when a different appointment is selected", async () => {
  const user = userEvent.setup();
  serveVisits();
  let resolveFirst!: () => void;
  let firstStarted = false;
  const firstPending = new Promise<void>((resolve) => { resolveFirst = resolve; });
  server.use(http.post(REVIEW, async ({ request }) => {
    const { appointment_ref } = await request.json() as { appointment_ref: string };
    if (appointment_ref === "visit-a") {
      firstStarted = true;
      await firstPending;
      return HttpResponse.json({ message: ready("visit-a") });
    }
    return HttpResponse.json({ message: ready("visit-b", [lab]) });
  }));
  const fetchSpy = vi.spyOn(globalThis, "fetch");
  open();
  try {
    await user.click(await screen.findByRole("button", { name: /Review charges.*Patient A/ }));
    await waitFor(() => expect(firstStarted).toBe(true));
    await user.click(screen.getByRole("button", { name: /Review charges.*10:00/ }));
    expect(await screen.findByText("Laboratory")).toBeVisible();
    const firstIndex = fetchSpy.mock.calls.findIndex(([url]) => url === REVIEW);
    expect(fetchSpy.mock.calls[firstIndex]?.[1]?.signal?.aborted).toBe(true);
    const pending = fetchSpy.mock.results[firstIndex]?.value;
    resolveFirst();
    await Promise.allSettled([pending]);
    expect(screen.queryByText("Consultation")).not.toBeInTheDocument();
    expect(screen.getByText("Laboratory")).toBeVisible();
  } finally {
    resolveFirst();
  }
});

it("follows a server-provided next page even if the first page has no rows", async () => {
  const user = userEvent.setup();
  server.use(http.get(QUEUE, ({ request }) => HttpResponse.json({ message:
    new URL(request.url).searchParams.get("offset") === "25"
      ? { rows: visits, next_offset: null }
      : { rows: [], next_offset: 25 },
  })));
  open();
  await user.click(await screen.findByRole("button", { name: "Next page" }));
  expect(await screen.findByRole("button", { name: /Review charges.*Patient A/ })).toBeVisible();
});

it("keeps the fixture outstanding queue and collection table available in demo mode", async () => {
  vi.stubEnv("VITE_CLINIC_NATIVE", "0");
  const fetchSpy = vi.spyOn(globalThis, "fetch");
  open();

  expect(
    await screen.findByRole("table", { name: "Outstanding queue" }),
  ).toBeVisible();
  expect(
    screen.getByRole("table", { name: "Filtered posted allocation sources" }),
  ).toBeVisible();
  expect(
    screen.getAllByText("Demo data", { exact: true }).length,
  ).toBeGreaterThan(0);
  expect(
    fetchSpy.mock.calls.map(([url, init]) => [url, init?.method ?? "GET"]),
  ).toEqual([["/api/session", "GET"]]);
});
