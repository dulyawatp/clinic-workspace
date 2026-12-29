import { HttpResponse, http } from "msw";
import { afterEach, expect, it, vi } from "vitest";
import { server } from "../../test/msw/server";
import {
  fetchNativeAppointmentDetailBody,
  fetchNativeAppointmentsBody,
  parseNativeAppointmentDetail,
  parseNativeAppointmentRead,
  readNativeAppointmentItem,
  readNativeAppointmentListItem,
} from "./appointment";
import {
  clearNativeCsrfToken,
  fetchNativeSession,
  nativeCsrfToken,
} from "./session";

const APPOINTMENTS =
  "/api/method/clinic_ui.api.appointments.synthetic_appointments";
const BOOTSTRAP = "/api/method/clinic_ui.api.session.bootstrap";

function liveSession() {
  return {
    mode: "live",
    sessionEpoch: "native-epoch-1",
    user: { id: "native|u1", displayName: "Native User", roles: ["REC"] },
    capabilities: { "read.appointment": "read_only" },
    csrfToken: "native-csrf-token",
  };
}

const ITEMS = {
  items: [
    {
      workspace_patient_id: "WS-1",
      appointment_id: "APPT-1",
      appointment_date: "2026-11-20",
      appointment_time: "09:30:00",
      status: "Open",
    },
  ],
};

it("accepts maximum-length opaque patient references", () => {
  const ref = `cpr1_${"a".repeat(803)}`;
  const item = { ...ITEMS.items[0], workspace_patient_id: ref };
  expect(readNativeAppointmentItem(item)).toEqual(item);
});

const limitedItem = {
  appointment_id: "APPT-1",
  appointment_date: "2026-11-20",
  appointment_time: "09:30:00",
  status: "Open",
  patient_number: "HLC-PAT-2026-00001",
  patient_display_name: "ริน & นที",
};
const limitedDetail = {
  ...limitedItem,
  modified: "2026-11-20 09:00:00.000000",
  can_reschedule: false,
  can_checkin: false,
};

it("accepts the exact limited read detail and keeps legacy item/write parsers strict", () => {
  expect(parseNativeAppointmentRead(limitedDetail, "APPT-1")).toEqual(limitedDetail);
  expect(() => readNativeAppointmentItem(limitedItem)).toThrow();
  expect(() => parseNativeAppointmentDetail({ ...limitedItem, modified: limitedDetail.modified })).toThrow();
});

const extendedLimitedDetail = {
  ...limitedDetail,
  can_reschedule: true,
  can_cancel: true,
  appointment_for: "Practitioner",
  practitioner: { id: "PR-1", label: "Dr One" },
  department: { id: "MED-1", label: "Cardiology" },
  service_unit: { id: "Room A", label: "Front Room" },
  site_today: "2026-11-25",
  reception_intake_eligible: true,
};

it("accepts optional limited action metadata without changing the old shape", () => {
  expect(parseNativeAppointmentRead(extendedLimitedDetail, "APPT-1")).toEqual(
    extendedLimitedDetail,
  );
  expect(parseNativeAppointmentRead(limitedDetail, "APPT-1")).toEqual(limitedDetail);
  expect(
    parseNativeAppointmentRead(
      { ...limitedDetail, can_cancel: false, appointment_for: "Department" },
      "APPT-1",
    ),
  ).toEqual({ ...limitedDetail, can_cancel: false, appointment_for: "Department" });
});

it.each([
  { can_cancel: "true" },
  { can_cancel: 0 },
  { appointment_for: "Other" },
  { appointment_for: null },
  { practitioner: "PR-1" },
  { practitioner: { id: "PR-1" } },
  { practitioner: { id: "PR-1", label: "Dr One", extra: true } },
  { practitioner: { id: " PR-1", label: "Dr One" } },
  { practitioner: { id: "PR-1", label: "<b>Dr</b>" } },
  { department: { id: "MED-1", label: "" } },
  { service_unit: { id: 1, label: "Room" } },
  { site_today: "2026-02-30" },
  { site_today: "2026-11-25T00:00:00" },
  { site_today: null },
])("rejects invalid optional limited metadata %j", (change) => {
  expect(() => parseNativeAppointmentRead({ ...limitedDetail, ...change }))
    .toThrow(expect.objectContaining({ code: "UPSTREAM_UNAVAILABLE" }));
});

it("accepts an explicit null patient number on a limited list item", () => {
  const item = { ...limitedItem, patient_number: null };
  expect(readNativeAppointmentListItem(item)).toEqual(item);
});

it.each([{}, { reception_intake_eligible: true }])(
  "accepts an explicit null patient number on limited detail with fields %j",
  (extra) => {
    const detail = { ...limitedDetail, patient_number: null, ...extra };
    expect(parseNativeAppointmentRead(detail, "APPT-1")).toEqual(detail);
  },
);

