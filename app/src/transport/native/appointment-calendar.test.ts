import { HttpResponse, http } from "msw";
import { afterEach, describe, expect, it, vi } from "vitest";
import { server } from "../../test/msw/server";
import { fetchAppointmentCalendar } from "./appointment-calendar";
import { setClinicRequestContext } from "./frappe";

const CALENDAR = "/api/method/clinic_ui.api.appointments.calendar";
const BOOTSTRAP = "/api/method/clinic_ui.api.session.bootstrap";
const date = "2026-12-29";
const rec = {
  appointment_id: "APT-1",
  appointment_date: date,
  appointment_time: "09:30",
  status: "Cancelled",
  patient_number: null,
  patient_display_name: "Patient One",
  practitioner: { id: "DOC-1", label: "Doctor One" },
  appointment_type: "Consultation",
};
const {
  patient_number: _number,
  patient_display_name: _display,
  ...shared
} = rec;
const doc = { ...shared, workspace_patient_id: "cpr1_opaque" };
const week = {
  view: "week",
  site_today: date,
  start_date: date,
  end_date: "2027-01-04",
  items: [rec],
};
const upstream = { code: "UPSTREAM_UNAVAILABLE", retryable: true };

function setWorkspace(
  workspace: "REC" | "DOC" = "REC",
  sessionEpoch = "epoch-1",
) {
  setClinicRequestContext({ workspace, sessionEpoch });
}

function serve(message: unknown) {
  server.use(http.get(CALENDAR, () => HttpResponse.json({ message })));
}

afterEach(() => {
  setClinicRequestContext(undefined);
  vi.restoreAllMocks();
});

