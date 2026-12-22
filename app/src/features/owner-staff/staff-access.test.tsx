import { StrictMode } from "react";
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { Link, useLocation } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { RequireSession } from "../../app/guards";
import { ROUTES } from "../../app/routes";
import { useSession } from "../../app/SessionProvider";
import type { RoleCode } from "../../domain/capability";
import { LOCALE_KEY } from "../../i18n/locale-storage";
import { server } from "../../test/msw/server";
import { NATIVE_BOOTSTRAP } from "../../test/network-spy";
import { renderWithFixtures } from "../../test/render";
import { installViewport } from "../../test/setup";
import { frappeRequest } from "../../transport/native/frappe";
import type { OwnerStaffPageData } from "../../transport/native/owner-staff";
import { AdminUsersPage } from "../admin/AdminUsersPage";
import { AppShell } from "../shell/AppShell";
import { OwnerStaffRoute } from "./OwnerStaffPage";

const api = "/api/method/clinic_ui.api";
const staffApi = `${api}.owner_staff`;
const roles: RoleCode[] = ["REC", "DOC", "NUR", "PHA", "CAS", "MGR", "ADM"];
const listRequests: Request[] = [];
const otherRequests: string[] = [];
const reviewedTargets: string[] = [];
const get = screen.getByTestId;
const find = screen.findByTestId;
const query = screen.queryByTestId;

function serve(
  role: RoleCode | null,
  staffActions?: unknown,
  userId = "actor@example.test",
  eligibleWorkspaces = roles,
  sessionEpoch = "same-epoch",
  staffRoleModes: unknown = Array.isArray(staffActions) && staffActions.includes("roles") ? ["reviewed"] : null,
) {
  return HttpResponse.json({ message: {
    mode: "live", sessionEpoch, csrfToken: "native-csrf",
    user: { id: userId, displayName: userId, roles: role ? [role] : [] },
    eligibleWorkspaces,
    capabilities: role ? { "write.owner.staff": "enabled" } : {},
    staffActions,
    staffRoleModes,
  } });
}

type StaffRow = OwnerStaffPageData["staff"][number];

function row(): StaffRow {
  return {
    userId: "old@example.test", displayName: "Previous staff member",
    enabled: true, roles: ["DOC"], editable: false, protectedReason: null,
    onboardingStatus: null, version: "v1",
  };
}

function list(staff: StaffRow[] = [row()]) {
  return HttpResponse.json({ message: { staff, start: 0, pageSize: 25, hasMore: false } });
}

function StaffUnderTest() {
  const { refresh, nativeHoursAuth } = useSession();
  const { pathname } = useLocation();
  return (
    <AppShell>
      <button onClick={() => void refresh()}>Refresh session</button>
      <output data-testid="native-hours-auth">{nativeHoursAuth}</output>
      <label>Unrelated draft<input /></label>
      <button onClick={() => void frappeRequest("clinic_ui.api.test_permission").catch(() => {})}>
        Check unrelated permission
      </button>
      <Link to={ROUTES.home}>Leave staff test route</Link>
      <Link to={ROUTES.ownerStaff}>Return to staff test route</Link>
      {pathname === ROUTES.ownerStaff && <OwnerStaffRoute />}
    </AppShell>
  );
}

function mount(role: RoleCode, staffActions?: unknown, modes?: unknown, strict = false) {
  server.use(http.get(NATIVE_BOOTSTRAP, () => serve(role, staffActions, undefined, roles, undefined, modes)));
  if (strict) {
    return renderWithFixtures(<StrictMode><RequireSession><StaffUnderTest /></RequireSession></StrictMode>, {
      role, path: ROUTES.ownerStaff,
    });
  }
  return mountStaff(role);
}

function mountStaff(role: RoleCode) {
  return renderWithFixtures(<RequireSession><StaffUnderTest /></RequireSession>, {
    role, path: ROUTES.ownerStaff,
  });
}

beforeEach(() => {
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  localStorage.setItem(LOCALE_KEY, "en");
  installViewport(1280);
  listRequests.length = 0;
  otherRequests.length = 0;
  reviewedTargets.length = 0;
  server.use(
    http.get(`${staffApi}.list_staff`, ({ request }) => { listRequests.push(request); return list(); }),
    http.get(`${staffApi}.create_options`, () => {
      otherRequests.push("create");
      return HttpResponse.json({ message: { choices: [{ role: "Clinic Nurse", label: "Clinic Nurse" }] } });
    }),
    http.get(`${staffApi}.cashier_create_options`, () => {
      otherRequests.push("cashier");
      return new HttpResponse(null, { status: 404 });
    }),
    http.get(`${api}.owner_doctor_profile.lookup`, () => {
      otherRequests.push("practitioner");
      return HttpResponse.json({ message: {
        canCreate: true, departments: [{ name: "DEP", displayName: "General" }],
        practitioners: [{ name: "HP-1", displayName: "Draft doctor", version: "v1" }],
      } });
    }),
    http.get(`${api}.owner_doctor_hours.lookup`, () => {
      otherRequests.push("schedule");
      return HttpResponse.json({ message: { practitioners: [], serviceUnits: [] } });
    }),
    http.post(`${staffApi}.role_assignment_options`, async ({ request }) => {
      const { user_id } = await request.json() as { user_id: string };
      reviewedTargets.push(user_id);
      return HttpResponse.json({ message: {
        userId: row().userId, version: "v1", reviewId: "review-for-old-target",
        currentRoles: ["Clinic Doctor"],
        allowedAdditions: [{ key: "REC", role: "Clinic Receptionist", label: "Clinic Receptionist" }],
      } });
    }),
  );
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllEnvs();
  localStorage.removeItem(LOCALE_KEY);
  sessionStorage.clear();
});

it.each(roles)("shows staff navigation and its direct read-only route in %s", async (role) => {
  mount(role, ["not-supported", "list", "list", 12]);
  expect(await find("owner-staff-list")).toHaveTextContent("Previous staff member");
  expect(screen.getByRole("link", { name: "Staff & roles", hidden: true })).toHaveAttribute("href", ROUTES.ownerStaff);
  expect(query("owner-staff-edit-roles")).not.toBeInTheDocument();
  expect(query("owner-doctor-invitation-send")).not.toBeInTheDocument();
  expect(query("owner-staff-add-form")).not.toBeInTheDocument();
  expect(otherRequests).toEqual([]);
  expect(listRequests[0]?.headers.get("X-Clinic-Workspace")).toBe(role);
});

it.each([[undefined], [["invite", "reset", "finish"]], ["list"], [{ list: true }], [[]]])(
  "denies nav and direct access without a recognized action (%j)", async (staffActions) => {
    mount("MGR", staffActions);
    expect(await find("owner-staff-denied")).toBeVisible();
    expect(screen.queryByRole("link", { name: "Staff & roles", hidden: true })).not.toBeInTheDocument();
    expect(listRequests).toHaveLength(0);
    expect(otherRequests).toEqual([]);
  },
);

it("offers create-only staff choices without loading any directory records", async () => {
  mount("ADM", ["create"]);
  expect(await find("owner-staff-add-form")).toBeVisible();
  expect(query("owner-staff-page-status")).not.toBeInTheDocument();
  expect(query("owner-staff-list")).not.toBeInTheDocument();
  expect(listRequests).toHaveLength(0);
  expect(otherRequests).toContain("create");
  expect(otherRequests).not.toContain("schedule");
  expect(otherRequests).not.toContain("practitioner");
});

const createChoices = [
  { role: "intake-ops", label: "Intake desk" },
  { role: "archive-ops", label: "Archive desk", exclusive: false },
  { role: "safety-ops", label: "Safety review", exclusive: true },
  { role: "stock-ops", label: "Stock review", exclusive: true },
];

function serveCreateOptions(choices: unknown) {
  server.use(http.get(`${staffApi}.create_options`, () => HttpResponse.json({ message: { choices } })));
}

async function openCreateForm() {
  mount("ADM", ["create"]);
  return within(await find("owner-staff-add-form"));
}

const inventoryRoleChoices = [
  { role: "Stock Manager", label: "Stock Manager", clinicRole: "PHA" },
  { role: "Purchase User", label: "Purchase User", clinicRole: "MGR" },
  { role: "Item Manager", label: "Item Manager", clinicRole: "ADM" },
  { role: "Clinic Cashier", label: "Clinic Cashier", clinicRole: "CAS" },
];
const inventoryRoleLabels = [
  {
    locale: "en", pharmacy: "Pharmacy / inventory", manager: "Owner / manager", admin: "Administrator",
    fields: ["First name", "Last name", "Email address"], unavailable: "Permission details unavailable",
  },
  {
    locale: "th", pharmacy: "เภสัช / คลัง", manager: "เจ้าของ / ผู้จัดการ", admin: "ผู้ดูแลระบบ",
    fields: ["ชื่อ", "นามสกุล", "อีเมล"], unavailable: "ไม่สามารถแสดงรายละเอียดสิทธิ์ได้",
  },
];

function selectInventoryRoles(scope: ReturnType<typeof within>, manager: string, admin: string) {
  const purchase = within(scope.getByRole("group", { name: manager })).getByRole("checkbox", { name: "Purchase User" });
  const item = within(scope.getByRole("group", { name: admin })).getByRole("checkbox", { name: "Item Manager" });
  expect(purchase).not.toBeChecked();
  expect(item).not.toBeChecked();
  fireEvent.click(purchase);
  expect(purchase).toBeChecked();
  expect(item).not.toBeChecked();
  expect(item).toBeEnabled();
  fireEvent.click(item);
  expect(item).toBeChecked();
  fireEvent.click(purchase);
  expect(purchase).not.toBeChecked();
  expect(item).toBeChecked();
  fireEvent.click(purchase);
}

function expectInventoryGrant(preview: ReturnType<typeof within>, role: string, group: string, unavailable: string) {
  const row = preview.getByText(role).closest("li");
  expect(row).toBeVisible();
  expect(row).toHaveTextContent(`${group} · ${role}`);
  expect(row).toHaveTextContent(unavailable);
}

