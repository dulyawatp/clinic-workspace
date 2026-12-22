import { fireEvent, screen, within } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { appRoutes } from "../../app/router";
import { ROUTES } from "../../app/routes";
import { LOCALE_KEY } from "../../i18n/locale-storage";
import { server } from "../../test/msw/server";
import { NATIVE_BOOTSTRAP, nativeSession } from "../../test/network-spy";
import { renderWithDataRouter } from "../../test/render";
import { clearNativeCsrfToken } from "../../transport/native/session";

const payablesMethod = "/api/method/clinic_ui.api.manager_payables.report";
const appointmentsMethod = "/api/method/clinic_ui.api.manager_appointments.report";
const payablesPath = `${ROUTES.managementReports}?tab=payables`;
const paid = {
  invoice: "PINV-PAID",
  supplier: "SUP-002",
  posting_date: "2026-12-22",
  due_date: null,
  currency: "JPY",
  grand_total: 2500,
  outstanding_amount: 0,
};

beforeEach(() => {
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  localStorage.setItem(LOCALE_KEY, "en");
  server.use(http.get(NATIVE_BOOTSTRAP, () => nativeSession("MGR", {}, [])));
});

afterEach(() => {
  vi.unstubAllEnvs();
  vi.restoreAllMocks();
  clearNativeCsrfToken();
  localStorage.removeItem(LOCALE_KEY);
});

function open(path = payablesPath) {
  return renderWithDataRouter(appRoutes, { initialEntries: [path], role: "MGR" });
}

it("opens purchase payables from Home when the appointment report is forbidden", async () => {
  const requests: unknown[] = [];
  server.use(
    http.get(appointmentsMethod, () => new HttpResponse(null, { status: 403 })),
    http.get(payablesMethod, ({ request }) => {
      requests.push([
        request.method, new URL(request.url).search,
        request.headers.get("X-Clinic-Workspace"), request.headers.get("X-Clinic-Session-Epoch"),
      ]);
      return HttpResponse.json({
        message: { company: "Example Clinic", offset: 0, has_more: false, rows: [paid] },
      });
    }),
  );

  open(ROUTES.management);
  expect(await screen.findByText("You don’t have access to this appointment report.")).toBeVisible();
  expect(requests).toEqual([]);
  fireEvent.click(screen.getByRole("link", { name: "Purchase payables" }));
  const report = within(await screen.findByRole("region", { name: "Purchase payables" }));
  expect(await report.findByText("Example Clinic")).toBeVisible();
  const table = within(report.getByRole("table"));
  for (const value of ["PINV-PAID", "SUP-002", "22/12/2026", "Not set", "JPY 2,500", "JPY 0"]) {
    expect(table.getByRole("cell", { name: value })).toBeVisible();
  }
  expect(screen.queryByText("You don’t have access to this appointment report.")).not.toBeInTheDocument();
  expect(requests).toEqual([["GET", "", "MGR", "native-epoch"]]);
});

it("pages in server order and only sends the server offset, even with unrelated route parameters", async () => {
  const queries: string[] = [];
  const rows = Array.from({ length: 25 }, (_, index) => ({
    ...paid, invoice: `PINV-${25 - index}`,
  }));
  server.use(http.get(payablesMethod, ({ request }) => {
    const { search } = new URL(request.url);
    queries.push(search);
    return HttpResponse.json({ message: search === "?offset=25"
      ? { company: "Example Clinic", offset: 25, has_more: false, rows: [{
        ...paid, invoice: "PINV-OLDER", currency: "USD", due_date: "2027-01-22",
        grand_total: 30.125, outstanding_amount: 15.005,
      }] }
      : { company: "Example Clinic", offset: 0, has_more: true, rows },
    });
  }));

  open(`${payablesPath}&period=month&company=Other&offset=75`);
  const firstTable = await screen.findByRole("table");
  const invoices = within(firstTable).getAllByRole("cell", { name: /^PINV-/ });
  expect(invoices[0]).toHaveTextContent("PINV-25");
  expect(invoices[24]).toHaveTextContent("PINV-1");
  expect(screen.getByRole("button", { name: "Previous page" })).toBeDisabled();
  fireEvent.click(screen.getByRole("button", { name: "Next page" }));
  const older = (await screen.findByRole("cell", { name: "PINV-OLDER" })).closest("tr")!;
  for (const value of ["22/01/2027", "USD 30.125", "USD 15.005"]) {
    expect(within(older).getByRole("cell", { name: value })).toBeVisible();
  }
  expect(screen.queryByText("PINV-25")).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Next page" })).toBeDisabled();
  fireEvent.click(screen.getByRole("button", { name: "Previous page" }));
  expect(await screen.findByText("PINV-25")).toBeVisible();
  expect(queries).toEqual(["", "?offset=25", ""]);
});

