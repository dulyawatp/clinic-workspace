import {
  act,
  fireEvent,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { StrictMode } from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { useSession } from "../../app/SessionProvider";
import { LOCALE_KEY } from "../../i18n/locale-storage";
import { server } from "../../test/msw/server";
import { renderWithDataRouter, setViewport } from "../../test/render";
import type { AppointmentCalendarItem } from "../../transport/native/appointment-calendar";
import { frappeRequest } from "../../transport/native/frappe";
import { clearNativeCsrfToken } from "../../transport/native/session";
import { CalendarPage } from "./CalendarPage";

const PATH = "/clinic/appointments";
const CALENDAR = "/api/method/clinic_ui.api.appointments.calendar";
const LIST = "/api/method/clinic_ui.api.appointments.synthetic_appointments";
const TODAY = "2026-12-29";
const SAME_TIME = "09:00:00";
const row: AppointmentCalendarItem = {
  appointment_id: "APT-FIRST",
  appointment_date: TODAY,
  appointment_time: SAME_TIME,
  status: "Scheduled",
  patient_display_name: "First Patient",
  patient_number: "HN-1",
  practitioner: { id: "DOC-A", label: "Doctor Lee" },
  appointment_type: "Consultation",
};
const second: AppointmentCalendarItem = {
  ...row,
  appointment_id: "APT-SECOND",
  patient_display_name: "Second Patient",
  patient_number: "HN-2",
  practitioner: { id: "DOC-B", label: "Doctor Lee" },
  appointment_type: "Follow-up",
};

let advertised: boolean;
let role: "REC" | "DOC";
let book: boolean;
const calendar = vi.fn<(request: Request) => Response | Promise<Response>>();
const legacyList = vi.fn(() => HttpResponse.json({ message: [] }));

function reply(request: Request, items: AppointmentCalendarItem[] = []) {
  const params = new URL(request.url).searchParams;
  const view = params.get("view");
  const start = params.get("date") ?? TODAY;
  const end = new Date(`${start}T00:00:00Z`);
  if (view !== "day") end.setUTCDate(end.getUTCDate() + 6);
  return HttpResponse.json({
    message: {
      view,
      site_today: TODAY,
      start_date: start,
      end_date: end.toISOString().slice(0, 10),
      items,
    },
  });
}

function mount(path = PATH) {
  return renderWithDataRouter(
    [
      {
        path: PATH,
        element: (
          <StrictMode>
            <SessionProbe />
            <CalendarPage />
          </StrictMode>
        ),
      },
      { path: `${PATH}/:id`, element: <p>Existing detail destination</p> },
      {
        path: "/clinic/reception",
        element: <p>Existing booking destination</p>,
      },
    ],
    { initialEntries: [path] },
  );
}

function SessionProbe() {
  const { authGeneration, refresh } = useSession();
  return (
    <>
      <output data-testid="generation">{authGeneration}</output>
      <button type="button" onClick={() => void refresh()}>
        Refresh session
      </button>
    </>
  );
}

function deferred() {
  let resolve!: () => void;
  const promise = new Promise<void>((done) => {
    resolve = done;
  });
  return { promise, resolve };
}

beforeEach(() => {
  advertised = true;
  role = "REC";
  book = true;
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  localStorage.setItem(LOCALE_KEY, "en");
  legacyList.mockClear();
  calendar
    .mockReset()
    .mockImplementation((request) => reply(request, [row, second]));
  server.use(
    http.get("/api/method/clinic_ui.api.session.bootstrap", () =>
      HttpResponse.json({
        message: {
          mode: "live",
          sessionEpoch: "calendar-test",
          user: {
            id: "calendar-user",
            displayName: "Calendar User",
            roles: [role],
          },
          eligibleWorkspaces: [role],
          appointmentCalendar: advertised ? true : undefined,
          capabilities: {
            "read.appointment": "read_only",
            "write.appointment.book": book ? "enabled" : "denied",
          },
          csrfToken: "test-csrf",
        },
      }),
    ),
    http.get(CALENDAR, ({ request }) => calendar(request)),
    http.get(LIST, legacyList),
  );
});

afterEach(() => {
  vi.unstubAllEnvs();
  clearNativeCsrfToken();
  sessionStorage.removeItem("clinic.workspace");
  localStorage.removeItem(LOCALE_KEY);
});

it("navigates clinic dates, shows the seven-day range, and keeps view and date on browser back", async () => {
  const user = userEvent.setup();
  calendar.mockImplementation((request) => {
    const date = new URL(request.url).searchParams.get("date");
    return reply(request, date ? [] : [row]);
  });
  const { router } = mount();
  expect(await screen.findByRole("link", { name: /APT-FIRST/ })).toBeVisible();
  expect(screen.getByLabelText("Date")).toHaveValue(TODAY);
  expect(new URL(calendar.mock.calls[0]?.[0].url ?? "").search).toBe(
    "?view=day",
  );
  await user.click(screen.getByRole("button", { name: "Week" }));
  await screen.findByRole("heading", { level: 2, name: /January 4/ });
  expect(screen.getByRole("button", { name: "Week" })).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  await user.click(screen.getByRole("button", { name: "Next" }));
  await waitFor(() =>
    expect(screen.getByLabelText("Date")).toHaveValue("2027-01-05"),
  );
  await user.click(screen.getByRole("button", { name: "Previous" }));
  await waitFor(() => expect(screen.getByLabelText("Date")).toHaveValue(TODAY));
  fireEvent.change(screen.getByLabelText("Date"), {
    target: { value: "2027-02-01" },
  });
  await screen.findByText("No appointments in this period.");
  await user.click(screen.getByRole("button", { name: "List" }));
  await user.click(screen.getByRole("link", { name: "Book appointment" }));
  expect(router.state.location).toMatchObject({
    pathname: "/clinic/reception",
    search: "?book=1&date=2027-02-01",
  });
  await act(async () => {
    await router.navigate(-1);
  });
  expect(await screen.findByRole("button", { name: "List" })).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  expect(screen.getByLabelText("Date")).toHaveValue("2027-02-01");
  await user.click(screen.getByRole("button", { name: "Today" }));
  await screen.findByRole("link", { name: /APT-FIRST/ });
  expect(new URL(calendar.mock.lastCall?.[0].url ?? "").search).toBe(
    "?view=list",
  );
});

it("filters duplicate labels with keyboard-accessible search, exact selection and reset", async () => {
  const user = userEvent.setup();
  const { router } = mount();
  await screen.findByRole("link", { name: /APT-FIRST/ });
  for (const name of ["View", "Calendar date navigation", "Calendar filters"]) {
    expect(screen.getByRole("group", { name }).tagName).toBe("FIELDSET");
  }
  const search = screen.getByRole("searchbox", { name: "Search doctors" });
  search.focus();
  await user.keyboard("Lee");
  const doctor = screen.getByRole("combobox", { name: "Doctor" });
  await user.tab();
  expect(doctor).toHaveFocus();
  await user.selectOptions(
    doctor,
    screen.getByRole("option", { name: "Doctor Lee — DOC-B" }),
  );
  expect(
    screen.queryByRole("link", { name: /APT-FIRST/ }),
  ).not.toBeInTheDocument();
  expect(screen.getByRole("link", { name: /APT-SECOND/ })).toBeVisible();
  await user.type(
    screen.getByRole("searchbox", { name: "Search appointment types" }),
    "consult",
  );
  await user.selectOptions(
    screen.getByRole("combobox", { name: "Appointment type" }),
    "Consultation",
  );
  expect(
    screen.getByText("No appointments match these filters."),
  ).toBeVisible();
  expect(router.state.location.search).toBe("");
  await user.click(screen.getByRole("button", { name: "Clear filters" }));
  expect(search).toHaveValue("");
  expect(doctor).toHaveValue("");
  expect(screen.getByRole("link", { name: /APT-FIRST/ })).toBeVisible();
  expect(screen.getByRole("link", { name: /APT-SECOND/ })).toBeVisible();
});

it("drops withdrawn filter values on visible window focus with unchanged discovery", async () => {
  const user = userEvent.setup();
  const masked = deferred();
  mount();
  await screen.findByRole("link", { name: /APT-FIRST/ });
  const generation = screen.getByTestId("generation").textContent;
  const doctor = screen.getByRole("combobox", { name: "Doctor" });
  const type = screen.getByRole("combobox", { name: "Appointment type" });
  const typeSearch = screen.getByRole("searchbox", {
    name: "Search appointment types",
  });
  await user.selectOptions(doctor, "DOC-A");
  await user.type(typeSearch, "Follow-up");
  await user.selectOptions(type, "Follow-up");
  expect(
    screen.getByText("No appointments match these filters."),
  ).toBeVisible();

  const withoutWithdrawnData = [
    { ...row, practitioner: null },
    { ...second, appointment_type: null },
  ];
  calendar.mockImplementationOnce(async (request) => {
    await masked.promise;
    return reply(request, withoutWithdrawnData);
  });
  expect(document.visibilityState).toBe("visible");
  fireEvent.focus(window);
  expect(screen.getByText("Loading…")).toBeVisible();
  const region = screen.getByRole("region", { name: "Appointment calendar" });
  for (const select of [doctor, type]) {
    expect(select).toBeDisabled();
    expect(select).toHaveValue("");
  }
  expect(typeSearch).toHaveValue("");
  expect(region.innerHTML).not.toMatch(/DOC-A|Follow-up/);
  expect(screen.queryByText("First Patient")).not.toBeInTheDocument();

  masked.resolve();
  await waitFor(() => expect(doctor).toBeEnabled());
  expect(screen.getByTestId("generation")).toHaveTextContent(generation ?? "");
  expect(doctor).toHaveValue("");
  expect(type).toHaveValue("");
  expect(typeSearch).toHaveValue("");
  expect(region.innerHTML).not.toMatch(/DOC-A|Follow-up/);
  expect(
    screen.queryByText("No appointments match these filters."),
  ).not.toBeInTheDocument();
  expect(screen.getByRole("link", { name: /APT-FIRST/ })).toBeVisible();

  await user.selectOptions(doctor, "DOC-B");
  calendar.mockImplementationOnce((request) =>
    reply(
      request,
      [row, second].map((item) => ({
        ...item,
        appointment_date: "2026-12-30",
      })),
    ),
  );
  await user.click(screen.getByRole("button", { name: "Next" }));
  await screen.findByRole("link", { name: /APT-SECOND/ });
  expect(screen.getByLabelText("Date")).toHaveValue("2026-12-30");
  expect(doctor).toHaveValue("DOC-B");
  expect(type).toHaveValue("");
  expect(
    screen.queryByRole("link", { name: /APT-FIRST/ }),
  ).not.toBeInTheDocument();
});

it.each(["focus", "visibility"] as const)(
  "cancels a pre-resume read and refreshes once when %s is the first signal",
  async (first) => {
    const user = userEvent.setup();
    const stale = deferred();
    const fresh = deferred();
    const visibility = vi.spyOn(document, "visibilityState", "get");
    try {
      mount();
      await screen.findByText("First Patient");
      const generation = screen.getByTestId("generation").textContent;
      calendar
        .mockImplementationOnce(async (request) => {
          await stale.promise;
          return reply(request, [
            { ...row, patient_display_name: "Old response patient" },
          ]);
        })
        .mockImplementation(async (request) => {
          await fresh.promise;
          return reply(request, [
            { ...second, patient_display_name: "Remaining authorized patient" },
          ]);
        });
      await user.click(screen.getByRole("button", { name: "Today" }));
      await waitFor(() => expect(calendar).toHaveBeenCalledTimes(2));
      const preResume = calendar.mock.lastCall?.[0];

      visibility.mockReturnValue("hidden");
      fireEvent(document, new Event("visibilitychange", { bubbles: true }));
      visibility.mockReturnValue("visible");
      if (first === "focus") fireEvent.focus(window);
      fireEvent(document, new Event("visibilitychange", { bubbles: true }));
      if (first === "visibility") fireEvent.focus(window);
      await waitFor(() => expect(calendar).toHaveBeenCalledTimes(3));
      expect(preResume?.signal.aborted).toBe(true);
      expect(screen.getByText("Loading…")).toBeVisible();
      expect(
        screen.queryByText(/First Patient|Old response patient/),
      ).not.toBeInTheDocument();

      if (first === "focus") {
        await act(async () => {
          stale.resolve();
        });
        expect(screen.getByText("Loading…")).toBeVisible();
        expect(
          screen.queryByText("Old response patient"),
        ).not.toBeInTheDocument();
      }
      fresh.resolve();
      expect(
        await screen.findByText("Remaining authorized patient"),
      ).toBeVisible();
      if (first === "visibility")
        await act(async () => {
          stale.resolve();
        });
      expect(
        screen.queryByText(/First Patient|Old response patient/),
      ).not.toBeInTheDocument();
      expect(screen.getByTestId("generation")).toHaveTextContent(
        generation ?? "",
      );
      expect(calendar).toHaveBeenCalledTimes(3);
      expect(legacyList).not.toHaveBeenCalled();
    } finally {
      stale.resolve();
      fresh.resolve();
      visibility.mockRestore();
    }
  },
);

it("opens exact detail for simultaneous appointments and lists cancellations without implying occupancy", async () => {
  const user = userEvent.setup();
  setViewport(390);
  calendar.mockImplementation((request) =>
    reply(request, [
      row,
      second,
      { ...row, appointment_id: "APT-CANCEL", status: "Cancelled" },
    ]),
  );
  const { router } = mount(`${PATH}?view=week`);
  expect(
    await screen.findByRole("link", { name: /APT-SECOND/ }),
  ).toHaveAttribute("href", `${PATH}/APT-SECOND`);
  expect(screen.getByRole("link", { name: /APT-FIRST/ })).toBeVisible();
  expect(
    screen.queryByRole("link", { name: /APT-CANCEL/ }),
  ).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "List" }));
  const cancelled = await screen.findByRole("link", { name: /APT-CANCEL/ });
  expect(within(cancelled).getByText("Cancelled")).toBeVisible();
  await user.click(screen.getByRole("link", { name: /APT-SECOND/ }));
  expect(router.state.location.pathname).toBe(`${PATH}/APT-SECOND`);
});