it.each(inventoryRoleLabels)("creates staff with independent server-offered inventory roles ($locale)", async ({
  locale, pharmacy, manager, admin, fields, unavailable,
}) => {
  localStorage.setItem(LOCALE_KEY, locale);
  const identity = { firstName: "Nisa", lastName: "Tan", email: "nisa@example.test" };
  const roles = ["Stock Manager", "Purchase User", "Item Manager"];
  const writes: unknown[] = [];
  serveCreateOptions(inventoryRoleChoices);
  server.use(http.post(`${staffApi}.create_staff`, async ({ request }) => {
    writes.push(await request.json());
    return HttpResponse.json({ message: { ...identity, userId: identity.email, enabled: true, roles } });
  }));
  const form = await openCreateForm();
  for (const [index, value] of Object.values(identity).entries()) {
    fireEvent.change(form.getByRole("textbox", { name: fields[index] }), { target: { value } });
  }
  const stock = within(form.getByRole("group", { name: pharmacy })).getByRole("checkbox", { name: "Stock Manager" });
  fireEvent.click(stock);
  selectInventoryRoles(form, manager, admin);
  expect(stock).toBeChecked();
  expect(form.getByRole("checkbox", { name: "Clinic Cashier" })).not.toBeChecked();
  fireEvent.click(form.getByTestId("owner-staff-add-submit"));
  const preview = within(form.getByTestId("owner-staff-add-review"));
  expectInventoryGrant(preview, "Stock Manager", pharmacy, unavailable);
  expectInventoryGrant(preview, "Purchase User", manager, unavailable);
  expectInventoryGrant(preview, "Item Manager", admin, unavailable);
  expect(preview.queryByText("Clinic Cashier")).not.toBeInTheDocument();
  expect(writes).toEqual([]);
  fireEvent.click(form.getByTestId("owner-staff-add-confirm"));
  expect(await find("owner-staff-add-created")).toBeVisible();
  expect(writes).toEqual([{ ...identity, roles }]);
});

it("keeps the initial hint when the only create choice is standalone", async () => {
  serveCreateOptions([createChoices[2]]);
  const form = await openCreateForm();
  const hint = form.getByTestId("owner-staff-add-roles-help");
  const initialHint = hint.textContent;
  expect(initialHint).toContain("cannot be combined");
  const safety = form.getByRole("checkbox", { name: /Safety review/ });

  fireEvent.click(safety);

  expect(safety).toBeChecked();
  expect(hint.textContent).toBe(initialHint);
});

it.each([
  ["actor", "replacement@example.test", "same-epoch"],
  ["epoch", "actor@example.test", "new-epoch"],
])("keeps the sole standalone role after invalid submission, then clears it on %s replacement", async (_, actor, epoch) => {
  serveCreateOptions([createChoices[2]]);
  const form = await openCreateForm();
  const oldForm = get("owner-staff-add-form");
  const safety = form.getByRole("checkbox", { name: /Safety review/ });
  fireEvent.click(safety);
  fireEvent.click(form.getByTestId("owner-staff-add-submit"));

  expect(form.getByTestId("owner-staff-add-error-firstName")).toBeVisible();
  expect(safety).toBeChecked();
  expect(form.getByRole("textbox", { name: "First name" })).toHaveFocus();
  for (const [name, value] of [["First name", "Nisa"], ["Last name", "Tan"], ["Email address", "nisa@example.test"]]) {
    fireEvent.change(form.getByRole("textbox", { name }), { target: { value } });
  }
  fireEvent.click(form.getByTestId("owner-staff-add-submit"));
  expect(form.getByTestId("owner-staff-add-review")).toHaveTextContent("safety-ops");

  server.use(http.get(NATIVE_BOOTSTRAP, () => serve("ADM", ["create"], actor, roles, epoch)));
  fireEvent.click(screen.getByRole("button", { name: "Refresh session" }));
  await waitFor(() => expect(oldForm).not.toBeInTheDocument());
  const replacement = within(await find("owner-staff-add-form"));

  expect(replacement.getByRole("checkbox", { name: /Safety review/ })).not.toBeChecked();
  expect(replacement.queryByTestId("owner-staff-add-review")).not.toBeInTheDocument();
  expect(replacement.queryByTestId("owner-staff-add-error-firstName")).not.toBeInTheDocument();
});

it("disables other choices after a standalone role is picked, without moving focus", async () => {
  serveCreateOptions(createChoices);
  const form = await openCreateForm();
  const user = userEvent.setup();
  const safety = form.getByRole("checkbox", { name: /Safety review/ });
  const intake = form.getByRole("checkbox", { name: "Intake desk" });
  const stock = form.getByRole("checkbox", { name: /Stock review/ });
  safety.focus();
  await user.keyboard(" ");
  expect(safety).toBeChecked();
  expect(safety).toHaveFocus();
  expect(intake).toBeDisabled();
  expect(stock).toBeDisabled();
  await user.click(intake);
  expect(intake).not.toBeChecked();
  expect(safety).toBeChecked();
  safety.focus();
  await user.keyboard(" ");
  expect(safety).not.toBeChecked();
  expect(intake).toBeEnabled();
  expect(stock).toBeEnabled();
});

it("keeps standalone choices unavailable until all ordinary choices are cleared", async () => {
  serveCreateOptions(createChoices);
  const form = await openCreateForm();
  const user = userEvent.setup();
  const intake = form.getByRole("checkbox", { name: "Intake desk" });
  const archive = form.getByRole("checkbox", { name: "Archive desk" });
  const safety = form.getByRole("checkbox", { name: /Safety review/ });
  await user.click(intake);
  expect(safety).toBeDisabled();
  await user.click(safety);
  expect(safety).not.toBeChecked();
  expect(intake).toBeChecked();
  expect(archive).toBeEnabled();
  await user.click(archive);
  expect(archive).toBeChecked();
  await user.click(intake);
  expect(safety).toBeDisabled();
  await user.click(archive);
  expect(safety).toBeEnabled();
  await user.click(safety);
  expect(safety).toBeChecked();
});

it.each([
  { selected: [/Safety review/], roles: ["safety-ops"] },
  { selected: [/Intake desk/, /Archive desk/], roles: ["intake-ops", "archive-ops"] },
])("sends only the selected role IDs for $roles", async ({ selected, roles }) => {
  const identity = { firstName: "Nisa", lastName: "Tan", email: "nisa@example.test" };
  const writes: unknown[] = [];
  serveCreateOptions(createChoices);
  server.use(http.post(`${staffApi}.create_staff`, async ({ request }) => {
    writes.push(await request.json());
    return HttpResponse.json({ message: { ...identity, userId: identity.email, enabled: true, roles } });
  }));
  const form = await openCreateForm();
  fireEvent.change(form.getByRole("textbox", { name: "First name" }), { target: { value: identity.firstName } });
  fireEvent.change(form.getByRole("textbox", { name: "Last name" }), { target: { value: identity.lastName } });
  fireEvent.change(form.getByRole("textbox", { name: "Email address" }), { target: { value: identity.email } });
  for (const name of selected) fireEvent.click(form.getByRole("checkbox", { name }));
  fireEvent.click(form.getByTestId("owner-staff-add-submit"));
  expect(writes).toEqual([]);
  fireEvent.click(form.getByTestId("owner-staff-add-confirm"));
  expect(await find("owner-staff-add-created")).toBeVisible();
  expect(writes).toEqual([{ ...identity, roles }]);
});

it("reviews just one exact choice under a shared Clinic role, without guessing legacy annotations", async () => {
  const writes: unknown[] = [];
  server.use(http.post(`${staffApi}.create_staff`, async ({ request }) => {
    writes.push(await request.json());
    return HttpResponse.json({ message: { userId: "nisa@example.test", email: "nisa@example.test", enabled: true, roles: ["Intake B"] } });
  }));
  serveCreateOptions([
    { role: "Intake A", label: "Intake A", clinicRole: "REC", permissionSummary: null },
    { role: "Intake B", label: "Intake B", clinicRole: "REC", permissionSummary: [] },
    { role: "CAS", label: "CAS" },
  ]);
  const form = await openCreateForm();
  const group = within(form.getByRole("group", { name: "Receptionist" }));
  expect(group.getAllByRole("checkbox")).toHaveLength(2);
  expect(form.getByRole("group", { name: "Clinic role not shown" })).toHaveTextContent("CAS");
  const user = userEvent.setup();
  for (const [name, value] of [["First name", "Nisa"], ["Last name", "Tan"], ["Email address", "nisa@example.test"]]) {
    fireEvent.change(form.getByRole("textbox", { name }), { target: { value } });
  }
  const intake = group.getByRole("checkbox", { name: "Intake A" });
  intake.focus();
  await user.keyboard(" ");
  expect(group.getByRole("checkbox", { name: "Intake B" })).not.toBeChecked();
  const email = form.getByRole("textbox", { name: "Email address" });
  email.focus();
  await user.keyboard("{Enter}");
  const review = within(form.getByTestId("owner-staff-add-review"));
  expect(review.getByRole("heading", { name: "Review staff account" })).toHaveFocus();
  expect(writes).toEqual([]);
  expect(review.getByText("Permission details unavailable")).toBeVisible();
  expect(review.queryByText("Intake B")).not.toBeInTheDocument();
  fireEvent.click(form.getByRole("button", { name: /Change selection/ }));
  expect(form.getByRole("checkbox", { name: "Intake A" })).toBeChecked();
  expect(form.getByRole("checkbox", { name: "Intake A" })).toHaveFocus();
  fireEvent.click(form.getByRole("checkbox", { name: "Intake A" }));
  fireEvent.click(form.getByRole("checkbox", { name: "Intake B" }));
  fireEvent.click(form.getByTestId("owner-staff-add-submit"));
  const finalReview = within(form.getByTestId("owner-staff-add-review"));
  fireEvent.click(intake);
  fireEvent.change(email, { target: { value: "changed@example.test" } });
  await user.keyboard("{Enter}");
  const formElement = get("owner-staff-add-form");
  fireEvent.submit(formElement);
  fireEvent.submit(formElement);
  expect(writes).toEqual([]);
  expect(finalReview.getByText("Intake B")).toBeVisible();
  expect(finalReview.getByText("No Read, Create, Edit, or Submit permissions listed")).toBeVisible();
  expect(finalReview.queryByText("Intake A")).not.toBeInTheDocument();
  expect(finalReview.getByText("nisa@example.test")).toBeVisible();
  expect(intake).toBeDisabled();
  expect(email).toBeDisabled();
  const confirm = form.getByTestId("owner-staff-add-confirm");
  fireEvent.click(confirm);
  fireEvent.click(confirm);
  expect(await find("owner-staff-add-created")).toBeVisible();
  expect(writes).toEqual([{ firstName: "Nisa", lastName: "Tan", email: "nisa@example.test", roles: ["Intake B"] }]);
});

