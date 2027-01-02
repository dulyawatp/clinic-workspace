import { useQueryClient } from "@tanstack/react-query";
import {
  cleanup,
  fireEvent,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { ROUTES } from "../../app/routes";
import { LOCALE_KEY } from "../../i18n/locale-storage";
import { installDialogMethods } from "../../test/dialog";
import { server } from "../../test/msw/server";
import { NATIVE_BOOTSTRAP } from "../../test/network-spy";
import { renderWithFixtures, setViewport } from "../../test/render";
import { AppointmentPage } from "./AppointmentPage";

const rpc = "/api/method/clinic_ui.api.";
const base = `${rpc}reception_appointment_changes.`;
const id = "APT-reception-changes";
const original = {
  appointment_id: id,
  patient_number: null,
  patient_display_name: "Synthetic patient",
  appointment_date: "2026-12-29",
  appointment_time: "09:30:00",
  status: "Checked In",
  modified: "2026-12-29 09:00:00.000001",
  can_reschedule: true,
  can_cancel: true,
  can_checkin: false,
  appointment_for: "Practitioner",
  practitioner: { id: "PR-1", label: "Dr A" },
  department: { id: "DEP-1", label: "General medicine" },
  service_unit: { id: "UNIT-1", label: "Room 1" },
  site_today: "2026-12-29",
};
const caps = {
  "read.appointment": "enabled",
  "write.appointment.reschedule": "enabled",
  "write.appointment.cancel": "enabled",
};
const slot = {
  appointment_time: "10:00:00",
  end_time: "10:30:00",
  service_unit: "UNIT-1",
  service_unit_label: "Room 1",
};
const reply = (message: unknown) => HttpResponse.json({ message });
const body = (request: Request) => request.json();
const target = { appointment_id: id, base_modified: original.modified };
let record: Omit<typeof original, "practitioner" | "department"> & {
  practitioner?: typeof original.practitioner;
  department?: typeof original.department;
};
const detailReads = vi.fn<() => void>();
let restoreDialog: () => void;
let session: number;

function bootstrap(capabilities = caps, role = "REC") {
  server.use(
    http.get(NATIVE_BOOTSTRAP, () =>
      reply({
        mode: "live",
        sessionEpoch: `changes-epoch-${session}`,
        csrfToken: "native-csrf",
        user: {
          id: "native|reception",
          displayName: "Synthetic Reception",
          roles: [role],
        },
        eligibleWorkspaces: ["REC", "DOC"],
        capabilities,
      }),
    ),
  );
}

function ReloadDetail() {
  const client = useQueryClient();
  return (
    <button
      type="button"
      onClick={() =>
        void client.invalidateQueries({ queryKey: ["live-appointment"] })
      }
    >
      Refresh test detail
    </button>
  );
}

function mount() {
  return renderWithFixtures(
    <>
      <ReloadDetail />
      <Routes>
        <Route path={ROUTES.appointmentPattern} element={<AppointmentPage />} />
      </Routes>
    </>,
    { path: ROUTES.appointment(id) },
  );
}

let serial = 0;
beforeEach(() => {
  session = ++serial;
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  localStorage.setItem(LOCALE_KEY, "en");
  restoreDialog = installDialogMethods();
  record = { ...original };
  detailReads.mockClear();
  bootstrap();
  server.use(
    http.get(`${rpc}appointments.view`, () => {
      detailReads();
      return reply(record);
    }),
    http.get(
      `${rpc}reception_checkin.eligibility`,
      () => new HttpResponse(null, { status: 403 }),
    ),
    http.post(`${base}options`, () => reply({ options: [] })),
    http.post(`${base}availability`, () => reply({ slots: [slot] })),
  );
});

afterEach(() => {
  cleanup();
  restoreDialog();
  localStorage.removeItem(LOCALE_KEY);
  vi.unstubAllEnvs();
  setViewport(1440);
});

async function chooseSlot() {
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "Reschedule" }));
  const date = screen.getByLabelText("Appointment date");
  expect(date).toHaveAttribute("min", original.site_today);
  fireEvent.change(date, { target: { value: "2026-12-30" } });
  const option = await screen.findByRole("option", {
    name: "10:00–10:30 · Room 1",
  });
  await user.selectOptions(screen.getByLabelText("Schedule window"), option);
  return screen.getByRole("button", { name: "Save new schedule" });
}

