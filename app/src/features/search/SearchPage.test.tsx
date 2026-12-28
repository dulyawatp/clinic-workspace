import { useQueryClient } from "@tanstack/react-query";
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { Route, Routes } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";
import { App } from "../../app/App";
import { RETURN_TO_KEY } from "../../app/return-to";
import { appRoutes } from "../../app/router";
import { ROUTES } from "../../app/routes";
import { useSession } from "../../app/SessionProvider";
import type { CapabilityMap, RoleCode } from "../../domain/capability";
import { createHandlers } from "../../test/msw/handlers";
import { server } from "../../test/msw/server";
import { NATIVE_BOOTSTRAP, nativeSession } from "../../test/network-spy";
import {
  renderWithDataRouter,
  renderWithFixtures,
  setViewport,
} from "../../test/render";
import { CapabilityProvider } from "../shell/CapabilityProvider";
import { LanguageToggle } from "../shell/LanguageToggle";
import { SearchPage } from "./SearchPage";
import * as patientSearch from "./usePatientSearch";

const searchNativeDirectory = vi.hoisted(() => vi.fn());
vi.mock("../../transport/native/directory", async (importOriginal) => ({
  ...(await importOriginal<
    typeof import("../../transport/native/directory")
  >()),
  searchNativeDirectory,
}));

const row = {
  id: "fixture-search",
  hn: "FX-SEARCH",
  fullName: "สมชาย Smith",
  phone: "08-FIXTURE-SEARCH",
  lastVisit: "2026-10-28",
};
function Controls() {
  const client = useQueryClient();
  const { refresh, status } = useSession();
  return (
    <>
      <output data-testid="session-status">{status}</output>
      <button
        type="button"
        onClick={() => void client.refetchQueries({ queryKey: ["patients"] })}
      >
        Refetch rows
      </button>
      <button type="button" onClick={() => void refresh()}>
        Refresh session
      </button>
    </>
  );
}
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllEnvs();
  vi.restoreAllMocks();
  searchNativeDirectory.mockReset();
  sessionStorage.removeItem(RETURN_TO_KEY);
});

function openNativeSearch(
  role: RoleCode,
  caps: CapabilityMap = { "read.patient": "read_only" },
  presentationCaps?: CapabilityMap,
  production = true,
) {
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  const usePatientSearch = vi.spyOn(patientSearch, "usePatientSearch");
  const proxyRead = vi.fn(() => HttpResponse.json({ items: [row], total: 1 }));
  server.use(
    http.get(NATIVE_BOOTSTRAP, () =>
      production
        ? HttpResponse.json({
            message: {
              mode: "live",
              sessionEpoch: "production-test",
              user: {
                id: `native|${role}`,
                displayName: `Native ${role}`,
                roles: [role],
              },
              eligibleWorkspaces: [role],
              capabilities: caps,
              csrfToken: "native-csrf",
            },
          })
        : nativeSession(role, caps),
    ),
  );
  renderWithFixtures(
    <>
      <LanguageToggle />
      <Controls />
      <Routes>
        <Route
          path={ROUTES.search}
          element={
            presentationCaps ? (
              <CapabilityProvider value={presentationCaps}>
                <SearchPage />
              </CapabilityProvider>
            ) : (
              <SearchPage />
            )
          }
        />
      </Routes>
    </>,
    { path: ROUTES.search },
  );
  server.use(http.get("/api/read/patients", proxyRead));
  return function expectNoSearch() {
    expect(usePatientSearch).not.toHaveBeenCalled();
    expect(proxyRead).not.toHaveBeenCalled();
    expect(searchNativeDirectory).not.toHaveBeenCalled();
    expect(screen.queryByRole("searchbox")).not.toBeInTheDocument();
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
    expect(screen.queryByText(row.fullName)).not.toBeInTheDocument();
    expect(
      screen.queryByText(/ไม่พบผู้ป่วยที่ตรงกับคำค้น|No patient matched/i),
    ).not.toBeInTheDocument();
  };
}