it("clears the previous server validation alert when corrected details pass local review", async () => {
  const writes = vi.fn(() => new HttpResponse(null, { status: 422 }));
  server.use(http.post(`${staffApi}.create_staff`, writes));
  serveCreateOptions([createChoices[0]]);
  const form = await openCreateForm();
  for (const [name, value] of [["First name", "Nisa"], ["Last name", "Tan"], ["Email address", "nisa@example.test"]]) {
    fireEvent.change(form.getByRole("textbox", { name }), { target: { value } });
  }
  fireEvent.click(form.getByRole("checkbox", { name: "Intake desk" }));
  fireEvent.click(form.getByTestId("owner-staff-add-submit"));
  fireEvent.click(form.getByTestId("owner-staff-add-confirm"));
  expect(await find("owner-staff-add-validation")).toBeVisible();
  const lastName = form.getByRole("textbox", { name: "Last name" });
  fireEvent.change(lastName, { target: { value: "" } });
  fireEvent.click(form.getByTestId("owner-staff-add-submit"));
  expect(form.getByTestId("owner-staff-add-validation")).toBeVisible();
  fireEvent.change(form.getByRole("textbox", { name: "Last name" }), { target: { value: "Lee" } });
  fireEvent.click(form.getByTestId("owner-staff-add-submit"));
  expect(form.getByTestId("owner-staff-add-review")).toHaveTextContent("Nisa Lee");
  expect(form.queryByTestId("owner-staff-add-validation")).not.toBeInTheDocument();
  fireEvent.click(form.getByRole("button", { name: "Change selection" }));
  expect(form.getByRole("textbox", { name: "Last name" })).toHaveValue("Lee");
  expect(form.queryByTestId("owner-staff-add-validation")).not.toBeInTheDocument();
  expect(writes).toHaveBeenCalledTimes(1);
  fireEvent.click(form.getByTestId("owner-staff-add-submit"));
  fireEvent.click(form.getByTestId("owner-staff-add-confirm"));
  expect(await find("owner-staff-add-validation")).toBeVisible();
  expect(writes).toHaveBeenCalledTimes(2);
});

it.each(["true", 1, null])("rejects create options containing nonboolean exclusive metadata (%j)", async (exclusive) => {
  serveCreateOptions([createChoices[0], { ...createChoices[2], exclusive }]);
  mount("ADM", ["create"]);
  expect(await screen.findByText(/Staff creation options are unavailable/)).toBeVisible();
  expect(query("owner-staff-add-form")).not.toBeInTheDocument();
});

it("explains standalone choices in Thai", async () => {
  localStorage.setItem(LOCALE_KEY, "th");
  serveCreateOptions(createChoices);
  const form = await openCreateForm();
  expect(form.getByRole("checkbox", { name: /Safety review.*ต้องเลือกเพียงบทบาทเดียว/ })).toBeVisible();
});

it("does not probe schedules just because practitioner drafts are advertised", async () => {
  mount("NUR", ["practitioner"]);
  fireEvent.click(await find("owner-doctor-start"));
  expect(get("owner-doctor-new-mode")).toBeEnabled();
  expect(otherRequests).toEqual(["practitioner"]);
  expect(query("owner-doctor-finish")).not.toBeInTheDocument();
  expect(query("owner-doctor-invitation-send")).not.toBeInTheDocument();
});

it("lets a schedule-only session look up hours without probing practitioner drafts", async () => {
  mount("NUR", ["schedule"]);
  expect(await find("owner-hours-empty")).toBeVisible();
  expect(otherRequests).toEqual(["schedule"]);
  expect(listRequests).toHaveLength(0);
});

it.each(["REC", "MGR"] as const)("does not show invitation lookup without separate authority in %s", async (role) => {
  const checks = vi.fn();
  server.use(http.get(`${api}.owner_doctor_invitation.status`, () => {
    checks();
    return HttpResponse.json({ message: { status: "not_queued", practitioner: "HP-1" } });
  }));
  mount(role, ["list", "roles", "invite"]);
  expect(await find("owner-staff-list")).toHaveTextContent("Previous staff member");
  expect(get("owner-staff-edit-roles")).toBeVisible();
  expect(query("owner-staff-open-doctor-invitation")).not.toBeInTheDocument();
  expect(query("owner-doctor-invitation-status")).not.toBeInTheDocument();
  expect(checks).not.toHaveBeenCalled();
  expect(query("owner-doctor-invitation-send")).not.toBeInTheDocument();
});

it("shows unavailable doctor setup without opening a draft form after a denied lookup", async () => {
  server.use(http.get(`${api}.owner_doctor_profile.lookup`, () => new HttpResponse(null, { status: 403 })));
  mount("NUR", ["practitioner"]);
  expect(await screen.findByText("Doctor drafts are unavailable.")).toBeVisible();
  expect(query("owner-doctor-start")).not.toBeInTheDocument();
  expect(listRequests).toHaveLength(0);
});

it("opens an existing doctor draft without promising or looking up working hours", async () => {
  const finishOptions = vi.fn(() => new HttpResponse(null, { status: 404 }));
  const reuseOptions = vi.fn(() => new HttpResponse(null, { status: 404 }));
  server.use(
    http.get(`${api}.owner_doctor_finish.options`, finishOptions),
    http.get(`${api}.owner_doctor_finish.reuse_options`, reuseOptions),
  );
  mount("NUR", ["practitioner"]);
  fireEvent.click(await find("owner-doctor-start"));
  fireEvent.change(get("owner-doctor-existing"), { target: { value: "HP-1" } });
  const open = get("owner-doctor-continue");
  expect(open).toHaveAccessibleName("Open draft");
  fireEvent.click(open);
  expect(await find("owner-doctor-profile-summary")).toHaveTextContent("Draft doctor");
  await waitFor(() => expect(reuseOptions).toHaveBeenCalledTimes(1));
  expect(finishOptions).toHaveBeenCalledTimes(1);
  expect(otherRequests).toEqual(["practitioner"]);
  expect(query("owner-hours-form")).not.toBeInTheDocument();
  expect(query("owner-doctor-finish")).not.toBeInTheDocument();
});

it("saves a new practitioner-only doctor draft without staging hours or checking completion", async () => {
  const complete = vi.fn(() => new HttpResponse(null, { status: 404 }));
  server.use(
    http.post(`${api}.owner_doctor_profile.create`, () => HttpResponse.json({
      message: { name: "HP-2", displayName: "New doctor draft", version: "v2" },
    })),
    http.get(`${api}.owner_doctor_finish.options`, complete),
    http.get(`${api}.owner_doctor_finish.reuse_options`, complete),
  );
  mount("NUR", ["practitioner"]);
  fireEvent.click(await find("owner-doctor-start"));
  fireEvent.click(get("owner-doctor-new-mode"));
  fireEvent.change(get("owner-doctor-first-name"), { target: { value: "New" } });
  fireEvent.change(get("owner-doctor-department"), { target: { value: "DEP" } });
  fireEvent.submit(get("owner-doctor-create-form"));
  expect(await find("owner-doctor-profile-summary")).toHaveTextContent("New doctor draft");
  expect(otherRequests).toEqual(["practitioner"]);
  expect(complete).not.toHaveBeenCalled();
  expect(query("owner-doctor-finish")).not.toBeInTheDocument();
});

it("clears a pending reviewed write and previous rows when the actor changes even at the same epoch", async () => {
  server.use(http.post(`${staffApi}.confirm_role_assignment`, () => HttpResponse.error()));
  mount("ADM", ["list", "roles"]);
  expect(await find("owner-staff-list")).toBeVisible();
  expect(reviewedTargets).toEqual([]);
  fireEvent.click(get("owner-staff-edit-roles"));
  fireEvent.click(await screen.findByRole("checkbox", { name: "Clinic Receptionist" }));
  expect(reviewedTargets).toEqual(["old@example.test"]);
  fireEvent.click(get("owner-staff-role-review"));
  fireEvent.click(get("owner-staff-role-save"));
  expect(await find("owner-staff-role-reconcile")).toBeVisible();

  server.use(
    http.get(NATIVE_BOOTSTRAP, () => serve("ADM", ["list", "roles"], "replacement@example.test")),
    http.get(`${staffApi}.list_staff`, () => list([])),
  );
  fireEvent.click(screen.getByRole("button", { name: "Refresh session" }));
  expect(await find("owner-staff-empty")).toBeVisible();
  expect(screen.queryByText("Previous staff member")).not.toBeInTheDocument();
  expect(query("owner-staff-role-reconcile")).not.toBeInTheDocument();
});

it.each([
  ["ADM", ["create"]],
  ["PHA", ["create"]],
] as const)("drops rows and unfinished role reviews when the selected %s session refreshes without list access", async (role, actions) => {
  mount("ADM", ["list", "roles"]);
  expect(await find("owner-staff-list")).toBeVisible();
  fireEvent.click(get("owner-staff-edit-roles"));
  expect(await screen.findByRole("checkbox", { name: "Clinic Receptionist" })).toBeVisible();

  server.use(http.get(NATIVE_BOOTSTRAP, () => serve(role, actions)));
  fireEvent.click(screen.getByRole("button", { name: "Refresh session" }));
  expect(await find("owner-staff-add-form")).toBeVisible();
  expect(screen.queryByText("Previous staff member")).not.toBeInTheDocument();
  expect(screen.queryByRole("checkbox", { name: "Clinic Receptionist" })).not.toBeInTheDocument();
  expect(listRequests).toHaveLength(1);
  expect(reviewedTargets).toHaveLength(1);
});