function result() {
  const {
    appointment_id,
    appointment_date,
    appointment_time,
    status,
    modified,
  } = record;
  return {
    appointment_id,
    appointment_date,
    appointment_time,
    status,
    modified,
  };
}

it("reschedules Checked In once, announces saved status, and refreshes detail", async () => {
  const writes = vi.fn();
  server.use(
    http.post(`${base}reschedule`, async ({ request }) => {
      writes(await body(request));
      record = {
        ...record,
        appointment_date: "2026-12-30",
        appointment_time: slot.appointment_time,
        modified: "2026-12-29 09:00:00.000002",
      };
      return reply(result());
    }),
  );
  mount();
  const save = await chooseSlot();
  expect(
    screen.getAllByText("No estimated visit end is available."),
  ).toHaveLength(2);
  fireEvent.click(save);
  fireEvent.click(save);
  expect(
    await screen.findByText(/Appointment rescheduled.*Checked in/),
  ).toBeInTheDocument();
  expect(writes.mock.calls).toEqual([
    [
      {
        ...target,
        appointment_date: "2026-12-30",
        practitioner: "PR-1",
        department: "DEP-1",
        appointment_time: "10:00:00",
        service_unit: "UNIT-1",
      },
    ],
  ]);
  await waitFor(() => expect(detailReads).toHaveBeenCalledTimes(2));
  expect(screen.queryByText(/Saved visit end:/)).not.toBeInTheDocument();
});

it("shows queue window notes instead of an estimated or saved end", async () => {
  server.use(
    http.post(`${base}availability`, () =>
      reply({ slots: [{ ...slot, visit_end_time: null }] }),
    ),
    http.post(`${base}reschedule`, () => {
      record = {
        ...record,
        appointment_date: "2026-12-30",
        appointment_time: slot.appointment_time,
        modified: "2026-12-29 09:00:00.000002",
      };
      return reply({ ...result(), visit_end_time: null });
    }),
  );
  const user = userEvent.setup();
  mount();
  const save = await chooseSlot();
  expect(
    screen.getAllByText(/check-in queue window, not a guaranteed start time/),
  ).toHaveLength(2);
  expect(screen.queryByText(/estimated visit end/i)).not.toBeInTheDocument();
  await user.click(save);
  expect(
    await screen.findByRole("button", { name: "Reschedule" }),
  ).toBeEnabled();
  expect(screen.getByText(/Appointment rescheduled/)).toBeInTheDocument();
  expect(screen.queryByText(/Saved visit end:/)).not.toBeInTheDocument();
});

it.each(["read-only", "closed", "DOC"] as const)(
  "shows no change controls for %s detail",
  async (mode) => {
    if (mode === "DOC") bootstrap(caps, mode);
    else
      record = {
        ...record,
        can_reschedule: false,
        can_cancel: false,
        status: mode === "closed" ? "Closed" : record.status,
      };
    mount();
    await screen.findByText("Synthetic patient");
    expect(
      screen.queryByRole("button", { name: "Reschedule" }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "Cancel appointment" }),
    ).not.toBeInTheDocument();
  },
);

it("gates each action independently on bootstrap capability", async () => {
  bootstrap({ ...caps, "write.appointment.cancel": "denied" });
  mount();
  expect(
    await screen.findByRole("button", { name: "Reschedule" }),
  ).toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: "Cancel appointment" }),
  ).not.toBeInTheDocument();
});

it("requires explicit cancellation, offers a safe escape, and refreshes its confirmed result", async () => {
  const writes = vi.fn();
  server.use(
    http.post(`${base}cancel`, async ({ request }) => {
      writes(await body(request));
      record = {
        ...record,
        status: "Cancelled",
        can_reschedule: false,
        can_cancel: false,
        modified: "2026-12-29 09:00:00.000004",
      };
      return reply(result());
    }),
  );
  const user = userEvent.setup();
  mount();
  const open = await screen.findByRole("button", {
    name: "Cancel appointment",
  });
  await user.click(open);
  let dialog = screen.getByRole("dialog", { name: "Cancel appointment?" });
  const keep = within(dialog).getByRole("button", { name: "Keep appointment" });
  expect(keep).toHaveFocus();
  await user.click(keep);
  expect(open).toHaveFocus();
  expect(writes).not.toHaveBeenCalled();
  await user.click(open);
  dialog = screen.getByRole("dialog", { name: "Cancel appointment?" });
  await user.click(
    within(dialog).getByRole("button", { name: "Confirm cancellation" }),
  );
  expect(
    await screen.findByText(/Appointment cancelled.*Cancelled/),
  ).toBeInTheDocument();
  expect(writes.mock.calls).toEqual([[target]]);
  await waitFor(() => expect(detailReads).toHaveBeenCalledTimes(2));
});

