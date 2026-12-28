import { useQueryClient } from "@tanstack/react-query";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { afterEach, expect, it, vi } from "vitest";
import { appRoutes } from "../../app/router";
import { useSession } from "../../app/SessionProvider";
import { ROUTES } from "../../app/routes";
import { useLocale } from "../../i18n/LocaleProvider";
import { createHandlers } from "../../test/msw/handlers";
import { server } from "../../test/msw/server";
import { renderWithDataRouter, renderWithFixtures } from "../../test/render";
import { clearNativeCsrfToken } from "../../transport/native/session";
import { PatientDirectoryPage } from "./PatientDirectoryPage";

function Language() {
  const { setLocale } = useLocale();
  return (
    <button type="button" onClick={() => setLocale("en")}>
      English
    </button>
  );
}
function Refresh() {
  const { refresh } = useSession();
  return (
    <button type="button" onClick={() => void refresh()}>
      Refresh session
    </button>
  );
}
function Refetch() {
  const client = useQueryClient();
  return (
    <button
      type="button"
      onClick={() =>
        void client.invalidateQueries({ queryKey: ["live-directory"] })
      }
    >
      Refetch
    </button>
  );
}

function setup(
  body: Record<string, unknown>,
  status = 200,
  role: "DOC" | "REC" | "NUR" = "DOC",
) {
  renderWithFixtures(<PatientDirectoryPage />, {
    role,
    sessionMode: "live",
  });
  server.use(
    http.get("*/api/live/synthetic-patients", () =>
      HttpResponse.json(body, { status }),
    ),
  );
}

it.each(["DOC", "REC", "NUR"] as const)(
  "shows only live names and workspace references in an accessible table for %s",
  async (role) => {
    setup(
      {
        items: [
          {
            workspace_patient_id: "workspace-1",
            native_patient_id: "native-1",
            display_name: "Live Example",
          },
        ],
      },
      200,
      role,
    );
    const table = await screen.findByRole("table");
    expect(within(table).getByText("Live Example")).toBeVisible();
    expect(within(table).getByText("workspace-1")).toBeVisible();
    expect(
      within(table).getByText("Live Example").closest("td"),
    ).toHaveAttribute("data-label", "ผู้ป่วย");
    expect(within(table).getByText("workspace-1")).toHaveAttribute(
      "data-label",
      "รหัสอ้างอิงพื้นที่ทำงาน",
    );
    expect(screen.queryByText("native-1")).toBeNull();
    expect(screen.queryByText("สมชาย ใจดี")).toBeNull();
    const open = within(table).getByRole("link", {
      name: /เปิดระเบียน|open record/i,
    });
    expect(open).toHaveAttribute("href", ROUTES.patient("workspace-1"));
    expect(
      screen.queryByRole("button", { name: /ลงทะเบียน|register/i }),
    ).toBeNull();
  },
);

it("shows an empty state without fixture rows", async () => {
  setup({ items: [] });
  expect(await screen.findByText("ไม่มีผู้ป่วยที่ได้รับอนุญาตให้แสดง")).toBeVisible();
  expect(screen.queryByText("สมชาย ใจดี")).toBeNull();
});

it.each([
  [{ items: [{ display_name: "Leaked" }] }, 200],
  [{}, 403],
])("fails closed for invalid or denied response", async (body, status) => {
  setup(body, status);
  expect(await screen.findByRole("alert")).toBeVisible();
  expect(screen.queryByText("Leaked")).toBeNull();
  expect(screen.queryByText("สมชาย ใจดี")).toBeNull();
});

it.each(["DOC", "REC", "NUR"] as const)(
  "translates live directory labels to English for %s",
  async (role) => {
    renderWithFixtures(
      <>
        <Language />
        <PatientDirectoryPage />
      </>,
      { role, sessionMode: "live" },
    );
    server.use(
      http.get("*/api/live/synthetic-patients", () =>
        HttpResponse.json({
          items: [
            {
              workspace_patient_id: "ref",
              native_patient_id: "native",
              display_name: "Live Example",
            },
          ],
        }),
      ),
    );
    expect(
      await screen.findByRole("columnheader", { name: "รหัสอ้างอิงพื้นที่ทำงาน" }),
    ).toBeVisible();
    await userEvent.click(screen.getByRole("button", { name: "English" }));
    expect(
      await screen.findByRole("columnheader", { name: "Workspace reference" }),
    ).toBeVisible();
    expect(
      screen.getByText(/Patient profiles and registration are not available/),
    ).toBeVisible();
  },
);

