import { act, fireEvent, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { RequireSession } from "../../app/guards";
import { ROUTES } from "../../app/routes";
import type { StaffAction } from "../../domain/session";
import { LOCALE_KEY } from "../../i18n/locale-storage";
import { server } from "../../test/msw/server";
import { NATIVE_BOOTSTRAP, nativeSession } from "../../test/network-spy";
import { renderWithFixtures } from "../../test/render";
import type { OwnerStaffPageData } from "../../transport/native/owner-staff";
import { AppShell } from "../shell/AppShell";
import { OwnerStaffRoute } from "./OwnerStaffPage";

const listUrl = "/api/method/clinic_ui.api.owner_staff.list_staff";
const searchId = "owner-staff-search";
const submitId = "owner-staff-search-submit";
const clearId = "owner-staff-search-clear";
const get = screen.getByTestId;
const find = screen.findByTestId;
const query = screen.queryByTestId;
const staffRequests: { method: string; pathname: string; query: string | null; start: string | null }[] = [];

function mount(actions: StaffAction[] = ["list", "roles"]) {
  server.use(http.get(NATIVE_BOOTSTRAP, () => nativeSession(
    "CAS", { "write.owner.staff": "enabled" }, actions, ["generic", "reviewed"],
  )));
  return renderWithFixtures(
    <RequireSession><AppShell><OwnerStaffRoute /></AppShell></RequireSession>,
    { role: "CAS", path: ROUTES.ownerStaff },
  );
}

function row(displayName: string, userId = "staff@example.test"): OwnerStaffPageData["staff"][number] {
  return {
    userId, displayName, enabled: true, roles: ["DOC"], editable: true,
    protectedReason: null, onboardingStatus: null, version: "v1",
  };
}

function page(start: number, staff: OwnerStaffPageData["staff"], hasMore = false) {
  return { message: { staff, start, pageSize: 25, hasMore } };
}

function trackStaffRequest({ request }: { request: Request }) {
  const { pathname, searchParams } = new URL(request.url);
  if (request.method === "GET" && !pathname.startsWith("/api/method/clinic_ui.api.owner_staff.")) return;
  staffRequests.push({
    method: request.method, pathname, query: searchParams.get("query"), start: searchParams.get("start"),
  });
}

function expectListRequests(...requests: [start: number, term: string | null][]) {
  expect(staffRequests).toEqual(requests.map(([start, term]) => ({
    method: "GET", pathname: listUrl, query: term, start: String(start),
  })));
}

beforeEach(() => {
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  localStorage.setItem(LOCALE_KEY, "en");
  staffRequests.length = 0;
  server.events.on("request:start", trackStaffRequest);
});

afterEach(() => {
  server.events.removeListener("request:start", trackStaffRequest);
  vi.restoreAllMocks();
  vi.unstubAllEnvs();
});

it.each([
  { locale: "en", term: "Alice", name: "Alice Smith", enter: true },
  { locale: "en", term: "Smith", name: "Alice Smith", enter: false },
  { locale: "th", term: "สมใจ", name: "สมใจ ใจดี", enter: true },
  { locale: "th", term: "ใจดี", name: "สมใจ ใจดี", enter: false },
])("finds $name by $term only after explicit submit", async ({ locale, term, name, enter }) => {
  localStorage.setItem(LOCALE_KEY, locale);
  server.use(http.get(listUrl, ({ request }) => {
    const value = new URL(request.url).searchParams.get("query");
    return HttpResponse.json(page(0, value === term ? [row(name)] : [row("Unfiltered member")]));
  }));
  const user = userEvent.setup();
  mount();
  expect(await find("owner-staff-list")).toHaveTextContent("Unfiltered member");
  const input = get(searchId);
  fireEvent.change(input, { target: { value: ` ${term} ` } });
  expectListRequests([0, null]);
  expect(screen.queryByText(name)).not.toBeInTheDocument();
  if (enter) {
    await user.click(input);
    await user.keyboard("{Enter}");
  } else {
    await user.click(get(submitId));
  }
  expect(await screen.findByText(name)).toBeVisible();
  expect(screen.queryByText("Unfiltered member")).not.toBeInTheDocument();
  expect(get("owner-staff-generic-roles")).toHaveAttribute("aria-disabled", "false");
  expect(get("owner-staff-edit-roles")).toHaveAttribute("aria-disabled", "false");
  expect(query("owner-staff-role-editor")).not.toBeInTheDocument();
  expectListRequests([0, null], [0, term]);
});

it("starts a new query at page one, retains it across paging, and clears back to the unfiltered first page", async () => {
  server.use(http.get(listUrl, ({ request }) => {
    const params = new URL(request.url).searchParams;
    const term = params.get("query") ?? "Unfiltered";
    const start = Number(params.get("start"));
    const members = start === 0 ? 25 : 1;
    return HttpResponse.json(page(start, Array.from({ length: members }, (_, i) =>
      row(`${term} ${start + i + 1}`, `${i}@example.test`)), start === 0));
  }));
  const user = userEvent.setup();
  mount(["list"]);
  await screen.findByText("Unfiltered 1");
  await user.click(get("owner-staff-next"));
  await screen.findByText("Unfiltered 26");

  fireEvent.change(get(searchId), { target: { value: "Smith" } });
  await user.click(get(submitId));
  await screen.findByText("Smith 1");
  await user.click(get("owner-staff-next"));
  await screen.findByText("Smith 26");
  expect(get(searchId)).toHaveValue("Smith");
  await user.click(get("owner-staff-previous"));
  await screen.findByText("Smith 1");
  await user.click(get("owner-staff-next"));
  await screen.findByText("Smith 26");
  await user.click(get(clearId));
  await screen.findByText("Unfiltered 1");
  expect(get(searchId)).toHaveValue("");
  expectListRequests([0, null], [25, null], [0, "Smith"], [25, "Smith"], [0, "Smith"], [25, "Smith"], [0, null]);
});

it("keeps current results when a superseded response arrives late", async () => {
  server.use(http.get(listUrl, ({ request }) => {
    const term = new URL(request.url).searchParams.get("query");
    return HttpResponse.json(page(0, [row(term === "Alice" ? "Alice Smith" : "Unfiltered member")]));
  }));
  let release!: (response: Response) => void;
  const pending = new Promise<Response>((resolve) => { release = resolve; });
  const fetch = globalThis.fetch;
  let staleStarted = false;
  vi.spyOn(globalThis, "fetch").mockImplementation((input, init) => {
    if (String(input).includes(`${listUrl}?`) && new URL(String(input), window.location.origin).searchParams.get("query") === "สมใจ") {
      staleStarted = true;
      return pending;
    }
    return fetch(input, init);
  });
  const user = userEvent.setup();
  mount(["list"]);
  await screen.findByText("Unfiltered member");
  fireEvent.change(get(searchId), { target: { value: "สมใจ" } });
  await user.click(get(submitId));
  await waitFor(() => expect(staleStarted).toBe(true));
  fireEvent.change(get(searchId), { target: { value: "Alice" } });
  await user.click(get(submitId));
  await screen.findByText("Alice Smith");

  await act(async () => {
    release(Response.json(page(0, [row("สมใจ ใจดี")])));
    await pending;
  });
  expect(screen.getByText("Alice Smith")).toBeVisible();
  expect(screen.queryByText("สมใจ ใจดี")).not.toBeInTheDocument();
});

it("does not expose directory discovery or send requests in the no-list exact-account fallback", async () => {
  mount(["roles"]);
  const input = await find("owner-staff-exact-account");
  fireEvent.change(input, { target: { value: "Alice Smith" } });
  expect(query(searchId)).not.toBeInTheDocument();
  expect(query(submitId)).not.toBeInTheDocument();
  expect(query(clearId)).not.toBeInTheDocument();
  expect(query("owner-staff-list")).not.toBeInTheDocument();
  expectListRequests();
});
