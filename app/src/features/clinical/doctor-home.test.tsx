import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { RequireSession } from "../../app/guards";
import { ROUTES } from "../../app/routes";
import { useSession } from "../../app/SessionProvider";
import { coreData } from "../../fixtures/data";
import { LocaleProvider } from "../../i18n/LocaleProvider";
import { server } from "../../test/msw/server";
import {
  NATIVE_BOOTSTRAP,
  nativeSession,
  postSpy,
} from "../../test/network-spy";
import { renderWithFixtures, setViewport } from "../../test/render";
import { LiveAppointments } from "../appointments/LiveAppointments";
import { DoctorHomePage } from "./DoctorHomePage";
import { LabWorkspacePage } from "./LabWorkspacePage";
import { followUpVisitsFor, labRequests, patientLabel } from "./sample-scope";

function renderDoctorHome(path = ROUTES.doctor) {
  return renderWithFixtures(
    <Routes>
      <Route path={ROUTES.doctor} element={<DoctorHomePage />} />
      <Route path={ROUTES.labPattern} element={<LabWorkspacePage />} />
    </Routes>,
    { role: "DOC", path },
  );
}

const PRACTITIONER = "HP-01";
const HOURS = "/api/method/clinic_ui.api.doctor_hours.get";
const hoursCard = () => within(screen.getByRole("region", { name: "My recurring working hours" }));
const READY = {
  state: "ready",
  schedules: [
    {
      serviceUnit: "Consultation 4",
      slots: [{ day: "Monday", from_time: "07:15:00", to_time: "11:45:00" }],
    },
    {
      slots: [{ day: "Friday", from_time: "14:20", to_time: "18:10" }],
    },
  ],
};

beforeEach(() => {
  // Cross-tab cases install their own channel; keep parallel tests off this one.
  vi.stubGlobal("BroadcastChannel", undefined);
});

