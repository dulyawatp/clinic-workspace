import { afterEach, expect, it, vi } from "vitest";
import { loadNativeGenericRoleOptions, updateNativeGenericRoles } from "./owner-staff";

vi.mock("./session", () => ({
  nativeCsrfToken: () => "staff-csrf",
}));

const role = "Clinic Accounting Setup";
const admin = { role: "Item Manager", label: "Item Manager", clinicRole: "ADM" } as const;
const reception = { role: "Healthcare Administrator", label: "Healthcare Administrator", clinicRole: "REC" } as const;
const options = {
  userId: "target@example.test",
  version: "native-v1",
  editContract: "checked-membership-v1",
  choices: [reception, admin],
  roles: [admin.role, reception.role],
  accountingSetup: { assigned: false },
};

function respond(afterRoles: string[], acknowledgment?: unknown) {
  return vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message: {
    userId: options.userId,
    version: "native-v2",
    beforeRoles: options.roles,
    afterRoles,
    beforeUserType: "System User",
    afterUserType: "System User",
    automaticAdded: [],
    automaticRemoved: [],
    ...(acknowledgment !== undefined && { accountingSetup: acknowledgment }),
  } }));
}

afterEach(() => { vi.restoreAllMocks(); });

it("sends identical role lists for accounting-only saves even when the editor reorders selections", async () => {
  const fetch = respond([...options.roles, role], { assigned: true });

  await expect(updateNativeGenericRoles(options, [reception.role, admin.role], undefined, undefined, true))
    .resolves.toBe("saved");
  expect(fetch).toHaveBeenCalledExactlyOnceWith("/api/method/clinic_ui.api.owner_staff.update_roles",
    expect.objectContaining({ body: JSON.stringify({
      userId: options.userId,
      version: options.version,
      expectedRoles: ["Item Manager", "Healthcare Administrator"],
      roles: ["Item Manager", "Healthcare Administrator"],
      accountingSetup: { expected: false, desired: true },
    }) }));
});

it("omits accounting intent when an ordinary edit leaves accounting unchanged", async () => {
  const fetch = respond([admin.role]);

  await expect(updateNativeGenericRoles(options, [admin.role], undefined, undefined, false))
    .resolves.toBe("saved");
  expect(fetch).toHaveBeenCalledExactlyOnceWith("/api/method/clinic_ui.api.owner_staff.update_roles",
    expect.objectContaining({ body: JSON.stringify({
      userId: options.userId,
      version: options.version,
      expectedRoles: ["Item Manager", "Healthcare Administrator"],
      roles: ["Item Manager"],
    }) }));
});

it.each([
  { name: "ordinary roles", desired: [admin.role] },
  { name: "System Manager", desired: options.roles, system: true },
  { name: "clinical setup", desired: options.roles, clinical: true },
])("does not send accounting setup bundled with $name", async ({ desired, system, clinical }) => {
  const fetch = vi.spyOn(globalThis, "fetch");

  await expect(updateNativeGenericRoles({
    ...options,
    systemManager: { assigned: false },
    clinicalMasterMaintainer: { assigned: false },
  }, desired, system, clinical, true)).resolves.toBe("validation");
  expect(fetch).not.toHaveBeenCalled();
});

it("rejects an unsolicited accounting acknowledgment on an ordinary edit", async () => {
  respond([admin.role], { assigned: false });

  await expect(updateNativeGenericRoles(options, [admin.role])).resolves.toBe("uncertain");
});

it("rejects a silent accounting role grant on an ordinary edit", async () => {
  respond([admin.role, role]);

  await expect(updateNativeGenericRoles(options, [admin.role])).resolves.toBe("uncertain");
});

it("rejects accounting setup disguised as an ordinary choice", async () => {
  const alias = "clinic accounting setup";
  vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message: {
    ...options,
    choices: [...options.choices, { role: alias, label: alias }],
  } }));

  await expect(loadNativeGenericRoleOptions(options.userId, new AbortController().signal))
    .rejects.toMatchObject({ code: "UPSTREAM_UNAVAILABLE" });
});
