import { beforeEach, describe, expect, it, vi } from "vitest";
import { setClinicRequestContext } from "./frappe";
import { readPurchasePermission } from "./purchase-permission";

describe("readPurchasePermission", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    setClinicRequestContext({ workspace: "DOC", sessionEpoch: "epoch-one" });
  });

  it("uses the canonical Frappe read permission query without mutating", async () => {
    const fetch = vi.spyOn(globalThis, "fetch").mockImplementation(async () =>
      new Response(JSON.stringify({ message: { has_permission: true } })),
    );

    expect(await readPurchasePermission("Purchase Order", "read")).toBe(true);
    const [url, init] = fetch.mock.calls[0]!;
    expect(String(url)).toBe(
      "/api/method/frappe.client.has_permission?doctype=Purchase+Order&docname=&perm_type=read",
    );
    expect(init?.method ?? "GET").toBe("GET");
    expect(init?.body).toBeUndefined();
    expect(init?.mode).toBe("same-origin");
    expect(init?.redirect).toBe("error");
    expect(String(url)).not.toMatch(/role|POST|PUT|DELETE/i);
  });

  it("checks create on a DocType and write on the exact named document", async () => {
    const fetch = vi.spyOn(globalThis, "fetch").mockImplementation(async () =>
      new Response(JSON.stringify({ message: { has_permission: true } })),
    );

    expect(await readPurchasePermission("Purchase Receipt", "create")).toBe(true);
    expect(await readPurchasePermission("Purchase Order", "write", "PO-0042")).toBe(true);

    expect(String(fetch.mock.calls[0]![0])).toBe(
      "/api/method/frappe.client.has_permission?doctype=Purchase+Receipt&docname=&perm_type=create",
    );
    expect(String(fetch.mock.calls[1]![0])).toBe(
      "/api/method/frappe.client.has_permission?doctype=Purchase+Order&docname=PO-0042&perm_type=write",
    );
  });

  it("returns false for a native denial and malformed permission payload", async () => {
    vi.spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ message: { has_permission: false } })),
      )
      .mockResolvedValueOnce(new Response(JSON.stringify({ message: true })));

    expect(await readPurchasePermission("Payment Entry", "submit", "PAY-1")).toBe(false);
    expect(await readPurchasePermission("Payment Entry", "submit", "PAY-1")).toBe(false);
  });

  it("fails closed when Clinic request context becomes stale", async () => {
    let resolveResponse!: (response: Response) => void;
    vi.spyOn(globalThis, "fetch").mockReturnValue(
      new Promise((resolve) => {
        resolveResponse = resolve;
      }),
    );

    const result = readPurchasePermission("Stock Entry", "write", "MAT-STE-1");
    setClinicRequestContext({ workspace: "PHA", sessionEpoch: "epoch-two" });
    resolveResponse(
      new Response(JSON.stringify({ message: { has_permission: true } })),
    );

    expect(await result).toBe(false);
  });
});