it("filters and paginates live rows with keyboard controls", async () => {
  const items = Array.from({ length: 11 }, (_, index) => ({
    workspace_patient_id: `ref-${index}`,
    native_patient_id: `native-${index}`,
    display_name: `Patient ${index}`,
  }));
  setup({ items });
  expect(await screen.findByText("Patient 0")).toBeVisible();
  const next = screen.getByRole("button", { name: /ถัดไป|next/i });
  next.focus();
  await userEvent.keyboard("{Enter}");
  expect(await screen.findByText("Patient 10")).toBeVisible();
  await userEvent.type(screen.getByRole("searchbox"), "ref-1");
  expect(await screen.findByText("Patient 1")).toBeVisible();
  expect(screen.queryByText("Patient 0")).toBeNull();
});

it("isolates rows when session identity and mode change", async () => {
  let mode: "live" | "fixture" = "live";
  let epoch = "one";
  let name = "First live patient";
  const fixtureReads = vi.fn();
  renderWithFixtures(
    <>
      <Refresh />
      <PatientDirectoryPage />
    </>,
    { role: "DOC", sessionMode: "live" },
  );
  server.use(
    http.get("*/api/session", () =>
      HttpResponse.json({
        mode,
        sessionEpoch: epoch,
        user: { id: epoch, displayName: epoch, roles: ["DOC"] },
        capabilities: { "read.patient": "enabled" },
      }),
    ),
    http.get("*/api/live/synthetic-patients", () =>
      HttpResponse.json({
        items: [
          {
            workspace_patient_id: epoch,
            native_patient_id: "native",
            display_name: name,
          },
        ],
      }),
    ),
    http.get("*/api/read/frontdesk-patients", () => {
      fixtureReads();
      return HttpResponse.json({ items: [], total: 0 });
    }),
  );
  expect(await screen.findByText("First live patient")).toBeVisible();
  epoch = "two";
  name = "Second live patient";
  await userEvent.click(
    screen.getByRole("button", { name: "Refresh session" }),
  );
  expect(await screen.findByText("Second live patient")).toBeVisible();
  expect(screen.queryByText("First live patient")).toBeNull();
  expect(fixtureReads).not.toHaveBeenCalled();
  mode = "fixture";
  server.use(...createHandlers({ role: "DOC", sessionMode: "fixture" }));
  await userEvent.click(
    screen.getByRole("button", { name: "Refresh session" }),
  );
  expect(await screen.findByText("สมชาย ใจดี")).toBeVisible();
  expect(screen.queryByText("Second live patient")).toBeNull();
});

it.each([403, 404])("does not offer retry for HTTP %s", async (status) => {
  setup({}, status);
  expect(await screen.findByRole("alert")).toBeVisible();
  expect(screen.queryByRole("button", { name: /ลองใหม่|retry/i })).toBeNull();
});

it.each([
  {
    items: [
      {
        workspace_patient_id: "ref",
        native_patient_id: "native",
        display_name: "Visible",
      },
      {
        workspace_patient_id: "ref",
        native_patient_id: "other",
        display_name: "Duplicate",
      },
    ],
  },
  {
    items: [
      {
        workspace_patient_id: "ref",
        native_patient_id: "native",
        display_name: "x".repeat(257),
      },
    ],
  },
  {
    items: [
      {
        workspace_patient_id: "ref",
        native_patient_id: "native",
        display_name: "bad\nname",
      },
    ],
  },
  { items: Array.from({ length: 1001 }, () => ({})) },
])("rejects malformed or unreasonable rows", async (body) => {
  setup(body);
  expect(await screen.findByRole("alert")).toBeVisible();
  expect(screen.queryByRole("table")).toBeNull();
});

it("shows a truthful filtered empty state", async () => {
  setup({
    items: [
      {
        workspace_patient_id: "ref",
        native_patient_id: "native",
        display_name: "Example",
      },
    ],
  });
  await screen.findByText("Example");
  await userEvent.type(screen.getByRole("searchbox"), "missing");
  expect(
    await screen.findByText("ไม่พบผู้ป่วยที่ได้รับอนุญาตซึ่งตรงกับคำค้น"),
  ).toBeVisible();
});