it.each(["DOC", "REC", "NUR"] as const)(
  "native search offers only explicit name search in Thai and English for %s",
  async (role) => {
    const user = userEvent.setup();
    openNativeSearch(role);
    expect(
      await screen.findByRole("searchbox", { name: "ชื่อผู้ป่วย" }),
    ).toBeVisible();
    await user.click(screen.getByRole("button", { name: "EN" }));
    const input = await screen.findByRole("searchbox", {
      name: "Patient name",
    });
    expect(input).toHaveAttribute("maxlength", "80");
    fireEvent.change(input, { target: { value: "a".repeat(81) } });
    expect(screen.getByRole("button", { name: "Search" })).toBeDisabled();
    await user.clear(input);
    await user.type(input, "Somchai");
    expect(screen.queryByRole("link")).not.toBeInTheDocument();
    expect(
      screen.queryByText(/mobile number|phone or ID/i),
    ).not.toBeInTheDocument();
    expect(searchNativeDirectory).not.toHaveBeenCalled();
  },
);

it("ordinary REC can POST a 140-character email from the actual search route without persisting it", async () => {
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  const user = userEvent.setup();
  const email = `${"a".repeat(127)}@example.test`;
  const transport = await vi.importActual<
    typeof import("../../transport/native/directory")
  >("../../transport/native/directory");
  searchNativeDirectory.mockImplementation(transport.searchNativeDirectory);
  const requests: unknown[] = [];
  const id = "cpr1_opaque_contact";
  server.use(
    http.get(NATIVE_BOOTSTRAP, () =>
      HttpResponse.json({
        message: {
          mode: "live",
          sessionEpoch: "ordinary-contact-search",
          user: { id: "native|REC", displayName: "Reception", roles: ["REC"] },
          eligibleWorkspaces: ["REC"],
          capabilities: { "read.patient": "enabled" },
          csrfToken: "native-csrf",
          patientContacts: true,
        },
      }),
    ),
    http.post(
      "/api/method/clinic_ui.api.directory.search_patients",
      async ({ request }) => {
        requests.push([new URL(request.url).search, await request.json()]);
        return HttpResponse.json({
          message: {
            items: [
              { workspace_patient_id: id, display_name: "Contact match" },
            ],
            has_more: false,
          },
        });
      },
    ),
  );
  const { router } = renderWithDataRouter(appRoutes, {
    initialEntries: [ROUTES.search],
    role: "REC",
    sessionMode: "live",
  });
  expect(
    await screen.findByRole("searchbox", { name: "ค้นหาผู้ป่วย" }),
  ).toHaveAccessibleDescription(
    "ค้นหาด้วยชื่อผู้ป่วย หมายเลขโทรศัพท์มือถือ โทรศัพท์ หรืออีเมล",
  );
  await user.click(screen.getByRole("button", { name: "EN" }));
  const input = await screen.findByRole("searchbox", {
    name: "Search patients",
  });
  expect(input).toHaveAccessibleDescription(
    "Search by patient name, mobile number, telephone or email.",
  );
  expect(input).toHaveAttribute("maxlength", "140");
  const form = input.closest("form");
  if (!form) throw new Error("Search field is outside its form");
  const search = within(form).getByRole("button", {
    name: "Search",
  });
  const storage = vi.spyOn(Storage.prototype, "setItem");
  fireEvent.change(input, { target: { value: `${email}a` } });
  expect(search).toBeDisabled();
  await user.clear(input);
  await user.type(input, email);
  expect(input).toHaveValue(email);
  expect(requests).toEqual([]);
  await user.click(search);
  expect(
    await screen.findByRole("link", { name: "Contact match" }),
  ).toHaveAttribute("href", ROUTES.patient(id));
  expect(requests).toEqual([["", { query: email, page: 0 }]]);
  expect(router.state.location).toMatchObject({
    pathname: ROUTES.search,
    search: "",
    hash: "",
  });
  expect(window.location.href).not.toContain(email);
  expect(storage).not.toHaveBeenCalled();
  expect(JSON.stringify({ ...localStorage, ...sessionStorage })).not.toContain(
    email,
  );
  expect(screen.getByRole("region", { name: "Results" })).not.toHaveTextContent(
    email,
  );
});