it("rejects missing patient numbers on limited list items and details", () => {
  const { patient_number: _listNumber, ...item } = limitedItem;
  const { patient_number: _detailNumber, ...detail } = limitedDetail;
  expect(() => readNativeAppointmentListItem(item))
    .toThrow(expect.objectContaining({ code: "UPSTREAM_UNAVAILABLE" }));
  expect(() => parseNativeAppointmentRead(detail))
    .toThrow(expect.objectContaining({ code: "UPSTREAM_UNAVAILABLE" }));
});

it("accepts the intake witness only on limited detail", () => {
  const intake = { reception_intake_eligible: true };
  const detail = { ...limitedDetail, ...intake };
  expect(parseNativeAppointmentRead(detail, "APPT-1")).toEqual(detail);
  expect(() => readNativeAppointmentListItem({ ...limitedItem, ...intake })).toThrow();
  const full = { ...ITEMS.items[0], modified: limitedDetail.modified };
  expect(() => parseNativeAppointmentDetail({ ...full, ...intake })).toThrow();
  expect(() => parseNativeAppointmentRead({
    ...full, can_reschedule: false, can_checkin: false, is_fixture: false, ...intake,
  })).toThrow();
  expect(() => parseNativeAppointmentRead({ ...detail, native_appointment_id: "APPT-1" })).toThrow();
});

it.each([false, "true", null, 1, undefined])("rejects a non-literal intake witness %j", (witness) => {
  expect(() => parseNativeAppointmentRead({ ...limitedDetail, reception_intake_eligible: witness }))
    .toThrow(expect.objectContaining({ code: "UPSTREAM_UNAVAILABLE" }));
});

it("accepts only known encounter policies on nonfixture full reads", () => {
  const full = { ...ITEMS.items[0], modified: limitedDetail.modified, can_reschedule: false,
    can_checkin: false, is_fixture: false };
  for (const policy of ["legacy", "production"] as const)
    expect(parseNativeAppointmentRead({ ...full, encounter_launch_policy: policy }).encounter_launch_policy).toBe(policy);
  for (const value of ["unknown", null, 1])
    expect(() => parseNativeAppointmentRead({ ...full, encounter_launch_policy: value })).toThrow();
  expect(() => parseNativeAppointmentRead({ ...full, is_fixture: true, encounter_launch_policy: "legacy" })).toThrow();
  expect(() => parseNativeAppointmentRead({ ...limitedDetail, encounter_launch_policy: "production" })).toThrow();
});

it("opts in to encounter policy on the existing detail request only when requested", async () => {
  const queries: string[] = [];
  server.use(http.get("/api/method/clinic_ui.api.appointments.view", ({ request }) => {
    queries.push(new URL(request.url).search);
    return HttpResponse.json({ message: limitedDetail });
  }));
  const signal = new AbortController().signal;
  await fetchNativeAppointmentDetailBody("APPT-1", signal);
  await fetchNativeAppointmentDetailBody("APPT-1", signal, true);
  expect(queries).toEqual([
    "?workspace_appointment_id=APPT-1",
    "?workspace_appointment_id=APPT-1&include_encounter_policy=1",
  ]);
});

it("accepts the 140-character limit for a generated number", () => {
  const detail = { ...limitedDetail, patient_number: `A${"0".repeat(139)}` };
  expect(parseNativeAppointmentRead(detail)).toEqual(detail);
});

it.each([
  "", "-PAT-1", "PAT-1-", "PAT", "1_23", "PAT 1", "PAT-๑", " PAT-1", "PAT-1\n",
  `A${"0".repeat(140)}`, 123, "null", undefined,
])("rejects an invalid patient number %j", (patient_number) => {
  expect(() => readNativeAppointmentListItem({ ...limitedItem, patient_number }))
    .toThrow(expect.objectContaining({ code: "UPSTREAM_UNAVAILABLE" }));
  expect(() => parseNativeAppointmentRead({ ...limitedDetail, patient_number }))
    .toThrow(expect.objectContaining({ code: "UPSTREAM_UNAVAILABLE" }));
});

it.each([
  { patient_display_name: undefined },
  { patient_display_name: "<img src=x>" },
  { patient_display_name: "XXXXXXXX" },
  { patient_display_name: "Rin\u202E" },
  { patient_display_name: "𠮷".repeat(141) },
  { workspace_patient_id: "patient-ref" },
  { native_appointment_id: "APPT-1" },
  { native_checkin_enabled: false },
  { is_fixture: false },
  { phone: "extra" },
  { can_checkin: true },
  { can_reschedule: 0 },
  { can_checkin: undefined },
  { modified: undefined },
  { modified: "wrong" },
  { appointment_date: "2026-02-30" },
  { appointment_time: "24:00" },
])("rejects invalid or mixed limited detail fields %j", (change) => {
  expect(() => parseNativeAppointmentRead({ ...limitedDetail, ...change }))
    .toThrow(expect.objectContaining({ code: "UPSTREAM_UNAVAILABLE" }));
});

it("rejects limited detail for a different appointment", () => {
  expect(() => parseNativeAppointmentRead(limitedDetail, "APPT-2"))
    .toThrow(expect.objectContaining({ code: "UPSTREAM_UNAVAILABLE" }));
});

