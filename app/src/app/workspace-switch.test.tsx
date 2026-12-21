import { act, render, screen, waitFor } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { afterEach, expect, it, vi } from "vitest";
import { ROLE_HOME, surfacePath } from "../design/surfaces";
import type { RoleCode } from "../domain/capability";
import { AppProviders } from "./providers";
import { ROUTES } from "./routes";
import { type SessionContextValue, useSession } from "./SessionProvider";
import { server } from "../test/msw/server";

const bootstrap = "/api/method/clinic_ui.api.session.bootstrap";
const PRESCRIPTION = { request: "RX-1", version: "v1" };

type SessionOverrides = {
  epoch?: string;
  userId?: string;
};

function workspaceSession(
  role: RoleCode,
  eligible: RoleCode[],
  overrides: SessionOverrides = {},
) {
  return {
    message: {
      mode: "live",
      sessionEpoch: overrides.epoch ?? "epoch-1",
      user: {
        id: overrides.userId ?? "native|user",
        displayName: "Native User",
        roles: [role],
      },
      capabilities: {},
      eligibleWorkspaces: eligible,
      csrfToken: "native-csrf-token",
    },
  };
}

let api: SessionContextValue | null = null;

function Probe() {
  const value = useSession();
  api = value;
  return (
    <>
      <output data-testid="status">{value.status}</output>
      <output data-testid="role">
        {value.session?.user.roles[0] ?? "none"}
      </output>
      <output data-testid="epoch">
        {value.session?.sessionEpoch ?? "none"}
      </output>
      <output data-testid="generation">{value.authGeneration}</output>
      <output data-testid="target">
        {value.pharmacyTarget
          ? `${value.pharmacyTarget.request}@${value.pharmacyTarget.version}`
          : "none"}
      </output>
      <output data-testid="home">
        {value.workspaceHomePending ?? "none"}
      </output>
      <output data-testid="selection-failed">
        {String(value.workspaceSelectionFailed)}
      </output>
    </>
  );
}

function wrapper({ children }: { children: ReactNode }) {
  return <AppProviders>{children}</AppProviders>;
}

function renderProbe() {
  return render(<Probe />, { wrapper });
}

function storedValues(): string[] {
  const entries = (storage: Storage) =>
    Array.from(
      { length: storage.length },
      (_, index) => `${storage.key(index)}=${storage.getItem(storage.key(index)!)}`,
    );
  return [...entries(sessionStorage), ...entries(localStorage)];
}

async function switchDocToPharmacyWithTarget() {
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  server.use(
    http.get(bootstrap, ({ request }) => {
      const workspace = new URL(request.url).searchParams.get("workspace");
      return HttpResponse.json(
        workspaceSession((workspace ?? "DOC") as RoleCode, ["DOC", "PHA"]),
      );
    }),
  );
  renderProbe();
  await waitFor(() =>
    expect(screen.getByTestId("role")).toHaveTextContent("DOC"),
  );
  await act(async () => {
    await api!.switchWorkspace!("PHA", { request: "RX-5", version: "v2" });
  });
  expect(screen.getByTestId("role")).toHaveTextContent("PHA");
  expect(screen.getByTestId("target")).toHaveTextContent("RX-5@v2");
}

afterEach(() => {
  api = null;
  sessionStorage.clear();
  localStorage.clear();
  vi.restoreAllMocks();
  vi.unstubAllEnvs();
});