it.each([
  ["single workspace on focus", false, "focus"],
  ["negotiated workspace on 403", true, "403"],
] as const)("clears staff records and review without unmounting unrelated work: %s", async (_, multiple, trigger) => {
  let actions = ["list", "roles"];
  const bootstrapWorkspaces: (string | null)[] = [];
  const denied = vi.fn(() => new HttpResponse(null, { status: 403 }));
  const eligible: RoleCode[] = multiple ? ["ADM", "REC"] : ["ADM"];
  if (multiple) sessionStorage.setItem("clinic.workspace", "same-epoch:ADM");
  server.use(
    http.get(NATIVE_BOOTSTRAP, ({ request }) => {
      const workspace = new URL(request.url).searchParams.get("workspace");
      bootstrapWorkspaces.push(workspace);
      return multiple && !workspace ? serve(null, [], undefined, eligible) : serve("ADM", actions, undefined, eligible);
    }),
    http.get(`${api}.test_permission`, denied),
  );
  mountStaff("ADM");
  expect(await find("owner-staff-list")).toBeVisible();
  fireEvent.click(get("owner-staff-edit-roles"));
  expect(await screen.findByRole("checkbox", { name: "Clinic Receptionist" })).toBeVisible();
  fireEvent.click(get("owner-staff-role-review"));
  const draft = screen.getByRole("textbox", { name: "Unrelated draft" });
  fireEvent.change(draft, { target: { value: "Keep this entry" } });
  expect(draft).toHaveValue("Keep this entry");
  actions = ["create"];
  if (trigger === "focus") {
    vi.spyOn(document, "visibilityState", "get").mockReturnValue("visible");
    fireEvent.focus(window);
  } else {
    fireEvent.click(screen.getByRole("button", { name: "Check unrelated permission" }));
  }
  expect(await find("owner-staff-add-form")).toBeVisible();
  expect(query("owner-staff-list")).not.toBeInTheDocument();
  expect(query("owner-staff-role-editor")).not.toBeInTheDocument();
  expect(screen.getByRole("textbox", { name: "Unrelated draft" })).toBe(draft);
  expect(draft).toHaveValue("Keep this entry");
  expect(bootstrapWorkspaces).toEqual(multiple ? [null, "ADM", null, "ADM"] : [null, null]);
  expect(denied).toHaveBeenCalledTimes(trigger === "403" ? 1 : 0);
  expect(listRequests).toHaveLength(1);
  expect(reviewedTargets).toEqual(["old@example.test"]);
});

it("drops previous rows and unresolved review after an epoch-only replacement is detected on focus", async () => {
  const writes = vi.fn(() => HttpResponse.error());
  server.use(http.post(`${staffApi}.confirm_role_assignment`, writes));
  mount("ADM", ["list", "roles"]);
  expect(await find("owner-staff-list")).toBeVisible();
  fireEvent.click(get("owner-staff-edit-roles"));
  fireEvent.click(await screen.findByRole("checkbox", { name: "Clinic Receptionist" }));
  fireEvent.click(get("owner-staff-role-review"));
  fireEvent.click(get("owner-staff-role-save"));
  expect(await find("owner-staff-role-reconcile")).toBeVisible();
  server.use(
    http.get(NATIVE_BOOTSTRAP, () => serve("ADM", ["list", "roles"], undefined, roles, "changed-epoch")),
    http.get(`${staffApi}.list_staff`, () => list([])),
  );
  vi.spyOn(document, "visibilityState", "get").mockReturnValue("visible");
  fireEvent.focus(window);
  const retry = await screen.findByRole("button", { name: "Retry session check" });
  expect(query("owner-staff-list")).not.toBeInTheDocument();
  expect(query("owner-staff-role-reconcile")).not.toBeInTheDocument();
  fireEvent.click(retry);
  expect(await find("owner-staff-empty")).toBeVisible();
  expect(query("owner-staff-role-reconcile")).not.toBeInTheDocument();
  expect(writes).toHaveBeenCalledTimes(1);
});

it.each([
  ["confirmation", "confirm_role_assignment"],
  ["reconciliation", "reconcile_role_assignment"],
  ["close", "close_unused_role_assignment"],
] as const)("keeps a review recoverable when late %s settles after an unrelated action refresh", async (operation, rpc) => {
  const reviewId = operation === "confirmation" ? "review-for-old-target" : "a".repeat(64);
  const marker = 'clinic.ownerStaff.assignmentReview:["same-epoch","actor@example.test"]';
  if (operation !== "confirmation") sessionStorage.setItem(marker, reviewId);
  const delayed = vi.fn();
  const allMatching = vi.fn();
  const checks = vi.fn();
  let inspectedOldReview = false;
  let actions = ["list", "roles"];
  let settle!: (response: Response) => void;
  const pending = new Promise<Response>((resolve) => { settle = resolve; });
  const fetch = globalThis.fetch;
  vi.spyOn(globalThis, "fetch").mockImplementation((input, init) => {
    const url = new URL(String(input), "http://localhost:5173");
    if (url.pathname !== `${staffApi}.${rpc}`) return fetch(input, init);
    allMatching(url, init);
    if (delayed.mock.calls.length) return fetch(input, init);
    delayed(url, init);
    return pending;
  });
  server.use(
    http.get(NATIVE_BOOTSTRAP, () => serve("ADM", actions, undefined, ["ADM"])),
    http.get(`${staffApi}.reconcile_role_assignment`, ({ request }) => {
      checks(new URL(request.url).searchParams.get("review_id"));
      return HttpResponse.json({ message: operation === "close" && !inspectedOldReview
        ? { status: "unknown" }
        : { status: operation === "close" ? "not_applied" : "applied", reviewId } });
    }),
  );
  mountStaff("ADM");
  expect(await find("owner-staff-list")).toBeVisible();
  if (operation === "confirmation") {
    fireEvent.click(get("owner-staff-edit-roles"));
    fireEvent.click(await screen.findByRole("checkbox", { name: "Clinic Receptionist" }));
    fireEvent.click(get("owner-staff-role-review"));
    fireEvent.click(get("owner-staff-role-save"));
  } else {
    fireEvent.click(await find("owner-staff-role-reconcile"));
    if (operation === "close") {
      fireEvent.click(await find("owner-staff-role-close-unused"));
    }
  }
  await waitFor(() => expect(delayed).toHaveBeenCalledTimes(1));
  expect(sessionStorage.getItem(marker)).toBe(reviewId);

  vi.spyOn(document, "visibilityState", "get").mockReturnValue("visible");
  actions = ["list", "roles", "create"];
  fireEvent.focus(window);
  expect(await find("owner-staff-add-form")).toBeVisible();
  expect(await find("owner-staff-role-reconcile")).toBeEnabled();
  expect(listRequests).toHaveLength(2);

  await act(async () => {
    settle(HttpResponse.json({ message: operation === "confirmation" ? {
      userId: row().userId, afterRoles: ["Clinic Doctor", "Clinic Receptionist"],
      added: ["Clinic Receptionist"], removed: [], profilePreserved: true,
    } : { status: operation === "close" ? "not_applied" : "applied", reviewId } }));
    await pending;
  });
  expect(sessionStorage.getItem(marker)).toBe(reviewId);
  expect(query("owner-staff-role-applied")).not.toBeInTheDocument();
  expect(query("owner-staff-role-not_applied")).not.toBeInTheDocument();
  expect(checks).toHaveBeenCalledTimes(operation === "close" ? 1 : 0);
  expect(listRequests).toHaveLength(2);
  expect(reviewedTargets).toHaveLength(operation === "confirmation" ? 1 : 0);
  expect(allMatching).toHaveBeenCalledTimes(1);

  inspectedOldReview = true;
  fireEvent.click(get("owner-staff-role-reconcile"));
  expect(await find(operation === "close" ? "owner-staff-role-not_applied" : "owner-staff-role-applied")).toBeVisible();
  expect(checks).toHaveBeenLastCalledWith(reviewId);
  expect(sessionStorage.getItem(marker)).toBeNull();
  expect(delayed).toHaveBeenCalledTimes(1);
  expect(allMatching).toHaveBeenCalledTimes(operation === "reconciliation" ? 2 : 1);
  expect(await find("owner-staff-edit-roles")).toBeEnabled();
});

it("does not enumerate staff or issue a role review without a directory target", async () => {
  const reviews = vi.fn();
  server.use(http.post(`${staffApi}.role_assignment_options`, () => {
    reviews();
    return HttpResponse.error();
  }));
  mount("CAS", ["roles"]);
  expect(await find("owner-staff-exact-account")).toBeVisible();
  fireEvent.change(get("owner-staff-exact-account"), { target: { value: row().userId } });
  fireEvent.focus(window);
  expect(listRequests).toHaveLength(0);
  expect(reviews).not.toHaveBeenCalled();
  expect(query("owner-staff-empty")).not.toBeInTheDocument();
});

const genericOptions = {
  userId: row().userId, version: "native-v1", editContract: "checked-membership-v1",
  roles: ["Clinic Reception Clerk"],
  choices: [
    { role: "Clinic Reception Clerk", label: "Clinic Reception Clerk" },
    { role: "Clinic Intake Clerk", label: "Clinic Intake Clerk" },
  ],
};

const systemManagerCopy = [
  {
    locale: "en", fields: ["First name", "Last name", "Email address"],
    grant: "Grant System Manager", remove: "Remove System Manager",
    effect: "System Manager can administer the entire system, including managing other users and their roles.",
    removal: "This removes the system-wide access granted by System Manager. Other roles may still grant access.",
  },
  {
    locale: "th", fields: ["ชื่อ", "นามสกุล", "อีเมล"],
    grant: "ให้สิทธิ์ System Manager", remove: "ถอนสิทธิ์ System Manager",
    effect: "System Manager มีสิทธิ์ดูแลทั้งระบบ รวมถึงจัดการผู้ใช้อื่นและบทบาทของผู้ใช้เหล่านั้น",
    removal: "การถอนสิทธิ์นี้จะยกเลิกสิทธิ์ดูแลทั้งระบบที่มาจาก System Manager แต่อาจยังเข้าถึงบางส่วนได้จากบทบาทอื่น",
  },
];