describe("native appointment calendar", () => {
  it("accepts 201 distinct rows and sends only view/date with explicit workspace and epoch", async () => {
    setWorkspace();
    const message = {
      ...week,
      items: Array.from({ length: 201 }, (_, index) => ({
        ...rec,
        appointment_id: `APT-${index}`,
        appointment_date: index === 200 ? week.end_date : date,
      })),
    };
    const requests: unknown[] = [];
    server.use(
      http.get(CALENDAR, ({ request }) => {
        requests.push({
          params: [...new URL(request.url).searchParams],
          workspace: request.headers.get("X-Clinic-Workspace"),
          epoch: request.headers.get("X-Clinic-Session-Epoch"),
        });
        return HttpResponse.json({ message });
      }),
    );
    await expect(
      fetchAppointmentCalendar("week", date, new AbortController().signal),
    ).resolves.toEqual(message);
    expect(requests).toEqual([
      {
        params: [
          ["view", "week"],
          ["date", date],
        ],
        workspace: "REC",
        epoch: "epoch-1",
      },
    ]);
  });

  it("omits date for Today, accepts DOC and null appointment labels", async () => {
    setWorkspace("DOC");
    const message = {
      ...week,
      view: "day",
      end_date: date,
      items: [{ ...doc, practitioner: null, appointment_type: null }],
    };
    const requests: string[] = [];
    server.use(
      http.get(CALENDAR, ({ request }) => {
        requests.push(new URL(request.url).search);
        return HttpResponse.json({ message });
      }),
    );
    await expect(
      fetchAppointmentCalendar("day", undefined, new AbortController().signal),
    ).resolves.toEqual(message);
    expect(requests).toEqual(["?view=day"]);
  });

  it("accepts a confirmed empty agenda spanning leap day", async () => {
    setWorkspace();
    const message = {
      ...week,
      view: "list",
      start_date: "2028-02-28",
      end_date: "2028-03-05",
      items: [],
    };
    serve(message);
    await expect(
      fetchAppointmentCalendar(
        "list",
        message.start_date,
        new AbortController().signal,
      ),
    ).resolves.toEqual(message);
  });

  it.each([
    ["wrong view", { view: "list" }],
    [
      "wrong requested date",
      { start_date: "2026-12-28", end_date: "2027-01-03" },
    ],
    ["invalid site date", { site_today: "2026-02-29" }],
    ["noncanonical site date", { site_today: `${date}\n` }],
    ["wrong window length", { end_date: "2027-01-05" }],
    ["private envelope field", { patient: "SECRET" }],
    ["duplicate IDs", { items: [rec, rec] }],
    [
      "out-of-range rows",
      { items: [{ ...rec, appointment_date: "2027-01-05" }] },
    ],
    ["private row field", { items: [{ ...rec, patient: "SECRET" }] }],
    [
      "invalid patient label",
      { items: [{ ...rec, patient_display_name: "XXXXXXXX" }] },
    ],
    [
      "invalid practitioner label",
      {
        items: [{ ...rec, practitioner: { id: "DOC-1", label: "<private>" } }],
      },
    ],
    [
      "masked practitioner ID",
      {
        items: [{ ...rec, practitioner: { id: "XXXXXXXX", label: "Doctor" } }],
      },
    ],
    [
      "private practitioner field",
      {
        items: [
          { ...rec, practitioner: { ...rec.practitioner, email: "private" } },
        ],
      },
    ],
    [
      "invalid type label",
      { items: [{ ...rec, appointment_type: "XXXXXXXX" }] },
    ],
    [
      "mixed role shapes",
      { items: [rec, { ...doc, appointment_id: "APT-2" }] },
    ],
    ["sole DOC row in REC", { items: [doc] }],
    [
      "both patient shapes",
      { items: [{ ...rec, workspace_patient_id: "cpr1_opaque" }] },
    ],
    ["no patient shape", { items: [shared] }],
    [
      "noncanonical row time",
      { items: [{ ...rec, appointment_time: "09:30\n" }] },
    ],
  ])(
    "rejects inconsistent windows and projections: %s",
    async (_name, changes) => {
      setWorkspace();
      serve({ ...week, ...changes });
      await expect(
        fetchAppointmentCalendar("week", date, new AbortController().signal),
      ).rejects.toEqual(upstream);
    },
  );

  it("rejects a sole REC row in DOC", async () => {
    setWorkspace("DOC");
    serve(week);
    await expect(
      fetchAppointmentCalendar("week", date, new AbortController().signal),
    ).rejects.toEqual(upstream);
  });

  it.each([
    ["raw Patient key", "PAT-0001"],
    ["wrong prefix", "cpr2_opaque"],
    ["empty payload", "cpr1_"],
    ["non-base64url payload", "cpr1_A+B/"],
    ["padded payload", "cpr1_YQ=="],
    ["line terminator", "cpr1_YQ\n"],
    ["oversized payload", `cpr1_${"a".repeat(804)}`],
  ])("rejects DOC reference with %s", async (_name, workspace_patient_id) => {
    setWorkspace("DOC");
    serve({ ...week, items: [{ ...doc, workspace_patient_id }] });
    await expect(
      fetchAppointmentCalendar("week", date, new AbortController().signal),
    ).rejects.toEqual(upstream);
  });

  it("accepts a DOC reference at the production length bound", async () => {
    setWorkspace("DOC");
    const message = {
      ...week,
      items: [
        { ...doc, workspace_patient_id: `cpr1_${"A0_-".repeat(200)}aBE` },
      ],
    };
    serve(message);
    await expect(
      fetchAppointmentCalendar("week", date, new AbortController().signal),
    ).resolves.toEqual(message);
  });

  it("requires Today to start on the returned site date", async () => {
    setWorkspace();
    serve({ ...week, site_today: "2026-12-30" });
    await expect(
      fetchAppointmentCalendar("week", undefined, new AbortController().signal),
    ).rejects.toEqual(upstream);
  });

  it("does not dispatch unknown views, invalid dates, or unscoped calls", async () => {
    const fetch = vi.spyOn(globalThis, "fetch");
    const { signal } = new AbortController();
    await expect(
      fetchAppointmentCalendar("week", date, signal),
    ).rejects.toEqual(upstream);
    setWorkspace();
    await expect(
      fetchAppointmentCalendar("week", "patient=SECRET", signal),
    ).rejects.toEqual(upstream);
    await expect(
      // @ts-expect-error Validate runtime input, too.
      fetchAppointmentCalendar("unknown", date, signal),
    ).rejects.toEqual(upstream);
    expect(fetch).not.toHaveBeenCalled();
  });

  it.each([
    [401, 200, "AUTH_EXPIRED", false],
    [403, 200, "FORBIDDEN", true],
    [403, 401, "AUTH_EXPIRED", true],
    [404, 200, "UNSUPPORTED", false],
  ])(
    "keeps native calendar %i (bootstrap %i) as %s without fallback",
    async (status, bootstrap, code, probes) => {
      setWorkspace();
      const paths: string[] = [];
      server.use(
        http.get(CALENDAR, () => {
          paths.push(CALENDAR);
          return new HttpResponse(null, { status });
        }),
        http.get(BOOTSTRAP, () => {
          paths.push(BOOTSTRAP);
          if (bootstrap === 401)
            return new HttpResponse(null, { status: bootstrap });
          return HttpResponse.json({
            message: {
              mode: "live",
              sessionEpoch: "epoch-1",
              user: { id: "rec", displayName: "Reception", roles: ["REC"] },
              capabilities: {},
              csrfToken: "token",
            },
          });
        }),
      );
      const fetch = vi.spyOn(globalThis, "fetch");
      await expect(
        fetchAppointmentCalendar("week", date, new AbortController().signal),
      ).rejects.toEqual({ code, retryable: false });
      expect(paths).toEqual(probes ? [CALENDAR, BOOTSTRAP] : [CALENDAR]);
      expect(fetch).toHaveBeenCalledTimes(paths.length);
    },
  );

  it.each(["headers", "body"])(
    "drops stale %s after a workspace or epoch change",
    async (phase) => {
      setWorkspace();
      let finish!: () => void;
      let started!: () => void;
      const pending = new Promise<void>((resolve) => {
        finish = resolve;
      });
      const reached = new Promise<void>((resolve) => {
        started = resolve;
      });
      const response = Response.json({ message: week });
      if (phase === "body")
        vi.spyOn(response, "json").mockImplementation(async () => {
          started();
          await pending;
          return { message: week };
        });
      vi.spyOn(globalThis, "fetch").mockImplementation(async () => {
        if (phase === "headers") {
          started();
          await pending;
        }
        return response;
      });
      const request = fetchAppointmentCalendar(
        "week",
        date,
        new AbortController().signal,
      );
      await reached;
      setWorkspace(phase === "headers" ? "DOC" : "REC", "epoch-2");
      finish();
      await expect(request).rejects.toEqual(upstream);
    },
  );

  it("propagates cancellation even when response decoding completes late", async () => {
    setWorkspace();
    const controller = new AbortController();
    const reason = new DOMException("Calendar cancelled", "AbortError");
    const response = Response.json({ message: week });
    vi.spyOn(response, "json").mockImplementation(async () => {
      controller.abort(reason);
      return { message: week };
    });
    const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(response);
    await expect(
      fetchAppointmentCalendar("week", date, controller.signal),
    ).rejects.toBe(reason);
    expect(fetch).toHaveBeenCalledWith(
      expect.any(String),
      expect.objectContaining({ signal: controller.signal }),
    );
    await expect(
      fetchAppointmentCalendar("week", date, controller.signal),
    ).rejects.toBe(reason);
    expect(fetch).toHaveBeenCalledTimes(1);
  });
});
