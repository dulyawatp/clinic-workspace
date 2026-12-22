import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { RequireSession } from "../../app/guards";
import { ROUTES } from "../../app/routes";
import { LOCALE_KEY } from "../../i18n/locale-storage";
import { server } from "../../test/msw/server";
import { NATIVE_BOOTSTRAP } from "../../test/network-spy";
import { renderWithFixtures } from "../../test/render";
import { clearNativeCsrfToken } from "../../transport/native/session";
import { ClinicalNoteTypes } from "./ClinicalNoteTypes";

const rpc = "/api/method/clinic_ui.api.clinical_master_forms.";
const original = "Progress Note";
const created = "Follow-up Note";

beforeEach(() => {
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  localStorage.setItem(LOCALE_KEY, "en");
});

afterEach(() => {
  vi.unstubAllEnvs();
  clearNativeCsrfToken();
  localStorage.removeItem(LOCALE_KEY);
  sessionStorage.clear();
});

function open() {
  server.use(http.get(NATIVE_BOOTSTRAP, () => HttpResponse.json({
    message: {
      mode: "live", sessionEpoch: "note-epoch", csrfToken: "note-csrf",
      user: { id: "admin@example.test", displayName: "Admin", roles: ["ADM"] },
      eligibleWorkspaces: ["ADM"], capabilities: {},
    },
  })));
  renderWithFixtures(<RequireSession><ClinicalNoteTypes /></RequireSession>, {
    role: "ADM", path: ROUTES.adminClinical,
  });
}

function list(items: () => string[], canCreate = true) {
  const calls: unknown[] = [];
  server.use(http.post(`${rpc}list_note_types`, async ({ request }) => {
    calls.push(await request.json());
    return HttpResponse.json({ message: { items: items(), hasNext: false, canCreate } });
  }));
  return calls;
}

function create(reply: () => Response) {
  const calls: unknown[] = [];
  server.use(http.post(`${rpc}create_note_type`, async ({ request }) => {
    calls.push(await request.json());
    return reply();
  }));
  return calls;
}

async function showNotes() {
  const section = within(await screen.findByTestId("clinical-note-types"));
  expect(await section.findByText(original)).toBeVisible();
  return section;
}

it("renders native note types from the first page", async () => {
  const calls = list(() => [original]);
  open();

  await showNotes();

  expect(calls).toEqual([{ page: 1 }]);
});

it("debounces note-type search, retains the query on next page, and clears to page one", async () => {
  const calls: unknown[] = [];
  server.use(http.post(`${rpc}list_note_types`, async ({ request }) => {
    const body = await request.json() as { page: number; query?: string };
    calls.push(body);
    const items = body.query ? [`Consult ${body.page}`] : [original];
    return HttpResponse.json({ message: {
      items, hasNext: !!body.query && body.page === 1, canCreate: true,
    } });
  }));
  const user = userEvent.setup();
  open();
  const section = await showNotes();
  const search = section.getByTestId("note-type-search");
  expect(search).toHaveAccessibleName();

  await user.type(search, "Consult");
  expect(calls).toEqual([{ page: 1 }]);
  expect(await section.findByText("Consult 1")).toBeVisible();
  await user.click(section.getByRole("button", { name: "Next page" }));
  expect(await section.findByText("Consult 2")).toBeVisible();
  await user.clear(search);
  expect(await section.findByText(original)).toBeVisible();

  expect(calls).toEqual([
    { page: 1 }, { page: 1, query: "Consult" }, { page: 2, query: "Consult" }, { page: 1 },
  ]);
});

it("runs Thai note-type search on Enter without waiting for debounce", async () => {
  const calls: unknown[] = [];
  server.use(http.post(`${rpc}list_note_types`, async ({ request }) => {
    const body = await request.json() as { query?: string };
    calls.push(body);
    return HttpResponse.json({ message: {
      items: [body.query ? "บันทึกติดตาม" : original], hasNext: false, canCreate: true,
    } });
  }));
  const user = userEvent.setup();
  open();
  const section = await showNotes();
  await user.type(section.getByTestId("note-type-search"), "บันทึก{Enter}");

  expect(await section.findByText("บันทึกติดตาม", {}, { timeout: 250 })).toBeVisible();
  expect(calls).toEqual([{ page: 1 }, { page: 1, query: "บันทึก" }]);
});