it.each(systemManagerCopy)("creates with explicit system-wide access only alongside an ordinary role ($locale)", async ({
  locale, fields, grant, effect,
}) => {
  localStorage.setItem(LOCALE_KEY, locale);
  const identity = { firstName: "Nisa", lastName: "Tan", email: "nisa@example.test" };
  const roles = ["Stock Manager"];
  const writes: unknown[] = [];
  server.use(
    http.get(`${staffApi}.create_options`, () => HttpResponse.json({ message: {
      choices: inventoryRoleChoices, systemManager: { assigned: false },
    } })),
    http.post(`${staffApi}.create_staff`, async ({ request }) => {
      writes.push(await request.json());
      return HttpResponse.json({ message: {
        userId: identity.email, email: identity.email, enabled: true, roles, systemManager: { assigned: true },
      } });
    }),
  );
  const form = await openCreateForm();
  const elevated = form.getByRole("checkbox", { name: "System Manager" });
  expect(elevated).not.toBeChecked();
  expect(elevated).toHaveAccessibleDescription(effect);
  Object.values(identity).forEach((value, index) => {
    fireEvent.change(form.getByRole("textbox", { name: fields[index] }), { target: { value } });
  });
  fireEvent.click(elevated);
  fireEvent.click(get("owner-staff-add-submit"));
  expect(query("owner-staff-add-review")).not.toBeInTheDocument();
  fireEvent.click(form.getByRole("checkbox", { name: "Stock Manager" }));
  fireEvent.click(get("owner-staff-add-submit"));
  expect(get("owner-staff-add-review")).toHaveTextContent(grant);
  expect(get("owner-staff-add-review")).toHaveTextContent(effect);
  expect(writes).toEqual([]);
  fireEvent.click(get("owner-staff-add-confirm"));
  expect(await find("owner-staff-add-created")).toHaveTextContent("System Manager");
  expect(writes).toEqual([{ ...identity, roles, systemManager: { expected: false, desired: true } }]);
});

it("does not put a mapped System Manager choice in the legacy creation list", async () => {
  serveCreateOptions([...inventoryRoleChoices,
    { role: "System Manager", label: "System Manager", clinicRole: "ADM" },
    { role: "Forged Role", label: "System Manager", clinicRole: "ADM" },
  ]);
  const form = await openCreateForm();
  expect(form.getByRole("checkbox", { name: "Stock Manager" })).toBeVisible();
  expect(form.queryByRole("checkbox", { name: /System Manager/ })).not.toBeInTheDocument();
});

it.each([
  { systemManager: undefined }, { systemManager: { assigned: false } },
  { userId: "other@example.test" }, { roles: ["Stock Manager", "Unexpected role"] },
])("does not report success for a mismatched creation receipt (%j)", async (receiptOverride) => {
  const email = "nisa@example.test";
  server.use(
    http.get(`${staffApi}.create_options`, () => HttpResponse.json({ message: {
      choices: inventoryRoleChoices, systemManager: { assigned: false },
    } })),
    http.post(`${staffApi}.create_staff`, () => HttpResponse.json({ message: {
      userId: email, email, enabled: true, roles: ["Stock Manager"], systemManager: { assigned: true },
      ...receiptOverride,
    } })),
  );
  const form = await openCreateForm();
  for (const [name, value] of [["First name", "Nisa"], ["Last name", "Tan"], ["Email address", email]]) {
    fireEvent.change(form.getByRole("textbox", { name }), { target: { value } });
  }
  fireEvent.click(form.getByRole("checkbox", { name: "Stock Manager" }));
  fireEvent.click(form.getByRole("checkbox", { name: "System Manager" }));
  fireEvent.click(get("owner-staff-add-submit"));
  fireEvent.click(get("owner-staff-add-confirm"));
  expect(await find("owner-staff-add-uncertain")).toBeVisible();
  expect(query("owner-staff-add-created")).not.toBeInTheDocument();
});

it("keeps legacy System Manager membership out of an ordinary edit request", async () => {
  const writes: unknown[] = [];
  server.use(
    http.get(`${staffApi}.role_options`, () => HttpResponse.json({ message: genericOptions })),
    http.post(`${staffApi}.update_roles`, async ({ request }) => {
      writes.push(await request.json());
      return HttpResponse.json({ message: {
        userId: row().userId, version: "native-v2",
        beforeRoles: [...genericOptions.roles, "System Manager"],
        afterRoles: [...genericOptions.roles, "System Manager", "Clinic Intake Clerk"],
        beforeUserType: "System User", afterUserType: "System User", automaticAdded: [], automaticRemoved: [],
      } });
    }),
  );
  await openSystemManagerEditor();
  fireEvent.click(await screen.findByRole("checkbox", { name: "Clinic Intake Clerk" }));
  expect(screen.queryByRole("checkbox", { name: "System Manager" })).not.toBeInTheDocument();
  fireEvent.click(get("owner-staff-generic-review"));
  fireEvent.click(get("owner-staff-generic-save"));
  expect(await find("owner-staff-generic-saved")).toBeVisible();
  expect(writes).toEqual([{
    userId: row().userId, version: "native-v1", expectedRoles: genericOptions.roles,
    roles: ["Clinic Reception Clerk", "Clinic Intake Clerk"],
  }]);
});

it.each([false, true])("preserves ordinary membership when System Manager starts assigned=%s", async (assigned) => {
  const writes: unknown[] = [];
  const ordinary = ["Private role", ...genericOptions.roles];
  server.use(
    http.get(`${staffApi}.role_options`, () => HttpResponse.json({ message: {
      ...genericOptions, systemManager: { assigned },
    } })),
    http.post(`${staffApi}.update_roles`, async ({ request }) => {
      writes.push(await request.json());
      return HttpResponse.json({ message: {
        userId: row().userId, version: "native-v2",
        beforeRoles: assigned ? [...ordinary, "System Manager"] : ordinary,
        afterRoles: [...ordinary, "System Manager", ...(assigned ? ["Clinic Intake Clerk"] : [])],
        beforeUserType: "System User", afterUserType: "System User", automaticAdded: [], automaticRemoved: [],
        ...(assigned ? {} : { systemManager: { assigned: true } }),
      } });
    }),
  );
  await openSystemManagerEditor();
  const elevated = await screen.findByRole("checkbox", { name: "System Manager" });
  if (assigned) fireEvent.click(screen.getByRole("checkbox", { name: "Clinic Intake Clerk" }));
  else fireEvent.click(elevated);
  fireEvent.click(get("owner-staff-generic-review"));
  if (!assigned) expect(get("owner-staff-generic-delta")).toHaveTextContent("Grant System Manager");
  fireEvent.click(get("owner-staff-generic-save"));
  expect(await find("owner-staff-generic-saved")).toBeVisible();
  expect(get("owner-staff-generic-result")).toHaveTextContent("System Manager");
  expect(writes).toEqual([{
    userId: row().userId, version: "native-v1", expectedRoles: genericOptions.roles,
    roles: assigned ? ["Clinic Reception Clerk", "Clinic Intake Clerk"] : genericOptions.roles,
    ...(assigned ? {} : { systemManager: { expected: false, desired: true } }),
  }]);
});

it.each(systemManagerCopy)("reopens current membership and reviews a removal without ordinary choices ($locale)", async ({
  locale, remove, removal,
}) => {
  localStorage.setItem(LOCALE_KEY, locale);
  const writes: unknown[] = [];
  server.use(
    http.get(`${staffApi}.role_options`, () => HttpResponse.json({ message: {
      ...genericOptions, choices: [], roles: [], systemManager: { assigned: true },
    } })),
    http.post(`${staffApi}.update_roles`, async ({ request }) => {
      writes.push(await request.json());
      return HttpResponse.json({ message: {
        userId: row().userId, version: "native-v2",
        beforeRoles: ["Private role", "System Manager"], afterRoles: ["Private role"],
        beforeUserType: "System User", afterUserType: "System User", automaticAdded: [], automaticRemoved: [],
        systemManager: { assigned: false },
      } });
    }),
  );
  await openSystemManagerEditor();
  const elevated = await screen.findByRole("checkbox", { name: "System Manager" });
  expect(elevated).toBeChecked();
  expect(get("owner-staff-generic-review")).toBeDisabled();
  fireEvent.click(elevated);
  fireEvent.click(get("owner-staff-generic-review"));
  expect(get("owner-staff-generic-delta")).toHaveTextContent(remove);
  expect(get("owner-staff-generic-delta")).toHaveTextContent(removal);
  expect(writes).toEqual([]);
  fireEvent.click(get("owner-staff-generic-save"));
  expect(await find("owner-staff-generic-saved")).toBeVisible();
  expect(get("owner-staff-generic-result")).not.toHaveTextContent("System Manager");
  expect(writes).toEqual([{
    userId: row().userId, version: "native-v1", expectedRoles: [], roles: [],
    systemManager: { expected: true, desired: false },
  }]);
});

async function openSystemManagerEditor() {
  mount("ADM", ["roles"], ["generic"]);
  fireEvent.change(await find("owner-staff-exact-account"), { target: { value: row().userId } });
  fireEvent.click(get("owner-staff-generic-roles"));
}

it.each([
  { systemManager: undefined }, { systemManager: { assigned: false } },
  { systemManager: { assigned: true }, userId: "other@example.test" },
  { systemManager: { assigned: true }, afterRoles: ["System Manager"] },
])("does not confirm a mismatched System Manager grant receipt (%j)", async (receiptOverride) => {
  server.use(
    http.get(`${staffApi}.role_options`, () => HttpResponse.json({ message: {
      ...genericOptions, systemManager: { assigned: false },
    } })),
    http.post(`${staffApi}.update_roles`, () => HttpResponse.json({ message: {
      userId: row().userId, version: "native-v2",
      beforeRoles: genericOptions.roles, afterRoles: [...genericOptions.roles, "System Manager"],
      beforeUserType: "System User", afterUserType: "System User", automaticAdded: [], automaticRemoved: [],
      ...receiptOverride,
    } })),
  );
  await openSystemManagerEditor();
  fireEvent.click(await screen.findByRole("checkbox", { name: "System Manager" }));
  fireEvent.click(get("owner-staff-generic-review"));
  fireEvent.click(get("owner-staff-generic-save"));
  expect(await find("owner-staff-generic-uncertain")).toBeVisible();
  expect(query("owner-staff-generic-saved")).not.toBeInTheDocument();
});
const healthcareAdministratorChoice = {
  role: "Healthcare Administrator", label: "Healthcare Administrator", clinicRole: "REC",
};

