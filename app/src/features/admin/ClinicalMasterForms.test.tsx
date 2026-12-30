import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { MemoryRouter } from "react-router-dom";
import { afterEach, assert, beforeEach, expect, it, vi } from "vitest";
import { RequireSession } from "../../app/guards";
import { appRoutes } from "../../app/router";
import { ROUTES } from "../../app/routes";
import { useSession } from "../../app/SessionProvider";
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
  const procedure = within(await screen.findByRole("region", { name: "Billable procedure template" }));
  expect(procedure.getByText("This form requires an enrolled Clinic Admin workspace.")).toBeVisible();
  expect(procedure.queryByRole("searchbox")).not.toBeInTheDocument();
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

const procedureInput = {
  name: "Wound check",
  description: `Inspect wound.\n${"Record the condition of the wound and surrounding skin. ".repeat(3)}\nReplace dressing.`,
  item: "SVC-002",
  item_group: "GROUP-02",
};
const procedureItem = { name: procedureInput.item, label: "Wound care", item_group: "GROUP-01" };
const procedureGroup = { name: procedureInput.item_group, label: "Treatment services" };
const procedurePage = (items: readonly unknown[], has_more = false) =>
  HttpResponse.json({ message: { items, has_more } });
const procedureRegion = async () => within(await screen.findByRole("region", { name: "Billable procedure template" }));
async function fillProcedure(user: ReturnType<typeof userEvent.setup>) {
  const form = await procedureRegion();
  await user.type(form.getByLabelText("Template name"), procedureInput.name);
  fireEvent.change(form.getByLabelText("Description"), { target: { value: procedureInput.description } });
  await user.type(form.getByRole("searchbox", { name: "Billable item" }), "Wound");
  await user.click(await form.findByRole("button", { name: /Wound care.*SVC-002/ }));
  await user.type(form.getByRole("searchbox", { name: "Item group" }), "Treatment");
  await user.click(await form.findByRole("button", { name: /Treatment services.*GROUP-02/ }));
  return form;
}
function procedureChoices() {
  record("search_procedure_items", () => procedurePage([procedureItem]));
  record("search_procedure_groups", () => procedurePage([procedureGroup]));
}

it("pages authorized procedure choices, selects by keyboard and posts only the reviewed fields", async () => {
  const older = { ...procedureItem, name: "SVC-001" };
  let first = true;
  const itemReads = record("search_procedure_items", () => {
    if (!first) return procedurePage([procedureItem]);
    first = false;
    return procedurePage([older], true);
  });
  const groupReads = record("search_procedure_groups", () => procedurePage([procedureGroup]));
  const writes = record("create_procedure_template", () => HttpResponse.json({ message: { name: procedureInput.name } }));
  const user = userEvent.setup();
  setViewport(1440);
  open();
  const form = await procedureRegion();
  const name = form.getByLabelText("Template name");
  expect(name).not.toHaveAttribute("maxlength");
  await user.type(name, `  ${procedureInput.name}  `);
  const description = `Wound > 5 cm.\nSize < 5 cm.\ndose < threshold and pulse > 90\nKeep &gt; as written.\n${procedureInput.description}`;
  expect(description.length).toBeGreaterThan(140);
  fireEvent.change(form.getByLabelText("Description"), { target: { value: ` \n${description}\n ` } });
  const item = form.getByRole("searchbox", { name: "Billable item" });
  await user.type(item, "Wound");
  expect(await form.findByRole("button", { name: /Wound care.*SVC-001/ })).toBeVisible();
  await user.click(form.getByRole("button", { name: "Next page" }));
  const choice = await form.findByRole("button", { name: /Wound care.*SVC-002/ });
  expect(form.getByRole("heading", { name: "Search results" })).toHaveFocus();
  expect(form.queryByRole("button", { name: /SVC-001/ })).not.toBeInTheDocument();
  expect(form.queryByRole("button", { name: "Next page" })).not.toBeInTheDocument();
  await user.click(item);
  await user.keyboard("{ArrowDown}");
  expect(choice).toHaveFocus();
  await user.keyboard("{Enter}");
  expect(item).toHaveFocus();
  await user.type(form.getByRole("searchbox", { name: "Item group" }), "Treatment");
  await user.click(await form.findByRole("button", { name: /Treatment services.*GROUP-02/ }));
  const review = within(form.getByRole("region", { name: "Review procedure settings" }));
  expect(review.getByText(/Wound care.*SVC-002/)).toBeVisible();
  expect(review.getByText(/Treatment services.*GROUP-02/)).toBeVisible();
  expect(review.getByText("Does not consume stock")).toBeVisible();
  expect(form.queryByLabelText(/rate|price/i)).not.toBeInTheDocument();
  await user.keyboard("{Enter}"); // Focus returned to group search, not Create.
  expect(writes).toHaveLength(0);
  await user.click(form.getByRole("button", { name: "Create procedure template" }));
  expect(await form.findByText("Created procedure template Wound check.")).toBeVisible();
  expect(itemReads.map((call) => (call as { body: unknown }).body)).toEqual([
    { query: "Wound", page: 1 }, { query: "Wound", page: 2 },
  ]);
  expect(groupReads).toEqual([{ body: { query: "Treatment", page: 1 }, workspace: "ADM", epoch: "native-epoch", csrf: "native-csrf" }]);
  expect(writes).toEqual([{ body: { ...procedureInput, description }, workspace: "ADM", epoch: "native-epoch", csrf: "native-csrf" }]);
});

