import { fireEvent, screen, within } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { RequireSession } from "../../app/guards";
import { ROUTES } from "../../app/routes";
import { useSession } from "../../app/SessionProvider";
import { LOCALE_KEY } from "../../i18n/locale-storage";
import { server } from "../../test/msw/server";
import { NATIVE_BOOTSTRAP } from "../../test/network-spy";
import { renderWithFixtures } from "../../test/render";
import { clearNativeCsrfToken } from "../../transport/native/session";
import { ManagementHomePage } from "./ManagementHomePage";
import { ManagementReportsPage } from "./ManagementReportsPage";

const reportMethod = "/api/method/clinic_ui.api.manager_appointments.report";
const rows = (length: number, offset = 0) =>
  Array.from({ length }, (_, index) => ({
    reference: `APT-${offset + index + 1}`,
    date: "2026-11-30",
    status: "Scheduled",
    practitioner: null,
  }));
const message = {
  start: "2026-11-30",
  end: "2026-12-06",
  total: 28,
  status_counts: [{ status: "Scheduled", count: 26 }, { status: "Other", count: 2 }],
  rows: rows(25),
  offset: 0,
  limit: 25,
  filtered_total: 26,
};

beforeEach(() => {
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  localStorage.setItem(LOCALE_KEY, "en");
});
afterEach(() => {
  vi.unstubAllEnvs();
  clearNativeCsrfToken();
  localStorage.removeItem(LOCALE_KEY);
});

function bootstrap(
  roles = ["MGR"],
  epoch = "mgr-epoch",
  capabilities: Record<string, string> = {},
  enrolled = true,
) {
  return HttpResponse.json({
    message: {
      mode: "live",
      sessionEpoch: epoch,
      user: { id: "manager@example.test", displayName: "Manager", roles },
      ...(enrolled ? { eligibleWorkspaces: ["MGR", "PHA"] } : {}),
      capabilities,
      csrfToken: "native-csrf",
    },
  });
}

function Recheck() {
  const { refresh } = useSession();
  return <button onClick={() => void refresh()}>Check session</button>;
}

function open(path: string = ROUTES.managementReports) {
  renderWithFixtures(
    <>
      <Recheck />
      <RequireSession>
        <Routes>
          <Route path={ROUTES.management} element={<ManagementHomePage />} />
          <Route path={ROUTES.managementReports} element={<ManagementReportsPage />} />
        </Routes>
      </RequireSession>
    </>,
    { path, role: "MGR" },
  );
}

const draftCapability = "write.purchase_order.draft";
const editCapability = "write.purchase_order.edit";
const submitCapability = "write.purchase_order.submit";

it.each([
  ["draft only", { [draftCapability]: "enabled" }, true, false],
  ["submit only", { [submitCapability]: "enabled" }, false, true],
  ["edit only", { [editCapability]: "enabled" }, false, true],
  ["both", { [draftCapability]: "enabled", [submitCapability]: "enabled" }, true, true],
  ["read-only", { [draftCapability]: "read_only", [submitCapability]: "read_only" }, false, false],
  ["unknown", { "write.purchase_order.unknown": "enabled" }, false, false],
] as const)("shows only the published Manager PO actions: %s", async (_, capabilities, draft, actions) => {
  server.use(
    http.get(NATIVE_BOOTSTRAP, () => bootstrap(["MGR"], "mgr-epoch", capabilities)),
    http.get(reportMethod, () => HttpResponse.json({ message })),
  );
  open(ROUTES.management);

  const home = within(await screen.findByTestId("management-page"));
  expect(home.queryAllByRole("region", { name: "New draft purchase order (server)" })).toHaveLength(draft ? 1 : 0);
  expect(home.queryAllByRole("region", { name: "Inspect purchase orders" })).toHaveLength(draft ? 1 : 0);
  expect(home.queryAllByTestId("enrolled-purchase-order-actions")).toHaveLength(actions ? 1 : 0);
  expect(home.queryByTestId("purchase-submit-form")).not.toBeInTheDocument();
});

