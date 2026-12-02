import { screen, within } from "@testing-library/react";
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
  expect(
    fetchSpy.mock.calls.map(([url, init]) => [url, init?.method ?? "GET"]),
  ).toEqual([[NATIVE_BOOTSTRAP, "GET"]]);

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
    [SALES_INVOICE, "GET"],
  ]);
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