it("clamps page after live data shrinks", async () => {
  let items = Array.from({ length: 11 }, (_, index) => ({
    workspace_patient_id: `ref-${index}`,
    native_patient_id: `native-${index}`,
    display_name: `Patient ${index}`,
  }));
  renderWithFixtures(
    <>
      <Refetch />
      <PatientDirectoryPage />
    </>,
    { role: "DOC", sessionMode: "live" },
  );
  server.use(
    http.get("*/api/live/synthetic-patients", () =>
      HttpResponse.json({ items }),
    ),
  );
  await screen.findByText("Patient 0");
  await userEvent.click(screen.getByRole("button", { name: /ถัดไป|next/i }));
  await screen.findByText("Patient 10");
  items = items.slice(0, 1);
  await userEvent.click(screen.getByRole("button", { name: "Refetch" }));
  expect(await screen.findByText("Patient 0")).toBeVisible();
  expect(screen.queryByText("Patient 10")).toBeNull();
  expect(
    screen.getByRole("button", { name: /ก่อนหน้า|previous/i }),
  ).toBeDisabled();
});

it("refreshes session instead of retrying an expired live request", async () => {
  let expired = false;
  const sessionCheck = vi.fn();
  const read = vi.fn(() => {
    expired = true;
    return HttpResponse.json({}, { status: 401 });
  });
  renderWithFixtures(<PatientDirectoryPage />, {
    role: "DOC",
    sessionMode: "live",
  });
  server.use(
    http.get("*/api/live/synthetic-patients", read),
    http.get("*/api/session", () => {
      sessionCheck();
      return expired
        ? HttpResponse.json({}, { status: 401 })
        : HttpResponse.json({
            mode: "live",
            sessionEpoch: "one",
            user: { id: "one", displayName: "one", roles: ["DOC"] },
            capabilities: { "read.patient": "enabled" },
          });
    }),
  );
  expect(await screen.findByRole("alert")).toBeVisible();
  await userEvent.click(screen.getByRole("button", { name: /ลองใหม่|retry/i }));
  await waitFor(() => expect(sessionCheck).toHaveBeenCalledTimes(2));
  expect(read).toHaveBeenCalledTimes(1);
});

it.each(["PHA", "CAS", "MGR", "ADM"] as const)(
  "never requests live data for %s sessions",
  async (role) => {
    const read = vi.fn(() => HttpResponse.json({ items: [] }));
    renderWithFixtures(<PatientDirectoryPage />, {
      role,
      sessionMode: "live",
      caps: { "read.patient": "enabled" },
    });
    server.use(http.get("*/api/live/synthetic-patients", read));
    expect(
      await screen.findByRole("heading", { name: "ไม่มีสิทธิ์เข้าถึงหน้านี้" }),
    ).toBeVisible();
    expect(read).not.toHaveBeenCalled();
  },
);

const nativeBase = "/api/method/clinic_ui.api.";
const nativeSearch = `${nativeBase}directory.search_patients`;

function serveNativeReception(epoch: () => string = () => "one", contacts = false) {
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  server.use(
    http.get(`${nativeBase}session.bootstrap`, () =>
      HttpResponse.json({
        message: {
          mode: "live",
          sessionEpoch: epoch(),
          user: {
            id: `reception-${epoch()}`,
            displayName: "Reception",
            roles: ["REC"],
          },
          capabilities: { "read.patient": "enabled" },
          ...(contacts ? { eligibleWorkspaces: ["REC"], patientContacts: true } : {}),
          csrfToken: "directory-csrf",
        },
      }),
    ),
    http.get(`${nativeBase}directory.synthetic_patients`, () =>
      searchResponse("cpr1_initial", `Initial patient ${epoch()}`),
    ),
  );
}

function searchResponse(id: string, name: string, hasMore = false) {
  return HttpResponse.json({
    message: {
      items: [{ workspace_patient_id: id, display_name: name }],
      has_more: hasMore,
    },
  });
}

afterEach(() => {
  vi.unstubAllEnvs();
  clearNativeCsrfToken();
});

