import { act, fireEvent, screen, within } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import type { ReactElement } from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { RequireSession } from "../../app/guards";
import { appRoutes } from "../../app/router";
import { ROUTES } from "../../app/routes";
import type { CapabilityMap } from "../../domain/capability";
import type { StaffAction } from "../../domain/session";
import { LOCALE_KEY } from "../../i18n/locale-storage";
import { server } from "../../test/msw/server";
import { NATIVE_BOOTSTRAP, nativeSession } from "../../test/network-spy";
import { renderWithDataRouter, renderWithFixtures } from "../../test/render";
import { clearNativeCsrfToken } from "../../transport/native/session";
import { ManagementHomePage } from "./ManagementHomePage";
import { ManagementReportsPage } from "./ManagementReportsPage";

const reportMethod = "/api/method/clinic_ui.api.manager_appointments.report";
const financeMethod = "/api/method/clinic_ui.api.manager_finance.report";

beforeEach(() => {
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  localStorage.setItem(LOCALE_KEY, "en");
  server.use(http.get(financeMethod, () => HttpResponse.json({ message: {
    state: "unpublished", today: "2026-12-22", start: "2026-12-22", end: "2026-12-22",
    revision: "a".repeat(64),
  } })));
});

afterEach(() => {
  vi.unstubAllEnvs();
  vi.restoreAllMocks();
  clearNativeCsrfToken();
  localStorage.removeItem(LOCALE_KEY);
});

function open(page: ReactElement, path: string, caps: CapabilityMap, staffActions?: StaffAction[]) {
  server.use(http.get(NATIVE_BOOTSTRAP, () => nativeSession("MGR", caps, staffActions)));
  const fetchSpy = vi.spyOn(globalThis, "fetch");
  renderWithFixtures(<RequireSession>{page}</RequireSession>, {
    path,
    role: "MGR",
  });
  return (allowFinance = false) => {
    expect(
      fetchSpy.mock.calls.map(([url, init]) => [url, init?.method ?? "GET"]),
    ).toEqual([[NATIVE_BOOTSTRAP, "GET"], ...(allowFinance ? [[financeMethod, "GET"]] : [])]);
  };
}

function expectNoSampleReport() {
  expect(screen.queryByTestId("sample-banner")).not.toBeInTheDocument();
  expect(document.querySelector("[data-manager-kpi]")).not.toBeInTheDocument();
  expect(screen.queryByRole("table")).not.toBeInTheDocument();
  expect(screen.queryByRole("img")).not.toBeInTheDocument();
  expect(screen.queryByRole("combobox")).not.toBeInTheDocument();
  expect(screen.queryByRole("button")).not.toBeInTheDocument();
}

it.each(["read_only", "enabled"] as const)(
  "native MGR-01 replaces sample figures and ignores the legacy Owner marker (%s)",
  async (state) => {
    const expectNoRequests = open(<ManagementHomePage />, ROUTES.management, {
      "read.report": "enabled",
      "write.owner.staff": state,
    });
    expect(
      await screen.findByRole("heading", { name: "Clinic overview" }),
    ).toBeVisible();
    const reporting = screen.getByRole("region", {
      name: "Management reports",
    });
    expect(within(reporting).getByText("Unavailable")).toBeVisible();
    expect(
      screen.getByRole("link", { name: "Batches & expiry" }),
    ).toHaveAttribute("href", ROUTES.pharmacyBatches);
    expect(
      screen.getByRole("link", { name: "Balances & ledger" }),
    ).toHaveAttribute("href", ROUTES.pharmacyBalances);
    expect(screen.queryByRole("link", { name: "Staff & roles" })).not.toBeInTheDocument();
    expectNoSampleReport();
    expectNoRequests();
  },
);

it("links the shared staff route from MGR-01 when a staff action is advertised", async () => {
  // Invalid appointment filters keep this test focused on navigation and
  // prevent the independent appointment report from sending a request.
  const expectNoRequests = open(
    <ManagementHomePage />, `${ROUTES.management}?period=invalid`, {}, ["create"],
  );
  expect(await screen.findByRole("link", { name: "Staff & roles" })).toHaveAttribute("href", ROUTES.ownerStaff);
  expectNoRequests(true);
});

it("native MGR-02 does not offer report rows or export even on the former exports tab", async () => {
  const expectNoRequests = open(
    <ManagementReportsPage />,
    `${ROUTES.managementReports}?tab=exports&period=month`,
    { "read.report": "enabled" },
  );
  expect(
    await screen.findByRole("heading", { name: "Management reports" }),
  ).toBeVisible();
  expect(screen.getByText("Unavailable")).toBeVisible();
  expect(screen.getByRole("link", { name: "Clinic overview" })).toHaveAttribute(
    "href",
    ROUTES.management,
  );
  expect(
    screen.queryByRole("link", { name: /export|csv/i }),
  ).not.toBeInTheDocument();
  expectNoSampleReport();
  expectNoRequests();
});

