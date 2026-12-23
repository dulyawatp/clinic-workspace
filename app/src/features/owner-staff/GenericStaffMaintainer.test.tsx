import { fireEvent, screen, within } from "@testing-library/react";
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
const role = "Clinic Clinical Master Maintainer";
const ordinary = { role: "Item Manager", label: "Item Manager", clinicRole: "ADM" };
const ordinaryChoice = { role: "Healthcare Administrator", label: "Healthcare Administrator", clinicRole: "REC" };
const baseOptions = {
  userId: target,
  version: "native-v1",
  editContract: "checked-membership-v1",
  roles: [ordinary.role],
  choices: [ordinary, ordinaryChoice],
};
const get = screen.getByTestId;
const find = screen.findByTestId;
const query = screen.queryByTestId;

beforeEach(() => {
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  localStorage.setItem(LOCALE_KEY, "en");
  installViewport(1280);
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllEnvs();
  localStorage.removeItem(LOCALE_KEY);
  sessionStorage.clear();
});

async function openEditor(scenario: "grant" | "withdraw" | "withdraw-with-item-manager" | "unavailable") {
  const writes: unknown[] = [];
  const assigned = scenario === "withdraw" || scenario === "withdraw-with-item-manager";
  const roles = scenario === "withdraw-with-item-manager" ? [ordinary.role, ordinaryChoice.role] : baseOptions.roles;
  const current = [...roles, "System Manager"];
  const afterRoles = {
    grant: [...current, ordinaryChoice.role, role],
    withdraw: current,
    "withdraw-with-item-manager": [ordinaryChoice.role, "System Manager"],
    unavailable: null,
  }[scenario];
  server.use(
    http.get(NATIVE_BOOTSTRAP, () => nativeSession(
      "ADM", { "write.owner.staff": "enabled" }, ["roles"], ["generic"],
    )),
    http.get(`${staffApi}.role_options`, () => HttpResponse.json({ message: {
      ...baseOptions,
      roles,
      systemManager: { assigned: true },
      ...(scenario !== "unavailable" && { clinicalMasterMaintainer: { assigned } }),
    } })),
    http.post(`${staffApi}.update_roles`, async ({ request }) => {
      writes.push(await request.json());
      if (afterRoles === null) return new HttpResponse(null, { status: 422 });
      return HttpResponse.json({ message: {
        userId: target,
        version: "native-v2",
        beforeRoles: assigned ? [...current, role] : current,
        afterRoles,
        beforeUserType: "System User",
        afterUserType: "System User",
        automaticAdded: [],
        automaticRemoved: [],
        clinicalMasterMaintainer: { assigned: !assigned },
      } });
    }),
  );
  renderWithFixtures(<RequireSession><OwnerStaffRoute /></RequireSession>, {
    role: "ADM",
    path: ROUTES.ownerStaff,
  });
  fireEvent.change(await find("owner-staff-exact-account"), { target: { value: target } });
  fireEvent.click(get("owner-staff-generic-roles"));
  await screen.findByRole("checkbox", { name: ordinary.role });
  return writes;
}

function maintainerCheckbox() {
  return within(get("owner-staff-clinical-master-maintainer")).getByRole("checkbox", { name: role });
}

it("explicitly grants maintainer access and adds an ordinary REC role while leaving System Manager omitted", async () => {
  const writes = await openEditor("grant");
  const checkbox = maintainerCheckbox();
  expect(checkbox).toHaveAttribute("name", "clinicalMasterMaintainer");
  expect(checkbox).not.toBeChecked();
  expect(screen.getByRole("checkbox", { name: "System Manager" })).toBeChecked();
  expect(get("owner-staff-generic-review")).toBeDisabled();

  fireEvent.click(checkbox);
  fireEvent.click(screen.getByRole("checkbox", { name: ordinaryChoice.role }));
  expect(checkbox).toBeChecked();
  fireEvent.click(get("owner-staff-generic-review"));
  const delta = get("owner-staff-generic-delta");
  expect(delta).toHaveTextContent("Add Clinic Clinical Master Maintainer");
  expect(delta).toHaveTextContent(ordinaryChoice.role);
  expect(delta).not.toHaveTextContent("Remove System Manager");
  expect(writes).toEqual([]);

  fireEvent.click(get("owner-staff-generic-save"));
  expect(await find("owner-staff-generic-saved")).toBeVisible();
  expect(writes).toEqual([{
    userId: target,
    version: "native-v1",
    expectedRoles: [ordinary.role],
    roles: [ordinary.role, ordinaryChoice.role],
    clinicalMasterMaintainer: { expected: false, desired: true },
  }]);
  const result = get("owner-staff-generic-result");
  expect(result).toHaveTextContent(role);
  expect(result).toHaveTextContent("System Manager");
});

