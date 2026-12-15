import { act, fireEvent, screen, waitFor } from "@testing-library/react";
import { http, HttpResponse } from "msw";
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
) {
  return HttpResponse.json({ message: {
    mode: "live", sessionEpoch, csrfToken: "native-csrf",
    user: { id: userId, displayName: userId, roles: role ? [role] : [] },
    eligibleWorkspaces,
    capabilities: role ? { "write.owner.staff": "enabled" } : {},
    staffActions,
  } });
}

function row() {
  return {
    userId: "old@example.test", displayName: "Previous staff member",
    enabled: true, roles: ["DOC"], editable: false, protectedReason: null,
    onboardingStatus: null, version: "v1",
  };
}

function list(staff: ReturnType<typeof row>[] = [row()]) {
  return HttpResponse.json({ message: { staff, start: 0, pageSize: 25, hasMore: false } });
}

function StaffUnderTest() {
  const { refresh } = useSession();
  return (
    <AppShell>
      <button onClick={() => void refresh()}>Refresh session</button>
      <label>Unrelated draft<input /></label>
      <button onClick={() => void frappeRequest("clinic_ui.api.test_permission").catch(() => {})}>
        Check unrelated permission
      </button>
      <OwnerStaffRoute />
    </AppShell>
  );
}

function mount(role: RoleCode, staffActions?: unknown) {
  server.use(http.get(NATIVE_BOOTSTRAP, () => serve(role, staffActions)));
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
  expect(await find("owner-hours")).toBeVisible();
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
  const checks = vi.fn();
  let inspectedOldReview = false;
  let actions = ["list", "roles"];
  let settle!: (response: Response) => void;
  const pending = new Promise<Response>((resolve) => { settle = resolve; });
  const fetch = globalThis.fetch;
  vi.spyOn(globalThis, "fetch").mockImplementation((input, init) => {
    const url = new URL(String(input), "http://localhost:5173");
    if (url.pathname !== `${staffApi}.${rpc}` || delayed.mock.calls.length) return fetch(input, init);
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

  inspectedOldReview = true;
  fireEvent.click(get("owner-staff-role-reconcile"));
  expect(await find(operation === "close" ? "owner-staff-role-not_applied" : "owner-staff-role-applied")).toBeVisible();
  expect(checks).toHaveBeenLastCalledWith(reviewId);
  expect(sessionStorage.getItem(marker)).toBeNull();
  expect(delayed).toHaveBeenCalledTimes(1);
  expect(await find("owner-staff-edit-roles")).toBeEnabled();
});

it("does not enumerate staff or issue a role review without a directory target", async () => {
  const reviews = vi.fn();
  server.use(http.post(`${staffApi}.role_assignment_options`, () => {
    reviews();
    return HttpResponse.error();
  }));
  mount("CAS", ["roles"]);
  expect(await screen.findByText("Staff records are not available to select for role review.")).toBeVisible();
  expect(listRequests).toHaveLength(0);
  expect(reviews).not.toHaveBeenCalled();
  expect(query("owner-staff-empty")).not.toBeInTheDocument();
});

it("links native Admin to the shared staff route when advertised", async () => {
  server.use(http.get(NATIVE_BOOTSTRAP, () => serve("ADM", ["create"])));
  renderWithFixtures(<RequireSession><AdminUsersPage /></RequireSession>, { role: "ADM", path: ROUTES.adminUsers });
  expect(await screen.findByRole("link", { name: "Staff & roles" })).toHaveAttribute("href", ROUTES.ownerStaff);
});
