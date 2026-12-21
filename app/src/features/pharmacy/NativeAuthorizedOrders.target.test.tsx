import { act, fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { type ReactElement, StrictMode } from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { LocaleProvider } from "../../i18n/LocaleProvider";
import {
  confirmPick, readAuthorizedOrders, reviewAuthorizedOrder, reviewPick, reviewPreparation, reviewTargetOrder,
} from "../../transport/native/authorizedOrders";
import { NativeAuthorizedOrders } from "./NativeAuthorizedOrders";

vi.mock("../../transport/native/authorizedOrders", async (importOriginal) => ({
  ...await importOriginal<typeof import("../../transport/native/authorizedOrders")>(),
  readAuthorizedOrders: vi.fn(), reviewAuthorizedOrder: vi.fn(), reviewTargetOrder: vi.fn(),
  reviewPreparation: vi.fn(), reviewPick: vi.fn(), confirmPick: vi.fn(),
}));

const target = { request: "MR-A", version: "2026-12-20 06:10:00" };
const order = {
  ...target, company: "Clinic A", medication: "Demo medication", item_code: "ITEM-A",
  patient: "DEMO-PATIENT", patient_name: "Demo Person", quantity: 12, dosage: "DEMO-DOSE",
  dosage_form: "DEMO-FORM", period: "DEMO-PERIOD", comment: null, stock_uom: "DEMO-STOCK-UOM",
};
type TargetReview = Awaited<ReturnType<typeof reviewTargetOrder>>;
const readTarget = vi.mocked(reviewTargetOrder);
const readList = vi.mocked(readAuthorizedOrders);
const readOrder = vi.mocked(reviewAuthorizedOrder);

beforeEach(() => {
  vi.clearAllMocks();
});
afterEach(() => {
  vi.restoreAllMocks();
});

function openTarget(
  clear = vi.fn(),
  wrap: (ui: ReactElement) => ReactElement = (ui) => ui,
) {
  render(
    <LocaleProvider initial="en">
      {wrap(<NativeAuthorizedOrders target={target} clearTarget={clear} />)}
    </LocaleProvider>,
  );
  return clear;
}

it("opens the exact target order through native review without loading lists or writing", async () => {
  readTarget.mockResolvedValue({ state: "ready", order });
  const clear = openTarget();
  const region = await screen.findByRole("region", { name: "Order review" });
  expect(await within(region).findByText(order.patient_name)).toBeVisible();
  expect(within(region).getByText(order.patient)).toBeVisible();
  expect(within(region).getByText(`${order.request} · ${order.medication}`)).toBeVisible();
  expect(screen.queryByRole("table")).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Load authorized orders" })).toBeVisible();
  expect(readTarget).toHaveBeenCalledExactlyOnceWith(target, expect.any(AbortSignal));
  expect(readList).not.toHaveBeenCalled();
  expect(readOrder).not.toHaveBeenCalled();
  expect(vi.mocked(confirmPick)).not.toHaveBeenCalled();
  expect(vi.mocked(reviewPick)).not.toHaveBeenCalled();
  expect(vi.mocked(reviewPreparation)).not.toHaveBeenCalled();
  expect(clear).toHaveBeenCalledTimes(1);
});

it.each([
  ["stale", /order may have changed or may no longer be available/i],
  ["denied", /could not verify access or confirm the order is still current/i],
  ["expired", /could not verify your session.*sign in again to review the order/i],
  ["unavailable", /could not load order details.*close the review and try again/i],
  ["lost", /connection lost.*close the review and try again/i],
] as const)("shows a %s target review without falling back to the queue", async (state, message) => {
  readTarget.mockResolvedValue({ state });
  const clear = openTarget();
  expect(await screen.findByText(message)).toBeVisible();
  expect(screen.queryByText(order.patient_name)).not.toBeInTheDocument();
  expect(screen.queryByText(order.patient)).not.toBeInTheDocument();
  expect(readList).not.toHaveBeenCalled();
  expect(readOrder).not.toHaveBeenCalled();
  expect(clear).toHaveBeenCalledTimes(1);
});

it("clears the target and open details when the tab hides during the targeted review", async () => {
  const visibility = vi.spyOn(document, "visibilityState", "get").mockReturnValue("visible");
  let finish!: (value: TargetReview) => void;
  readTarget.mockImplementation(() => new Promise<TargetReview>((resolve) => { finish = resolve; }));
  const clear = openTarget();
  await act(async () => {});
  expect(readTarget).toHaveBeenCalledTimes(1);
  const signal = readTarget.mock.calls[0]![1];
  visibility.mockReturnValue("hidden");
  fireEvent(document, new Event("visibilitychange"));
  expect(signal.aborted).toBe(true);
  await act(async () => finish({ state: "ready", order }));
  visibility.mockReturnValue("visible");
  fireEvent(document, new Event("visibilitychange"));
  expect(screen.queryByText(order.patient_name)).not.toBeInTheDocument();
  expect(screen.queryByRole("region", { name: "Order review" })).not.toBeInTheDocument();
  expect(readList).not.toHaveBeenCalled();
  expect(clear).toHaveBeenCalled();
});

it("clears the target and aborts the request when the targeted review closes before it resolves", async () => {
  let finish!: (value: TargetReview) => void;
  readTarget.mockImplementation(() => new Promise<TargetReview>((resolve) => { finish = resolve; }));
  const clear = openTarget();
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "Close review" }));
  const signal = readTarget.mock.calls[0]![1];
  expect(signal.aborted).toBe(true);
  expect(clear).toHaveBeenCalled();
  await act(async () => finish({ state: "ready", order }));
  expect(screen.queryByText(order.patient_name)).not.toBeInTheDocument();
  expect(readList).not.toHaveBeenCalled();
});

it("clears the target and shows no details when the tab hides after the review opened", async () => {
  const visibility = vi.spyOn(document, "visibilityState", "get").mockReturnValue("visible");
  readTarget.mockResolvedValue({ state: "ready", order });
  const clear = openTarget();
  expect(await screen.findByText(order.patient_name)).toBeVisible();
  visibility.mockReturnValue("hidden");
  fireEvent(document, new Event("visibilitychange"));
  expect(screen.queryByText(order.patient_name)).not.toBeInTheDocument();
  expect(clear).toHaveBeenCalled();
  expect(readList).not.toHaveBeenCalled();
});

it("does not review a target while the tab is hidden and clears it", async () => {
  vi.spyOn(document, "visibilityState", "get").mockReturnValue("hidden");
  readTarget.mockResolvedValue({ state: "ready", order });
  const clear = openTarget();
  await act(async () => {});
  expect(readTarget).not.toHaveBeenCalled();
  expect(screen.queryByText(order.patient_name)).not.toBeInTheDocument();
  expect(clear).toHaveBeenCalled();
});

it("completes the targeted review under StrictMode with one read and no list load", async () => {
  readTarget.mockResolvedValue({ state: "ready", order });
  const clear = openTarget(vi.fn(), (ui) => <StrictMode>{ui}</StrictMode>);
  const region = await screen.findByRole("region", { name: "Order review" });
  expect(await within(region).findByText(order.patient_name)).toBeVisible();
  expect(readTarget).toHaveBeenCalledExactlyOnceWith(target, expect.any(AbortSignal));
  expect(readList).not.toHaveBeenCalled();
  expect(readOrder).not.toHaveBeenCalled();
  expect(clear).toHaveBeenCalled();
});
