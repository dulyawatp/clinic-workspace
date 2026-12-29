import {
  act,
  fireEvent,
  render,
  renderHook,
  screen,
  waitFor,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { Route, Routes } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";
import { CalendarPage } from "../features/appointments/CalendarPage";
import { SignInPage } from "../features/auth/SignInPage";
import { AppointmentBooking } from "../features/reception/AppointmentBooking";
import { AppShell } from "../features/shell/AppShell";
import { LanguageToggle } from "../features/shell/LanguageToggle";
import { LOCALE_KEY } from "../i18n/locale-storage";
import { server } from "../test/msw/server";
import { renderWithFixtures } from "../test/render";
import { frappeRequest } from "../transport/native/frappe";
import { App } from "./App";
import { RequireSession } from "./guards";
import { RETURN_TO_KEY, rememberReturnTo } from "./return-to";
import { ROUTES } from "./routes";
import {
  SessionProvider,
  type SessionRefreshResult,
  useSession,
} from "./SessionProvider";

const session = {
  sessionEpoch: "test-session",
  user: { id: "fixture-rec", displayName: "Fixture", roles: ["REC"] },
  capabilities: {},
};

function Probe() {
  const { refresh, status } = useSession();
  return (
    <>
      <output data-testid="session-status">{status}</output>
      <button type="button" onClick={() => void refresh()}>
        Check elsewhere
      </button>
    </>
  );
}
function LoginRoutes() {
  return (
    <>
      <Probe />
      <Routes>
        <Route path={ROUTES.login} element={<SignInPage />} />
        <Route path={ROUTES.profile} element={<p>Returned safely</p>} />
      </Routes>
    </>
  );
}
afterEach(() => {
  sessionStorage.removeItem(RETURN_TO_KEY);
  vi.restoreAllMocks();
});

function NativeCompanyProbe() {
  const {
    status,
    session: current,
    refresh,
    chooseWorkspace,
    switchWorkspace,
  } = useSession();
  return (
    <>
      <output data-testid="native-session">
        {status}:{current?.user.id}:{current?.user.roles[0]}
      </output>
      <output data-testid="native-company">{current?.defaultCompany}</output>
      <button type="button" onClick={() => void refresh()}>
        Refresh native session
      </button>
      <button type="button" onClick={() => void chooseWorkspace("DOC")}>
        Choose Doctor
      </button>
      <button type="button" onClick={() => void switchWorkspace?.("CAS")}>
        Switch to Cashier
      </button>
    </>
  );
}

function serveNativeCompany(
  bootstrap: (workspace: string | null) => Record<string, unknown> | Response,
) {
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  server.use(
    http.get("/api/method/clinic_ui.api.session.bootstrap", ({ request }) => {
      const data = bootstrap(
        new URL(request.url).searchParams.get("workspace"),
      );
      return data instanceof Response
        ? data
        : HttpResponse.json({
            message: {
              ...session,
              mode: "live",
              csrfToken: "test-token",
              ...data,
            },
          });
    }),
  );
}

function BookingSurfaces({
  observe,
}: {
  observe: (value: ReturnType<typeof useSession>) => void;
}) {
  observe(useSession());
  return (
    <>
      <CalendarPage />
      <AppointmentBooking />
    </>
  );
}

it.each(["focus", "403"] as const)(
  "rechecks REC booking on %s and removes the real calendar link and open form",
  async (trigger) => {
    let booking = "enabled";
    const bootstrap = vi.fn((workspace: string | null) => ({
      user: { ...session.user, roles: workspace ? ["REC"] : [] },
      eligibleWorkspaces: ["REC", "DOC"],
      ...(workspace && {
        appointmentCalendar: true,
        capabilities: {
          "read.appointment": "read_only",
          "write.appointment.book": booking,
          "write.patient.register": booking,
        },
      }),
    }));
    serveNativeCompany(bootstrap);
    const calendarMethod = "clinic_ui.api.appointments.calendar";
    const deniedMethod = "clinic_ui.api.test.booking_recheck";
    server.use(
      http.get(`/api/method/${calendarMethod}`, () =>
        HttpResponse.json({
          message: {
            view: "day",
            site_today: "2026-12-29",
            start_date: "2026-12-29",
            end_date: "2026-12-29",
            items: [],
          },
        }),
      ),
      http.get(
        `/api/method/${deniedMethod}`,
        () => new HttpResponse(null, { status: 403 }),
      ),
    );
    const observe = vi.fn<(value: ReturnType<typeof useSession>) => void>();
    const priorLocale = localStorage.getItem(LOCALE_KEY);
    localStorage.setItem(LOCALE_KEY, "en");
    sessionStorage.setItem("clinic.workspace", `${session.sessionEpoch}:REC`);
    try {
      renderWithFixtures(<BookingSurfaces observe={observe} />, {
        path: `${ROUTES.reception}?book=1&view=day`,
      });
      expect(
        await screen.findByRole("link", { name: "Book appointment" }),
      ).toBeVisible();
      expect(
        screen.getByRole("button", { name: "Confirm booking" }),
      ).toBeVisible();
      const before = observe.mock.lastCall?.[0];
      booking = "denied";
      bootstrap.mockClear();
      if (trigger === "focus") fireEvent.focus(window);
      else {
        await act(async () => {
          expect((await frappeRequest(deniedMethod)).status).toBe(403);
        });
      }
      await waitFor(() => {
        expect(
          screen.queryByRole("link", { name: "Book appointment" }),
        ).not.toBeInTheDocument();
        expect(
          screen.queryByRole("button", { name: "Confirm booking" }),
        ).not.toBeInTheDocument();
      });
      expect(bootstrap.mock.calls).toEqual([[null], ["REC"]]);
      expect(
        screen.getByRole("region", { name: "Appointment calendar" }),
      ).toBeVisible();
      const after = observe.mock.lastCall?.[0];
      expect(after?.session?.capabilities).toEqual({
        "read.appointment": "read_only",
        "write.appointment.book": "read_only",
        "write.patient.register": "enabled",
      });
      expect(after?.session?.appointmentCalendar).toBe(true);
      expect(after?.authGeneration).toBe(before?.authGeneration);
      expect(after?.patientRegistration).not.toBeNull();
      expect(after?.patientRegistration).toBe(before?.patientRegistration);
    } finally {
      vi.unstubAllEnvs();
      sessionStorage.removeItem("clinic.workspace");
      if (priorLocale === null) localStorage.removeItem(LOCALE_KEY);
      else localStorage.setItem(LOCALE_KEY, priorLocale);
    }
  },
);

it("refreshes calendar discovery without replacing the session and clears it on denial", async () => {
  let advertised = false;
  serveNativeCompany(() => ({
    eligibleWorkspaces: ["REC"],
    capabilities: { "read.appointment": "read_only" },
    appointmentCalendar: advertised ? true : undefined,
  }));
  const method = "clinic_ui.api.appointments.calendar";
  server.use(
    http.get(
      `/api/method/${method}`,
      () => new HttpResponse(null, { status: 403 }),
    ),
  );
  try {
    const { result } = renderHook(useSession, { wrapper: SessionProvider });
    await waitFor(() => expect(result.current.status).toBe("authenticated"));
    const generation = result.current.authGeneration;
    expect(result.current.session?.appointmentCalendar).toBeUndefined();
    expect(result.current.appointmentCalendarRevoked).toBe(false);

    advertised = true;
    fireEvent.focus(window);
    await waitFor(() =>
      expect(result.current.session?.appointmentCalendar).toBe(true),
    );
    expect(result.current.authGeneration).toBe(generation);
    expect(result.current.appointmentCalendarRevoked).toBe(false);

    advertised = false;
    await act(async () => {
      expect((await frappeRequest(method)).status).toBe(403);
    });
    await waitFor(() =>
      expect(result.current.session?.appointmentCalendar).toBeUndefined(),
    );
    expect(result.current.appointmentCalendarRevoked).toBe(true);
    expect(result.current.status).toBe("authenticated");
    expect(result.current.authGeneration).toBe(generation);

    await act(async () => {
      expect((await result.current.refresh()).status).toBe("authenticated");
    });
    expect(result.current.session?.appointmentCalendar).toBeUndefined();
    expect(result.current.appointmentCalendarRevoked).toBe(true);
    expect(result.current.authGeneration).toBeGreaterThan(generation);

    advertised = true;
    fireEvent.focus(window);
    await waitFor(() =>
      expect(result.current.appointmentCalendarRevoked).toBe(false),
    );
    expect(result.current.session?.appointmentCalendar).toBe(true);
  } finally {
    vi.unstubAllEnvs();
    sessionStorage.removeItem("clinic.workspace");
  }
});

it("records direct refresh loss and clears withdrawal for a replacement identity", async () => {
  let advertised = true;
  let epoch = session.sessionEpoch;
  serveNativeCompany(() => ({
    sessionEpoch: epoch,
    eligibleWorkspaces: ["REC"],
    capabilities: { "read.appointment": "read_only" },
    appointmentCalendar: advertised ? true : undefined,
  }));
  try {
    const { result } = renderHook(useSession, { wrapper: SessionProvider });
    await waitFor(() =>
      expect(result.current.session?.appointmentCalendar).toBe(true),
    );

    advertised = false;
    await act(async () => {
      expect((await result.current.refresh()).status).toBe("authenticated");
    });
    expect(result.current.session?.appointmentCalendar).toBeUndefined();
    expect(result.current.appointmentCalendarRevoked).toBe(true);

    epoch = "replacement-epoch";
    await act(async () => {
      expect((await result.current.refresh()).status).toBe("authenticated");
    });
    expect(result.current.session?.sessionEpoch).toBe(epoch);
    expect(result.current.appointmentCalendarRevoked).toBe(false);
  } finally {
    vi.unstubAllEnvs();
    sessionStorage.removeItem("clinic.workspace");
  }
});

it.each(["missing", "malformed", "failed"])(
  "clears prior company after a %s discovery refresh result",
  async (result) => {
    let refreshed = false;
    const doctor = { id: "native-doc", displayName: "Doctor", roles: ["DOC"] };
    serveNativeCompany((workspace) => {
      if (!workspace)
        return {
          user: { ...doctor, roles: [] },
          eligibleWorkspaces: ["DOC", "CAS"],
        };
      if (refreshed && result === "failed")
        return new HttpResponse(null, { status: 503 });
      return {
        user: doctor,
        eligibleWorkspaces: ["DOC", "CAS"],
        ...(!refreshed
          ? { defaultCompany: "Old clinic" }
          : result === "malformed"
            ? { defaultCompany: 42 }
            : {}),
      };
    });
    try {
      renderWithFixtures(<NativeCompanyProbe />);
      await waitFor(() =>
        expect(screen.getByTestId("native-session")).toHaveTextContent(
          "workspace:",
        ),
      );
      fireEvent.click(screen.getByRole("button", { name: "Choose Doctor" }));
      await waitFor(() =>
        expect(screen.getByTestId("native-company")).toHaveTextContent(
          "Old clinic",
        ),
      );
      refreshed = true;
      fireEvent.focus(window);
      await waitFor(() =>
        expect(screen.getByTestId("native-company")).toBeEmptyDOMElement(),
      );
      expect(screen.getByTestId("native-session")).toHaveTextContent(
        "authenticated:native-doc:DOC",
      );
    } finally {
      vi.unstubAllEnvs();
      sessionStorage.removeItem("clinic.workspace");
    }
  },
);

it("clears prior company during and after a refresh to another account", async () => {
  let accountChanged = false;
  serveNativeCompany(() =>
    accountChanged
      ? {
          sessionEpoch: "new-account",
          user: { id: "second", displayName: "Second", roles: ["DOC"] },
        }
      : {
          user: { id: "first", displayName: "First", roles: ["DOC"] },
          defaultCompany: "First clinic",
        },
  );
  try {
    renderWithFixtures(<NativeCompanyProbe />);
    await waitFor(() =>
      expect(screen.getByTestId("native-company")).toHaveTextContent(
        "First clinic",
      ),
    );
    accountChanged = true;
    fireEvent.click(
      screen.getByRole("button", { name: "Refresh native session" }),
    );
    expect(screen.getByTestId("native-company")).toBeEmptyDOMElement();
    await waitFor(() =>
      expect(screen.getByTestId("native-session")).toHaveTextContent(
        "authenticated:second:DOC",
      ),
    );
    expect(screen.getByTestId("native-company")).toBeEmptyDOMElement();
  } finally {
    vi.unstubAllEnvs();
  }
});

it("clears prior company on a workspace switch with no company in the new workspace", async () => {
  serveNativeCompany((workspace) => ({
    user: {
      id: "multi-role",
      displayName: "Multi Role",
      roles: workspace ? [workspace] : [],
    },
    eligibleWorkspaces: ["DOC", "CAS"],
    ...(workspace === "CAS"
      ? {}
      : { defaultCompany: workspace ? "Doctor clinic" : "Chooser clinic" }),
  }));
  try {
    renderWithFixtures(<NativeCompanyProbe />);
    await waitFor(() =>
      expect(screen.getByTestId("native-session")).toHaveTextContent(
        "workspace:",
      ),
    );
    expect(screen.getByTestId("native-company")).toBeEmptyDOMElement();
    fireEvent.click(screen.getByRole("button", { name: "Choose Doctor" }));
    await waitFor(() =>
      expect(screen.getByTestId("native-company")).toHaveTextContent(
        "Doctor clinic",
      ),
    );
    fireEvent.click(screen.getByRole("button", { name: "Switch to Cashier" }));
    expect(screen.getByTestId("native-company")).toBeEmptyDOMElement();
    await waitFor(() =>
      expect(screen.getByTestId("native-session")).toHaveTextContent(
        "authenticated:multi-role:CAS",
      ),
    );
    expect(screen.getByTestId("native-company")).toBeEmptyDOMElement();
  } finally {
    vi.unstubAllEnvs();
    sessionStorage.removeItem("clinic.workspace");
  }
});

it("authenticated login route offers localized keyboard continuation and consumes safe target only after fresh confirmation", async () => {
  rememberReturnTo(`${ROUTES.profile}?view=day&name=Private`);
  const requests = vi.spyOn(globalThis, "fetch");
  renderWithFixtures(<LoginRoutes />, {
    role: "REC",
    path: `${ROUTES.login}?reason=expired`,
  });
  const proceed = await screen.findByRole("button", { name: "ไปยังพื้นที่ทำงาน" });
  expect(proceed).toHaveAccessibleDescription(
    "คุณเข้าสู่ระบบอยู่แล้ว ไปยังพื้นที่ทำงานได้โดยไม่ต้องเข้าสู่ระบบซ้ำ",
  );
  expect(screen.queryByRole("form")).toBeNull();
  expect(screen.queryByLabelText("รหัสผ่าน")).toBeNull();
  expect(screen.queryByText("เซสชันหมดอายุ กรุณาเข้าสู่ระบบอีกครั้ง")).toBeNull();
  expect(screen.queryByText("Returned safely")).toBeNull();
  expect(sessionStorage.getItem(RETURN_TO_KEY)).toBe(
    `${ROUTES.profile}?view=day`,
  );
  expect(requests.mock.calls.map(([url]) => url)).toEqual(["/api/session"]);

  let release!: () => void;
  const pending = new Promise<void>((resolve) => {
    release = resolve;
  });
  const confirmation = vi.fn();
  server.use(
    http.get("/api/session", async () => {
      confirmation();
      await pending;
      return HttpResponse.json(session);
    }),
  );
  const user = userEvent.setup();
  await user.click(screen.getByRole("button", { name: "EN" }));
  const englishProceed = screen.getByRole("button", {
    name: "Continue to workspace",
  });
  expect(englishProceed).toHaveAccessibleDescription(
    "You are already signed in. Continue to your workspace without signing in again.",
  );
  await user.tab();
  expect(englishProceed).toHaveFocus();
  await user.keyboard("{Enter}");
  await waitFor(() => expect(confirmation).toHaveBeenCalledOnce());
  expect(screen.getByTestId("session-status")).toHaveTextContent("loading");
  expect(sessionStorage.getItem(RETURN_TO_KEY)).toBe(
    `${ROUTES.profile}?view=day`,
  );
  expect(screen.queryByText("Returned safely")).toBeNull();
  await act(async () => {
    release();
  });
  expect(await screen.findByText("Returned safely")).toBeVisible();
  expect(sessionStorage.getItem(RETURN_TO_KEY)).toBeNull();
  expect(requests.mock.calls.map(([url]) => url)).toEqual([
    "/api/session",
    "/api/session",
  ]);
  expect(
    requests.mock.calls.every(
      ([, init]) => !init?.method || init.method === "GET",
    ),
  ).toBe(true);
});

it.each(["error", "superseded success", "superseded failure"])(
  "authenticated continuation retains target on %s without writes",
  async (outcome) => {
    rememberReturnTo(ROUTES.profile);
    const requests = vi.spyOn(globalThis, "fetch");
    renderWithFixtures(<LoginRoutes />, { role: "REC", path: ROUTES.login });
    const proceed = await screen.findByRole("button", { name: "ไปยังพื้นที่ทำงาน" });
    let release!: () => void;
    const pending = new Promise<void>((resolve) => {
      release = resolve;
    });
    let checks = 0;
    server.use(
      http.get("/api/session", async () => {
        if (++checks === 1) {
          await pending;
          return outcome === "superseded success"
            ? HttpResponse.json(session)
            : new HttpResponse(null, { status: 503 });
        }
        return HttpResponse.json(session);
      }),
    );
    fireEvent.click(proceed);
    await waitFor(() => expect(checks).toBe(1));
    if (outcome !== "error") {
      fireEvent.click(screen.getByRole("button", { name: "Check elsewhere" }));
      await screen.findByRole("button", { name: "ไปยังพื้นที่ทำงาน" });
    }
    await act(async () => {
      release();
    });
    if (outcome === "error") {
      await screen.findByRole("alert");
      expect(
        screen.getByRole("button", { name: "ตรวจสอบเซสชันอีกครั้ง" }),
      ).toBeVisible();
    } else {
      expect(
        screen.getByRole("button", { name: "ไปยังพื้นที่ทำงาน" }),
      ).toBeVisible();
      expect(screen.queryByRole("alert")).toBeNull();
    }
    expect(screen.queryByRole("form")).toBeNull();
    expect(screen.queryByText("Returned safely")).toBeNull();
    expect(sessionStorage.getItem(RETURN_TO_KEY)).toBe(ROUTES.profile);
    expect(
      requests.mock.calls.every(
        ([url, init]) =>
          url === "/api/session" && (!init?.method || init.method === "GET"),
      ),
    ).toBe(true);
  },
);

it("resolved authenticated results lose freshness as soon as another check starts", async () => {
  const { result, unmount } = renderHook(() => useSession(), {
    wrapper: SessionProvider,
  });
  await waitFor(() => expect(result.current.status).toBe("anonymous"));
  server.use(http.get("/api/session", () => HttpResponse.json(session)));
  let previous!: SessionRefreshResult;
  await act(async () => {
    previous = await result.current.refresh();
  });
  expect(previous.status).toBe("authenticated");
  expect(previous.isCurrent()).toBe(true);
  await act(async () => {
    const next = result.current.refresh();
    expect(previous.isCurrent()).toBe(false);
    await next;
  });
  unmount();
  expect(previous.isCurrent()).toBe(false);
});

it("initial cookie check failure stays protected and recovers without login", async () => {
  window.history.pushState({}, "", ROUTES.home);
  let checks = 0;
  server.use(
    http.get("/api/session", () =>
      ++checks === 1 ? HttpResponse.error() : HttpResponse.json(session),
    ),
  );
  const requests = vi.spyOn(globalThis, "fetch");
  render(<App />);
  await screen.findByRole("alert");
  expect(window.location.pathname).toBe(ROUTES.home);
  expect(screen.queryByTestId("role-home")).toBeNull();
  expect(screen.queryByLabelText("รหัสผ่าน")).toBeNull();
  expect(sessionStorage.getItem(RETURN_TO_KEY)).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "ตรวจสอบเซสชันอีกครั้ง" }));
  expect(await screen.findByTestId("role-home")).toBeVisible();
  expect(
    requests.mock.calls
      .filter(([url]) => url === "/api/session")
      .map(([url]) => url),
  ).toEqual(["/api/session", "/api/session"]);
  expect(
    requests.mock.calls.every(
      ([, init]) => !init?.method || init.method === "GET",
    ),
  ).toBe(true);
});

