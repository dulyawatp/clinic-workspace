import { fireEvent, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useIsFetching, useQueryClient } from "@tanstack/react-query";
import { HttpResponse, http } from "msw";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { useSession } from "../../app/SessionProvider";
import { renderWithFixtures } from "../../test/render";
import { server } from "../../test/msw/server";
import { clearNativeCsrfToken } from "../../transport/native/session";
import { AppointmentBooking } from "./AppointmentBooking";

const LINK = "/api/method/frappe.desk.search.search_link";
const AVAILABILITY = "/api/method/healthcare.healthcare.doctype.patient_appointment.patient_appointment.get_availability_data";
const BOOK = "/api/resource/Patient%20Appointment";
const TYPES = "/api/resource/Appointment%20Type";
const DATE = "2099-11-25";
const NEXT_DATE = "2099-11-26";
const SCHEDULE_WINDOW = "ช่วงเวลาในตารางแพทย์";

function availability(start = "10:00:00", end = "10:20:00", queue = false) {
  return HttpResponse.json({
    message: { slot_details: [{
      avail_slot: [
        { from_time: "09:00:00", to_time: "09:20:00" },
        { from_time: start, to_time: end, ...(queue ? { maximum_appointments: 3, duration: 15 } : {}) },
      ],
      appointments: [{
        appointment_time: "09:00:00", duration: 20, appointment_date: DATE, patient: "PRIVATE-PATIENT",
      }],
      service_unit: "Room One",
    }] },
  });
}

function typeDuration(name: string, duration: number) {
  return HttpResponse.json({ data: [{ name, default_duration: duration }] });
}

async function bookingReceipt(request: Request, duration: number) {
  const payload = await request.json() as Record<string, unknown>;
  return HttpResponse.json({
    data: { ...payload, duration, name: "HLC-APP-DURATION", status: "Scheduled", doctype: "Patient Appointment" },
  });
}

beforeEach(() => {
  localStorage.clear();
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  server.use(
    http.get("/api/method/clinic_ui.api.session.bootstrap", () => HttpResponse.json({
      message: {
        mode: "live",
        sessionEpoch: "booking-test",
        user: { id: "native|u1", displayName: "Native Receptionist", roles: ["REC"] },
        capabilities: { "write.appointment.book": "enabled" },
        csrfToken: "csrf",
      },
    })),
    http.get(TYPES, () => typeDuration("Doctor Visit", 15)),
    http.post(LINK, () => HttpResponse.json({ message: [{ value: "PAT-1" }, { value: "PAT-2" }] })),
    http.get(LINK, ({ request }) => {
      const params = new URL(request.url).searchParams;
      const options = {
        company: ["Hospital Co"],
        department: ["General Medicine"],
        practitioner: ["Doctor One", "Doctor Two"],
        appointment_type: [
          params.get("filters")?.includes("Practitioner") ? "Doctor Visit" : "Department Visit",
          "Long Visit",
        ],
      }[params.get("link_fieldname") ?? ""] ?? [];
      return HttpResponse.json({ message: options.map((value) => ({ value })) });
    }),
  );
});

afterEach(() => {
  vi.unstubAllEnvs();
  vi.restoreAllMocks();
  clearNativeCsrfToken();
});

async function fillBooking() {
  const user = userEvent.setup();
  renderWithFixtures(<AppointmentBooking />, { path: "/clinic/reception?book=1&patient=UNVERIFIED-REFERENCE" });
  await selectBookingInputs(user);
  fireEvent.change(screen.getByLabelText("วันที่"), { target: { value: DATE } });
  return user;
}

async function selectBookingInputs(user: ReturnType<typeof userEvent.setup>) {
  await user.type(await screen.findByRole("searchbox", { name: "ค้นหาผู้ป่วย" }), "PAT");
  const links: [string, string][] = [
    ["ผู้ป่วย", "PAT-1"],
    ["บริษัท", "Hospital Co"],
    ["แพทย์", "Doctor One"],
    ["ประเภทนัดหมาย", "Doctor Visit"],
  ];
  for (const [label, id] of links) {
    await screen.findByRole("option", { name: id });
    await user.selectOptions(screen.getByRole("combobox", { name: label }), id);
  }
}

const confirm = () => screen.getByRole("button", { name: "ยืนยันการจอง" });
const times = () => screen.getByRole("combobox", { name: SCHEDULE_WINDOW });