it("shows all seven dates in an empty week", async () => {
  calendar.mockImplementation((request) => reply(request));
  mount(`${PATH}?view=week`);
  expect(
    await screen.findByText("No appointments in this period."),
  ).toBeVisible();
  expect(screen.getAllByRole("heading", { level: 3 })).toHaveLength(7);
});

it("keeps later authorized rows reachable and localizes the controls in Thai", async () => {
  localStorage.setItem(LOCALE_KEY, "th");
  calendar.mockImplementation((request) =>
    reply(
      request,
      Array.from({ length: 201 }, (_, index) => ({
        ...row,
        appointment_id: `APT-${index + 1}`,
      })),
    ),
  );
  mount(`${PATH}?view=list`);
  expect(await screen.findByRole("link", { name: /APT-201/ })).toBeVisible();
  expect(screen.getAllByRole("link", { name: /APT-\d+/ })).toHaveLength(201);
  expect(screen.getByRole("button", { name: "รายการ" })).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  expect(
    screen.getByRole("searchbox", { name: "ค้นหาประเภทนัดหมาย" }),
  ).toBeVisible();
});

it("never infers availability from an empty day or a failed read", async () => {
  const delayed = deferred();
  const user = userEvent.setup();
  const slots = vi.fn(() => HttpResponse.json({}));
  server.use(
    http.post(
      "/api/method/healthcare.healthcare.doctype.patient_appointment.patient_appointment.get_availability_data",
      slots,
    ),
  );
  book = false;
  calendar
    .mockImplementationOnce(async () => {
      await delayed.promise;
      return new HttpResponse(null, { status: 503 });
    })
    .mockImplementation((request) => reply(request));
  mount();
  const region = await screen.findByRole("region", {
    name: "Appointment calendar",
  });
  expect(within(region).getByText("Loading…")).toBeVisible();
  delayed.resolve();
  expect(await screen.findByRole("alert")).toBeVisible();
  expect(
    screen.queryByText("No appointments in this period."),
  ).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Try again" }));
  expect(
    await screen.findByText("No appointments in this period."),
  ).toBeVisible();
  expect(
    screen.queryByRole("link", { name: "Book appointment" }),
  ).not.toBeInTheDocument();
  expect(slots).not.toHaveBeenCalled();
  expect(legacyList).not.toHaveBeenCalled();
});

