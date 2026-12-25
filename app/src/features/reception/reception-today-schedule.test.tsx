import { useQueryClient } from "@tanstack/react-query";
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import { afterEach, expect, it, vi } from "vitest";
import { RequireSession } from "../../app/guards";
import { appRoutes } from "../../app/router";
import { ROUTES } from "../../app/routes";
import { useSession } from "../../app/SessionProvider";
import { storeLocale } from "../../i18n/locale-storage";
import { server } from "../../test/msw/server";
import { renderWithDataRouter, renderWithFixtures } from "../../test/render";
import { CapabilityProvider } from "../shell/CapabilityProvider";
import { LanguageToggle } from "../shell/LanguageToggle";
import { ReceptionHomePage } from "./ReceptionHomePage";
import { ReceptionTodaySchedule } from "./ReceptionTodaySchedule";

const bootstrap = "/api/method/clinic_ui.api.session.bootstrap";
const appointments =
  "/api/method/clinic_ui.api.appointments.synthetic_appointments";
const date = "2026-12-04";
const nextDate = "2026-12-05";
const title = "Today’s schedule";
const empty = "No appointments today.";
const session = {
  mode: "live",
  sessionEpoch: "schedule-epoch",
  user: { id: "native|rec", displayName: "Reception", roles: ["REC"] },
  capabilities: { "read.appointment": "read_only" },
  csrfToken: "native-csrf-token",
};

function row(id: string, time: string, clinicDate = date) {
  return {
    appointment_id: id,
    appointment_date: clinicDate,
    appointment_time: time,
    status: "Scheduled",
  };
}

const busySchedule = Array.from({ length: 201 }, (_, i) =>
  row(`APPT-BUSY-${String(i).padStart(3, "0")}`, "09:05"),
);

function envelope(items: unknown[], clinicDate = date) {
  return { projection: "reception_queue", clinic_date: clinicDate, items };
}

function serve(
  respond: () => Response | Promise<Response>,
  bootstrapMessage: () => object = () => session,
) {
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  const requests = vi.fn();
  server.use(
    http.get(bootstrap, () => HttpResponse.json({ message: bootstrapMessage() })),
    http.all(appointments, ({ request }) => {
      requests(
        request.method,
        new URL(request.url).search,
        request.headers.get("X-Clinic-Workspace"),
      );
      return respond();
    }),
  );
  return requests;
}

function renderSchedule() {
  renderWithFixtures(
    <>
      <LanguageToggle />
      <RequireSession>
        <ReceptionTodaySchedule />
      </RequireSession>
    </>,
    { path: ROUTES.reception },
  );
  fireEvent.click(screen.getByRole("button", { name: "EN" }));
}

function releaseGate() {
  let release!: () => void;
  const wait = new Promise<void>((resolve) => {
    release = resolve;
  });
  return { release, wait };
}

afterEach(() => {
  sessionStorage.clear();
  vi.unstubAllEnvs();
  vi.restoreAllMocks();
});