function BookingAuthorization() {
  const { authGeneration, session } = useSession();
  const booking = session?.capabilities["write.appointment.book"] === "enabled" ? "enabled" : "denied";
  return <output data-testid="booking-authorization">
    {authGeneration}:{booking}
  </output>;
}

function mountRegrantableBooking() {
  let booking: "enabled" | "denied" = "enabled";
  server.use(http.get("/api/method/clinic_ui.api.session.bootstrap", () => HttpResponse.json({
    message: {
      mode: "live",
      sessionEpoch: "booking-test",
      user: { id: "native|u1", displayName: "Native Receptionist", roles: ["REC"] },
      eligibleWorkspaces: ["REC"],
      capabilities: { "write.appointment.book": booking },
      csrfToken: "csrf",
    },
  })));
  const fetch = vi.spyOn(globalThis, "fetch");
  renderWithFixtures(<><BookingAuthorization /><AppointmentBooking /></>, {
    path: `/clinic/reception?book=1&date=${DATE}`,
  });
  const requests = () => fetch.mock.calls.filter(([input]) =>
    [LINK, AVAILABILITY, BOOK, TYPES].includes(String(input).split("?")[0] ?? ""),
  );
  return {
    requests,
    async change(next: typeof booking) {
      const generation = screen.getByTestId("booking-authorization").textContent?.split(":")[0];
      booking = next;
      fireEvent.focus(window);
      await waitFor(() => expect(screen.getByTestId("booking-authorization")).toHaveTextContent(`${generation}:${next}`));
    },
  };
}

it("clears populated booking inputs and sends no booking requests on same-generation regrant", async () => {
  const user = userEvent.setup();
  const lookups = vi.fn(() => availability());
  server.use(http.post(AVAILABILITY, lookups));
  const { change, requests } = mountRegrantableBooking();
  await selectBookingInputs(user);
  await user.selectOptions(times(), await screen.findByRole("option", { name: /10:00.*10:20/ }));
  expect(confirm()).toBeEnabled();
  const previousRequests = requests().length;

  await change("denied");
  expect(screen.queryByRole("option", { name: "PAT-1" })).not.toBeInTheDocument();
  expect(screen.queryByRole("combobox", { name: SCHEDULE_WINDOW })).not.toBeInTheDocument();
  await change("enabled");
  expect(requests()).toHaveLength(previousRequests);
  expect(screen.queryByRole("option", { name: "PAT-1" })).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "เริ่มจองนัด" }));
  expect(screen.getByLabelText("วันที่")).toHaveValue(DATE);
  expect(screen.getByRole("searchbox", { name: "ค้นหาผู้ป่วย" })).toHaveValue("");
  expect(screen.getByRole("combobox", { name: "ผู้ป่วย" })).toHaveValue("");
  expect(screen.queryByRole("option", { name: "PAT-1" })).not.toBeInTheDocument();
  for (const label of ["บริษัท", "แพทย์", "ประเภทนัดหมาย", "แผนก (ไม่บังคับ)"]) {
    expect(screen.getByRole("combobox", { name: label })).toHaveValue("");
  }
  expect(times()).toHaveValue("");
  expect(times()).toBeDisabled();
  expect(screen.queryByRole("option", { name: /10:00.*10:20/ })).not.toBeInTheDocument();
  expect(lookups).toHaveBeenCalledTimes(1);
  expect(confirm()).toBeDisabled();
});