it("switches an authenticated live workspace directly through loading with confirmed role, preference and role home", async () => {
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  let release!: () => void;
  const pending = new Promise<void>((resolve) => {
    release = resolve;
  });
  const workspaces: (string | null)[] = [];
  server.use(
    http.get(bootstrap, async ({ request }) => {
      const workspace = new URL(request.url).searchParams.get("workspace");
      workspaces.push(workspace);
      if (workspace === "PHA") {
        await pending;
        return HttpResponse.json(workspaceSession("PHA", ["DOC", "PHA"]));
      }
      return HttpResponse.json(workspaceSession("DOC", ["DOC", "PHA"]));
    }),
  );
  const fetchSpy = vi.spyOn(globalThis, "fetch");
  renderProbe();
  await waitFor(() =>
    expect(screen.getByTestId("status")).toHaveTextContent("authenticated"),
  );
  expect(screen.getByTestId("role")).toHaveTextContent("DOC");
  const generation = Number(screen.getByTestId("generation").textContent);

  let switching!: Promise<void>;
  act(() => {
    switching = api!.switchWorkspace!("PHA");
  });
  expect(screen.getByTestId("status")).toHaveTextContent("loading");
  await waitFor(() => expect(workspaces).toEqual([null, "PHA"]));
  await act(async () => {
    release();
    await switching;
  });
  expect(screen.getByTestId("status")).toHaveTextContent("authenticated");
  expect(screen.getByTestId("role")).toHaveTextContent("PHA");
  expect(screen.getByTestId("epoch")).toHaveTextContent("epoch-1");
  expect(screen.getByTestId("home")).toHaveTextContent(
    surfacePath(ROLE_HOME.PHA),
  );
  expect(Number(screen.getByTestId("generation").textContent)).toBeGreaterThan(
    generation,
  );
  expect(screen.getByTestId("target")).toHaveTextContent("none");
  expect(sessionStorage.getItem("clinic.workspace")).toBe("epoch-1:PHA");
  expect(
    fetchSpy.mock.calls.every(
      ([, init]) => !init?.method || init.method === "GET",
    ),
  ).toBe(true);
});

it.each([
  { label: "same active role", current: "DOC", eligible: ["DOC", "PHA"], requested: "DOC" },
  { label: "unavailable role", current: "DOC", eligible: ["DOC", "PHA"], requested: "REC" },
  { label: "missing choices", current: "DOC", eligible: undefined, requested: "PHA" },
] as const)("is a no-op for $label", async ({ current, eligible, requested }) => {
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  const workspaces: (string | null)[] = [];
  server.use(
    http.get(bootstrap, ({ request }) => {
      const workspace = new URL(request.url).searchParams.get("workspace");
      workspaces.push(workspace);
      const message: Record<string, unknown> = {
        mode: "live",
        sessionEpoch: "epoch-1",
        user: {
          id: "native|user",
          displayName: "Native User",
          roles: [current],
        },
        capabilities: {},
        csrfToken: "native-csrf-token",
      };
      if (eligible) message.eligibleWorkspaces = [...eligible];
      return HttpResponse.json({ message });
    }),
  );
  renderProbe();
  await waitFor(() => expect(screen.getByTestId("role")).toHaveTextContent(current));
  const generation = screen.getByTestId("generation").textContent;
  await act(async () => {
    await api!.switchWorkspace!(requested, PRESCRIPTION);
  });
  expect(workspaces).toEqual([null]);
  expect(screen.getByTestId("status")).toHaveTextContent("authenticated");
  expect(screen.getByTestId("role")).toHaveTextContent(current);
  expect(screen.getByTestId("generation")).toHaveTextContent(generation!);
  expect(screen.getByTestId("target")).toHaveTextContent("none");
});

it("is a no-op while in the workspace chooser state", async () => {
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  const workspaces: (string | null)[] = [];
  server.use(
    http.get(bootstrap, ({ request }) => {
      const workspace = new URL(request.url).searchParams.get("workspace");
      workspaces.push(workspace);
      return HttpResponse.json(workspaceSession("REC", ["REC", "DOC"]));
    }),
  );
  renderProbe();
  await waitFor(() => expect(screen.getByTestId("role")).toHaveTextContent("REC"));
  await act(async () => {
    await api!.openWorkspaceChooser();
  });
  expect(screen.getByTestId("status")).toHaveTextContent("workspace");
  workspaces.length = 0;
  await act(async () => {
    await api!.switchWorkspace!("DOC", PRESCRIPTION);
  });
  expect(workspaces).toEqual([]);
  expect(screen.getByTestId("status")).toHaveTextContent("workspace");
  expect(screen.getByTestId("target")).toHaveTextContent("none");
});

