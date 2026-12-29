import { waitFor } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import { afterEach, describe, expect, it } from "vitest";
import { server } from "../../test/msw/server";
import {
  clearNativeCsrfToken,
  fetchNativeSession,
  inspectNativeSession,
  nativeCsrfToken,
  nativeLogin,
  nativeLogout,
} from "./session";

const BOOTSTRAP = "/api/method/clinic_ui.api.session.bootstrap";
const LOGIN = "/api/method/login";
const LOGOUT = "/api/method/logout";
const CSRF_HEADER = "X-Frappe-CSRF-Token";

function soleReception(overrides: Record<string, unknown> = {}) {
  return {
    mode: "live",
    sessionEpoch: "epoch-1",
    user: { id: "native|rec", displayName: "Reception", roles: ["REC"] },
    capabilities: {},
    eligibleWorkspaces: ["REC"],
    csrfToken: "implicit-token",
    ...overrides,
  };
}

function liveDoctor(overrides: Record<string, unknown> = {}) {
  return {
    mode: "live",
    sessionEpoch: "epoch-new",
    user: { id: "native|doc", displayName: "Doctor", roles: ["DOC"] },
    capabilities: {},
    csrfToken: "new-token",
    ...overrides,
  };
}

function serveReception(
  explicit: Record<string, unknown> = {},
  implicit: Record<string, unknown> = {},
) {
  const workspaces: Array<string | null> = [];
  server.use(
    http.get(BOOTSTRAP, ({ request }) => {
      const workspace = new URL(request.url).searchParams.get("workspace");
      workspaces.push(workspace);
      return HttpResponse.json({
        message:
          workspace === "REC"
            ? soleReception({
                csrfToken: "explicit-token",
                capabilities: {
                  "write.appointment.reschedule": "enabled",
                  "write.appointment.cancel": "enabled",
                },
                ...explicit,
              })
            : soleReception(implicit),
      });
    }),
  );
  return workspaces;
}

afterEach(() => {
  clearNativeCsrfToken();
});

it.each([
  ["REC", ["REC"], true, "read_only", true],
  ["DOC", ["DOC"], true, "enabled", true],
  ["REC", ["REC"], undefined, "read_only", undefined],
  ["REC", ["REC"], false, "read_only", undefined],
  ["DOC", ["DOC"], "true", "read_only", undefined],
  ["DOC", ["DOC"], true, undefined, undefined],
  ["DOC", ["DOC"], true, "disabled", undefined],
  ["DOC", undefined, true, "read_only", undefined],
  ["CAS", ["CAS"], true, "read_only", undefined],
  [undefined, ["REC", "DOC"], true, undefined, undefined],
] as const)(
  "maps calendar discovery only for enrolled readable REC/DOC (%s, %j, %j, %s)",
  async (role, eligibleWorkspaces, appointmentCalendar, capability, expected) => {
    server.use(
      http.get(BOOTSTRAP, () =>
        HttpResponse.json({
          message: liveDoctor({
            user: {
              id: "native|staff",
              displayName: "Staff",
              roles: role ? [role] : [],
            },
            eligibleWorkspaces,
            appointmentCalendar,
            capabilities: capability ? { "read.appointment": capability } : {},
          }),
        }),
      ),
    );
    const session = await inspectNativeSession();
    expect(session).not.toBeNull();
    if (expected) expect(session).toHaveProperty("appointmentCalendar", true);
    else expect(session).not.toHaveProperty("appointmentCalendar");
    if (capability === "read_only")
      expect(session?.capabilities["read.appointment"]).toBe("read_only");
  },
);