it.each(["Wound care + dressing (left/right) 10%", "𠀀".repeat(140)])(
  "lets Admin enter and receive the exact native procedure name %s",
  async (nativeName) => {
    procedureChoices();
    const writes = record("create_procedure_template", () => HttpResponse.json({ message: { name: nativeName } }));
    const user = userEvent.setup();
    open();
    const form = await fillProcedure(user);
    const name = form.getByLabelText("Template name");
    await user.clear(name);
    await user.paste(nativeName);
    expect(name).toHaveValue(nativeName);
    expect(form.getByText(nativeName)).toBeVisible();
    await user.click(form.getByRole("button", { name: "Create procedure template" }));
    expect(await form.findByText(`Created procedure template ${nativeName}.`)).toBeVisible();
    expect(writes).toEqual([{
      body: { ...procedureInput, name: nativeName }, workspace: "ADM", epoch: "native-epoch", csrf: "native-csrf",
    }]);
  },
);

it("invalidates an authorized procedure choice as soon as its input is edited", async () => {
  procedureChoices();
  const writes = record("create_procedure_template", () => HttpResponse.json({ message: { name: procedureInput.name } }));
  const user = userEvent.setup();
  open();
  const form = await fillProcedure(user);
  const create = form.getByRole("button", { name: "Create procedure template" });
  expect(create).toBeEnabled();
  const input = form.getByRole("searchbox", { name: "Billable item" });
  await user.clear(input);
  expect(create).toBeDisabled();
  await user.type(input, "SVC-002{Enter}");
  const element = create.closest("form");
  assert(element);
  fireEvent.submit(element);
  expect(writes).toHaveLength(0);
  expect(form.queryByRole("region", { name: "Review procedure settings" })).not.toBeInTheDocument();
  await user.keyboard("{Escape}");
  expect(input).toHaveFocus();
  expect(form.queryByRole("heading", { name: "Search results" })).not.toBeInTheDocument();
  await user.keyboard("{ArrowDown}");
  expect(await form.findByRole("button", { name: /Wound care.*SVC-002/ })).toBeVisible();
});

it("requires a nonblank procedure description even on programmatic submit", async () => {
  procedureChoices();
  const writes = record("create_procedure_template", () => HttpResponse.json({ message: { name: procedureInput.name } }));
  const user = userEvent.setup();
  open();
  const form = await fillProcedure(user);
  const description = form.getByRole("textbox", { name: "Description" });
  expect(description).toBeRequired();
  expect(description).not.toHaveAttribute("maxlength");
  fireEvent.change(description, { target: { value: " \n\t " } });
  const create = form.getByRole("button", { name: "Create procedure template" });
  expect(create).toBeDisabled();
  const element = create.closest("form");
  assert(element);
  fireEvent.submit(element);
  expect(writes).toHaveLength(0);
  expect(Object.values(sessionStorage)).not.toContain("pending");
});

