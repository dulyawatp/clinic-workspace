import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { SessionDTO } from "../../domain/session";
import { LocaleProvider } from "../../i18n/LocaleProvider";
import { clinicRequestWorkspace, setClinicRequestContext } from "../../transport/native/frappe";
import { OwnerStaffRoute } from "./OwnerStaffPage";

const { activationOptions, activationStatus, updateActivation, listNativeOwnerStaff, useSession } = vi.hoisted(() => ({
  activationOptions: vi.fn(),
  activationStatus: vi.fn(),
  updateActivation: vi.fn(),
  listNativeOwnerStaff: vi.fn(),
  useSession: vi.fn(),
}));
vi.mock("../../app/SessionProvider", () => ({ useSession }));
vi.mock("../../transport/native/owner-staff", async (importOriginal) => ({
  ...await importOriginal<typeof import("../../transport/native/owner-staff")>(),
  activationOptions, activationStatus, updateActivation, listNativeOwnerStaff,
}));

const userId = "a@example.test";
const otherId = "b@example.test";
const enWarning = "This account may be signed out even if it stays enabled. Disabling also clears some notification preferences.";
const thWarning = "ผู้ใช้อาจถูกออกจากระบบแม้บัญชียังเปิดใช้งานอยู่ การปิดบัญชีจะล้างการตั้งค่าการแจ้งเตือนบางรายการด้วย";
const uncertain = "We couldn’t confirm whether the request changed the account status or signed anyone out.";
let sessionNumber = 0;

function row(id: string, enabled: boolean) {
  return { userId: id, enabled, displayName: id, roles: [], editable: false,
    protectedReason: "staff_controls_unavailable", onboardingStatus: null, version: "directory-v1" };
}

function actor(id: string, workspace: "ADM" | "CAS" = "ADM") {
  const session = {
    mode: "live", sessionEpoch: `epoch-${sessionNumber}-${id}`, user: { id, displayName: id, roles: [workspace] }, eligibleWorkspaces: ["ADM", "CAS"],
    staffActions: ["list"],
  } satisfies Partial<SessionDTO>;
  setClinicRequestContext({ workspace, sessionEpoch: session.sessionEpoch });
  useSession.mockReturnValue({
    session, staffGenericWritePending: false, hasPendingStaffGenericWrite: () => false,
  });
}

function ui(locale: "en" | "th" = "en") {
  return <MemoryRouter><LocaleProvider initial={locale}><OwnerStaffRoute /></LocaleProvider></MemoryRouter>;
}

function trigger(id = userId) {
  return within(screen.getByText(id, { selector: "bdi" }).closest("li")!).getByTestId("owner-staff-activation-review");
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => { resolve = done; });
  return { promise, resolve };
}

beforeEach(() => {
  vi.resetAllMocks();
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  sessionNumber++;
  actor("actor");
  listNativeOwnerStaff.mockResolvedValue({ staff: [row(userId, true), row(otherId, false)], start: 0, pageSize: 25, hasMore: false });
  activationOptions.mockImplementation(async (id, desired) => ({ userId: id, enabled: !desired, version: "review-v2" }));
});
afterEach(() => {
  setClinicRequestContext(undefined);
  vi.unstubAllEnvs();
});

it.each([["en", enWarning], ["th", thWarning]] as const)(
  "reviews on demand, shows %s risks and restores focus on cancel",
  async (locale, warning) => {
    render(ui(locale));
    await screen.findByTestId("owner-staff-list");
    expect(activationOptions).not.toHaveBeenCalled();
    fireEvent.click(trigger());
    expect(await screen.findByText(warning)).toBeVisible();
    expect(screen.getByTestId("owner-staff-activation-title")).toHaveFocus();
    expect(activationOptions).toHaveBeenCalledExactlyOnceWith(userId, false, expect.any(AbortSignal));
    expect(screen.getByTestId("owner-staff-activation")).toHaveTextContent(userId);
    fireEvent.click(screen.getByTestId("owner-staff-activation-close"));
    expect(trigger()).toHaveFocus();
    expect(updateActivation).not.toHaveBeenCalled();
  },
);

it("reviews disabled accounts separately from role editability and verifies a successful re-enable", async () => {
  updateActivation.mockResolvedValue("saved");
  activationStatus.mockResolvedValue({ userId: otherId, enabled: true, version: "v3" });
  render(ui());
  await screen.findByTestId("owner-staff-list");
  fireEvent.click(trigger(otherId));
  expect(await screen.findByText("Re-enabling does not restore cleared notification preferences.")).toBeVisible();
  expect(activationOptions).toHaveBeenCalledExactlyOnceWith(otherId, true, expect.any(AbortSignal));
  fireEvent.click(screen.getByRole("button", { name: "Confirm re-enable" }));
  expect(await screen.findByText("Current account status:")).toBeVisible();
  expect(screen.getByTestId("owner-staff-activation-observed")).toHaveTextContent("Enabled");
  expect(screen.queryByText(uncertain)).not.toBeInTheDocument();
  expect(activationStatus).toHaveBeenCalledExactlyOnceWith(otherId, expect.any(AbortSignal));
  expect(updateActivation).toHaveBeenCalledWith({ userId: otherId, enabled: true, version: "review-v2" });
});

