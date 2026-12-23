import { fireEvent, screen } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { RequireSession } from "../../app/guards";
import { ROUTES } from "../../app/routes";
import { LOCALE_KEY } from "../../i18n/locale-storage";
import { server } from "../../test/msw/server";
import { NATIVE_BOOTSTRAP, nativeSession } from "../../test/network-spy";
import { renderWithFixtures } from "../../test/render";
import { installViewport } from "../../test/setup";
import { OwnerStaffRoute } from "./OwnerStaffPage";

const staffApi = "/api/method/clinic_ui.api.owner_staff";
const target = "target@example.test";
const role = "Clinic Accounting Setup";
const ordinary = { role: "Healthcare Administrator", label: "Healthcare Administrator", clinicRole: "REC" };
const admin = { role: "Item Manager", label: "Item Manager", clinicRole: "ADM" };

beforeEach(() => {
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  localStorage.setItem(LOCALE_KEY, "en");
  installViewport(390);
});

afterEach(() => {
  vi.unstubAllEnvs();
  localStorage.removeItem(LOCALE_KEY);
  sessionStorage.clear();
});

async function openEditor(assigned?: boolean, { withAdmin = false, acknowledge = true } = {}) {
  const writes: unknown[] = [];
  const roles = withAdmin ? [ordinary.role, admin.role] : [ordinary.role];
  const current = [...roles, "Employee"];
  server.use(
    http.get(NATIVE_BOOTSTRAP, () => nativeSession(
      "ADM", { "write.owner.staff": "enabled" }, ["roles"], ["generic"],
    )),
    http.get(`${staffApi}.role_options`, () => HttpResponse.json({ message: {
      userId: target,
      version: "native-v1",
      editContract: "checked-membership-v1",
      roles,
      choices: withAdmin ? [ordinary, admin] : [ordinary],
      ...(assigned !== undefined && { accountingSetup: { assigned } }),
    } })),
    http.post(`${staffApi}.update_roles`, async ({ request }) => {
      writes.push(await request.json());
      return HttpResponse.json({ message: {
        userId: target,
        version: "native-v2",
        beforeRoles: assigned ? [...current, role] : current,
        afterRoles: assigned ? current : [...current, role],
        beforeUserType: "System User",
        afterUserType: "System User",
        automaticAdded: [],
        automaticRemoved: [],
        ...(acknowledge && { accountingSetup: { assigned: !assigned } }),
      } });
    }),
  );
  renderWithFixtures(<RequireSession><OwnerStaffRoute /></RequireSession>, {
    role: "ADM",
    path: ROUTES.ownerStaff,
  });
  fireEvent.change(await screen.findByTestId("owner-staff-exact-account"), { target: { value: target } });
  fireEvent.click(screen.getByTestId("owner-staff-generic-roles"));
  await screen.findByRole("checkbox", { name: ordinary.role });
  return writes;
}

it("grants only accounting setup after review without target System Manager", async () => {
  const writes = await openEditor(false, { withAdmin: true });
  const checkbox = screen.getByRole("checkbox", { name: role });
  expect(checkbox).not.toBeChecked();
  expect(screen.queryByRole("checkbox", { name: "System Manager" })).not.toBeInTheDocument();
  expect(screen.getByTestId("owner-staff-generic-review")).toBeDisabled();

  fireEvent.click(checkbox);
  fireEvent.click(screen.getByTestId("owner-staff-generic-review"));
  expect(screen.getByTestId("owner-staff-generic-delta")).toBeVisible();
  expect(writes).toEqual([]);

  fireEvent.click(screen.getByRole("button", { name: "Change selection" }));
  expect(screen.getByRole("checkbox", { name: role })).toHaveFocus();
  fireEvent.click(screen.getByTestId("owner-staff-generic-review"));
  fireEvent.click(screen.getByTestId("owner-staff-generic-save"));
  expect(await screen.findByTestId("owner-staff-generic-saved")).toBeVisible();
  expect(writes).toEqual([{
    userId: target,
    version: "native-v1",
    expectedRoles: [ordinary.role, admin.role],
    roles: [ordinary.role, admin.role],
    accountingSetup: { expected: false, desired: true },
  }]);
  const result = screen.getByTestId("owner-staff-generic-result");
  expect(result).toHaveTextContent(role);
  expect(result).toHaveTextContent(ordinary.role);
  expect(result).not.toHaveTextContent("System Manager");
});

it("keeps ADM in place until accounting is revoked in its own save", async () => {
  const writes = await openEditor(true, { withAdmin: true });
  const accounting = screen.getByRole("checkbox", { name: role });
  const itemManager = screen.getByRole("checkbox", { name: admin.role });
  const review = screen.getByTestId("owner-staff-generic-review");
  expect(accounting).toBeChecked();

  fireEvent.click(itemManager);
  expect(review).toBeDisabled();
  fireEvent.click(accounting);
  expect(review).toBeDisabled();
  fireEvent.click(itemManager);
  expect(review).toBeEnabled();
  fireEvent.click(review);
  fireEvent.click(screen.getByTestId("owner-staff-generic-save"));

  expect(await screen.findByTestId("owner-staff-generic-saved")).toBeVisible();
  expect(writes).toEqual([{
    userId: target,
    version: "native-v1",
    expectedRoles: [ordinary.role, admin.role],
    roles: [ordinary.role, admin.role],
    accountingSetup: { expected: true, desired: false },
  }]);
  expect(screen.getByTestId("owner-staff-generic-result")).not.toHaveTextContent(role);
});

it("does not bundle accounting setup with an ordinary role change", async () => {
  const writes = await openEditor(false, { withAdmin: true });
  fireEvent.click(screen.getByRole("checkbox", { name: role }));
  fireEvent.click(screen.getByRole("checkbox", { name: ordinary.role }));
  expect(screen.getByTestId("owner-staff-generic-review")).toBeDisabled();
  expect(writes).toEqual([]);
});

it("does not offer accounting setup when options omit it", async () => {
  await openEditor();
  expect(screen.queryByRole("checkbox", { name: role })).not.toBeInTheDocument();
});

it("does not report success when the accounting grant is not acknowledged", async () => {
  const writes = await openEditor(false, { withAdmin: true, acknowledge: false });
  fireEvent.click(screen.getByRole("checkbox", { name: role }));
  fireEvent.click(screen.getByTestId("owner-staff-generic-review"));
  fireEvent.click(screen.getByTestId("owner-staff-generic-save"));
  expect(await screen.findByTestId("owner-staff-generic-uncertain")).toBeVisible();
  expect(writes).toHaveLength(1);
});