it("discards stale draft and reloads before another change", async () => {
  server.use(
    http.post(`${base}reschedule`, () => {
      record = { ...record, modified: "2026-12-29 09:00:00.000003" };
      return HttpResponse.json({ code: "STALE_VERSION" }, { status: 409 });
    }),
  );
  const user = userEvent.setup();
  mount();
  await user.click(await chooseSlot());
  expect(
    await screen.findByText(/changed since you opened it/i),
  ).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Reload appointment" }));
  await waitFor(() => expect(detailReads).toHaveBeenCalledTimes(2));
  await user.click(await screen.findByRole("button", { name: "Reschedule" }));
  expect(screen.getByLabelText("Appointment date")).toHaveValue(
    original.appointment_date,
  );
  expect(
    screen.getByRole("button", { name: "Save new schedule" }),
  ).toBeDisabled();
});

it("refreshes a changed slot without carrying previous selection", async () => {
  let taken = false;
  server.use(
    http.post(`${base}reschedule`, () => {
      taken = true;
      return HttpResponse.json({ code: "SLOT_UNAVAILABLE" }, { status: 409 });
    }),
    http.post(`${base}availability`, () =>
      reply({ slots: taken ? [] : [slot] }),
    ),
  );
  const user = userEvent.setup();
  mount();
  await user.click(await chooseSlot());
  expect(
    await screen.findByText(/selected time is no longer available/i),
  ).toBeInTheDocument();
  expect(screen.getByLabelText("Appointment date")).toHaveValue("2026-12-30");
  expect(screen.getByLabelText("Schedule window")).toHaveValue("");
  expect(
    screen.getByRole("button", { name: "Save new schedule" }),
  ).toBeDisabled();
});

it("keeps lost response unresolved across remount and offers readback without a replay", async () => {
  const writes = vi.fn();
  server.use(
    http.post(`${base}cancel`, () => {
      writes();
      return HttpResponse.error();
    }),
  );
  const user = userEvent.setup();
  const page = mount();
  await user.click(
    await screen.findByRole("button", { name: "Cancel appointment" }),
  );
  await user.click(
    screen.getByRole("button", { name: "Confirm cancellation" }),
  );
  await screen.findByText(/Could not confirm whether the change was saved/i);
  page.unmount();
  mount();
  await user.click(
    await screen.findByRole("button", { name: "Check appointment" }),
  );
  await waitFor(() => expect(detailReads.mock.calls.length).toBeGreaterThan(2));
  expect(
    screen.queryByRole("button", { name: "Reschedule" }),
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: "Cancel appointment" }),
  ).not.toBeInTheDocument();
  expect(writes).toHaveBeenCalledTimes(1);
});

it("offers Thai labels and safe confirmation on a narrow viewport", async () => {
  setViewport(390);
  localStorage.setItem(LOCALE_KEY, "th");
  record = { ...record, practitioner: undefined };
  const user = userEvent.setup();
  mount();
  await user.click(await screen.findByRole("button", { name: "เลื่อนนัด" }));
  expect(
    screen.getByText("เลือกวันที่นัดใหม่และแพทย์เพื่อดูเวลาที่ว่าง"),
  ).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "ปิดโดยไม่บันทึก" }));
  await user.click(screen.getByRole("button", { name: "ยกเลิกนัดหมาย" }));
  expect(
    within(screen.getByRole("dialog", { name: "ยกเลิกนัดหมายหรือไม่" })).getByRole(
      "button",
      { name: "เก็บนัดหมายเดิม" },
    ),
  ).toHaveFocus();
});

