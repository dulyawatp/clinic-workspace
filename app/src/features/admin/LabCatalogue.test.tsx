import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { appRoutes } from "../../app/router";
import { LOCALE_KEY } from "../../i18n/locale-storage";
import { server } from "../../test/msw/server";
import { NATIVE_BOOTSTRAP } from "../../test/network-spy";
import { renderWithDataRouter, setViewport } from "../../test/render";
import { clearNativeCsrfToken } from "../../transport/native/session";

const path = "/clinic/management/labs";
const rpc = "/api/method/clinic_ui.api.clinical_master_forms.";
const row = { name: "ตรวจแล็บตัวอย่าง", itemCode: "LAB-%_\\" };
const detail = { ...row, department: "", disabled: true, referencePrice: null };
const title = "Find external lab tests";
const label = "Test name or item code";
const unavailable = "Couldn’t load the lab catalogue. Try again.";

beforeEach(() => {
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  localStorage.setItem(LOCALE_KEY, "en");
  setViewport(1440);
});
afterEach(() => {
  vi.unstubAllEnvs();
  vi.restoreAllMocks();
  clearNativeCsrfToken();
  localStorage.removeItem(LOCALE_KEY);
  sessionStorage.clear();
});

function open(advertised: () => unknown = () => true, enrolled = true) {
  server.use(http.get(NATIVE_BOOTSTRAP, () => HttpResponse.json({
    message: {
      mode: "live", sessionEpoch: "lab-epoch", csrfToken: "lab-csrf",
      user: { id: "lab-staff@example.test", displayName: "Lab Staff", roles: ["REC"] },
      capabilities: {}, labCatalogueRead: advertised(), staffActions: ["list", "roles"], staffRoleModes: ["generic"],
      ...(enrolled ? { eligibleWorkspaces: ["REC"] } : {}),
    },
  })));
  return renderWithDataRouter(appRoutes, { initialEntries: [path], role: "REC" });
}

function reply(message: unknown) {
  return HttpResponse.json({ message });
}
function rpcHandler(method: string, handler: (request: Request) => Response | Promise<Response>) {
  server.use(http.post(`${rpc}${method}`, ({ request }) => handler(request)));
}
async function typeQuery(user: ReturnType<typeof userEvent.setup>, text = "แล็บ%_\\") {
  const field = await screen.findByLabelText(label);
  await user.type(field, text);
  return field;
}
async function showRows(user: ReturnType<typeof userEvent.setup>) {
  rpcHandler("search_labs", () => reply({ items: [row], hasNext: false }));
  await typeQuery(user);
  await user.click(screen.getByRole("button", { name: "Search" }));
  return screen.findByRole("button", { name: /LAB-%_/ });
}

it("keeps typing local, then submits literal Thai and punctuation on Enter and pages only on request", async () => {
  const calls: unknown[] = [];
  rpcHandler("search_labs", async (request) => {
    const body = await request.json();
    calls.push([request.url, request.headers.get("X-Clinic-Workspace"),
      request.headers.get("X-Clinic-Session-Epoch"), request.headers.get("X-Frappe-CSRF-Token"), body]);
    return reply(body.page === 1 ? { items: [row], hasNext: true } : { items: [], hasNext: false });
  });
  const { router } = open();
  const user = userEvent.setup();
  const field = await typeQuery(user);
  expect(calls).toEqual([]);
  await user.keyboard("{Enter}");
  expect(await screen.findByRole("button", { name: /LAB-%_/ })).toBeVisible();
  expect(field).toHaveFocus();
  expect(calls).toEqual([[expect.stringMatching(/search_labs$/), "REC", "lab-epoch", "lab-csrf",
    { query: "แล็บ%_\\", page: 1 }]]);
  await user.click(screen.getByRole("button", { name: "Next page" }));
  expect(await screen.findByText("No matching lab tests.")).toBeVisible();
  expect(screen.getByRole("heading", { name: "Search results" })).toHaveFocus();
  await user.click(screen.getByRole("button", { name: "Previous page" }));
  expect(await screen.findByRole("button", { name: /LAB-%_/ })).toBeVisible();
  expect(calls.map((call) => (call as [string, string, string, string, { page: number }])[4].page))
    .toEqual([1, 2, 1]);
  expect(router.state.location).toMatchObject({ pathname: path, search: "", hash: "" });
});