it("explicitly withdraws maintainer access while preserving System Manager", async () => {
  const writes = await openEditor("withdraw");
  const checkbox = maintainerCheckbox();
  expect(checkbox).toBeChecked();
  fireEvent.click(checkbox);
  fireEvent.click(get("owner-staff-generic-review"));
  expect(get("owner-staff-generic-delta")).toHaveTextContent("Remove Clinic Clinical Master Maintainer");
  fireEvent.click(get("owner-staff-generic-save"));
  expect(await find("owner-staff-generic-saved")).toBeVisible();

  expect(writes).toEqual([{
    userId: target,
    version: "native-v1",
    expectedRoles: [ordinary.role],
    roles: [ordinary.role],
    clinicalMasterMaintainer: { expected: true, desired: false },
  }]);
  const result = get("owner-staff-generic-result");
  expect(result).not.toHaveTextContent(role);
  expect(result).toHaveTextContent("System Manager");
});

it("requires explicit maintainer withdrawal before removing Item Manager", async () => {
  const writes = await openEditor("withdraw-with-item-manager");
  const checkbox = maintainerCheckbox();
  const itemManager = screen.getByRole("checkbox", { name: ordinary.role });
  const reception = screen.getByRole("checkbox", { name: ordinaryChoice.role });
  const systemManager = screen.getByRole("checkbox", { name: "System Manager" });
  expect(itemManager).toBeChecked();
  expect(checkbox).toBeChecked();
  expect(reception).toBeChecked();
  expect(systemManager).toBeChecked();

  fireEvent.click(itemManager);
  expect(itemManager).not.toBeChecked();
  expect(checkbox).toBeChecked();
  expect(get("owner-staff-generic-review")).toBeDisabled();
  expect(query("owner-staff-generic-delta")).not.toBeInTheDocument();

  fireEvent.click(checkbox);
  expect(checkbox).not.toBeChecked();
  expect(get("owner-staff-generic-review")).toBeEnabled();
  fireEvent.click(get("owner-staff-generic-review"));
  const delta = get("owner-staff-generic-delta");
  expect(delta).toHaveTextContent("Remove Clinic Clinical Master Maintainer");
  expect(delta).toHaveTextContent(ordinary.role);
  expect(writes).toEqual([]);
  fireEvent.click(get("owner-staff-generic-save"));
  expect(await find("owner-staff-generic-saved")).toBeVisible();

  expect(writes).toEqual([{
    userId: target,
    version: "native-v1",
    expectedRoles: [ordinary.role, ordinaryChoice.role],
    roles: [ordinaryChoice.role],
    clinicalMasterMaintainer: { expected: true, desired: false },
  }]);
  const result = get("owner-staff-generic-result");
  expect(result).not.toHaveTextContent(role);
  expect(result).not.toHaveTextContent(ordinary.role);
  expect(result).toHaveTextContent(ordinaryChoice.role);
  expect(result).toHaveTextContent("System Manager");
});

it("does not offer maintainer access when the server omits it", async () => {
  await openEditor("unavailable");
  expect(query("owner-staff-clinical-master-maintainer")).not.toBeInTheDocument();
  expect(screen.queryByRole("checkbox", { name: role })).not.toBeInTheDocument();
});
