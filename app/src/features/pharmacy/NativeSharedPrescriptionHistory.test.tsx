import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { ROUTES } from "../../app/routes";
import { useSession } from "../../app/SessionProvider";
import { LOCALE_KEY } from "../../i18n/locale-storage";
import { server } from "../../test/msw/server";
import { NATIVE_BOOTSTRAP, nativeSession } from "../../test/network-spy";
import { renderWithDataRouter } from "../../test/render";
import { clearNativeCsrfToken } from "../../transport/native/session";
import { PharmacyPage } from "./PharmacyPage";

const endpoint = "/api/method/clinic_ui.api.dispensing.shared_history";
const row = {
  request: "MR-A",
  version: "2026-12-20 06:00:00",
  company: "Clinic A",
  medication: "Paracetamol",
  item_code: "PCM-500",
  status: "on-hold-Medication Request Status",
};

function page(items: unknown[], has_more = false, manual_review = false) {
  return HttpResponse.json({ message: { items, has_more, manual_review } });
}

function tabVisibility() {
  const visibility = vi.spyOn(document, "visibilityState", "get").mockReturnValue("visible");
  return (state: "hidden" | "visible") => {
    visibility.mockReturnValue(state);
    fireEvent(document, new Event("visibilitychange"));
  };
}

function RefreshSession() {
  const { refresh } = useSession();
  return <button type="button" onClick={() => void refresh()}>Change session</button>;
}

function open() {
  renderWithDataRouter([{
    path: ROUTES.pharmacy,
    element: <><RefreshSession /><PharmacyPage /></>,
  }], { initialEntries: [ROUTES.pharmacy], role: "PHA" });
}

async function load() {
  const trigger = await screen.findByRole("button", { name: "Load shared prescriptions" });
  await userEvent.click(trigger);
}

beforeEach(() => {
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  localStorage.setItem(LOCALE_KEY, "en");
  server.use(http.get(NATIVE_BOOTSTRAP, () => nativeSession("PHA")));
});

afterEach(() => {
  vi.unstubAllEnvs();
  vi.restoreAllMocks();
  clearNativeCsrfToken();
  localStorage.removeItem(LOCALE_KEY);
});

it("loads only on request using scoped native transport and keeps same-item requests distinct", async () => {
  const fetchSpy = vi.spyOn(globalThis, "fetch");
  server.use(http.post(endpoint, () => page([row, { ...row, request: "MR-B" }])));
  open();

  const trigger = await screen.findByRole("button", { name: "Load shared prescriptions" });
  const historyCalls = () => fetchSpy.mock.calls.filter(([url]) => url === endpoint);
  expect(historyCalls()).toHaveLength(0);
  await userEvent.click(trigger);

  const table = within(await screen.findByRole("table", { name: "Shared prescriptions" }));
  expect(table.getByRole("columnheader", { name: "Prescription status" })).toBeVisible();
  expect(table.getByRole("rowheader", { name: "MR-A" })).toBeVisible();
  expect(table.getByRole("rowheader", { name: "MR-B" })).toBeVisible();
  expect(table.getAllByRole("cell", { name: row.status })).toHaveLength(2);
  expect(table.getAllByRole("cell", { name: row.item_code })).toHaveLength(2);
  expect(table.getAllByRole("cell", { name: row.medication })).toHaveLength(2);
  expect(table.getAllByRole("cell", { name: row.company })).toHaveLength(2);
  expect(within(screen.getByRole("region", { name: "Shared prescriptions" })).queryByRole("link")).not.toBeInTheDocument();
  expect(historyCalls()).toEqual([[endpoint, expect.objectContaining({
    method: "POST",
    credentials: "same-origin",
    cache: "no-store",
    headers: expect.objectContaining({
      "content-type": "application/json",
      "X-Frappe-CSRF-Token": "native-csrf",
      "X-Clinic-Workspace": "PHA",
      "X-Clinic-Session-Epoch": "native-epoch",
    }),
    body: '{"offset":0}',
  })]]);
});

it("distinguishes a partial page even when no rows can be shown, then confirms a complete empty page", async () => {
  server.use(http.post(endpoint, () => page([row], false, true)));
  open();
  await load();
  expect(await screen.findByRole("rowheader", { name: "MR-A" })).toBeVisible();
  expect(screen.getByText(/manual review/i)).toBeVisible();

  server.use(http.post(endpoint, () => page([], false, true)));
  await userEvent.click(screen.getByRole("button", { name: "Refresh shared prescriptions" }));
  expect(await screen.findByText(/manual review/i)).toBeVisible();
  expect(screen.queryByText("No shared prescriptions on this page.")).not.toBeInTheDocument();
  expect(screen.queryByText("MR-A")).not.toBeInTheDocument();

  server.use(http.post(endpoint, () => page([])));
  await userEvent.click(screen.getByRole("button", { name: "Refresh shared prescriptions" }));
  expect(await screen.findByText("No shared prescriptions on this page.")).toBeVisible();
  expect(screen.queryByText(/manual review/i)).not.toBeInTheDocument();
});