it.each(inventoryRoleLabels)("edits independent server-offered inventory roles ($locale)", async ({
  locale, pharmacy, manager, admin, unavailable,
}) => {
  localStorage.setItem(LOCALE_KEY, locale);
  const expectedRoles = ["Stock Manager"];
  const roles = ["Stock Manager", "Purchase User", "Item Manager"];
  const writes: unknown[] = [];
  server.use(
    http.get(`${staffApi}.role_options`, () => HttpResponse.json({ message: {
      ...genericOptions, roles: expectedRoles, choices: inventoryRoleChoices,
    } })),
    http.post(`${staffApi}.update_roles`, async ({ request }) => {
      writes.push(await request.json());
      return HttpResponse.json({ message: {
        userId: row().userId, version: "native-v2",
        beforeRoles: expectedRoles, afterRoles: roles,
        beforeUserType: "System User", afterUserType: "System User", automaticAdded: [], automaticRemoved: [],
      } });
    }),
  );
  mount("ADM", ["roles"], ["generic"]);
  fireEvent.change(await find("owner-staff-exact-account"), { target: { value: row().userId } });
  fireEvent.click(get("owner-staff-generic-roles"));
  const stockGroup = await screen.findByRole("group", { name: pharmacy });
  const stock = within(stockGroup).getByRole("checkbox", { name: "Stock Manager" });
  expect(stock).toBeChecked();
  selectInventoryRoles(screen, manager, admin);
  expect(stock).toBeChecked();
  expect(screen.getByRole("checkbox", { name: "Clinic Cashier" })).not.toBeChecked();
  fireEvent.click(get("owner-staff-generic-review"));
  const preview = within(get("owner-staff-generic-delta"));
  expectInventoryGrant(preview, "Purchase User", manager, unavailable);
  expectInventoryGrant(preview, "Item Manager", admin, unavailable);
  expect(preview.queryByText("Stock Manager")).not.toBeInTheDocument();
  expect(preview.queryByText("Clinic Cashier")).not.toBeInTheDocument();
  expect(writes).toEqual([]);
  fireEvent.click(get("owner-staff-generic-save"));
  expect(await find("owner-staff-generic-saved")).toBeVisible();
  expect(writes).toEqual([{ userId: row().userId, version: "native-v1", expectedRoles, roles }]);
});

it("removes server-offered roles from a directory row with legacy staff controls unavailable", async () => {
  const target: StaffRow = {
    ...row(), roles: ["ADM", "MGR", "PHA"], enabled: true, editable: false,
    protectedReason: "staff_controls_unavailable", onboardingStatus: null,
  };
  const expectedRoles = ["Purchase User", "Item Manager", "Stock Manager"];
  const roles = ["Stock Manager"];
  const reads = vi.fn();
  const writes: unknown[] = [];
  server.use(
    http.get(`${staffApi}.list_staff`, () => list([target])),
    http.get(`${staffApi}.role_options`, ({ request }) => {
      reads(new URL(request.url).searchParams.get("user_id"));
      return HttpResponse.json({ message: {
        ...genericOptions, userId: target.userId, roles: expectedRoles, choices: inventoryRoleChoices,
      } });
    }),
    http.post(`${staffApi}.update_roles`, async ({ request }) => {
      writes.push(await request.json());
      return HttpResponse.json({ message: {
        userId: target.userId, version: "native-v2",
        beforeRoles: expectedRoles, afterRoles: roles,
        beforeUserType: "System User", afterUserType: "System User", automaticAdded: [], automaticRemoved: [],
      } });
    }),
  );
  mount("ADM", ["list", "roles"], ["generic"]);
  const directoryRow = await find("owner-staff-row");
  expect(directoryRow).toHaveTextContent("Administrator, Owner / manager, Pharmacy / inventory");
  expect(within(directoryRow).getByText("Enabled")).toBeVisible();
  expect(reads).not.toHaveBeenCalled();
  fireEvent.click(within(directoryRow).getByRole("button", { name: `Edit roles for ${target.displayName}` }));

  const purchase = await screen.findByRole("checkbox", { name: "Purchase User" });
  const item = screen.getByRole("checkbox", { name: "Item Manager" });
  const stock = screen.getByRole("checkbox", { name: "Stock Manager" });
  expect(purchase).toBeChecked();
  expect(item).toBeChecked();
  expect(stock).toBeChecked();
  fireEvent.click(purchase);
  expect(item).toBeChecked();
  fireEvent.click(item);
  expect(stock).toBeChecked();
  fireEvent.click(get("owner-staff-generic-review"));
  const preview = within(get("owner-staff-generic-delta"));
  expect(preview.getByRole("heading", { name: "Roles to remove" })).toBeVisible();
  const removals = within(preview.getByRole("list"));
  expectInventoryGrant(removals, "Purchase User", "Owner / manager", "Permission details unavailable");
  expectInventoryGrant(removals, "Item Manager", "Administrator", "Permission details unavailable");
  expect(removals.getAllByRole("listitem")).toHaveLength(2);
  expect(writes).toEqual([]);
  fireEvent.click(get("owner-staff-generic-save"));
  expect(await find("owner-staff-generic-saved")).toBeVisible();
  expect(get("owner-staff-generic-result")).toHaveTextContent("Stock Manager");
  expect(writes).toEqual([{ userId: target.userId, version: "native-v1", expectedRoles, roles }]);
  expect(reads.mock.calls).toEqual([[target.userId]]);
  expect(reviewedTargets).toEqual([]);
});

it("edits Reception, Cashier and Stock Manager as independent native memberships", async () => {
  const writes: unknown[] = [];
  const roles = ["Clinic Reception Clerk", "Clinic Cashier", "Stock Manager"];
  server.use(
    http.get(`${staffApi}.role_options`, () => HttpResponse.json({ message: {
      ...genericOptions,
      choices: [
        { ...genericOptions.choices[0], clinicRole: "REC" },
        { role: "Clinic Cashier", label: "Clinic Cashier", clinicRole: "CAS", permissionSummary: [
          { doctype: "Sales Invoice", level: 0, ifOwner: false, actions: ["read"] },
        ] },
        { role: "Stock Manager", label: "Stock Manager", clinicRole: "PHA" },
        { role: "Clinic Nurse", label: "Clinic Nurse", clinicRole: "NUR" },
      ],
    } })),
    http.post(`${staffApi}.update_roles`, async ({ request }) => {
      writes.push(await request.json());
      return HttpResponse.json({ message: {
        userId: row().userId, version: "native-v2",
        beforeRoles: ["Clinic Reception Clerk"], afterRoles: roles,
        beforeUserType: "System User", afterUserType: "System User", automaticAdded: [], automaticRemoved: [],
      } });
    }),
  );
  mount("MGR", ["roles"], ["generic"]);
  fireEvent.change(await find("owner-staff-exact-account"), { target: { value: row().userId } });
  fireEvent.click(get("owner-staff-generic-roles"));
  expect(await screen.findByRole("checkbox", { name: "Clinic Reception Clerk" })).toBeChecked();
  for (const [group, role] of [["Cashier", "Clinic Cashier"], ["Pharmacy / inventory", "Stock Manager"]]) {
    const checkbox = within(screen.getByRole("group", { name: group })).getByRole("checkbox", { name: role });
    expect(checkbox).not.toBeChecked();
    expect(checkbox).toBeEnabled();
    fireEvent.click(checkbox);
  }
  fireEvent.click(get("owner-staff-generic-review"));
  const preview = within(get("owner-staff-generic-delta"));
  expect(preview.getByText(/separately granted permissions remain active/i)).toBeVisible();
  expect(preview.getByText("Clinic Cashier")).toBeVisible();
  expect(preview.getByText("Stock Manager")).toBeVisible();
  expect(preview.getByText("Sales Invoice")).toBeVisible();
  expect(preview.queryByText("Clinic Nurse")).not.toBeInTheDocument();
  expect(writes).toEqual([]);
  fireEvent.click(get("owner-staff-generic-save"));
  expect(await find("owner-staff-generic-saved")).toBeVisible();
  expect(writes).toEqual([{
    userId: row().userId, version: "native-v1", expectedRoles: ["Clinic Reception Clerk"], roles,
  }]);
});

it("shows exact REC Healthcare Administrator as checked in generic membership", async () => {
  server.use(http.get(`${staffApi}.role_options`, () => HttpResponse.json({ message: {
    ...genericOptions,
    roles: [healthcareAdministratorChoice.role],
    choices: [healthcareAdministratorChoice, ...genericOptions.choices],
  } })));
  mount("CAS", ["roles"], ["generic"]);
  fireEvent.change(await find("owner-staff-exact-account"), { target: { value: row().userId } });
  fireEvent.click(get("owner-staff-generic-roles"));
  expect(await screen.findByRole("checkbox", { name: healthcareAdministratorChoice.role })).toBeChecked();
});
it("keeps Healthcare Administrator protected in reviewed assignment", async () => {
  server.use(http.post(`${staffApi}.role_assignment_options`, () => HttpResponse.json({ message: {
    userId: row().userId, version: "native-v1", reviewId: "review-protected-role", currentRoles: [],
    allowedAdditions: [{ key: "REC", ...healthcareAdministratorChoice }],
  } })));
  mount("CAS", ["roles"], ["reviewed"]);
  fireEvent.change(await find("owner-staff-exact-account"), { target: { value: row().userId } });
  fireEvent.click(get("owner-staff-edit-roles"));
  expect(await find("owner-staff-role-empty")).toBeVisible();
  expect(screen.queryByRole("checkbox", { name: healthcareAdministratorChoice.role })).not.toBeInTheDocument();
});
it.each([
  [["roles"], null], [["roles"], "generic"], [["roles"], ["generic", "unknown"]],
  [["list"], ["generic", "reviewed"]], [["roles"], []],
])("requires roles action and valid native mode evidence: %j %j", async (actions, modes) => {
  mount("CAS", actions, modes);
  await find((actions as string[]).includes("list") ? "owner-staff-list" : "owner-staff-denied");
  expect(query("owner-staff-exact-account")).not.toBeInTheDocument();
  expect(query("owner-staff-generic-roles")).not.toBeInTheDocument();
  expect(query("owner-staff-edit-roles")).not.toBeInTheDocument();
});

it("uses distinct explicit operations and issues one reviewed preview under StrictMode", async () => {
  const preview = vi.fn();
  const fetch = globalThis.fetch;
  vi.spyOn(globalThis, "fetch").mockImplementation((input, init) => {
    if (String(input).endsWith(".role_assignment_options")) preview(init?.method);
    return fetch(input, init);
  });
  mount("CAS", ["list", "roles"], ["generic", "reviewed"], true);
  expect(await find("owner-staff-generic-roles")).toBeVisible();
  expect(preview).not.toHaveBeenCalled();
  fireEvent.click(get("owner-staff-edit-roles"));
  await screen.findByRole("checkbox", { name: "Clinic Receptionist" });
  expect(preview.mock.calls).toEqual([["POST"]]);
});

