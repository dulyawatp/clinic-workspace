import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { LocaleProvider } from "../../i18n/LocaleProvider";
import { server } from "../../test/msw/server";
import { setClinicRequestContext } from "../../transport/native/frappe";
import { ActiveDoctorHours } from "./ActiveDoctorHours";

vi.mock("../../transport/native/session", async (importOriginal) => ({
  ...await importOriginal<typeof import("../../transport/native/session")>(),
  nativeCsrfToken: () => "test-csrf",
}));

const api = "http://localhost:5173/api/method/clinic_ui.api.active_doctor_hours";
const searchApi = `${api}.search`;
const detailApi = `${api}.detail`;
const addApi = `${api}.add_slot`;
const get = screen.getByTestId;
const query = screen.queryByTestId;
const find = screen.findByTestId;
const existingSlot = {
  day: "Friday",
  from_time: "17:00",
  to_time: "18:00",
  duration: 30,
  maximum_appointments: 2,
};
const newSlot = {
  day: "Wednesday",
  from_time: "10:00",
  to_time: "12:00",
  duration: 30,
  maximum_appointments: 4,
};
const hours = (practitioner: string, name: string) => ({
  practitioner,
  name,
  schedules: [{
    schedule: "Existing schedule",
    unit: "Appointment room",
    version: "v1",
    slots: [existingSlot],
  }],
});
const updated = {
  practitioner: "HP-2",
  name: "Dr. Ari",
  schedules: [{
    schedule: "Existing schedule",
    unit: "Appointment room",
    version: "v2",
    slots: [existingSlot, newSlot],
  }],
};

function renderHours(locale: "en" | "th" = "en") {
  return render(
    <LocaleProvider initial={locale}>
      <ActiveDoctorHours />
    </LocaleProvider>,
  );
}

function openAndSearch(search: string) {
  fireEvent.click(get("active-hours-open"));
  fireEvent.change(get("active-hours-query"), { target: { value: search } });
  fireEvent.click(get("active-hours-search"));
}

function fillSlot(slot = newSlot) {
  fireEvent.click(screen.getByRole("checkbox", { name: "Create Slots" }));
  fillWindow([slot.day], slot.from_time, slot.to_time, slot.duration);
  fireEvent.change(get("active-hours-maximum"), { target: { value: String(slot.maximum_appointments) } });
}

function fillWindow(days: string[], from: string, to: string, duration: number) {
  for (const day of days) fireEvent.click(screen.getByRole("checkbox", { name: day }));
  fireEvent.change(get("active-hours-from"), { target: { value: from } });
  fireEvent.change(get("active-hours-to"), { target: { value: to } });
  fireEvent.change(get("active-hours-duration"), { target: { value: String(duration) } });
}

async function openSchedule(detail = hours("HP-2", "Dr. Ari")) {
  server.use(
    http.post(searchApi, () => HttpResponse.json({
      message: { page: 1, items: [{ id: "HP-2", name: "Dr. Ari" }], hasNext: false },
    })),
    http.post(detailApi, () => HttpResponse.json({ message: detail })),
  );
  renderHours();
  openAndSearch("Ari");
  fireEvent.click(await find("active-hours-doctor"));
  fireEvent.change(await find("active-hours-schedule"), { target: { value: "Existing schedule" } });
}

const starts = ["09:00", "09:15", "09:30", "09:45"] as const;
const ends = ["09:15", "09:30", "09:45", "10:00"] as const;
const quarterHours = ["Monday", "Wednesday"].flatMap((day) =>
  starts.map((from_time, index) => ({
    day, from_time, to_time: ends[index]!, duration: 0, maximum_appointments: 0,
  })),
);

const additionContext = { practitioner: "HP-2", schedule: "Existing schedule", unit: "Appointment room", version: "v1" };

function captureBatch(saved: typeof newSlot[]) {
  const bodies: unknown[] = [];
  server.use(http.post(addApi, async ({ request }) => {
    bodies.push(await request.json());
    return HttpResponse.json({
      message: { ...updated, schedules: [{ ...updated.schedules[0]!, slots: [existingSlot, ...saved] }] },
    });
  }));
  return bodies;
}

