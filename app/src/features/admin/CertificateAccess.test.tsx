import { act, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { RequireSession } from "../../app/guards";
import { ROUTES } from "../../app/routes";
import { LOCALE_KEY } from "../../i18n/locale-storage";
import { server } from "../../test/msw/server";
import { NATIVE_BOOTSTRAP, nativeSession } from "../../test/network-spy";
import { renderWithFixtures } from "../../test/render";
import type { CertificateFormat } from "../../transport/native/certificate-formats";
import { listNativeOwnerStaff, type OwnerStaffPageData } from "../../transport/native/owner-staff";
import { clearNativeCsrfToken } from "../../transport/native/session";
import { CertificateFormats } from "./CertificateFormats";

vi.mock("../../transport/native/owner-staff", async (importOriginal) => ({
  ...await importOriginal<typeof import("../../transport/native/owner-staff")>(),
  listNativeOwnerStaff: vi.fn(),
}));

const listStaff = vi.mocked(listNativeOwnerStaff);
const formatsRpc = "/api/method/clinic_ui.api.certificate_formats.";
const accessRpc = "/api/method/clinic_ui.api.certificate_access.";
const format: CertificateFormat = {
  name: "Clinic MC - Clinic visit",
  config: {
    title: "Clinic visit", language: "en", kind: "visit", clinicName: "North Clinic",
    heading: "Medical certificate", statement: "Seen today",
  },
};
const doctor = "doctor@example.test";
const otherDoctor = "another-doctor@example.test";
const cashier = "cashier@example.test";
const otherCashier = "another-cashier@example.test";

function staff(userId: string, roles: OwnerStaffPageData["staff"][number]["roles"], enabled = true) {
  return {
    userId, displayName: userId, enabled, roles, editable: false,
    protectedReason: null, onboardingStatus: null, version: "1",
  };
}

function page(...rows: OwnerStaffPageData["staff"]): OwnerStaffPageData {
  return { staff: rows, start: 0, pageSize: 25, hasMore: false };
}

beforeEach(() => {
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  localStorage.setItem(LOCALE_KEY, "en");
  listStaff.mockReset();
  listStaff.mockResolvedValue(page(
    staff(doctor, ["DOC"]), staff("disabled-doctor@example.test", ["DOC"], false),
    staff(cashier, ["CAS"]), staff(otherCashier, ["CAS"]),
    staff("disabled-cashier@example.test", ["CAS"], false),
  ));
});

afterEach(() => {
  vi.unstubAllEnvs();
  clearNativeCsrfToken();
  localStorage.removeItem(LOCALE_KEY);
  sessionStorage.clear();
});

function open(items: () => readonly unknown[] = () => [format]) {
  server.use(
    http.get(NATIVE_BOOTSTRAP, () => nativeSession("ADM", {})),
    http.post(`${formatsRpc}list_formats`, () => HttpResponse.json({
      message: { items: items(), canCreate: true, hasNext: false },
    })),
  );
  renderWithFixtures(<RequireSession><CertificateFormats /></RequireSession>, {
    role: "ADM", path: ROUTES.adminClinical,
  });
}

function captureWrites(method: "share_format" | "create_cashier_group", reply: () => Response) {
  const calls: unknown[] = [];
  server.use(http.post(`${accessRpc}${method}`, async ({ request }) => {
    calls.push(await request.json());
    return reply();
  }));
  return calls;
}

type User = ReturnType<typeof userEvent.setup>;
const search = () => screen.getByTestId("certificate-access-search");
const find = () => screen.getByTestId("certificate-access-find");
const confirm = () => screen.getByTestId("certificate-access-confirm");
const allowedUsers = async () => (await screen.findAllByTestId("certificate-access-user"))
  .map((choice) => choice.getAttribute("data-user"));

async function lookup(user: User, query: string) {
  await user.type(search(), query);
  await user.click(find());
}

it("distinguishes same-title legacy and published layouts in the share confirmation", async () => {
  const layout = { name: "Clinic MC Layout - Clinic visit", kind: "layout", modified: "r1", canDisable: false };
  open(() => [format, layout]);
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "Share with doctor: Clinic visit" }));
  let panel = within(screen.getByRole("region", { name: "Share with doctor" }));
  expect(panel.getByText("Clinic visit")).toBeVisible();
  expect(panel.queryByText("Published layout")).not.toBeInTheDocument();
  await user.click(panel.getByRole("button", { name: "Cancel" }));
  await user.click(screen.getByRole("button", { name: "Share with doctor: Clinic visit (published layout)" }));
  panel = within(screen.getByRole("region", { name: "Share with doctor" }));
  expect(panel.getByText("Clinic visit")).toBeVisible();
  expect(panel.getByText("Published layout")).toBeVisible();
});

