import { useQueryClient } from "@tanstack/react-query";
import { act, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { useState } from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { nativeWriteMarkerOwner, useSession } from "../../app/SessionProvider";
import { LOCALE_KEY } from "../../i18n/locale-storage";
import { server } from "../../test/msw/server";
import { NATIVE_BOOTSTRAP } from "../../test/network-spy";
import { renderWithFixtures } from "../../test/render";
import { LiveAppointmentPage } from "./LiveAppointmentPage";
import { liveAppointmentQueryKey } from "./live-appointment";

const rpc = "/api/method/";
const view = `${rpc}clinic_ui.api.appointments.view`;
const lab = `${rpc}clinic_ui.api.lab_reports.`;
const photo = `${rpc}clinic_photos.api.visit_photos.`;
const capture = `${rpc}clinic_photos.api.visit_upload.`;
const options = `${rpc}clinic_photos.api.visit_options.capture_options`;
const appointment = "APT-production";
const detail = {
  appointment_id: appointment, patient_number: "HLC-PAT-2026-00001",
  patient_display_name: "Synthetic Reception Patient", appointment_date: "2026-11-20",
  appointment_time: "09:30:00", status: "Open", modified: "2026-11-20 09:00:00.000001",
  can_reschedule: false, can_checkin: false,
};
const eligible = { ...detail, reception_intake_eligible: true };
const reply = (message: unknown) => HttpResponse.json({ message });
const deny = () => new HttpResponse(null, { status: 403 });
const receipt = {
  id: "F-LAB-1", name: "Synthetic report.pdf", sizeBytes: 9, uploadedBy: "synthetic-reception",
  uploadedAt: "2026-11-20 09:07:00.000001", downloadUrl: "/private/files/Synthetic%20report.pdf?fid=F-LAB-1",
};
const png = Uint8Array.from([137, 80, 78, 71, 13, 10, 26, 10, 0]);

function bootstrap(role: "REC" | "DOC") {
  server.use(http.get(NATIVE_BOOTSTRAP, () => reply({
    mode: "live", sessionEpoch: "production-epoch", csrfToken: "native-csrf",
    user: { id: "native|u1", displayName: "Synthetic Staff", roles: [role] },
    eligibleWorkspaces: ["REC", "DOC"], capabilities: { "read.appointment": "enabled" },
  })));
}

function recordIntakeRequests() {
  const requests: string[] = [];
  const listener = ({ request }: { request: Request }) => {
    const path = new URL(request.url).pathname;
    if (path.startsWith(lab) || path.startsWith(`${rpc}clinic_photos.api.`)) requests.push(path);
  };
  server.events.on("request:start", listener);
  return { requests, stop: () => server.events.removeListener("request:start", listener) };
}

async function payload(request: Request) {
  expect(request.headers.get("X-Clinic-Workspace")).toBe("REC");
  expect(request.headers.get("X-Clinic-Session-Epoch")).toBe("production-epoch");
  expect(request.headers.get("X-Frappe-CSRF-Token")).toBe("native-csrf");
  expect(new URL(request.url).search).toBe("");
  return ((await request.json()) as { payload: unknown }).payload;
}

beforeEach(() => {
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  localStorage.setItem(LOCALE_KEY, "en");
  bootstrap("REC");
  server.use(http.get(`${rpc}clinic_ui.api.reception_checkin.eligibility`, deny));
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllEnvs();
  localStorage.removeItem(LOCALE_KEY);
});

it.each([detail.patient_number, null])("uses the confirmed appointment ID for native Lab upload and Before capture/status with patient number %j", async (patient_number) => {
  const { requests, stop } = recordIntakeRequests();
  const labLists = vi.fn();
  const ownReads = vi.fn();
  const photoWrites = vi.fn();
  const photoStatus = vi.fn();
  let uploaded = false;
  let saved = false;
  server.use(
    http.get(view, ({ request }) => {
      expect(new URL(request.url).searchParams.get("workspace_appointment_id")).toBe(appointment);
      return reply({ ...eligible, patient_number });
    }),
    http.get(`${lab}list_for_appointment`, ({ request }) => {
      labLists(Object.fromEntries(new URL(request.url).searchParams));
      return reply({ items: uploaded ? [receipt] : [], nextOffset: null });
    }),
    http.post(options, async ({ request }) => {
      expect(await payload(request)).toEqual({ appointment });
      return reply({
        has_active_consent: true, can_grant: false, can_revoke: true,
        can_capture_before: !saved, can_capture_after: true,
      });
    }),
    http.post(`${photo}read_own_before`, async ({ request }) => {
      ownReads(await payload(request));
      return deny();
    }),
    http.post(`${capture}capture`, async ({ request }) => {
      photoWrites(await payload(request));
      return HttpResponse.error();
    }),
    http.post(`${capture}capture_status`, async ({ request }) => {
      photoStatus(await payload(request));
      saved = true;
      return reply({ state: "saved" });
    }),
  );
  // Read actual FormData before Node/MSW clones jsdom's multipart stream.
  const fetch = globalThis.fetch;
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    if (input !== `${lab}upload` || init?.method !== "POST") return fetch(input, init);
    expect(new Headers(init.headers).get("X-Clinic-Workspace")).toBe("REC");
    expect(new Headers(init.headers).get("X-Frappe-CSRF-Token")).toBe("native-csrf");
    const body = init.body as FormData;
    expect([...body.keys()]).toEqual(["appointment_ref", "file"]);
    expect(body.get("appointment_ref")).toBe(appointment);
    expect(body.get("file")).toMatchObject({ name: receipt.name, type: "application/pdf", size: 9 });
    uploaded = true;
    return Response.json({ message: receipt });
  });
  try {
    renderWithFixtures(<LiveAppointmentPage id={appointment} />);
    const user = userEvent.setup();
    expect(await screen.findByText(detail.patient_display_name)).toBeVisible();
    if (patient_number === null) {
      expect(screen.queryByText("Patient number")).not.toBeInTheDocument();
      expect(screen.queryByText(/^\s*null\s*$/i)).not.toBeInTheDocument();
    } else {
      expect(screen.getByText(patient_number)).toBeVisible();
    }
    for (const value of [appointment, detail.appointment_date, detail.appointment_time, detail.status])
      expect(screen.getByText(value)).toBeVisible();
    expect(screen.queryByText(detail.modified)).not.toBeInTheDocument();
    await user.upload(await screen.findByLabelText("Lab report file"), new File(
      ["%PDF-test"], receipt.name, { type: "application/pdf" },
    ));
    await user.click(screen.getByRole("button", { name: "Upload lab report" }));
    expect(await screen.findByText("Lab report uploaded.")).toBeVisible();
    expect(await screen.findByText(receipt.name)).toBeVisible();
    expect(labLists.mock.calls).toEqual([[{ appointment_ref: appointment, offset: "0" }], [{ appointment_ref: appointment, offset: "0" }]]);

    await user.upload(await screen.findByLabelText("Before photo file"), new File([png], "before.png", { type: "image/png" }));
    await user.type(screen.getByLabelText("Body area"), "Left cheek");
    await user.type(screen.getByLabelText("Viewpoint"), "Front");
    await user.click(screen.getByRole("button", { name: "Save Before photo" }));
    const check = await screen.findByRole("button", { name: "Check upload status" });
    expect(photoWrites).toHaveBeenCalledExactlyOnceWith({
      appointment, slot: "Before", body_area: "Left cheek", viewpoint: "Front",
      request_key: expect.any(String), image_base64: "iVBORw0KGgoA",
    });
    expect(photoStatus).not.toHaveBeenCalled();
    await user.click(check);
    expect(await screen.findByText("Photo saved.")).toBeVisible();
    expect(photoStatus).toHaveBeenCalledExactlyOnceWith({
      appointment, slot: "Before", request_key: photoWrites.mock.calls[0]?.[0].request_key,
    });
    expect(photoWrites).toHaveBeenCalledTimes(1);
    expect(ownReads).toHaveBeenCalledWith({ appointment });
    expect(screen.queryByRole("button", { name: "View Before photo" })).not.toBeInTheDocument();
    expect(screen.queryByLabelText("After photo file")).not.toBeInTheDocument();
    expect(requests.every((path) => [
      `${lab}list_for_appointment`, options, `${photo}read_own_before`,
      `${capture}capture`, `${capture}capture_status`,
    ].includes(path))).toBe(true);
  } finally {
    stop();
  }
});