it.each(["network", "503"])(
  "recovers successful login after %s session failure with GET only",
  async (failure) => {
    renderWithFixtures(<LoginRoutes />, { authed: false, path: ROUTES.login });
    await waitFor(() =>
      expect(screen.getByTestId("session-status")).toHaveTextContent(
        "anonymous",
      ),
    );
    rememberReturnTo(ROUTES.profile);
    const requests = vi.spyOn(globalThis, "fetch");
    let checks = 0;
    server.use(
      http.get("/api/session", () =>
        ++checks === 1
          ? failure === "network"
            ? HttpResponse.error()
            : new HttpResponse(null, { status: 503 })
          : HttpResponse.json(session),
      ),
    );
    const user = userEvent.setup();
    await user.type(screen.getByLabelText("ชื่อผู้ใช้"), "rec");
    await user.type(screen.getByLabelText("รหัสผ่าน"), "fixture");
    await user.click(screen.getByRole("button", { name: "ดำเนินการต่อ" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "ไม่สามารถตรวจสอบเซสชันได้",
    );
    expect(sessionStorage.getItem(RETURN_TO_KEY)).toBe(ROUTES.profile);
    expect(screen.queryByLabelText("รหัสผ่าน")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "EN" }));
    expect(screen.getByRole("alert")).toHaveTextContent(
      "Unable to check your session",
    );
    const beforeRetry = requests.mock.calls.length;
    await user.click(
      screen.getByRole("button", { name: "Retry session check" }),
    );
    expect(await screen.findByText("Returned safely")).toBeVisible();
    expect(requests.mock.calls.slice(beforeRetry).map(([url]) => url)).toEqual([
      "/api/session",
    ]);
    expect(
      requests.mock.calls.filter(([url]) => url === "/api/auth/login"),
    ).toHaveLength(1);
    expect(
      requests.mock.calls.filter(([url]) => url === "/api/auth/csrf"),
    ).toHaveLength(1);
    expect(sessionStorage.getItem(RETURN_TO_KEY)).toBeNull();
  },
);

