import { afterEach, describe, expect, it, vi } from "vitest";
import {
  fetchReceptionEligibility,
  parseCheckinResult,
  parseEligibility,
  submitReceptionCheckin,
} from "./reception-checkin";

vi.mock("./session", () => ({ nativeCsrfToken: () => "csrf" }));
afterEach(() => vi.unstubAllGlobals());

describe("reception check-in envelopes", () => {
  it("accepts only exact eligibility payloads", () => {
    expect(parseEligibility({ message: { eligible: false } })).toEqual({
      eligible: false,
    });
    expect(
      parseEligibility({ message: { eligible: true, confirmation: "opaque" } }),
    ).toEqual({ eligible: true, confirmation: "opaque" });
    for (const message of [
      { eligible: false, confirmation: "x" },
      { eligible: true },
      { eligible: true, confirmation: "" },
      { eligible: true, confirmation: "x", extra: 1 },
    ]) {
      expect(() => parseEligibility({ message })).toThrow();
    }
  });
  it("requires the exact appointment identity and checked-in status", () => {
    expect(
      parseCheckinResult(
        { message: { appointment_id: "A", status: "Checked In" } },
        "A",
      ),
    ).toBeUndefined();
    for (const message of [
      { status: "Checked In" },
      { appointment_id: "B", status: "Checked In" },
      { appointment_id: "A", status: "Open" },
      { appointment_id: "A", status: "Checked In", extra: true },
    ]) {
      expect(() => parseCheckinResult({ message }, "A")).toThrow();
    }
  });
});
it("sends only the reviewed identity and confirmation, with same-session CSRF", async () => {
  const fetchMock = vi.fn().mockResolvedValue(
    new Response(
      JSON.stringify({
        message: { appointment_id: "A", status: "Checked In" },
      }),
      { status: 200 },
    ),
  );
  vi.stubGlobal("fetch", fetchMock);
  await submitReceptionCheckin("A", "opaque");
  expect(fetchMock).toHaveBeenCalledTimes(1);
  const call = fetchMock.mock.calls[0];
  if (!call) throw new Error("missing submit request");
  const [url, init] = call;
  expect(url).toBe("/api/method/clinic_ui.api.reception_checkin.submit");
  expect(init.method).toBe("POST");
  expect(init.headers["X-Frappe-CSRF-Token"]).toBe("csrf");
  expect(JSON.parse(init.body)).toEqual({
    appointment_id: "A",
    confirmation: "opaque",
  });
});
it("uses a single eligibility GET with reviewed version", async () => {
  const fetchMock = vi.fn().mockResolvedValue(
    new Response(JSON.stringify({ message: { eligible: false } }), {
      status: 200,
    }),
  );
  vi.stubGlobal("fetch", fetchMock);
  await expect(fetchReceptionEligibility("A", "v1")).resolves.toEqual({
    eligible: false,
  });
  expect(fetchMock).toHaveBeenCalledTimes(1);
  expect(fetchMock.mock.calls[0]?.[0]).toBe(
    "/api/method/clinic_ui.api.reception_checkin.eligibility?appointment_id=A&base_modified=v1",
  );
});