it.each([
  ["selected Pharmacy despite Manager enrollment", "PHA", true],
  ["selected Manager without enrollment", "MGR", false],
] as const)("hides all Manager PO actions for %s even with enabled capabilities", async (_, role, enrolled) => {
  server.use(http.get(NATIVE_BOOTSTRAP, () => bootstrap([role], "other-epoch", {
    [draftCapability]: "enabled",
    [editCapability]: "enabled",
    [submitCapability]: "enabled",
  }, enrolled)));
  open(ROUTES.management);

  const home = within(await screen.findByTestId("management-page"));
  expect(home.queryByRole("region", { name: "New draft purchase order (server)" })).not.toBeInTheDocument();
  expect(home.queryByRole("region", { name: "Inspect purchase orders" })).not.toBeInTheDocument();
  expect(home.queryByRole("region", { name: "Submit purchase order" })).not.toBeInTheDocument();
  expect(home.queryByTestId("enrolled-purchase-order-actions")).not.toBeInTheDocument();
});

it("uses the same clinic cohort and filters for Home, drilldown, and back; pages only the report", async () => {
  const seen: string[] = [];
  server.use(
    http.get(NATIVE_BOOTSTRAP, () => bootstrap()),
    http.get(reportMethod, ({ request }) => {
      const query = new URL(request.url).searchParams;
      seen.push([query.toString(), request.headers.get("X-Clinic-Workspace"), request.headers.get("X-Clinic-Session-Epoch")].join("|"));
      const offset = Number(query.get("offset"));
      return HttpResponse.json({ message: {
        ...message,
        ...(offset > 0 ? { offset, rows: rows(1, offset) } : {}),
      } });
    }),
  );
  open(`${ROUTES.management}?period=week&anchor=2026-12-02&status=Scheduled`);
  expect(await screen.findByText("26 of 28 appointments")).toBeVisible();
  expect(screen.getByText("Authorized clinic scope")).toBeVisible();
  expect(screen.queryByText("APT-1")).not.toBeInTheDocument();
  const link = screen.getByRole("link", { name: "View appointment report" });
  fireEvent.click(link);
  expect(await screen.findByText("26 of 28 appointments")).toBeVisible();
  const table = screen.getByRole("table", { name: "Appointment records" });
  expect(within(table).getAllByRole("columnheader").map((cell) => cell.textContent)).toEqual([
    "Visit reference", "Appointment date", "Status",
  ]);
  expect(within(table).getByText("APT-1").closest("a")).toBeNull();
  expect(within(screen.getByRole("combobox", { name: "Status" })).queryByRole("option", { name: "Other" })).not.toBeInTheDocument();
  expect(screen.queryByRole("link", { name: /export|csv/i })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /export|csv/i })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Next page" }));
  expect(await screen.findByText("APT-26")).toBeVisible();
  expect(screen.getByText("Showing 26–26 of 26")).toBeVisible();
  const same = "period=week&anchor=2026-12-02&status=Scheduled";
  expect(seen).toEqual([
    `${same}|MGR|mgr-epoch`,
    `${same}|MGR|mgr-epoch`,
    `${same}&offset=25|MGR|mgr-epoch`,
  ]);
  fireEvent.click(screen.getByRole("link", { name: "Clinic overview" }));
  expect(await screen.findByText("26 of 28 appointments")).toBeVisible();
  expect(screen.getByRole("combobox", { name: "Status" })).toHaveValue("Scheduled");
});