it.each(["guard", "shell"])(
  "existing cookie survives transient error in %s without guest redirect",
  async (surface) => {
    renderWithFixtures(
      <>
        <Probe />
        <LanguageToggle />
        {surface === "guard" ? (
          <RequireSession>
            <p>Protected rows</p>
          </RequireSession>
        ) : (
          <AppShell>
            <p>Protected rows</p>
          </AppShell>
        )}
      </>,
      { role: "REC", path: ROUTES.home },
    );
    await screen.findByText("Protected rows");
    let release!: () => void;
    const pending = new Promise<void>((resolve) => {
      release = resolve;
    });
    server.use(
      http.get("/api/session", async () => {
        await pending;
        return new HttpResponse(null, { status: 503 });
      }),
    );
    fireEvent.click(screen.getByRole("button", { name: "Check elsewhere" }));
    expect(screen.queryByText("Protected rows")).toBeNull();
    await act(async () => {
      release();
    });
    await screen.findByRole("alert");
    expect(screen.queryByText("Protected rows")).toBeNull();
    expect(screen.queryByRole("link", { name: "เข้าสู่ระบบ" })).toBeNull();
    expect(sessionStorage.getItem(RETURN_TO_KEY)).toBeNull();
    server.use(http.get("/api/session", () => HttpResponse.json(session)));
    fireEvent.click(screen.getByRole("button", { name: "ตรวจสอบเซสชันอีกครั้ง" }));
    expect(await screen.findByText("Protected rows")).toBeVisible();
  },
);