it("preserves pending and uncertain booking protection across same-generation withdrawal and regrant", async () => {
  const user = userEvent.setup();
  let finish!: () => void;
  const pending = new Promise<void>((resolve) => { finish = resolve; });
  const book = vi.fn(async () => {
    await pending;
    return new HttpResponse(null, { status: 503 });
  });
  server.use(http.post(AVAILABILITY, () => availability()), http.post(BOOK, book));
  const { change, requests } = mountRegrantableBooking();
  try {
    await selectBookingInputs(user);
    await user.selectOptions(times(), await screen.findByRole("option", { name: /10:00.*10:20/ }));
    await user.click(confirm());
    await waitFor(() => expect(book).toHaveBeenCalledTimes(1));

    await change("denied");
    const pendingRequests = requests().length;
    await change("enabled");
    expect(requests()).toHaveLength(pendingRequests);
    await user.click(screen.getByRole("button", { name: "เริ่มจองนัด" }));
    expect(screen.getByRole("button", { name: "กำลังบันทึก…" })).toBeDisabled();
    expect(screen.queryByRole("option", { name: "PAT-1" })).not.toBeInTheDocument();
    expect(requests()).toHaveLength(pendingRequests);

    finish();
    expect(await screen.findByRole("alert")).toHaveTextContent("ยังไม่ยืนยันผลการนัดหมาย");
    await change("denied");
    const uncertainRequests = requests().length;
    await change("enabled");
    expect(requests()).toHaveLength(uncertainRequests);
    expect(screen.getByRole("alert")).toHaveTextContent("ยังไม่ยืนยันผลการนัดหมาย");
    await user.click(screen.getByRole("button", { name: "เริ่มจองนัด" }));
    await selectBookingInputs(user);
    await user.selectOptions(times(), await screen.findByRole("option", { name: /10:00.*10:20/ }));
    expect(confirm()).toBeDisabled();
    const form = confirm().closest("form");
    expect(form).not.toBeNull();
    const finalRequests = requests().length;
    if (form) fireEvent.submit(form);
    expect(requests()).toHaveLength(finalRequests);
    expect(book).toHaveBeenCalledTimes(1);
  } finally {
    finish();
  }
});

it("prefills the calendar date but waits for authorized booking inputs", async () => {
  const user = userEvent.setup();
  const lookups = vi.fn();
  server.use(http.post(AVAILABILITY, async ({ request }) => {
    lookups(await request.json());
    return availability();
  }));
  renderWithFixtures(<AppointmentBooking />, {
    path: `/clinic/reception?book=1&date=${DATE}`,
  });
  const date = await screen.findByLabelText("วันที่");
  expect(date).toHaveValue(DATE);
  for (const [label, id] of [
    ["บริษัท", "Hospital Co"],
    ["แพทย์", "Doctor One"],
    ["ประเภทนัดหมาย", "Doctor Visit"],
  ] as const) {
    await screen.findByRole("option", { name: id });
    await user.selectOptions(screen.getByRole("combobox", { name: label }), id);
  }
  expect(times()).toBeDisabled();
  expect(lookups).not.toHaveBeenCalled();
  await user.type(screen.getByRole("searchbox", { name: "ค้นหาผู้ป่วย" }), "PAT");
  await user.selectOptions(
    screen.getByRole("combobox", { name: "ผู้ป่วย" }),
    await screen.findByRole("option", { name: "PAT-1" }),
  );
  await waitFor(() => expect(lookups).toHaveBeenCalledExactlyOnceWith(
    expect.objectContaining({
      date: DATE,
      appointment: expect.objectContaining({ patient: "PAT-1" }),
    }),
  ));
});

it("does not prefill an invalid calendar date", async () => {
  renderWithFixtures(<AppointmentBooking />, {
    path: "/clinic/reception?book=1&date=2027-02-29",
  });
  expect(await screen.findByLabelText("วันที่")).toHaveValue("");
});

it("only requests bounded Patient matches for typed text, never the URL reference", async () => {
  const user = userEvent.setup();
  const fetch = vi.spyOn(globalThis, "fetch");
  const patientRequests = () => fetch.mock.calls.filter(
    ([input, init]) => String(input).startsWith(LINK) && init?.method === "POST",
  );
  renderWithFixtures(<AppointmentBooking />, {
    path: "/clinic/reception?book=1&patient=UNVERIFIED-REFERENCE",
  });
  const search = await screen.findByRole("searchbox", { name: "ค้นหาผู้ป่วย" });
  const patient = screen.getByRole("combobox", { name: "ผู้ป่วย" });
  await screen.findByRole("option", { name: "Doctor One" });
  expect(patientRequests()).toHaveLength(0);
  expect(search).toHaveValue("");
  expect(patient).toBeDisabled();
  await user.type(search, "   ");
  expect(patient).toBeDisabled();

  await user.type(search, "PAT");
  await screen.findByRole("option", { name: "PAT-1" });
  expect(patientRequests()).toEqual([[LINK, expect.objectContaining({
    body: JSON.stringify({
      doctype: "Patient", filters: { status: "Active" }, txt: "PAT",
      reference_doctype: "Patient Appointment", link_fieldname: "patient", page_length: 10,
    }),
  })]]);
  expect(patient).toHaveValue("");
  await user.selectOptions(patient, "PAT-1");
  expect(patient).toHaveValue("PAT-1");
  await user.clear(search);
  expect(patient).toBeDisabled();
  expect(patient).toHaveValue("");
  expect(screen.queryByRole("option", { name: "PAT-1" })).not.toBeInTheDocument();
});