it("ignores a stale search response once a newer search is visible", async () => {
  let releaseStale = () => {};
  const stale = new Promise<void>((resolve) => { releaseStale = resolve; });
  const calls: unknown[] = [];
  server.use(http.post(`${rpc}list_note_types`, async ({ request }) => {
    const body = await request.json() as { query?: string };
    calls.push(body);
    if (body.query === "Consult") await stale;
    return HttpResponse.json({ message: {
      items: [body.query ? `${body.query} result` : original], hasNext: false, canCreate: true,
    } });
  }));
  const user = userEvent.setup();
  open();
  const section = await showNotes();
  const search = section.getByTestId("note-type-search");

  try {
    await user.type(search, "Consult{Enter}");
    await waitFor(() => expect(calls).toContainEqual({ page: 1, query: "Consult" }));
    await user.clear(search);
    await user.type(search, "Intake{Enter}");
    expect(await section.findByText("Intake result")).toBeVisible();
    await act(async () => { releaseStale(); });
    expect(section.queryByText("Consult result")).not.toBeInTheDocument();
    expect(section.getByText("Intake result")).toBeVisible();
  } finally {
    releaseStale();
  }
});

it("creates a note type once and shows the confirmed name", async () => {
  const items = [original];
  list(() => items);
  const calls = create(() => {
    items.push(created);
    return HttpResponse.json({ message: { name: created } });
  });
  const user = userEvent.setup();
  open();
  const section = await showNotes();

  await user.type(section.getByTestId("note-type-name"), created);
  await user.click(section.getByTestId("note-type-create"));

  expect(await section.findByText(created)).toBeVisible();
  expect(calls).toEqual([{ name: created }]);
});

it("keeps note types visible without offering an enabled create action when denied", async () => {
  list(() => [original], false);
  const calls = create(() => HttpResponse.json({ message: { name: created } }));
  open();

  const section = await showNotes();
  expect(section.queryByTestId("note-type-name")).not.toBeInTheDocument();
  expect(section.queryByTestId("note-type-create")).not.toBeInTheDocument();
  expect(calls).toEqual([]);
});

it("removes the panel and previously visible rows when a list refresh is forbidden", async () => {
  list(() => [original]);
  const user = userEvent.setup();
  open();
  const section = await showNotes();

  server.use(http.post(`${rpc}list_note_types`, () => new HttpResponse(null, { status: 403 })));
  await user.click(section.getByTestId("note-type-refresh"));

  await waitFor(() => {
    expect(screen.queryByTestId("clinical-note-types")).not.toBeInTheDocument();
    expect(screen.queryByText(original)).not.toBeInTheDocument();
  });
});

it("keeps the list readable but blocks forbidden create until a fresh list grants create access", async () => {
  list(() => [original]);
  const writes = create(() => new HttpResponse(null, { status: 403 }));
  const user = userEvent.setup();
  open();
  const section = await showNotes();

  await user.type(section.getByTestId("note-type-name"), created);
  await user.click(section.getByTestId("note-type-create"));

  expect(await section.findByRole("alert")).toBeVisible();
  expect(section.getByText(original)).toBeVisible();
  expect(section.getByTestId("note-type-create")).toHaveAttribute("aria-disabled", "true");
  await user.click(section.getByTestId("note-type-create"));

  list(() => [original, "Intake Note"], false);
  await user.click(section.getByTestId("note-type-refresh"));
  expect(await section.findByText("Intake Note")).toBeVisible();
  expect(section.queryByTestId("note-type-create")).not.toBeInTheDocument();

  list(() => [original], true);
  await user.click(section.getByTestId("note-type-refresh"));
  expect(await section.findByTestId("note-type-create")).not.toHaveAttribute("aria-disabled", "true");
  expect(writes).toEqual([{ name: created }]);
});

it("does not replay an uncertain create when explicitly refreshing", async () => {
  const items = [original];
  const reads = list(() => items);
  const writes = create(() => {
    items.push(created);
    return HttpResponse.json({ code: "WRITE_UNCERTAIN" }, { status: 409 });
  });
  const user = userEvent.setup();
  open();
  const section = await showNotes();

  await user.type(section.getByTestId("note-type-name"), created);
  await user.click(section.getByTestId("note-type-create"));

  expect(await section.findByRole("alert")).toBeVisible();
  expect(section.getByTestId("note-type-create")).toHaveAttribute("aria-disabled", "true");
  await user.click(section.getByTestId("note-type-create"));
  expect(reads).toEqual([{ page: 1 }]);
  await user.click(section.getByTestId("note-type-refresh"));

  expect(await section.findByText(created)).toBeVisible();
  await waitFor(() => expect(reads).toEqual([{ page: 1 }, { page: 1 }]));
  expect(writes).toEqual([{ name: created }]);
});