it("uses candidate offsets even when a partial page has no displayable rows", async () => {
  const requests: unknown[] = [];
  server.use(http.post(endpoint, async ({ request }) => {
    const body = await request.json() as { offset: number };
    requests.push(body);
    if (body.offset === 0) return page([], true, true);
    return page([{ ...row, request: "MR-SECOND" }]);
  }));
  open();
  await load();
  expect(await screen.findByText(/manual review/i)).toBeVisible();
  await userEvent.click(screen.getByRole("button", { name: "Next page" }));
  expect(await screen.findByRole("rowheader", { name: "MR-SECOND" })).toBeVisible();
  const next = screen.getByRole("button", { name: "Next page" });
  expect(next).toHaveAttribute("aria-disabled", "true");
  await userEvent.click(next);
  await userEvent.click(screen.getByRole("button", { name: "Refresh shared prescriptions" }));
  expect(await screen.findByRole("rowheader", { name: "MR-SECOND" })).toBeVisible();
  await userEvent.click(screen.getByRole("button", { name: "Previous page" }));
  expect(await screen.findByText(/manual review/i)).toBeVisible();
  expect(requests).toEqual([{ offset: 0 }, { offset: 20 }, { offset: 20 }, { offset: 0 }]);
});

it("describes an emptied later page without claiming the whole history is empty", async () => {
  server.use(http.post(endpoint, async ({ request }) => {
    const { offset } = await request.json() as { offset: number };
    return offset === 0 ? page([row], true) : page([]);
  }));
  open();
  await load();
  expect(await screen.findByRole("rowheader", { name: "MR-A" })).toBeVisible();
  await userEvent.click(screen.getByRole("button", { name: "Next page" }));
  expect(await screen.findByText("No shared prescriptions on this page.")).toBeVisible();
  await userEvent.click(screen.getByRole("button", { name: "Previous page" }));
  expect(await screen.findByRole("rowheader", { name: "MR-A" })).toBeVisible();
});

it.each([
  ["transport failure", () => HttpResponse.error(), "Could not load shared prescriptions."],
  ["permission refusal", () => HttpResponse.json({ exception: "private detail" }, { status: 403 }), "Permission denied"],
  ["unexpected field", () => page([{ ...row, patient: "private detail" }]), "Could not load shared prescriptions."],
  ["blank status", () => page([{ ...row, status: "" }]), "Could not load shared prescriptions."],
] as const)("does not render stale rows or claim an empty page after %s", async (_case, failure, expected) => {
  const fetchSpy = vi.spyOn(globalThis, "fetch");
  server.use(http.post(endpoint, () => page([row])));
  open();
  await load();
  expect(await screen.findByRole("rowheader", { name: "MR-A" })).toBeVisible();

  server.use(http.post(endpoint, failure));
  await userEvent.click(screen.getByRole("button", { name: "Refresh shared prescriptions" }));
  expect(await screen.findByRole("alert")).toHaveTextContent(expected);
  expect(screen.queryByText("MR-A")).not.toBeInTheDocument();
  expect(screen.queryByText("No shared prescriptions on this page.")).not.toBeInTheDocument();
  expect(screen.queryByText("private detail")).not.toBeInTheDocument();
  expect(fetchSpy.mock.calls.filter(([url]) => url === endpoint)).toHaveLength(2);
});

it("aborts pending work and requires an explicit load again after the session epoch changes", async () => {
  let release!: () => void;
  const delayed = new Promise<void>((resolve) => { release = resolve; });
  let pendingSignal: AbortSignal | undefined;
  let epoch = "original";
  server.use(
    http.get(NATIVE_BOOTSTRAP, async () => {
      const { message } = await nativeSession("PHA").json();
      return HttpResponse.json({ message: { ...message, sessionEpoch: epoch } });
    }),
    http.post(endpoint, async ({ request }) => {
      const body = await request.json() as { offset: number };
      if (body.offset === 0) return page([row], true);
      pendingSignal = request.signal;
      await delayed;
      return page([{ ...row, request: "MR-LATE" }]);
    }),
  );
  open();
  await load();
  expect(await screen.findByRole("rowheader", { name: "MR-A" })).toBeVisible();
  await userEvent.click(screen.getByRole("button", { name: "Next page" }));
  await waitFor(() => expect(pendingSignal).toBeDefined());
  expect(screen.queryByText("MR-A")).not.toBeInTheDocument();
  epoch = "replacement";
  await userEvent.click(screen.getByRole("button", { name: "Change session" }));
  expect(await screen.findByRole("button", { name: "Load shared prescriptions" })).toBeVisible();
  expect(pendingSignal?.aborted).toBe(true);
  await act(async () => release());
  expect(screen.queryByText("MR-LATE")).not.toBeInTheDocument();
  expect(screen.queryByRole("table", { name: "Shared prescriptions" })).not.toBeInTheDocument();
});