it("keeps a lost request read-only, including after a matching status check", async () => {
  const write = deferred<string>();
  updateActivation.mockImplementation(() => write.promise);
  activationStatus.mockRejectedValueOnce(new Error("offline"))
    .mockResolvedValueOnce({ userId, enabled: true, version: "review-v2" })
    .mockResolvedValueOnce({ userId, enabled: false, version: "v3" });
  render(ui());
  await screen.findByTestId("owner-staff-list");
  fireEvent.click(trigger());
  const confirm = await screen.findByRole("button", { name: "Confirm disable" });
  fireEvent.click(confirm);
  fireEvent.click(confirm);
  expect(updateActivation).toHaveBeenCalledTimes(1);
  expect(activationStatus).not.toHaveBeenCalled();
  await act(async () => { write.resolve("uncertain"); });
  expect(await screen.findByText("Current account status is unknown.")).toBeVisible();
  expect(screen.getByText(uncertain)).toBeVisible();
  expect(screen.getByTestId("owner-staff-activation-title")).toHaveFocus();
  expect(screen.getByTestId("owner-staff-activation-close")).toBeVisible();
  expect(screen.queryByRole("button", { name: /Confirm/ })).not.toBeInTheDocument();
  expect(trigger(otherId)).toHaveAttribute("aria-disabled", "true");
  fireEvent.click(trigger(otherId));
  expect(activationOptions).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByRole("button", { name: "Check current status" }));
  expect(await screen.findByTestId("owner-staff-activation-observed")).toHaveTextContent("Enabled");
  expect(screen.getByTestId("owner-staff-activation-close")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "Check current status" }));
  await waitFor(() => expect(screen.getByTestId("owner-staff-activation-observed")).toHaveTextContent("Disabled"));
  expect(screen.getByText(uncertain)).toBeVisible();
  expect(updateActivation).toHaveBeenCalledTimes(1);
  expect(activationStatus).toHaveBeenCalledTimes(3);
});

it("does not allow confirmation after a denied review", async () => {
  activationOptions.mockRejectedValueOnce({ code: "FORBIDDEN" });
  render(ui());
  await screen.findByTestId("owner-staff-list");
  fireEvent.click(trigger());
  expect(await screen.findByRole("alert")).toHaveTextContent("You can’t change this account’s status.");
  expect(screen.queryByRole("button", { name: /Confirm/ })).not.toBeInTheDocument();
  expect(updateActivation).not.toHaveBeenCalled();
});

it("ignores a cancelled review result after opening another account", async () => {
  const previous = deferred<unknown>();
  activationOptions.mockReturnValueOnce(previous.promise);
  render(ui());
  await screen.findByTestId("owner-staff-list");
  fireEvent.click(trigger());
  fireEvent.click(screen.getByTestId("owner-staff-activation-close"));
  fireEvent.click(trigger(otherId));
  const confirm = await screen.findByRole("button", { name: "Confirm re-enable" });
  await act(async () => { previous.resolve({ userId, enabled: true, version: "old" }); });
  expect(confirm).toBeVisible();
  expect(screen.getByTestId("owner-staff-activation")).not.toHaveTextContent(userId);
});

it.each([["actor session", "other-actor", "ADM"], ["workspace", "actor", "CAS"]] as const)(
  "does not reveal or finish a stale write after switching %s",
  async (_, id, workspace) => {
    const previous = deferred<string>();
    updateActivation.mockReturnValueOnce(previous.promise);
    const view = render(ui());
    await screen.findByTestId("owner-staff-list");
    fireEvent.click(trigger());
    fireEvent.click(await screen.findByRole("button", { name: "Confirm disable" }));
    actor(id, workspace);
    view.rerender(ui());
    await screen.findByTestId("owner-staff-list");
    await act(async () => { previous.resolve("saved"); });
    expect(screen.queryByTestId("owner-staff-activation")).not.toBeInTheDocument();
    expect(activationStatus).not.toHaveBeenCalled();
    expect(updateActivation).toHaveBeenCalledTimes(1);
  },
);