it("pins the server-resolved week for drilldown, status and paging; a new period uses site today again", async () => {
  const seen: string[] = [];
  server.use(
    http.get(NATIVE_BOOTSTRAP, () => bootstrap()),
    http.get(reportMethod, ({ request }) => {
      const query = new URL(request.url).searchParams;
      seen.push(query.toString());
      const offset = Number(query.get("offset"));
      const hasStatus = query.has("status");
      if (query.get("period") === "month") {
        return HttpResponse.json({ message: {
          ...message, start: "2026-12-01", end: "2026-12-31", total: 0, filtered_total: 0, status_counts: [], rows: [],
        } });
      }
      return HttpResponse.json({ message: {
        ...message,
        filtered_total: hasStatus ? 26 : 28,
        offset,
        rows: offset ? rows(1, offset) : message.rows,
      } });
    }),
  );
  open(ROUTES.management);
  const link = await screen.findByRole("link", { name: "View appointment report" });
  expect(link).toHaveAttribute("href", `${ROUTES.managementReports}?period=week&anchor=2026-11-30`);
  fireEvent.click(link);
  expect(await screen.findByText("Appointments: 28")).toBeVisible();
  fireEvent.change(screen.getByRole("combobox", { name: "Status" }), { target: { value: "Scheduled" } });
  expect(await screen.findByText("26 of 28 appointments")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "Next page" }));
  expect(await screen.findByText("APT-26")).toBeVisible();
  fireEvent.change(screen.getByRole("combobox", { name: "Period" }), { target: { value: "month" } });
  expect(await screen.findByText("No appointments in this period.")).toBeVisible();
  expect(seen).toEqual([
    "period=week",
    "period=week&anchor=2026-11-30",
    "period=week&anchor=2026-11-30&status=Scheduled",
    "period=week&anchor=2026-11-30&status=Scheduled&offset=25",
    "period=month&status=Scheduled",
  ]);
});

it("pins a direct unanchored report to the server-resolved period when returning to Clinic overview", async () => {
  const seen: string[] = [];
  server.use(
    http.get(NATIVE_BOOTSTRAP, () => bootstrap()),
    http.get(reportMethod, ({ request }) => {
      const query = new URL(request.url).searchParams;
      seen.push(query.toString());
      return HttpResponse.json({ message: { ...message, filtered_total: 28 } });
    }),
  );
  open();
  expect(await screen.findByText("Appointments: 28")).toBeVisible();
  const back = screen.getByRole("link", { name: "Clinic overview" });
  expect(back).toHaveAttribute("href", `${ROUTES.management}?period=week&anchor=2026-11-30`);
  fireEvent.click(back);
  expect(await screen.findByText("Appointments: 28")).toBeVisible();
  expect(seen).toEqual(["period=week", "period=week&anchor=2026-11-30"]);
});

it("drops the resolved breadcrumb immediately on period, explicit date, and workspace changes", async () => {
  let replacement = false;
  let release!: () => void;
  const delayed = new Promise<void>((resolve) => { release = resolve; });
  server.use(
    http.get(NATIVE_BOOTSTRAP, () => replacement ? bootstrap(["PHA"], "new-epoch") : bootstrap()),
    http.get(reportMethod, async ({ request }) => {
      const query = new URL(request.url).searchParams;
      if (query.get("period") === "week")
        return HttpResponse.json({ message: { ...message, filtered_total: 28 } });
      if (query.has("anchor")) await delayed;
      return HttpResponse.json({ message: {
        ...message, start: "2026-12-01", end: "2026-12-31", total: 0, filtered_total: 0, status_counts: [], rows: [],
      } });
    }),
  );
  open();
  const back = () => screen.getByRole("link", { name: "Clinic overview" });
  const date = () => screen.getByLabelText(/Date in period/);
  expect(await screen.findByText("Appointments: 28")).toBeVisible();
  expect(back()).toHaveAttribute("href", `${ROUTES.management}?period=week&anchor=2026-11-30`);
  fireEvent.change(screen.getByRole("combobox", { name: "Period" }), { target: { value: "month" } });
  expect(back()).toHaveAttribute("href", `${ROUTES.management}?period=month`);
  expect(await screen.findByText("No appointments in this period.")).toBeVisible();
  expect(back()).toHaveAttribute("href", `${ROUTES.management}?period=month&anchor=2026-12-01`);
  fireEvent.change(date(), { target: { value: "2026-12-10" } });
  expect(back()).toHaveAttribute("href", `${ROUTES.management}?period=month&anchor=2026-12-10`);
  fireEvent.change(date(), { target: { value: "" } });
  expect(back()).toHaveAttribute("href", `${ROUTES.management}?period=month`);
  expect(await screen.findByText("No appointments in this period.")).toBeVisible();
  replacement = true;
  fireEvent.click(screen.getByRole("button", { name: "Check session" }));
  expect(await screen.findByText("Unavailable")).toBeVisible();
  expect(back()).toHaveAttribute("href", `${ROUTES.management}?period=month`);
  release();
});