it("does not offer a Patient choice when native lookup denies access", async () => {
  server.use(http.post(LINK, () => new HttpResponse(null, { status: 403 })));
  const user = userEvent.setup();
  renderWithFixtures(<AppointmentBooking />, { path: "/clinic/reception?book=1" });
  await user.type(await screen.findByRole("searchbox", { name: "ค้นหาผู้ป่วย" }), "PAT");
  expect(await screen.findByRole("alert")).toBeVisible();
  expect(screen.getByRole("combobox", { name: "ผู้ป่วย" })).toBeDisabled();
  expect(confirm()).toBeDisabled();
});

it("opens directly to Doctor and an optional Department filter with no manual time entry", async () => {
  const user = userEvent.setup();
  renderWithFixtures(<AppointmentBooking />, { path: "/clinic/reception" });
  await user.click(await screen.findByRole("button", { name: "เริ่มจองนัด" }));

  expect(screen.queryByRole("combobox", { name: "จองตาม" })).not.toBeInTheDocument();
  expect(screen.getByRole("combobox", { name: "แพทย์" })).toBeRequired();
  expect(screen.getByRole("combobox", { name: "แผนก (ไม่บังคับ)" })).not.toBeRequired();
  expect(screen.getAllByLabelText(SCHEDULE_WINDOW)).toEqual([times()]);
  expect(times()).toBeDisabled();
  expect(confirm()).toBeDisabled();
});

it("shows only available times and books one native appointment with the chosen doctor and slot", async () => {
  const lookup = vi.fn();
  const book = vi.fn();
  server.use(
    http.post(AVAILABILITY, async ({ request }) => {
      lookup(await request.json());
      return availability();
    }),
    http.post(BOOK, async ({ request }) => {
      const payload = await request.json() as Record<string, unknown>;
      book(payload);
      return HttpResponse.json({
        data: { ...payload, name: "HLC-APP-0001", status: "Scheduled", doctype: "Patient Appointment" },
      });
    }),
  );
  const user = await fillBooking();
  const open = await screen.findByRole("option", { name: /10:00.*10:20/ });
  expect(screen.queryByRole("option", { name: /09:00/ })).not.toBeInTheDocument();
  expect(screen.queryByText(/PRIVATE-PATIENT/)).not.toBeInTheDocument();
  expect(lookup).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({
    practitioner: "Doctor One",
    date: DATE,
    appointment: expect.objectContaining({ appointment_type: "Doctor Visit", patient: "PAT-1", company: "Hospital Co" }),
  }));
  expect(confirm()).toBeDisabled();
  await user.selectOptions(times(), open);
  await user.click(confirm());
  expect(await screen.findByRole("link", { name: "HLC-APP-0001" })).toBeVisible();
  expect(book).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({
    patient: "PAT-1", practitioner: "Doctor One", appointment_for: "Practitioner", appointment_date: DATE,
    appointment_time: "10:00:00", service_unit: "Room One", duration: 20,
  }));
});

it.each([15, 30])("uses a %i-minute appointment type, not the schedule window, to estimate the visit end", async (duration) => {
  const book = vi.fn(({ request }: { request: Request }) => bookingReceipt(request, duration));
  server.use(
    http.get(TYPES, () => typeDuration("Doctor Visit", duration)),
    http.post(AVAILABILITY, () => availability()),
    http.post(BOOK, book),
  );
  const user = await fillBooking();
  await user.selectOptions(times(), await screen.findByRole("option", { name: "10:00–10:20 · Room One" }));
  expect(await screen.findByText(`เวลาสิ้นสุดนัดโดยประมาณ: 10:${duration}`)).toBeVisible();
  expect(times()).toHaveAccessibleName(SCHEDULE_WINDOW);
  await user.click(confirm());
  expect(await screen.findByText(`เวลาสิ้นสุดนัดที่บันทึก: 10:${duration}`)).toBeVisible();
  expect(screen.queryByText("ระยะเวลาที่บันทึกต่างจากที่ประมาณไว้")).not.toBeInTheDocument();
  expect(book).toHaveBeenCalledTimes(1);
});