afterEach(() => {
  vi.restoreAllMocks();
  clearNativeCsrfToken();
});

it("reads the appointment list from the Frappe method", async () => {
  const fetchSpy = vi.spyOn(globalThis, "fetch");
  server.use(
    http.get(APPOINTMENTS, () => HttpResponse.json({ message: ITEMS })),
  );

  await expect(
    fetchNativeAppointmentsBody(new AbortController().signal),
  ).resolves.toEqual(ITEMS);

  const call = fetchSpy.mock.calls.find(([url]) =>
    String(url).startsWith(APPOINTMENTS),
  );
  expect(call).toBeDefined();
  expect(String(call?.[0])).toBe(APPOINTMENTS);
  expect(call?.[1]).toEqual(
    expect.objectContaining({
      method: "GET",
      credentials: "same-origin",
      cache: "no-store",
    }),
  );
});

it.each([
  [401, "AUTH_EXPIRED", false],
  [404, "UNSUPPORTED", false],
  [500, "UPSTREAM_UNAVAILABLE", true],
] as const)("maps HTTP %s to %s", async (status, code, retryable) => {
  server.use(
    http.get(APPOINTMENTS, () =>
      HttpResponse.json({ exc_type: "Error" }, { status }),
    ),
  );
  await expect(
    fetchNativeAppointmentsBody(new AbortController().signal),
  ).rejects.toEqual({ code, retryable });
});

it("maps a 403 from a guest/expired session to AUTH_EXPIRED", async () => {
  server.use(
    http.get(APPOINTMENTS, () =>
      HttpResponse.json({ exc_type: "PermissionError" }, { status: 403 }),
    ),
    http.get(BOOTSTRAP, () =>
      HttpResponse.json({ exc_type: "AuthenticationError" }, { status: 401 }),
    ),
  );

  await expect(
    fetchNativeAppointmentsBody(new AbortController().signal),
  ).rejects.toEqual({ code: "AUTH_EXPIRED", retryable: false });
});

it("keeps a 403 as FORBIDDEN when bootstrap returns an authenticated session", async () => {
  server.use(
    http.get(APPOINTMENTS, () =>
      HttpResponse.json({ exc_type: "PermissionError" }, { status: 403 }),
    ),
    http.get(BOOTSTRAP, () =>
      HttpResponse.json({ message: liveSession() }),
    ),
  );

  await expect(
    fetchNativeAppointmentsBody(new AbortController().signal),
  ).rejects.toEqual({ code: "FORBIDDEN", retryable: false });
});

it("never turns an uncertain bootstrap into FORBIDDEN", async () => {
  server.use(
    http.get(APPOINTMENTS, () =>
      HttpResponse.json({ exc_type: "PermissionError" }, { status: 403 }),
    ),
    http.get(BOOTSTRAP, () =>
      HttpResponse.json({ exc_type: "Error" }, { status: 500 }),
    ),
  );

  await expect(
    fetchNativeAppointmentsBody(new AbortController().signal),
  ).rejects.toEqual({ code: "UPSTREAM_UNAVAILABLE", retryable: true });
});

it("cancels session classification with the original read signal", async () => {
  server.use(
    http.get(BOOTSTRAP, () =>
      HttpResponse.json({ message: liveSession() }),
    ),
  );
  await fetchNativeSession();
  expect(nativeCsrfToken()).toBe("native-csrf-token");

  const controller = new AbortController();
  let classificationStarted = false;
  vi.spyOn(globalThis, "fetch").mockImplementation(
    (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.includes(APPOINTMENTS)) {
        return Promise.resolve(
          new Response(JSON.stringify({ exc_type: "PermissionError" }), {
            status: 403,
            headers: { "content-type": "application/json" },
          }),
        );
      }
      if (url.includes(BOOTSTRAP)) {
        classificationStarted = true;
        return new Promise<Response>((_resolve, reject) => {
          const abort = () => reject(new DOMException("Aborted", "AbortError"));
          if (init?.signal?.aborted) {
            abort();
            return;
          }
          init?.signal?.addEventListener("abort", abort, { once: true });
        });
      }
      return Promise.reject(new Error(`unexpected request ${url}`));
    },
  );

  const pending = fetchNativeAppointmentsBody(controller.signal);
  await vi.waitFor(() => expect(classificationStarted).toBe(true));
  controller.abort();

  await expect(pending).rejects.toMatchObject({ name: "AbortError" });
  expect(nativeCsrfToken()).toBe("native-csrf-token");
});

it.each([[{}], [{ message: "not an object" }], [{ message: null }]])(
  "rejects a body %j without a Frappe message mapping",
  async (body) => {
    server.use(http.get(APPOINTMENTS, () => HttpResponse.json(body)));
    await expect(
      fetchNativeAppointmentsBody(new AbortController().signal),
    ).rejects.toMatchObject({ code: "UPSTREAM_UNAVAILABLE" });
  },
);
