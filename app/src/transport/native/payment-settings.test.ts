import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { setClinicRequestContext } from "./frappe";
import * as paymentSettings from "./payment-settings";
import * as session from "./session";

const setup = {
  company: "Sample Clinic", currency: "THB", revision: "r1", default_destination: null,
  groups: [], banks: [], ledgers: [], destinations: [],
  can_write: true, can_create_bank: false, can_create_ledger: false,
  can_create_destination: false, can_toggle_destination: false,
};
const change = { company: "Sample Clinic", revision: "r1", action: "set_default", destination: "dest-a" } as const;

beforeEach(() => {
  setClinicRequestContext({ workspace: "ADM", sessionEpoch: "epoch-1" });
  vi.spyOn(session, "nativeCsrfToken").mockReturnValue("test-csrf");
});

afterEach(() => {
  setClinicRequestContext(undefined);
  vi.restoreAllMocks();
});

it("reads the independent setup using a scoped CSRF POST and projects only expected fields", async () => {
  const fetcher = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({
    message: { ...setup, extra: "ignored", destinations: [
      { name: "dest-a", label: "Sample A", account: "Sample Ledger", enabled: true, extra: "ignored" },
    ] },
  }));
  expect(paymentSettings).toHaveProperty("loadTransferSetup", expect.any(Function));
  await expect(paymentSettings.loadTransferSetup()).resolves.toEqual({
    ok: true, value: { ...setup, destinations: [
      { name: "dest-a", label: "Sample A", account: "Sample Ledger", enabled: true },
    ] },
  });
  expect(fetcher).toHaveBeenCalledExactlyOnceWith("/api/method/clinic_ui.api.payment_settings.transfer_setup", expect.objectContaining({
    method: "POST", body: "{}", headers: expect.objectContaining({
      "X-Clinic-Workspace": "ADM", "X-Clinic-Session-Epoch": "epoch-1", "X-Frappe-CSRF-Token": "test-csrf",
    }),
  }));
});

it("posts the revision and explicit destination once; distinguishes stale from uncertain", async () => {
  const fetcher = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ code: "STALE_VERSION" }, { status: 409 }));
  expect(paymentSettings).toHaveProperty("saveTransferSetup", expect.any(Function));
  await expect(paymentSettings.saveTransferSetup(change)).resolves.toEqual({ ok: false, reason: "conflict" });
  expect(fetcher).toHaveBeenCalledExactlyOnceWith("/api/method/clinic_ui.api.payment_settings.save_transfer_setup",
    expect.objectContaining({ method: "POST", body: JSON.stringify(change) }));
});

it.each(["wrong company", "wrong currency", "wrong default", "no csrf", "changed epoch"])("does not confirm %s", async (failure) => {
  const fetcher = vi.spyOn(globalThis, "fetch").mockImplementation(async () => {
    if (failure === "changed epoch") setClinicRequestContext({ workspace: "ADM", sessionEpoch: "epoch-2" });
    return Response.json({ message: { ...setup,
      company: failure === "wrong company" ? "Other Company" : setup.company,
      currency: failure === "wrong currency" ? "USD" : "THB",
      default_destination: failure === "wrong default" ? null : "dest-a",
      revision: "r2",
    } });
  });
  if (failure === "no csrf") vi.mocked(session.nativeCsrfToken).mockReturnValue(null);
  expect(paymentSettings).toHaveProperty("saveTransferSetup", expect.any(Function));
  await expect(paymentSettings.saveTransferSetup(change)).resolves.toEqual({
    ok: false, reason: failure === "no csrf" ? "auth" : "unavailable",
  });
  expect(fetcher).toHaveBeenCalledTimes(failure === "no csrf" ? 0 : 1);
});