it.each([
  ["REC", detail],
  ["DOC", eligible],
] as const)("keeps controls absent for %s without an eligible REC detail", async (role, body) => {
  bootstrap(role);
  server.use(http.get(view, () => reply(body)));
  const { requests, stop } = recordIntakeRequests();
  try {
    renderWithFixtures(<LiveAppointmentPage id={appointment} />);
    expect(await screen.findByText(detail.patient_display_name)).toBeVisible();
    expect(screen.queryByRole("region", { name: "Lab reports" })).not.toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "2 · Before image" })).not.toBeInTheDocument();
    expect(requests).toEqual([]);
  } finally {
    stop();
  }
});

it("does not reveal denied Lab/Before content or a carried After upload", async () => {
  server.use(
    http.get(view, () => reply(eligible)),
    http.get(`${lab}list_for_appointment`, deny),
    http.post(`${photo}read_own_before`, deny),
    http.post(options, () => reply({
      has_active_consent: true, can_grant: false, can_revoke: true,
      can_capture_before: false, can_capture_after: true,
    })),
  );
  const { requests, stop } = recordIntakeRequests();
  function WithAfterMarker() {
    const client = useQueryClient();
    const { session } = useSession();
    const [mounted, setMounted] = useState(false);
    const owner = nativeWriteMarkerOwner(session);
    return mounted ? <LiveAppointmentPage id={appointment} /> :
      <button disabled={!owner} onClick={() => {
        client.setQueryData(["visit-photo-activity", owner, appointment], {
          revision: 0, upload: { marker: Symbol(), state: "unknown", slot: "After", key: "synthetic-after-key" },
        });
        setMounted(true);
      }}>Open appointment with carried marker</button>;
  }
  try {
    renderWithFixtures(<WithAfterMarker />);
    const open = screen.getByRole("button", { name: "Open appointment with carried marker" });
    await waitFor(() => expect(open).toBeEnabled());
    await userEvent.setup().click(open);
    expect(await screen.findByText("You don’t have access to these lab reports.")).toBeVisible();
    expect(await screen.findByText("Same-visit photo status is not available here.")).toBeVisible();
    expect(await screen.findByRole("button", { name: "Revoke consent" })).toBeVisible();
    expect(screen.queryByRole("button", { name: "Check upload status" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "View Before photo" })).not.toBeInTheDocument();
    expect(screen.queryByLabelText("After photo file")).not.toBeInTheDocument();
    expect(screen.queryByRole("link", { name: /download/i })).not.toBeInTheDocument();
    expect(requests.sort()).toEqual([`${lab}list_for_appointment`, options, `${photo}read_own_before`].sort());
  } finally {
    stop();
  }
});

