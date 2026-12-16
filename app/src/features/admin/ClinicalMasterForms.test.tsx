import { act, fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { RequireSession } from "../../app/guards";
import { appRoutes } from "../../app/router";
import { ROUTES } from "../../app/routes";
import { LOCALE_KEY } from "../../i18n/locale-storage";
import { server } from "../../test/msw/server";
import { NATIVE_BOOTSTRAP } from "../../test/network-spy";
import { renderWithDataRouter, renderWithFixtures, setViewport } from "../../test/render";
import { clearNativeCsrfToken } from "../../transport/native/session";
import { AdminClinicalPage } from "./AdminClinicalPage";

const rpc = "/api/method/clinic_ui.api.clinical_master_forms.";
const practitioner = {
  name: "HLC-PRAC-0001",
  modified: "2026-12-08 12:00:00.123456",
  item: "CONSULT-OLD",
  rate: 350,
};
const lab = {
  name: "External blood panel",
  department: "Pathology",
  item_code: "EXT-PANEL",
  item_group: "Services",
  rate: 425.5,
};

beforeEach(() => {
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  localStorage.setItem(LOCALE_KEY, "en");
});

afterEach(() => {
  vi.unstubAllEnvs();
  vi.restoreAllMocks();
  clearNativeCsrfToken();
  localStorage.removeItem(LOCALE_KEY);
  sessionStorage.clear();
});

function open(enrolled = true, epoch = "native-epoch") {
  server.use(http.get(NATIVE_BOOTSTRAP, () => HttpResponse.json({
    message: {
      mode: "live", sessionEpoch: epoch, csrfToken: "native-csrf",
      user: { id: "admin@example.test", displayName: "Admin", roles: ["ADM"] },
      ...(enrolled ? { eligibleWorkspaces: ["ADM"] } : {}),
      capabilities: enrolled ? {} : { "write.admin.master": "enabled" },
    },
  })));
  return renderWithFixtures(<RequireSession><AdminClinicalPage /></RequireSession>, {
    role: "ADM",
    path: ROUTES.adminClinical,
  });
}

function record(method: string, reply: () => Response) {
  const calls: unknown[] = [];
  server.use(http.post(`${rpc}${method}`, async ({ request }) => {
    calls.push({
      body: await request.json(),
      workspace: request.headers.get("X-Clinic-Workspace"),
      epoch: request.headers.get("X-Clinic-Session-Epoch"),
      csrf: request.headers.get("X-Frappe-CSRF-Token"),
    });
    return reply();
  }));
  return calls;
}

async function loadPractitioner(user: ReturnType<typeof userEvent.setup>) {
  const form = within(await screen.findByRole("region", { name: "Practitioner consultation charge" }));
  await user.type(form.getByLabelText("Practitioner record name"), practitioner.name);
  await user.click(form.getByRole("button", { name: "Load practitioner" }));
  return form;
}

async function fillLab(user: ReturnType<typeof userEvent.setup>) {
  const form = within(await screen.findByRole("region", { name: "External lab test template" }));
  await user.type(form.getByLabelText("Test Name"), lab.name);
  await user.type(form.getByLabelText("Department"), lab.department);
  await user.type(form.getByLabelText("Item Code"), lab.item_code);
  await user.type(form.getByLabelText("Item Group"), lab.item_group);
  await user.type(form.getByLabelText("Rate"), String(lab.rate));
  return form;
}

it("loads the exact practitioner and saves only both charge fields against the loaded version", async () => {
  const loads = record("practitioner", () => HttpResponse.json({ message: practitioner }));
  const writes = record("save_practitioner", () => HttpResponse.json({ message: { name: practitioner.name } }));
  const user = userEvent.setup();
  open();
  const form = await loadPractitioner(user);
  const item = await form.findByLabelText("Out Patient Consulting Charge Item");
  const rate = form.getByLabelText("Out Patient Consulting Charge");
  expect(item).toHaveValue(practitioner.item);
  expect(rate).toHaveValue(practitioner.rate);
  expect(form.getByLabelText("Last modified")).toHaveValue(practitioner.modified);
  await user.clear(item);
  await user.type(item, "CONSULT-NEW");
  await user.clear(rate);
  await user.type(rate, "500");
  await user.click(form.getByRole("button", { name: "Save consultation charge" }));
  expect(await form.findByText(`Saved consultation charge for ${practitioner.name}.`)).toBeVisible();
  const headers = { workspace: "ADM", epoch: "native-epoch", csrf: "native-csrf" };
  expect(loads).toEqual([{ ...headers, body: { name: practitioner.name } }]);
  expect(writes).toEqual([{ ...headers, body: {
    name: practitioner.name, modified: practitioner.modified, item: "CONSULT-NEW", rate: 500,
  } }]);
  expect(Object.values(sessionStorage)).not.toContain("pending");
});

it("retains only an anonymous pending marker across a fresh page lifetime", async () => {
  let pendingAtDispatch = false;
  const writes = record("create_lab", () => {
    pendingAtDispatch = Object.values(sessionStorage).includes("pending");
    return HttpResponse.json({ code: "WRITE_UNCERTAIN" }, { status: 409 });
  });
  const user = userEvent.setup();
  const page = open();
  const form = await fillLab(user);
  const keysBeforeWrite = Object.keys(sessionStorage);
  await user.click(form.getByRole("button", { name: "Create lab test template" }));
  expect(await form.findByRole("alert")).toHaveTextContent("Could not confirm the result.");
  expect(pendingAtDispatch).toBe(true);
  const newEntries = Object.entries(sessionStorage).filter(([key]) => !keysBeforeWrite.includes(key));
  expect(newEntries).toHaveLength(1);
  expect(newEntries[0]?.[1]).toBe("pending");
  for (const text of ["admin@example.test", "native-epoch", "native-csrf", ...Object.values(lab).map(String)]) {
    expect(JSON.stringify(newEntries)).not.toContain(text);
  }
  page.unmount();
  vi.resetModules();
  const [{ AppProviders }, { RequireSession: FreshGuard }, { AdminClinicalPage: FreshPage }] = await Promise.all([
    import("../../app/providers"), import("../../app/guards"), import("./AdminClinicalPage"),
  ]);
  render(<MemoryRouter initialEntries={[ROUTES.adminClinical]}>
    <AppProviders><FreshGuard><FreshPage /></FreshGuard></AppProviders>
  </MemoryRouter>);
  const freshLab = within(await screen.findByRole("region", { name: "External lab test template" }));
  expect(freshLab.getByRole("alert")).toHaveTextContent("Could not confirm the result.");
  expect(freshLab.getByRole("button", { name: "Create lab test template" })).toBeDisabled();
  const freshPractitioner = within(screen.getByRole("region", { name: "Practitioner consultation charge" }));
  expect(freshPractitioner.getByRole("button", { name: "Load practitioner" })).toBeEnabled();
  expect(writes).toHaveLength(1);
});

it("does not dispatch a practitioner update if tab storage refuses the pending marker", async () => {
  record("practitioner", () => HttpResponse.json({ message: practitioner }));
  const writes = record("save_practitioner", () => HttpResponse.json({ message: { name: practitioner.name } }));
  const user = userEvent.setup();
  open();
  const form = await loadPractitioner(user);
  const rate = await form.findByLabelText("Out Patient Consulting Charge");
  await user.clear(rate);
  await user.type(rate, "500");
  vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
    throw new DOMException("Storage unavailable", "QuotaExceededError");
  });
  const save = form.getByRole("button", { name: "Save consultation charge" });
  await user.click(save);
  expect(await form.findByRole("alert")).toHaveTextContent("This tab can’t store or check write status.");
  expect(save).toBeDisabled();
  expect(writes).toHaveLength(0);
});