afterEach(() => {
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function deferred() {
  let resolve!: () => void;
  const promise = new Promise<void>((done) => { resolve = done; });
  return { promise, resolve };
}

function mockAuthChannel() {
  const channel = new EventTarget();
  const close = vi.fn();
  const open = vi.fn(function () {
    return Object.assign(channel, { close });
  });
  vi.stubGlobal("BroadcastChannel", open);
  return {
    open,
    close,
    send(data: unknown) {
      act(() => { channel.dispatchEvent(new MessageEvent("message", { data })); });
    },
  };
}

function renderNativeDoctorHome(
  bootstrap: Parameters<typeof http.get>[1] = () => nativeSession("DOC"),
  { locale = "en", showDefaultList = false, guarded = false }: {
    locale?: "en" | "th";
    showDefaultList?: boolean;
    guarded?: boolean;
  } = {},
) {
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  server.use(http.get(NATIVE_BOOTSTRAP, bootstrap));
  function TestPage() {
    const { refresh, session } = useSession();
    return (
      <>
        <button type="button" onClick={() => void refresh()}>Refresh session</button>
        {showDefaultList && session?.mode === "live" && <LiveAppointments />}
        <Routes>
          <Route path={ROUTES.doctor} element={<DoctorHomePage />} />
        </Routes>
      </>
    );
  }
  return renderWithFixtures(
    <LocaleProvider initial={locale}>
      {guarded ? <RequireSession><TestPage /></RequireSession> : <TestPage />}
    </LocaleProvider>,
    { path: ROUTES.doctor, sessionMode: "live" },
  );
}

function expectedCounts() {
  const today = coreData.dates.todayKey();
  return {
    appointmentsToday: coreData.appointments.filter(
      (appointment) =>
        appointment.practitioner === PRACTITIONER &&
        appointment.date.slice(0, 10) === today,
    ).length,
    openDrafts: coreData.visits.filter(
      (visit) => visit.practitioner === PRACTITIONER && visit.state === "draft",
    ).length,
    labsAwaiting: labRequests.filter(
      (row) => row.practitioner === PRACTITIONER && row.status === "received",
    ).length,
    followUps: followUpVisitsFor(PRACTITIONER).length,
  };
}

it("recomputes the four work counts from the sample rows", async () => {
  renderDoctorHome();
  expect(await screen.findByTestId("sample-banner")).toBeVisible();
  const counts = expectedCounts();
  for (const [key, value] of Object.entries(counts)) {
    const card = screen.getByTestId(`kpi-${key}`);
    expect(card.querySelector(".pc-kpi__value")).toHaveTextContent(
      String(value),
    );
  }
});

it("shows the next patient and recent sample encounters, but no fixture hours", async () => {
  const fetchHours = vi.fn(() => HttpResponse.json({ message: READY }));
  server.use(http.get(HOURS, fetchHours));
  renderDoctorHome();
  const next = await screen.findByRole("heading", {
    name: patientLabel("P-10241", "th"),
  });
  expect(next).toBeVisible();
  expect(
    screen.getByRole("link", { name: /เปิดการตรวจ \/ ฉบับร่าง/ }),
  ).toHaveAttribute("href", ROUTES.visit("DC-VIS-2041"));

  const hours = await screen.findByTestId("doctor-hours");
  expect(hours).toHaveAttribute("data-state", "unavailable");
  expect(within(hours).queryByTestId("doctor-hours-slot")).toBeNull();
  expect(fetchHours).not.toHaveBeenCalled();

  expect(screen.getByRole("heading", { name: "การตรวจล่าสุด" })).toBeVisible();
  expect(
    screen.getAllByRole("link", { name: "เปิดการตรวจ" }).length,
  ).toBeGreaterThan(0);
});

it("links the review count to the first sample result", async () => {
  renderDoctorHome();
  const firstLab = labRequests.find(
    (row) => row.practitioner === PRACTITIONER && row.status === "received",
  );
  expect(screen.getByTestId("kpi-labsAwaiting")).toHaveAttribute(
    "href",
    ROUTES.lab(firstLab?.id ?? ""),
  );
  expect(screen.getByTestId("kpi-openDrafts")).toHaveAttribute(
    "href",
    "#doctorDrafts",
  );
  expect(screen.getByTestId("kpi-followUps")).toHaveAttribute(
    "href",
    "#doctorFollowUps",
  );
});

it.each([390, 834, 1440] as const)(
  "keeps the dense day table inside the scroll wrapper at %i",
  async (width) => {
    setViewport(width);
    renderDoctorHome();
    const table = await screen.findByRole("table", { name: "ผู้ป่วยวันนี้" });
    expect(table.parentElement).toHaveClass("pc-tablewrap");
    expect(screen.getByTestId("sample-banner")).toBeVisible();
  },
);

const APPOINTMENTS = "/api/method/clinic_ui.api.appointments.synthetic_appointments";
const APPOINTMENT_SCOPE = { "read.appointment": "read_only" } as const;
const assignedRow = {
  workspace_patient_id: "native-patient-ref",
  appointment_id: "native-assigned-appt",
  appointment_date: "2026-11-20",
  appointment_time: "09:30:00",
  status: "Open",
};
const projection = "doctor_assigned";
const assignedResponse = (items: unknown[]) =>
  HttpResponse.json({ message: { projection, items } });
const hoursEmpty = () => HttpResponse.json({ message: { state: "empty" } });

function expectNoSampleDay() {
  const page = within(screen.getByTestId("doctor-home"));
  expect(page.queryByTestId("sample-banner")).toBeNull();
  expect(page.queryAllByText(/Nattida Srisawat|HP-01|DC-VIS/)).toHaveLength(0);
  expect(page.queryByTestId("kpi-openDrafts")).toBeNull();
  expect(page.queryByTestId("kpi-labsAwaiting")).toBeNull();
  for (const link of page.queryAllByRole("link")) {
    expect(link.getAttribute("href") ?? "").not.toMatch(/DC-VIS|\/labs(\/|$)/);
  }
}

it.each([
  ["en", "Doctor overview", "Assigned appointments", "Draft visits and lab results are not available here."],
  ["th", "ภาพรวมงานของแพทย์", "นัดหมายที่ได้รับมอบหมาย", "ไม่สามารถดูฉบับร่างการตรวจและผลแล็บได้ในหน้านี้"],
] as const)("labels assigned native appointments and unavailable work in %s", async (locale, overview, title, unavailable) => {
  const selectors: string[] = [];
  server.use(
    http.get(APPOINTMENTS, ({ request }) => {
      selectors.push(new URL(request.url).search);
      return assignedResponse([assignedRow]);
    }),
    http.get(HOURS, () => HttpResponse.json({ message: READY })),
  );
  renderNativeDoctorHome(() => nativeSession("DOC", APPOINTMENT_SCOPE), { locale });

  const link = await screen.findByRole("link", { name: assignedRow.appointment_id });
  expect(selectors).toEqual(["?projection=doctor_assigned"]);
  const assigned = within(screen.getByRole("region", { name: title }));
  expect(screen.getAllByRole("heading", { level: 1 })).toHaveLength(1);
  expect(screen.getByRole("heading", { level: 1, name: overview })).toBeVisible();
  expect(assigned.getByRole("heading", { level: 2, name: title })).toBeVisible();
  expect(assigned.getByRole("table", { name: title })).toBeVisible();
  expect(link).toHaveAttribute("href", ROUTES.appointment(assignedRow.appointment_id));
  for (const value of Object.values(assignedRow)) expect(assigned.getByText(value)).toBeVisible();
  expect(screen.getByText(unavailable)).toBeVisible();
  expect(await within(screen.getByTestId("doctor-hours")).findByText("Consultation 4")).toBeVisible();
  expectNoSampleDay();
});

it.each([
  ["empty", 200, "No appointments available to display."],
  ["legacy lane denial", 403, "Your account does not have permission for this action."],
  ["upstream error", 503, "The service is unavailable. Try again."],
] as const)("keeps %s separate from the sample day", async (_case, status, text) => {
  const read = vi.fn(({ request }: { request: Request }) =>
    new URL(request.url).searchParams.get("projection") === projection
      ? status === 200
        ? assignedResponse([])
        : new HttpResponse(null, { status })
      : HttpResponse.json({ message: { items: [assignedRow] } }),
  );
  const proxy = vi.fn(() => HttpResponse.json({ items: [assignedRow] }));
  server.use(
    http.get(APPOINTMENTS, read),
    http.get("*/api/live/synthetic-appointments", proxy),
    http.get(HOURS, hoursEmpty),
  );
  renderNativeDoctorHome(() => nativeSession("DOC", APPOINTMENT_SCOPE));

  expect(await screen.findByText(text)).toBeVisible();
  if (status !== 200) expect(screen.getByRole("alert")).toHaveTextContent(text);
  else expect(screen.queryByRole("alert")).toBeNull();
  expect(screen.queryByRole("table")).toBeNull();
  expect(read).toHaveBeenCalledTimes(1);
  expect(proxy).not.toHaveBeenCalled();
  expectNoSampleDay();
});

const limitedRow = {
  appointment_id: "reception-row",
  appointment_date: assignedRow.appointment_date,
  appointment_time: assignedRow.appointment_time,
  status: assignedRow.status,
  patient_number: "HLC-PAT-2026-00001",
  patient_display_name: "Reception Patient",
};

it.each([
  ["unmarked legacy list", { items: [assignedRow] }],
  ["unmarked empty", { items: [] }],
  ["unknown marker", { projection: "doctor_assigned_v2", items: [] }],
  ["Reception marker", { projection: "reception_read_only", items: [limitedRow] }],
  ["limited row", { projection, items: [limitedRow] }],
  ["mixed rows", { projection, items: [assignedRow, limitedRow] }],
  ["extra envelope field", { projection, items: [], metadata: {} }],
  ["bad items", { projection, items: {} }],
  ["alternate identifier field", { projection, items: [{ ...assignedRow, native_patient_id: "other" }] }],
  ["duplicate appointments", { projection, items: [assignedRow, assignedRow] }],
])("rejects %s without retry or fallback", async (_case, message) => {
  const read = vi.fn(() => HttpResponse.json({ message }));
  const proxy = vi.fn(() => HttpResponse.json({ items: [assignedRow] }));
  server.use(
    http.get(APPOINTMENTS, read),
    http.get("*/api/live/synthetic-appointments", proxy),
    http.get(HOURS, hoursEmpty),
  );
  renderNativeDoctorHome(() => nativeSession("DOC", APPOINTMENT_SCOPE));

  expect(await screen.findByRole("alert")).toHaveTextContent("The service is unavailable. Try again.");
  expect(screen.queryByRole("table")).toBeNull();
  expect(screen.queryByText("No appointments available to display.")).toBeNull();
  expect(read).toHaveBeenCalledTimes(1);
  expect(proxy).not.toHaveBeenCalled();
  expectNoSampleDay();
});

it("isolates the assigned worklist from the unqualified list in the same session", async () => {
  const genericRow = { ...assignedRow, appointment_id: "unqualified-appt" };
  const selectors: string[] = [];
  server.use(
    http.get(APPOINTMENTS, ({ request }) => {
      const query = new URL(request.url).search;
      selectors.push(query);
      return query === `?projection=${projection}`
        ? assignedResponse([assignedRow])
        : HttpResponse.json({ message: { items: [genericRow] } });
    }),
    http.get(HOURS, hoursEmpty),
  );
  renderNativeDoctorHome(() => nativeSession("DOC", APPOINTMENT_SCOPE), { showDefaultList: true });

  const generic = within(await screen.findByRole("table", { name: "Appointments" }));
  const assigned = within(await screen.findByRole("table", { name: "Assigned appointments" }));
  expect(generic.getByText(genericRow.appointment_id)).toBeVisible();
  expect(assigned.getByText(assignedRow.appointment_id)).toBeVisible();
  expect(generic.queryByText(assignedRow.appointment_id)).toBeNull();
  expect(assigned.queryByText(genericRow.appointment_id)).toBeNull();
  expect(selectors.sort()).toEqual(["", "?projection=doctor_assigned"]);
});

it("does not fall back to sample without an appointment capability", async () => {
  const fetchAppointments = vi.fn(() => assignedResponse([assignedRow]));
  server.use(
    http.get(APPOINTMENTS, fetchAppointments),
    http.get(HOURS, () => HttpResponse.json({ message: { state: "empty" } })),
  );
  renderNativeDoctorHome();

  expect(await hoursCard().findByText("No recurring working hours are set.")).toBeVisible();
  expect(screen.getByText("Assigned appointments are not available.")).toBeVisible();
  expect(fetchAppointments).not.toHaveBeenCalled();
  expectNoSampleDay();
});

it.each(["demo session", "wrong role", "no session"] as const)(
  "keeps native work unavailable for %s without reading appointments or hours",
  async (disposition) => {
    const read = vi.fn(() => assignedResponse([assignedRow]));
    const hours = vi.fn(hoursEmpty);
    const proxy = vi.fn(() => HttpResponse.json({ items: [assignedRow] }));
    server.use(
      http.get(APPOINTMENTS, read),
      http.get(HOURS, hours),
      http.get("*/api/live/synthetic-appointments", proxy),
    );
    renderNativeDoctorHome(async () => {
      if (disposition === "wrong role") return nativeSession("REC", APPOINTMENT_SCOPE);
      if (disposition === "no session") return new HttpResponse(null, { status: 401 });
      const { message } = await nativeSession("DOC", APPOINTMENT_SCOPE).json();
      return HttpResponse.json({ message: { ...message, mode: "demo" } });
    });

    expect(await screen.findByText("Assigned appointments are not available.")).toBeVisible();
    expect(read).not.toHaveBeenCalled();
    expect(hours).not.toHaveBeenCalled();
    expect(proxy).not.toHaveBeenCalled();
    expectNoSampleDay();
  },
);

it("drops old assigned rows when the native session generation changes", async () => {
  let epoch = "first-epoch";
  const pending = deferred();
  const fetchAppointments = vi.fn(async () => {
    if (epoch === "first-epoch") return assignedResponse([assignedRow]);
    await pending.promise;
    return assignedResponse([]);
  });
  server.use(
    http.get(APPOINTMENTS, fetchAppointments),
    http.get(HOURS, () => HttpResponse.json({ message: { state: "empty" } })),
  );
  renderNativeDoctorHome(async () => {
    const { message } = await nativeSession("DOC", APPOINTMENT_SCOPE).json();
    return HttpResponse.json({ message: { ...message, sessionEpoch: epoch } });
  });

  try {
    expect(await screen.findByText(assignedRow.appointment_id)).toBeVisible();
    epoch = "second-epoch";
    fireEvent.click(screen.getByRole("button", { name: "Refresh session" }));
    await waitFor(() => expect(fetchAppointments).toHaveBeenCalledTimes(2));
    expect(screen.queryByText(assignedRow.appointment_id)).toBeNull();
    pending.resolve();
    expect(await screen.findByText("No appointments available to display.")).toBeVisible();
    expectNoSampleDay();
  } finally {
    pending.resolve();
  }
});

it.each(["role", "epoch"] as const)("aborts the assigned read on %s change and ignores late rows", async (change) => {
  let switched = false;
  const pending = deferred();
  const finished = deferred();
  let firstSignal: AbortSignal | undefined;
  const read = vi.fn(async ({ request }: { request: Request }) => {
    if (switched) return assignedResponse([]);
    firstSignal = request.signal;
    await pending.promise;
    finished.resolve();
    return assignedResponse([assignedRow]);
  });
  server.use(http.get(APPOINTMENTS, read), http.get(HOURS, hoursEmpty));
  renderNativeDoctorHome(async () => {
    if (switched && change === "role") return nativeSession("REC", APPOINTMENT_SCOPE);
    const { message } = await nativeSession("DOC", APPOINTMENT_SCOPE).json();
    return HttpResponse.json({ message: {
      ...message,
      sessionEpoch: switched ? "replacement-epoch" : message.sessionEpoch,
    } });
  });
  try {
    await waitFor(() => expect(firstSignal).toBeDefined());
    switched = true;
    fireEvent.click(screen.getByRole("button", { name: "Refresh session" }));
    const feedback = change === "role"
      ? "Assigned appointments are not available."
      : "No appointments available to display.";
    expect(await screen.findByText(feedback)).toBeVisible();
    if (change === "epoch")
      expect(await hoursCard().findByText("No recurring working hours are set.")).toBeVisible();
    expect(firstSignal?.aborted).toBe(true);
    await act(async () => { pending.resolve(); await finished.promise; });
    expect(screen.queryByText(assignedRow.appointment_id)).toBeNull();
    expect(read).toHaveBeenCalledTimes(change === "role" ? 1 : 2);
    expectNoSampleDay();
  } finally {
    pending.resolve();
  }
});

it("reads recurring hours independently of unavailable appointments", async () => {
  const network = postSpy();
  const requests: Request[] = [];
  const onStart = ({ request }: { request: Request }) => requests.push(request);
  server.events.on("request:start", onStart);
  const pending = deferred();
  const fetchHours = vi.fn(async () => {
    await pending.promise;
    return HttpResponse.json({ message: READY });
  });
  server.use(http.get(HOURS, fetchHours));
  renderNativeDoctorHome();
  try {
    await waitFor(() => {
      expect(fetchHours).toHaveBeenCalledTimes(1);
      expect(hoursCard().getByText("Loading your working hours…")).toBeVisible();
    });
    const card = hoursCard();
    const hours = card.getByTestId("doctor-hours");
    expect(hours).toHaveAttribute("data-state", "loading");
    expect(within(hours).queryByTestId("doctor-hours-slot")).toBeNull();
    expectNoSampleDay();
    pending.resolve();

    const slots = await card.findAllByTestId("doctor-hours-slot");
    expect(slots).toHaveLength(2);
    expect(slots[0]).toHaveTextContent(/Monday.*07:15–11:45/);
    expect(slots[1]).toHaveTextContent(/Friday.*14:20–18:10/);
    expect(within(hours).getByText("Consultation 4")).toBeVisible();
    expect(card.getByText(/do not show bookable times/i)).toBeVisible();
    expect(hours).not.toHaveTextContent(/HP-01|sample|breaks|leave/i);
    const reads = requests.filter((request) => new URL(request.url).pathname !== NATIVE_BOOTSTRAP);
    expect(reads).toHaveLength(1);
    const request = reads[0]!;
    expect(new URL(request.url).pathname + new URL(request.url).search).toBe(HOURS);
    expect(request.method).toBe("GET");
    expect(request.headers.get("X-Clinic-Workspace")).toBe("DOC");
    expect(request.headers.get("X-Clinic-Session-Epoch")).toBe("native-epoch");
    expect(request.body).toBeNull();
    expect(network.posts).toEqual([]);
  } finally {
    pending.resolve();
    network.stop();
    server.events.removeListener("request:start", onStart);
  }
});

it.each([
  ["explicit empty", { state: "empty" }, 200, "empty", "No recurring working hours are set."],
  ["explicit unavailable", { state: "unavailable" }, 200, "unavailable", "Your working hours are unavailable."],
  ["denied", READY, 403, "unavailable", "Your working hours are unavailable."],
  ["malformed ready", { ...READY, schedules: [] }, 200, "unavailable", "Your working hours are unavailable."],
] as const)("shows distinct hours feedback for %s", async (_case, message, status, state, text) => {
  server.use(http.get(HOURS, () => HttpResponse.json({ message }, { status })));
  renderNativeDoctorHome();
  const card = hoursCard();
  expect(await card.findByText(text)).toBeVisible();
  const hours = card.getByTestId("doctor-hours");
  expect(hours).toHaveAttribute("data-state", state);
  expect(within(hours).queryByTestId("doctor-hours-slot")).toBeNull();
});

it("hides loaded hours outside DOC and reads fresh on return", async () => {
  let role: "DOC" | "REC" = "DOC";
  const fetchHours = vi.fn(() => HttpResponse.json({ message: READY }));
  server.use(http.get(HOURS, fetchHours));
  renderNativeDoctorHome(() => nativeSession(role));
  const card = hoursCard();
  await card.findByText("Consultation 4");
  role = "REC";
  fireEvent.click(screen.getByRole("button", { name: "Refresh session" }));
  expect(card.queryByText("Consultation 4")).toBeNull();
  expect(await card.findByText("Your working hours are unavailable.")).toBeVisible();
  expect(fetchHours).toHaveBeenCalledTimes(1);

  role = "DOC";
  fireEvent.click(screen.getByRole("button", { name: "Refresh session" }));
  expect(await card.findByText("Consultation 4")).toBeVisible();
  expect(fetchHours).toHaveBeenCalledTimes(2);
});

it("discards an in-flight response when the browser epoch changes", async () => {
  let epoch = "first-epoch";
  const pending = deferred();
  const requestedEpochs: (string | null)[] = [];
  let oldSignal: AbortSignal | undefined;
  server.use(http.get(HOURS, async ({ request }) => {
    const requestedEpoch = request.headers.get("X-Clinic-Session-Epoch");
    requestedEpochs.push(requestedEpoch);
    if (requestedEpoch === "first-epoch") {
      oldSignal = request.signal;
      await pending.promise;
      return HttpResponse.json({ message: READY });
    }
    return HttpResponse.json({ message: { state: "empty" } });
  }));
  renderNativeDoctorHome(async () => {
    const response = await nativeSession("DOC").json();
    response.message.sessionEpoch = epoch;
    return HttpResponse.json(response);
  });
  const card = hoursCard();
  try {
    await waitFor(() => expect(requestedEpochs).toEqual(["first-epoch"]));
    epoch = "second-epoch";
    fireEvent.click(screen.getByRole("button", { name: "Refresh session" }));
    expect(await card.findByText("No recurring working hours are set.")).toBeVisible();
    pending.resolve();
    expect(oldSignal?.aborted).toBe(true);
    expect(requestedEpochs).toEqual(["first-epoch", "second-epoch"]);
    expect(card.queryByText("Consultation 4")).toBeNull();
  } finally {
    pending.resolve();
  }
});

it.each(["logout", "account replacement"] as const)(
  "clears hours on cross-tab %s before bootstrap returns",
  async (change) => {
    const channel = mockAuthChannel();
    const pending = deferred();
    let changed = false;
    const bootstrap = vi.fn(async () => {
      if (!changed) return nativeSession("DOC");
      await pending.promise;
      if (change === "logout") return new HttpResponse(null, { status: 401 });
      const { message } = await nativeSession("DOC").json();
      return HttpResponse.json({ message: {
        ...message,
        sessionEpoch: "replacement-epoch",
        user: { ...message.user, id: "native|replacement" },
      } });
    });
    const fetchHours = vi.fn(({ request }: { request: Request }) =>
      HttpResponse.json({ message:
        request.headers.get("X-Clinic-Session-Epoch") === "replacement-epoch"
          ? { state: "empty" }
          : READY,
      }),
    );
    server.use(http.get(HOURS, fetchHours));
    const view = renderNativeDoctorHome(bootstrap);
    const card = hoursCard();
    try {
      await card.findByText("Consultation 4");
      expect(channel.open).toHaveBeenCalledWith("clinic.native-auth");
      channel.send({ workspace: "REC" });
      expect(card.getByText("Consultation 4")).toBeVisible();
      expect(bootstrap).toHaveBeenCalledTimes(1);

      changed = true;
      channel.send("invalidate");
      expect(card.queryAllByTestId("doctor-hours-slot")).toHaveLength(0);
      expect(card.getByText("Loading your working hours…")).toBeVisible();
      await waitFor(() => expect(bootstrap).toHaveBeenCalledTimes(2));
      expect(fetchHours).toHaveBeenCalledTimes(1);
      pending.resolve();
      expect(await card.findByText(change === "logout"
        ? "Your working hours are unavailable."
        : "No recurring working hours are set.")).toBeVisible();
      expect(fetchHours).toHaveBeenCalledTimes(change === "logout" ? 1 : 2);
      expect(card.queryByText("Consultation 4")).toBeNull();
    } finally {
      pending.resolve();
      view.unmount();
    }
    expect(channel.close).toHaveBeenCalledOnce();
  },
);

it("keeps hours hidden after an ambiguous logout until a new epoch is validated", async () => {
  const channel = mockAuthChannel();
  let epoch = "old-epoch";
  const bootstrap = vi.fn(async () => {
    const { message } = await nativeSession("DOC").json();
    message.sessionEpoch = epoch;
    return HttpResponse.json({ message });
  });
  const fetchHours = vi.fn(({ request }: { request: Request }) => HttpResponse.json({
    message: request.headers.get("X-Clinic-Session-Epoch") === "old-epoch" ? READY : { state: "empty" },
  }));
  server.use(http.get(HOURS, fetchHours));
  renderNativeDoctorHome(bootstrap);
  const card = hoursCard();
  await card.findByText("Consultation 4");

  channel.send("invalidate-ambiguous");
  expect(card.queryAllByTestId("doctor-hours-slot")).toHaveLength(0);
  expect(await card.findByText("Your working hours are unavailable.")).toBeVisible();
  expect(bootstrap).toHaveBeenCalledTimes(2);
  fireEvent.focus(window);
  await waitFor(() => expect(bootstrap).toHaveBeenCalledTimes(3));
  await waitFor(() => expect(card.getByText("Your working hours are unavailable.")).toBeVisible());
  expect(fetchHours).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByRole("button", { name: "Refresh session" }));
  expect(await card.findByText("Your working hours are unavailable.")).toBeVisible();
  expect(bootstrap).toHaveBeenCalledTimes(4);
  expect(fetchHours).toHaveBeenCalledTimes(1);

  epoch = "new-epoch";
  fireEvent.click(screen.getByRole("button", { name: "Refresh session" }));
  expect(await card.findByText("No recurring working hours are set.")).toBeVisible();
  expect(fetchHours).toHaveBeenCalledTimes(2);
});

it.each(["focus", "visibility"] as const)(
  "fails closed on %s resume until a later check confirms auth",
  async (resume) => {
    vi.stubGlobal("BroadcastChannel", undefined);
    const pending = deferred();
    let phase: "ready" | "error" | "recovered" = "ready";
    const visibility = vi.spyOn(document, "visibilityState", "get").mockReturnValue("visible");
    const bootstrap = vi.fn(async () => {
      if (phase === "error") {
        await pending.promise;
        return new HttpResponse(null, { status: 503 });
      }
      const { message } = await nativeSession("DOC").json();
      // Exercise both negotiated and older one-role native sessions.
      if (resume === "focus") message.eligibleWorkspaces = ["DOC", "REC"];
      return HttpResponse.json({ message });
    });
    const fetchHours = vi.fn(() => HttpResponse.json({
      message: phase === "recovered" ? { state: "empty" } : READY,
    }));
    server.use(http.get(HOURS, fetchHours));
    renderNativeDoctorHome(bootstrap);
    const card = hoursCard();
    const notifyResume = () => {
      if (resume === "focus") {
        fireEvent.focus(window);
      } else {
        visibility.mockReturnValue("hidden");
        fireEvent(document, new Event("visibilitychange"));
        expect(card.queryAllByTestId("doctor-hours-slot")).toHaveLength(0);
        visibility.mockReturnValue("visible");
        fireEvent(document, new Event("visibilitychange"));
        fireEvent.focus(window);
      }
    };
    try {
      await card.findByText("Consultation 4");
      phase = "error";
      notifyResume();
      expect(card.queryAllByTestId("doctor-hours-slot")).toHaveLength(0);
      expect(card.getByText("Loading your working hours…")).toBeVisible();
      await waitFor(() => expect(bootstrap).toHaveBeenCalledTimes(2));
      expect(fetchHours).toHaveBeenCalledTimes(1);
      pending.resolve();
      expect(await card.findByText("Your working hours are unavailable.")).toBeVisible();
      expect(card.queryAllByTestId("doctor-hours-slot")).toHaveLength(0);
      expectNoSampleDay();
      expect(fetchHours).toHaveBeenCalledTimes(1);

      phase = "recovered";
      notifyResume();
      expect(await card.findByText("No recurring working hours are set.")).toBeVisible();
      expect(bootstrap).toHaveBeenCalledTimes(3);
      expect(fetchHours).toHaveBeenCalledTimes(2);
    } finally {
      pending.resolve();
    }
  },
);

it.each(["active", "superseded"] as const)(
  "keeps doctor hours hidden until negotiated selection is checked (%s selected 403)",
  async (selection) => {
    const pending = deferred();
    const bootstrapWorkspaces: (string | null)[] = [];
    let phase: "initial" | "revoked" | "replacement" = "initial";
    vi.spyOn(document, "visibilityState", "get").mockReturnValue("visible");
    const bootstrap = async ({ request }: { request: Request }) => {
      const workspace = new URL(request.url).searchParams.get("workspace");
      bootstrapWorkspaces.push(workspace);
      if (workspace) {
        await pending.promise;
        return new HttpResponse(null, { status: 403 });
      }
      const { message } = await nativeSession("DOC").json();
      message.eligibleWorkspaces = ["DOC", "REC"];
      if (phase === "revoked") {
        message.user.roles = [];
        message.capabilities = {};
        message.staffActions = [];
      } else if (phase === "replacement") {
        message.sessionEpoch = "replacement-epoch";
      }
      return HttpResponse.json({ message });
    };
    const fetchHours = vi.fn(({ request }: { request: Request }) => HttpResponse.json({
      message: request.headers.get("X-Clinic-Session-Epoch") === "replacement-epoch" ? { state: "empty" } : READY,
    }));
    server.use(http.get(HOURS, fetchHours));
    renderNativeDoctorHome(bootstrap, { guarded: true });
    try {
      expect(await screen.findByText("Consultation 4")).toBeVisible();
      phase = "revoked";
      fireEvent.focus(window);
      await waitFor(() => expect(bootstrapWorkspaces).toEqual([null, null, "DOC"]));
      expect(hoursCard().getByText("Loading your working hours…")).toBeVisible();
      expect(screen.queryByTestId("doctor-hours-slot")).not.toBeInTheDocument();
      expect(fetchHours).toHaveBeenCalledTimes(1);
      if (selection === "superseded") {
        phase = "replacement";
        fireEvent.click(screen.getByRole("button", { name: "Refresh session" }));
        expect(await screen.findByText("No recurring working hours are set.")).toBeVisible();
        await act(async () => {
          pending.resolve();
          await pending.promise;
        });
        expect(hoursCard().getByText("No recurring working hours are set.")).toBeVisible();
        expect(fetchHours).toHaveBeenCalledTimes(2);
        expect(bootstrapWorkspaces).toEqual([null, null, "DOC", null]);
      } else {
        pending.resolve();
        expect(await screen.findByRole("button", { name: "Retry session check" })).toBeVisible();
        expect(screen.queryByTestId("doctor-home")).not.toBeInTheDocument();
        expect(fetchHours).toHaveBeenCalledTimes(1);
        expect(bootstrapWorkspaces).toEqual([null, null, "DOC"]);
      }
    } finally {
      pending.resolve();
    }
  },
);

it("keeps the sample label above the day rows", async () => {
  renderDoctorHome();
  const banner = await screen.findByTestId("sample-banner");
  expect(within(banner).getByText("ข้อมูลตัวอย่าง")).toBeVisible();
  expect(
    screen.queryByText(/ส่วนนี้ยังไม่พร้อม|this section is not available/i),
  ).toBeNull();
});

it("renders the designed English copy for the same sample day", async () => {
  renderWithFixtures(
    <LocaleProvider initial="en">
      <DoctorHomePage />
    </LocaleProvider>,
    { role: "DOC" },
  );
  expect(
    await screen.findByRole("heading", { name: "Doctor’s day" }),
  ).toBeVisible();
  expect(screen.getByRole("heading", { name: "Next patient" })).toBeVisible();
  expect(screen.getAllByText(/Nattida Srisawat/).length).toBeGreaterThan(0);
});