it("superseded successful refresh cannot navigate or consume target", async () => {
  renderWithFixtures(<LoginRoutes />, { authed: false, path: ROUTES.login });
  await waitFor(() =>
    expect(screen.getByTestId("session-status")).toHaveTextContent("anonymous"),
  );
  rememberReturnTo(ROUTES.profile);
  let release!: () => void;
  const pending = new Promise<void>((resolve) => {
    release = resolve;
  });
  let checks = 0;
  server.use(
    http.get("/api/session", async () => {
      if (++checks === 1) await pending;
      return HttpResponse.json(session);
    }),
  );
  const user = userEvent.setup();
  await user.type(screen.getByLabelText("ชื่อผู้ใช้"), "rec");
  await user.type(screen.getByLabelText("รหัสผ่าน"), "fixture");
  await user.click(screen.getByRole("button", { name: "ดำเนินการต่อ" }));
  await waitFor(() => expect(checks).toBe(1));
  fireEvent.click(screen.getByRole("button", { name: "Check elsewhere" }));
  await waitFor(() =>
    expect(screen.getByTestId("session-status")).toHaveTextContent(
      "authenticated",
    ),
  );
  await act(async () => {
    release();
  });
  expect(screen.queryByText("Returned safely")).toBeNull();
  expect(sessionStorage.getItem(RETURN_TO_KEY)).toBe(ROUTES.profile);
});

it.each([403, 500, 200])(
  "session response %s is error unless confirmed 401 or valid DTO",
  async (status) => {
    renderWithFixtures(<Probe />, { authed: false });
    await waitFor(() =>
      expect(screen.getByTestId("session-status")).toHaveTextContent(
        "anonymous",
      ),
    );
    server.use(
      http.get("/api/session", () =>
        HttpResponse.json({ malformed: true }, { status }),
      ),
    );
    fireEvent.click(screen.getByRole("button", { name: "Check elsewhere" }));
    await waitFor(() =>
      expect(screen.getByTestId("session-status")).toHaveTextContent("error"),
    );
  },
);
