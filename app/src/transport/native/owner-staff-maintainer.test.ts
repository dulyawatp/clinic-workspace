import { afterEach, beforeEach, expect, it, vi } from "vitest";
import {
  CLINICAL_MASTER_MAINTAINER_ROLE,
  loadNativeGenericRoleOptions,
  updateNativeGenericRoles,
} from "./owner-staff";

type Options = Awaited<ReturnType<typeof loadNativeGenericRoleOptions>>;

const session = vi.hoisted(() => ({ token: "maintainer-csrf" as string | null }));
vi.mock("./session", () => ({
  nativeCsrfToken: () => session.token,
  classifyNativeForbidden: async () => ({ code: "FORBIDDEN", retryable: false }),
}));

const rpc = "/api/method/clinic_ui.api.owner_staff.";
const userId = "target@example.test";
const ordinary = { role: "Item Manager", label: "Item Manager", clinicRole: "ADM" } as const;
const ordinaryChoice = {
  role: "Healthcare Administrator", label: "Healthcare Administrator", clinicRole: "REC",
} as const;
const baseOptions: Options = {
  userId,
  version: "native-v1",
  editContract: "checked-membership-v1",
  roles: [ordinary.role],
  choices: [ordinary, ordinaryChoice],
};

function receipt(overrides: Record<string, unknown> = {}) {
  return {
    userId,
    version: "native-v2",
    beforeRoles: [ordinary.role],
    afterRoles: [ordinary.role],
    automaticAdded: [],
    automaticRemoved: [],
    beforeUserType: "System User",
    afterUserType: "System User",
    ...overrides,
  };
}

beforeEach(() => {
  session.token = "maintainer-csrf";
});

afterEach(() => {
  vi.restoreAllMocks();
});

it("loads the offered clinical master maintainer membership from options", async () => {
  const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({
    message: { ...baseOptions, clinicalMasterMaintainer: { assigned: false } },
  }));

  await expect(loadNativeGenericRoleOptions(userId, new AbortController().signal))
    .resolves.toEqual({ ...baseOptions, clinicalMasterMaintainer: { assigned: false } });
  expect(fetch).toHaveBeenCalledTimes(1);
});

it.each([{ assigned: "false" }, { assigned: 0 }, {}])(
  "rejects an invalid clinical master maintainer option shape (%j)",
  async (clinicalMasterMaintainer) => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({
      message: { ...baseOptions, clinicalMasterMaintainer },
    }));
    await expect(loadNativeGenericRoleOptions(userId, new AbortController().signal))
      .rejects.toMatchObject({ code: "UPSTREAM_UNAVAILABLE" });
  },
);

it("rejects maintainer access disguised as an ordinary choice", async () => {
  const role = CLINICAL_MASTER_MAINTAINER_ROLE.toLowerCase();
  vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({
    message: { ...baseOptions, choices: [...baseOptions.choices, { role, label: role }] },
  }));
  await expect(loadNativeGenericRoleOptions(userId, new AbortController().signal))
    .rejects.toMatchObject({ code: "UPSTREAM_UNAVAILABLE" });
});

it("sends an explicit clinical master maintainer grant only when changed", async () => {
  const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({
    message: receipt({
      afterRoles: [ordinary.role, CLINICAL_MASTER_MAINTAINER_ROLE],
      clinicalMasterMaintainer: { assigned: true },
    }),
  }));

  await expect(updateNativeGenericRoles(
    { ...baseOptions, clinicalMasterMaintainer: { assigned: false } },
    [ordinary.role],
    undefined,
    true,
  )).resolves.toBe("saved");

  expect(fetch).toHaveBeenCalledExactlyOnceWith(`${rpc}update_roles`, expect.objectContaining({
    method: "POST",
    headers: expect.objectContaining({ "X-Frappe-CSRF-Token": "maintainer-csrf" }),
    body: JSON.stringify({
      userId,
      version: "native-v1",
      expectedRoles: [ordinary.role],
      roles: [ordinary.role],
      clinicalMasterMaintainer: { expected: false, desired: true },
    }),
  }));
});

it("adds an ordinary REC role alongside an explicit maintainer grant while preserving omitted System Manager", async () => {
  const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({
    message: receipt({
      beforeRoles: [ordinary.role, "System Manager"],
      afterRoles: [ordinary.role, ordinaryChoice.role, "System Manager", CLINICAL_MASTER_MAINTAINER_ROLE],
      clinicalMasterMaintainer: { assigned: true },
    }),
  }));

  await expect(updateNativeGenericRoles(
    {
      ...baseOptions,
      systemManager: { assigned: true },
      clinicalMasterMaintainer: { assigned: false },
    },
    [ordinary.role, ordinaryChoice.role],
    undefined,
    true,
  )).resolves.toBe("saved");

  expect(fetch).toHaveBeenCalledExactlyOnceWith(`${rpc}update_roles`, expect.objectContaining({
    method: "POST",
    body: JSON.stringify({
      userId,
      version: "native-v1",
      expectedRoles: [ordinary.role],
      roles: [ordinary.role, ordinaryChoice.role],
      clinicalMasterMaintainer: { expected: false, desired: true },
    }),
  }));
});

