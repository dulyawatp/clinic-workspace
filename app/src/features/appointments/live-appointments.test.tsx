import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import { Route, Routes } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";
import { useSession } from "../../app/SessionProvider";
import { server } from "../../test/msw/server";
import { renderWithFixtures, setViewport } from "../../test/render";
import { ReceptionHomePage } from "../reception/ReceptionHomePage";
import { LanguageToggle } from "../shell/LanguageToggle";
import { AppointmentPage } from "./AppointmentPage";
import { CalendarPage } from "./CalendarPage";
import { LiveAppointmentPage } from "./LiveAppointmentPage";
import { LiveAppointments } from "./LiveAppointments";

const NATIVE_BOOTSTRAP = "/api/method/clinic_ui.api.session.bootstrap";
const NATIVE_APPOINTMENTS =
  "/api/method/clinic_ui.api.appointments.synthetic_appointments";
const NATIVE_DETAIL = "/api/method/clinic_ui.api.appointments.view";

afterEach(() => {
  vi.unstubAllEnvs();
  vi.restoreAllMocks();
});

const row = {
  workspace_patient_id: "patient-ref",
  appointment_id: "appt-ref",
  appointment_date: "2026-11-20",
  appointment_time: "09:30:00",
  status: "Open",
};

const limitedRow = {
  appointment_id: row.appointment_id,
  appointment_date: row.appointment_date,
  appointment_time: row.appointment_time,
  status: row.status,
  patient_number: "HLC-PAT-2026-00001",
  patient_display_name: "ริน &lt;img src=x onerror=alert(1)&gt;",
};
const limitedDetail = {
  ...limitedRow,
  modified: "2026-11-20 09:00:00.000000",
  can_reschedule: false,
  can_checkin: false,
};

it.each([CalendarPage, ReceptionHomePage])(
  "shows live records without fixture availability or actions",
  async (Page) => {
    server.use(
      http.get("*/api/live/synthetic-appointments", () =>
        HttpResponse.json({ items: [row] }),
      ),
    );
    renderWithFixtures(<Page />, { role: "REC", sessionMode: "live" });
    const table = await screen.findByRole("table");
    for (const value of Object.values(row))
      expect(within(table).getByText(value)).toBeVisible();
    expect(
      screen.queryByRole("button", { name: /จอง|เช็กอิน|book|check.in/i }),
    ).toBeNull();
  },
);

it("shows empty state", async () => {
  server.use(
    http.get("*/api/live/synthetic-appointments", () =>
      HttpResponse.json({ items: [] }),
    ),
  );
  renderWithFixtures(<CalendarPage />, { role: "DOC", sessionMode: "live" });
  expect(await screen.findByText("ไม่มีรายการนัดหมายที่แสดงได้")).toBeVisible();
});

it.each([
  { ...row, appointment_date: "2026-02-30" },
  { ...row, appointment_time: "25:00" },
  { ...row, status: "<bad>" },
])("rejects malformed response", async (invalid) => {
  server.use(
    http.get("*/api/live/synthetic-appointments", () =>
      HttpResponse.json({ items: [row, invalid] }),
    ),
  );
  renderWithFixtures(<CalendarPage />, { role: "REC", sessionMode: "live" });
  expect(await screen.findByRole("alert")).toBeVisible();
  expect(screen.queryByText("patient-ref")).toBeNull();
});

function nativeSession() {
  return {
    mode: "live",
    sessionEpoch: "native-epoch-1",
    user: { id: "native|u1", displayName: "Native User", roles: ["REC"] },
    capabilities: { "read.appointment": "read_only" },
    csrfToken: "native-csrf-token",
  };
}

it("reads the native appointment method with no proxy fallback", async () => {
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  const proxy = vi.fn();
  server.use(
    http.get(NATIVE_BOOTSTRAP, () =>
      HttpResponse.json({ message: nativeSession() }),
    ),
    http.get(NATIVE_APPOINTMENTS, () =>
      HttpResponse.json({ message: { items: [row] } }),
    ),
    http.get("*/api/live/synthetic-appointments", () => {
      proxy();
      return HttpResponse.json({ items: [] });
    }),
  );

  renderWithFixtures(<CalendarPage />, { role: "REC", sessionMode: "live" });

  const table = await screen.findByRole("table");
  for (const value of Object.values(row))
    expect(within(table).getByText(value)).toBeVisible();
  expect(proxy).not.toHaveBeenCalled();
});