it("searches the full 140-character contact in the POST body only, not in rows or storage", async () => {
  serveNativeReception(undefined, true);
  const email = `${"a".repeat(127)}@example.test`;
  const search = vi.fn();
  server.use(http.post(nativeSearch, async ({ request }) => {
    search(new URL(request.url).search, await request.json());
    return searchResponse("cpr1_contact", "Contact match");
  }));
  const { router } = renderWithDataRouter(appRoutes, {
    initialEntries: [ROUTES.patients],
    role: "REC",
    sessionMode: "live",
  });
  await screen.findByText("Initial patient one");
  const input = screen.getByRole("searchbox");
  expect(input).toHaveAttribute("maxlength", "140");
  expect(screen.getByText(/ค้นหาด้วยชื่อ.*อีเมล/)).toBeVisible();
  await userEvent.setup().type(input, email);
  await screen.findByText("Contact match");
  expect(search).toHaveBeenLastCalledWith("", { query: email, page: 0 });
  expect(router.state.location.search).toBe("");
  expect(JSON.stringify({ ...sessionStorage, ...localStorage })).not.toContain(email);
  expect(screen.getByRole("table")).not.toHaveTextContent(email);
});

it("finds patients outside the native browse list and opens only the chosen opaque Profile", async () => {
  serveNativeReception();
  const searches = vi.fn();
  const views = vi.fn();
  server.use(
    http.post(nativeSearch, async ({ request }) => {
      const body = await request.json();
      searches(new URL(request.url).search, body);
      return (body as { page: number }).page === 0
        ? searchResponse("cpr1_other", "Shared Name", true)
        : searchResponse("cpr1_target", "Shared Name");
    }),
    http.get(`${nativeBase}patients.view`, ({ request }) => {
      const id = new URL(request.url).searchParams.get("workspace_patient_id");
      views(id);
      return HttpResponse.json({
        message: {
          workspace_patient_id: id,
          display_name: "Target Profile",
          first_name: null,
          last_name: null,
          sex: null,
          dob: null,
          status: null,
        },
      });
    }),
  );
  const { router } = renderWithDataRouter(appRoutes, {
    initialEntries: [ROUTES.patients],
    role: "REC",
    sessionMode: "live",
  });
  const user = userEvent.setup();
  expect(await screen.findByText("Initial patient one")).toBeVisible();
  expect(searches).not.toHaveBeenCalled();
  await user.type(screen.getByRole("searchbox"), "Shared Name");
  expect(await screen.findByText("Shared Name")).toBeVisible();
  expect(searches).toHaveBeenCalledExactlyOnceWith("", {
    query: "Shared Name",
    page: 0,
  });
  expect(router.state.location.search).toBe("");
  expect(screen.queryByText("Initial patient one")).not.toBeInTheDocument();
  const pagination = () =>
    within(screen.getByRole("navigation", { name: "หน้าผลการค้นหา" }));
  expect(pagination().getByText("หน้า 1")).toBeVisible();
  await user.click(pagination().getByRole("button", { name: "ถัดไป" }));
  await screen.findByText("cpr1_target");
  expect(searches).toHaveBeenLastCalledWith("", {
    query: "Shared Name",
    page: 1,
  });
  expect(screen.queryByText("cpr1_other")).not.toBeInTheDocument();
  expect(pagination().getByText("หน้า 2")).toBeVisible();
  expect(
    pagination().getByRole("button", { name: "ถัดไป" }),
  ).toBeDisabled();
  await user.click(pagination().getByRole("button", { name: "ก่อนหน้า" }));
  expect(await screen.findByText("cpr1_other")).toBeVisible();
  expect(searches).toHaveBeenLastCalledWith("", {
    query: "Shared Name",
    page: 0,
  });
  await user.click(screen.getByRole("button", { name: "ถัดไป" }));
  const open = await screen.findByRole("link", {
    name: /เปิดระเบียน.*cpr1_target/,
  });
  expect(open).toHaveAttribute("href", "/clinic/patients/cpr1_target");
  expect(views).not.toHaveBeenCalled();
  await user.click(open);
  expect(await screen.findByText("Target Profile")).toBeVisible();
  expect(router.state.location.pathname).toBe("/clinic/patients/cpr1_target");
  expect(views).toHaveBeenCalledExactlyOnceWith("cpr1_target");
});