beforeEach(() => {
  setClinicRequestContext({ workspace: "ADM", sessionEpoch: "active-epoch" });
});

afterEach(() => {
  setClinicRequestContext(undefined);
  vi.restoreAllMocks();
});

it("keeps same-name doctors explicit, reviews a weekly slot, saves once after double-click, and shows the exact receipt", async () => {
  const searchBodies: unknown[] = [];
  const detailBodies: unknown[] = [];
  const addBodies: unknown[] = [];
  let releaseAdd!: () => void;
  const addGate = new Promise<void>((resolve) => { releaseAdd = resolve; });
  const headers = new Headers();

  server.use(
    http.post(searchApi, async ({ request }) => {
      searchBodies.push(await request.json());
      headers.set("x-frappe-csrf-token", request.headers.get("x-frappe-csrf-token") ?? "");
      headers.set("x-clinic-workspace", request.headers.get("x-clinic-workspace") ?? "");
      headers.set("x-clinic-session-epoch", request.headers.get("x-clinic-session-epoch") ?? "");
      return HttpResponse.json({
        message: {
          page: 1,
          items: [
            { id: "HP-1", name: "Dr. Ari" },
            { id: "HP-2", name: "Dr. Ari" },
          ],
          hasNext: false,
        },
      });
    }),
    http.post(detailApi, async ({ request }) => {
      const body = await request.json() as { practitioner: string };
      detailBodies.push(body);
      return HttpResponse.json({ message: hours(body.practitioner, "Dr. Ari") });
    }),
    http.post(addApi, async ({ request }) => {
      addBodies.push(await request.json());
      await addGate;
      return HttpResponse.json({ message: updated });
    }),
  );

  renderHours();
  expect(query("active-hours-query")).not.toBeInTheDocument();
  fireEvent.click(get("active-hours-open"));
  expect(get("active-hours-query")).toHaveFocus();
  fireEvent.change(get("active-hours-query"), { target: { value: "Ari" } });
  fireEvent.click(get("active-hours-search"));
  fireEvent.click(get("active-hours-search"));

  const doctors = await screen.findAllByTestId("active-hours-doctor");
  expect(doctors).toHaveLength(2);
  expect(doctors[0]).toHaveTextContent("Dr. Ari");
  expect(doctors[0]).toHaveTextContent("HP-1");
  expect(doctors[1]).toHaveTextContent("Dr. Ari");
  expect(doctors[1]).toHaveTextContent("HP-2");
  expect(searchBodies).toEqual([{ page: 1, query: "Ari" }]);
  expect(detailBodies).toEqual([]);
  expect(query("active-hours-schedule")).not.toBeInTheDocument();
  expect(headers.get("x-frappe-csrf-token")).toBe("test-csrf");
  expect(headers.get("x-clinic-workspace")).toBe("ADM");
  expect(headers.get("x-clinic-session-epoch")).toBe("active-epoch");

  fireEvent.click(doctors[1]!);
  const schedule = await find("active-hours-schedule");
  expect(detailBodies).toEqual([{ practitioner: "HP-2" }]);
  expect(schedule).toHaveValue("");
  expect(screen.getByText(/Choose a schedule/i)).toBeInTheDocument();
  expect(query("active-hours-review")).not.toBeInTheDocument();

  fireEvent.change(schedule, { target: { value: "Existing schedule" } });
  expect(screen.getByText("Appointment room")).toBeVisible();
  const current = screen.getByText(/Friday.*17:00.*18:00.*30 min.*max 2/i);
  expect(current).toBeVisible();
  expect(screen.getByText(/repeat every week/i)).toBeVisible();

  fillSlot();
  const review = get("active-hours-review");
  expect(review).toBeEnabled();
  fireEvent.click(review);
  expect(addBodies).toEqual([]);
  expect(await find("active-hours-confirm")).toBeVisible();
  expect(screen.getByText(/Wednesday.*10:00.*12:00.*30 min.*max 4/i)).toBeVisible();

  const confirm = get("active-hours-confirm");
  fireEvent.click(confirm);
  fireEvent.click(confirm);
  await waitFor(() => expect(addBodies).toHaveLength(1));
  expect(addBodies[0]).toEqual({
    practitioner: "HP-2",
    schedule: "Existing schedule",
    unit: "Appointment room",
    version: "v1",
    slot: newSlot,
  });
  expect(query("active-hours-saved")).not.toBeInTheDocument();
  releaseAdd();

  const saved = await find("active-hours-saved");
  expect(saved).toBeVisible();
  expect(screen.getByText(/Wednesday.*10:00.*12:00/i)).toBeVisible();
  expect(screen.getByText(/Friday.*17:00.*18:00/i)).toBeVisible();
  expect(addBodies).toHaveLength(1);
  expect(query("active-hours-confirm")).not.toBeInTheDocument();
});