it("leaves legacy native search unavailable with no request", async () => {
  const expectNoSearch = openNativeSearch("REC", undefined, undefined, false);
  expect(
    await screen.findByRole("heading", {
      name: "ยังไม่สามารถค้นหาผู้ป่วยจากข้อมูลจริงได้",
    }),
  ).toBeVisible();
  expectNoSearch();
});

it.each([
  { role: "ADM", caps: { "read.patient": "read_only" } },
  { role: "MGR", caps: { "read.patient": "read_only" } },
  { role: "DOC", caps: {} },
] as const)(
  "native direct search offers no directory without both role and capability ($role, $caps)",
  async ({ role, caps }) => {
    const expectNoSearch = openNativeSearch(role, caps);
    expect(
      await screen.findByRole("heading", {
        name: "ไม่มีสิทธิ์เข้าถึงหน้านี้",
      }),
    ).toBeVisible();
    expect(screen.queryByRole("link")).not.toBeInTheDocument();
    expectNoSearch();
  },
);

it("native search sends a trimmed name and zero-based pages without storing the term in the URL", async () => {
  const user = userEvent.setup();
  const id = "cpr1_opaque_record_01";
  const transport = await vi.importActual<
    typeof import("../../transport/native/directory")
  >("../../transport/native/directory");
  searchNativeDirectory.mockImplementation(transport.searchNativeDirectory);
  const reads: unknown[] = [];
  server.use(
    http.post(
      "/api/method/clinic_ui.api.directory.search_patients",
      async ({ request }) => {
        const body = await request.json();
        reads.push(body);
        expect(new URL(request.url).search).toBe("");
        return HttpResponse.json({
          message:
            reads.length === 1
              ? {
                  items: [
                    {
                      workspace_patient_id: id,
                      display_name: "Somchai Example",
                    },
                  ],
                  has_more: true,
                }
              : { items: [], has_more: false },
        });
      },
    ),
  );
  openNativeSearch("REC");
  await user.click(screen.getByRole("button", { name: "EN" }));
  const input = await screen.findByRole("searchbox", { name: "Patient name" });
  await user.type(input, "  Somchai  ");
  expect(searchNativeDirectory).not.toHaveBeenCalled();
  await user.click(screen.getByRole("button", { name: "Search" }));

  const link = await screen.findByRole("link", { name: "Somchai Example" });
  expect(link).toHaveAttribute("href", ROUTES.patient(id));
  expect(screen.getByRole("region", { name: "Results" })).toHaveFocus();
  expect(searchNativeDirectory).toHaveBeenNthCalledWith(
    1,
    "Somchai",
    0,
    expect.any(AbortSignal),
  );
  expect(screen.queryByText(id)).not.toBeInTheDocument();
  expect(location.pathname + location.search).toBe(ROUTES.search);
  expect(sessionStorage.getItem(RETURN_TO_KEY) ?? "").not.toContain("Somchai");

  await user.click(screen.getByRole("button", { name: "Next" }));
  expect(await screen.findByText("No matching records.")).toBeVisible();
  expect(searchNativeDirectory).toHaveBeenNthCalledWith(
    2,
    "Somchai",
    1,
    expect.any(AbortSignal),
  );
  expect(reads).toEqual([
    { query: "Somchai", page: 0 },
    { query: "Somchai", page: 1 },
  ]);
  expect(screen.queryByRole("link")).not.toBeInTheDocument();
  expect(screen.queryByText(/Page 2 of/i)).not.toBeInTheDocument();
});

