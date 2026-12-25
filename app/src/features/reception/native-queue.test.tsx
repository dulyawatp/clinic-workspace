import {
  act,
  fireEvent,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { HttpResponse, http } from "msw";
import { afterEach, expect, it, vi } from "vitest";
import { appRoutes } from "../../app/router";
import { ROUTES } from "../../app/routes";
import { useSession } from "../../app/SessionProvider";
import { server } from "../../test/msw/server";
import {
  renderWithDataRouter,
  renderWithFixtures,
  setViewport,
} from "../../test/render";
import { LanguageToggle } from "../shell/LanguageToggle";
import { QueuePage } from "./QueuePage";

const bootstrap = "/api/method/clinic_ui.api.session.bootstrap";
const appointments =
  "/api/method/clinic_ui.api.appointments.synthetic_appointments";
const clinicDate = "2026-11-26";
const row = {
  appointment_id: "APPT-26",
  appointment_date: clinicDate,
  appointment_time: "09:15:30",
  status: "Checked In",
};
const limitedRow = {
  ...row,
  patient_number: "HLC-PAT-2026-01234",
  patient_display_name: "ณิชา ทดสอบ",
};
const busyQueue = Array.from({ length: 201 }, (_, i) => ({
  ...row,
  appointment_id: `APPT-BUSY-${i}`,
}));
const session = {
  mode: "live",
  sessionEpoch: "native-epoch-1",
  user: { id: "native|rec", displayName: "Native Reception", roles: ["REC"] },
  capabilities: {
    "read.appointment": "read_only",
    "write.appointment.book": "enabled",
    "write.appointment.checkin": "enabled",
  },
  csrfToken: "native-csrf-token",
};

function envelope(items: unknown[]) {
  return { projection: "reception_queue", clinic_date: clinicDate, items };
}

function serveQueue(message: unknown, status = 200) {
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  const requests = vi.fn();
  server.use(
    http.get(bootstrap, () => HttpResponse.json({ message: session })),
    http.all(appointments, ({ request }) => {
      requests(
        request.method,
        new URL(request.url).search,
        request.headers.get("X-Clinic-Workspace"),
        request.headers.get("X-Clinic-Session-Epoch"),
      );
      return HttpResponse.json({ message }, { status });
    }),
  );
  return requests;
}

afterEach(() => {
  sessionStorage.clear();
  vi.unstubAllEnvs();
  vi.restoreAllMocks();
});

it.each([
  { label: "full", item: row, columns: 3 },
  { label: "limited", item: limitedRow, columns: 5 },
])(
  "shows only qualified $label fields on the direct native route",
  async ({ item, columns }) => {
    const requests = serveQueue(envelope([item]));
    const fetch = vi.spyOn(globalThis, "fetch");
    setViewport(390);
    renderWithDataRouter(appRoutes, { initialEntries: [ROUTES.queue] });

    const table = await screen.findByRole("table");
    expect(screen.getByText(new RegExp(clinicDate))).toBeVisible();
    for (const value of [row.appointment_id, row.appointment_time, row.status])
      expect(within(table).getByText(value)).toBeVisible();
    const headers = within(table).getAllByRole("columnheader");
    expect(headers).toHaveLength(columns);
    expect(headers[0]).toHaveTextContent("เวลานัดหมาย");
    expect(
      within(table)
        .getAllByRole("cell")
        .map((cell) => cell.getAttribute("data-label")),
    ).toEqual(headers.map((header) => header.textContent));
    for (const value of [
      limitedRow.patient_display_name,
      limitedRow.patient_number,
    ]) {
      if (columns === 5) expect(within(table).getByText(value)).toBeVisible();
      else expect(within(table).queryByText(value)).not.toBeInTheDocument();
    }
    expect(within(table).queryByRole("link")).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", {
        name: /walk.in|check.in|book|ไม่มีนัด|รับเข้าตรวจ|จอง/i,
      }),
    ).not.toBeInTheDocument();
    expect(screen.queryByText(/sample fixture data|ข้อมูลตัวอย่าง/i)).toBeNull();
    expect(requests).toHaveBeenCalledExactlyOnceWith(
      "GET",
      "?projection=reception_queue",
      "REC",
      session.sessionEpoch,
    );
    expect(
      fetch.mock.calls.every(([input]) => {
        const { pathname } = new URL(String(input), window.location.origin);
        return (
          !pathname.startsWith("/api/") || pathname.startsWith("/api/method/")
        );
      }),
    ).toBe(true);
  },
);

