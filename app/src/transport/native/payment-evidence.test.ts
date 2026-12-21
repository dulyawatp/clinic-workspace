import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { setClinicRequestContext } from "./frappe";
import { attachPaymentEvidence } from "./payment-evidence";
import * as session from "./session";

const path = "/api/method/clinic_ui.api.payment_evidence.attach";
const file = new File(["not a real image"], "private-patient-name.png", { type: "image/png" });
const payload = { payment: "PE-1", invoice: "INV-1", kind: "slip" as const, file };
const attached = { message: { state: "attached", kind: "slip" } };

beforeEach(() => {
  setClinicRequestContext({ workspace: "CAS", sessionEpoch: "epoch-1" });
  vi.spyOn(session, "nativeCsrfToken").mockReturnValue("csrf-token");
});

afterEach(() => {
  setClinicRequestContext(undefined);
  vi.restoreAllMocks();
});

it("posts only the authorized multipart fields without leaking original filename", async () => {
  const fetcher = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json(attached));
  const { signal } = new AbortController();
  await expect(attachPaymentEvidence(payload, signal)).resolves.toBe(true);
  expect(fetcher).toHaveBeenCalledTimes(1);
  expect(fetcher).toHaveBeenCalledWith(path, {
    method: "POST", signal, credentials: "same-origin", cache: "no-store",
    mode: "same-origin", redirect: "error", body: expect.any(FormData),
    headers: {
      accept: "application/json", "X-Frappe-CSRF-Token": "csrf-token",
      "X-Clinic-Workspace": "CAS", "X-Clinic-Session-Epoch": "epoch-1",
    },
  });
  const body = fetcher.mock.calls[0]?.[1]?.body;
  if (!(body instanceof FormData)) throw new Error("Expected a multipart FormData body");
  expect([...body.keys()].sort()).toEqual(["file", "invoice", "kind", "payment"]);
  expect(body.get("payment")).toBe("PE-1");
  expect(body.get("invoice")).toBe("INV-1");
  expect(body.get("kind")).toBe("slip");
  expect(body.get("file")).toMatchObject({ name: "image.png", type: "image/png", size: file.size });
});

it.each([
  [200, { message: { state: "attached", kind: "photo" } }],
  [200, { message: { state: "attached", kind: "slip", file: "FILE-1" } }],
  [200, { ...attached, exception: "raw error" }],
  [200, { message: { state: "unknown", kind: "slip" } }],
  [500, attached],
])("does not confirm a transport response outside the success contract (%s, %j)", async (status, body) => {
  const fetcher = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json(body, { status }));
  await expect(attachPaymentEvidence(payload, new AbortController().signal)).resolves.toBe(false);
  expect(fetcher).toHaveBeenCalledTimes(1);
});

it("won't post with no CSRF token, a blocked context or an aborted signal", async () => {
  const fetcher = vi.spyOn(globalThis, "fetch");
  const active = new AbortController();
  vi.mocked(session.nativeCsrfToken).mockReturnValue(null);
  await expect(attachPaymentEvidence(payload, active.signal)).resolves.toBe(false);
  vi.mocked(session.nativeCsrfToken).mockReturnValue("csrf-token");
  setClinicRequestContext(null);
  await expect(attachPaymentEvidence(payload, active.signal)).resolves.toBe(false);
  setClinicRequestContext({ workspace: "CAS", sessionEpoch: "epoch-1" });
  active.abort();
  await expect(attachPaymentEvidence(payload, active.signal)).resolves.toBe(false);
  expect(fetcher).not.toHaveBeenCalled();
});

it.each(["abort", "context change"])("does not accept a completion after %s", async (reason) => {
  let respond!: (body: unknown) => void;
  const result = new Promise<unknown>((resolve) => { respond = resolve; });
  const response = Response.json({});
  const json = vi.spyOn(response, "json").mockReturnValue(result);
  const fetcher = vi.spyOn(globalThis, "fetch").mockResolvedValue(response);
  const controller = new AbortController();
  const completion = attachPaymentEvidence(payload, controller.signal);
  await vi.waitFor(() => expect(json).toHaveBeenCalled());
  if (reason === "abort") controller.abort();
  else setClinicRequestContext({ workspace: "CAS", sessionEpoch: "epoch-2" });
  respond(attached);
  await expect(completion).resolves.toBe(false);
  expect(fetcher).toHaveBeenCalledTimes(1);
});