describe("implicit sole Reception bootstrap", () => {
  it("maps selected native company from the explicit bootstrap only", async () => {
    serveReception(
      { defaultCompany: "Selected clinic" },
      { defaultCompany: "Implicit clinic" },
    );
    expect((await fetchNativeSession())?.defaultCompany).toBe(
      "Selected clinic",
    );
  });

  it.each([undefined, "  ", 42, { name: "Not a string" }])(
    "clears prior company when the selected bootstrap returns %j",
    async (defaultCompany) => {
      serveReception({ defaultCompany: "Old clinic" });
      expect((await fetchNativeSession())?.defaultCompany).toBe("Old clinic");
      serveReception({ defaultCompany }, { defaultCompany: "Implicit clinic" });
      expect(await fetchNativeSession()).not.toHaveProperty("defaultCompany");
    },
  );

  it("does not map company on the workspace chooser", async () => {
    server.use(
      http.get(BOOTSTRAP, () =>
        HttpResponse.json({
          message: soleReception({
            user: { id: "native|rec", displayName: "Reception", roles: [] },
            eligibleWorkspaces: ["REC", "CAS"],
            defaultCompany: "Chooser clinic",
          }),
        }),
      ),
    );
    const chooser = await fetchNativeSession();
    expect(chooser?.user.roles).toEqual([]);
    expect(chooser).not.toHaveProperty("defaultCompany");
  });

  it("loads explicit workspace=REC before returning the validated session", async () => {
    const workspaces = serveReception();

    const session = await fetchNativeSession();

    expect(workspaces).toEqual([null, "REC"]);
    expect(session?.capabilities).toEqual({
      "write.appointment.reschedule": "enabled",
      "write.appointment.cancel": "enabled",
    });
    expect(session?.eligibleWorkspaces).toEqual(["REC"]);
    expect(nativeCsrfToken()).toBe("explicit-token");
  });

  it("uses the explicit REC bootstrap during login before committing credentials", async () => {
    const workspaces = serveReception();
    server.use(
      http.post(LOGIN, () => HttpResponse.json({ message: "Logged In" })),
    );

    const session = await nativeLogin("reception@example.test", "secret");

    expect(workspaces).toEqual([null, "REC"]);
    expect(session.capabilities["write.appointment.reschedule"]).toBe(
      "enabled",
    );
    expect(session.capabilities["write.appointment.cancel"]).toBe("enabled");
    expect(nativeCsrfToken()).toBe("explicit-token");
  });

  it.each([
    [
      "changed user",
      { user: { id: "native|other", displayName: "Other", roles: ["REC"] } },
    ],
    [
      "changed display name",
      { user: { id: "native|rec", displayName: "Other", roles: ["REC"] } },
    ],
    ["changed epoch", { sessionEpoch: "epoch-2" }],
    ["changed mode", { mode: "fixture" }],
    [
      "changed role",
      {
        user: { id: "native|rec", displayName: "Reception", roles: ["DOC"] },
        eligibleWorkspaces: ["DOC"],
      },
    ],
    ["broadened eligible workspaces", { eligibleWorkspaces: ["REC", "DOC"] }],
  ])(
    "fails safely when the explicit REC follow-up has %s",
    async (_label, explicit) => {
      const workspaces = serveReception(explicit);

      await expect(fetchNativeSession()).rejects.toMatchObject({
        code: "UPSTREAM_UNAVAILABLE",
      });
      expect(workspaces).toEqual([null, "REC"]);
      expect(nativeCsrfToken()).toBeNull();
    },
  );

  it("drops a previously accepted token when the explicit follow-up changes identity", async () => {
    server.use(
      http.get(BOOTSTRAP, () =>
        HttpResponse.json({
          message: liveDoctor({
            sessionEpoch: "epoch-old",
            csrfToken: "old-token",
          }),
        }),
      ),
    );
    await fetchNativeSession();
    expect(nativeCsrfToken()).toBe("old-token");

    serveReception({ sessionEpoch: "epoch-changed" });

    await expect(fetchNativeSession()).rejects.toMatchObject({
      code: "UPSTREAM_UNAVAILABLE",
    });
    expect(nativeCsrfToken()).toBeNull();
  });

  it.each([
    ["multi-workspace Reception", { roles: ["REC"], eligible: ["REC", "DOC"] }],
    ["sole Doctor", { roles: ["DOC"], eligible: ["DOC"] }],
    [
      "Reception without eligible workspaces",
      { roles: ["REC"], eligible: undefined },
    ],
  ])("does not add an explicit follow-up for %s", async (_label, shape) => {
    const workspaces: Array<string | null> = [];
    server.use(
      http.get(BOOTSTRAP, ({ request }) => {
        workspaces.push(new URL(request.url).searchParams.get("workspace"));
        const { roles, eligible } = shape;
        const message: Record<string, unknown> = {
          ...soleReception(),
          user: { id: "native|user", displayName: "Native User", roles },
          ...(eligible ? { eligibleWorkspaces: [...eligible] } : {}),
        };
        if (eligible === undefined) delete message.eligibleWorkspaces;
        return HttpResponse.json({ message });
      }),
    );

    const session = await fetchNativeSession();

    expect(workspaces).toEqual([null]);
    expect(session?.user.roles).toEqual(shape.roles);
  });

  it("does not repeat explicit workspace bootstrap", async () => {
    const workspaces = serveReception();

    await fetchNativeSession("REC");

    expect(workspaces).toEqual(["REC"]);
  });

  it("keeps inspectNativeSession consistent without committing its token", async () => {
    server.use(
      http.get(BOOTSTRAP, () =>
        HttpResponse.json({
          message: liveDoctor({ csrfToken: "accepted-token" }),
        }),
      ),
    );
    await fetchNativeSession();
    expect(nativeCsrfToken()).toBe("accepted-token");

    const workspaces = serveReception(
      { sessionEpoch: "epoch-new" },
      { sessionEpoch: "epoch-new" },
    );

    const session = await inspectNativeSession();

    expect(workspaces).toEqual([null, "REC"]);
    expect(session?.capabilities["write.appointment.reschedule"]).toBe(
      "enabled",
    );
    expect(nativeCsrfToken()).toBe("accepted-token");
  });

  it("does not let a superseded explicit follow-up overwrite the accepted token", async () => {
    const workspaces: Array<string | null> = [];
    let resolveExplicit!: (response: Response) => void;
    let calls = 0;
    server.use(
      http.get(BOOTSTRAP, ({ request }) => {
        const workspace = new URL(request.url).searchParams.get("workspace");
        workspaces.push(workspace);
        calls += 1;
        if (workspace === "REC" && calls === 2) {
          return new Promise<Response>((resolve) => {
            resolveExplicit = resolve;
          });
        }
        if (workspace === "REC") {
          return HttpResponse.json({
            message: soleReception({
              sessionEpoch: "epoch-old",
              csrfToken: "old-explicit",
            }),
          });
        }
        if (calls === 1) {
          return HttpResponse.json({
            message: soleReception({
              sessionEpoch: "epoch-old",
              csrfToken: "old-implicit",
            }),
          });
        }
        return HttpResponse.json({ message: liveDoctor() });
      }),
    );

    const older = fetchNativeSession();
    await waitFor(() => expect(workspaces).toEqual([null, "REC"]));
    const newer = fetchNativeSession();
    await expect(newer).resolves.toMatchObject({ sessionEpoch: "epoch-new" });
    expect(nativeCsrfToken()).toBe("new-token");

    resolveExplicit(
      HttpResponse.json({
        message: soleReception({
          sessionEpoch: "epoch-old",
          csrfToken: "old-explicit",
        }),
      }),
    );
    await expect(older).resolves.toMatchObject({ sessionEpoch: "epoch-old" });
    expect(nativeCsrfToken()).toBe("new-token");
  });

  it("does not let a superseded explicit identity mismatch clear the accepted token", async () => {
    const workspaces: Array<string | null> = [];
    let resolveExplicit!: (response: Response) => void;
    let calls = 0;
    server.use(
      http.get(BOOTSTRAP, ({ request }) => {
        const workspace = new URL(request.url).searchParams.get("workspace");
        workspaces.push(workspace);
        calls += 1;
        if (workspace === "REC" && calls === 2) {
          return new Promise<Response>((resolve) => {
            resolveExplicit = resolve;
          });
        }
        if (workspace === "REC") {
          return HttpResponse.json({ message: soleReception() });
        }
        if (calls === 1) {
          return HttpResponse.json({
            message: soleReception({
              sessionEpoch: "epoch-old",
              csrfToken: "old-implicit",
            }),
          });
        }
        return HttpResponse.json({ message: liveDoctor() });
      }),
    );

    const older = fetchNativeSession();
    await waitFor(() => expect(workspaces).toEqual([null, "REC"]));
    const newer = fetchNativeSession();
    await expect(newer).resolves.toMatchObject({ sessionEpoch: "epoch-new" });
    expect(nativeCsrfToken()).toBe("new-token");

    resolveExplicit(
      HttpResponse.json({
        message: soleReception({
          sessionEpoch: "epoch-changed",
          csrfToken: "old-explicit",
        }),
      }),
    );
    await expect(older).rejects.toMatchObject({ code: "UPSTREAM_UNAVAILABLE" });
    expect(nativeCsrfToken()).toBe("new-token");
  });
});