it.each([false, true])(
  "orders exact starts on the shared clinic-day axis (limited identity: %s)",
  async (limited) => {
    const records = [
      row("APPT-D", "09:15:30"),
      row("APPT-C", "09:15:00"),
      row("APPT-B", "09:15"),
      row("APPT-A", "09:05"),
      row("APPT-E", "11:00"),
    ].map((item, index) =>
      limited
        ? {
            ...item,
            patient_number: `HLC-PAT-2026-0123${index}`,
            patient_display_name: "Authorized Name",
          }
        : item,
    );
    const requests = serve(() =>
      HttpResponse.json({ message: envelope(records) }),
    );
    const fetch = vi.spyOn(globalThis, "fetch");
    renderSchedule();

    const schedule = within(await screen.findByRole("region", { name: title }));
    await schedule.findByText("APPT-E");
    expect(schedule.getByText(`Clinic date: ${date}`)).toBeVisible();
    const entries = schedule.getByRole("list", { name: "Appointments" });
    const list = within(entries);
    expect(list.getAllByRole("link").map((link) => link.getAttribute("href")))
      .toEqual(["A", "B", "C", "D", "E"].map((id) => ROUTES.appointment(`APPT-${id}`)));
    expect(list.getByText("09:15")).toHaveAttribute("datetime", "09:15");
    expect(list.getByText("09:15:30")).toHaveAttribute("datetime", "09:15:30");
    expect(list.getAllByText("09:15")).toHaveLength(1);
    expect(list.getByText("10:00")).toBeInTheDocument();
    expect(list.queryByText("09:15:00")).not.toBeInTheDocument();
    expect(list.queryAllByText("Authorized Name")).toHaveLength(limited ? 5 : 0);
    expect(list.queryAllByText(/HLC-PAT-2026/)).toHaveLength(limited ? 5 : 0);
    expect(list.queryByText(/duration|free slot|arrived/i)).not.toBeInTheDocument();
    expect(list.queryByRole("button")).not.toBeInTheDocument();
    expect(list.queryByRole("img")).not.toBeInTheDocument();
    expect(requests).toHaveBeenCalledExactlyOnceWith(
      "GET", "?projection=reception_queue", "REC",
    );
    expect(fetch.mock.calls.map(([input]) => String(input).split("?")[0]))
      .toEqual([bootstrap, appointments]);
  },
);

it("keeps numbered and unnumbered patients linked to their appointments", async () => {
  serve(() => HttpResponse.json({ message: envelope([
    {
      ...row("APPT-A", "09:05"),
      patient_number: "HLC-PAT-2026-01234",
      patient_display_name: "Numbered Patient",
    },
    {
      ...row("APPT-B", "09:15"),
      patient_number: null,
      patient_display_name: "Unnumbered Patient",
    },
  ]) }));
  renderSchedule();

  const numbered = await screen.findByRole("link", { name: /Numbered Patient.*APPT-A/i });
  expect(numbered).toHaveTextContent("HLC-PAT-2026-01234");
  expect(numbered).toHaveAttribute("href", ROUTES.appointment("APPT-A"));
  const unnumbered = screen.getByRole("link", { name: /Unnumbered Patient.*APPT-B/i });
  expect(unnumbered).toHaveTextContent(/^Unnumbered PatientAPPT-B$/);
  expect(unnumbered).toHaveAttribute("href", ROUTES.appointment("APPT-B"));
  expect(screen.getByText("09:15")).toHaveAttribute("datetime", "09:15");
});

it("hides the previous day during manual refresh and displays only the confirmed new date", async () => {
  let next = false;
  const gate = releaseGate();
  serve(async () => {
    if (!next)
      return HttpResponse.json({ message: envelope([row("OLD-DAY", "09:05")]) });
    await gate.wait;
    return HttpResponse.json({
      message: envelope([row("NEW-DAY", "10:35", nextDate)], nextDate),
    });
  });
  renderSchedule();
  expect(await screen.findByText("OLD-DAY")).toBeVisible();
  next = true;
  fireEvent.click(screen.getByRole("button", { name: "Refresh schedule" }));
  expect(screen.queryByText("OLD-DAY")).not.toBeInTheDocument();
  expect(screen.queryByText(`Clinic date: ${date}`)).not.toBeInTheDocument();
  gate.release();
  expect(await screen.findByText("NEW-DAY")).toBeVisible();
  expect(screen.getByText(`Clinic date: ${nextDate}`)).toBeVisible();
});

function SessionControls() {
  const { refresh } = useSession();
  return <button type="button" onClick={() => void refresh()}>Refresh session</button>;
}