it.each([
  ["FORBIDDEN", "Permission denied"],
  ["AUTH_EXPIRED", "Your session expired. Sign in again."],
  ["UPSTREAM_UNAVAILABLE", "Live patient search is unavailable"],
] as const)(
  "native search distinguishes %s from a successful empty result",
  async (code, title) => {
    const user = userEvent.setup();
    searchNativeDirectory.mockRejectedValue({
      code,
      retryable: code === "UPSTREAM_UNAVAILABLE",
    });
    openNativeSearch("NUR");
    await user.click(screen.getByRole("button", { name: "EN" }));
    await user.type(await screen.findByRole("searchbox"), "Somchai{Enter}");
    expect(await screen.findByRole("heading", { name: title })).toBeVisible();
    expect(screen.queryByText("No matching records.")).not.toBeInTheDocument();
    expect(screen.queryByRole("link")).not.toBeInTheDocument();
  },
);

it.each([
  {
    change: "identity",
    role: "REC",
    epoch: "replacement",
    userId: "replacement",
  },
  { change: "workspace", role: "NUR", epoch: "production-test", userId: "REC" },
])(
  "native search cancels an in-flight page and clears the term on $change change",
  async ({ role, epoch, userId }) => {
    const user = userEvent.setup();
    let complete!: (result: unknown) => void;
    searchNativeDirectory.mockReturnValue(
      new Promise((resolve) => {
        complete = resolve;
      }),
    );
    openNativeSearch("REC");
    await user.type(await screen.findByRole("searchbox"), "Somchai{Enter}");
    await waitFor(() => expect(searchNativeDirectory).toHaveBeenCalledOnce());
    const signal = searchNativeDirectory.mock.calls[0]?.[2] as
      | AbortSignal
      | undefined;
    if (!signal)
      throw new Error("Expected an abort signal for the native search");
    expect(signal.aborted).toBe(false);
    server.use(
      http.get(NATIVE_BOOTSTRAP, () =>
        HttpResponse.json({
          message: {
            mode: "live",
            sessionEpoch: epoch,
            user: {
              id: `native|${userId}`,
              displayName: "Replacement",
              roles: [role],
            },
            eligibleWorkspaces: [role],
            capabilities: { "read.patient": "read_only" },
            csrfToken: "native-replacement-csrf",
          },
        }),
      ),
    );
    await user.click(screen.getByRole("button", { name: "Refresh session" }));
    await waitFor(() => expect(signal.aborted).toBe(true));
    await act(async () => {
      complete({
        items: [
          { workspace_patient_id: "cpr1_stale", display_name: "Stale patient" },
        ],
        has_more: false,
      });
    });
    expect(screen.getByRole("searchbox")).toHaveValue("");
    expect(screen.queryByText("Stale patient")).not.toBeInTheDocument();
    expect(searchNativeDirectory).toHaveBeenCalledOnce();
  },
);

it.each([
  ["denied", "ไม่มีสิทธิ์เข้าถึงหน้านี้"],
  ["blocked_unverified", "ไม่มีสิทธิ์เข้าถึงหน้านี้"],
  ["error_upstream", "ระบบปลายทางไม่พร้อมใช้งาน กรุณาลองใหม่"],
] as const)(
  "native direct search preserves its %s presentation",
  async (state, heading) => {
    // Native bootstrap supplies read declarations; inject presentation outcomes
    // separately so we don't treat them as native bootstrap states.
    const expectNoSearch = openNativeSearch("DOC", undefined, {
      "read.patient": state,
    });
    expect(await screen.findByRole("heading", { name: heading })).toBeVisible();
    expect(screen.queryByRole("link")).not.toBeInTheDocument();
    expectNoSearch();
  },
);