it("is a no-op while anonymous", async () => {
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  let calls = 0;
  server.use(
    http.get(bootstrap, () => {
      calls += 1;
      return new HttpResponse(null, { status: 401 });
    }),
  );
  renderProbe();
  await waitFor(() =>
    expect(screen.getByTestId("status")).toHaveTextContent("anonymous"),
  );
  await act(async () => {
    await api!.switchWorkspace!("PHA", PRESCRIPTION);
  });
  expect(calls).toBe(1);
  expect(screen.getByTestId("status")).toHaveTextContent("anonymous");
  expect(screen.getByTestId("target")).toHaveTextContent("none");
});

it.each([
  {
    label: "wrong confirmed role",
    selected: workspaceSession("REC", ["DOC", "PHA", "REC"]),
    expectedStatus: "workspace",
    expectedFailed: "true",
  },
  {
    label: "changed epoch",
    selected: workspaceSession("PHA", ["DOC", "PHA"], { epoch: "epoch-2" }),
    expectedStatus: "error",
    expectedFailed: "false",
  },
  {
    label: "changed user",
    selected: workspaceSession("PHA", ["DOC", "PHA"], { userId: "native|other" }),
    expectedStatus: "error",
    expectedFailed: "false",
  },
])(
  "rejects $label without confirming or exposing a target",
  async ({ selected, expectedStatus, expectedFailed }) => {
    vi.stubEnv("VITE_CLINIC_NATIVE", "1");
    server.use(
      http.get(bootstrap, ({ request }) => {
        const workspace = new URL(request.url).searchParams.get("workspace");
        return HttpResponse.json(
          workspace === "PHA"
            ? selected
            : workspaceSession("DOC", ["DOC", "PHA"]),
        );
      }),
    );
    renderProbe();
    await waitFor(() =>
      expect(screen.getByTestId("role")).toHaveTextContent("DOC"),
    );
    await act(async () => {
      await api!.switchWorkspace!("PHA", PRESCRIPTION);
    });
    expect(screen.getByTestId("status")).toHaveTextContent(expectedStatus);
    expect(screen.getByTestId("selection-failed")).toHaveTextContent(
      expectedFailed,
    );
    expect(screen.getByTestId("role")).not.toHaveTextContent("PHA");
    expect(screen.getByTestId("target")).toHaveTextContent("none");
    expect(screen.getByTestId("home")).toHaveTextContent("none");
  },
);

it("discards a stale selection superseded by another check and never exposes its target", async () => {
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  let release!: () => void;
  const pending = new Promise<void>((resolve) => {
    release = resolve;
  });
  const workspaces: (string | null)[] = [];
  server.use(
    http.get(bootstrap, async ({ request }) => {
      const workspace = new URL(request.url).searchParams.get("workspace");
      workspaces.push(workspace);
      if (workspace === "PHA") {
        await pending;
        return HttpResponse.json(workspaceSession("PHA", ["DOC", "PHA"]));
      }
      return HttpResponse.json(workspaceSession("DOC", ["DOC", "PHA"]));
    }),
  );
  renderProbe();
  await waitFor(() =>
    expect(screen.getByTestId("role")).toHaveTextContent("DOC"),
  );
  let switching!: Promise<void>;
  act(() => {
    switching = api!.switchWorkspace!("PHA", { request: "RX-2", version: "v9" });
  });
  await waitFor(() => expect(workspaces).toEqual([null, "PHA"]));
  await act(async () => {
    await api!.refresh();
  });
  expect(screen.getByTestId("role")).toHaveTextContent("DOC");
  await act(async () => {
    release();
    await switching;
  });
  expect(screen.getByTestId("status")).toHaveTextContent("authenticated");
  expect(screen.getByTestId("role")).toHaveTextContent("DOC");
  expect(screen.getByTestId("target")).toHaveTextContent("none");
  expect(screen.getByTestId("home")).toHaveTextContent("none");
});

