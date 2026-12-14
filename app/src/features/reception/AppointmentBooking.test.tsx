import { fireEvent, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { renderWithFixtures } from "../../test/render";
import { server } from "../../test/msw/server";
import { clearNativeCsrfToken } from "../../transport/native/session";
import { AppointmentBooking } from "./AppointmentBooking";

const LINK = "/api/method/frappe.desk.search.search_link";
const AVAILABILITY = "/api/method/healthcare.healthcare.doctype.patient_appointment.patient_appointment.get_availability_data";
const BOOK = "/api/resource/Patient%20Appointment";
const DATE = "2099-11-25";
const NEXT_DATE = "2099-11-26";

function availability(start = "10:00:00", end = "10:20:00") {
  return HttpResponse.json({
    message: { slot_details: [{
      avail_slot: [{ from_time: "09:00:00", to_time: "09:20:00" }, { from_time: start, to_time: end }],
      appointments: [{
        appointment_time: "09:00:00", duration: 20, appointment_date: DATE, patient: "PRIVATE-PATIENT",
      }],
      service_unit: "Room One",
    }] },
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
    http.post(LINK, () => HttpResponse.json({ message: [{ value: "PAT-1" }, { value: "PAT-2" }] })),
    http.get(LINK, ({ request }) => {
      const params = new URL(request.url).searchParams;
      const options = {
        company: ["Hospital Co"],
        department: ["General Medicine"],
        practitioner: ["Doctor One", "Doctor Two"],
        appointment_type: [
          params.get("filters")?.includes("Practitioner") ? "Doctor Visit" : "Department Visit",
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
  fireEvent.change(screen.getByLabelText("วันที่"), { target: { value: DATE } });
  return user;
}

const confirm = () => screen.getByRole("button", { name: "ยืนยันการจอง" });
const times = () => screen.getByRole("combobox", { name: "เวลา" });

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
  expect(screen.getAllByLabelText("เวลา")).toEqual([times()]);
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
