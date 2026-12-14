import { fireEvent, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { appRoutes } from "../../app/router";
import { ROUTES } from "../../app/routes";
import { LOCALE_KEY } from "../../i18n/locale-storage";
import { server } from "../../test/msw/server";
import { NATIVE_BOOTSTRAP } from "../../test/network-spy";
import { renderWithDataRouter } from "../../test/render";

const method = "/api/method/clinic_ui.api.encounters.";
const ref = "wsa1_0123456789abcdef0123456789abcdef_0123456789abcdef_abcdefghijklmnop";
const empty = { state: "available", complete: true, items: [] };
const visit = { id: "ENC-LAB", modified: "lab-version-1", docstatus: 0, symptoms: [], diagnoses: [] };
const initial = {
  context: { appointment: "APT-LAB", patient: "PAT-LAB", practitioner: "PRAC-LAB", status: "Open" },
  encounter: visit,
  notes: { state: "available", items: [], next_offset: null },
  medications: empty, procedures: empty, lab_tests: empty, can_issue: true,
};
const first = { id: "TEST-BLOOD-07", label: "Complete blood count" };
const second = { id: "TEST-IRON-42", label: "Iron studies" };
const reply = (message: unknown) => HttpResponse.json({ message });

function openVisit() {
  return renderWithDataRouter(appRoutes, {
    initialEntries: [ROUTES.linkedVisit(ref, visit.id)], role: "DOC", sessionMode: "live",
  });
}

beforeEach(() => {
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  localStorage.setItem(LOCALE_KEY, "en");
  sessionStorage.clear();
  server.use(
    http.get(NATIVE_BOOTSTRAP, () => reply({
      mode: "live", sessionEpoch: "lab-test-epoch",
      user: { id: "native|doc", displayName: "Native Doctor", roles: ["DOC"] },
      eligibleWorkspaces: ["DOC"], capabilities: { "read.patient": "enabled", "read.appointment": "read_only" },
      csrfToken: "native-csrf",
    })),
    http.get(`${method}open_for_appointment`, () => reply(initial)),
    http.get(`${method}open_billing_for_appointment`, () => new HttpResponse(null, { status: 417 })),
    http.get("/api/method/clinic_ui.api.lab_reports.list_for_encounter", () => new HttpResponse(null, { status: 403 })),
  );
});

afterEach(() => {
  vi.unstubAllEnvs();
  localStorage.removeItem(LOCALE_KEY);
  sessionStorage.clear();
});

it("requires every Lab template, saves exact selected IDs once, and reads back separately from reports", async () => {
  const writes = vi.fn();
  const issue = vi.fn(() => new HttpResponse(null, { status: 500 }));
  const status = vi.fn(() => new HttpResponse(null, { status: 500 }));
  const saved = {
    ...initial, encounter: { ...visit, modified: "lab-version-2" },
    lab_tests: { ...empty, items: [
      { id: "LAB-ORDER-1", lab_test_code: first.id, issued: false },
      { id: "LAB-ORDER-2", lab_test_code: second.id, issued: false },
    ] },
  };
  let current: typeof initial | typeof saved = initial;
  server.use(
    http.get(`${method}open_for_appointment`, () => reply(current)),
    http.get(`${method}lab_choices`, () => reply({ items: [first, second], complete: true })),
    http.post(`${method}save_linked`, async ({ request }) => {
      writes(await request.json());
      current = saved;
      return reply(saved);
    }),
    http.post(`${method}complete_linked`, issue),
    http.get(`${method}linked_status`, status),
  );
  const user = userEvent.setup();
  const page = openVisit();
  const add = await screen.findByRole("button", { name: "Add lab test" });
  const save = screen.getByRole("button", { name: "Save draft" });
  await user.click(add);
  await user.click(await screen.findByRole("button", { name: `${first.label} · ${first.id}` }));
  await user.click(add);
  expect(save).toBeDisabled();
  await user.click(await screen.findByRole("button", { name: `${second.label} · ${second.id}` }));
  fireEvent.click(save);
  fireEvent.click(save);
  expect(await screen.findByText("Draft saved.")).toBeVisible();
  expect(writes.mock.calls).toEqual([[{
    appointment_ref: ref, expected_version: "lab-version-1", clinical: { lab_tests: ["TEST-BLOOD-07", "TEST-IRON-42"] },
  }]]);
  page.unmount();
  openVisit();
  expect(await screen.findByText("TEST-BLOOD-07")).toBeVisible();
  expect(screen.getByText("TEST-IRON-42")).toBeVisible();
  expect(await screen.findByText("You don’t have access to these lab reports.")).toBeVisible();
  await user.click(screen.getByRole("button", { name: "Review & submit" }));
  const review = within(screen.getByRole("group", { name: "Review & submit" }));
  expect(review.getByText("TEST-BLOOD-07")).toBeVisible();
  expect(review.getByText("TEST-IRON-42")).toBeVisible();
  expect(review.getByText("Submitting can issue lab orders. It does not create lab results.")).toBeVisible();
  expect(writes).toHaveBeenCalledTimes(1);
  expect(issue).not.toHaveBeenCalled();
  expect(status).not.toHaveBeenCalled();
});

it.each([
  ["denied", 403, "Marley did not allow this lookup."],
  ["unavailable", 500, "Lab templates are unavailable right now."],
  ["empty", 200, "No matching lab templates."],
] as const)("distinguishes %s Lab choices and never accepts typed text as a template", async (_state, status, message) => {
  const write = vi.fn(() => new HttpResponse(null, { status: 500 }));
  const fallback = vi.fn(() => new HttpResponse(null, { status: 500 }));
  server.use(
    http.get(`${method}lab_choices`, () => status === 200
      ? reply({ items: [], complete: true }) : new HttpResponse(null, { status })),
    http.get("/api/resource/Lab%20Test%20Template", fallback),
    http.post(`${method}save_linked`, write),
  );
  openVisit();
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "Add lab test" }));
  await user.type(screen.getByRole("searchbox", { name: "Lab test template" }), "Not selected");
  expect(await screen.findByText(message)).toBeVisible();
  expect(screen.getByRole("button", { name: "Save draft" })).toBeDisabled();
  expect(screen.getByRole("button", { name: "Review & submit" })).toBeDisabled();
  expect(write).not.toHaveBeenCalled();
  expect(fallback).not.toHaveBeenCalled();
});