it("uses a read-only route independent of Admin and shows current disabled state without inventing a price", async () => {
  let body: unknown;
  rpcHandler("lab_details", async (request) => {
    body = await request.json();
    return reply(detail);
  });
  const { router } = open();
  expect(await screen.findByRole("link", { name: title })).toHaveAttribute("href", path);
  const user = userEvent.setup();
  const result = await showRows(user);
  await user.click(result);
  const heading = await screen.findByRole("heading", { name: row.name });
  expect(heading).toHaveFocus();
  const catalogue = within(screen.getByRole("region", { name: title }));
  expect(catalogue.getByText("Disabled")).toBeVisible();
  expect(catalogue.getByText("Unknown")).toBeVisible();
  expect(catalogue.getByText("Reference price (not a patient charge)")).toBeVisible();
  expect(catalogue.getByText("No verified reference price")).toBeVisible();
  expect(body).toEqual({ name: row.name });
  await user.click(catalogue.getByRole("button", { name: "Back to results" }));
  expect(result).toHaveFocus();
  expect(screen.queryByRole("region", { name: "External lab test template" })).not.toBeInTheDocument();
  expect(screen.queryByRole("region", { name: "Practitioner consultation charge" })).not.toBeInTheDocument();
  expect(screen.queryByTestId("admin-clinical")).not.toBeInTheDocument();
  expect(screen.queryByTestId("owner-staff")).not.toBeInTheDocument();
  expect(screen.queryByTestId("owner-staff-edit-roles")).not.toBeInTheDocument();
  expect(screen.queryByTestId("owner-staff-add-form")).not.toBeInTheDocument();
  expect(screen.queryByText(/sample clinical masters/i)).not.toBeInTheDocument();
  expect(router.state.location.search).toBe("");
});

it.each([
  { items: [{ ...row, patient: "synthetic-hidden" }], hasNext: false },
  { items: Array.from({ length: 21 }, (_, i) => ({ ...row, name: `Lab ${i}` })), hasNext: true },
  { items: [row], hasNext: false, total: 99 },
])("does not surface malformed or overlong search pages", async (payload) => {
  rpcHandler("search_labs", () => reply(payload));
  open();
  const user = userEvent.setup();
  await typeQuery(user);
  await user.click(screen.getByRole("button", { name: "Search" }));
  expect(await screen.findByText(unavailable)).toBeVisible();
  expect(screen.queryByRole("button", { name: /LAB-%_/ })).not.toBeInTheDocument();
});

it("does not disclose mismatched details and preserves verified currency on retry", async () => {
  rpcHandler("lab_details", () => reply({ ...detail, name: "Different lab", referencePrice: { amount: 0, currency: "USD" } }));
  open();
  const user = userEvent.setup();
  await user.click(await showRows(user));
  expect(await screen.findByText(unavailable)).toBeVisible();
  expect(screen.queryByText("Different lab")).not.toBeInTheDocument();
  rpcHandler("lab_details", () => reply({ ...detail, referencePrice: { amount: 0, currency: "USD" } }));
  await user.click(screen.getByRole("button", { name: /LAB-%_/ }));
  expect(await screen.findByText("0 USD")).toBeVisible();
});

it("clears stale rows after a detail 403", async () => {
  rpcHandler("lab_details", () => new HttpResponse(null, { status: 403 }));
  open();
  const user = userEvent.setup();
  await user.click(await showRows(user));
  expect(await screen.findByText("This lab test is unavailable or you can’t view it.")).toBeVisible();
  expect(screen.queryByRole("button", { name: /LAB-%_/ })).not.toBeInTheDocument();
});

