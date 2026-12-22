import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { appRoutes } from "../../app/router";
import { ROUTES } from "../../app/routes";
import { LOCALE_KEY } from "../../i18n/locale-storage";
import { server } from "../../test/msw/server";
import { NATIVE_BOOTSTRAP, nativeSession } from "../../test/network-spy";
import { renderWithDataRouter } from "../../test/render";
import { clearNativeCsrfToken } from "../../transport/native/session";

const method = "/api/method/clinic_ui.api.manager_finance.";
const today = "2026-12-22";
const yesterday = "2026-12-21";
const totals = {
  invoiced: "2880.00", received: "2880.00", outstanding: "0.00",
  invoiced_count: 4, received_count: 4, outstanding_count: 0,
  channels: [{ mode: "Cash", count: 3, amount: "1560.00" }, { mode: "Card", count: 1, amount: "1320.00" }],
  categories: [{ category: "consultation", count: 4, amount: "2880.00" }],
};
const revision = "a".repeat(64);
function scope(start = today, end = start, rev = revision) {
  return { start, end, today, revision: rev };
}
function ready(start = today, rev = revision) {
  return { ...scope(start, start, rev), state: "ready", published_at: `${today}T12:35:00+07:00`,
    currency: "THB", totals, days: [{ date: start, ...totals }] };
}
function open(role: "MGR" | "CAS" = "MGR") {
  server.use(
    http.get(NATIVE_BOOTSTRAP, () => nativeSession(role, {}, [])),
    http.get("/api/method/clinic_ui.api.manager_appointments.report", () => new HttpResponse(null, { status: 503 })),
    http.get("/api/method/clinic_ui.api.cashier_appointment_billing.queue", () => new HttpResponse(null, { status: 503 })),
  );
  return renderWithDataRouter(appRoutes, {
    initialEntries: [role === "MGR" ? ROUTES.management : ROUTES.cashier], role,
  }).router;
}

beforeEach(() => {
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  localStorage.setItem(LOCALE_KEY, "en");
});
afterEach(() => {
  vi.unstubAllEnvs();
  clearNativeCsrfToken();
  localStorage.removeItem(LOCALE_KEY);
});

it("opens a selected metric, channel and day without losing the overview period or focus on Back", async () => {
  const queries: string[] = [];
  server.use(http.get(`${method}report`, ({ request }) => {
    const url = new URL(request.url);
    queries.push(url.search);
    return HttpResponse.json({ message: ready(url.searchParams.get("start") ?? today) });
  }));
  const router = open();
  const period = await screen.findByRole("combobox", { name: "Finance period" });
  await waitFor(() => expect(period).toBeEnabled());
  fireEvent.change(period, { target: { value: "yesterday" } });
  await screen.findByRole("link", { name: "21/12/2026" });
  const received = screen.getByRole("link", { name: /Received.*2,880.00/ });
  fireEvent.click(received);
  expect(await screen.findByRole("heading", { name: "Received" })).toBeVisible();
  const cash = screen.getByRole("link", { name: /Cash.*1,560.00/ });
  expect(cash.getAttribute("href")).not.toContain("Cash");
  fireEvent.click(cash);
  expect(await screen.findByRole("heading", { name: "Cash" })).toBeVisible();
  fireEvent.click(screen.getByRole("link", { name: "21/12/2026" }));
  expect(await screen.findByRole("heading", { name: "21/12/2026" })).toBeVisible();
  await act(async () => { await router.navigate(-3); });
  expect(await screen.findByRole("combobox", { name: "Finance period" })).toHaveValue("yesterday");
  expect(await screen.findByRole("link", { name: /Received.*2,880.00/ })).toHaveFocus();
  expect(queries).toContain("?start=2026-12-21&end=2026-12-21");
});

it("shows verified category totals and the zero outstanding balance as of publication", async () => {
  server.use(http.get(`${method}report`, () => HttpResponse.json({ message: ready() })));
  const router = open();
  fireEvent.click(await screen.findByRole("link", { name: /Invoiced.*2,880.00/ }));
  expect(await screen.findByText("Consultation")).toBeVisible();
  await act(async () => { await router.navigate(-1); });
  fireEvent.click(await screen.findByRole("link", { name: /Outstanding.*0.00/ }));
  expect(await screen.findByText(/balance as of publication/i)).toBeVisible();
  expect(screen.getByRole("link", { name: "22/12/2026" })).toBeVisible();
});