it("shows the saved end and a nonblocking notice when native duration differs from the estimate", async () => {
  const book = vi.fn(({ request }: { request: Request }) => bookingReceipt(request, 30));
  server.use(http.post(AVAILABILITY, () => availability()), http.post(BOOK, book));
  const user = await fillBooking();
  await user.selectOptions(times(), await screen.findByRole("option", { name: /10:00.*10:20/ }));
  expect(await screen.findByText("เวลาสิ้นสุดนัดโดยประมาณ: 10:15")).toBeVisible();
  await user.click(confirm());
  expect(await screen.findByText("เวลาสิ้นสุดนัดที่บันทึก: 10:30")).toBeVisible();
  expect(screen.getByRole("link", { name: "HLC-APP-DURATION" })).toBeVisible();
  expect(screen.getByText("ระยะเวลาที่บันทึกต่างจากที่ประมาณไว้")).toBeVisible();
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  expect(book).toHaveBeenCalledTimes(1);
});

it("keeps booking enabled without an estimate when reading appointment type duration is denied", async () => {
  const denied = vi.fn(() => new HttpResponse(null, { status: 403 }));
  server.use(
    http.get(TYPES, denied),
    http.post(AVAILABILITY, () => availability()),
    http.post(BOOK, ({ request }) => bookingReceipt(request, 30)),
  );
  const user = await fillBooking();
  await user.selectOptions(times(), await screen.findByRole("option", { name: /10:00.*10:20/ }));
  expect(await screen.findByText("ยังไม่ทราบเวลาสิ้นสุดนัดโดยประมาณ")).toBeVisible();
  expect(screen.queryByText(/เวลาสิ้นสุดนัดโดยประมาณ:/)).not.toBeInTheDocument();
  expect(confirm()).toBeEnabled();
  await user.click(confirm());
  expect(await screen.findByText("เวลาสิ้นสุดนัดที่บันทึก: 10:30")).toBeVisible();
  expect(screen.queryByText("ระยะเวลาที่บันทึกต่างจากที่ประมาณไว้")).not.toBeInTheDocument();
  expect(denied).toHaveBeenCalledTimes(1);
});

function DurationReadStatus() {
  const queryClient = useQueryClient();
  const queryKey = ["native-appointment-booking-type-duration"];
  const fetching = useIsFetching({ queryKey });
  return <>
    <output aria-label="Duration reads">{fetching}</output>
    <button onClick={() => void queryClient.invalidateQueries({ queryKey })}>Refresh duration</button>
  </>;
}

it.each(["first load", "refetch"])("keeps the dispatch estimate fixed during a late duration %s", async (read) => {
  let finishRead!: () => void;
  let finishWrite!: () => void;
  const pendingRead = new Promise<void>((resolve) => { finishRead = resolve; });
  const pendingWrite = new Promise<void>((resolve) => { finishWrite = resolve; });
  const durationRead = vi.fn()
    .mockImplementation(async () => {
      await pendingRead;
      return typeDuration("Doctor Visit", 30);
    });
  if (read === "refetch") durationRead.mockReturnValueOnce(typeDuration("Doctor Visit", 15));
  const book = vi.fn(async () => {
    await pendingWrite;
    return HttpResponse.json({ exc_type: "OverlapError" }, { status: 417 });
  });
  server.use(
    http.get(TYPES, durationRead),
    http.post(AVAILABILITY, () => availability()),
    http.post(BOOK, book),
  );
  const user = userEvent.setup();
  renderWithFixtures(<><DurationReadStatus /><AppointmentBooking /></>, {
    path: `/clinic/reception?book=1&date=${DATE}`,
  });
  const estimate = (duration: number) => `เวลาสิ้นสุดนัดโดยประมาณ: 10:${duration}`;
  try {
    await selectBookingInputs(user);
    await user.selectOptions(times(), await screen.findByRole("option", { name: /10:00.*10:20/ }));
    if (read === "refetch") {
      expect(await screen.findByText(estimate(15))).toBeVisible();
      await user.click(screen.getByRole("button", { name: "Refresh duration" }));
    }
    await waitFor(() => expect(durationRead).toHaveBeenCalledTimes(read === "refetch" ? 2 : 1));
    await user.click(confirm());
    await waitFor(() => expect(book).toHaveBeenCalledTimes(1));

    const form = screen.getByRole("button", { name: "กำลังบันทึก…" }).closest("form");
    expect(form).not.toBeNull();
    if (form) fireEvent.submit(form);
    finishRead();
    await waitFor(() => expect(screen.getByLabelText("Duration reads")).toHaveTextContent("0"));
    expect(screen.queryByText(estimate(30))).not.toBeInTheDocument();
    if (read === "refetch") expect(screen.getByText(estimate(15))).toBeVisible();
    else expect(screen.queryByText(/เวลาสิ้นสุดนัดโดยประมาณ:/)).not.toBeInTheDocument();
    expect(book).toHaveBeenCalledTimes(1);

    finishWrite();
    expect(await screen.findByRole("alert")).toBeVisible();
    expect(await screen.findByText(estimate(30))).toBeVisible();
    expect(confirm()).toBeEnabled();
    expect(book).toHaveBeenCalledTimes(1);
  } finally {
    finishRead();
    finishWrite();
  }
});

