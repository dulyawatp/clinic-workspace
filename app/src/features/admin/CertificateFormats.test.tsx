import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { RequireSession } from "../../app/guards";
import { ROUTES } from "../../app/routes";
import { LOCALE_KEY } from "../../i18n/locale-storage";
import { server } from "../../test/msw/server";
import { NATIVE_BOOTSTRAP, nativeSession } from "../../test/network-spy";
import { renderWithFixtures } from "../../test/render";
import type { CertificateConfig } from "../../transport/native/certificate-formats";
import { clearNativeCsrfToken } from "../../transport/native/session";
import { CertificateFormats } from "./CertificateFormats";

const rpc = "/api/method/clinic_ui.api.certificate_formats.";
const draft: CertificateConfig = {
  title: "Fit to work",
  language: "en",
  kind: "health",
  clinicName: "North Clinic",
  heading: "Medical certificate",
  statement: "First line\nSecond line",
};
const created = { name: "Clinic MC - Fit to work", config: draft };
const original = {
  name: "Clinic MC - Clinic visit",
  config: { ...draft, title: "Clinic visit", kind: "visit" },
};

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
  server.use(http.get(NATIVE_BOOTSTRAP, () => nativeSession("ADM", {})));
  renderWithFixtures(<RequireSession><CertificateFormats /></RequireSession>, {
    role: "ADM", path: ROUTES.adminClinical,
  });
}

function list(items: () => readonly unknown[], canCreate = true) {
  server.use(http.post(`${rpc}list_formats`, () => HttpResponse.json({
    message: { items: items(), canCreate, hasNext: false },
  })));
}

function captureCreates(reply: () => Response) {
  const calls: unknown[] = [];
  server.use(http.post(`${rpc}create_format`, async ({ request }) => {
    calls.push(await request.json());
    return reply();
  }));
  return calls;
}

async function showFormats() {
  const panel = within(await screen.findByTestId("certificate-formats"));
  expect(await panel.findByText(/Clinic visit/)).toBeVisible();
  return panel;
}

async function fillDraft(user: ReturnType<typeof userEvent.setup>, panel: Awaited<ReturnType<typeof showFormats>>) {
  await user.click(panel.getByTestId("certificate-new"));
  for (const key of ["title", "clinicName", "heading", "statement"] as const) {
    const field = screen.getByTestId(`certificate-${key}`);
    await user.clear(field);
    await user.type(field, draft[key]);
  }
  await user.selectOptions(screen.getByTestId("certificate-language"), draft.language);
  await user.selectOptions(screen.getByTestId("certificate-kind"), draft.kind);
}

it("searches native certificate formats starting at page one", async () => {
  const reads: unknown[] = [];
  server.use(http.post(`${rpc}list_formats`, async ({ request }) => {
    const body = await request.json() as { page: number; query?: string };
    reads.push(body);
    return HttpResponse.json({
      message: { items: [body.query === "Fit" ? created : original], canCreate: false, hasNext: false },
    });
  }));
  const user = userEvent.setup();
  open();
  const panel = await showFormats();
  const search = panel.getByTestId("certificate-search");

  await user.type(search, "Fit");
  expect(await panel.findByText(/Fit to work/)).toBeVisible();
  expect(panel.queryByText(/Clinic visit/)).not.toBeInTheDocument();
  expect(reads).toEqual([{ page: 1 }, { page: 1, query: "Fit" }]);
});

it("previews the local draft without writing, then saves it once", async () => {
  const items = [original];
  list(() => items);
  const writes = captureCreates(() => {
    items.push(created);
    return HttpResponse.json({ message: created });
  });
  const user = userEvent.setup();
  open();
  const panel = await showFormats();
  await fillDraft(user, panel);

  const preview = screen.getByTestId("certificate-preview");
  expect(preview).toHaveTextContent(draft.clinicName);
  expect(preview).toHaveTextContent(draft.heading);
  expect(preview).toHaveTextContent(/First line\s+Second line/);
  expect(writes).toEqual([]);

  await user.click(screen.getByTestId("certificate-save"));

  await waitFor(() => expect(within(panel.getByRole("list")).getByText(draft.title)).toBeVisible());
  expect(writes).toEqual([{ config: draft }]);
});

it("shows readable formats but offers no create action when create is denied", async () => {
  list(() => [original], false);
  const writes = captureCreates(() => HttpResponse.json({ message: created }));
  open();

  const panel = await showFormats();
  expect(panel.queryByTestId("certificate-new")).not.toBeInTheDocument();
  expect(screen.queryByTestId("certificate-save")).not.toBeInTheDocument();
  expect(writes).toEqual([]);
});

it("removes previously readable formats when search is forbidden", async () => {
  list(() => [original]);
  const user = userEvent.setup();
  open();
  const panel = await showFormats();

  server.use(http.post(`${rpc}list_formats`, () => new HttpResponse(null, { status: 403 })));
  await user.type(panel.getByTestId("certificate-search"), "Fit{Enter}");

  await waitFor(() => expect(screen.queryByTestId("certificate-formats")).not.toBeInTheDocument());
  expect(screen.queryByText(/Clinic visit/)).not.toBeInTheDocument();
});

it("does not replay an uncertain save when clicked again", async () => {
  list(() => [original]);
  const writes = captureCreates(() => HttpResponse.json({
    message: { ...created, config: { ...draft, heading: "Different heading" } },
  }));
  const user = userEvent.setup();
  open();
  const panel = await showFormats();
  await fillDraft(user, panel);

  await user.click(screen.getByTestId("certificate-save"));
  expect(await screen.findByRole("alert")).toBeVisible();
  const save = screen.getByTestId("certificate-save");
  expect(save.hasAttribute("disabled") || save.getAttribute("aria-disabled") === "true").toBe(true);
  await user.click(save);

  expect(writes).toEqual([{ config: draft }]);
  expect(panel.getByText(/Clinic visit/)).toBeVisible();
  expect(panel.queryByText(/Fit to work/)).not.toBeInTheDocument();
});