it("reconciles an expired session behind a pre-whitelist 403", async () => {
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  let appointmentRead = false;
  const proxy = vi.fn();
  server.use(
    http.get(NATIVE_BOOTSTRAP, () =>
      appointmentRead
        ? HttpResponse.json({}, { status: 401 })
        : HttpResponse.json({ message: nativeSession() }),
    ),
    http.get(NATIVE_APPOINTMENTS, () => {
      appointmentRead = true;
      return HttpResponse.json({}, { status: 403 });
    }),
    http.get("*/api/live/synthetic-appointments", () => {
      proxy();
      return HttpResponse.json({ items: [] });
    }),
  );

  renderWithFixtures(<CalendarPage />, { role: "REC", sessionMode: "live" });

  expect(
    await screen.findByRole("button", { name: /ลองใหม่|retry/i }),
  ).toBeVisible();
  expect(
    screen.queryByRole("heading", { name: "ไม่มีสิทธิ์เข้าถึงหน้านี้" }),
  ).toBeNull();
  expect(proxy).not.toHaveBeenCalled();
});

it("rejects a row with an unexpected native identifier field", async () => {
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  server.use(
    http.get(NATIVE_BOOTSTRAP, () =>
      HttpResponse.json({ message: nativeSession() }),
    ),
    http.get(NATIVE_APPOINTMENTS, () =>
      HttpResponse.json({
        message: { items: [{ ...row, native_patient_id: "native-1" }] },
      }),
    ),
  );

  renderWithFixtures(<CalendarPage />, { role: "REC", sessionMode: "live" });

  expect(await screen.findByRole("alert")).toBeVisible();
  expect(screen.queryByText("native-1")).toBeNull();
  expect(screen.queryByRole("table")).toBeNull();
});

it("accepts native identifier values in the canonical fields", async () => {
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  server.use(
    http.get(NATIVE_BOOTSTRAP, () =>
      HttpResponse.json({ message: nativeSession() }),
    ),
    http.get(NATIVE_APPOINTMENTS, () =>
      HttpResponse.json({
        message: {
          items: [
            {
              workspace_patient_id: "patient-native",
              appointment_id: "appt-native",
              appointment_date: "2026-11-20",
              appointment_time: "09:30:00",
              status: "Open",
            },
          ],
        },
      }),
    ),
  );

  renderWithFixtures(<CalendarPage />, { role: "REC", sessionMode: "live" });

  const table = await screen.findByRole("table");
  for (const value of [
    "appt-native",
    "patient-native",
    "2026-11-20",
    "09:30:00",
    "Open",
  ])
    expect(within(table).getByText(value)).toBeVisible();
});