it("ignores a late next page when Reception returns to the previous page", async () => {
  serveNativeReception();
  let pendingSignal: AbortSignal | undefined;
  let release = () => {};
  const pending = new Promise<void>((resolve) => {
    release = resolve;
  });
  let firstPageRead = 0;
  server.use(
    http.post(nativeSearch, async ({ request }) => {
      const { page } = (await request.json()) as { page: number };
      if (page === 0)
        return searchResponse(
          "cpr1_first",
          `First match ${++firstPageRead}`,
          true,
        );
      pendingSignal = request.signal;
      await pending;
      return searchResponse("cpr1_later", "Stale next page");
    }),
  );
  renderWithFixtures(<PatientDirectoryPage />, {
    role: "REC",
    sessionMode: "live",
  });
  const user = userEvent.setup();
  try {
    await screen.findByText("Initial patient one");
    await user.type(screen.getByRole("searchbox"), "Match");
    await screen.findByText("First match 1");
    await user.click(screen.getByRole("button", { name: "ถัดไป" }));
    await waitFor(() => expect(pendingSignal).toBeDefined());
    await user.click(screen.getByRole("button", { name: "ก่อนหน้า" }));
    await waitFor(() => expect(pendingSignal?.aborted).toBe(true));
    release();
    expect(await screen.findByText("First match 2")).toBeVisible();
    expect(screen.queryByText("Stale next page")).not.toBeInTheDocument();
  } finally {
    release();
  }
});

it.each(["clear", "new input", "session change"] as const)(
  "aborts pending native search on %s without restoring old rows",
  async (reset) => {
    let epoch = "one";
    serveNativeReception(() => epoch);
    let pendingSignal: AbortSignal | undefined;
    let release = () => {};
    const pending = new Promise<void>((resolve) => {
      release = resolve;
    });
    const searches = vi.fn();
    server.use(
      http.post(nativeSearch, async ({ request }) => {
        const body = (await request.json()) as { query: string; page: number };
        searches(body);
        if (body.query === "New") return searchResponse("cpr1_new", "New match");
        pendingSignal = request.signal;
        await pending;
        return searchResponse("cpr1_old", "Stale match");
      }),
    );
    renderWithFixtures(
      <>
        <Refresh />
        <PatientDirectoryPage />
      </>,
      { role: "REC", sessionMode: "live" },
    );
    const user = userEvent.setup();
    try {
      await screen.findByText("Initial patient one");
      const input = screen.getByRole("searchbox");
      await user.type(input, "Old");
      await waitFor(() => expect(pendingSignal).toBeDefined());
      if (reset === "session change") {
        epoch = "two";
        await user.click(screen.getByRole("button", { name: "Refresh session" }));
      } else {
        await user.clear(input);
        if (reset === "new input") await user.type(input, "New");
      }
      await waitFor(() => expect(pendingSignal?.aborted).toBe(true));
      release();
      const visible =
        reset === "new input" ? "New match" : `Initial patient ${epoch}`;
      expect(await screen.findByText(visible)).toBeVisible();
      expect(screen.queryByText("Stale match")).not.toBeInTheDocument();
      expect(screen.getByRole("searchbox")).toHaveValue(
        reset === "new input" ? "New" : "",
      );
      expect(searches.mock.calls).toEqual(
        reset === "new input"
          ? [[{ query: "Old", page: 0 }], [{ query: "New", page: 0 }]]
          : [[{ query: "Old", page: 0 }]],
      );
    } finally {
      release();
    }
  },
);

it("does not substitute browse rows or echo upstream text when a native search fails", async () => {
  serveNativeReception();
  const searches = vi.fn();
  server.use(
    http.post(nativeSearch, async ({ request }) => {
      searches(await request.json());
      return searches.mock.calls.length === 1
        ? HttpResponse.json({ message: "Private upstream detail" }, { status: 503 })
        : searchResponse("cpr1_found", "Recovered match");
    }),
  );
  renderWithFixtures(<PatientDirectoryPage />, {
    role: "REC",
    sessionMode: "live",
  });
  await screen.findByText("Initial patient one");
  await userEvent.type(screen.getByRole("searchbox"), "Missing");
  expect(await screen.findByRole("alert")).toBeVisible();
  expect(screen.queryByText("Initial patient one")).not.toBeInTheDocument();
  expect(screen.queryByText("Private upstream detail")).not.toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: /ลองใหม่|retry/i }));
  expect(await screen.findByText("Recovered match")).toBeVisible();
  expect(searches.mock.calls).toEqual([
    [{ query: "Missing", page: 0 }],
    [{ query: "Missing", page: 0 }],
  ]);
});