it.each(["changed", "403"])(
  "cached A→B→A hides rows and totals until held confirmation (%s)",
  async (outcome) => {
    renderWithFixtures(<SearchPage />, { role: "REC", path: ROUTES.search });
    await screen.findByRole("table");
    let release!: () => void;
    const held = new Promise<void>((resolve) => {
      release = resolve;
    });
    let aReads = 0;
    let heldStarted = false;
    server.use(
      http.get("/api/read/patients", async ({ request }) => {
        const q = new URL(request.url).searchParams.get("q");
        if (q === "A") {
          if (++aReads === 1)
            return HttpResponse.json({
              items: [{ ...row, fullName: "Old A patient" }],
              total: 60,
            });
          heldStarted = true;
          await held;
          return outcome === "403"
            ? new HttpResponse(null, { status: 403 })
            : HttpResponse.json({
                items: [{ ...row, fullName: "Fresh A patient" }],
                total: 1,
              });
        }
        return HttpResponse.json({
          items: [{ ...row, fullName: "B patient" }],
          total: 1,
        });
      }),
    );
    const input = screen.getByRole("searchbox");
    fireEvent.change(input, { target: { value: "A" } });
    await screen.findByText("Old A patient");
    expect(screen.getByText("หน้า 1 จาก 3")).toBeVisible();
    fireEvent.change(input, { target: { value: "B" } });
    await screen.findByText("B patient");
    fireEvent.change(input, { target: { value: "A" } });
    await waitFor(() => expect(heldStarted).toBe(true));
    expect(input).toBeEnabled();
    expect(screen.queryByRole("table")).toBeNull();
    expect(screen.queryByText("Old A patient")).toBeNull();
    expect(screen.queryByText("B patient")).toBeNull();
    expect(screen.queryByText("หน้า 1 จาก 3")).toBeNull();
    expect(
      screen.queryByRole("navigation", { name: "หน้าผลการค้นหา" }),
    ).toBeNull();
    await act(async () => {
      release();
    });
    if (outcome === "403") {
      await screen.findByRole("alert");
      expect(screen.queryByRole("table")).toBeNull();
    } else {
      expect(await screen.findByText("Fresh A patient")).toBeVisible();
      expect(screen.getByText("หน้า 1 จาก 1")).toBeVisible();
    }
    expect(screen.queryByText("Old A patient")).toBeNull();
    expect(screen.queryByText("หน้า 1 จาก 3")).toBeNull();
  },
);

it("cached page return hides old rows/totals and keeps previous-page cancellation usable", async () => {
  renderWithFixtures(<SearchPage />, { role: "REC", path: ROUTES.search });
  await screen.findByRole("table");
  let release!: () => void;
  const held = new Promise<void>((resolve) => {
    release = resolve;
  });
  let pageTwoReads = 0;
  let heldSignal: AbortSignal | undefined;
  server.use(
    http.get("/api/read/patients", async ({ request }) => {
      const offset = new URL(request.url).searchParams.get("offset");
      if (offset === "20") {
        if (++pageTwoReads === 1)
          return HttpResponse.json({
            items: [{ ...row, fullName: "Old page two patient" }],
            total: 60,
          });
        heldSignal = request.signal;
        await held;
        return HttpResponse.json({
          items: [{ ...row, fullName: "Late page two patient" }],
          total: 40,
        });
      }
      return HttpResponse.json({
        items: [{ ...row, fullName: "Page one patient" }],
        total: 60,
      });
    }),
  );
  fireEvent.change(screen.getByRole("searchbox"), {
    target: { value: "page" },
  });
  await screen.findByText("Page one patient");
  fireEvent.click(screen.getByRole("button", { name: "ถัดไป" }));
  await screen.findByText("Old page two patient");
  fireEvent.click(screen.getByRole("button", { name: "ก่อนหน้า" }));
  await screen.findByText("Page one patient");
  fireEvent.click(screen.getByRole("button", { name: "ถัดไป" }));
  await waitFor(() => expect(heldSignal).toBeDefined());
  expect(screen.queryByRole("table")).toBeNull();
  expect(screen.queryByText("Old page two patient")).toBeNull();
  expect(screen.queryByText("หน้า 2 จาก 3")).toBeNull();
  expect(screen.queryByRole("navigation", { name: "หน้าผลการค้นหา" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "ก่อนหน้า" }));
  await waitFor(() => expect(heldSignal?.aborted).toBe(true));
  await screen.findByText("Page one patient");
  await act(async () => {
    release();
  });
  expect(screen.queryByText("Late page two patient")).toBeNull();
});

