import { HttpResponse, http } from "msw";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { server } from "../../test/msw/server";
import {
  AppointmentChangeError,
  availability,
  cancel,
  options,
  reschedule,
} from "./reception-appointment-changes";

const session = vi.hoisted(() => ({ token: "change-csrf" as string | null }));
vi.mock("./session", () => ({ nativeCsrfToken: () => session.token }));

const BASE = "clinic_ui.api.reception_appointment_changes";
const URL = `/api/method/${BASE}`;
const IDENTITY = {
  appointment_id: "APT-1",
  base_modified: "2026-11-20 09:00:00.000000",
};
const READBACK = {
  appointment_id: "APT-1",
  modified: "2026-11-20 09:10:00.000000",
  status: "Scheduled",
  appointment_date: "2026-11-21",
  appointment_time: "10:15:00",
};

function keys(value: unknown): string[] {
  return Object.keys(value as Record<string, unknown>).sort();
}

beforeEach(() => {
  session.token = "change-csrf";
});

afterEach(() => {
  server.resetHandlers();
  vi.restoreAllMocks();
});

describe("reception appointment changes transport", () => {
  it("posts options as JSON with CSRF and unwraps the Frappe message", async () => {
    let body: unknown;
    let csrf: string | null = null;
    server.use(
      http.post(`${URL}.options`, async ({ request }) => {
        body = await request.json();
        csrf = request.headers.get("x-frappe-csrf-token");
        return HttpResponse.json({
          message: { options: [{ id: "PR-1", label: "Dr One" }] },
        });
      }),
    );

    await expect(
      options(
        {
          ...IDENTITY,
          field: "practitioner",
          txt: "Dr",
          department: "MED-1",
        },
        new AbortController().signal,
      ),
    ).resolves.toEqual({ options: [{ id: "PR-1", label: "Dr One" }] });
    expect(body).toEqual({
      ...IDENTITY,
      field: "practitioner",
      txt: "Dr",
      department: "MED-1",
    });
    expect(csrf).toBe("change-csrf");
  });

  it("omits an absent optional department from options", async () => {
    let body: unknown;
    server.use(
      http.post(`${URL}.options`, async ({ request }) => {
        body = await request.json();
        return HttpResponse.json({ message: { options: [] } });
      }),
    );

    await expect(
      options({ ...IDENTITY, field: "department", txt: "" }),
    ).resolves.toEqual({ options: [] });
    expect(keys(body)).toEqual([
      "appointment_id",
      "base_modified",
      "field",
      "txt",
    ]);
  });

  it("rejects malformed options without retrying", async () => {
    let requests = 0;
    server.use(
      http.post(`${URL}.options`, () => {
        requests++;
        return HttpResponse.json({
          message: { options: [{ id: "PR-1", label: "<b>Dr</b>" }] },
        });
      }),
    );

    await expect(
      options({ ...IDENTITY, field: "practitioner", txt: "" }),
    ).rejects.toMatchObject({ kind: "uncertain" });
    expect(requests).toBe(1);
  });

  it("posts availability with a nullable department and parses exact slots", async () => {
    let body: unknown;
    server.use(
      http.post(`${URL}.availability`, async ({ request }) => {
        body = await request.json();
        return HttpResponse.json({
          message: {
            slots: [
              {
                appointment_time: "10:15:00",
                end_time: "10:45:00",
                service_unit: "Room A",
                service_unit_label: "Front Room",
              },
              {
                appointment_time: "11:00:00",
                end_time: "11:30:00",
                service_unit: null,
                service_unit_label: null,
              },
            ],
          },
        });
      }),
    );

    await expect(
      availability({
        ...IDENTITY,
        appointment_date: "2026-11-21",
        practitioner: "PR-1",
        department: null,
      }),
    ).resolves.toEqual({
      slots: [
        {
          appointment_time: "10:15:00",
          end_time: "10:45:00",
          service_unit: "Room A",
          service_unit_label: "Front Room",
        },
        {
          appointment_time: "11:00:00",
          end_time: "11:30:00",
          service_unit: null,
          service_unit_label: null,
        },
      ],
    });
    expect(body).toEqual({
      ...IDENTITY,
      appointment_date: "2026-11-21",
      practitioner: "PR-1",
      department: null,
    });
  });

  it.each([
    [
      "single-digit hour",
      { appointment_time: "9:15:00", end_time: "09:45:00" },
    ],
    ["missing seconds", { appointment_time: "09:15", end_time: "09:45" }],
    [
      "extra field",
      { appointment_time: "10:15:00", end_time: "10:45:00", name: "P" },
    ],
    [
      "non-nullable unit label",
      {
        appointment_time: "10:15:00",
        end_time: "10:45:00",
        service_unit: "Room A",
        service_unit_label: null,
        patient: "X",
      },
    ],
  ])("rejects a malformed availability slot: %s", async (_label, slot) => {
    server.use(
      http.post(`${URL}.availability`, () =>
        HttpResponse.json({
          message: {
            slots: [
              {
                service_unit: null,
                service_unit_label: null,
                ...slot,
              },
            ],
          },
        }),
      ),
    );

    await expect(
      availability({
        ...IDENTITY,
        appointment_date: "2026-11-21",
        practitioner: "PR-1",
        department: null,
      }),
    ).rejects.toMatchObject({ kind: "uncertain" });
  });

  it("posts a practitioner reschedule without dropping null selections", async () => {
    let body: unknown;
    server.use(
      http.post(`${URL}.reschedule`, async ({ request }) => {
        body = await request.json();
        return HttpResponse.json({ message: READBACK });
      }),
    );

    await expect(
      reschedule({
        ...IDENTITY,
        appointment_for: "Practitioner",
        appointment_date: "2026-11-21",
        practitioner: "PR-1",
        department: null,
        appointment_time: "10:15:00",
        service_unit: null,
      }),
    ).resolves.toEqual(READBACK);
    expect(body).toEqual({
      ...IDENTITY,
      appointment_date: "2026-11-21",
      practitioner: "PR-1",
      department: null,
      appointment_time: "10:15:00",
      service_unit: null,
    });
    expect(keys(body)).not.toContain("appointment_for");
  });

  it("accepts equivalent HH:mm and HH:mm:ss selected time and preserves Checked In", async () => {
    server.use(
      http.post(`${URL}.reschedule`, () =>
        HttpResponse.json({
          message: {
            ...READBACK,
            appointment_time: "10:15:00",
            status: "Checked In",
          },
        }),
      ),
    );
    await expect(
      reschedule({
        ...IDENTITY,
        appointment_for: "Practitioner",
        appointment_date: "2026-11-21",
        practitioner: "PR-1",
        department: "MED-1",
        appointment_time: "10:15",
        service_unit: null,
      }),
    ).resolves.toMatchObject({
      appointment_time: "10:15:00",
      status: "Checked In",
    });
  });

  it.each([
    ["a different date", { appointment_date: "2026-11-22" }],
    ["a different time", { appointment_time: "10:20:00" }],
    ["an unchanged spaced revision", { modified: IDENTITY.base_modified }],
    ["an unchanged ISO revision", { modified: "2026-11-20T09:00:00" }],
    ["an impossible revision date", { modified: "2026-02-29T09:10:00" }],
    ["an impossible revision clock", { modified: "2026-11-20T24:00:00" }],
    ["a non-native UTC revision", { modified: "2026-11-20T09:00:00Z" }],
    ["a non-native offset revision", { modified: "2026-11-20T09:00:00+00:00" }],
  ])("rejects a reschedule readback with %s", async (_label, change) => {
    server.use(
      http.post(`${URL}.reschedule`, () =>
        HttpResponse.json({ message: { ...READBACK, ...change } }),
      ),
    );
    await expect(
      reschedule({
        ...IDENTITY,
        appointment_for: "Practitioner",
        appointment_date: "2026-11-21",
        practitioner: "PR-1",
        department: "MED-1",
        appointment_time: "10:15:00",
        service_unit: null,
      }),
    ).rejects.toMatchObject({ kind: "uncertain" });
  });

  it("treats equivalent fractional seconds as an unchanged revision", async () => {
    const base = { ...IDENTITY, base_modified: "2026-11-20 09:00:00.500000" };
    server.use(
      http.post(`${URL}.cancel`, () =>
        HttpResponse.json({
          message: {
            ...READBACK,
            modified: "2026-11-20T09:00:00.5",
            status: "Cancelled",
          },
        }),
      ),
    );
    await expect(cancel(base)).rejects.toMatchObject({ kind: "uncertain" });
  });

  it("accepts a changed ISO revision with equivalent fractional seconds", async () => {
    const base = { ...IDENTITY, base_modified: "2026-11-20 09:00:00.500000" };
    server.use(
      http.post(`${URL}.cancel`, () =>
        HttpResponse.json({
          message: {
            ...READBACK,
            modified: "2026-11-20T09:00:00.6",
            status: "Cancelled",
          },
        }),
      ),
    );
    await expect(cancel(base)).resolves.toMatchObject({
      modified: "2026-11-20T09:00:00.6",
      status: "Cancelled",
    });
  });

  it("posts a department-only reschedule", async () => {
    let body: unknown;
    server.use(
      http.post(`${URL}.reschedule`, async ({ request }) => {
        body = await request.json();
        return HttpResponse.json({ message: READBACK });
      }),
    );

    await expect(
      reschedule({
        ...IDENTITY,
        appointment_for: "Department",
        appointment_date: "2026-11-21",
        department: "MED-1",
      }),
    ).resolves.toEqual(READBACK);
    expect(body).toEqual({
      ...IDENTITY,
      appointment_date: "2026-11-21",
      department: "MED-1",
    });
  });

  it("rejects a department-only reschedule readback with a different date", async () => {
    server.use(
      http.post(`${URL}.reschedule`, () =>
        HttpResponse.json({
          message: { ...READBACK, appointment_date: "2026-11-22" },
        }),
      ),
    );
    await expect(
      reschedule({
        ...IDENTITY,
        appointment_for: "Department",
        appointment_date: "2026-11-21",
        department: "MED-1",
      }),
    ).rejects.toMatchObject({ kind: "uncertain" });
  });

  it("posts a service-unit-only reschedule", async () => {
    let body: unknown;
    server.use(
      http.post(`${URL}.reschedule`, async ({ request }) => {
        body = await request.json();
        return HttpResponse.json({ message: READBACK });
      }),
    );

    await expect(
      reschedule({
        ...IDENTITY,
        appointment_for: "Service Unit",
        appointment_date: "2026-11-21",
        service_unit: "Room A",
      }),
    ).resolves.toEqual(READBACK);
    expect(body).toEqual({
      ...IDENTITY,
      appointment_date: "2026-11-21",
      service_unit: "Room A",
    });
  });

  it("refuses a mixed reschedule selection without dispatching", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch");
    await expect(
      reschedule({
        ...IDENTITY,
        appointment_for: "Department",
        appointment_date: "2026-11-21",
        department: "MED-1",
        service_unit: "Room A",
      } as never),
    ).rejects.toBeInstanceOf(AppointmentChangeError);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("posts cancel with only identity and revision", async () => {
    let body: unknown;
    server.use(
      http.post(`${URL}.cancel`, async ({ request }) => {
        body = await request.json();
        return HttpResponse.json({
          message: { ...READBACK, status: "Cancelled" },
        });
      }),
    );

    await expect(cancel(IDENTITY)).resolves.toEqual({
      ...READBACK,
      status: "Cancelled",
    });
    expect(body).toEqual(IDENTITY);
  });

  it.each([
    ["a malformed result", { appointment_id: "APT-1", modified: "wrong" }],
    [
      "a different appointment identity",
      { ...READBACK, appointment_id: "APT-2" },
    ],
    ["an extra result field", { ...READBACK, patient: "PAT-1" }],
    [
      "a cancelled result with the wrong status",
      { ...READBACK, status: "Scheduled" },
    ],
  ])("reports %s from cancel as uncertain", async (_label, result) => {
    server.use(
      http.post(`${URL}.cancel`, () => HttpResponse.json({ message: result })),
    );
    await expect(cancel(IDENTITY)).rejects.toMatchObject({ kind: "uncertain" });
  });

  it.each([
    [409, "STALE_VERSION", "stale"],
    [409, "SLOT_UNAVAILABLE", "unavailable"],
    [409, "WRITE_UNCERTAIN", "uncertain"],
    [409, "UNKNOWN", "uncertain"],
    [422, "SLOT_UNAVAILABLE", "uncertain"],
    [404, "STALE_VERSION", "uncertain"],
    [404, "NOT_FOUND", "uncertain"],
    [500, "STALE_VERSION", "uncertain"],
    [500, "SERVER", "uncertain"],
    [401, "AUTH", "denied"],
    [403, "FORBIDDEN", "denied"],
  ] as const)(
    "maps HTTP %i top-level code %s to %s without retrying",
    async (status, code, kind) => {
      let requests = 0;
      server.use(
        http.post(`${URL}.reschedule`, () => {
          requests++;
          return HttpResponse.json({ code }, { status });
        }),
      );

      await expect(
        reschedule({
          ...IDENTITY,
          appointment_for: "Department",
          appointment_date: "2026-11-21",
          department: "MED-1",
        }),
      ).rejects.toMatchObject({ kind });
      expect(requests).toBe(1);
    },
  );

  it("treats an ambiguous nested error code as uncertain", async () => {
    server.use(
      http.post(`${URL}.cancel`, () =>
        HttpResponse.json(
          { message: { code: "STALE_VERSION" } },
          { status: 409 },
        ),
      ),
    );
    await expect(cancel(IDENTITY)).rejects.toMatchObject({ kind: "uncertain" });
  });

  it.each([
    ["options", () => options({ ...IDENTITY, field: "practitioner", txt: "" })],
    [
      "availability",
      () =>
        availability({
          ...IDENTITY,
          appointment_date: "2026-11-21",
          practitioner: "PR-1",
          department: null,
        }),
    ],
  ] as const)(
    "maps a stale 409 for %s without retrying",
    async (methodName, call) => {
      let requests = 0;
      server.use(
        http.post(`${URL}.${methodName}`, () => {
          requests++;
          return HttpResponse.json({ code: "STALE_VERSION" }, { status: 409 });
        }),
      );
      await expect(call()).rejects.toMatchObject({ kind: "stale" });
      expect(requests).toBe(1);
    },
  );

  it("fails closed without a CSRF token and never dispatches", async () => {
    session.token = null;
    const fetchMock = vi.spyOn(globalThis, "fetch");
    await expect(cancel(IDENTITY)).rejects.toMatchObject({ kind: "denied" });
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("treats a lost write response as uncertain and never retries", async () => {
    const fetchMock = vi
      .spyOn(globalThis, "fetch")
      .mockRejectedValue(new Error("network"));
    await expect(cancel(IDENTITY)).rejects.toMatchObject({ kind: "uncertain" });
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("reports a dispatched write abort as uncertain", async () => {
    const controller = new AbortController();
    controller.abort();
    const fetchMock = vi
      .spyOn(globalThis, "fetch")
      .mockRejectedValue(new DOMException("Aborted", "AbortError"));
    await expect(cancel(IDENTITY, controller.signal)).rejects.toMatchObject({
      kind: "uncertain",
    });
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("reports a response-body abort on a write as uncertain", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => {
        throw new DOMException("Aborted", "AbortError");
      },
    } as unknown as Response);
    await expect(cancel(IDENTITY)).rejects.toMatchObject({
      kind: "uncertain",
    });
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("preserves caller cancellation for reads", async () => {
    const controller = new AbortController();
    controller.abort();
    vi.spyOn(globalThis, "fetch").mockRejectedValue(
      new DOMException("Aborted", "AbortError"),
    );
    await expect(
      options(
        { ...IDENTITY, field: "practitioner", txt: "" },
        controller.signal,
      ),
    ).rejects.toMatchObject({ name: "AbortError" });
  });

  it("preserves response-body cancellation for reads", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => {
        throw new DOMException("Aborted", "AbortError");
      },
    } as unknown as Response);
    await expect(
      options({ ...IDENTITY, field: "practitioner", txt: "" }),
    ).rejects.toMatchObject({ name: "AbortError" });
  });
});