it("offers retry after a failed page and shows an empty report without an empty table", async () => {
  let requests = 0;
  server.use(http.get(payablesMethod, () => {
    requests += 1;
    return requests === 1
      ? HttpResponse.json({ exception: "Private upstream diagnostics" }, { status: 503 })
      : HttpResponse.json({ message: { company: "Example Clinic", offset: 0, has_more: false, rows: [] } });
  }));
  open();
  expect(await screen.findByText("Couldn’t load purchase invoices.")).toHaveAttribute("role", "alert");
  expect(screen.queryByText("Private upstream diagnostics")).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(await screen.findByText("No submitted purchase invoices.")).toBeVisible();
  expect(screen.getByText("Example Clinic")).toBeVisible();
  expect(screen.queryByRole("table")).not.toBeInTheDocument();
  expect(requests).toBe(2);
});

it("shows forbidden without records or a retry action", async () => {
  server.use(http.get(payablesMethod, () => new HttpResponse(null, { status: 403 })));
  open();
  expect(await screen.findByText("You don’t have access to this purchase payables report.")).toHaveAttribute("role", "alert");
  expect(screen.queryByRole("table")).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Try again" })).not.toBeInTheDocument();
});

it.each([
  { posting_date: "2026-02-30" },
  { due_date: "2027-01-22T00:00:00Z" },
  { grand_total: "2500" },
  { outstanding_amount: "OVERFLOW" },
])("rejects an invalid row as a report failure: %j", async (patch) => {
  server.use(http.get(payablesMethod, () => new HttpResponse(
    JSON.stringify({ message: {
      company: "Example Clinic", offset: 0, has_more: false, rows: [{ ...paid, ...patch }],
    } }).replace('"OVERFLOW"', "1e400"),
    { headers: { "Content-Type": "application/json" } },
  )));
  open();
  expect(await screen.findByText("Couldn’t load purchase invoices.")).toBeVisible();
  expect(screen.queryByText("PINV-PAID")).not.toBeInTheDocument();
});

it("aborts a delayed page when the manager session is replaced", async () => {
  let replaced = false;
  let requestSignal: AbortSignal | undefined;
  let release!: () => void;
  const delayed = new Promise<void>((resolve) => { release = resolve; });
  server.use(
    http.get(NATIVE_BOOTSTRAP, () => replaced ? nativeSession("PHA", {}, []) : nativeSession("MGR", {}, [])),
    http.get(payablesMethod, async ({ request }) => {
      requestSignal = request.signal;
      await delayed;
      return HttpResponse.json({ message: { company: "Old Clinic", offset: 0, has_more: false, rows: [paid] } });
    }),
  );
  try {
    open();
    await screen.findByText("Loading purchase invoices…");
    await vi.waitFor(() => expect(requestSignal).toBeDefined());
    vi.spyOn(document, "visibilityState", "get").mockReturnValue("visible");
    replaced = true;
    fireEvent(window, new Event("focus"));
    await vi.waitFor(() => expect(requestSignal?.aborted).toBe(true));
    expect(screen.queryByRole("region", { name: "Purchase payables" })).not.toBeInTheDocument();
    expect(screen.queryByText("Old Clinic")).not.toBeInTheDocument();
  } finally {
    release();
  }
});