it.each(["search_labs", "lab_details"])("rechecks a %s 401 before reaching the real sign-in form", async (method) => {
  rpcHandler(method, () => {
    server.use(http.get(NATIVE_BOOTSTRAP, () => new HttpResponse(null, { status: 401 })));
    return new HttpResponse(null, { status: 401 });
  });
  const { router } = open();
  const user = userEvent.setup();
  if (method === "lab_details") {
    await user.click(await showRows(user));
  } else {
    await typeQuery(user);
    await user.keyboard("{Enter}");
  }
  expect(await screen.findByLabelText("Password")).toBeEnabled();
  expect(screen.getByLabelText("Username")).toBeEnabled();
  expect(router.state.location).toMatchObject({ pathname: "/clinic/login", search: "?reason=expired" });
  expect(screen.queryByText(/You are already signed in/)).not.toBeInTheDocument();
  expect(screen.queryByTestId("lab-catalogue")).not.toBeInTheDocument();
});

function delayedReply() {
  let release!: () => void;
  let complete!: () => void;
  const pending = new Promise<void>((resolve) => { release = resolve; });
  const completed = new Promise<void>((resolve) => { complete = resolve; });
  let signal: AbortSignal | undefined;
  return {
    get signal() { return signal; },
    async send(request: Request, payload: unknown) {
      signal = request.signal;
      await pending;
      const response = reply(payload);
      complete();
      return response;
    },
    async finish() {
      await act(async () => { release(); await completed; });
    },
  };
}

it("clears rows on a detail 403 before expiry checks finish, so a second row cannot supersede the denial", async () => {
  const other = { name: "Another test", itemCode: "LAB-SECOND" };
  const check = delayedReply();
  let detailCalls = 0;
  rpcHandler("search_labs", () => reply({ items: [row, other], hasNext: false }));
  rpcHandler("lab_details", () => {
    detailCalls++;
    server.use(http.get(NATIVE_BOOTSTRAP, ({ request }) => check.send(request, {
      mode: "live", sessionEpoch: "lab-epoch", csrfToken: "lab-csrf",
      user: { id: "lab-staff@example.test", displayName: "Lab Staff", roles: ["REC"] },
      capabilities: {}, eligibleWorkspaces: ["REC"], labCatalogueRead: true,
    })));
    return new HttpResponse(null, { status: 403 });
  });
  open();
  const user = userEvent.setup();
  await typeQuery(user);
  await user.keyboard("{Enter}");
  await user.click(await screen.findByRole("button", { name: /LAB-%_/ }));
  try {
    await waitFor(() => expect(check.signal).toBeDefined());
    const second = screen.queryByRole("button", { name: /LAB-SECOND/ });
    if (second) await user.click(second);
    expect(detailCalls).toBe(1);
    expect(screen.queryByRole("button", { name: /LAB-%_/ })).not.toBeInTheDocument();
    expect(second).not.toBeInTheDocument();
  } finally {
    await check.finish();
  }
});

it("drops a displayed price and in-flight details on focus even though discovery stays true", async () => {
  vi.spyOn(document, "visibilityState", "get").mockReturnValue("visible");
  const pending = delayedReply();
  const other = { name: "Another test", itemCode: "LAB-SECOND" };
  rpcHandler("search_labs", () => reply({ items: [row, other], hasNext: false }));
  rpcHandler("lab_details", async (request) => {
    const { name } = await request.clone().json() as { name: string };
    const referencePrice = { amount: 420, currency: "THB" };
    return name === row.name
      ? reply({ ...detail, referencePrice })
      : pending.send(request, { ...detail, ...other, referencePrice });
  });
  open();
  const user = userEvent.setup();
  await typeQuery(user);
  await user.keyboard("{Enter}");
  await user.click(await screen.findByRole("button", { name: /LAB-%_/ }));
  expect(await screen.findByText("420 THB")).toBeVisible();
  fireEvent.focus(window);
  expect(screen.queryByText("420 THB")).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /LAB-%_/ })).not.toBeInTheDocument();
  expect(screen.getByText("Search again to see current results.")).toBeVisible();
  expect(screen.getByLabelText(label)).toHaveValue("แล็บ%_\\");
  expect(screen.getByLabelText(label)).toHaveFocus();
  await user.keyboard("{Enter}");
  await user.click(await screen.findByRole("button", { name: /LAB-SECOND/ }));
  await waitFor(() => expect(pending.signal).toBeDefined());
  fireEvent.focus(window);
  expect(pending.signal?.aborted).toBe(true);
  await pending.finish();
  expect(screen.queryByText("420 THB")).not.toBeInTheDocument();
  expect(screen.queryByTestId("lab-catalogue-detail")).not.toBeInTheDocument();
  expect(screen.getByLabelText(label)).toBeEnabled();
});

