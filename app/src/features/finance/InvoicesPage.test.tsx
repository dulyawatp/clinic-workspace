import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { delay, HttpResponse, http } from "msw";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { ROUTES } from "../../app/routes";
import { LOCALE_KEY } from "../../i18n/locale-storage";
import { server } from "../../test/msw/server";
import { NATIVE_BOOTSTRAP, nativeSession } from "../../test/network-spy";
import { renderWithDataRouter } from "../../test/render";
import { clearNativeCsrfToken } from "../../transport/native/session";
import { InvoicesPage } from "./InvoicesPage";

const SALES_INVOICE = "/api/resource/Sales%20Invoice";
const row = {
  name: "SINV-NATIVE-01",
  customer: "CUST-01",
  customer_name: "Example Billing Account",
  posting_date: "2026-10-12",
  currency: "USD",
  grand_total: 95.5,
  outstanding_amount: 50.25,
  docstatus: 1,
};

function open() {
  return renderWithDataRouter(
    [{ path: ROUTES.invoices, element: <InvoicesPage /> }],
    { role: "CAS", initialEntries: [ROUTES.invoices] },
  );
}

beforeEach(() => {
  localStorage.setItem(LOCALE_KEY, "en");
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  server.use(http.get(NATIVE_BOOTSTRAP, () => nativeSession("CAS", {})));
});

afterEach(() => {
  vi.unstubAllEnvs();
  vi.restoreAllMocks();
  clearNativeCsrfToken();
  localStorage.removeItem(LOCALE_KEY);
});

it("reads only submitted invoices with a positive balance and shows no native write controls", async () => {
  const fetchSpy = vi.spyOn(globalThis, "fetch");
  server.use(
    http.get(SALES_INVOICE, async ({ request }) => {
      const query = new URL(request.url).searchParams;
      expect(JSON.parse(query.get("filters") ?? "null")).toEqual([
        ["docstatus", "=", 1],
        ["outstanding_amount", ">", 0],
      ]);
      expect(query.get("limit_page_length")).toBe("26");
      expect(query.get("fields")).not.toMatch(/patient|clinic_hn/i);
      await delay(20);
      return HttpResponse.json({
        data: [{ ...row, patient: "Should not render" }],
      });
    }),
  );
  open();

  expect(screen.getByRole("status")).toHaveTextContent("Loading");
  const table = await screen.findByRole("table", { name: "Unpaid invoices" });
  expect(within(table).getByText(row.name)).toBeVisible();
  expect(within(table).getByText(row.posting_date)).toBeVisible();
  expect(within(table).getByText(/USD\s+50\.25/)).toBeVisible();
  expect(screen.queryByText("Should not render")).not.toBeInTheDocument();
  expect(screen.queryByText("Demo data")).not.toBeInTheDocument();
  expect(screen.getAllByRole("button")).toEqual([
    within(table).getByRole("button", { name: `View invoice details for ${row.name}` }),
  ]);
  expect(
    fetchSpy.mock.calls.map(([url, init]) => [
      String(url).split("?")[0],
      init?.method ?? "GET",
    ]),
  ).toEqual([
    [NATIVE_BOOTSTRAP, "GET"],
    [SALES_INVOICE, "GET"],
  ]);
  expect(fetchSpy.mock.lastCall?.[1]?.cache).toBe("no-store");
});

it("paginates the bounded read without rendering the lookahead on the first page", async () => {
  const requestedOffsets: string[] = [];
  server.use(
    http.get(SALES_INVOICE, ({ request }) => {
      const offset = new URL(request.url).searchParams.get("limit_start");
      if (offset === null) throw new Error("Missing Sales Invoice offset");
      requestedOffsets.push(offset);
      return HttpResponse.json({
        data:
          offset === "0"
            ? [
                ...Array.from({ length: 25 }, (_, index) => ({
                  ...row,
                  name: `INV-${index}`,
                })),
                row,
              ]
            : [row],
      });
    }),
  );
  open();

  const next = await screen.findByRole("button", { name: "Next" });
  expect(screen.queryByText(row.name)).not.toBeInTheDocument();
  await userEvent.click(next);
  expect(await screen.findByText(row.name)).toBeVisible();
  expect(screen.queryByText("INV-0")).not.toBeInTheDocument();
  expect(requestedOffsets).toEqual(["0", "25"]);
});

it("shows empty only after a successful list read", async () => {
  server.use(http.get(SALES_INVOICE, () => HttpResponse.json({ data: [] })));
  open();
  expect(
    await screen.findByText("No unpaid submitted invoices match."),
  ).toBeVisible();
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});

it.each([
  [403, "You don’t have permission to view unpaid invoices."],
  [503, "Unavailable"],
])(
  "shows the actual read failure for HTTP %s instead of fixtures or empty",
  async (status, message) => {
    server.use(
      http.get(SALES_INVOICE, () => new HttpResponse(null, { status })),
    );
    open();

    expect(await screen.findByRole("alert")).toHaveTextContent(message);
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
    expect(screen.queryByText("Demo data")).not.toBeInTheDocument();
  },
);

it("does not read invoices without the existing live cashier role", async () => {
  const fetchSpy = vi.spyOn(globalThis, "fetch");
  server.use(
    http.get(NATIVE_BOOTSTRAP, () =>
      nativeSession("REC", {
        "write.invoice.submit": "enabled",
      }),
    ),
  );
  open();

  expect(await screen.findByRole("alert")).toHaveTextContent(
    "You don’t have permission to view unpaid invoices.",
  );
  expect(screen.queryByTestId("invoice-write-form")).not.toBeInTheDocument();
  expect(fetchSpy.mock.calls.map(([url]) => url)).toEqual([NATIVE_BOOTSTRAP]);
});

it("keeps the non-native sample invoice page and makes no native invoice request", async () => {
  vi.stubEnv("VITE_CLINIC_NATIVE", "0");
  const fetchSpy = vi.spyOn(globalThis, "fetch");
  open();

  const table = await screen.findByRole("table", { name: "Sample invoices" });
  expect(within(table).getByText("SAMPLE-INV-DRAFT-01")).toBeVisible();
  expect(within(table).getByText("SAMPLE-INV-CANCELLED-01")).toBeVisible();
  expect(screen.getByText("Demo data", { exact: true })).toBeVisible();
  expect(
    fetchSpy.mock.calls.map(([url, init]) => [url, init?.method ?? "GET"]),
  ).toEqual([["/api/session", "GET"]]);
});
