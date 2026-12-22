import { screen, within } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import type { ReactElement } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ROUTES } from "../../app/routes";
import type { RoleCode } from "../../domain/capability";
import { AdminClinicalPage } from "../admin/AdminClinicalPage";
import { AdminHomePage } from "../admin/AdminHomePage";
import { AdminSettingsPage } from "../admin/AdminSettingsPage";
import { AdminSystemPage } from "../admin/AdminSystemPage";
import { AdminUsersPage } from "../admin/AdminUsersPage";
import { CashierPage } from "../finance/CashierPage";
import { InvoicesPage } from "../finance/InvoicesPage";
import { ManagementHomePage } from "../management/ManagementHomePage";
import { ManagementReportsPage } from "../management/ManagementReportsPage";
import { PharmacyPurchasingPage } from "../pharmacy/PharmacyPurchasingPage";
import { PharmacyReceivePage } from "../pharmacy/PharmacyReceivePage";
import { SystemStatesPage } from "../system/SystemStatesPage";
import { server } from "../../test/msw/server";
import { NATIVE_BOOTSTRAP, nativeSession, postSpy } from "../../test/network-spy";
import { renderWithFixtures } from "../../test/render";
import { V3_GATES, systemChecks } from "./system-gates";

afterEach(() => {
  vi.unstubAllEnvs();
  vi.restoreAllMocks();
});

// PHA-02/03/04/06 have mode-specific transport guards in NativeInventoryPage.test.tsx.
// CAS-03 has mode-specific transport guards in NativeCashierPaymentPage.test.tsx.
const surfaces: ReadonlyArray<{
  readonly name: string;
  readonly role: RoleCode;
  readonly testId: string;
  readonly ui: () => ReactElement;
}> = [
  { name: "PHA-05", role: "PHA", testId: "pharmacy-receive", ui: () => <PharmacyReceivePage /> },
  { name: "PHA-07", role: "PHA", testId: "pharmacy-purchasing", ui: () => <PharmacyPurchasingPage /> },
  { name: "MGR-01", role: "MGR", testId: "management-page", ui: () => <ManagementHomePage /> },
  { name: "MGR-02", role: "MGR", testId: "management-reports", ui: () => <ManagementReportsPage /> },
  { name: "ADM-01", role: "ADM", testId: "admin-home", ui: () => <AdminHomePage /> },
  { name: "ADM-02", role: "ADM", testId: "admin-users", ui: () => <AdminUsersPage /> },
  { name: "ADM-05", role: "ADM", testId: "admin-system", ui: () => <AdminSystemPage /> },
];

describe("operations surfaces with no surface transport", () => {
  it.each(surfaces)(
    "$name renders without a read or write after session bootstrap",
    async ({ role, testId, ui }) => {
      vi.stubEnv("VITE_CLINIC_NATIVE", "1");
      server.use(
        http.get(NATIVE_BOOTSTRAP, () => nativeSession(role)),
      );
      const posts = postSpy();
      const fetchSpy = vi.spyOn(globalThis, "fetch");
      try {
        renderWithFixtures(ui(), { role });
        await screen.findByTestId(testId);

        const urls = fetchSpy.mock.calls.map((call) => String(call[0]));
        expect(urls.length).toBeGreaterThan(0);
        expect(urls.every((url) => url === NATIVE_BOOTSTRAP)).toBe(true);
        expect(posts.posts).toEqual([]);
      } finally {
        posts.stop();
      }
    },
  );
});

it("CAS-01 reads only the first appointment queue page after bootstrap and never posts on mount", async () => {
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  const queue = "/api/method/clinic_ui.api.cashier_appointment_billing.queue";
  server.use(
    http.get(NATIVE_BOOTSTRAP, () => nativeSession("CAS")),
    http.get(queue, () => HttpResponse.json({ message: { rows: [], next_offset: null } })),
  );
  const posts = postSpy();
  const fetchSpy = vi.spyOn(globalThis, "fetch");
  try {
    renderWithFixtures(<CashierPage />, { role: "CAS" });
    await screen.findByText(/No appointments returned\.|ระบบไม่ส่งรายการนัดกลับมา/);
    expect(fetchSpy.mock.calls.map(([url, init]) => [String(url), init?.method ?? "GET"])).toEqual([
      [NATIVE_BOOTSTRAP, "GET"],
      [`${queue}?offset=0`, "GET"],
    ]);
    expect(posts.posts).toEqual([]);
  } finally {
    posts.stop();
  }
});

it("ADM-03 posts only the first note-type and certificate format list pages after bootstrap", async () => {
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  const list = "/api/method/clinic_ui.api.clinical_master_forms.list_note_types";
  const certificates = "/api/method/clinic_ui.api.certificate_formats.list_formats";
  const noteType = "Progress Note";
  server.use(
    http.get(NATIVE_BOOTSTRAP, () => nativeSession("ADM", {})),
    http.post(list, async ({ request }) => {
      expect(await request.json()).toEqual({ page: 1 });
      return HttpResponse.json({ message: { items: [noteType], hasNext: false, canCreate: false } });
    }),
    http.post(certificates, async ({ request }) => {
      expect(await request.json()).toEqual({ page: 1 });
      return new HttpResponse(null, { status: 403 });
    }),
  );
  const fetchSpy = vi.spyOn(globalThis, "fetch");
  const posts = postSpy();
  try {
    renderWithFixtures(<AdminClinicalPage />, { role: "ADM", path: ROUTES.adminClinical });
    const panel = await screen.findByTestId("clinical-note-types");
    expect(await within(panel).findByText(noteType)).toBeVisible();
    expect(within(panel).queryByTestId("note-type-create")).not.toBeInTheDocument();
    const [bootstrap, ...reads] = fetchSpy.mock.calls.map(([url, init]) =>
      [String(url), init?.method ?? "GET"]);
    expect([bootstrap, ...reads.sort()]).toEqual([
      [NATIVE_BOOTSTRAP, "GET"],
      [certificates, "POST"],
      [list, "POST"],
    ]);
    expect(posts.posts.map((url) => new URL(url).pathname).sort()).toEqual([certificates, list]);
  } finally {
    posts.stop();
  }
});