it("renders Thai search and reference-price vocabulary without substituting a patient amount", async () => {
  localStorage.setItem(LOCALE_KEY, "th");
  rpcHandler("search_labs", () => reply({ items: [row], hasNext: false }));
  rpcHandler("lab_details", () => reply(detail));
  open();
  const user = userEvent.setup();
  const catalogue = within(await screen.findByRole("region", { name: "ค้นหาการตรวจแล็บภายนอก" }));
  expect(catalogue.getByText("พิมพ์เพียงบางส่วนได้")).toBeVisible();
  await user.type(catalogue.getByLabelText("ชื่อการตรวจหรือรหัสรายการ"), "แล็บ{Enter}");
  await user.click(await catalogue.findByRole("button", { name: /LAB-%_/ }));
  expect(await catalogue.findByText("ราคาอ้างอิง (ไม่ใช่ยอดเรียกเก็บผู้ป่วย)")).toBeVisible();
  expect(catalogue.getByText("ไม่มีข้อมูลราคาอ้างอิงที่ยืนยันได้")).toBeVisible();
});

it("drops rows on a detail 403 even when the expiry probe is inconclusive", async () => {
  // Only the expiry probe carries the detail AbortSignal. Distinguish it
  // from the provider's parallel recheck without assuming their fetch order.
  const fetchThroughMsw = globalThis.fetch;
  vi.spyOn(globalThis, "fetch").mockImplementation((input, init) => (
    input === NATIVE_BOOTSTRAP && init?.signal
      ? Promise.resolve(new Response(null, { status: 503 }))
      : fetchThroughMsw(input, init)
  ));
  rpcHandler("lab_details", () => new HttpResponse(null, { status: 403 }));
  open(() => true);
  const user = userEvent.setup();
  const result = await showRows(user);
  await user.click(result);
  expect(await screen.findByText(unavailable)).toBeVisible();
  expect(result).not.toBeInTheDocument();
});

it.each([
  [417, "Enter a valid test name or item code. Use 140 characters or fewer."],
  [403, "You no longer have access to the lab catalogue."],
  [503, unavailable],
] as const)("distinguishes search %s from an empty result", async (status, message) => {
  rpcHandler("search_labs", () => new HttpResponse(null, { status }));
  open();
  const user = userEvent.setup();
  await typeQuery(user);
  await user.keyboard("{Enter}");
  expect(await screen.findByText(message)).toBeVisible();
});

it("ignores a late search response after the query changes", async () => {
  const pending = delayedReply();
  rpcHandler("search_labs", (request) => pending.send(request, { items: [row], hasNext: false }));
  open();
  const user = userEvent.setup();
  const field = await typeQuery(user);
  await user.keyboard("{Enter}");
  await waitFor(() => expect(pending.signal).toBeDefined());
  await user.clear(field);
  expect(pending.signal?.aborted).toBe(true);
  await pending.finish();
  expect(screen.queryByRole("button", { name: /LAB-%_/ })).not.toBeInTheDocument();
});

