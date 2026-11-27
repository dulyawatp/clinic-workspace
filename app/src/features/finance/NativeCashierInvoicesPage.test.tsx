import { act, screen, within } from "@testing-library/react";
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

const resource = "/api/resource/Sales%20Invoice";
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

function open() {
  return renderWithDataRouter(
    [{ path: ROUTES.invoices, element: <><RefreshSession /><NativeCashierInvoicesPage /></> }],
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
  );
});

afterEach(() => {
  vi.unstubAllEnvs();
  vi.restoreAllMocks();
  localStorage.removeItem(LOCALE_KEY);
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