it.each([
  "<strong>Inspect wound</strong>",
  '<br title="size < 5">',
  "<!-- hidden -->",
  "Inspect wound</p>",
  "Inspect\u0007wound",
])(
  "does not send unsafe procedure description %j",
  async (value) => {
    procedureChoices();
    const writes = record("create_procedure_template", () => HttpResponse.json({ message: { name: procedureInput.name } }));
    const user = userEvent.setup();
    open();
    const form = await fillProcedure(user);
    fireEvent.change(form.getByLabelText("Description"), { target: { value } });
    await user.click(form.getByRole("button", { name: "Create procedure template" }));
    expect(await form.findByRole("alert")).toHaveTextContent(/Check the template name, description/);
    expect(writes).toHaveLength(0);
    expect(Object.values(sessionStorage)).not.toContain("pending");
  },
);

it("ignores an older procedure lookup that arrives after the query changes", async () => {
  let release = () => {};
  const older = new Promise<void>((resolve) => { release = resolve; });
  const queries: string[] = [];
  server.use(http.post(`${rpc}search_procedure_items`, async ({ request }) => {
    const { query } = await request.json() as { query: string };
    queries.push(query);
    if (query === "Old") {
      await older;
      return procedurePage([{ ...procedureItem, label: "Stale match" }]);
    }
    return procedurePage([procedureItem]);
  }));
  const user = userEvent.setup();
  open();
  const form = await procedureRegion();
  const input = form.getByRole("searchbox", { name: "Billable item" });
  await user.type(input, "Old");
  try {
    await waitFor(() => expect(queries).toEqual(["Old"]));
    await user.clear(input);
    await user.type(input, "New");
    expect(await form.findByRole("button", { name: /Wound care.*SVC-002/ })).toBeVisible();
  } finally {
    await act(async () => { release(); });
  }
  expect(form.queryByRole("button", { name: /Stale match/ })).not.toBeInTheDocument();
  expect(queries).toEqual(["Old", "New"]);
});

it.each([{}, { name: "Different template" }])("does not replay a pending or uncertain procedure create after receipt %j", async (receipt) => {
  procedureChoices();
  let release = () => {};
  const pending = new Promise<void>((resolve) => { release = resolve; });
  const writes: unknown[] = [];
  server.use(http.post(`${rpc}create_procedure_template`, async ({ request }) => {
    writes.push(await request.json());
    await pending;
    return HttpResponse.json({ message: receipt });
  }));
  const user = userEvent.setup();
  const view = open();
  const form = await fillProcedure(user);
  const create = form.getByRole("button", { name: "Create procedure template" });
  const element = create.closest("form");
  assert(element);
  try {
    fireEvent.submit(element);
    fireEvent.submit(element);
    await waitFor(() => expect(writes).toEqual([procedureInput]));
    expect(Object.values(sessionStorage)).toContain("pending");
    expect(JSON.stringify(sessionStorage)).not.toContain(procedureInput.description);
  } finally {
    release();
  }
  const notice = /Couldn’t confirm creation.*Don’t submit again.*authorized/i;
  expect(await form.findByRole("alert")).toHaveTextContent(notice);
  fireEvent.submit(element);
  view.unmount();
  open();
  const remounted = await procedureRegion();
  expect(remounted.getByRole("alert")).toHaveTextContent(notice);
  const locked = remounted.getByRole("button", { name: "Create procedure template" });
  expect(locked).toBeDisabled();
  const remountedForm = locked.closest("form");
  assert(remountedForm);
  fireEvent.submit(remountedForm);
  expect(writes).toHaveLength(1);
  expect(remounted.queryByText(/Created procedure template/)).not.toBeInTheDocument();
});

