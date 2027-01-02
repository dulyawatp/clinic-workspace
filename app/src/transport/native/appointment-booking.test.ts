import { afterEach, describe, expect, it, vi } from "vitest";
import { http, HttpResponse } from "msw";
import { server } from "../../test/msw/server";
import { createDepartmentAppointment, createPractitionerAppointment, listPractitionerSlots, readAppointmentTypeDuration, searchBookingLinks, visitEndTime } from "./appointment-booking";

vi.mock("./session", () => ({ nativeCsrfToken: () => "token" }));

const context = { patient: "PAT-1", company: "Clinic", department: "Cardiology", appointment_type: "Consult" };
const input = { practitioner: "DOC-1", date: "2099-01-01", appointment: context };
const method = "http://localhost:5173/api/method/healthcare.healthcare.doctype.patient_appointment.patient_appointment.get_availability_data";

afterEach(() => { server.resetHandlers(); vi.restoreAllMocks(); });

describe("native practitioner booking", () => {
  it("enriches only practitioner IDs without native human labels using one bounded resource list", async () => {
    let resourceUrl: URL | undefined;
    server.use(
      http.get("http://localhost:5173/api/method/frappe.desk.search.search_link", () => HttpResponse.json({ message: [
        { value: "DOC-1", label: "DOC-1", description: "ignored, 555" },
        { value: "DOC-2" },
        { value: "DOC-3", label: "Dr Native" },
      ] })),
      http.get("http://localhost:5173/api/resource/Healthcare%20Practitioner", ({ request }) => {
        resourceUrl = new URL(request.url);
        return HttpResponse.json({ data: [{ name: "DOC-1", practitioner_name: "Dr One" }, { name: "DOC-3", practitioner_name: "Wrong" }] });
      }),
    );
    const options = await searchBookingLinks("practitioner", "doctor", new AbortController().signal, { department: "Cardiology" });
    expect(options).toEqual([{ id: "DOC-1", label: "Dr One" }, { id: "DOC-2", label: "DOC-2" }, { id: "DOC-3", label: "Dr Native" }]);
    expect(JSON.parse(resourceUrl!.searchParams.get("fields")!)).toEqual(["name", "practitioner_name"]);
    expect(JSON.parse(resourceUrl!.searchParams.get("filters")!)).toEqual([["name", "in", ["DOC-1", "DOC-2"]]]);
    expect(resourceUrl!.searchParams.get("limit_page_length")).toBe("10");
  });

  it("keeps native IDs if enrichment is denied and skips enrichment for native human labels", async () => {
    let requests = 0;
    let nativeLabel = false;
    server.use(
      http.get("http://localhost:5173/api/method/frappe.desk.search.search_link", () => HttpResponse.json({ message: [{ value: "DOC-1", label: nativeLabel ? "Dr Native" : "DOC-1" }] })),
      http.get("http://localhost:5173/api/resource/Healthcare%20Practitioner", () => { requests++; return new HttpResponse(null, { status: 403 }); }),
    );
    const signal = new AbortController().signal;
    expect(await searchBookingLinks("practitioner", "", signal)).toEqual([{ id: "DOC-1", label: "DOC-1" }]);
    nativeLabel = true;
    expect(await searchBookingLinks("practitioner", "", signal)).toEqual([{ id: "DOC-1", label: "Dr Native" }]);
    expect(requests).toBe(1);
  });

  it("propagates cancellation during the practitioner resource lookup", async () => {
    const controller = new AbortController();
    server.use(
      http.get("http://localhost:5173/api/method/frappe.desk.search.search_link", () => HttpResponse.json({ message: [{ value: "DOC-1" }] })),
      http.get("http://localhost:5173/api/resource/Healthcare%20Practitioner", () => {
        controller.abort();
        return HttpResponse.error();
      }),
    );
    await expect(searchBookingLinks("practitioner", "", controller.signal)).rejects.toBeDefined();
  });

  it("uses Desk link filters for practitioner and appointment type", async () => {
    const urls: URL[] = [];
    server.use(http.get("http://localhost:5173/api/method/frappe.desk.search.search_link", ({ request }) => {
      urls.push(new URL(request.url));
      return HttpResponse.json({ message: [] });
    }));
    const signal = new AbortController().signal;
    await searchBookingLinks("practitioner", "", signal, { department: "Cardiology" });
    await searchBookingLinks("appointment_type", "", signal, { appointment_for: "Practitioner" });
    expect(urls).toHaveLength(2);
    expect(urls[0]!.searchParams.get("doctype")).toBe("Healthcare Practitioner");
    expect(urls[0]!.searchParams.has("ignore_user_permissions")).toBe(false);
    expect(JSON.parse(urls[0]!.searchParams.get("filters")!)).toEqual({ department: "Cardiology" });
    expect(JSON.parse(urls[1]!.searchParams.get("filters")!)).toEqual({ allow_booking_for: "Practitioner" });
  });

  it("sends appointment context and returns only bookable slots without booked details", async () => {
    let requestBody: unknown;
    server.use(http.post(method, async ({ request }) => {
      requestBody = await request.json();
      return HttpResponse.json({ message: { slot_details: [
        { service_unit: "Room", allow_overlap: 0, tele_conf: 1, avail_slot: [
          { from_time: "09:00:00", to_time: "09:30:00" }, { from_time: "09:30:00", to_time: "10:00:00" },
        ], appointments: [{ name: "PRIVATE", appointment_time: "09:00:00", duration: 30 }] },
      ] } });
    }));
    const slots = await listPractitionerSlots(input);
    expect(requestBody).toEqual({ practitioner: "DOC-1", date: "2099-01-01", appointment: { doctype: "Patient Appointment", __islocal: 1, appointment_for: "Practitioner", ...context } });
    expect(slots).toEqual([{ appointment_time: "09:30:00", end_time: "10:00:00", duration: 30, service_unit: "Room", appointment_based_on_check_in: 0, add_video_conferencing: 1 }]);
    expect(JSON.stringify(slots)).not.toContain("PRIVATE");
  });

  it("compares single-digit native hours and preserves the selected time on insert", async () => {
    let saved: Record<string, unknown> = {};
    server.use(
      http.post(method, () => HttpResponse.json({ message: { slot_details: [{
        allow_overlap: 0, avail_slot: [
          { from_time: "9:00:00", to_time: "9:30:00" },
          { from_time: "9:30:00", to_time: "10:00:00" },
        ], appointments: [{ appointment_time: "9:00:00", duration: 30 }],
      }] } })),
      http.post("http://localhost:5173/api/resource/Patient%20Appointment", async ({ request }) => {
        saved = await request.json() as Record<string, unknown>;
        return HttpResponse.json({ data: { ...saved, doctype: "Patient Appointment", name: "APT-1", status: "Scheduled" } });
      }),
    );
    const slots = await listPractitionerSlots(input);
    expect(slots).toEqual([{ appointment_time: "9:30:00", end_time: "10:00:00", duration: 30, service_unit: "", appointment_based_on_check_in: 0, add_video_conferencing: 0 }]);
    await createPractitionerAppointment({ ...context, practitioner: input.practitioner, appointment_date: input.date, slot: slots[0]! });
    expect(saved.appointment_time).toBe("9:30:00");
  });

  it("matches Desk capacity, unavailable and day appointment handling", async () => {
    server.use(http.post(method, () => HttpResponse.json({ message: { slot_details: [
      { allow_overlap: 1, service_unit_capacity: 2, tele_conf: 1, avail_slot: [
        { from_time: "09:00:00", to_time: "09:30:00" }, { from_time: "10:00:00", to_time: "10:30:00" },
      ], appointments: [
        { appointment_time: "09:00:00", duration: 30 }, { appointment_time: "10:00:00", duration: 30, type: "Unavailable" },
      ] },
      { allow_overlap: 0, avail_slot: [{ from_time: "08:00:00", to_time: "17:00:00", duration: 12, maximum_appointments: 2 }], appointments: [
        { appointment_time: "09:00:00", duration: 30, appointment_date: "2099-01-01" },
      ] },
    ] } })));
    expect(await listPractitionerSlots(input)).toEqual([
      { appointment_time: "09:00:00", end_time: "09:30:00", duration: 30, service_unit: "", appointment_based_on_check_in: 0, add_video_conferencing: 0 },
      { appointment_time: "08:00:00", end_time: "17:00:00", duration: 12, service_unit: "", appointment_based_on_check_in: 1, add_video_conferencing: 0 },
    ]);
  });

  it("saves selected native metadata and propagates native validation errors", async () => {
    let body: unknown;
    server.use(http.post("http://localhost:5173/api/resource/Patient%20Appointment", async ({ request }) => {
      body = await request.json();
      return HttpResponse.json({ exc_type: "OverlapError" }, { status: 417 });
    }));
    const booking = { ...context, practitioner: "DOC-1", appointment_date: "2099-01-01", slot: {
      appointment_time: "09:30:00", end_time: "10:00:00", duration: 30, service_unit: "Room", appointment_based_on_check_in: 0 as const, add_video_conferencing: 1 as const,
    } };
    await expect(createPractitionerAppointment(booking)).rejects.toMatchObject({ reason: "validation" });
    expect(body).toEqual({ ...context, practitioner: "DOC-1", appointment_date: "2099-01-01", appointment_for: "Practitioner", appointment_time: "09:30:00", duration: 30, service_unit: "Room", appointment_based_on_check_in: 0, add_video_conferencing: 1 });
  });

  it("keeps Department insert unchanged and accepts confirmed native responses", async () => {
    let body: Record<string, unknown> = {};
    server.use(http.post("http://localhost:5173/api/resource/Patient%20Appointment", async ({ request }) => {
      body = await request.json() as Record<string, unknown>;
      return HttpResponse.json({ data: { ...body, doctype: "Patient Appointment", name: "APT-1", status: "Scheduled" } });
    }));
    const department = { ...context, appointment_date: "2099-01-01", appointment_time: "10:00:00" };
    expect(await createDepartmentAppointment(department)).toEqual({ id: "APT-1", status: "Scheduled" });
    expect(body).toEqual({ ...department, appointment_for: "Department" });
    const practitioner = { ...context, practitioner: "DOC-1", appointment_date: "2099-01-01", slot: { appointment_time: "10:00:00", end_time: "10:30:00", duration: 30, service_unit: "", appointment_based_on_check_in: 0 as const, add_video_conferencing: 0 as const } };
    expect(await createPractitionerAppointment(practitioner)).toEqual({ id: "APT-1", status: "Scheduled", savedDuration: 30, savedEndTime: "10:30" });
    await createPractitionerAppointment({ ...practitioner, duration: 45 });
    expect(body.duration).toBe(45);
  });
});