it("uses only native external lab setup fields and requires Department", async () => {
  const writes = record("create_lab", () => HttpResponse.json({ message: { name: lab.name } }));
  const user = userEvent.setup();
  open();
  const form = await fillLab(user);
  const department = form.getByLabelText("Department");
  expect(department).toBeRequired();
  await user.clear(department);
  const create = form.getByRole("button", { name: "Create lab test template" });
  await user.click(create);
  expect(writes).toHaveLength(0);
  await user.type(department, lab.department);
  await user.click(create);
  expect(await form.findByText(`Created lab test template ${lab.name}.`)).toBeVisible();
  expect(writes).toEqual([{
    body: lab, workspace: "ADM", epoch: "native-epoch", csrf: "native-csrf",
  }]);
});

it("shows permission denied after the endpoint refuses a practitioner read", async () => {
  record("practitioner", () => HttpResponse.json({}, { status: 403 }));
  open();
  const form = await loadPractitioner(userEvent.setup());
  expect(await form.findByRole("alert")).toHaveTextContent("You don’t have permission for this action.");
  expect(form.queryByRole("button", { name: "Save consultation charge" })).not.toBeInTheDocument();
});

it("does not use generic master capability to open dedicated forms without ADM enrollment", async () => {
  open(false);
  const form = within(await screen.findByRole("region", { name: "External lab test template" }));
  expect(form.getByText("This form requires an enrolled Clinic Admin workspace.")).toBeVisible();
  expect(form.queryByRole("button")).not.toBeInTheDocument();
});