it("does not mount intake from a previously eligible detail while an off-queue refresh is pending", async () => {
  let resolveRefresh!: () => void;
  const pending = new Promise<void>((resolve) => { resolveRefresh = resolve; });
  const refresh = vi.fn();
  server.use(http.get(view, async () => {
    refresh();
    await pending;
    return reply({ ...detail, status: "Closed" });
  }));
  const { requests, stop } = recordIntakeRequests();
  function CachedDetail() {
    const client = useQueryClient();
    const { session, authGeneration, status } = useSession();
    const [mounted, setMounted] = useState(false);
    return mounted ? <LiveAppointmentPage id={appointment} /> :
      <button disabled={status !== "authenticated"} onClick={() => {
        client.setQueryData(liveAppointmentQueryKey(session?.mode, authGeneration, appointment, true), eligible);
        setMounted(true);
      }}>Open cached appointment</button>;
  }
  try {
    renderWithFixtures(<CachedDetail />);
    const open = screen.getByRole("button", { name: "Open cached appointment" });
    await waitFor(() => expect(open).toBeEnabled());
    await userEvent.setup().click(open);
    await waitFor(() => expect(refresh).toHaveBeenCalledTimes(1));
    expect(screen.getByText(detail.patient_display_name)).toBeVisible();
    expect(screen.queryByRole("region", { name: "Lab reports" })).not.toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "2 · Before image" })).not.toBeInTheDocument();
    await act(async () => resolveRefresh());
    expect(await screen.findByText("Closed")).toBeVisible();
    expect(screen.queryByRole("button", { name: "Upload lab report" })).not.toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "2 · Before image" })).not.toBeInTheDocument();
    expect(requests).toEqual([]);
  } finally {
    resolveRefresh();
    stop();
  }
});
