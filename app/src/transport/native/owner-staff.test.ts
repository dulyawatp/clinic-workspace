import { afterEach, expect, it, vi } from "vitest";
import { setClinicRequestContext } from "./frappe";
import { activationOptions, activationStatus, listNativeOwnerStaff, updateActivation } from "./owner-staff";
import { nativeCsrfToken } from "./session";

vi.mock("./session", async (importOriginal) => ({
  ...await importOriginal<typeof import("./session")>(),
  nativeCsrfToken: vi.fn(() => "csrf-test"),
}));

afterEach(() => vi.restoreAllMocks());

it.each([
  { input: undefined, query: null },
  { input: " \t\n ", query: null },
  { input: "  สมใจ  Smith%_+&  ", query: "สมใจ  Smith%_+&" },
  { input: ` ${"ก".repeat(140)}extra `, query: "ก".repeat(140) },
])("sends $query as an optional literal directory query", async ({ input, query }) => {
  const signal = new AbortController().signal;
  const page = { staff: [], start: 25, pageSize: 25, hasMore: false };
  const request = vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(Response.json({ message: page }));

  await expect(listNativeOwnerStaff(25, signal, input)).resolves.toEqual(page);

  expect(request).toHaveBeenCalledTimes(1);
  const [url, init] = request.mock.calls[0]!;
  const { pathname, searchParams } = new URL(String(url), "http://clinic.test");
  expect(pathname).toBe("/api/method/clinic_ui.api.owner_staff.list_staff");
  expect([...searchParams]).toEqual([
    ["start", "25"],
    ["page_size", "25"],
    ...(query === null ? [] : [["query", query]]),
  ]);
  expect(init).toMatchObject({ method: "GET", signal });
  expect(init?.body).toBeUndefined();
});

const target = "a+staff@example.test";
const current = { userId: target, enabled: true, version: "current-v2" };
const desired = { ...current, enabled: false };
const saved = { ...desired, version: "saved-v3" };
const reply = (message: unknown) => Response.json({ message });

it("uses exact secure review, write and independent read RPCs", async () => {
  const signal = new AbortController().signal;
  const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(reply(current))
    .mockResolvedValueOnce(reply(saved)).mockResolvedValueOnce(reply(saved));
  setClinicRequestContext({ workspace: "ADM", sessionEpoch: "actor-session" });
  try {
    await expect(activationOptions(target, false, signal)).resolves.toEqual(current);
    await expect(updateActivation(desired)).resolves.toBe("saved");
    await expect(activationStatus(target, signal)).resolves.toEqual(saved);
  } finally {
    setClinicRequestContext(undefined);
  }
  expect(fetch).toHaveBeenCalledTimes(3);
  const base = "/api/method/clinic_ui.api.owner_staff";
  expect(fetch).toHaveBeenNthCalledWith(1, `${base}.activation_options?user_id=a%2Bstaff%40example.test&enabled=false`,
    expect.objectContaining({ method: "GET", cache: "no-store", signal }));
  expect(fetch).toHaveBeenNthCalledWith(2, `${base}.update_activation`, expect.objectContaining({
    method: "POST", cache: "no-store", body: JSON.stringify({ userId: target, version: current.version, enabled: false }),
    headers: expect.objectContaining({
      "X-Frappe-CSRF-Token": "csrf-test", "X-Clinic-Workspace": "ADM", "X-Clinic-Session-Epoch": "actor-session",
    }),
  }));
  expect(fetch).toHaveBeenNthCalledWith(3, `${base}.activation_status?user_id=a%2Bstaff%40example.test`,
    expect.objectContaining({ method: "GET", cache: "no-store", signal }));
});

it("rejects cross-account, stale, desired-state review and malformed projections", async () => {
  const signal = new AbortController().signal;
  const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(reply(desired))
    .mockResolvedValueOnce(reply({ ...current, userId: "other" }))
    .mockResolvedValueOnce(reply({ ...saved, version: current.version }))
    .mockResolvedValueOnce(reply({ ...saved, userId: "other" }))
    .mockResolvedValueOnce(reply({ ...saved, enabled: true }))
    .mockResolvedValueOnce(reply({ ...saved, enabled: "false" }));
  await expect(activationOptions(target, false, signal)).rejects.toMatchObject({ code: "UPSTREAM_UNAVAILABLE" });
  await expect(activationStatus(target, signal)).rejects.toMatchObject({ code: "UPSTREAM_UNAVAILABLE" });
  for (let i = 0; i < 4; i++) await expect(updateActivation(desired)).resolves.toBe("uncertain");
  expect(fetch).toHaveBeenCalledTimes(6);
});

it("never retries a lost write or sends one without CSRF", async () => {
  const fetch = vi.spyOn(globalThis, "fetch").mockRejectedValueOnce(new TypeError("offline"));
  await expect(updateActivation(desired)).resolves.toBe("uncertain");
  vi.mocked(nativeCsrfToken).mockReturnValueOnce(null);
  await expect(updateActivation(desired)).resolves.toBe("expired");
  expect(fetch).toHaveBeenCalledTimes(1);
});

it("distinguishes a definitive stale revision from an uncertain 409", async () => {
  vi.spyOn(globalThis, "fetch")
    .mockResolvedValueOnce(Response.json({ message: { code: "STALE_VERSION" } }, { status: 409 }))
    .mockResolvedValueOnce(Response.json({ message: { code: "WRITE_UNCERTAIN" } }, { status: 409 }));
  await expect(updateActivation(desired)).resolves.toBe("stale");
  await expect(updateActivation(desired)).resolves.toBe("uncertain");
});
