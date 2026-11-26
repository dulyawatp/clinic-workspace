import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { ReceptionCheckInController } from "./ReceptionCheckInController";

const transport = vi.hoisted(() => ({
  fetchReceptionEligibility: vi.fn(),
  submitReceptionCheckin: vi.fn(),
  canSubmitReceptionCheckin: vi.fn(() => true),
}));
vi.mock("../../transport/native/reception-checkin", () => transport);
vi.mock("./ProductionReceptionCheckInView", () => ({
  ProductionReceptionCheckInView: ({
    state,
    onConfirm,
  }: {
    state: string;
    onConfirm: () => void;
  }) => (
    <button type="button" onClick={onConfirm}>
      {state}
    </button>
  ),
}));
beforeEach(() => vi.clearAllMocks());
it("submits once with reviewed confirmation and reports exact success", async () => {
  transport.fetchReceptionEligibility.mockResolvedValue({
    eligible: true,
    confirmation: "token",
  });
  let resolve!: () => void;
  transport.submitReceptionCheckin.mockReturnValue(
    new Promise<void>((done) => {
      resolve = done;
    }),
  );
  render(
    <ReceptionCheckInController appointmentId="A" modified="v1" owner="one" />,
  );
  fireEvent.click(await screen.findByText("ready"));
  fireEvent.click(screen.getByText("submitting"));
  expect(transport.submitReceptionCheckin).toHaveBeenCalledTimes(1);
  expect(transport.submitReceptionCheckin).toHaveBeenCalledWith("A", "token");
  resolve();
  await screen.findByText("success");
});
it("retains unknown outcomes after remount", async () => {
  transport.fetchReceptionEligibility.mockResolvedValue({
    eligible: true,
    confirmation: "token",
  });
  transport.submitReceptionCheckin.mockRejectedValue(new Error("lost"));
  const view = render(
    <ReceptionCheckInController appointmentId="B" modified="v1" owner="one" />,
  );
  fireEvent.click(await screen.findByText("ready"));
  await screen.findByText("uncertain");
  view.unmount();
  render(
    <ReceptionCheckInController appointmentId="B" modified="v1" owner="one" />,
  );
  await waitFor(() =>
    expect(screen.getByText("uncertain")).toBeInTheDocument(),
  );
  expect(transport.fetchReceptionEligibility).toHaveBeenCalledTimes(1);
});
it("cannot submit when eligibility is denied", async () => {
  transport.fetchReceptionEligibility.mockResolvedValue({ eligible: false });
  render(
    <ReceptionCheckInController appointmentId="C" modified="v1" owner="one" />,
  );
  fireEvent.click(await screen.findByText("unavailable"));
  expect(transport.submitReceptionCheckin).not.toHaveBeenCalled();
});
it("ignores eligibility from an unmounted review", async () => {
  let resolve!: (value: { eligible: true; confirmation: string }) => void;
  transport.fetchReceptionEligibility.mockReturnValue(
    new Promise((done) => {
      resolve = done;
    }),
  );
  const view = render(
    <ReceptionCheckInController appointmentId="D" modified="v1" owner="one" />,
  );
  view.unmount();
  transport.fetchReceptionEligibility.mockResolvedValue({ eligible: false });
  render(
    <ReceptionCheckInController appointmentId="E" modified="v2" owner="one" />,
  );
  await screen.findByText("unavailable");
  resolve({ eligible: true, confirmation: "old" });
  await waitFor(() =>
    expect(screen.getByText("unavailable")).toBeInTheDocument(),
  );
  expect(transport.submitReceptionCheckin).not.toHaveBeenCalled();
});