it.each([
  ["Department", "Department", "department", "DEP-2"],
  ["Service Unit", "Service unit", "service_unit", "UNIT-2"],
] as const)(
  "moves a %s appointment without a practitioner or time",
  async (type, label, field, selected) => {
    record = { ...record, appointment_for: type };
    const writes = vi.fn();
    const lookups = vi.fn();
    server.use(
      http.post(`${base}options`, async ({ request }) => {
        lookups(await body(request));
        return reply({ options: [{ id: selected, label: "New destination" }] });
      }),
      http.post(`${base}reschedule`, async ({ request }) => {
        writes(await body(request));
        record = {
          ...record,
          appointment_date: "2026-12-30",
          modified: "2026-12-29 09:00:00.000005",
        };
        return reply(result());
      }),
    );
    const user = userEvent.setup();
    mount();
    await user.click(await screen.findByRole("button", { name: "Reschedule" }));
    fireEvent.change(screen.getByLabelText("Appointment date"), {
      target: { value: "2026-12-30" },
    });
    await screen.findByRole("option", { name: "New destination" });
    await user.selectOptions(screen.getByLabelText(label), selected);
    expect(screen.queryByLabelText("Schedule window")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Doctor")).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Save new schedule" }));
    expect(
      await screen.findByText(/Appointment rescheduled/),
    ).toBeInTheDocument();
    expect(lookups.mock.calls).toEqual([[{ ...target, field, txt: "" }]]);
    expect(writes.mock.calls).toEqual([
      [{ ...target, appointment_date: "2026-12-30", [field]: selected }],
    ]);
  },
);

it("keeps lost cancellation unresolved for an equivalent revision, then recognizes changed Cancelled", async () => {
  const writes = vi.fn();
  server.use(
    http.post(`${base}cancel`, () => {
      writes();
      record = {
        ...record,
        status: "Cancelled",
        modified: "2026-12-29T09:00:00.000001",
        can_reschedule: false,
        can_cancel: false,
      };
      return HttpResponse.error();
    }),
  );
  const user = userEvent.setup();
  mount();
  await user.click(
    await screen.findByRole("button", { name: "Cancel appointment" }),
  );
  await user.click(
    screen.getByRole("button", { name: "Confirm cancellation" }),
  );
  await screen.findByText(/Could not confirm whether the change was saved/i);
  expect(
    screen.queryByText(/now shows the requested change/),
  ).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Check appointment" }));
  expect(
    await screen.findByText(/does not confirm the requested change/),
  ).toBeInTheDocument();
  expect(
    screen.queryByText(/now shows the requested change/),
  ).not.toBeInTheDocument();
  record = { ...record, modified: "2026-12-29 09:00:00.000006" };
  await user.click(screen.getByRole("button", { name: "Check appointment" }));
  expect(
    await screen.findByText(/now shows the requested change.*Cancelled/),
  ).toBeInTheDocument();
  expect(writes).toHaveBeenCalledTimes(1);
});

function pending() {
  let release = () => {};
  const wait = new Promise<void>((resolve) => {
    release = resolve;
  });
  return { wait, release };
}

function enableCheckIn() {
  record = { ...record, status: "Open" };
  server.use(
    http.get(`${rpc}reception_checkin.eligibility`, () =>
      reply(
        record.status === "Open"
          ? { eligible: true, confirmation: "checked-token" }
          : { eligible: false },
      ),
    ),
  );
}

async function submitCheckIn(user: ReturnType<typeof userEvent.setup>) {
  await user.click(await screen.findByRole("button", { name: "Check in" }));
  await user.click(screen.getByRole("button", { name: "Confirm check-in" }));
}

it("blocks appointment changes while check-in is pending or uncertain, including across remount", async () => {
  enableCheckIn();
  const wait = pending();
  const checkIn = vi.fn();
  server.use(
    http.post(`${rpc}reception_checkin.submit`, async () => {
      checkIn();
      await wait.wait;
      return HttpResponse.error();
    }),
  );
  const user = userEvent.setup();
  const page = mount();
  await screen.findByRole("button", { name: "Reschedule" });
  await submitCheckIn(user);
  expect(
    screen.queryByRole("button", { name: "Reschedule" }),
  ).not.toBeInTheDocument();
  page.unmount();
  mount();
  expect(
    await screen.findByText(/Checking in this appointment/),
  ).toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: "Cancel appointment" }),
  ).not.toBeInTheDocument();
  wait.release();
  expect(
    await screen.findByText(/Check-in could not be confirmed/),
  ).toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: "Reschedule" }),
  ).not.toBeInTheDocument();
  expect(checkIn).toHaveBeenCalledTimes(1);
});