const appointmentTypeUrl = "http://localhost:5173/api/resource/Appointment%20Type";

describe("native appointment type duration", () => {
  it("reads only name and default_duration from a same-origin uncached resource list for the exact name", async () => {
    const signal = new AbortController().signal;
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(new Response(JSON.stringify({
      data: [{ name: "Consult", default_duration: 30, patient: "PRIVATE" }],
    }), { headers: { "content-type": "application/json" } }));
    expect(await readAppointmentTypeDuration("Consult", signal)).toBe(30);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(url.split("?")[0]).toBe("/api/resource/Appointment%20Type");
    const params = new URL(url, "http://localhost:5173").searchParams;
    expect(JSON.parse(params.get("fields")!)).toEqual(["name", "default_duration"]);
    expect(JSON.parse(params.get("filters")!)).toEqual([["name", "=", "Consult"]]);
    expect(init.method ?? "GET").toBe("GET");
    expect(init).toMatchObject({ credentials: "same-origin", cache: "no-store", redirect: "error", signal });
  });

  it("returns the duration from one exact matching resource row", async () => {
    let method: string | undefined;
    server.use(http.get(appointmentTypeUrl, ({ request }) => {
      method = request.method;
      return HttpResponse.json({ data: [{ name: "Consult", default_duration: 45 }] });
    }));
    expect(await readAppointmentTypeDuration("Consult")).toBe(45);
    expect(method).toBe("GET");
  });

  it.each<[string, unknown, number]>([
    ["missing rows", { data: [] }, 200],
    ["more than one matching row", { data: [{ name: "Consult", default_duration: 30 }, { name: "Consult", default_duration: 45 }] }, 200],
    ["a different name", { data: [{ name: "Other", default_duration: 30 }] }, 200],
    ["missing duration", { data: [{ name: "Consult" }] }, 200],
    ["zero duration", { data: [{ name: "Consult", default_duration: 0 }] }, 200],
    ["negative duration", { data: [{ name: "Consult", default_duration: -30 }] }, 200],
    ["fractional duration", { data: [{ name: "Consult", default_duration: 30.5 }] }, 200],
    ["string duration", { data: [{ name: "Consult", default_duration: "30" }] }, 200],
    ["malformed row", { data: ["Consult"] }, 200],
    ["malformed body", { message: "no data" }, 200],
    ["server error", { exc: "boom" }, 500],
    ["denied", {}, 403],
    ["unauthorized", {}, 401],
    ["not found", {}, 404],
  ])("returns null for %s", async (_label, body, status) => {
    server.use(http.get(appointmentTypeUrl, () => HttpResponse.json(body as Record<string, unknown>, { status })));
    expect(await readAppointmentTypeDuration("Consult")).toBeNull();
  });

  it("returns null without requesting for a blank name", async () => {
    let requests = 0;
    server.use(http.get(appointmentTypeUrl, () => { requests++; return HttpResponse.json({ data: [{ name: "Consult", default_duration: 30 }] }); }));
    expect(await readAppointmentTypeDuration("")).toBeNull();
    expect(await readAppointmentTypeDuration("   ")).toBeNull();
    expect(requests).toBe(0);
  });

  it("propagates cancellation", async () => {
    const controller = new AbortController();
    server.use(http.get(appointmentTypeUrl, () => {
      controller.abort();
      return HttpResponse.error();
    }));
    await expect(readAppointmentTypeDuration("Consult", controller.signal)).rejects.toBeDefined();
  });
});