it("clears previous workspace data and never renders the doctor's patient reference", async () => {
  const user = userEvent.setup();
  const delayed = deferred();
  const doctorRow = {
    appointment_id: "APT-DOCTOR",
    appointment_date: TODAY,
    appointment_time: SAME_TIME,
    status: "Scheduled",
    practitioner: null,
    appointment_type: null,
    workspace_patient_id: "cpr1_PRIVATE",
  };
  mount();
  await screen.findByText("First Patient");
  role = "DOC";
  calendar.mockImplementation(async (request) => {
    await delayed.promise;
    return reply(request, [doctorRow]);
  });
  await user.click(screen.getByRole("button", { name: "Refresh session" }));
  await waitFor(() => expect(calendar).toHaveBeenCalledTimes(2));
  expect(screen.queryByText("First Patient")).not.toBeInTheDocument();
  expect(
    screen.queryByRole("link", { name: "Book appointment" }),
  ).not.toBeInTheDocument();
  delayed.resolve();
  expect(await screen.findByRole("link", { name: /APT-DOCTOR/ })).toBeVisible();
  expect(screen.queryByText(/cpr1_PRIVATE/)).not.toBeInTheDocument();
});

it("stays unavailable on remount after withdrawal and drops a stale read on rapid, same-generation rediscovery", async () => {
  const stale = deferred();
  const fresh = deferred();
  const user = userEvent.setup();
  const { router } = mount();
  await screen.findByText("First Patient");
  const generation = screen.getByTestId("generation").textContent;
  calendar.mockImplementationOnce(async (request) => {
    await stale.promise;
    return reply(request, [{ ...row, patient_display_name: "Stale patient" }]);
  });
  await user.click(screen.getByRole("button", { name: "Week" }));
  await waitFor(() => expect(calendar).toHaveBeenCalledTimes(2));
  expect(screen.queryByText("First Patient")).not.toBeInTheDocument();
  advertised = false;
  server.use(
    http.get(
      "/api/method/clinic_ui.api.test.calendar_withdrawal",
      () => new HttpResponse(null, { status: 403 }),
    ),
  );
  await act(async () => {
    await frappeRequest("clinic_ui.api.test.calendar_withdrawal");
  });
  await screen.findByRole("alert");
  expect(screen.getByTestId("generation")).toHaveTextContent(generation ?? "");
  await act(async () => {
    await router.navigate(`${PATH}/APT-FIRST`);
  });
  await act(async () => {
    await router.navigate(-1);
  });
  expect(await screen.findByRole("alert")).toBeVisible();
  expect(legacyList).not.toHaveBeenCalled();
  expect(calendar).toHaveBeenCalledTimes(2);
  advertised = true;
  calendar.mockImplementationOnce(async (request) => {
    await fresh.promise;
    return reply(request, [{ ...row, patient_display_name: "Fresh patient" }]);
  });
  fireEvent.focus(window);
  await waitFor(() => expect(calendar).toHaveBeenCalledTimes(3));
  expect(screen.getByTestId("generation")).toHaveTextContent(generation ?? "");
  await act(async () => {
    stale.resolve();
  });
  expect(
    screen.queryByText(/First Patient|Stale patient/),
  ).not.toBeInTheDocument();
  fresh.resolve();
  expect(await screen.findByText("Fresh patient")).toBeVisible();
  expect(screen.queryByText("Stale patient")).not.toBeInTheDocument();
});

it("keeps the existing list only when discovery was initially absent", async () => {
  advertised = false;
  mount();
  await waitFor(() => expect(legacyList).toHaveBeenCalled());
  expect(calendar).not.toHaveBeenCalled();
});

it("does not fall back when calendar denies access but bootstrap still advertises it", async () => {
  calendar.mockImplementation(() => new HttpResponse(null, { status: 403 }));
  mount();
  expect(await screen.findByRole("alert")).toBeVisible();
  expect(legacyList).not.toHaveBeenCalled();
  expect(
    screen.queryByText("No appointments in this period."),
  ).not.toBeInTheDocument();
});