it("checks an uncertain check-in without writing again, and unlocks only for a changed Checked In revision", async () => {
  enableCheckIn();
  const writes = vi.fn();
  server.use(
    http.post(`${rpc}reception_checkin.submit`, () => {
      writes();
      return HttpResponse.error();
    }),
  );
  const user = userEvent.setup();
  mount();
  await submitCheckIn(user);
  expect(
    await screen.findByText(/Check-in could not be confirmed/),
  ).not.toHaveTextContent("Frappe");
  const check = () => screen.getByRole("button", { name: "Check appointment" });
  record = {
    ...record,
    status: "Checked In",
    modified: "2026-12-29T09:00:00.000001",
  };
  fireEvent.click(check());
  fireEvent.click(check());
  await waitFor(() => expect(check()).toBeEnabled());
  expect(detailReads).toHaveBeenCalledTimes(2);
  expect(
    screen.queryByRole("button", { name: "Reschedule" }),
  ).not.toBeInTheDocument();
  record = {
    ...record,
    status: "Open",
    modified: "2026-12-29 09:00:00.000002",
  };
  await user.click(check());
  await waitFor(() => expect(check()).toBeEnabled());
  expect(
    screen.queryByRole("button", { name: "Reschedule" }),
  ).not.toBeInTheDocument();
  record = {
    ...record,
    status: "Checked In",
    modified: "2026-12-29 09:00:00.000003",
  };
  await user.click(check());
  expect(
    await screen.findByRole("button", { name: "Reschedule" }),
  ).toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: "Check appointment" }),
  ).not.toBeInTheDocument();
  expect(
    screen
      .getAllByRole("status")
      .some((element) => element.textContent === "Checked in"),
  ).toBe(true);
  expect(detailReads).toHaveBeenCalledTimes(4);
  expect(writes).toHaveBeenCalledTimes(1);
});

it("does not permit check-in while an appointment change is pending or uncertain", async () => {
  enableCheckIn();
  const wait = pending();
  server.use(
    http.post(`${base}cancel`, async () => {
      await wait.wait;
      return HttpResponse.error();
    }),
  );
  const user = userEvent.setup();
  mount();
  await screen.findByRole("button", { name: "Check in" });
  await user.click(
    await screen.findByRole("button", { name: "Cancel appointment" }),
  );
  await user.click(
    screen.getByRole("button", { name: "Confirm cancellation" }),
  );
  expect(
    screen.queryByRole("button", { name: "Check in" }),
  ).not.toBeInTheDocument();
  wait.release();
  await screen.findByText(/Could not confirm whether the change was saved/);
  expect(
    screen.queryByRole("button", { name: "Check in" }),
  ).not.toBeInTheDocument();
});

it("reads fresh detail after successful check-in, keeps intake mounted, and retains success feedback", async () => {
  enableCheckIn();
  const wait = pending();
  server.use(
    http.get(`${rpc}appointments.view`, async () => {
      detailReads();
      if (record.status === "Checked In") await wait.wait;
      return reply({ ...record, reception_intake_eligible: true });
    }),
    http.post(`${rpc}reception_checkin.submit`, () => {
      record = {
        ...record,
        status: "Checked In",
        modified: "2026-12-29 09:00:00.000009",
      };
      return reply({ appointment_id: id, status: "Checked In" });
    }),
    http.get(`${rpc}lab_reports.list_for_appointment`, () =>
      reply({ items: [], nextOffset: null }),
    ),
    http.post(
      "/api/method/clinic_photos.api.visit_options.capture_options",
      () =>
        reply({
          has_active_consent: false,
          can_grant: false,
          can_revoke: false,
          can_capture_before: false,
          can_capture_after: false,
        }),
    ),
    http.post(
      "/api/method/clinic_photos.api.visit_photos.read_own_before",
      () => new HttpResponse(null, { status: 403 }),
    ),
  );
  const user = userEvent.setup();
  mount();
  const lab = await screen.findByRole("heading", { name: "Lab reports" });
  const photos = screen.getByRole("heading", {
    name: "Confirm patient & hand off",
  });
  try {
    await submitCheckIn(user);
    await waitFor(() => expect(detailReads).toHaveBeenCalledTimes(2));
    expect(lab).toBeInTheDocument();
    expect(photos).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "Reschedule" }),
    ).not.toBeInTheDocument();
  } finally {
    wait.release();
  }
  expect(
    await screen.findByRole("button", { name: "Reschedule" }),
  ).toBeInTheDocument();
  expect(
    screen
      .getAllByRole("status")
      .some((status) => status.textContent === "Checked in"),
  ).toBe(true);
  expect(lab).toBeInTheDocument();
  expect(photos).toBeInTheDocument();
});