it("searches mixed Thai/English unchanged after 300ms, without address-bar or storage persistence", async () => {
  renderWithFixtures(<SearchPage />, { role: "REC", path: ROUTES.search });
  await screen.findByRole("table");
  const input = screen.getByRole("searchbox");
  const requests = vi.spyOn(globalThis, "fetch");
  const storage = vi.spyOn(Storage.prototype, "setItem");
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
  fireEvent.change(input, { target: { value: "สมชาย Smith" } });
  await act(async () => {
    await vi.advanceTimersByTimeAsync(299);
  });
  expect(requests).not.toHaveBeenCalled();
  expect(screen.queryByRole("table")).toBeNull();
  await act(async () => {
    await vi.advanceTimersByTimeAsync(1);
  });
  expect(requests).toHaveBeenCalledOnce();
  await act(async () => {
    await vi.advanceTimersByTimeAsync(10);
  });
  vi.useRealTimers();
  expect(
    await screen.findByRole("cell", { name: "สมชาย Smith" }),
  ).toBeVisible();
  const read = requests.mock.calls.find(([url]) =>
    String(url).startsWith("/api/read/patients"),
  );
  expect(
    new URL(String(read?.[0]), window.location.origin).searchParams.get("q"),
  ).toBe("สมชาย Smith");
  expect(
    window.location.pathname + window.location.search + window.location.hash,
  ).toBe(ROUTES.search);
  expect(storage).not.toHaveBeenCalled();
  expect(sessionStorage.getItem(RETURN_TO_KEY)).toBeNull();
});

it("localizes empty state and keeps query through language change; clear returns focus", async () => {
  renderWithFixtures(
    <>
      <LanguageToggle />
      <SearchPage />
    </>,
    { role: "REC", path: ROUTES.search },
  );
  const user = userEvent.setup();
  const input = await screen.findByRole("searchbox");
  await user.type(input, "zzzz");
  expect(
    await screen.findByRole("heading", { name: "ไม่พบผู้ป่วยที่ตรงกับคำค้น" }),
  ).toBeVisible();
  await user.click(screen.getByRole("button", { name: "EN" }));
  expect(
    screen.getByRole("heading", { name: "No patient matched that search" }),
  ).toBeVisible();
  expect(input).toHaveValue("zzzz");
  await user.click(screen.getByRole("button", { name: "Clear search" }));
  expect(input).toHaveValue("");
  expect(input).toHaveFocus();
  expect(await screen.findByRole("table")).toBeVisible();
});

it("paginates source at 20 rows, resets page on text edit and keeps page out of URL", async () => {
  renderWithFixtures(<SearchPage />, { role: "REC", path: ROUTES.search });
  const requests = vi.spyOn(globalThis, "fetch");
  const input = await screen.findByRole("searchbox");
  fireEvent.change(input, { target: { value: "08" } });
  await screen.findByText("หน้า 1 จาก 2");
  expect(within(screen.getByRole("table")).getAllByRole("row")).toHaveLength(
    21,
  );
  fireEvent.click(screen.getByRole("button", { name: "ถัดไป" }));
  await screen.findByText("หน้า 2 จาก 2");
  expect(screen.getByRole("region", { name: "ผลลัพธ์" })).toHaveFocus();
  expect(
    requests.mock.calls.some(([url]) => {
      const params = new URL(String(url), window.location.origin).searchParams;
      return (
        params.get("q") === "08" &&
        params.get("limit") === "20" &&
        params.get("offset") === "20"
      );
    }),
  ).toBe(true);
  fireEvent.change(input, { target: { value: "Smith" } });
  await screen.findByText("หน้า 1 จาก 1");
  expect(screen.getByRole("cell", { name: "สมชาย Smith" })).toBeVisible();
  expect(screen.getByRole("button", { name: "ก่อนหน้า" })).toBeDisabled();
  expect(window.location.search).toBe("");
});