it("clears results and an in-flight detail when focus refresh revokes just catalogue discovery", async () => {
  let allowed: true | undefined = true;
  const pending = delayedReply();
  rpcHandler("lab_details", (request) => pending.send(request, { ...detail, department: "Revoked department" }));
  open(() => allowed);
  const user = userEvent.setup();
  await user.click(await showRows(user));
  await waitFor(() => expect(pending.signal).toBeDefined());
  allowed = undefined;
  fireEvent.focus(window);
  expect(await screen.findByText("You no longer have access to the lab catalogue.")).toBeVisible();
  expect(pending.signal?.aborted).toBe(true);
  await pending.finish();
  expect(screen.queryByLabelText(label)).not.toBeInTheDocument();
  expect(screen.queryByRole("link", { name: title })).not.toBeInTheDocument();
  expect(screen.queryByText("Revoked department")).not.toBeInTheDocument();
});

it("checks selected workspace discovery on focus and grants a clean catalogue when permission appears", async () => {
  vi.spyOn(document, "visibilityState", "get").mockReturnValue("visible");
  let checking = false;
  let checks = 0;
  server.use(http.get(NATIVE_BOOTSTRAP, ({ request }) => {
    if (checking) checks++;
    const workspace = new URL(request.url).searchParams.get("workspace");
    return reply({
      mode: "live", sessionEpoch: "lab-epoch", csrfToken: "lab-csrf",
      user: { id: "lab-staff@example.test", displayName: "Lab Staff", roles: !checking || workspace === "REC" ? ["REC"] : [] },
      capabilities: {}, eligibleWorkspaces: ["REC", "MGR"],
      labCatalogueRead: workspace === "REC" ? true : "true",
    });
  }));
  renderWithDataRouter(appRoutes, { initialEntries: [path], role: "REC" });
  expect(await screen.findByText("You no longer have access to the lab catalogue.")).toBeVisible();
  expect(screen.queryByLabelText(label)).not.toBeInTheDocument();
  expect(screen.queryByRole("link", { name: title })).not.toBeInTheDocument();
  checking = true;
  fireEvent.focus(window);
  await waitFor(() => expect(checks).toBe(2));
  expect(await screen.findByLabelText(label)).toHaveValue("");
  expect(screen.getByRole("link", { name: title })).toHaveAttribute("href", path);
});

it("never admits an unenrolled receptionist even when bootstrap advertises the flag", async () => {
  open(() => true, false);
  expect(await screen.findByText("You no longer have access to the lab catalogue.")).toBeVisible();
  expect(screen.queryByLabelText(label)).not.toBeInTheDocument();
});

it("does not post an empty query and offers a way to search again", async () => {
  let calls = 0;
  rpcHandler("search_labs", () => { calls++; return reply({ items: [], hasNext: false }); });
  open();
  const user = userEvent.setup();
  const field = await screen.findByLabelText(label);
  await user.click(screen.getByRole("button", { name: "Search" }));
  expect(await screen.findByText(/Enter a valid test name or item code/)).toBeVisible();
  expect(calls).toBe(0);
  await user.type(field, "LAB{Enter}");
  expect(await screen.findByText("No matching lab tests.")).toBeVisible();
  expect(calls).toBe(1);
});

it("clears old detail and does not focus a stale response after selecting another row", async () => {
  const other = { name: "Another external test", itemCode: "EXT-SECOND" };
  const pending = delayedReply();
  rpcHandler("search_labs", () => reply({ items: [row, other], hasNext: false }));
  rpcHandler("lab_details", async (request) => {
    const { name } = await request.json() as { name: string };
    if (name === other.name) return reply({ ...detail, ...other });
    return pending.send(request, { ...detail, department: "Late detail" });
  });
  open();
  const user = userEvent.setup();
  await typeQuery(user);
  await user.keyboard("{Enter}");
  await user.click(await screen.findByRole("button", { name: /LAB-%_/ }));
  await waitFor(() => expect(pending.signal).toBeDefined());
  await user.click(screen.getByRole("button", { name: /EXT-SECOND/ }));
  const heading = await screen.findByRole("heading", { name: other.name });
  expect(heading).toHaveFocus();
  expect(pending.signal?.aborted).toBe(true);
  await pending.finish();
  expect(screen.queryByText("Late detail")).not.toBeInTheDocument();
  expect(heading).toHaveFocus();
});