it("returns a denied direct selection to the chooser without a target and keeps the chooser working", async () => {
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  let denied = true;
  server.use(
    http.get(bootstrap, ({ request }) => {
      const workspace = new URL(request.url).searchParams.get("workspace");
      if (workspace === "PHA") {
        return denied
          ? new HttpResponse(null, { status: 403 })
          : HttpResponse.json(workspaceSession("PHA", ["DOC", "PHA"]));
      }
      return HttpResponse.json(workspaceSession("DOC", ["DOC", "PHA"]));
    }),
  );
  renderProbe();
  await waitFor(() =>
    expect(screen.getByTestId("role")).toHaveTextContent("DOC"),
  );
  await act(async () => {
    await api!.switchWorkspace!("PHA", { request: "RX-3", version: "v4" });
  });
  expect(screen.getByTestId("status")).toHaveTextContent("workspace");
  expect(screen.getByTestId("selection-failed")).toHaveTextContent("true");
  expect(screen.getByTestId("role")).toHaveTextContent("none");
  expect(screen.getByTestId("target")).toHaveTextContent("none");
  expect(screen.getByTestId("home")).toHaveTextContent("none");

  denied = false;
  await act(async () => {
    await api!.chooseWorkspace!("PHA");
  });
  expect(screen.getByTestId("status")).toHaveTextContent("authenticated");
  expect(screen.getByTestId("role")).toHaveTextContent("PHA");
  expect(screen.getByTestId("target")).toHaveTextContent("none");
});

it.each([
  { from: "DOC", to: "PHA", expected: "RX-9@v3" },
  { from: "DOC", to: "REC", expected: "none" },
  { from: "REC", to: "PHA", expected: "none" },
  { from: "PHA", to: "DOC", expected: "none" },
] as const)(
  "exposes a pharmacy target only for DOC to PHA ($from to $to)",
  async ({ from, to, expected }) => {
    vi.stubEnv("VITE_CLINIC_NATIVE", "1");
    const eligible: RoleCode[] = ["DOC", "PHA", "REC"];
    server.use(
      http.get(bootstrap, ({ request }) => {
        const workspace = new URL(request.url).searchParams.get("workspace");
        const role = (workspace ?? from) as RoleCode;
        return HttpResponse.json(workspaceSession(role, eligible));
      }),
    );
    renderProbe();
    await waitFor(() =>
      expect(screen.getByTestId("role")).toHaveTextContent(from),
    );
    await act(async () => {
      await api!.switchWorkspace!(to, { request: "RX-9", version: "v3" });
    });
    expect(screen.getByTestId("role")).toHaveTextContent(to);
    expect(screen.getByTestId("target")).toHaveTextContent(expected);
    if (expected === "RX-9@v3") {
      expect(sessionStorage.getItem("clinic.workspace")).toBe("epoch-1:PHA");
      expect(
        storedValues().some(
          (entry) => entry.includes("RX-9") || entry.includes("v3"),
        ),
      ).toBe(false);
    }
  },
);

it("exposes no target for DOC to PHA without a prescription", async () => {
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  server.use(
    http.get(bootstrap, ({ request }) => {
      const workspace = new URL(request.url).searchParams.get("workspace");
      return HttpResponse.json(
        workspaceSession((workspace ?? "DOC") as RoleCode, ["DOC", "PHA"]),
      );
    }),
  );
  renderProbe();
  await waitFor(() =>
    expect(screen.getByTestId("role")).toHaveTextContent("DOC"),
  );
  await act(async () => {
    await api!.switchWorkspace!("PHA");
  });
  expect(screen.getByTestId("role")).toHaveTextContent("PHA");
  expect(screen.getByTestId("target")).toHaveTextContent("none");
});

it("clears the exposed target explicitly without changing workspace", async () => {
  await switchDocToPharmacyWithTarget();
  act(() => {
    api!.clearPharmacyTarget?.();
  });
  expect(screen.getByTestId("target")).toHaveTextContent("none");
  expect(screen.getByTestId("role")).toHaveTextContent("PHA");
  expect(screen.getByTestId("status")).toHaveTextContent("authenticated");
});