it.each(["replacement", "failed revalidation"] as const)(
  "clears old rows on hide before delayed focus bootstrap resolves: %s",
  async (outcome) => {
    const visibility = tabVisibility();
    let release!: () => void;
    const delayed = new Promise<void>((resolve) => { release = resolve; });
    let resumed = false;
    const bootstrap = vi.fn(async () => {
      if (resumed) await delayed;
      if (resumed && outcome === "failed revalidation") return new HttpResponse(null, { status: 503 });
      const { message } = await nativeSession("PHA").json();
      return HttpResponse.json({ message: {
        ...message,
        eligibleWorkspaces: ["PHA"],
        sessionEpoch: resumed ? "replacement-epoch" : message.sessionEpoch,
        user: resumed ? { ...message.user, id: "replacement-pharmacist" } : message.user,
      } });
    });
    const history = vi.fn(() => page([row]));
    server.use(http.get(NATIVE_BOOTSTRAP, bootstrap), http.post(endpoint, history));
    open();
    await load();
    expect(await screen.findByRole("rowheader", { name: "MR-A" })).toBeVisible();

    try {
      visibility("hidden");
      expect(screen.queryByText("MR-A")).not.toBeInTheDocument();
      expect(screen.getByRole("button", { name: "Load shared prescriptions" })).toBeVisible();
      resumed = true;
      visibility("visible");
      fireEvent.focus(window);
      await waitFor(() => expect(bootstrap).toHaveBeenCalledTimes(2));
      expect(screen.queryByText("MR-A")).not.toBeInTheDocument();
    } finally {
      await act(async () => {
        release();
        await bootstrap.mock.results[1]?.value;
      });
    }
    if (outcome === "replacement") {
      expect(await screen.findByText("Permission denied")).toBeVisible();
    } else {
      expect(screen.getByRole("button", { name: "Load shared prescriptions" })).toBeVisible();
    }
    expect(screen.queryByText("MR-A")).not.toBeInTheDocument();
    expect(history).toHaveBeenCalledTimes(1);
  },
);

it("keeps the newer pending controller when an aborted response resolves late", async () => {
  const visibility = tabVisibility();
  const fetch = globalThis.fetch;
  const requests: { signal: AbortSignal | null | undefined; resolve: (response: Response) => void }[] = [];
  vi.spyOn(globalThis, "fetch").mockImplementation((input, init) => {
    if (input !== endpoint) return fetch(input, init);
    // Simulate a response that can still arrive after its request was aborted.
    return new Promise<Response>((resolve) => requests.push({ signal: init?.signal, resolve }));
  });
  open();
  await load();
  const first = requests[0];
  if (!first) throw new Error("Expected the first history request");
  visibility("hidden");
  expect(first.signal?.aborted).toBe(true);
  visibility("visible");
  await load();
  expect(requests).toHaveLength(2);
  const second = requests[1];
  if (!second) throw new Error("Expected the second history request");

  await act(async () => first.resolve(page([{ ...row, request: "MR-LATE" }])));
  expect(screen.queryByText("MR-LATE")).not.toBeInTheDocument();
  expect(screen.getByText("Loading…")).toBeVisible();
  visibility("hidden");
  expect(second.signal?.aborted).toBe(true);
  await act(async () => second.resolve(page([row])));
  visibility("visible");
  expect(screen.queryByText("MR-A")).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Load shared prescriptions" })).toBeVisible();
  expect(requests).toHaveLength(2);
});

it("does not offer or call history outside native Pharmacy", async () => {
  const fetchSpy = vi.spyOn(globalThis, "fetch");
  server.use(http.get(NATIVE_BOOTSTRAP, () => nativeSession("DOC")));
  open();
  expect(await screen.findByText("Permission denied")).toBeVisible();
  expect(screen.queryByRole("region", { name: "Shared prescriptions" })).not.toBeInTheDocument();
  expect(fetchSpy.mock.calls.filter(([url]) => url === endpoint)).toHaveLength(0);
});

it("offers Thai copy without loading automatically", async () => {
  localStorage.setItem(LOCALE_KEY, "th");
  open();
  expect(await screen.findByRole("button", { name: "โหลดใบสั่งยาที่แชร์" })).toBeVisible();
});