it("clears a denied Item and creates with a newly selected authorized Item without remounting", async () => {
  const alternate = { ...procedureItem, name: "SVC-003", label: "Dressing service" };
  record("search_procedure_items", () => procedurePage([procedureItem, alternate]));
  record("search_procedure_groups", () => procedurePage([procedureGroup]));
  let first = true;
  const writes = record("create_procedure_template", () => {
    if (!first) return HttpResponse.json({ message: { name: procedureInput.name } });
    first = false;
    return HttpResponse.json({}, { status: 403 });
  });
  const user = userEvent.setup();
  open();
  const form = await fillProcedure(user);
  const create = form.getByRole("button", { name: "Create procedure template" });
  const element = create.closest("form");
  assert(element);
  await user.click(create);
  expect(await form.findByRole("alert")).toHaveTextContent("You don’t have permission for this action.");
  expect(create).toBeDisabled();
  expect(form.queryByRole("region", { name: "Review procedure settings" })).not.toBeInTheDocument();
  expect(Object.values(sessionStorage)).not.toContain("pending");
  fireEvent.submit(element);
  expect(writes).toHaveLength(1);
  const picker = form.getByRole("searchbox", { name: "Billable item" });
  expect(picker).toBeEnabled();
  expect(picker).toHaveValue("");
  expect(form.getByLabelText("Template name")).toHaveValue(procedureInput.name);
  expect(form.getByLabelText("Description")).toHaveValue(procedureInput.description);
  expect(form.getByRole("searchbox", { name: "Item group" })).toHaveValue("Treatment services · GROUP-02");
  await user.type(picker, "Dressing");
  await user.click(await form.findByRole("button", { name: /Dressing service.*SVC-003/ }));
  expect(form.queryByRole("alert")).not.toBeInTheDocument();
  expect(create).toBeEnabled();
  await user.click(create);
  expect(await form.findByText(`Created procedure template ${procedureInput.name}.`)).toBeVisible();
  expect(writes.map((call) => (call as { body: unknown }).body)).toEqual([
    procedureInput, { ...procedureInput, item: alternate.name },
  ]);
});

function deferredProcedureReply() {
  let release = () => {};
  let complete = () => {};
  const pending = new Promise<void>((resolve) => { release = resolve; });
  const completed = new Promise<void>((resolve) => { complete = resolve; });
  let signal: AbortSignal | undefined;
  return {
    get signal() { return signal; },
    async send(request: Request, response: Response) {
      signal = request.signal;
      await pending;
      complete();
      return response;
    },
    async finish() {
      await act(async () => {
        release();
        if (signal) await completed;
      });
    },
  };
}

it("aborts a pending procedure lookup on workspace switch without surfacing or replaying old choices", async () => {
  const pending = deferredProcedureReply();
  const queries: string[] = [];
  server.use(http.post(`${rpc}search_procedure_items`, async ({ request }) => {
    const { query } = await request.json() as { query: string };
    queries.push(query);
    if (query === "Old") return pending.send(request, procedurePage([{ ...procedureItem, label: "Old owner match" }]));
    return procedurePage([procedureItem]);
  }));
  setViewport(1440);
  sessionStorage.setItem("clinic.workspace", "native-epoch:ADM");
  server.use(http.get(NATIVE_BOOTSTRAP, ({ request }) => {
    const role = new URL(request.url).searchParams.get("workspace");
    return HttpResponse.json({ message: {
      mode: "live", sessionEpoch: "native-epoch", csrfToken: "native-csrf",
      user: { id: "admin@example.test", displayName: "Admin", roles: role ? [role] : [] },
      eligibleWorkspaces: ["ADM", "REC"], capabilities: {},
    } });
  }));
  const { router } = renderWithDataRouter(appRoutes, { role: "ADM", initialEntries: [ROUTES.adminClinical] });
  const user = userEvent.setup();
  const switchWorkspace = async (role: string) => {
    await user.click(await screen.findByRole("button", { name: "Account" }));
    await user.click(screen.getByRole("button", { name: "Switch workspace" }));
    await user.click(await screen.findByRole("button", { name: role }));
  };
  const form = await procedureRegion();
  await user.type(form.getByRole("searchbox", { name: "Billable item" }), "Old");
  try {
    await waitFor(() => expect(pending.signal).toBeDefined());
    await switchWorkspace("Receptionist");
    await screen.findByRole("button", { name: "Account" });
    expect(screen.queryByRole("searchbox", { name: "Billable item" })).not.toBeInTheDocument();
    expect(pending.signal?.aborted).toBe(true);
    await switchWorkspace("Administrator");
    await screen.findByTestId("admin-home");
    await act(async () => { await router.navigate(ROUTES.adminClinical); });
  } finally {
    await pending.finish();
  }
  const current = await procedureRegion();
  const item = current.getByRole("searchbox", { name: "Billable item" });
  expect(item).toHaveValue("");
  expect(current.queryByRole("button", { name: /Old owner match/ })).not.toBeInTheDocument();
  expect(queries).toEqual(["Old"]);
  await user.type(item, "Wound");
  expect(await current.findByRole("button", { name: /Wound care.*SVC-002/ })).toBeVisible();
  expect(queries).toEqual(["Old", "Wound"]);
});