it("does not show success or allow another lab submit after an explicit permission denial", async () => {
  const writes = record("create_lab", () => HttpResponse.json({ code: "FORBIDDEN" }, { status: 403 }));
  const user = userEvent.setup();
  open();
  const form = await fillLab(user);
  const create = form.getByRole("button", { name: "Create lab test template" });
  await user.click(create);
  expect(await form.findByRole("alert")).toHaveTextContent("You don’t have permission for this action.");
  expect(create).toBeDisabled();
  expect(writes).toHaveLength(1);
  expect(form.queryByText(/Created lab test template/)).not.toBeInTheDocument();
  expect(Object.values(sessionStorage)).not.toContain("pending");
});

it("locks an ambiguous lab write without showing success or submitting again", async () => {
  const writes = record("create_lab", () => HttpResponse.json({ message: {} }));
  const user = userEvent.setup();
  open();
  const form = await fillLab(user);
  const create = form.getByRole("button", { name: "Create lab test template" });
  // Keep a reference to the form to exercise the submit guard, not just disabled button behavior.
  const element = create.closest("form")!;
  await user.click(create);
  expect(await form.findByRole("alert")).toHaveTextContent("Could not confirm the result.");
  expect(create).toBeDisabled();
  fireEvent.submit(element);
  expect(writes).toHaveLength(1);
  expect(form.queryByText(/Created lab test template/)).not.toBeInTheDocument();
});

