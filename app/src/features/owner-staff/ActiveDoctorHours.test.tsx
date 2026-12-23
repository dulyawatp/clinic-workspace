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
  fireEvent.change(get("active-hours-day"), { target: { value: slot.day } });
  fireEvent.change(get("active-hours-from"), { target: { value: slot.from_time } });
  fireEvent.change(get("active-hours-to"), { target: { value: slot.to_time } });
  fireEvent.change(get("active-hours-duration"), { target: { value: String(slot.duration) } });
  fireEvent.change(get("active-hours-maximum"), { target: { value: String(slot.maximum_appointments) } });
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
  expect(screen.getByText(/repeats every week/i)).toBeVisible();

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