it("keeps the patient-number column aligned when a limited queue row has no number", async () => {
  serveQueue(envelope([
    limitedRow,
    {
      ...limitedRow,
      appointment_id: "APPT-27",
      appointment_time: "10:15:30",
      patient_display_name: "ริน ทดสอบ",
      patient_number: null,
    },
  ]));
  renderWithDataRouter(appRoutes, { initialEntries: [ROUTES.queue] });

  const table = within(await screen.findByRole("table"));
  expect(table.getByText(limitedRow.patient_number)).toBeVisible();
  const unnumbered = table.getByRole("row", { name: /ริน ทดสอบ.*APPT-27/ });
  const cells = within(unnumbered).getAllByRole("cell");
  expect(cells.map((cell) => cell.getAttribute("data-label")))
    .toEqual(table.getAllByRole("columnheader").map((header) => header.textContent));
  expect(cells.map((cell) => cell.textContent))
    .toEqual(["10:15:30", "ริน ทดสอบ", "", "APPT-27", "Checked In"]);
  expect(within(unnumbered).queryByRole("link")).not.toBeInTheDocument();
});

it("shows a marked empty queue with the server date, not an error", async () => {
  serveQueue(envelope([]));
  renderWithFixtures(
    <>
      <LanguageToggle />
      <QueuePage />
    </>,
    { path: ROUTES.queue },
  );
  fireEvent.click(screen.getByRole("button", { name: "EN" }));
  expect(
    await screen.findByText("No appointments to show for this clinic date."),
  ).toBeVisible();
  expect(screen.getByText(`Clinic date: ${clinicDate}`)).toBeVisible();
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  expect(screen.queryByRole("table")).not.toBeInTheDocument();
});

it("renders every appointment in a native queue beyond 200 rows", async () => {
  serveQueue(envelope(busyQueue));
  renderWithFixtures(<QueuePage />, { path: ROUTES.queue });

  const table = within(await screen.findByRole("table"));
  expect(table.getAllByText(/^APPT-BUSY-/).map((cell) => cell.textContent))
    .toEqual(busyQueue.map((item) => item.appointment_id));
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});

it.each([
  ["unmarked", { items: [] }],
  ["wrong projection", { ...envelope([]), projection: "reception_read_only" }],
  ["extra envelope field", { ...envelope([]), total: 0 }],
  ["impossible clinic date", { ...envelope([]), clinic_date: "2026-02-29" }],
  [
    "malformed clinic date",
    { ...envelope([]), clinic_date: `${clinicDate}\n` },
  ],
  [
    "different row date",
    envelope([{ ...row, appointment_date: "2026-11-25" }]),
  ],
  ["duplicate appointment", envelope([row, row])],
  [
    "mixed cohorts",
    envelope([limitedRow, { ...row, appointment_id: "APPT-27" }]),
  ],
  ["name without number", envelope([{ ...row, patient_display_name: "Name" }])],
  ["number without name", envelope([{ ...row, patient_number: "PT-789" }])],
  [
    "invalid number",
    envelope([{ ...limitedRow, patient_number: "no-digits" }]),
  ],
  [
    "masked name",
    envelope([{ ...limitedRow, patient_display_name: "XXXXXXXX" }]),
  ],
  ["profile reference", envelope([{ ...row, workspace_patient_id: "hidden" }])],
  ["unverified action", envelope([{ ...row, can_checkin: true }])],
  ["invalid time", envelope([{ ...row, appointment_time: "25:05" }])],
  ["invalid status", envelope([{ ...row, status: "Open\n" }])],
  ["overlong ID", envelope([{ ...row, appointment_id: "X".repeat(141) }])],
  [
    "invalid row after 201 valid rows",
    envelope([...busyQueue, { ...row, can_checkin: true }]),
  ],
  ["duplicate ID after 201 valid rows", envelope([...busyQueue, busyQueue[0]])],
])("fails closed for %s", async (_label, message) => {
  const requests = serveQueue(message);
  renderWithFixtures(<QueuePage />, { path: ROUTES.queue });
  expect(await screen.findByRole("alert")).toBeVisible();
  expect(requests).toHaveBeenCalledOnce();
  expect(screen.queryByRole("table")).not.toBeInTheDocument();
  expect(screen.queryByText(row.appointment_id)).not.toBeInTheDocument();
  expect(screen.queryByText(/^APPT-BUSY-/)).not.toBeInTheDocument();
});