it("aborts old search immediately on edit and never shows late old rows", async () => {
  renderWithFixtures(<SearchPage />, { role: "REC" });
  await screen.findByRole("table");
  let release!: () => void;
  const held = new Promise<void>((resolve) => {
    release = resolve;
  });
  let oldSignal: AbortSignal | undefined;
  server.use(
    http.get("/api/read/patients", async ({ request }) => {
      const q = new URL(request.url).searchParams.get("q");
      if (q === "old") {
        oldSignal = request.signal;
        await held;
        return HttpResponse.json({
          items: [{ ...row, fullName: "Old private row" }],
          total: 1,
        });
      }
      return HttpResponse.json({
        items: [{ ...row, fullName: "New row" }],
        total: 1,
      });
    }),
  );
  const input = screen.getByRole("searchbox");
  fireEvent.change(input, { target: { value: "old" } });
  await waitFor(() => expect(oldSignal).toBeDefined());
  fireEvent.change(input, { target: { value: "new" } });
  await waitFor(() => expect(oldSignal?.aborted).toBe(true));
  await screen.findByText("New row");
  await act(async () => {
    release();
  });
  expect(screen.queryByText("Old private row")).toBeNull();
});

it("aborts pending page when returning to previous page", async () => {
  renderWithFixtures(<SearchPage />, { role: "REC" });
  await screen.findByRole("table");
  let pageSignal: AbortSignal | undefined;
  let release!: () => void;
  const held = new Promise<void>((resolve) => {
    release = resolve;
  });
  server.use(
    http.get("/api/read/patients", async ({ request }) => {
      if (new URL(request.url).searchParams.get("offset") === "20") {
        pageSignal = request.signal;
        await held;
      }
      return HttpResponse.json({ items: [row], total: 40 });
    }),
  );
  fireEvent.click(screen.getByRole("button", { name: "ถัดไป" }));
  await waitFor(() => expect(pageSignal).toBeDefined());
  fireEvent.click(screen.getByRole("button", { name: "ก่อนหน้า" }));
  await waitFor(() => expect(pageSignal?.aborted).toBe(true));
  await act(async () => {
    release();
  });
  expect(await screen.findByText("หน้า 1 จาก 2")).toBeVisible();
});

it.each([401, 403, 503])(
  "read %s replaces cached results without fabricated rows",
  async (status) => {
    renderWithFixtures(
      <>
        <Controls />
        <SearchPage />
      </>,
      { role: "REC" },
    );
    await screen.findByRole("cell", { name: "สมชาย Smith" });
    server.use(
      http.get("/api/read/patients", () =>
        HttpResponse.json({ message: "private traceback" }, { status }),
      ),
    );
    fireEvent.click(screen.getByRole("button", { name: "Refetch rows" }));
    await screen.findByRole("alert");
    expect(screen.queryByRole("table")).toBeNull();
    expect(screen.queryByText("สมชาย Smith")).toBeNull();
    expect(screen.queryByText("private traceback")).toBeNull();
    expect(screen.queryByText("หน้า 1 จาก 2")).toBeNull();
  },
);

it("session uncertainty hides rows and resets component query before verified new session", async () => {
  renderWithFixtures(
    <>
      <Controls />
      <SearchPage />
    </>,
    { role: "REC" },
  );
  const input = await screen.findByRole("searchbox");
  fireEvent.change(input, { target: { value: "Smith" } });
  await screen.findByRole("cell", { name: "สมชาย Smith" });
  server.use(http.get("/api/session", () => HttpResponse.error()));
  fireEvent.click(screen.getByRole("button", { name: "Refresh session" }));
  expect(screen.queryByRole("table")).toBeNull();
  await screen.findByRole("alert");
  expect(screen.queryByRole("searchbox")).toBeNull();
  server.use(
    http.get("/api/session", () =>
      HttpResponse.json({
        sessionEpoch: "new-epoch",
        user: { id: "new-user", displayName: "New user", roles: ["REC"] },
        capabilities: {},
      }),
    ),
    http.get("/api/read/patients", () =>
      HttpResponse.json({ items: [], total: 0 }),
    ),
  );
  fireEvent.click(screen.getByRole("button", { name: "ตรวจสอบเซสชันอีกครั้ง" }));
  expect(await screen.findByRole("searchbox")).toHaveValue("");
  expect(screen.queryByText("สมชาย Smith")).toBeNull();
});