it("cancels an in-flight duration lookup when the appointment type changes", async () => {
  const first = vi.fn<(signal: AbortSignal) => void>();
  let release!: () => void;
  const pending = new Promise<void>((resolve) => { release = resolve; });
  server.use(
    http.post(AVAILABILITY, () => availability()),
    http.get(TYPES, async ({ request }) => {
      const filters = new URL(request.url).searchParams.get("filters");
      if (filters?.includes("Doctor Visit")) {
        first(request.signal);
        await pending;
        return typeDuration("Doctor Visit", 15);
      }
      return typeDuration("Long Visit", 30);
    }),
  );
  try {
    const user = await fillBooking();
    await user.selectOptions(times(), await screen.findByRole("option", { name: /10:00.*10:20/ }));
    await waitFor(() => expect(first).toHaveBeenCalledTimes(1));
    expect(confirm()).toBeEnabled();
    await user.selectOptions(screen.getByRole("combobox", { name: "ประเภทนัดหมาย" }), "Long Visit");
    expect(first.mock.calls[0]?.[0].aborted).toBe(true);
    expect(confirm()).toBeDisabled();
    await user.selectOptions(times(), await screen.findByRole("option", { name: /10:00.*10:20/ }));
    expect(await screen.findByText("เวลาสิ้นสุดนัดโดยประมาณ: 10:30")).toBeVisible();
    expect(screen.queryByText("เวลาสิ้นสุดนัดโดยประมาณ: 10:15")).not.toBeInTheDocument();
  } finally {
    release();
  }
});

it("shows a queue window without promising a start or an end, before or after booking", async () => {
  server.use(
    http.post(AVAILABILITY, () => availability("10:00:00", "11:00:00", true)),
    http.post(BOOK, ({ request }) => bookingReceipt(request, 30)),
  );
  const user = await fillBooking();
  await user.selectOptions(times(), await screen.findByRole("option", { name: "10:00–11:00 · Room One" }));
  expect(screen.getByText("ช่วงเวลานี้ใช้สำหรับจองคิว ไม่ใช่เวลาเริ่มตรวจที่แน่นอน")).toBeVisible();
  expect(screen.queryByText(/เวลาสิ้นสุดนัดโดยประมาณ:/)).not.toBeInTheDocument();
  await user.click(confirm());
  expect(await screen.findByRole("link", { name: "HLC-APP-DURATION" })).toBeVisible();
  expect(screen.queryByText(/เวลาสิ้นสุดนัดที่บันทึก:/)).not.toBeInTheDocument();
  expect(screen.queryByText("ระยะเวลาที่บันทึกต่างจากที่ประมาณไว้")).not.toBeInTheDocument();
});