it("aborts an old session’s day request and never restores its late response", async () => {
  let current = session;
  serve(() => HttpResponse.error(), () => current);
  const gate = releaseGate();
  const fetch = globalThis.fetch;
  const signals: AbortSignal[] = [];
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    if (String(input).split("?")[0] !== appointments) return fetch(input, init);
    if (!init?.signal) throw new Error("Expected scoped fetch signal");
    signals.push(init.signal);
    if (new Headers(init.headers).get("X-Clinic-Session-Epoch") === session.sessionEpoch) {
      await gate.wait;
      return Response.json({ message: envelope([row("PRIOR-SESSION", "09:05")]) });
    }
    return Response.json({
      message: envelope([row("CURRENT-SESSION", "10:35", nextDate)], nextDate),
    });
  });
  renderWithFixtures(
    <RequireSession>
      <SessionControls />
      <ReceptionTodaySchedule />
    </RequireSession>,
    { path: ROUTES.reception },
  );
  await waitFor(() => expect(signals).toHaveLength(1));
  current = { ...session, sessionEpoch: "new-epoch", user: { ...session.user, id: "other-rec" } };
  fireEvent.click(screen.getByRole("button", { name: "Refresh session" }));
  expect(await screen.findByText("CURRENT-SESSION")).toBeVisible();
  expect(signals[0]?.aborted).toBe(true);
  await act(async () => gate.release());
  expect(screen.queryByText("PRIOR-SESSION")).not.toBeInTheDocument();
  expect(screen.getByText(new RegExp(nextDate))).toBeVisible();
});

it("reserves the empty state for a valid zero with the confirmed clinic date", async () => {
  serve(() => HttpResponse.json({ message: envelope([]) }));
  renderSchedule();
  expect(await screen.findByText(empty)).toBeVisible();
  expect(screen.getByText(`Clinic date: ${date}`)).toBeVisible();
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});

it("renders every appointment in a native schedule beyond 200 rows", async () => {
  serve(() => HttpResponse.json({ message: envelope(busySchedule) }));
  renderSchedule();

  const schedule = within(await screen.findByRole("region", { name: title }));
  const entries = await schedule.findByRole("list", { name: "Appointments" });
  expect(within(entries).getAllByRole("link").map((link) => link.getAttribute("href")))
    .toEqual(busySchedule.map((item) => ROUTES.appointment(item.appointment_id)));
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});

it.each([
  ["expired", () => HttpResponse.json({}, { status: 401 }), /expired/],
  ["denied", () => HttpResponse.json({}, { status: 403 }), /permission/],
  ["malformed", () => HttpResponse.json({ message: { items: [] } }), /unavailable/],
  ["invalid row after 201 valid rows", () => HttpResponse.json({
    message: envelope([...busySchedule, row("APPT-WRONG-DAY", "09:05", nextDate)]),
  }), /unavailable/],
  ["duplicate ID after 201 valid rows", () => HttpResponse.json({
    message: envelope([...busySchedule, busySchedule[0]]),
  }), /unavailable/],
  ["network", () => HttpResponse.error(), /unavailable/],
] as const)("fails closed instead of presenting %s as empty", async (_kind, respond, error) => {
  const requests = serve(respond);
  renderSchedule();
  expect(
    _kind === "denied"
      ? await screen.findByRole("region", { name: error })
      : await screen.findByRole("alert"),
  ).toHaveTextContent(error);
  expect(screen.queryByText(empty)).not.toBeInTheDocument();
  expect(screen.queryByText(`Clinic date: ${date}`)).not.toBeInTheDocument();
  expect(screen.queryByRole("list", { name: "Appointments" })).not.toBeInTheDocument();
  expect(screen.queryByText(/^APPT-BUSY-/)).not.toBeInTheDocument();
  expect(requests).toHaveBeenCalledExactlyOnceWith("GET", "?projection=reception_queue", "REC");
});

function renderHome(path: string = ROUTES.reception) {
  storeLocale("en");
  return renderWithDataRouter(appRoutes, { initialEntries: [path] });
}

it.each([true, false])(
  "keeps focused booking off the clinical lists even when booking permission is %s",
  async (enabled) => {
    const requests = serve(() => HttpResponse.json({ message: envelope([]) }), () => ({
      ...session,
      capabilities: {
        ...session.capabilities,
        "write.appointment.book": enabled ? "enabled" : "denied",
      },
    }));
    const fetch = vi.spyOn(globalThis, "fetch");
    renderHome(`${ROUTES.reception}?book=1`);
    await screen.findByRole("heading", { name: "Book an appointment", level: 2 });
    const search = screen.queryByRole("searchbox", { name: "Search patients" });
    if (enabled) expect(search).toBeVisible();
    else expect(search).not.toBeInTheDocument();
    expect(requests).not.toHaveBeenCalled();
    expect(fetch.mock.calls.some(([input]) => String(input).includes(appointments))).toBe(false);

    fireEvent.click(screen.getByRole("link", { name: title }));
    expect(await screen.findByText(empty)).toBeVisible();
    expect(screen.queryByRole("searchbox", { name: "Search patients" })).not.toBeInTheDocument();
    expect(requests).toHaveBeenCalledExactlyOnceWith("GET", "?projection=reception_queue", "REC");
  },
);