it("ADM-04 reads only bounded Warehouse master records for ordinary ADM", async () => {
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  const warehousePath = "/api/resource/Warehouse";
  const fields = JSON.stringify(["name", "company", "disabled"]);
  const filters = JSON.stringify({ is_group: 0 });
  server.use(
    http.get(NATIVE_BOOTSTRAP, () => nativeSession("ADM", {})),
    http.get(warehousePath, () => HttpResponse.json({
      data: [{ name: "WH-ISOLATION-01", company: "Clinic Co", disabled: 0 }],
    })),
  );
  const fetchSpy = vi.spyOn(globalThis, "fetch");
  const posts = postSpy();
  try {
    renderWithFixtures(<AdminSettingsPage />, { role: "ADM", path: ROUTES.adminSettings });
    const table = await screen.findByRole("table", { name: /คลังสินค้า|Warehouses/ });
    expect(within(table).getByText("WH-ISOLATION-01")).toBeVisible();
    expect(fetchSpy.mock.calls.map(([input, init]) => {
      const url = new URL(String(input), window.location.origin);
      return [url.pathname, init?.method ?? "GET", [...url.searchParams].sort()];
    })).toEqual([
      [NATIVE_BOOTSTRAP, "GET", []],
      [warehousePath, "GET", [
        ["fields", fields],
        ["filters", filters],
        ["limit_page_length", "26"],
        ["limit_start", "0"],
        ["order_by", "name asc"],
      ]],
    ]);
    expect(posts.posts).toEqual([]);
  } finally {
    posts.stop();
  }
});
it("CAS-02 native Invoices reads only submitted Sales Invoices with an outstanding balance", async () => {
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  const salesInvoice = "/api/resource/Sales%20Invoice";
  const invoiceId = "SINV-ISOLATION-01";
  server.use(
    http.get(NATIVE_BOOTSTRAP, () => nativeSession("CAS", {})),
    http.get(salesInvoice, ({ request }) => {
      const params = new URL(request.url).searchParams;
      expect(JSON.parse(params.get("filters") ?? "null")).toEqual([
        ["docstatus", "=", 1],
        ["outstanding_amount", ">", 0],
      ]);
      return HttpResponse.json({
        data: [{
          name: invoiceId,
          customer: "CUST-ISOLATION-01",
          posting_date: "2026-11-25",
          currency: "THB",
          grand_total: 650,
          outstanding_amount: 300,
          docstatus: 1,
        }],
      });
    }),
  );
  const fetchSpy = vi.spyOn(globalThis, "fetch");
  const posts = postSpy();
  try {
    renderWithFixtures(<InvoicesPage />, { role: "CAS", path: ROUTES.invoices });
    const table = await screen.findByRole("table", {
      name: /ใบแจ้งหนี้ที่มียอดค้างชำระ|Unpaid invoices/,
    });
    expect(within(table).getByText(invoiceId)).toBeVisible();
    expect(within(table).getAllByRole("row")).toHaveLength(2);
    expect(screen.queryByText(/ข้อมูลตัวอย่าง|Demo data/)).not.toBeInTheDocument();
    expect(screen.queryByTestId("invoice-write-form")).not.toBeInTheDocument();
    expect(fetchSpy.mock.calls.map(([url, init]) => [
      String(url).split("?")[0],
      init?.method ?? "GET",
    ])).toEqual([[NATIVE_BOOTSTRAP, "GET"], [salesInvoice, "GET"]]);
    expect(posts.posts).toEqual([]);
  } finally {
    posts.stop();
  }
});

describe("APP-04 integration-status truth", () => {
  it("renders the sample checks and all BC3 gates without a pass claim", async () => {
    renderWithFixtures(<SystemStatesPage />, { role: "ADM" });

    const checks = await screen.findByRole("table", {
      name: "ตรวจความพร้อม",
    });
    expect(checks.querySelectorAll("tbody tr")).toHaveLength(
      systemChecks().length,
    );
    expect(checks.textContent).toContain("ยังไม่ยืนยัน");
    expect(checks.textContent).toContain("ต้องมีส่วนขยาย");
    expect(checks.textContent).toContain("ต้องตัดสินใจ");

    const gates = screen.getByRole("table", { name: "ประตูตรวจสัญญา" });
    expect(gates.querySelectorAll("tbody tr")).toHaveLength(V3_GATES.length);
    expect(
      gates.querySelectorAll("tbody tr .pc-badge--warning"),
    ).toHaveLength(V3_GATES.length);
    expect(gates.textContent).not.toContain("ผ่านแล้ว");

    // The task-6 sections must not introduce duplicate live-region roles.
    expect(screen.getAllByRole("status")).toHaveLength(1);
    expect(screen.getAllByRole("alert")).toHaveLength(1);
    expect(screen.getAllByRole("textbox")).toHaveLength(1);
    expect(screen.getAllByRole("article")).toHaveLength(1);
  });
});