it.each(["refresh", "chooser", "switch"] as const)(
  "discards the target on %s context change and never re-exposes it",
  async (change) => {
    await switchDocToPharmacyWithTarget();
    if (change === "refresh") {
      await act(async () => {
        await api!.refresh();
      });
    } else if (change === "chooser") {
      await act(async () => {
        await api!.openWorkspaceChooser();
      });
      expect(screen.getByTestId("status")).toHaveTextContent("workspace");
      await act(async () => {
        await api!.chooseWorkspace!("PHA");
      });
    } else {
      await act(async () => {
        await api!.switchWorkspace!("DOC");
      });
      expect(screen.getByTestId("role")).toHaveTextContent("DOC");
      expect(screen.getByTestId("target")).toHaveTextContent("none");
      await act(async () => {
        await api!.switchWorkspace!("PHA");
      });
    }
    expect(screen.getByTestId("status")).toHaveTextContent("authenticated");
    expect(screen.getByTestId("role")).toHaveTextContent("PHA");
    expect(screen.getByTestId("target")).toHaveTextContent("none");
  },
);

it("discards the target when the confirmed identity changes", async () => {
  await switchDocToPharmacyWithTarget();
  const generation = Number(screen.getByTestId("generation").textContent);
  server.use(
    http.get(bootstrap, () =>
      HttpResponse.json(
        workspaceSession("DOC", ["DOC", "PHA"], { epoch: "epoch-2" }),
      ),
    ),
  );
  await act(async () => {
    await api!.refresh();
  });
  expect(screen.getByTestId("status")).toHaveTextContent("authenticated");
  expect(screen.getByTestId("epoch")).toHaveTextContent("epoch-2");
  expect(
    Number(screen.getByTestId("generation").textContent),
  ).toBeGreaterThan(generation);
  expect(screen.getByTestId("target")).toHaveTextContent("none");
});

it("discards the target on visibility loss and never re-exposes it on return", async () => {
  await switchDocToPharmacyWithTarget();
  const visibility = vi
    .spyOn(document, "visibilityState", "get")
    .mockReturnValue("hidden");
  act(() => {
    document.dispatchEvent(new Event("visibilitychange"));
  });
  expect(screen.getByTestId("target")).toHaveTextContent("none");
  visibility.mockReturnValue("visible");
  act(() => {
    document.dispatchEvent(new Event("visibilitychange"));
  });
  expect(screen.getByTestId("target")).toHaveTextContent("none");
  expect(screen.getByTestId("role")).toHaveTextContent("PHA");
  expect(screen.getByTestId("status")).toHaveTextContent("authenticated");
});

it.each(["before", "during", "during-and-visible-again"] as const)(
  "does not expose a target when visibility is lost %s the switch",
  async (mode) => {
    vi.stubEnv("VITE_CLINIC_NATIVE", "1");
    const visibility = vi
      .spyOn(document, "visibilityState", "get")
      .mockReturnValue("visible");
    let release!: () => void;
    const pending = new Promise<void>((resolve) => {
      release = resolve;
    });
    server.use(
      http.get(bootstrap, async ({ request }) => {
        const workspace = new URL(request.url).searchParams.get("workspace");
        if (workspace === "PHA") {
          await pending;
          return HttpResponse.json(workspaceSession("PHA", ["DOC", "PHA"]));
        }
        return HttpResponse.json(workspaceSession("DOC", ["DOC", "PHA"]));
      }),
    );
    renderProbe();
    await waitFor(() =>
      expect(screen.getByTestId("role")).toHaveTextContent("DOC"),
    );
    const hide = () => {
      visibility.mockReturnValue("hidden");
      act(() => {
        document.dispatchEvent(new Event("visibilitychange"));
      });
    };
    if (mode === "before") hide();
    let switching!: Promise<void>;
    act(() => {
      switching = api!.switchWorkspace!("PHA", {
        request: "RX-7",
        version: "v4",
      });
    });
    if (mode !== "before") hide();
    if (mode === "during-and-visible-again") {
      visibility.mockReturnValue("visible");
      act(() => {
        document.dispatchEvent(new Event("visibilitychange"));
      });
    }
    await act(async () => {
      release();
      await switching;
    });
    expect(screen.getByTestId("status")).toHaveTextContent("authenticated");
    expect(screen.getByTestId("role")).toHaveTextContent("PHA");
    expect(screen.getByTestId("target")).toHaveTextContent("none");
    visibility.mockReturnValue("visible");
    act(() => {
      document.dispatchEvent(new Event("visibilitychange"));
    });
    expect(screen.getByTestId("target")).toHaveTextContent("none");
  },
);