describe("visit end time", () => {
  const cases: Array<[string, number, string | null]> = [
    ["9:00", 30, "09:30"],
    ["09:00", 30, "09:30"],
    ["9:00:00", 90, "10:30"],
    ["09:00:00", 1, "09:01"],
    ["00:00", 1, "00:01"],
    ["23:30", 29, "23:59"],
    ["23:30", 30, null],
    ["23:59:00", 1, null],
    ["9:00", 0, null],
    ["9:00", -5, null],
    ["9:00", 1.5, null],
    ["9:00", Number.NaN, null],
    ["9:00", Number.POSITIVE_INFINITY, null],
    ["24:00", 30, null],
    ["09:60", 30, null],
    ["9:5", 30, null],
    ["09:00:30", 30, null],
    ["09:00:00:00", 30, null],
    ["", 30, null],
    ["noon", 30, null],
  ];
  it.each(cases)("visitEndTime(%s, %s) -> %s", (start, duration, expected) => {
    expect(visitEndTime(start, duration)).toBe(expected);
  });
});

const appointmentUrl = "http://localhost:5173/api/resource/Patient%20Appointment";

describe("native practitioner saved duration", () => {
  const baseSlot = (appointment_time = "09:00:00", duration = 15) => ({
    appointment_time, end_time: "09:15:00", duration, service_unit: "",
    appointment_based_on_check_in: 0 as const, add_video_conferencing: 1 as const,
  });
  const bookingWithSlot = (slot: ReturnType<typeof baseSlot>) => ({
    ...context, practitioner: "DOC-1", appointment_date: "2099-01-01", slot,
  });

  it("reports receipt duration and end time, not the shorter slot, for practitioner booking", async () => {
    let saved: Record<string, unknown> = {};
    server.use(http.post(appointmentUrl, async ({ request }) => {
      saved = await request.json() as Record<string, unknown>;
      return HttpResponse.json({ data: {
        ...saved, doctype: "Patient Appointment", name: "APT-1", status: "Scheduled",
        appointment_date: "2099-01-01", appointment_time: "09:00:00", duration: 30,
      } });
    }));
    const booked = await createPractitionerAppointment(bookingWithSlot(baseSlot("9:00:00", 15)));
    expect(booked).toEqual({ id: "APT-1", status: "Scheduled", savedDuration: 30, savedEndTime: "09:30" });
    expect(saved.duration).toBe(15);
    expect(saved.appointment_time).toBe("9:00:00");
  });

  it.each<[string, Record<string, unknown>]>([
    ["a drifted date", { appointment_date: "2099-01-02" }],
    ["a drifted start", { appointment_time: "09:15:00" }],
    ["a malformed start", { appointment_time: "not-a-time" }],
    ["a missing date", { appointment_date: undefined }],
    ["a missing duration", { duration: undefined }],
    ["a zero duration", { duration: 0 }],
    ["a fractional duration", { duration: 30.5 }],
    ["a string duration", { duration: "30" }],
  ])("omits both saved fields for %s", async (_label, overrides) => {
    server.use(http.post(appointmentUrl, async ({ request }) => {
      const body = await request.json() as Record<string, unknown>;
      return HttpResponse.json({ data: {
        ...body, doctype: "Patient Appointment", name: "APT-1", status: "Scheduled", ...overrides,
      } });
    }));
    expect(await createPractitionerAppointment(bookingWithSlot(baseSlot()))).toEqual({ id: "APT-1", status: "Scheduled" });
  });

  it.each<[string, unknown]>([
    ["missing", undefined],
    ["explicit native timed zero", 0],
  ])("reports saved timing when the receipt check-in flag is %s", async (_label, flag) => {
    server.use(http.post(appointmentUrl, async ({ request }) => {
      const body = await request.json() as Record<string, unknown>;
      return HttpResponse.json({ data: {
        ...body, doctype: "Patient Appointment", name: "APT-1", status: "Scheduled",
        appointment_date: "2099-01-01", appointment_time: "09:00:00", duration: 30,
        appointment_based_on_check_in: flag,
      } });
    }));
    expect(await createPractitionerAppointment(bookingWithSlot(baseSlot()))).toEqual({
      id: "APT-1", status: "Scheduled", savedDuration: 30, savedEndTime: "09:30",
    });
  });

  it("suppresses saved timing when a timed practitioner receipt says queue", async () => {
    let saved: Record<string, unknown> = {};
    server.use(http.post(appointmentUrl, async ({ request }) => {
      saved = await request.json() as Record<string, unknown>;
      return HttpResponse.json({ data: {
        ...saved, doctype: "Patient Appointment", name: "APT-1", status: "Scheduled",
        appointment_date: "2099-01-01", appointment_time: "09:00:00", duration: 30,
        appointment_based_on_check_in: 1,
      } });
    }));
    const booked = await createPractitionerAppointment(bookingWithSlot(baseSlot()));
    expect(booked).toEqual({ id: "APT-1", status: "Scheduled" });
    expect(saved.appointment_based_on_check_in).toBe(0);
    expect(saved.duration).toBe(15);
  });

  it.each<[string, unknown]>([
    ["string zero", "0"],
    ["null", null],
    ["two", 2],
    ["boolean", true],
  ])("suppresses saved timing for malformed receipt check-in flag %s", async (_label, flag) => {
    server.use(http.post(appointmentUrl, async ({ request }) => {
      const body = await request.json() as Record<string, unknown>;
      return HttpResponse.json({ data: {
        ...body, doctype: "Patient Appointment", name: "APT-1", status: "Scheduled",
        appointment_date: "2099-01-01", appointment_time: "09:00:00", duration: 30,
        appointment_based_on_check_in: flag,
      } });
    }));
    expect(await createPractitionerAppointment(bookingWithSlot(baseSlot()))).toEqual({ id: "APT-1", status: "Scheduled" });
  });

  it("omits both saved fields when the receipt visit crosses midnight", async () => {
    server.use(http.post(appointmentUrl, async ({ request }) => {
      const body = await request.json() as Record<string, unknown>;
      return HttpResponse.json({ data: {
        ...body, doctype: "Patient Appointment", name: "APT-1", status: "Scheduled",
        appointment_date: "2099-01-01", appointment_time: "23:50:00", duration: 30,
      } });
    }));
    const booked = await createPractitionerAppointment(bookingWithSlot(baseSlot("23:50:00", 15)));
    expect(booked).toEqual({ id: "APT-1", status: "Scheduled" });
  });

  it("does not report saved duration from a Department receipt", async () => {
    server.use(http.post(appointmentUrl, async ({ request }) => {
      const body = await request.json() as Record<string, unknown>;
      return HttpResponse.json({ data: {
        ...body, doctype: "Patient Appointment", name: "APT-1", status: "Scheduled", duration: 30,
      } });
    }));
    const department = { ...context, appointment_date: "2099-01-01", appointment_time: "10:00:00" };
    expect(await createDepartmentAppointment(department)).toEqual({ id: "APT-1", status: "Scheduled" });
  });
});