it("shares a named layout with a fresh revision only after a new confirmation", async () => {
  const layout = { name: "Clinic MC Layout - ใบรับรอง", kind: "layout", modified: "r1", canDisable: true };
  const writes = captureWrites("share_format", () => writes.length === 1
    ? HttpResponse.json({ message: { code: "OPERATION_CONFLICT" } }, { status: 409 })
    : HttpResponse.json({ message: { doctor, format: layout.name, shared: true } }));
  open(() => [layout]);
  const user = userEvent.setup();
  const share = () => screen.findByRole("button", { name: "Share with doctor: ใบรับรอง (published layout)" });
  await user.click(await share());
  await lookup(user, "doctor");
  await user.click(await screen.findByTestId("certificate-access-user"));
  expect(writes).toEqual([]);
  await user.click(confirm());
  expect(await screen.findByRole("alert")).toHaveTextContent(/layout or its access changed/i);
  expect(confirm()).toBeDisabled();
  layout.modified = "r2";
  await user.click(screen.getByRole("button", { name: "Close" }));
  await user.click(await share());
  await lookup(user, "doctor");
  await user.click(await screen.findByTestId("certificate-access-user"));
  await user.click(confirm());
  expect(await screen.findByTestId("certificate-access-success")).toHaveTextContent("ใบรับรอง");
  expect(writes).toEqual([
    { doctor, format: layout.name, kind: "layout", modified: "r1" },
    { doctor, format: layout.name, kind: "layout", modified: "r2" },
  ]);
});

it("waits for explicit staff lookup and confirmation before sharing with an enabled doctor", async () => {
  const user = userEvent.setup();
  listStaff.mockResolvedValueOnce(page(
    staff(otherDoctor, ["DOC"]), staff(doctor, ["DOC"]),
    staff("disabled-doctor@example.test", ["DOC"], false), staff(cashier, ["CAS"]),
  ));
  const writes = captureWrites("share_format", () =>
    HttpResponse.json({ message: { doctor, format: format.name, shared: true } }));
  open();

  await user.click(await screen.findByTestId("certificate-share-doctor"));
  expect(listStaff).not.toHaveBeenCalled();
  await user.type(search(), "doctor");
  expect(listStaff).not.toHaveBeenCalled();
  expect(writes).toEqual([]);

  await user.click(find());
  expect((await allowedUsers()).sort()).toEqual([otherDoctor, doctor]);
  expect(listStaff).toHaveBeenCalledExactlyOnceWith(0, expect.any(AbortSignal), "doctor");
  const choices = screen.getAllByTestId("certificate-access-user");
  for (const id of [otherDoctor, doctor]) {
    const choice = choices.find((candidate) => candidate.getAttribute("data-user") === id);
    if (!choice) throw new Error(`Missing staff choice for ${id}`);
    await user.click(choice);
  }
  expect(writes).toEqual([]);

  await user.click(confirm());
  expect(await screen.findByTestId("certificate-access-success")).toBeVisible();
  expect(writes).toEqual([{ doctor, format: format.name, config: format.config }]);
});

it("creates the group only on confirmation and allows multiple enabled cashiers, not doctors", async () => {
  const user = userEvent.setup();
  const writes = captureWrites("create_cashier_group", () =>
    HttpResponse.json({ message: { group: "Clinic Cashier", members: [otherCashier, cashier] } }));
  open();

  await user.click(await screen.findByTestId("certificate-cashier-group"));
  await lookup(user, "cashier");
  expect((await allowedUsers()).sort()).toEqual([otherCashier, cashier]);
  for (const choice of screen.getAllByTestId("certificate-access-user")) await user.click(choice);
  expect(writes).toEqual([]);

  await user.click(confirm());
  expect(await screen.findByTestId("certificate-access-success")).toBeVisible();
  expect(writes).toHaveLength(1);
  expect(writes[0]).toEqual({ members: expect.arrayContaining([cashier, otherCashier]) });
  expect((writes[0] as { members: string[] }).members).toHaveLength(2);
});

it("does not offer a stale staff result after a newer explicit search", async () => {
  const user = userEvent.setup();
  let resolveOld!: (result: OwnerStaffPageData) => void;
  const oldResult = new Promise<OwnerStaffPageData>((resolve) => { resolveOld = resolve; });
  const newerDoctor = "new-doctor@example.test";
  listStaff.mockReturnValueOnce(oldResult).mockResolvedValueOnce(page(staff(newerDoctor, ["DOC"])));
  open();

  await user.click(await screen.findByTestId("certificate-share-doctor"));
  await lookup(user, "old");
  const firstCall = listStaff.mock.calls[0];
  if (!firstCall) throw new Error("Expected the first staff lookup");
  const oldSignal = firstCall[1];
  await user.clear(search());
  await lookup(user, "new");
  expect(await allowedUsers()).toEqual([newerDoctor]);
  expect(oldSignal.aborted).toBe(true);

  await act(async () => { resolveOld(page(staff(doctor, ["DOC"]))); });
  expect(await allowedUsers()).toEqual([newerDoctor]);
});

it("reports an uncertain share without showing success or leaving confirm reusable", async () => {
  const user = userEvent.setup();
  const writes = captureWrites("share_format", () => HttpResponse.json({}, { status: 500 }));
  open();

  await user.click(await screen.findByTestId("certificate-share-doctor"));
  await lookup(user, "doctor");
  await user.click(await screen.findByTestId("certificate-access-user"));
  await user.click(confirm());

  expect(await screen.findByRole("alert")).toBeVisible();
  expect(screen.queryByTestId("certificate-access-success")).not.toBeInTheDocument();
  const retry = screen.queryByTestId("certificate-access-confirm");
  if (retry) expect(retry).toBeDisabled();
  expect(writes).toHaveLength(1);
});