it("previews and sends eight complete timed rows for two weekdays in one request", async () => {
  const rows = quarterHours;
  const bodies = captureBatch(rows);
  await openSchedule();
  expect(screen.getByRole("checkbox", { name: "Create Slots" })).toBeChecked();
  expect(screen.getByRole("checkbox", { name: "Monday" })).not.toBeChecked();
  expect(get("active-hours-from")).toHaveValue("09:00");
  expect(get("active-hours-to")).toHaveValue("12:00");
  expect(get("active-hours-duration")).toHaveValue(15);
  expect(query("active-hours-maximum")).not.toBeInTheDocument();
  fillWindow(["Wednesday", "Monday"], "09:00", "10:05", 15);
  fireEvent.click(get("active-hours-review"));

  expect(bodies).toEqual([]);
  expect(screen.getAllByText(/(?:Monday|Wednesday).*15 min window/i)).toHaveLength(8);
  expect(screen.queryByText(/10:00–10:05/)).not.toBeInTheDocument();
  expect(screen.getByText(/does not set the visit length/i)).toBeVisible();
  const confirm = get("active-hours-confirm");
  fireEvent.click(confirm);
  fireEvent.click(confirm);
  expect(await find("active-hours-saved")).toBeVisible();
  expect(bodies).toEqual([{ ...additionContext, slots: rows }]);
});

it("shows the actual window span for a historical timed row with a positive duration", async () => {
  const detail = hours("HP-2", "Dr. Ari");
  detail.schedules[0]!.slots.push({
    day: "Monday", from_time: "09:00", to_time: "10:00", duration: 15, maximum_appointments: 0,
  });
  await openSchedule(detail);
  expect(screen.getByText(/Monday.*09:00–10:00.*60 min window/i)).toBeVisible();
  expect(screen.queryByText(/max 0/i)).not.toBeInTheDocument();
});

it("lists conflicts from other loaded schedules and requires acknowledgment after every review", async () => {
  const detail = hours("HP-2", "Dr. Ari");
  detail.schedules.push({
    schedule: "Other schedule", unit: "Other room", version: "v1",
    slots: [{ ...existingSlot, day: "Monday", from_time: "09:10", to_time: "09:20", duration: 5 }],
  });
  const rows = quarterHours.slice(2);
  const bodies = captureBatch(rows);
  await openSchedule(detail);
  fillWindow(["Monday", "Wednesday"], "09:00", "10:05", 15);
  fireEvent.click(get("active-hours-review"));

  expect(screen.getByText(/2 overlapping rows won’t be added/i)).toBeVisible();
  expect(screen.getByText(/Monday.*09:00–09:15/i)).toBeVisible();
  expect(screen.getByText(/Monday.*09:15–09:30/i)).toBeVisible();
  const acknowledge = () => screen.getByRole("checkbox", { name: /add only the remaining rows/i });
  expect(get("active-hours-confirm")).toBeDisabled();
  fireEvent.click(acknowledge());
  expect(get("active-hours-confirm")).toBeEnabled();
  fireEvent.click(screen.getByRole("button", { name: "Edit hours" }));
  expect(screen.getByRole("checkbox", { name: "Monday" })).toHaveFocus();
  fireEvent.click(get("active-hours-review"));
  expect(acknowledge()).not.toBeChecked();
  expect(get("active-hours-confirm")).toBeDisabled();
  expect(bodies).toEqual([]);
  fireEvent.click(acknowledge());
  fireEvent.click(get("active-hours-confirm"));
  expect(await find("active-hours-saved")).toBeVisible();
  expect(bodies).toEqual([{ ...additionContext, slots: rows }]);
});