it("does not open focused booking for a non-Reception workspace", async () => {
  const requests = serve(() => HttpResponse.error(), () => ({
    ...session,
    user: { ...session.user, roles: ["DOC"] },
    capabilities: { "write.appointment.book": "enabled" },
  }));
  renderHome(`${ROUTES.reception}?book=1`);
  expect(await screen.findByText("Permission denied")).toBeVisible();
  expect(screen.queryByRole("heading", { name: "Book an appointment" })).not.toBeInTheDocument();
  expect(requests).not.toHaveBeenCalled();
});

it.each([false, true])(
  "puts arrivals then schedule before booking without changing Add Patient (enabled: %s)",
  async (registration) => {
    const requests = serve(
      () => HttpResponse.json({ message: envelope([row("SCHEDULED-ONLY", "09:05")]) }),
      () => ({
        ...session,
        capabilities: {
          ...session.capabilities,
          "write.appointment.book": "enabled",
          ...(registration ? { "write.patient.register": "enabled" } : {}),
        },
      }),
    );
    renderHome();
    const arrivals = await screen.findByRole("region", { name: "Today’s arrivals" });
    const schedule = await screen.findByRole("region", { name: title });
    const booking = await screen.findByRole("button", { name: "Start booking" });
    await within(schedule).findByText("Scheduled");
    expect(arrivals.compareDocumentPosition(schedule) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(schedule.compareDocumentPosition(booking) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(within(arrivals).getByRole("link", { name: "Open full queue" }))
      .toHaveAttribute("href", ROUTES.queue);
    expect(within(arrivals).queryByText(/\d|arrived/i)).not.toBeInTheDocument();
    expect(within(schedule).queryByText(/^Arrived$/i)).not.toBeInTheDocument();
    expect(within(schedule).getByRole("link", { name: "All appointments" }))
      .toHaveAttribute("href", ROUTES.appointments);
    const add = screen.queryByRole("link", { name: "Add patient" });
    if (registration) expect(add).toHaveAttribute("href", ROUTES.patientNew);
    else expect(add).not.toBeInTheDocument();
    expect(requests).toHaveBeenCalledExactlyOnceWith("GET", "?projection=reception_queue", "REC");
  },
);

it("hands an appointment ID only to the existing detail page and honors its server denial", async () => {
  const requests = serve(() => HttpResponse.json({
    message: envelope([{
      ...row("APPT-DETAIL", "09:05"),
      patient_number: "HLC-PAT-2026-01234",
      patient_display_name: "Authorized at Schedule",
    }]),
  }));
  const detail = vi.fn();
  server.use(http.all("/api/method/clinic_ui.api.appointments.view", ({ request }) => {
    detail(request.method, new URL(request.url).searchParams.toString());
    return HttpResponse.json({ message: {} }, { status: 403 });
  }));
  const fetch = vi.spyOn(globalThis, "fetch");
  const { router } = renderHome();
  const schedule = within(await screen.findByRole("region", { name: title }));
  const link = await schedule.findByRole("link", { name: /APPT-DETAIL/ });
  expect(detail).not.toHaveBeenCalled();
  expect(link).toHaveAttribute("href", ROUTES.appointment("APPT-DETAIL"));
  fireEvent.click(link);
  await screen.findByText("Your account does not have permission for this action.");
  expect(router.state.location.pathname).toBe(ROUTES.appointment("APPT-DETAIL"));
  expect(router.state.location.search).toBe("");
  expect(detail.mock.calls[0]?.[0]).toBe("GET");
  expect(new URLSearchParams(detail.mock.calls[0]?.[1]).get("workspace_appointment_id"))
    .toBe("APPT-DETAIL");
  expect(screen.queryByText("Authorized at Schedule")).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /check in|reschedule/i })).not.toBeInTheDocument();
  expect(fetch.mock.calls.some(([, init]) => init?.method === "POST")).toBe(false);
  expect(requests).toHaveBeenCalledOnce();
});

