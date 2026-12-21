import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";
import { LocaleProvider } from "../../i18n/LocaleProvider";
import { readAuthorizedOrders, reviewTargetOrder } from "../../transport/native/authorizedOrders";
import { PharmacyPage } from "./PharmacyPage";

const { target, clear } = vi.hoisted(() => ({
  target: { request: "MR-A", version: "2026-12-20 06:10:00" },
  clear: vi.fn(),
}));
vi.mock("../../app/SessionProvider", () => ({
  useSession: () => ({
    status: "authenticated",
    session: {
      mode: "live", sessionEpoch: "native-epoch",
      user: { id: "native|pha", displayName: "Native PHA", roles: ["PHA"] },
      capabilities: {}, eligibleWorkspaces: ["PHA"],
    },
    authGeneration: 1,
    pharmacyTarget: target,
    clearPharmacyTarget: clear,
  }),
}));
vi.mock("../../transport/native/authorizedOrders", async (importOriginal) => ({
  ...await importOriginal<typeof import("../../transport/native/authorizedOrders")>(),
  readAuthorizedOrders: vi.fn(), reviewAuthorizedOrder: vi.fn(), reviewTargetOrder: vi.fn(),
  reviewPreparation: vi.fn(), reviewPick: vi.fn(), confirmPick: vi.fn(),
}));
vi.mock("../../transport/native/dispensing", async (importOriginal) => ({
  ...await importOriginal<typeof import("../../transport/native/dispensing")>(),
  readSharedPrescriptionHistory: vi.fn(),
}));

const order = {
  ...target, company: "Clinic A", medication: "Demo medication", item_code: "ITEM-A",
  patient: "DEMO-PATIENT", patient_name: "Demo Person", quantity: 12, dosage: "DEMO-DOSE",
  dosage_form: "DEMO-FORM", period: "DEMO-PERIOD", comment: null, stock_uom: "DEMO-STOCK-UOM",
};

afterEach(() => {
  vi.unstubAllEnvs();
  vi.restoreAllMocks();
  clear.mockReset();
});

it("hands the session prescription target to the native order review without loading lists", async () => {
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  vi.mocked(reviewTargetOrder).mockResolvedValue({ state: "ready", order });
  render(
    <LocaleProvider initial="en">
      <MemoryRouter><PharmacyPage /></MemoryRouter>
    </LocaleProvider>,
  );
  expect(await screen.findByText(order.patient_name)).toBeVisible();
  expect(reviewTargetOrder).toHaveBeenCalledExactlyOnceWith(target, expect.any(AbortSignal));
  expect(readAuthorizedOrders).not.toHaveBeenCalled();
  expect(clear).toHaveBeenCalled();
});