it("shows the estimated end in selection and review, then shows the receipt end only for the verified revision", async () => {
  const post = pending();
  const preWriteRead = pending();
  server.use(
    http.post(`${base}availability`, () =>
      reply({ slots: [{ ...slot, visit_end_time: "10:45" }] }),
    ),
    http.get(`${rpc}appointments.view`, async () => {
      detailReads();
      const snapshot = record;
      if (detailReads.mock.calls.length === 2) await preWriteRead.wait;
      return reply(snapshot);
    }),
    http.post(`${base}reschedule`, async () => {
      await post.wait;
      return reply({
        ...result(),
        appointment_date: "2026-12-30",
        appointment_time: "10:00:00",
        modified: "2026-12-29 09:00:00.000007",
        visit_end_time: "10:50",
      });
    }),
  );
  const user = userEvent.setup();
  mount();
  try {
    const save = await chooseSlot();
    expect(
      screen.getByText("Schedule window: 10:00–10:30 · Room 1"),
    ).toBeInTheDocument();
    expect(screen.getByLabelText("Schedule window")).toHaveAccessibleDescription(
      "Estimated visit end: 10:45",
    );
    expect(screen.getAllByText("Estimated visit end: 10:45")).toHaveLength(2);
    await user.click(save);
    await user.click(
      screen.getByRole("button", { name: "Refresh test detail" }),
    );
    await waitFor(() => expect(detailReads).toHaveBeenCalledTimes(2));
    post.release();
    await waitFor(() => expect(detailReads).toHaveBeenCalledTimes(3));
    await screen.findByText(/Appointment rescheduled/);
    expect(screen.queryByText(/Saved visit end:/)).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "Reschedule" }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "Cancel appointment" }),
    ).not.toBeInTheDocument();
    // ISO revision and minute-only start still match the receipt.
    record = {
      ...record,
      appointment_date: "2026-12-30",
      appointment_time: "10:00",
      modified: "2026-12-29T09:00:00.000007",
    };
    await user.click(
      screen.getByRole("button", { name: "Reload appointment" }),
    );
    expect(
      await screen.findByRole("button", { name: "Reschedule" }),
    ).toBeInTheDocument();
    expect(screen.getByText("Saved visit end: 10:50")).toBeInTheDocument();
    record = {
      ...record,
      appointment_date: "2026-12-31",
      modified: "2026-12-29 09:00:00.000008",
    };
    await user.click(
      screen.getByRole("button", { name: "Refresh test detail" }),
    );
    expect(await screen.findByText("2026-12-31")).toBeInTheDocument();
    expect(screen.queryByText(/Saved visit end:/)).not.toBeInTheDocument();
  } finally {
    post.release();
    preWriteRead.release();
  }
});

it.each([
  ["date", { appointment_date: "2026-12-31" }, "2026-12-31"],
  ["start", { appointment_time: "10:00:01" }, "10:00:01"],
  [
    "cancelled status",
    { status: "Cancelled", can_cancel: false, can_reschedule: false },
    "Cancelled",
  ],
] as const)(
  "suppresses saved timing when same-revision detail contradicts the receipt by %s",
  async (_field, detail, text) => {
    const writes = vi.fn();
    server.use(
      http.post(`${base}reschedule`, () => {
        writes();
        record = {
          ...record,
          appointment_date: "2026-12-30",
          appointment_time: "10:00:00",
          modified: "2026-12-29 09:00:00.000007",
        };
        const receipt = { ...result(), visit_end_time: "10:50" };
        record = { ...record, ...detail };
        return reply(receipt);
      }),
    );
    const user = userEvent.setup();
    mount();
    await user.click(await chooseSlot());
    expect(await screen.findByText(text)).toBeInTheDocument();
    const changes = within(
      screen.getByRole("region", { name: "Appointment changes" }),
    );
    await waitFor(() => {
      expect(changes.getByText(/Appointment rescheduled/)).toBeInTheDocument();
      expect(changes.queryByText("Loading…")).not.toBeInTheDocument();
      expect(
        changes.queryByRole("button", { name: "Reload appointment" }),
      ).not.toBeInTheDocument();
    });
    expect(changes.queryByText(/Saved visit end:/)).not.toBeInTheDocument();
    expect(writes).toHaveBeenCalledTimes(1);
    expect(detailReads).toHaveBeenCalledTimes(2);
  },
);