it("opens a reviewed preview for one exact account without listing or querying as the user types", async () => {
  mount("CAS", ["roles"], ["reviewed"], true);
  const input = await find("owner-staff-exact-account");
  expect(input).toHaveAttribute("autocomplete", "off");
  fireEvent.change(input, { target: { value: `${row().userId} ` } });
  fireEvent.click(get("owner-staff-edit-roles"));
  expect(get("owner-staff-edit-roles")).toHaveAttribute("aria-disabled", "true");
  expect(reviewedTargets).toHaveLength(0);
  fireEvent.change(input, { target: { value: row().userId } });
  fireEvent.click(get("owner-staff-edit-roles"));
  expect(await screen.findByRole("checkbox", { name: "Clinic Receptionist" })).toBeVisible();
  expect(reviewedTargets).toEqual([row().userId]);
  expect(listRequests).toHaveLength(0);
  expect(query("owner-staff-generic-roles")).not.toBeInTheDocument();
});

it("reviews exact Thai generic changes for a no-list account and sends only checked membership", async () => {
  localStorage.setItem(LOCALE_KEY, "th");
  installViewport(390);
  const reads = vi.fn();
  const writes = vi.fn();
  server.use(
    http.get(`${staffApi}.role_options`, ({ request }) => {
      reads(new URL(request.url).searchParams.get("user_id"));
      return HttpResponse.json({ message: {
        ...genericOptions,
        choices: [
          { role: "Clinic Reception Clerk", label: "Clinic Reception Clerk", clinicRole: "REC" },
          { role: "Clinic Intake Clerk", label: "Clinic Intake Clerk", clinicRole: "REC", permissionSummary: [
            { doctype: "Intake Note", level: 2, ifOwner: true, actions: ["read", "write"] },
          ] },
          { role: "Unselected alternative", label: "Unselected alternative", clinicRole: "REC" },
        ],
      } });
    }),
    http.post(`${staffApi}.update_roles`, async ({ request }) => {
      writes(await request.json(), request.headers.get("X-Frappe-CSRF-Token"), request.headers.get("X-Clinic-Workspace"));
      return HttpResponse.json({ message: {
        userId: row().userId, version: "native-v2",
        beforeRoles: ["Clinic Reception Clerk", "Unrelated private role"],
        afterRoles: ["Clinic Intake Clerk", "Unrelated private role"],
        beforeUserType: "System User", afterUserType: "System User", automaticAdded: [], automaticRemoved: [],
      } });
    }),
  );
  mount("CAS", ["roles"], ["generic"]);
  fireEvent.change(await find("owner-staff-exact-account"), { target: { value: row().userId } });
  expect(reads).not.toHaveBeenCalled();
  expect(query("owner-staff-edit-roles")).not.toBeInTheDocument();
  fireEvent.click(get("owner-staff-generic-roles"));
  fireEvent.click(await screen.findByRole("checkbox", { name: "Clinic Reception Clerk" }));
  fireEvent.click(screen.getByRole("checkbox", { name: "Clinic Intake Clerk" }));
  expect(screen.getByRole("group", { name: "เจ้าหน้าที่ต้อนรับ" })).toBeVisible();
  fireEvent.click(get("owner-staff-generic-review"));
  const exact = get("owner-staff-generic-delta");
  expect(exact).toHaveTextContent("สิทธิ์เสริมที่มอบแยกไว้ยังคงมีผล");
  expect(within(exact).getByRole("heading", { name: "ตรวจสอบการเปลี่ยนแปลง" })).toHaveFocus();
  expect(within(exact).getByText(row().userId)).toBeVisible();
  expect(within(exact).getByText("Clinic Reception Clerk")).toBeVisible();
  expect(within(exact).getByText("Clinic Intake Clerk")).toBeVisible();
  expect(within(exact).getByText("Intake Note")).toBeVisible();
  expect(exact).toHaveTextContent("ระดับสิทธิ์ 2");
  expect(exact).toHaveTextContent("เฉพาะเอกสารที่เป็นเจ้าของ");
  expect(exact).toHaveTextContent("ไม่สามารถแสดงรายละเอียดสิทธิ์ได้");
  expect(exact).not.toHaveTextContent("Unselected alternative");
  expect(writes).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "เปลี่ยนรายการที่เลือก" }));
  const intake = screen.getByRole("checkbox", { name: "Clinic Intake Clerk" });
  expect(intake).toBeChecked();
  expect(intake).toHaveFocus();
  fireEvent.click(get("owner-staff-generic-review"));
  fireEvent.click(get("owner-staff-generic-save"));
  expect(await find("owner-staff-generic-saved")).toBeVisible();
  expect(get("owner-staff-generic-result")).toHaveTextContent("Clinic Intake Clerk");
  expect(get("owner-staff-generic-result")).not.toHaveTextContent("Clinic Reception Clerk");
  expect(writes.mock.calls).toEqual([[{
    userId: row().userId, version: "native-v1",
    expectedRoles: ["Clinic Reception Clerk"], roles: ["Clinic Intake Clerk"],
  }, "native-csrf", "CAS"]]);
  expect(reads.mock.calls).toEqual([[row().userId]]);
  expect(listRequests).toHaveLength(0);
  expect(reviewedTargets).toHaveLength(0);
  expect(screen.queryByText("Unrelated private role")).not.toBeInTheDocument();
  expect(JSON.stringify([localStorage, sessionStorage, window.location.href])).not.toContain(row().userId);
});

it.each([null, "unrecognized-v2"])("inspects generic options without a recognized edit contract (%s)", async (editContract) => {
  server.use(http.get(`${staffApi}.role_options`, () => HttpResponse.json({ message: { ...genericOptions, editContract: editContract ?? undefined } })));
  mount("CAS", ["roles"], ["generic"]);
  fireEvent.change(await find("owner-staff-exact-account"), { target: { value: row().userId } });
  fireEvent.click(get("owner-staff-generic-roles"));
  expect(await find("owner-staff-generic-readonly")).toBeVisible();
  expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
  expect(query("owner-staff-generic-save")).not.toBeInTheDocument();
});

it("ignores late generic options after cancel and inspection of a different exact account", async () => {
  let release!: (response: Response) => void;
  const pending = new Promise<Response>((resolve) => { release = resolve; });
  const reads = vi.fn();
  const second = "another@example.test";
  server.use(http.get(`${staffApi}.role_options`, ({ request }) => {
    const userId = new URL(request.url).searchParams.get("user_id");
    reads(userId);
    return userId === row().userId ? pending : HttpResponse.json({ message: {
      ...genericOptions, userId: second, roles: [], choices: [{ role: "New role", label: "New role" }],
    } });
  }));
  mount("CAS", ["roles"], ["generic"]);
  const input = await find("owner-staff-exact-account");
  fireEvent.change(input, { target: { value: row().userId } });
  fireEvent.click(get("owner-staff-generic-roles"));
  await waitFor(() => expect(reads).toHaveBeenCalledWith(row().userId));
  fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
  fireEvent.change(input, { target: { value: second } });
  fireEvent.click(get("owner-staff-generic-roles"));
  expect(await screen.findByRole("checkbox", { name: "New role" })).toBeVisible();
  await act(async () => { release(HttpResponse.json({ message: genericOptions })); await pending; });
  expect(screen.getByRole("checkbox", { name: "New role" })).toBeVisible();
  expect(screen.queryByText("Clinic Reception Clerk")).not.toBeInTheDocument();
  expect(reads.mock.calls).toEqual([[row().userId], [second]]);
});

it("discards a reviewed native role proposal when switching exact accounts", async () => {
  const second = "another@example.test";
  server.use(http.get(`${staffApi}.role_options`, ({ request }) => {
    const userId = new URL(request.url).searchParams.get("user_id");
    return HttpResponse.json({ message: {
      ...genericOptions, userId, roles: [],
      choices: [{ role: "Intake Staff", label: "Intake Staff", clinicRole: userId === second ? "NUR" : "REC" }],
    } });
  }));
  mount("CAS", ["roles"], ["generic"]);
  const input = await find("owner-staff-exact-account");
  fireEvent.change(input, { target: { value: row().userId } });
  fireEvent.click(get("owner-staff-generic-roles"));
  fireEvent.click(await screen.findByRole("checkbox", { name: "Intake Staff" }));
  fireEvent.click(get("owner-staff-generic-review"));
  expect(get("owner-staff-generic-delta")).toHaveTextContent("Receptionist");
  fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
  fireEvent.change(input, { target: { value: second } });
  fireEvent.click(get("owner-staff-generic-roles"));
  expect(await screen.findByRole("checkbox", { name: "Intake Staff" })).not.toBeChecked();
  expect(screen.getByRole("group", { name: "Nurse / assistant" })).toBeVisible();
  expect(get("owner-staff-generic-review")).toBeDisabled();
  expect(query("owner-staff-generic-delta")).not.toBeInTheDocument();
});

it.each([403, 404])("denies generic target lookup (%s) without revealing target details or starting a reviewed preview", async (status) => {
  const reads = vi.fn(() => HttpResponse.json({ message: genericOptions }, { status }));
  server.use(http.get(`${staffApi}.role_options`, reads));
  mount("CAS", ["roles"], ["generic", "reviewed"]);
  fireEvent.change(await find("owner-staff-exact-account"), { target: { value: row().userId } });
  fireEvent.click(get("owner-staff-generic-roles"));
  expect(await find("owner-staff-generic-denied")).toBeVisible();
  expect(screen.queryByText("Clinic Reception Clerk")).not.toBeInTheDocument();
  expect(reads).toHaveBeenCalledTimes(1);
  expect(reviewedTargets).toHaveLength(0);
  expect(listRequests).toHaveLength(0);
});

it("clears a pending options request after a mode-only refresh without issuing reviewed preview", async () => {
  let modes = ["generic", "reviewed"];
  let settle!: (result: Response) => void;
  const pending = new Promise<Response>((resolve) => { settle = resolve; });
  const reads = vi.fn(() => pending);
  server.use(
    http.get(NATIVE_BOOTSTRAP, () => serve("ADM", ["roles"], undefined, ["ADM"], undefined, modes)),
    http.get(`${staffApi}.role_options`, reads),
  );
  mountStaff("ADM");
  fireEvent.change(await find("owner-staff-exact-account"), { target: { value: row().userId } });
  fireEvent.click(get("owner-staff-generic-roles"));
  await waitFor(() => expect(reads).toHaveBeenCalledTimes(1));
  modes = ["reviewed"];
  vi.spyOn(document, "visibilityState", "get").mockReturnValue("visible");
  fireEvent.focus(window);
  await waitFor(() => expect(query("owner-staff-generic-roles")).not.toBeInTheDocument());
  expect(get("owner-staff-exact-account")).toHaveValue("");
  await act(async () => { settle(HttpResponse.json({ message: genericOptions })); await pending; });
  expect(screen.queryByText("Clinic Reception Clerk")).not.toBeInTheDocument();
  expect(reviewedTargets).toHaveLength(0);
});