it("recovers an in-flight write after a route remount and reopens an unresolved target read-only", async () => {
  const write = deferred<string>();
  updateActivation.mockReturnValueOnce(write.promise);
  activationStatus.mockResolvedValue({ userId, enabled: true, version: "review-v2" });
  const view = render(ui());
  await screen.findByTestId("owner-staff-list");
  fireEvent.click(trigger());
  fireEvent.click(await screen.findByRole("button", { name: "Confirm disable" }));
  view.unmount();
  const recoveryView = render(ui());
  await screen.findByText("Sending the request…");
  expect(screen.queryByRole("button", { name: /Confirm/ })).not.toBeInTheDocument();
  expect(activationStatus).not.toHaveBeenCalled();
  await act(async () => { write.resolve("uncertain"); });
  expect(await screen.findByTestId("owner-staff-activation-observed")).toHaveTextContent("Enabled");
  expect(screen.getByText(uncertain)).toBeVisible();
  fireEvent.click(screen.getByTestId("owner-staff-activation-close"));
  recoveryView.unmount();
  render(ui());
  await screen.findByTestId("owner-staff-list");
  expect(screen.queryByTestId("owner-staff-activation")).not.toBeInTheDocument();
  expect(trigger(otherId)).toHaveAttribute("aria-disabled", "false");
  expect(trigger()).toHaveAccessibleName(`Check current status for ${userId}`);
  fireEvent.click(trigger());
  expect(await screen.findByTestId("owner-staff-activation-observed")).toHaveTextContent("Enabled");
  expect(screen.queryByRole("button", { name: /Confirm/ })).not.toBeInTheDocument();
  expect(activationStatus).toHaveBeenCalledTimes(2);
  expect(activationOptions).toHaveBeenCalledTimes(1);
  expect(updateActivation).toHaveBeenCalledTimes(1);
});

it("keeps an in-flight request read-only through a same-session workspace round trip", async () => {
  const write = deferred<string>();
  updateActivation.mockReturnValueOnce(write.promise);
  const statusWorkspace = vi.fn(clinicRequestWorkspace);
  activationStatus.mockImplementation(async (id) => {
    statusWorkspace();
    return { userId: id, enabled: true, version: "review-v2" };
  });
  const view = render(ui());
  await screen.findByTestId("owner-staff-list");
  fireEvent.click(trigger());
  fireEvent.click(await screen.findByRole("button", { name: "Confirm disable" }));

  actor("actor", "CAS");
  view.rerender(ui());
  await screen.findByTestId("owner-staff-list");
  expect(screen.queryByTestId("owner-staff-activation")).not.toBeInTheDocument();
  expect(activationStatus).not.toHaveBeenCalled();

  actor("actor", "ADM");
  view.rerender(ui());
  await screen.findByText("Sending the request…");
  expect(screen.queryByRole("button", { name: /Confirm/ })).not.toBeInTheDocument();
  expect(activationStatus).not.toHaveBeenCalled();
  await act(async () => { write.resolve("saved"); });
  expect(await screen.findByTestId("owner-staff-activation-observed")).toHaveTextContent("Enabled");
  expect(screen.getByText(uncertain)).toBeVisible();
  expect(statusWorkspace).toHaveNthReturnedWith(1, "ADM");

  fireEvent.click(screen.getByTestId("owner-staff-activation-close"));
  await screen.findByTestId("owner-staff-list");
  fireEvent.click(trigger());
  expect(await screen.findByTestId("owner-staff-activation-observed")).toHaveTextContent("Enabled");
  expect(screen.queryByRole("button", { name: /Confirm/ })).not.toBeInTheDocument();
  expect(activationOptions).toHaveBeenCalledTimes(1);
  expect(activationStatus).toHaveBeenCalledTimes(2);
  expect(updateActivation).toHaveBeenCalledTimes(1);
});

it("keeps the original marker when the other workspace submits for another account", async () => {
  const original = deferred<string>();
  updateActivation.mockReturnValueOnce(original.promise).mockResolvedValueOnce("uncertain");
  activationStatus.mockImplementation(async (id) => ({ userId: id, enabled: id === userId, version: "review-v2" }));
  listNativeOwnerStaff.mockImplementation(async () => ({
    staff: clinicRequestWorkspace() === "CAS" ? [row(otherId, false)] : [row(userId, true)],
    start: 0, pageSize: 25, hasMore: false,
  }));
  const view = render(ui());
  await screen.findByTestId("owner-staff-list");
  fireEvent.click(trigger());
  fireEvent.click(await screen.findByRole("button", { name: "Confirm disable" }));

  actor("actor", "CAS");
  view.rerender(ui());
  await screen.findByTestId("owner-staff-list");
  expect(screen.queryByText(userId)).not.toBeInTheDocument();
  expect(screen.queryByTestId("owner-staff-activation")).not.toBeInTheDocument();
  fireEvent.click(trigger(otherId));
  fireEvent.click(await screen.findByRole("button", { name: "Confirm re-enable" }));
  expect(await screen.findByTestId("owner-staff-activation-observed")).toHaveTextContent("Disabled");

  actor("actor", "ADM");
  view.rerender(ui());
  await screen.findByText("Sending the request…");
  await act(async () => { original.resolve("uncertain"); });
  expect(await screen.findByTestId("owner-staff-activation-observed")).toHaveTextContent("Enabled");
  expect(screen.getByTestId("owner-staff-activation")).not.toHaveTextContent(otherId);
  expect(activationStatus.mock.calls.map(([id]) => id)).toEqual([otherId, userId]);
  expect(updateActivation.mock.calls.map(([input]) => input.userId)).toEqual([userId, otherId]);
});