it.each([
  ["unpublished", /not been published/i],
  ["incomplete", /coverage is incomplete/i],
  ["stale", /newer publication overlaps/i],
  ["denied", /do not have access/i],
])("withholds totals when the report is %s", async (state, note) => {
  server.use(http.get(`${method}report`, () => state === "denied"
    ? new HttpResponse(null, { status: 403 })
    : HttpResponse.json({ message: { ...scope(), state } })));
  open();
  expect(await screen.findByText(note)).toBeVisible();
  expect(screen.queryByRole("link", { name: /Outstanding.*0.00/ })).not.toBeInTheDocument();
});

it("prompts for a read-only reload rather than replacing the revision mid-drilldown", async () => {
  let changed = false;
  server.use(http.get(`${method}report`, () => HttpResponse.json({
    message: ready(today, changed ? "b".repeat(64) : revision),
  })));
  open();
  const metric = await screen.findByRole("link", { name: /Received.*2,880.00/ });
  changed = true;
  fireEvent.click(metric);
  expect(await screen.findByText(/publication changed/i)).toBeVisible();
  expect(screen.queryByText(/2,880.00/)).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Reload published totals" }));
  expect(await screen.findByRole("heading", { name: "Received" })).toBeVisible();
});

it("publishes only once after an authorized preview and rechecks without replay when the outcome is unknown", async () => {
  const writes: unknown[] = [];
  let previews = 0;
  server.use(
    http.get(`${method}preview`, () => {
      previews++;
      return HttpResponse.json({ message: { ...scope(), state: previews === 1 ? "unpublished" : "ready" } });
    }),
    http.post(`${method}publish`, async ({ request }) => {
      expect(request.headers.get("X-Frappe-CSRF-Token")).toBe("native-csrf");
      writes.push(await request.json());
      return new HttpResponse(null, { status: 503 });
    }),
  );
  open("CAS");
  const refresh = await screen.findByRole("button", { name: "Refresh published totals" });
  expect(writes).toHaveLength(0);
  fireEvent.click(refresh);
  expect(await screen.findByText(/could not confirm the refresh/i)).toBeVisible();
  expect(screen.queryByRole("button", { name: "Refresh published totals" })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Check publication status" }));
  const region = screen.getByRole("region", { name: "Publish finance totals" });
  expect(await within(region).findByText(/period is published/i)).toBeVisible();
  expect(writes).toEqual([{ start: today, end: today, revision }]);
});

it("does not offer publication controls to a cashier denied by the preview", async () => {
  server.use(http.get(`${method}preview`, () => new HttpResponse(null, { status: 403 })));
  open("CAS");
  expect(await screen.findByText(/do not have access/i)).toBeVisible();
  expect(screen.queryByRole("button", { name: "Refresh published totals" })).not.toBeInTheDocument();
});

it("requires a fresh preview after a competing publication blocks a refresh", async () => {
  let reads = 0;
  let writes = 0;
  server.use(
    http.get(`${method}preview`, () => {
      reads++;
      return HttpResponse.json({ message: { ...scope(), state: "ready" } });
    }),
    http.post(`${method}publish`, () => {
      writes++;
      return HttpResponse.json({ message: { ...scope(), state: "stale" } });
    }),
  );
  open("CAS");
  fireEvent.click(await screen.findByRole("button", { name: "Refresh published totals" }));
  expect(await screen.findByText(/changed before the refresh/i)).toBeVisible();
  expect(screen.queryByRole("button", { name: "Refresh published totals" })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Check publication status" }));
  expect(await screen.findByRole("button", { name: "Refresh published totals" })).toBeEnabled();
  expect([reads, writes]).toEqual([2, 1]);
});

it("renders published zeroes when the selected custom period has no financial activity", async () => {
  const empty = {
    invoiced: "0", received: "0", outstanding: "0", channels: [], categories: [],
    invoiced_count: 0, received_count: 0, outstanding_count: 0,
  };
  const queries: string[] = [];
  server.use(http.get(`${method}report`, ({ request }) => {
    const url = new URL(request.url);
    queries.push(url.search);
    if (!url.search) return HttpResponse.json({ message: { ...scope(), state: "unpublished" } });
    return HttpResponse.json({ message: {
      ...ready(), ...scope(yesterday, today), totals: empty,
      days: [{ ...empty, date: yesterday }, { ...empty, date: today }],
    } });
  }));
  open();
  const period = await screen.findByRole("combobox", { name: "Finance period" });
  await waitFor(() => expect(period).toBeEnabled());
  fireEvent.change(period, { target: { value: "custom" } });
  fireEvent.change(screen.getByLabelText("From"), { target: { value: yesterday } });
  fireEvent.click(screen.getByRole("button", { name: "Apply dates" }));
  expect(await screen.findByRole("link", { name: /Invoiced.*THB 0.00/ })).toBeVisible();
  expect(screen.getByText("No payments in this period.")).toBeVisible();
  expect(queries).toEqual(["", "?start=2026-12-21&end=2026-12-22"]);
});