it.each(["automatic", "explicit"] as const)(
  "uses a neutral notice and unlocks when %s readback shows a newer revision than the receipt",
  async (mode) => {
    const newer = {
      ...original,
      modified: "2026-12-29T09:00:00.120001",
      appointment_date: "2026-12-31",
    };
    const writes = vi.fn();
    server.use(
      http.post(`${base}reschedule`, () => {
        writes();
        record =
          mode === "automatic"
            ? newer
            : { ...record, modified: "2026-12-29 09:00:00.119999" };
        return reply({
          ...result(),
          appointment_date: "2026-12-30",
          appointment_time: "10:00:00",
          modified: "2026-12-29 09:00:00.120000",
          visit_end_time: "10:45",
        });
      }),
    );
    const user = userEvent.setup();
    mount();
    await user.click(await chooseSlot());
    if (mode === "explicit") {
      expect(
        await screen.findByText(/details are not up to date yet/),
      ).toBeInTheDocument();
      expect(screen.queryByText(/Saved visit end:/)).not.toBeInTheDocument();
      expect(
        screen.queryByRole("button", { name: "Reschedule" }),
      ).not.toBeInTheDocument();
      record = newer;
      await user.click(
        screen.getByRole("button", { name: "Reload appointment" }),
      );
    }
    expect(
      await screen.findByText(/updated since it was saved/i),
    ).toBeInTheDocument();
    expect(
      screen.queryByText(/Appointment rescheduled to/),
    ).not.toBeInTheDocument();
    expect(screen.queryByText(/Saved visit end:/)).not.toBeInTheDocument();
    expect(screen.getByText("2026-12-31")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Reschedule" })).toBeEnabled();
    expect(writes).toHaveBeenCalledTimes(1);
  },
);

it("recognizes a lost practitioner move when Marley derives an unselected department", async () => {
  record = { ...record, department: undefined };
  const writes = vi.fn();
  server.use(
    http.post(`${base}availability`, () =>
      reply({ slots: [{ ...slot, visit_end_time: "10:45" }] }),
    ),
    http.post(`${base}reschedule`, async ({ request }) => {
      writes(await body(request));
      record = {
        ...record,
        appointment_date: "2026-12-30",
        appointment_time: "10:00:00",
        modified: "2026-12-29 09:00:00.000008",
        department: original.department,
      };
      return HttpResponse.error();
    }),
  );
  const user = userEvent.setup();
  mount();
  await user.click(await chooseSlot());
  await screen.findByText(/Could not confirm whether the change was saved/);
  await user.click(screen.getByRole("button", { name: "Check appointment" }));
  expect(
    await screen.findByText(/now shows the requested change/),
  ).toBeInTheDocument();
  expect(screen.queryByText(/Saved visit end:/)).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Reschedule" })).toBeEnabled();
  expect(writes.mock.calls).toEqual([
    [
      {
        ...target,
        appointment_date: "2026-12-30",
        practitioner: "PR-1",
        department: null,
        appointment_time: "10:00:00",
        service_unit: "UNIT-1",
      },
    ],
  ]);
});

it.each(["rights", "link", "label", "removed link"] as const)(
  "discards a draft when %s changes at the same revision",
  async (change) => {
    const user = userEvent.setup();
    mount();
    const oldSave = await chooseSlot();
    if (change === "rights") record = { ...record, can_reschedule: false };
    if (change === "link")
      record = { ...record, practitioner: { id: "PR-2", label: "Dr A" } };
    if (change === "label")
      record = {
        ...record,
        practitioner: { id: "PR-1", label: "Updated label" },
      };
    if (change === "removed link")
      record = { ...record, practitioner: undefined };
    await user.click(
      screen.getByRole("button", { name: "Refresh test detail" }),
    );
    await waitFor(() => expect(oldSave).not.toBeInTheDocument());
    record = { ...original };
    await user.click(
      screen.getByRole("button", { name: "Refresh test detail" }),
    );
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Reschedule" })).toBeEnabled(),
    );
    await user.click(screen.getByRole("button", { name: "Reschedule" }));
    expect(screen.getByLabelText("Appointment date")).toHaveValue(
      original.appointment_date,
    );
    expect(
      screen.getByRole("button", { name: "Save new schedule" }),
    ).toBeDisabled();
  },
);