it("withdraws clinical master maintainer with an explicit expected/desired intent", async () => {
  const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({
    message: receipt({
      beforeRoles: [ordinary.role, CLINICAL_MASTER_MAINTAINER_ROLE],
      afterRoles: [ordinary.role],
      clinicalMasterMaintainer: { assigned: false },
    }),
  }));

  await expect(updateNativeGenericRoles(
    { ...baseOptions, clinicalMasterMaintainer: { assigned: true } },
    [ordinary.role],
    undefined,
    false,
  )).resolves.toBe("saved");

  expect(fetch).toHaveBeenCalledExactlyOnceWith(`${rpc}update_roles`, expect.objectContaining({
    method: "POST",
    body: JSON.stringify({
      userId,
      version: "native-v1",
      expectedRoles: [ordinary.role],
      roles: [ordinary.role],
      clinicalMasterMaintainer: { expected: true, desired: false },
    }),
  }));
});

it.each([undefined, false])(
  "omits an unchanged clinical master maintainer intent (%j) when editing ordinary roles",
  async (desiredClinicalMasterMaintainer) => {
    const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({
      message: receipt({
        afterRoles: [ordinary.role, ordinaryChoice.role],
      }),
    }));

    await expect(updateNativeGenericRoles(
      { ...baseOptions, clinicalMasterMaintainer: { assigned: false } },
      [ordinary.role, ordinaryChoice.role],
      undefined,
      desiredClinicalMasterMaintainer,
    )).resolves.toBe("saved");

    expect(fetch).toHaveBeenCalledExactlyOnceWith(`${rpc}update_roles`, expect.objectContaining({
      body: JSON.stringify({
        userId,
        version: "native-v1",
        expectedRoles: [ordinary.role],
        roles: [ordinary.role, ordinaryChoice.role],
      }),
    }));
  },
);

it("rejects a maintainer intent when the server did not offer the option", async () => {
  const fetch = vi.spyOn(globalThis, "fetch");

  await expect(updateNativeGenericRoles(baseOptions, [ordinary.role], undefined, true))
    .resolves.toBe("validation");
  expect(fetch).not.toHaveBeenCalled();
});

it.each([
  { name: "missing receipt", response: { afterRoles: [ordinary.role, CLINICAL_MASTER_MAINTAINER_ROLE] } },
  {
    name: "receipt disagrees with desired",
    response: {
      afterRoles: [ordinary.role, CLINICAL_MASTER_MAINTAINER_ROLE],
      clinicalMasterMaintainer: { assigned: false },
    },
  },
  {
    name: "receipt disagrees with after roles",
    response: {
      afterRoles: [ordinary.role],
      clinicalMasterMaintainer: { assigned: true },
    },
  },
  {
    name: "before roles silently contain the role",
    response: {
      beforeRoles: [ordinary.role, CLINICAL_MASTER_MAINTAINER_ROLE],
      afterRoles: [ordinary.role, CLINICAL_MASTER_MAINTAINER_ROLE],
      clinicalMasterMaintainer: { assigned: true },
    },
  },
])("does not report success for a mismatched maintainer grant receipt: $name", async ({ response }) => {
  vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({
    message: receipt(response),
  }));

  await expect(updateNativeGenericRoles(
    { ...baseOptions, clinicalMasterMaintainer: { assigned: false } },
    [ordinary.role],
    undefined,
    true,
  )).resolves.toBe("uncertain");
});

it.each<{ name: string; beforeRoles: string[]; afterRoles: string[] }>([
  {
    name: "silent grant on an ordinary edit",
    beforeRoles: [ordinary.role],
    afterRoles: [ordinary.role, ordinaryChoice.role, CLINICAL_MASTER_MAINTAINER_ROLE],
  },
  {
    name: "silent drop on an ordinary edit",
    beforeRoles: [ordinary.role, CLINICAL_MASTER_MAINTAINER_ROLE],
    afterRoles: [ordinary.role, ordinaryChoice.role],
  },
])("does not silently accept maintainer membership changes: $name", async ({ beforeRoles, afterRoles }) => {
  vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({
    message: receipt({ beforeRoles, afterRoles }),
  }));

  await expect(updateNativeGenericRoles(
    {
      ...baseOptions,
      clinicalMasterMaintainer: {
        assigned: beforeRoles.includes(CLINICAL_MASTER_MAINTAINER_ROLE),
      },
    },
    [ordinary.role, ordinaryChoice.role],
  )).resolves.toBe("uncertain");
});

it("keeps System Manager and clinical master maintainer intents independent", async () => {
  const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({
    message: receipt({
      beforeRoles: [ordinary.role, CLINICAL_MASTER_MAINTAINER_ROLE],
      afterRoles: [ordinary.role, "System Manager"],
      systemManager: { assigned: true },
      clinicalMasterMaintainer: { assigned: false },
    }),
  }));

  await expect(updateNativeGenericRoles(
    {
      ...baseOptions,
      systemManager: { assigned: false },
      clinicalMasterMaintainer: { assigned: true },
    },
    [ordinary.role],
    true,
    false,
  )).resolves.toBe("saved");

  expect(fetch).toHaveBeenCalledExactlyOnceWith(`${rpc}update_roles`, expect.objectContaining({
    method: "POST",
    body: JSON.stringify({
      userId,
      version: "native-v1",
      expectedRoles: [ordinary.role],
      roles: [ordinary.role],
      systemManager: { expected: false, desired: true },
      clinicalMasterMaintainer: { expected: true, desired: false },
    }),
  }));
});