it.each([
  {
    locale: "en", overviewQuery: "?period=month&anchor=2026-12-12&status=Cancelled",
    start: "2026-12-01", end: "2026-12-31", reportQuery: "?period=month&anchor=2026-12-12&status=Checked+In",
    group: "Status counts for the full period", status: "Checked in", other: "Other", zero: "Cancelled",
    records: "Appointment records", statusField: "Status", overview: "Clinic overview",
  },
  {
    locale: "th", overviewQuery: "",
    start: "2026-11-30", end: "2026-12-06", reportQuery: "?period=week&anchor=2026-11-30&status=Checked+In",
    group: "จำนวนนัดหมายตามสถานะตลอดช่วงที่เลือก", status: "ลงทะเบียนมาถึงแล้ว", other: "อื่น ๆ", zero: "ยกเลิก",
    records: "รายการนัดหมาย", statusField: "สถานะ", overview: "ภาพรวมคลินิก",
  },
])("opens the matching native report and preserves history ($locale)", async ({
  locale, overviewQuery, start, end, reportQuery, group, status, other, zero, records, statusField, overview,
}) => {
  localStorage.setItem(LOCALE_KEY, locale);
  const reportRequests: Array<[string, string | null, string | null]> = [];
  server.use(
    http.get(NATIVE_BOOTSTRAP, () => nativeSession("MGR", {}, [])),
    http.get(reportMethod, ({ request }) => {
      const { search, searchParams } = new URL(request.url);
      reportRequests.push([search, request.headers.get("X-Clinic-Workspace"), request.headers.get("X-Clinic-Session-Epoch")]);
      const cancelled = searchParams.get("status") === "Cancelled";
      const rows = cancelled ? [] : Array.from({ length: 25 }, (_, index) => ({
        reference: `SYNTHETIC-${index + 1}`, date: start, status: "Checked In", practitioner: null,
      }));
      return HttpResponse.json({ message: {
        start, end, total: 28, rows, offset: 0, limit: 25,
        filtered_total: cancelled ? 0 : searchParams.has("status") ? 26 : 28,
        status_counts: [
          { status: "Checked In", count: 26 }, { status: "Other", count: 2 }, { status: "Cancelled", count: 0 },
        ],
      } });
    }),
  );
  const { router } = renderWithDataRouter(appRoutes, {
    initialEntries: [`${ROUTES.management}${overviewQuery}`], role: "MGR",
  });
  const buckets = within(await screen.findByRole("group", { name: group }));
  const link = buckets.getByRole("link", { name: `${status} 26` });
  expect(link).toHaveAttribute("href", `${ROUTES.managementReports}${reportQuery}`);
  expect(buckets.getByText(other).closest("a")).toBeNull();
  expect(buckets.getByText(zero).closest("a")).toBeNull();
  expect(buckets.getByText("0")).toBeVisible();
  expect(screen.queryByText("SYNTHETIC-1")).not.toBeInTheDocument();

  fireEvent.click(link);
  const report = within(await screen.findByTestId("management-reports"));
  const table = await report.findByRole("table", { name: records });
  expect(within(table).getByText("SYNTHETIC-1")).toBeVisible();
  expect(within(table).getByText("SYNTHETIC-25")).toBeVisible();
  expect(report.getByRole("combobox", { name: statusField })).toHaveValue("Checked In");
  expect(report.getByRole("link", { name: overview })).toHaveAttribute("href", `${ROUTES.management}${reportQuery}`);
  expect(router.state.location).toMatchObject({ pathname: ROUTES.managementReports, search: reportQuery });
  expect(reportRequests[1]).toEqual([reportQuery, "MGR", "native-epoch"]);

  await act(async () => router.navigate(-1));
  expect(await screen.findByRole("link", { name: `${status} 26` })).toBeVisible();
  expect(router.state.location).toMatchObject({ pathname: ROUTES.management, search: overviewQuery });
  await act(async () => router.navigate(1));
  expect(await screen.findByRole("table", { name: records })).toBeVisible();
  expect(router.state.location).toMatchObject({ pathname: ROUTES.managementReports, search: reportQuery });
});

it.each([
  [200, "No appointments in this period."],
  [403, "You don’t have access to this appointment report."],
])("does not offer status drilldowns on an empty or denied overview (%s)", async (status, notice) => {
  server.use(
    http.get(NATIVE_BOOTSTRAP, () => nativeSession("MGR", {}, [])),
    http.get(reportMethod, () => HttpResponse.json({
      message: {
        start: "2026-11-30", end: "2026-12-06", total: 0, status_counts: [], rows: [],
        offset: 0, limit: 25, filtered_total: 0,
      },
    }, { status })),
  );
  renderWithDataRouter(appRoutes, { initialEntries: [ROUTES.management], role: "MGR" });
  expect(await screen.findByText(notice)).toBeVisible();
  expect(screen.queryByRole("group", { name: "Status counts for the full period" })).not.toBeInTheDocument();
  if (status === 403) expect(screen.queryByRole("link", { name: "View appointment report" })).not.toBeInTheDocument();
});