it("holds the generic write lock when staff route unmounts and remounts", async () => {
  let finish!: (response: Response) => void;
  const pending = new Promise<Response>((resolve) => { finish = resolve; });
  const writes = vi.fn(() => pending);
  const reads = vi.fn(() => HttpResponse.json({ message: genericOptions }));
  server.use(http.get(`${staffApi}.role_options`, reads), http.post(`${staffApi}.update_roles`, writes));
  mount("CAS", ["roles"], ["generic", "reviewed"]);
  fireEvent.change(await find("owner-staff-exact-account"), { target: { value: row().userId } });
  fireEvent.click(get("owner-staff-generic-roles"));
  fireEvent.click(await screen.findByRole("checkbox", { name: "Clinic Intake Clerk" }));
  fireEvent.click(get("owner-staff-generic-review"));
  fireEvent.click(get("owner-staff-generic-save"));
  await waitFor(() => expect(writes).toHaveBeenCalledTimes(1));
  fireEvent.click(screen.getByRole("link", { name: "Leave staff test route" }));
  expect(query("owner-staff")).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("link", { name: "Return to staff test route" }));
  try {
    expect(await find("owner-staff-exact-account")).toBeDisabled();
    fireEvent.click(get("owner-staff-edit-roles"));
    fireEvent.click(get("owner-staff-generic-roles"));
    expect(reads).toHaveBeenCalledTimes(1);
    expect(reviewedTargets).toHaveLength(0);
  } finally {
    await act(async () => {
      finish(HttpResponse.json({ message: { code: "STALE_VERSION" } }, { status: 409 }));
      await pending;
    });
  }
  await waitFor(() => expect(get("owner-staff-exact-account")).toBeEnabled());
  expect(query("owner-staff-generic-stale")).not.toBeInTheDocument();
  expect(writes).toHaveBeenCalledTimes(1);
});

it.each(["ADM", "DOC"] as const)("does not let an older delayed focus bootstrap swallow a revocation recheck after 403 (%s)", async (role) => {
  let modes = ["generic", "reviewed"];
  let release!: () => void;
  const held = new Promise<void>((resolve) => { release = resolve; });
  const bootstraps = vi.fn();
  server.use(
    http.get(NATIVE_BOOTSTRAP, async () => {
      bootstraps();
      const result = serve(role, ["roles"], undefined, [role], undefined, modes);
      if (bootstraps.mock.calls.length === 2) await held;
      return result;
    }),
    http.get(`${api}.test_permission`, () => new HttpResponse(null, { status: 403 })),
  );
  mountStaff(role);
  expect(await find("owner-staff-generic-roles")).toBeVisible();
  vi.spyOn(document, "visibilityState", "get").mockReturnValue("visible");
  fireEvent.focus(window);
  await waitFor(() => expect(bootstraps).toHaveBeenCalledTimes(2));
  if (role === "DOC") expect(get("native-hours-auth")).toHaveTextContent("checking");
  modes = ["reviewed"];
  try {
    fireEvent.click(screen.getByRole("button", { name: "Check unrelated permission" }));
    await waitFor(() => expect(query("owner-staff-generic-roles")).not.toBeInTheDocument());
    expect(get("owner-staff-edit-roles")).toBeVisible();
    expect(get("native-hours-auth")).toHaveTextContent("confirmed");
  } finally {
    await act(async () => { release(); await held; });
  }
  expect(query("owner-staff-generic-roles")).not.toBeInTheDocument();
  expect(bootstraps).toHaveBeenCalledTimes(3);
  expect(reviewedTargets).toHaveLength(0);
});

it("keeps a reviewed recovery marker across a mode-only 403 recheck and does not replay", async () => {
  const marker = 'clinic.ownerStaff.assignmentReview:["same-epoch","actor@example.test"]';
  const fetch = globalThis.fetch;
  let release!: (response: Response) => void;
  const pending = new Promise<Response>((resolve) => { release = resolve; });
  const allConfirmations = vi.fn(() => pending);
  let modes = ["generic", "reviewed"];
  vi.spyOn(globalThis, "fetch").mockImplementation((input, init) =>
    String(input).endsWith(".confirm_role_assignment") ? allConfirmations() : fetch(input, init));
  server.use(
    http.get(NATIVE_BOOTSTRAP, () => serve("ADM", ["roles"], undefined, ["ADM"], undefined, modes)),
    http.get(`${api}.test_permission`, () => new HttpResponse(null, { status: 403 })),
  );
  mountStaff("ADM");
  fireEvent.change(await find("owner-staff-exact-account"), { target: { value: row().userId } });
  fireEvent.click(get("owner-staff-edit-roles"));
  fireEvent.click(await screen.findByRole("checkbox", { name: "Clinic Receptionist" }));
  fireEvent.click(get("owner-staff-role-review"));
  fireEvent.click(get("owner-staff-role-save"));
  expect(sessionStorage.getItem(marker)).toBe("review-for-old-target");
  modes = ["generic"];
  fireEvent.click(screen.getByRole("button", { name: "Check unrelated permission" }));
  await waitFor(() => expect(query("owner-staff-role-editor")).not.toBeInTheDocument());
  expect(query("owner-staff-role-reconcile")).not.toBeInTheDocument();
  expect(get("owner-staff-generic-roles")).toHaveAttribute("aria-disabled", "true");
  await act(async () => {
    release(HttpResponse.json({ message: {
      userId: row().userId, afterRoles: ["Clinic Doctor", "Clinic Receptionist"],
      added: ["Clinic Receptionist"], removed: [], profilePreserved: true,
    } }));
    await pending;
  });
  expect(sessionStorage.getItem(marker)).toBe("review-for-old-target");
  expect(query("owner-staff-role-result")).not.toBeInTheDocument();
  modes = ["generic", "reviewed"];
  fireEvent.click(screen.getByRole("button", { name: "Check unrelated permission" }));
  expect(await find("owner-staff-role-reconcile")).toBeVisible();
  expect(allConfirmations).toHaveBeenCalledTimes(1);
  expect(reviewedTargets).toEqual([row().userId]);
});

it.each([
  { userId: "different@example.test" },
  { version: "" },
  { roles: ["unlisted role"] },
  { choices: [genericOptions.choices[0], genericOptions.choices[0]] },
  { choices: [{ ...genericOptions.choices[0], label: "Different label", clinicRole: "REC" }] },
  { choices: [...genericOptions.choices, { role: "sYstEm MaNaGer", label: "sYstEm MaNaGer" }] },
  { choices: [...genericOptions.choices, { ...healthcareAdministratorChoice, clinicRole: undefined }] },
  { choices: [...genericOptions.choices, { ...healthcareAdministratorChoice, clinicRole: "CAS" }] },
  { choices: [...genericOptions.choices, { ...healthcareAdministratorChoice, label: "healthcare administrator" }] },
  { choices: [...genericOptions.choices, {
    ...healthcareAdministratorChoice, role: "healthcare administrator", label: "healthcare administrator",
  }] },
  { choices: [...genericOptions.choices, healthcareAdministratorChoice], editContract: undefined },
  { choices: [...genericOptions.choices, healthcareAdministratorChoice], editContract: "unrecognized-v2" },
  {
    roles: ["Owner"],
    choices: [...genericOptions.choices, { role: "Owner", label: "Owner" }],
  },
])("rejects inconsistent generic options without displaying roles: %j", async (override) => {
  server.use(http.get(`${staffApi}.role_options`, () => HttpResponse.json({ message: { ...genericOptions, ...override } })));
  mount("CAS", ["roles"], ["generic"]);
  fireEvent.change(await find("owner-staff-exact-account"), { target: { value: row().userId } });
  fireEvent.click(get("owner-staff-generic-roles"));
  expect(await find("owner-staff-generic-unavailable")).toBeVisible();
  expect(screen.queryByText("Clinic Reception Clerk")).not.toBeInTheDocument();
  expect(query("owner-staff-generic-save")).not.toBeInTheDocument();
});

it.each([
  [409, { code: "STALE_VERSION" }, "stale"],
  [200, {
    userId: row().userId, version: "native-v2", beforeRoles: ["Clinic Reception Clerk", "Hidden"],
    afterRoles: ["Clinic Reception Clerk", "Clinic Intake Clerk"],
    automaticAdded: [], automaticRemoved: [], beforeUserType: "System User", afterUserType: "System User",
  }, "uncertain"],
] as const)("never retries or switches after generic %s (%s)", async (status, message, failure) => {
  const writes = vi.fn(() => HttpResponse.json({ message }, { status }));
  server.use(
    http.get(`${staffApi}.role_options`, () => HttpResponse.json({ message: genericOptions })),
    http.post(`${staffApi}.update_roles`, writes),
  );
  mount("CAS", ["roles"], ["generic", "reviewed"]);
  fireEvent.change(await find("owner-staff-exact-account"), { target: { value: row().userId } });
  fireEvent.click(get("owner-staff-generic-roles"));
  fireEvent.click(await screen.findByRole("checkbox", { name: "Clinic Intake Clerk" }));
  fireEvent.click(get("owner-staff-generic-review"));
  fireEvent.click(get("owner-staff-generic-save"));
  expect(await find(`owner-staff-generic-${failure}`)).toBeVisible();
  expect(query("owner-staff-generic-save")).not.toBeInTheDocument();
  expect(reviewedTargets).toHaveLength(0);
  expect(writes).toHaveBeenCalledTimes(1);
});

it("links native Admin to the shared staff route when advertised", async () => {
  server.use(http.get(NATIVE_BOOTSTRAP, () => serve("ADM", ["create"])));
  renderWithFixtures(<RequireSession><AdminUsersPage /></RequireSession>, { role: "ADM", path: ROUTES.adminUsers });
  expect(await screen.findByRole("link", { name: "Staff & roles" })).toHaveAttribute("href", ROUTES.ownerStaff);
});
