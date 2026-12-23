import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import type { ReactElement } from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { RequireSession } from "../../app/guards";
import { ROUTES } from "../../app/routes";
import { useSession } from "../../app/SessionProvider";
import type { CapabilityMap } from "../../domain/capability";
import type { StaffAction } from "../../domain/session";
import { LOCALE_KEY } from "../../i18n/locale-storage";
import { server } from "../../test/msw/server";
import { NATIVE_BOOTSTRAP, nativeSession } from "../../test/network-spy";
import { renderWithFixtures } from "../../test/render";
import { clearNativeCsrfToken } from "../../transport/native/session";
import { AdminClinicalPage } from "./AdminClinicalPage";
import { AdminHomePage } from "./AdminHomePage";
import { AdminSettingsPage } from "./AdminSettingsPage";
import { AdminSystemPage } from "./AdminSystemPage";
import { AdminUsersPage } from "./AdminUsersPage";

const NOTE_TYPES_LIST = "/api/method/clinic_ui.api.clinical_master_forms.list_note_types";
const CERTIFICATE_FORMATS_LIST = "/api/method/clinic_ui.api.certificate_formats.list_formats";

beforeEach(() => {
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  localStorage.setItem(LOCALE_KEY, "en");
});

afterEach(() => {
  vi.unstubAllEnvs();
  vi.restoreAllMocks();
  clearNativeCsrfToken();
  localStorage.removeItem(LOCALE_KEY);
});

function open(page: ReactElement, path: string, caps: CapabilityMap = {}, staffActions?: StaffAction[]) {
  server.use(http.get(NATIVE_BOOTSTRAP, () => nativeSession("ADM", caps, staffActions)));
  const route = path.split("?")[0];
  const warehouseRead = route === ROUTES.adminSettings;
  const clinicalReads = route === ROUTES.adminClinical;
  if (warehouseRead) {
    server.use(http.get("/api/resource/Warehouse", () => HttpResponse.json({ data: [] })));
  }
  if (clinicalReads) {
    server.use(
      http.post(NOTE_TYPES_LIST, () => new HttpResponse(null, { status: 403 })),
      http.post(CERTIFICATE_FORMATS_LIST, () => new HttpResponse(null, { status: 403 })),
    );
  }
  const fetchSpy = vi.spyOn(globalThis, "fetch");
  renderWithFixtures(<RequireSession>{page}</RequireSession>, {
    role: "ADM",
    path,
  });
  return () => {
    const [bootstrap, ...reads] = fetchSpy.mock.calls.map(([url, init]) =>
      [String(url).split("?")[0], init?.method ?? "GET"]);
    expect([bootstrap, ...reads.sort()]).toEqual([
      [NATIVE_BOOTSTRAP, "GET"],
      ...(warehouseRead ? [["/api/resource/Warehouse", "GET"]] : []),
      ...(clinicalReads ? [[CERTIFICATE_FORMATS_LIST, "POST"], [NOTE_TYPES_LIST, "POST"]] : []),
    ]);
  };
}

it("distinguishes shared staff and legacy user setup in the Admin workspace", async () => {
  const expectRequests = open(<AdminHomePage />, ROUTES.admin, {}, ["create"]);
  expect(await screen.findByRole("link", { name: "Staff & roles" })).toHaveAttribute("href", ROUTES.ownerStaff);
  expect(screen.getByRole("link", { name: "User setup" })).toHaveAttribute("href", ROUTES.adminUsers);
  expectRequests();
});

async function expectNoSampleData(title: string, warehouseRead = false) {
  expect(
    await screen.findByRole("heading", { name: title, level: 1 }),
  ).toBeVisible();
  expect(screen.getByText("Unavailable")).toBeVisible();
  expect(screen.queryByTestId("sample-banner")).not.toBeInTheDocument();
  if (warehouseRead) {
    expect(await screen.findByRole("table", { name: "Warehouses" })).toBeVisible();
  } else {
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
  }
  expect(screen.queryByRole("tablist")).not.toBeInTheDocument();
}