it("blocks confirmation when every generated row overlaps", async () => {
  const bodies = captureBatch([]);
  await openSchedule();
  fillWindow(["Friday"], "17:00", "18:00", 30);
  fireEvent.click(get("active-hours-review"));
  expect(screen.getByRole("alert")).toHaveTextContent(/overlap/i);
  expect(query("active-hours-confirm")).not.toBeInTheDocument();
  expect(bodies).toEqual([]);
});

it("defaults queue capacity from the span and saves an edited max in one window per weekday", async () => {
  const rows = ["Monday", "Wednesday"].map((day) => ({
    day, from_time: "09:00", to_time: "10:05", duration: 12.5, maximum_appointments: 3,
  }));
  const bodies = captureBatch(rows);
  await openSchedule();
  fireEvent.click(screen.getByRole("checkbox", { name: "Create Slots" }));
  fillWindow(["Monday", "Wednesday"], "09:00", "10:05", 12.5);
  expect(get("active-hours-maximum")).toHaveValue(5);
  fireEvent.change(get("active-hours-maximum"), { target: { value: "6" } });
  fireEvent.click(get("active-hours-review"));
  expect(screen.getByRole("alert")).toHaveTextContent(/must fit/i);
  expect(query("active-hours-confirm")).not.toBeInTheDocument();
  fireEvent.change(get("active-hours-maximum"), { target: { value: "3" } });
  fireEvent.click(get("active-hours-review"));
  expect(screen.getAllByText(/09:00.*10:05.*12\.5 min.*max 3/i)).toHaveLength(2);
  expect(bodies).toEqual([]);
  fireEvent.click(get("active-hours-confirm"));
  expect(await find("active-hours-saved")).toBeVisible();
  expect(bodies).toEqual([{ ...additionContext, slots: rows }]);
});

it("ignores a stale search result after the query changes", async () => {
  let resolveFirst!: (response: Response) => void;
  let resolveSecond!: (response: Response) => void;
  const first = new Promise<Response>((resolve) => { resolveFirst = resolve; });
  const second = new Promise<Response>((resolve) => { resolveSecond = resolve; });
  const bodies: unknown[] = [];

  server.use(http.post(searchApi, async ({ request }) => {
    const body = await request.json() as { query?: string };
    bodies.push(body);
    return body.query === "Old" ? first : second;
  }));

  renderHours();
  openAndSearch("Old");
  await waitFor(() => expect(bodies).toEqual([{ page: 1, query: "Old" }]));
  fireEvent.change(get("active-hours-query"), { target: { value: "New" } });
  expect(query("active-hours-search")).toBeEnabled();
  fireEvent.click(get("active-hours-search"));
  await waitFor(() => expect(bodies).toEqual([
    { page: 1, query: "Old" },
    { page: 1, query: "New" },
  ]));

  resolveSecond(HttpResponse.json({
    message: { page: 1, items: [{ id: "HP-2", name: "Dr. New" }], hasNext: false },
  }));
  const doctors = await screen.findAllByTestId("active-hours-doctor");
  expect(doctors).toHaveLength(1);
  expect(doctors[0]).toHaveTextContent("Dr. New");

  await act(async () => {
    resolveFirst(HttpResponse.json({
      message: { page: 1, items: [{ id: "HP-1", name: "Dr. Old" }], hasNext: false },
    }));
  });
  expect(screen.queryByText("Dr. Old")).not.toBeInTheDocument();
  expect(screen.getByText("Dr. New")).toBeVisible();
});