it.each(["denied", "blocked_unverified"] as const)(
  "%s capability never starts patient read or renders search controls",
  async (state) => {
    renderWithFixtures(<SearchPage />, {
      role: "REC",
      caps: { "read.patient": state },
    });
    const reads = vi.fn();
    server.use(
      http.get("/api/read/patients", () => {
        reads();
        return HttpResponse.json({ items: [row], total: 1 });
      }),
    );
    await screen.findByRole("heading", { name: "ไม่มีสิทธิ์เข้าถึงหน้านี้" });
    expect(reads).not.toHaveBeenCalled();
    expect(screen.queryByRole("searchbox")).toBeNull();
  },
);

it("confirmed expiry retains only static return route, never search text", async () => {
  renderWithFixtures(
    <>
      <Controls />
      <Routes>
        <Route path={ROUTES.search} element={<SearchPage />} />
        <Route path={ROUTES.login} element={<p>Sign in required</p>} />
      </Routes>
    </>,
    { role: "REC", path: ROUTES.search },
  );
  const input = await screen.findByRole("searchbox");
  fireEvent.change(input, { target: { value: "สมชาย" } });
  await screen.findByRole("cell", { name: "สมชาย Smith" });
  server.use(
    http.get("/api/session", () => new HttpResponse(null, { status: 401 })),
  );
  fireEvent.click(screen.getByRole("button", { name: "Refresh session" }));
  await screen.findByText("Sign in required");
  expect(screen.queryByRole("table")).toBeNull();
  expect(sessionStorage.getItem(RETURN_TO_KEY)).toBe(ROUTES.search);
});

it("composition waits for completed text before debounced GET", async () => {
  renderWithFixtures(<SearchPage />, { role: "REC" });
  await screen.findByRole("table");
  const input = screen.getByRole("searchbox");
  const requests = vi.spyOn(globalThis, "fetch");
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
  fireEvent.compositionStart(input);
  fireEvent.change(input, { target: { value: "สม" } });
  await act(async () => {
    await vi.advanceTimersByTimeAsync(400);
  });
  expect(requests).not.toHaveBeenCalled();
  fireEvent.compositionEnd(input);
  await act(async () => {
    await vi.advanceTimersByTimeAsync(299);
  });
  expect(requests).not.toHaveBeenCalled();
  await act(async () => {
    await vi.advanceTimersByTimeAsync(1);
  });
  expect(requests).toHaveBeenCalledOnce();
  await act(async () => {
    await vi.advanceTimersByTimeAsync(10);
  });
  vi.useRealTimers();
  expect(
    await screen.findByRole("cell", { name: "สมชาย Smith" }),
  ).toBeVisible();
});

it("fixture source denial is an error, not a client role-based read grant", async () => {
  renderWithFixtures(<SearchPage />, { role: "PHA" });
  await screen.findByRole("alert");
  expect(screen.queryByRole("table")).toBeNull();
  expect(screen.queryByText("สมชาย Smith")).toBeNull();
});

it.each([390, 834, 1440] as const)(
  "real protected search route exposes labelled summary table at %s",
  async (width) => {
    setViewport(width);
    server.use(...createHandlers({ role: "REC" }));
    window.history.pushState({}, "", ROUTES.search);
    render(<App />);
    expect(
      await screen.findByRole("heading", { level: 1, name: "ค้นหาผู้ป่วย" }),
    ).toBeVisible();
    expect(screen.getByRole("searchbox")).toHaveAccessibleName("ค้นหาผู้ป่วย");
    const table = await screen.findByRole("table", { name: "ผลลัพธ์" });
    expect(within(table).getAllByRole("columnheader")).toHaveLength(4);
    expect(screen.queryByText(/internal_notes|Fixture-only note/)).toBeNull();
    expect(within(table).queryByRole("link")).toBeNull();
  },
);