it.each([
  ["ADM-01", "Setup overview", ROUTES.admin, <AdminHomePage key="ADM-01" />],
  [
    "ADM-02",
    "Staff & roles",
    ROUTES.adminUsers,
    <AdminUsersPage key="ADM-02" />,
  ],
  [
    "ADM-03",
    "Clinical masters",
    `${ROUTES.adminClinical}?tab=procedures`,
    <AdminClinicalPage key="ADM-03" />,
  ],
  [
    "ADM-04",
    "Inventory, pricing & settings",
    `${ROUTES.adminSettings}?tab=warehouses`,
    <AdminSettingsPage key="ADM-04" />,
  ],
  [
    "ADM-05",
    "Audit & readiness",
    `${ROUTES.adminSystem}?tab=audit`,
    <AdminSystemPage key="ADM-05" />,
  ],
] as const)(
  "%s shows no sample data and makes only its expected native reads",
  async (surface, title, path, page) => {
    const expectReads = open(page, path);
    await expectNoSampleData(title, surface === "ADM-04");
    if (surface === "ADM-03") {
      expect(screen.getAllByRole("button")).toEqual([
        screen.getByRole("button", { name: "Open print layout editor" }),
      ]);
    } else if (surface === "ADM-04") {
      expect(screen.getAllByRole("button")).toEqual([
        screen.getByRole("button", { name: "Load accounts" }),
        screen.getByRole("button", { name: "Load bank transfer settings" }),
      ]);
    } else {
      expect(screen.queryByRole("button")).not.toBeInTheDocument();
    }
    if (surface === "ADM-01") {
      for (const [label, href] of [
        ["Staff & roles", ROUTES.adminUsers],
        ["Clinical masters", ROUTES.adminClinical],
        ["Inventory, pricing & settings", ROUTES.adminSettings],
        ["Audit & readiness", ROUTES.adminSystem],
      ] as const) {
        expect(screen.getByRole("link", { name: label })).toHaveAttribute(
          "href",
          href,
        );
      }
      expect(
        document.querySelector(`a[href="${ROUTES.ownerStaff}"]`),
      ).not.toBeInTheDocument();
    }
    if (surface === "ADM-03") {
      await waitFor(expectReads);
    } else {
      expectReads();
    }
  },
);
it("waits for each session's note list to settle before independently reading certificate formats", async () => {
  const noteListFinishes: (() => void)[] = [];
  server.use(
    http.get(NATIVE_BOOTSTRAP, () => nativeSession("ADM", {})),
    http.post(NOTE_TYPES_LIST, async () => {
      await new Promise<void>((resolve) => { noteListFinishes.push(resolve); });
      return new HttpResponse(null, { status: 403 });
    }),
    http.post(CERTIFICATE_FORMATS_LIST, () => HttpResponse.json({
      message: { items: [], canCreate: false, hasNext: false },
    })),
  );
  const fetchSpy = vi.spyOn(globalThis, "fetch");
  const posts = () => fetchSpy.mock.calls.flatMap(([url, init]) =>
    init?.method === "POST" ? [String(url)] : []);
  function RefreshSession() {
    const { refresh } = useSession();
    return <button type="button" onClick={() => { void refresh(); }}>Refresh session</button>;
  }
  renderWithFixtures(
    <>
      <RefreshSession />
      <RequireSession><AdminClinicalPage /></RequireSession>
    </>,
    { role: "ADM", path: ROUTES.adminClinical },
  );

  const firstRead = [NOTE_TYPES_LIST, CERTIFICATE_FORMATS_LIST];
  await waitFor(() => expect(noteListFinishes).toHaveLength(1));
  try {
    expect(posts()).toEqual([NOTE_TYPES_LIST]);
  } finally {
    noteListFinishes.shift()?.();
  }
  expect(await screen.findByText("No templates yet. · View only")).toBeVisible();
  expect(screen.queryByTestId("clinical-note-types")).not.toBeInTheDocument();
  expect(posts()).toEqual(firstRead);

  await userEvent.click(screen.getByRole("button", { name: "Refresh session" }));
  await waitFor(() => expect(noteListFinishes).toHaveLength(1));
  try {
    expect(posts()).toEqual([...firstRead, NOTE_TYPES_LIST]);
    expect(screen.queryByTestId("certificate-formats")).not.toBeInTheDocument();
  } finally {
    noteListFinishes.shift()?.();
  }
  expect(await screen.findByText("No templates yet. · View only")).toBeVisible();
  expect(screen.queryByTestId("clinical-note-types")).not.toBeInTheDocument();
  expect(posts()).toEqual([...firstRead, ...firstRead]);
});
it("opens only the existing user create form with no identity or credential prefilled", async () => {
  const user = userEvent.setup();
  const expectBootstrapOnly = open(<AdminUsersPage />, ROUTES.adminUsers, {
    "write.admin.user": "enabled",
  });
  await expectNoSampleData("Staff & roles");
  const form = await screen.findByRole("region", {
    name: "Create synthetic user",
  });
  await user.click(within(form).getByRole("button", { name: "Create user" }));
  for (const label of [
    "Email",
    "Full name",
    "Practitioner (optional)",
    "Password",
  ]) {
    expect(within(form).getByLabelText(label)).toHaveValue("");
  }
  expectBootstrapOnly();
});

it.each([
  {
    page: <AdminClinicalPage />,
    route: ROUTES.adminClinical,
    title: "Clinical masters",
    masters: ["Procedure template", "Practitioner"],
  },
  {
    page: <AdminSettingsPage />,
    route: ROUTES.adminSettings,
    title: "Inventory, pricing & settings",
    masters: [
      "Unit of measure",
      "Supplier group",
      "Warehouse",
      "Supplier",
      "Price list",
      "Item with price",
      "Mode of payment account",
    ],
  },
])(
  "keeps exactly the authorized master creators on $title, with empty fields",
  async ({ page, route, title, masters }) => {
    const user = userEvent.setup();
    const expectReads = open(page, route, {
      "write.admin.master": "enabled",
    });
    await expectNoSampleData(title, route === ROUTES.adminSettings);
    expect(
      screen.getAllByRole("button", { name: /^Create / }).map((button) => button.textContent),
    ).toEqual(masters.map((master) => `Create ${master}`));
    for (const master of masters) {
      const form = screen.getByRole("region", { name: master });
      await user.click(
        within(form).getByRole("button", { name: `Create ${master}` }),
      );
      const inputs = Array.from(form.querySelectorAll("input"));
      expect(inputs.length).toBeGreaterThan(0);
      expect(inputs.every((input) => input.value === "")).toBe(true);
    }
    if (route === ROUTES.adminClinical) {
      await waitFor(expectReads);
    } else {
      expectReads();
    }
  },
);