it("shows localized name and number as text on a native read-only list and detail", async () => {
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  setViewport(390);
  const session = nativeSession();
  const view = vi.fn();
  server.use(
    http.get(NATIVE_BOOTSTRAP, () => HttpResponse.json({ message: {
      ...session,
      capabilities: {
        ...session.capabilities,
        "write.appointment.checkin": "enabled",
        "write.appointment.reschedule": "enabled",
        "write.appointment.cancel": "enabled",
        "write.appointment.no_show": "enabled",
        "write.appointment.book": "enabled",
      },
    } })),
    http.get(NATIVE_APPOINTMENTS, () => HttpResponse.json({ message: { projection: "reception_read_only", items: [limitedRow] } })),
    http.get(NATIVE_DETAIL, () => {
      view();
      return HttpResponse.json({ message: limitedDetail });
    }),
  );
  const { container } = renderWithFixtures(<>
    <LanguageToggle />
    <Routes>
      <Route path="/clinic/appointments" element={<CalendarPage />} />
      <Route path="/clinic/appointments/:id" element={<AppointmentPage />} />
    </Routes>
  </>, { path: "/clinic/appointments" });

  const table = await screen.findByRole("table");
  expect(within(table).getByRole("columnheader", { name: "ชื่อผู้ป่วย" })).toBeInTheDocument();
  expect(within(table).getByRole("columnheader", { name: "หมายเลขผู้ป่วย" })).toBeInTheDocument();
  expect(within(table).getByText(limitedRow.patient_display_name))
    .toHaveAttribute("data-label", "ชื่อผู้ป่วย");
  expect(within(table).getByText(limitedRow.patient_number))
    .toHaveAttribute("data-label", "หมายเลขผู้ป่วย");
  expect(within(table).queryByRole("button")).not.toBeInTheDocument();
  expect(within(table).getAllByRole("link")).toHaveLength(1);
  expect(view).not.toHaveBeenCalled();

  fireEvent.click(screen.getByRole("button", { name: "EN" }));
  expect(within(table).getByRole("columnheader", { name: "Patient name" })).toBeInTheDocument();
  expect(within(table).getByRole("columnheader", { name: "Patient number" })).toBeInTheDocument();
  fireEvent.click(within(table).getByRole("link", { name: row.appointment_id }));
  const detail = await screen.findByRole("region", { name: "Appointment details" });
  expect(within(detail).getByText("Patient name")).toBeInTheDocument();
  expect(within(detail).getByText("Patient number")).toBeInTheDocument();
  expect(within(detail).getByText(limitedRow.patient_display_name)).toBeVisible();
  expect(within(detail).getByText(limitedRow.patient_number)).toBeVisible();
  expect(within(detail).getByText(row.appointment_date)).toBeVisible();
  expect(within(detail).queryByText(limitedDetail.modified)).not.toBeInTheDocument();
  expect(within(detail).queryByText(row.workspace_patient_id)).not.toBeInTheDocument();
  expect(within(detail).queryByRole("button")).not.toBeInTheDocument();
  expect(within(detail).queryByRole("link")).not.toBeInTheDocument();
  expect(container.querySelector("img, form, [onerror]")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "TH" }));
  expect(within(detail).getByText("ชื่อผู้ป่วย")).toBeInTheDocument();
  expect(within(detail).getByText("หมายเลขผู้ป่วย")).toBeInTheDocument();
});

it.each([
  { projection: "reception_read_only", items: [], phone: "extra" },
  { projection: "reception_read_only", items: [limitedRow], phone: "extra" },
  { projection: "unknown", items: [] },
  { projection: "unknown", items: [row] },
  { projection: "reception_read_only", items: [row] },
  { projection: "reception_read_only", items: [{ ...limitedRow, ...row }] },
  { projection: "reception_read_only", items: [{ ...limitedRow, phone: "extra" }] },
  { projection: "reception_read_only", items: [{ ...limitedRow, patient_number: "not-a-number" }] },
  { projection: "reception_read_only", items: [{ ...limitedRow, patient_display_name: undefined }] },
  { projection: "reception_read_only", items: [{ ...limitedRow, can_checkin: true }] },
  { projection: "reception_read_only", items: [limitedDetail] },
  { projection: "reception_read_only", items: [row, { ...limitedRow, appointment_id: "another-appointment" }] },
  { projection: "reception_read_only", items: [limitedRow, limitedRow] },
  { items: [limitedRow] },
])("rejects invalid or mixed native list data", async (message) => {
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  server.use(
    http.get(NATIVE_BOOTSTRAP, () => HttpResponse.json({ message: nativeSession() })),
    http.get(NATIVE_APPOINTMENTS, () => HttpResponse.json({ message })),
  );
  renderWithFixtures(<CalendarPage />);
  expect(await screen.findByRole("alert")).toBeVisible();
  expect(screen.queryByRole("table")).not.toBeInTheDocument();
});

it.each([
  { projection: "reception_read_only", items: [] },
  { items: [], metadata: "legacy" },
])("accepts empty native lists under their respective contracts", async (message) => {
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  server.use(
    http.get(NATIVE_BOOTSTRAP, () => HttpResponse.json({ message: nativeSession() })),
    http.get(NATIVE_APPOINTMENTS, () => HttpResponse.json({ message })),
  );
  renderWithFixtures(<CalendarPage />);
  expect(await screen.findByText("ไม่มีรายการนัดหมายที่แสดงได้")).toBeVisible();
});