it("clears selected times after date, doctor, or appointment context changes", async () => {
  server.use(http.post(AVAILABILITY, async ({ request }) => {
    const { date, practitioner, appointment } = await request.json() as {
      date: string; practitioner: string; appointment: { patient: string };
    };
    if (appointment.patient === "PAT-2") return availability("13:00:00", "13:20:00");
    if (practitioner === "Doctor Two") return availability("12:00:00", "12:20:00");
    if (date === NEXT_DATE) return availability("11:00:00", "11:20:00");
    return availability();
  }));
  const user = await fillBooking();
  await user.selectOptions(times(), await screen.findByRole("option", { name: /10:00.*10:20/ }));
  expect(confirm()).toBeEnabled();

  fireEvent.change(screen.getByLabelText("วันที่"), { target: { value: NEXT_DATE } });
  expect(screen.queryByRole("option", { name: /10:00.*10:20/ })).not.toBeInTheDocument();
  expect(confirm()).toBeDisabled();
  await user.selectOptions(times(), await screen.findByRole("option", { name: /11:00.*11:20/ }));
  await user.selectOptions(screen.getByRole("combobox", { name: "แพทย์" }), "Doctor Two");
  expect(screen.queryByRole("option", { name: /11:00.*11:20/ })).not.toBeInTheDocument();
  expect(confirm()).toBeDisabled();
  await user.selectOptions(times(), await screen.findByRole("option", { name: /12:00.*12:20/ }));
  await user.selectOptions(screen.getByRole("combobox", { name: "ผู้ป่วย" }), "PAT-2");
  expect(screen.queryByRole("option", { name: /12:00.*12:20/ })).not.toBeInTheDocument();
  expect(await screen.findByRole("option", { name: /13:00.*13:20/ })).toBeInTheDocument();
  expect(times()).toHaveValue("");
  expect(confirm()).toBeDisabled();
});

it("distinguishes an empty schedule from a failed availability lookup", async () => {
  server.use(http.post(AVAILABILITY, async ({ request }) => {
    const { date } = await request.json() as { date: string };
    return date === DATE ? HttpResponse.json({ message: { slot_details: [] } }) :
      new HttpResponse(null, { status: 503 });
  }));
  await fillBooking();
  expect(await screen.findByText("ไม่พบเวลาว่างในวันที่เลือก")).toBeVisible();
  fireEvent.change(screen.getByLabelText("วันที่"), { target: { value: NEXT_DATE } });
  expect(await screen.findByRole("alert")).toHaveTextContent("โหลดเวลาว่างไม่สำเร็จ");
  expect(screen.queryByText("ไม่พบเวลาว่างในวันที่เลือก")).not.toBeInTheDocument();
  expect(confirm()).toBeDisabled();
});

it("cancels a pending lookup when the selected date changes", async () => {
  const firstLookup = vi.fn();
  let release!: () => void;
  const pending = new Promise<void>((resolve) => { release = resolve; });
  server.use(http.post(AVAILABILITY, async ({ request }) => {
    const { date } = await request.json() as { date: string };
    if (date === DATE) {
      firstLookup(request.signal);
      await pending;
      return availability();
    }
    return availability("11:00:00", "11:20:00");
  }));
  try {
    await fillBooking();
    await waitFor(() => expect(firstLookup).toHaveBeenCalledTimes(1));
    fireEvent.change(screen.getByLabelText("วันที่"), { target: { value: NEXT_DATE } });
    expect(await screen.findByRole("option", { name: /11:00.*11:20/ })).toBeVisible();
    expect(firstLookup.mock.calls[0]?.[0].aborted).toBe(true);
    expect(screen.queryByRole("option", { name: /10:00.*10:20/ })).not.toBeInTheDocument();
  } finally {
    release();
  }
});

it("shows the native refusal without linking an appointment or sending a second write", async () => {
  const book = vi.fn();
  server.use(
    http.post(AVAILABILITY, () => availability()),
    http.post(BOOK, async ({ request }) => {
      book(await request.json());
      return HttpResponse.json({
        exc_type: "OverlapError",
        _server_messages: JSON.stringify([JSON.stringify({
          raise_exception: 1, message: "Time is no longer available.",
        })]),
      }, { status: 417 });
    }),
  );
  const user = await fillBooking();
  await user.selectOptions(times(), await screen.findByRole("option", { name: /10:00.*10:20/ }));
  await user.click(confirm());
  expect(await screen.findByRole("alert")).toHaveTextContent("Time is no longer available.");
  expect(screen.queryByRole("link")).not.toBeInTheDocument();
  expect(book).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({
    appointment_for: "Practitioner", practitioner: "Doctor One", appointment_date: DATE,
    appointment_time: "10:00:00", service_unit: "Room One",
  }));
});
