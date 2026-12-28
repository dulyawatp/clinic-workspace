import { beforeEach, describe, expect, it, vi } from "vitest";
import {
  fetchNativePatientRegistrationGenders,
  readNativePatientRegistrationStatus,
  registerNativePatient,
} from "./patient-registration";

const session = vi.hoisted(() => ({ token: "csrf" as string | null }));
vi.mock("./session", () => ({ nativeCsrfToken: () => session.token }));
const draft = {
  firstName: "Ada",
  lastName: "Lovelace",
  nickname: "",
  sex: "Female",
  dob: "1815-12-10",
  mobile: "0812345678",
  email: "",
};
describe("native patient registration", () => {
  beforeEach(() => {
    session.token = "csrf";
    vi.restoreAllMocks();
  });
  it("sends allowlisted draft fields and maps a committed result", async () => {
    const f = vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(
        JSON.stringify({
          message: {
            status: "committed",
            workspace_patient_id: "cpr1_abc",
            native_patient_id: "PAT-1",
          },
        }),
      ),
    );
    expect(
      await registerNativePatient({ ...draft, operationKey: "op" }),
    ).toEqual({
      kind: "committed",
      workspacePatientId: "cpr1_abc",
      nativePatientId: "PAT-1",
    });
    expect(String(f.mock.calls[0]?.[0])).toContain(
      "clinic_ui.api.patients.register",
    );
    expect(JSON.parse(String(f.mock.calls[0]?.[1]?.body))).toEqual({
      first_name: "Ada",
      last_name: "Lovelace",
      nickname: "",
      sex: "Female",
      dob: "1815-12-10",
      mobile: "0812345678",
      email: "",
      operation_key: "op",
    });
  });
  it("fails closed on malformed dispatched create and never retries", async () => {
    const f = vi
      .spyOn(globalThis, "fetch")
      .mockRejectedValue(new Error("offline"));
    expect(
      await registerNativePatient({ ...draft, operationKey: "op" }),
    ).toEqual({ kind: "status_only" });
    expect(f).toHaveBeenCalledTimes(1);
  });
  it.each([true, false])(
    "includes populated phone only with ordinary discovery (%s)",
    async (ordinary) => {
      const fetchMock = vi
        .spyOn(globalThis, "fetch")
        .mockRejectedValue(new Error("offline"));
      const request = { ...draft, phone: "02-345-6789", operationKey: "op" };
      await registerNativePatient(request, ordinary);
      const payload = JSON.parse(String(fetchMock.mock.calls[0]?.[1]?.body));
      if (ordinary) expect(payload.phone).toBe(request.phone);
      else expect(payload).not.toHaveProperty("phone");
    },
  );
  it("reads status with only operation key and sealed reference", async () => {
    const f = vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(
        JSON.stringify({
          message: {
            status: "committed",
            workspace_patient_id: "cpr1_abc",
            native_patient_id: "SECRET",
          },
        }),
      ),
    );
    expect(await readNativePatientRegistrationStatus("op")).toEqual({
      kind: "committed",
      workspacePatientId: "cpr1_abc",
    });
    expect(JSON.parse(String(f.mock.calls[0]?.[1]?.body))).toEqual({
      operation_key: "op",
    });
  });
  it("reads configured gender options", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(
        JSON.stringify({
          message: { items: [{ value: "Female", label: "Female" }] },
        }),
      ),
    );
    expect(await fetchNativePatientRegistrationGenders()).toEqual([
      { value: "Female", label: "Female" },
    ]);
  });
});