it("ignores a stale doctor detail when another doctor is selected", async () => {
  let resolveFirst!: (response: Response) => void;
  let resolveSecond!: (response: Response) => void;
  const first = new Promise<Response>((resolve) => { resolveFirst = resolve; });
  const second = new Promise<Response>((resolve) => { resolveSecond = resolve; });
  const details: unknown[] = [];

  server.use(
    http.post(searchApi, () => HttpResponse.json({
      message: {
        page: 1,
        items: [{ id: "HP-1", name: "Dr. One" }, { id: "HP-2", name: "Dr. Two" }],
        hasNext: false,
      },
    })),
    http.post(detailApi, async ({ request }) => {
      const body = await request.json() as { practitioner: string };
      details.push(body);
      return body.practitioner === "HP-1" ? first : second;
    }),
  );

  renderHours();
  openAndSearch("Dr");
  const doctors = await screen.findAllByTestId("active-hours-doctor");
  fireEvent.click(doctors[0]!);
  await waitFor(() => expect(details).toEqual([{ practitioner: "HP-1" }]));
  fireEvent.click(doctors[1]!);
  await waitFor(() => expect(details).toEqual([
    { practitioner: "HP-1" },
    { practitioner: "HP-2" },
  ]));

  const oldHours = hours("HP-1", "Dr. One");
  oldHours.schedules[0]!.schedule = "Old schedule";
  resolveSecond(HttpResponse.json({ message: hours("HP-2", "Dr. Two") }));
  expect(await find("active-hours-schedule")).toHaveTextContent("Existing schedule");
  await act(async () => {
    resolveFirst(HttpResponse.json({ message: oldHours }));
  });
  expect(get("active-hours-schedule")).toHaveTextContent("Existing schedule");
  expect(get("active-hours-schedule")).not.toHaveTextContent("Old schedule");
});

it("keeps a stale save locked after conflict and does not resend", async () => {
  let addCalls = 0;
  server.use(
    http.post(searchApi, () => HttpResponse.json({
      message: { page: 1, items: [{ id: "HP-2", name: "Dr. Ari" }], hasNext: false },
    })),
    http.post(detailApi, () => HttpResponse.json({ message: hours("HP-2", "Dr. Ari") })),
    http.post(addApi, () => {
      addCalls += 1;
      return HttpResponse.json({ message: { code: "STALE_VERSION" } }, { status: 409 });
    }),
  );

  renderHours();
  openAndSearch("Ari");
  fireEvent.click(await find("active-hours-doctor"));
  fireEvent.change(await find("active-hours-schedule"), { target: { value: "Existing schedule" } });
  fillSlot();
  fireEvent.click(get("active-hours-review"));
  fireEvent.click(await find("active-hours-confirm"));

  const alert = await screen.findByRole("alert");
  expect(alert).toHaveTextContent(/changed|reload|stale/i);
  expect(query("active-hours-saved")).not.toBeInTheDocument();
  expect(query("active-hours-confirm")).not.toBeInTheDocument();
  expect(addCalls).toBe(1);
  fireEvent.click(get("active-hours-doctor"));
  await waitFor(() => expect(screen.queryByRole("alert")).not.toBeInTheDocument());
  expect(await find("active-hours-schedule")).toBeVisible();
});

it.each([
  { failure: "service error", response: () => new HttpResponse(null, { status: 503 }) },
  { failure: "receipt missing Friday", response: () => HttpResponse.json({
    message: { ...updated, schedules: [{ ...updated.schedules[0]!, slots: [newSlot] }] },
  }) },
])("does not resend or show saved after $failure", async ({ response }) => {
  let addCalls = 0;
  server.use(
    http.post(searchApi, () => HttpResponse.json({
      message: { page: 1, items: [{ id: "HP-2", name: "Dr. Ari" }], hasNext: false },
    })),
    http.post(detailApi, () => HttpResponse.json({ message: hours("HP-2", "Dr. Ari") })),
    http.post(addApi, () => {
      addCalls += 1;
      return response();
    }),
  );

  renderHours();
  openAndSearch("Ari");
  fireEvent.click(await find("active-hours-doctor"));
  fireEvent.change(await find("active-hours-schedule"), { target: { value: "Existing schedule" } });
  fillSlot();
  fireEvent.click(get("active-hours-review"));
  fireEvent.click(await find("active-hours-confirm"));

  expect(await screen.findByRole("alert")).toHaveTextContent(/not confirmed|couldn.t confirm|check/i);
  expect(query("active-hours-saved")).not.toBeInTheDocument();
  expect(query("active-hours-confirm")).not.toBeInTheDocument();
  expect(addCalls).toBe(1);
});