it("keeps navigation and booking after a projection failure without a broad fallback", async () => {
  const requests = serve(() => HttpResponse.error(), () => ({
    ...session,
    capabilities: { ...session.capabilities, "write.appointment.book": "enabled" },
  }));
  renderHome();
  const schedule = within(await screen.findByRole("region", { name: title }));
  expect(await schedule.findByRole("alert")).toBeVisible();
  expect(schedule.queryByText(empty)).not.toBeInTheDocument();
  expect(schedule.getByRole("link", { name: "All appointments" }))
    .toHaveAttribute("href", ROUTES.appointments);
  expect(screen.getByRole("button", { name: "Start booking" })).toBeVisible();
  expect(requests).toHaveBeenCalledExactlyOnceWith("GET", "?projection=reception_queue", "REC");
});

function AppointmentWriteSucceeded() {
  const client = useQueryClient();
  return (
    <button
      type="button"
      onClick={() => void client.invalidateQueries({ queryKey: ["live-appointments"] })}
    >
      Invalidate appointment reads
    </button>
  );
}

it("rechecks the scoped data when a successful booking invalidates appointment reads", async () => {
  let booked = false;
  const requests = serve(() => HttpResponse.json({
    message: envelope(booked ? [row("AFTER-BOOKING", "09:05")] : []),
  }));
  storeLocale("en");
  renderWithFixtures(
    <RequireSession>
      <AppointmentWriteSucceeded />
      <ReceptionTodaySchedule />
    </RequireSession>,
    { path: ROUTES.reception },
  );
  expect(await screen.findByText(empty)).toBeVisible();
  booked = true;
  fireEvent.click(screen.getByRole("button", { name: "Invalidate appointment reads" }));
  expect(await screen.findByText("AFTER-BOOKING")).toBeVisible();
  expect(requests.mock.calls).toEqual([
    ["GET", "?projection=reception_queue", "REC"],
    ["GET", "?projection=reception_queue", "REC"],
  ]);
});

it.each([
  ["denied", "Permission denied"],
  ["blocked_unverified", "Permission denied"],
  ["error_upstream", "The service is unavailable. Try again."],
] as const)("does not request the schedule under a %s read gate", async (capability, message) => {
  const requests = serve(() => HttpResponse.error());
  storeLocale("en");
  // The native bootstrap normalizes its capability entries. Exercise the UI
  // gate through the same capability context rather than changing transport.
  renderWithFixtures(
    <CapabilityProvider value={{ "read.appointment": capability }}>
      <ReceptionHomePage />
    </CapabilityProvider>,
    { path: ROUTES.reception },
  );
  expect(await screen.findByText(message)).toBeVisible();
  expect(screen.queryByRole("region", { name: title })).not.toBeInTheDocument();
  expect(requests).not.toHaveBeenCalled();
});

it("requires a selected workspace before requesting the native schedule", async () => {
  const requests = serve(() => HttpResponse.error(), () => ({
    ...session,
    user: { ...session.user, roles: [] },
    capabilities: {},
    eligibleWorkspaces: ["REC", "DOC"],
  }));
  renderHome();
  expect(await screen.findByRole("heading", { name: "Choose a workspace" })).toBeVisible();
  expect(screen.queryByRole("region", { name: title })).not.toBeInTheDocument();
  expect(requests).not.toHaveBeenCalled();
});

it("keeps the legacy appointments surface for non-native live Reception", async () => {
  vi.stubEnv("VITE_CLINIC_NATIVE", "0");
  storeLocale("en");
  renderWithDataRouter(appRoutes, {
    initialEntries: [ROUTES.reception],
    role: "REC",
    sessionMode: "live",
  });
  expect(await screen.findByRole("heading", { level: 1, name: "Appointments" })).toBeVisible();
  expect(screen.queryByRole("region", { name: title })).not.toBeInTheDocument();
});