it("treats a missing endpoint as unavailable, not empty", async () => {
  const requests = serveQueue(null, 404);
  renderWithFixtures(<QueuePage />, { path: ROUTES.queue });
  expect(await screen.findByRole("alert")).toBeVisible();
  expect(requests).toHaveBeenCalledOnce();
  expect(screen.queryByRole("table")).not.toBeInTheDocument();
  expect(screen.queryByText(new RegExp(clinicDate))).not.toBeInTheDocument();
});

function SessionControls() {
  const { status, session, refresh, openWorkspaceChooser, chooseWorkspace } =
    useSession();
  if (status === "workspace")
    return (
      <button type="button" onClick={() => void chooseWorkspace("DOC")}>
        Choose Doctor
      </button>
    );
  if (status !== "authenticated") return null;
  return (
    <>
      <output>{session?.user.roles[0]}</output>
      <button type="button" onClick={() => void refresh()}>
        Refresh session
      </button>
      <button type="button" onClick={() => void openWorkspaceChooser()}>
        Switch workspace
      </button>
      <QueuePage />
    </>
  );
}

it.each(["epoch", "workspace"] as const)(
  "cancels and discards a late queue response after %s changes",
  async (change) => {
    vi.stubEnv("VITE_CLINIC_NATIVE", "1");
    let epoch = session.sessionEpoch;
    server.use(
      http.get(bootstrap, ({ request }) => {
        const scope = new URL(request.url).searchParams.get("workspace");
        return HttpResponse.json({
          message: {
            ...session,
            sessionEpoch: epoch,
            user: { ...session.user, roles: [scope ?? "REC"] },
            eligibleWorkspaces: ["REC", "DOC"],
          },
        });
      }),
    );
    let release!: () => void;
    const pending = new Promise<void>((resolve) => {
      release = resolve;
    });
    const requests: { workspace: string | null; signal: AbortSignal }[] = [];
    const fetch = globalThis.fetch;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      if (String(input).split("?")[0] !== appointments)
        return fetch(input, init);
      const headers = new Headers(init?.headers);
      if (!init?.signal) throw new Error("Expected a request signal");
      requests.push({
        workspace: headers.get("X-Clinic-Workspace"),
        signal: init.signal,
      });
      if (headers.get("X-Clinic-Session-Epoch") === session.sessionEpoch) {
        // Ignore fetch cancellation so the old response really resolves late.
        await pending;
        return Response.json({ message: envelope([limitedRow]) });
      }
      return Response.json({
        message: envelope([{ ...row, appointment_id: "CURRENT-APPT" }]),
      });
    });
    renderWithFixtures(<SessionControls />, { path: ROUTES.queue });
    await waitFor(() => expect(requests).toHaveLength(1));
    if (change === "workspace") {
      fireEvent.click(screen.getByRole("button", { name: "Switch workspace" }));
      fireEvent.click(
        await screen.findByRole("button", { name: "Choose Doctor" }),
      );
      expect(await screen.findByText("DOC")).toBeVisible();
    } else {
      epoch = "native-epoch-2";
      fireEvent.click(screen.getByRole("button", { name: "Refresh session" }));
      expect(await screen.findByText("CURRENT-APPT")).toBeVisible();
    }
    expect(requests[0]?.signal.aborted).toBe(true);
    await act(async () => release());
    expect(requests.every(({ workspace }) => workspace === "REC")).toBe(true);
    expect(
      screen.queryByText(limitedRow.patient_display_name),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByText(limitedRow.patient_number),
    ).not.toBeInTheDocument();
    if (change === "workspace") expect(screen.queryByRole("table")).toBeNull();
    else expect(screen.getByText("CURRENT-APPT")).toBeVisible();
  },
);