it.each([
  { items: [] },
  { items: [row] },
  { items: [limitedRow] },
])("rejects marked proxy lists", async ({ items }) => {
  server.use(
    http.get("*/api/live/synthetic-appointments", () =>
      HttpResponse.json({ projection: "reception_read_only", items }),
    ),
  );
  renderWithFixtures(<CalendarPage />, { role: "REC", sessionMode: "live" });
  expect(await screen.findByRole("alert")).toBeVisible();
});

it("does not accept limited rows from the legacy proxy", async () => {
  server.use(
    http.get("*/api/live/synthetic-appointments", () =>
      HttpResponse.json({ items: [limitedRow] }),
    ),
  );
  renderWithFixtures(<CalendarPage />, { role: "REC", sessionMode: "live" });
  expect(await screen.findByRole("alert")).toBeVisible();
  expect(screen.queryByRole("table")).not.toBeInTheDocument();
});

function ScopedAppointmentReads() {
  const { status, refresh, openWorkspaceChooser, chooseWorkspace } = useSession();
  if (status === "workspace")
    return <button type="button" onClick={() => void chooseWorkspace("DOC")}>Choose Doctor</button>;
  if (status !== "authenticated") return null;
  return <>
    <button type="button" onClick={() => void refresh()}>Refresh session</button>
    <button type="button" onClick={() => void openWorkspaceChooser()}>Switch workspace</button>
    <LiveAppointments />
    <LiveAppointmentPage id={row.appointment_id} />
  </>;
}

it.each(["workspace", "epoch"] as const)("discards late list and detail after a change in %s", async (change) => {
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  sessionStorage.clear();
  const session = nativeSession();
  let epoch = session.sessionEpoch;
  server.use(http.get(NATIVE_BOOTSTRAP, ({ request }) => {
    const scope = new URL(request.url).searchParams.get("workspace");
    return HttpResponse.json({
      message: {
        ...session,
        sessionEpoch: epoch,
        user: { ...session.user, roles: [scope ?? "REC"] },
        eligibleWorkspaces: ["REC", "DOC"],
      },
    });
  }));

  let release!: () => void;
  const pending = new Promise<void>((resolve) => { release = resolve; });
  const deferred: AbortSignal[] = [];
  const fetch = globalThis.fetch;
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const path = String(input).split("?")[0];
    if (path !== NATIVE_APPOINTMENTS && path !== NATIVE_DETAIL) return fetch(input, init);
    const headers = new Headers(init?.headers);
    const first = headers.get("X-Clinic-Workspace") === "REC" &&
      headers.get("X-Clinic-Session-Epoch") === session.sessionEpoch;
    const isList = path === NATIVE_APPOINTMENTS;
    if (first) {
      // Ignore cancellation at fetch level so both obsolete responses really resolve.
      if (!init?.signal) throw new Error("Expected appointment request signal");
      deferred.push(init.signal);
      await pending;
      return Response.json({ message: isList ? { projection: "reception_read_only", items: [limitedRow] } : limitedDetail });
    }
    const current = { ...row, workspace_patient_id: "Current workspace patient ref" };
    return Response.json({ message: isList
      ? { items: [current] }
      : { ...current, modified: limitedDetail.modified, can_reschedule: false, can_checkin: false }
    });
  });

  renderWithFixtures(<ScopedAppointmentReads />);
  await waitFor(() => expect(deferred).toHaveLength(2));
  if (change === "workspace") {
    fireEvent.click(screen.getByRole("button", { name: "Switch workspace" }));
    fireEvent.click(await screen.findByRole("button", { name: "Choose Doctor" }));
  } else {
    epoch = "native-epoch-2";
    fireEvent.click(screen.getByRole("button", { name: "Refresh session" }));
  }
  await waitFor(() => expect(screen.getAllByText("Current workspace patient ref")).toHaveLength(2));
  expect(deferred.every((signal) => signal.aborted)).toBe(true);
  await act(async () => release());
  expect(screen.getAllByText("Current workspace patient ref")).toHaveLength(2);
  expect(screen.queryByText(limitedRow.patient_display_name)).not.toBeInTheDocument();
  expect(screen.queryByText(limitedRow.patient_number)).not.toBeInTheDocument();
});