describe("sole Reception logout bootstrap", () => {
  it("fresh logout reads the implicit bootstrap once and posts the token", async () => {
    const workspaces: Array<string | null> = [];
    const posted: Array<string | null> = [];
    server.use(
      http.get(BOOTSTRAP, ({ request }) => {
        workspaces.push(new URL(request.url).searchParams.get("workspace"));
        return HttpResponse.json({
          message: soleReception({ csrfToken: "fresh-token" }),
        });
      }),
      http.post(LOGOUT, ({ request }) => {
        posted.push(request.headers.get(CSRF_HEADER));
        return HttpResponse.json({ message: "Logged Out" });
      }),
    );

    await nativeLogout();

    expect(workspaces).toEqual([null]);
    expect(posted).toEqual(["fresh-token"]);
    expect(nativeCsrfToken()).toBeNull();
  });

  it("existing successful logout uses the accepted token without re-reading bootstrap", async () => {
    let bootstrapCalls = 0;
    const posted: Array<string | null> = [];
    server.use(
      http.get(BOOTSTRAP, () => {
        bootstrapCalls += 1;
        return HttpResponse.json({
          message: liveDoctor({ csrfToken: "accepted-token" }),
        });
      }),
      http.post(LOGOUT, ({ request }) => {
        posted.push(request.headers.get(CSRF_HEADER));
        return HttpResponse.json({ message: "Logged Out" });
      }),
    );

    await fetchNativeSession();
    await nativeLogout();

    expect(bootstrapCalls).toBe(1);
    expect(posted).toEqual(["accepted-token"]);
    expect(nativeCsrfToken()).toBeNull();
  });
});