it("pins the reported week when paging and filtering from a direct unanchored report", async () => {
  const seen: string[] = [];
  server.use(
    http.get(NATIVE_BOOTSTRAP, () => bootstrap()),
    http.get(reportMethod, ({ request }) => {
      const query = new URL(request.url).searchParams;
      seen.push(query.toString());
      const offset = Number(query.get("offset"));
      return HttpResponse.json({ message: {
        ...message,
        filtered_total: query.has("status") ? 26 : 28,
        ...(offset ? { offset, rows: rows(1, offset) } : {}),
      } });
    }),
  );
  open(`${ROUTES.managementReports}?status=Scheduled`);
  fireEvent.click(await screen.findByRole("button", { name: "Next page" }));
  expect(await screen.findByText("APT-26")).toBeVisible();
  fireEvent.change(screen.getByRole("combobox", { name: "Status" }), { target: { value: "" } });
  expect(await screen.findByText("Appointments: 28")).toBeVisible();
  expect(seen).toEqual([
    "period=week&status=Scheduled",
    "period=week&anchor=2026-11-30&status=Scheduled&offset=25",
    "period=week&anchor=2026-11-30",
  ]);
});

it.each([
  ["patient field", { rows: [{ ...message.rows[0], patient: "do not show" }, ...message.rows.slice(1)] }],
  ["company field", { company: "do not show" }],
  ["short page", { rows: message.rows.slice(1) }],
  ["contradictory counts", { total: 29 }],
  ["wrong week", { start: "2026-12-01", end: "2026-12-07" }],
])("refuses a malformed report with %s", async (_label, patch) => {
  server.use(
    http.get(NATIVE_BOOTSTRAP, () => bootstrap()),
    http.get(reportMethod, () => HttpResponse.json({ message: { ...message, ...patch } })),
  );
  open(`${ROUTES.managementReports}?status=Scheduled`);
  expect(await screen.findByText("Couldn’t load appointment data.")).toBeVisible();
  expect(screen.queryByRole("table")).not.toBeInTheDocument();
  expect(screen.queryByText("do not show")).not.toBeInTheDocument();
});

it.each([
  [200, "No appointments in this period."],
  [403, "You don’t have access to this appointment report."],
  [503, "Couldn’t load appointment data."],
])("distinguishes response %s from success with rows", async (status, text) => {
  server.use(
    http.get(NATIVE_BOOTSTRAP, () => bootstrap()),
    http.get(reportMethod, ({ request }) => {
      expect(new URL(request.url).search).toBe("?period=week");
      return HttpResponse.json({
        message: { ...message, total: 0, filtered_total: 0, status_counts: [], rows: [] },
      }, { status });
    }),
  );
  open();
  expect(await screen.findByText(text)).toBeVisible();
  expect(screen.queryByRole("table")).not.toBeInTheDocument();
  expect(screen.queryByTestId("sample-banner")).not.toBeInTheDocument();
});

it("aborts in-flight rows and does not refetch for a replacement non-MGR workspace", async () => {
  let replacement = false;
  let signal: AbortSignal | undefined;
  let release!: () => void;
  const delayed = new Promise<void>((resolve) => { release = resolve; });
  server.use(
    http.get(NATIVE_BOOTSTRAP, () => replacement ? bootstrap(["PHA"], "new-epoch") : bootstrap()),
    http.get(reportMethod, async ({ request }) => {
      signal = request.signal;
      await delayed;
      return HttpResponse.json({ message });
    }),
  );
  open(`${ROUTES.managementReports}?status=Scheduled`);
  expect(await screen.findByText("Loading appointment data…")).toBeVisible();
  await vi.waitFor(() => expect(signal).toBeDefined());
  replacement = true;
  fireEvent.click(screen.getByRole("button", { name: "Check session" }));
  expect(await screen.findByText("Unavailable")).toBeVisible();
  expect(signal?.aborted).toBe(true);
  release();
  expect(screen.queryByText("APT-1")).not.toBeInTheDocument();
});
