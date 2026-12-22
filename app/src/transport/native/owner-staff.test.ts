import { afterEach, expect, it, vi } from "vitest";
import { listNativeOwnerStaff } from "./owner-staff";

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