it("lets staff search after an uncertain lab create without proving or replaying that create", async () => {
  let createCalls = 0;
  record("create_lab", () => {
    createCalls++;
    return HttpResponse.json({ message: {} });
  });
  const match = { name: lab.name, itemCode: lab.item_code };
  record("search_labs", () => HttpResponse.json({ message: { items: [match], hasNext: false } }));
  record("lab_details", () => HttpResponse.json({
    message: { ...match, department: lab.department, disabled: false, referencePrice: null },
  }));
  const user = userEvent.setup();
  setViewport(1440);
  sessionStorage.setItem("clinic.workspace", "native-epoch:ADM");
  server.use(http.get(NATIVE_BOOTSTRAP, ({ request }) => {
    const role = new URL(request.url).searchParams.get("workspace");
    return HttpResponse.json({ message: {
      mode: "live", sessionEpoch: "native-epoch", csrfToken: "native-csrf",
      user: { id: "admin@example.test", displayName: "Admin", roles: role ? [role] : [] },
      eligibleWorkspaces: ["ADM", "REC"], capabilities: {},
      ...(role ? { labCatalogueRead: true } : {}),
    } });
  }));
  const { router } = renderWithDataRouter(appRoutes, { role: "ADM", initialEntries: [ROUTES.adminClinical] });
  const form = await fillLab(user);
  const create = form.getByRole("button", { name: "Create lab test template" });
  await user.click(create);
  expect(await form.findByRole("alert")).toHaveTextContent(
    "Couldn’t confirm the save. Don’t submit again. You can search separately, but a match doesn’t confirm this submission.",
  );
  const catalogue = within(screen.getByRole("region", { name: "Find external lab tests" }));
  await user.type(catalogue.getByLabelText("Test name or item code"), "blood{Enter}");
  await user.click(await catalogue.findByRole("button", { name: /EXT-PANEL/ }));
  expect(await catalogue.findByText(lab.department)).toBeVisible();
  expect(create).toBeDisabled();
  fireEvent.submit(create.closest("form")!);
  expect(createCalls).toBe(1);

  await user.click(screen.getByRole("button", { name: "Account" }));
  await user.click(screen.getByRole("button", { name: "Switch workspace" }));
  await user.click(await screen.findByRole("button", { name: "Receptionist" }));
  await user.click(await screen.findByText("More", { selector: "summary" }));
  await user.click(await screen.findByRole("link", { name: "Find external lab tests" }));
  expect(await screen.findByLabelText("Test name or item code")).toHaveValue("");
  expect(screen.queryByText(lab.name)).not.toBeInTheDocument();
  expect(screen.queryByRole("region", { name: "External lab test template" })).not.toBeInTheDocument();

  await user.click(screen.getByRole("button", { name: "Account" }));
  await user.click(screen.getByRole("button", { name: "Switch workspace" }));
  await user.click(await screen.findByRole("button", { name: "Administrator" }));
  await screen.findByTestId("admin-home");
  await act(async () => { await router.navigate(ROUTES.adminClinical); });
  const locked = await screen.findByRole("button", { name: "Create lab test template" });
  expect(locked).toBeDisabled();
  fireEvent.submit(locked.closest("form")!);
  expect(createCalls).toBe(1);
});

it("does not treat an uncertain 409 as a safely reloadable practitioner conflict", async () => {
  record("practitioner", () => HttpResponse.json({ message: practitioner }));
  const writes = record("save_practitioner", () => HttpResponse.json({ code: "WRITE_UNCERTAIN" }, { status: 409 }));
  const user = userEvent.setup();
  open(true, "uncertain-practitioner");
  const form = await loadPractitioner(user);
  const rate = await form.findByLabelText("Out Patient Consulting Charge");
  await user.clear(rate);
  await user.type(rate, "500");
  const save = form.getByRole("button", { name: "Save consultation charge" });
  await user.click(save);
  expect(await form.findByRole("alert")).toHaveTextContent("Could not confirm the result.");
  expect(save).toBeDisabled();
  expect(form.getByRole("button", { name: "Load practitioner" })).toBeDisabled();
  expect(writes).toHaveLength(1);
});

it("requires a fresh practitioner load after a stale version", async () => {
  record("practitioner", () => HttpResponse.json({ message: practitioner }));
  record("save_practitioner", () => HttpResponse.json({ code: "STALE_VERSION" }, { status: 409 }));
  const user = userEvent.setup();
  open();
  const form = await loadPractitioner(user);
  const rate = await form.findByLabelText("Out Patient Consulting Charge");
  await user.clear(rate);
  await user.type(rate, "500");
  await user.click(form.getByRole("button", { name: "Save consultation charge" }));
  expect(await form.findByRole("alert")).toHaveTextContent("Reload the practitioner before editing again.");
  expect(form.queryByRole("button", { name: "Save consultation charge" })).not.toBeInTheDocument();
  expect(form.getByRole("button", { name: "Load practitioner" })).toBeEnabled();
  expect(Object.values(sessionStorage)).not.toContain("pending");
});