function TestRefreshOwner() {
  const { refresh, session } = useSession();
  return <button type="button" onClick={() => { void refresh(); }}>Refresh {session?.sessionEpoch}</button>;
}

it("does not show a late create receipt or replay it after replacing the ADM session epoch", async () => {
  procedureChoices();
  const pending = deferredProcedureReply();
  const writes: unknown[] = [];
  server.use(http.post(`${rpc}create_procedure_template`, async ({ request }) => {
    writes.push({ epoch: request.headers.get("X-Clinic-Session-Epoch"), body: await request.json() });
    return pending.send(request, HttpResponse.json({ message: { name: procedureInput.name } }));
  }));
  let epoch = "original-epoch";
  server.use(http.get(NATIVE_BOOTSTRAP, () => HttpResponse.json({
    message: {
      mode: "live", sessionEpoch: epoch, csrfToken: `csrf-${epoch}`,
      user: { id: `${epoch}@example.test`, displayName: "Admin", roles: ["ADM"] },
      eligibleWorkspaces: ["ADM"], capabilities: {},
    },
  })));
  renderWithFixtures(<><TestRefreshOwner /><RequireSession><AdminClinicalPage /></RequireSession></>, {
    role: "ADM", path: ROUTES.adminClinical,
  });
  const user = userEvent.setup();
  const form = await fillProcedure(user);
  const create = form.getByRole("button", { name: "Create procedure template" });
  let delivered = false;
  const observeReceipt = ({ request }: { request: Request }) => {
    if (new URL(request.url).pathname === `${rpc}create_procedure_template`) delivered = true;
  };
  server.events.on("response:mocked", observeReceipt);
  try {
    await user.click(create);
    await waitFor(() => expect(pending.signal).toBeDefined());
    epoch = "replacement-epoch";
    await user.click(screen.getByRole("button", { name: "Refresh original-epoch" }));
    await screen.findByRole("button", { name: "Refresh replacement-epoch" });
    expect(create).not.toBeInTheDocument();
    const current = await procedureRegion();
    expect(current.getByLabelText("Template name")).toHaveValue("");
    expect(current.getByRole("alert")).toHaveTextContent(/Couldn’t confirm creation/);
    await pending.finish();
    await waitFor(() => expect(delivered).toBe(true));
  } finally {
    server.events.removeListener("response:mocked", observeReceipt);
    await pending.finish();
  }
  const current = await procedureRegion();
  expect(current.queryByText(/Created procedure template/)).not.toBeInTheDocument();
  expect(current.getByRole("alert")).toHaveTextContent(/Couldn’t confirm creation/);
  const locked = current.getByRole("button", { name: "Create procedure template" });
  expect(locked).toBeDisabled();
  const element = locked.closest("form");
  assert(element);
  fireEvent.submit(element);
  expect(Object.values(sessionStorage)).toContain("pending");
  expect(writes).toEqual([{ epoch: "original-epoch", body: procedureInput }]);
});

it("shows Thai procedure controls in the narrow layout", async () => {
  localStorage.setItem(LOCALE_KEY, "th");
  setViewport(390);
  open();
  const form = within(await screen.findByRole("region", { name: "แม่แบบหัตถการที่คิดค่าบริการ" }));
  expect(form.getByRole("searchbox", { name: "รายการคิดค่าบริการ" })).toBeVisible();
  expect(form.getByRole("searchbox", { name: "กลุ่มรายการ" })).toBeVisible();
  expect(form.getByRole("button", { name: "สร้างแม่แบบหัตถการ" })).toBeDisabled();
});
