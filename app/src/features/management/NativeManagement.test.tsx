import { screen, within } from "@testing-library/react";
import { http } from "msw";
import type { ReactElement } from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { RequireSession } from "../../app/guards";
import { ROUTES } from "../../app/routes";
import type { CapabilityMap } from "../../domain/capability";
import { LOCALE_KEY } from "../../i18n/locale-storage";
import { server } from "../../test/msw/server";
import { NATIVE_BOOTSTRAP, nativeSession } from "../../test/network-spy";
import { renderWithFixtures } from "../../test/render";
import { clearNativeCsrfToken } from "../../transport/native/session";
import { ManagementHomePage } from "./ManagementHomePage";
import { ManagementReportsPage } from "./ManagementReportsPage";

beforeEach(() => {
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  localStorage.setItem(LOCALE_KEY, "en");
});

afterEach(() => {
  vi.unstubAllEnvs();
  vi.restoreAllMocks();
  clearNativeCsrfToken();
  localStorage.removeItem(LOCALE_KEY);
});

function open(page: ReactElement, path: string, caps: CapabilityMap) {
  server.use(http.get(NATIVE_BOOTSTRAP, () => nativeSession("MGR", caps)));
  const fetchSpy = vi.spyOn(globalThis, "fetch");
  renderWithFixtures(<RequireSession>{page}</RequireSession>, {
    path,
    role: "MGR",
  });
  return () => {
    expect(
      fetchSpy.mock.calls.map(([url, init]) => [url, init?.method ?? "GET"]),
    ).toEqual([[NATIVE_BOOTSTRAP, "GET"]]);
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
  "native MGR-01 replaces sample figures and preserves existing Owner staff gate (%s)",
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
    const staff = screen.queryByRole("link", { name: "Staff & roles" });
    if (state === "enabled")
      expect(staff).toHaveAttribute("href", ROUTES.ownerStaff);
    else expect(staff).not.toBeInTheDocument();
    expectNoSampleReport();
    expectNoRequests();
  },
);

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
