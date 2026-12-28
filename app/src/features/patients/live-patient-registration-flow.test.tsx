import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { I18nextProvider } from "react-i18next";
import { expect, it, vi } from "vitest";
import { initI18n, type Locale } from "../../i18n";
import {
  createLivePatientRegistrationRecovery,
  LivePatientRegistrationFlow,
  type LivePatientRegistrationPort,
  type LivePatientRegistrationSubmitResult,
} from "./LivePatientRegistrationFlow";

function setup(locale: Locale = "en", allowTelephone = false) {
  const port = {
    submit: vi.fn<LivePatientRegistrationPort["submit"]>(),
    status: vi.fn<LivePatientRegistrationPort["status"]>(),
    onVerified: vi.fn<LivePatientRegistrationPort["onVerified"]>(),
    openExisting: vi.fn<LivePatientRegistrationPort["openExisting"]>(),
  };
  const recovery = createLivePatientRegistrationRecovery();
  const i18n = initI18n(locale);
  const flow = (mount: number) => (
    <I18nextProvider i18n={i18n}>
      <LivePatientRegistrationFlow
        {...port}
        key={mount}
        recovery={recovery}
        allowTelephone={allowTelephone}
        sexOptions={[{ value: "site-option", label: "Configured option" }]}
      />
    </I18nextProvider>
  );
  const view = render(flow(0));
  return {
    ...port,
    recovery,
    user: userEvent.setup(),
    unmount: view.unmount,
    remount: (mount: number) => view.rerender(flow(mount)),
  };
}

async function fill(
  user: ReturnType<typeof userEvent.setup>,
  locale: Locale = "en",
) {
  await user.type(
    screen.getByLabelText(locale === "th" ? "ชื่อ" : "First name"),
    "Ari",
  );
  await user.selectOptions(screen.getByRole("combobox"), "site-option");
  await user.type(
    screen.getByRole("textbox", {
      name: locale === "th" ? "เบอร์โทรศัพท์" : "Mobile",
    }),
    "(081) 234-5678",
  );
}

const review: LivePatientRegistrationSubmitResult = {
  kind: "review",
  ackToken: "opaque-ack",
  candidates: [
    {
      workspacePatientId: "sealed-existing",
      reason: "both",
      maskedMobile: "••••5678",
      maskedEmail: "a•••@e•••.test",
    },
  ],
};
const committed: LivePatientRegistrationSubmitResult = {
  kind: "committed",
  workspacePatientId: "sealed-new",
  nativePatientId: "PAT-0042",
};
const submitButton = () =>
  screen.getByRole("button", { name: "Review & register" });
const checkStatusButton = () =>
  screen.getByRole("button", { name: "Check registration status" });

it("holds the key for an unchanged retry and rotates it when draft changes", async () => {
  const { user, submit, recovery } = setup();
  submit.mockResolvedValue({ kind: "rejected" });
  await fill(user);
  await user.click(submitButton());
  const key = submit.mock.calls[0]?.[0].operationKey;
  expect(recovery.operationKey).toBeNull();
  expect(key).toMatch(
    /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i,
  );
  expect(screen.getByRole("alert")).toHaveTextContent(
    "Could not register the patient.",
  );
  await user.click(submitButton());
  expect(submit.mock.calls[1]?.[0].operationKey).toBe(key);
  await user.type(screen.getByLabelText("Nickname (Optional)"), "A");
  await user.click(submitButton());
  expect(submit.mock.calls[2]?.[0].operationKey).not.toBe(key);
});

it("continues only on explicit review action and reuses the raw draft and key", async () => {
  const { user, submit, onVerified, openExisting, recovery } = setup();
  let claimedKey: string | null = null;
  let finish: (result: LivePatientRegistrationSubmitResult) => void = () => {};
  submit.mockResolvedValueOnce(review).mockImplementationOnce(() => {
    claimedKey = recovery.operationKey;
    return new Promise((resolve) => {
      finish = resolve;
    });
  });
  await fill(user);
  await user.click(submitButton());
  expect(recovery.operationKey).toBeNull();
  expect(
    screen.getByRole("heading", { name: "Possible duplicate" }),
  ).toHaveFocus();
  expect(screen.getByText("••••5678")).toBeVisible();
  expect(screen.getByText("a•••@e•••.test")).toBeVisible();
  expect(screen.getByLabelText("Mobile")).toHaveValue("(081) 234-5678");
  expect(submit).toHaveBeenCalledTimes(1);
  await user.dblClick(
    screen.getByRole("button", { name: "Continue for a different person" }),
  );
  expect(submit).toHaveBeenCalledTimes(2);
  expect(claimedKey).toBe(submit.mock.calls[0]?.[0].operationKey);
  expect(submit.mock.calls[1]?.[0]).toEqual({
    ...submit.mock.calls[0]?.[0],
    ackToken: "opaque-ack",
  });
  await act(async () => finish(committed));
  expect(onVerified).toHaveBeenCalledExactlyOnceWith({
    workspacePatientId: "sealed-new",
    nativePatientId: "PAT-0042",
  });
  expect(openExisting).not.toHaveBeenCalled();
  expect(recovery.operationKey).toBeNull();
  expect(screen.queryByText("PAT-0042")).not.toBeInTheDocument();
});

it("preserves the ordinary telephone and operation key through duplicate review", async () => {
  const { user, submit } = setup("en", true);
  submit.mockResolvedValueOnce(review).mockResolvedValueOnce(committed);
  await fill(user);
  const telephone = screen.getByLabelText("Telephone (Optional)");
  await user.type(telephone, "02-345-6789");
  await user.click(submitButton());
  expect(
    screen.getByRole("heading", { name: "Possible duplicate" }),
  ).toHaveFocus();
  expect(
    screen.getByText(/already use this mobile number or email/),
  ).toBeVisible();
  expect(telephone).toBeDisabled();
  const original = submit.mock.calls[0]?.[0];
  expect(original?.phone).toBe("02-345-6789");
  expect(submit).toHaveBeenCalledTimes(1);
  await user.click(
    screen.getByRole("button", { name: "Continue for a different person" }),
  );
  expect(submit.mock.calls[1]?.[0]).toEqual({
    ...original,
    ackToken: "opaque-ack",
  });
});

it("opens a Thai review candidate explicitly without another write", async () => {
  const { user, submit, onVerified, openExisting } = setup("th");
  submit.mockResolvedValue(review);
  await fill(user, "th");
  await user.click(screen.getByRole("button", { name: "ตรวจสอบและลงทะเบียน" }));
  expect(openExisting).not.toHaveBeenCalled();
  await user.click(screen.getByRole("button", { name: /เปิดข้อมูลผู้ป่วยเดิม/ }));
  expect(openExisting).toHaveBeenCalledExactlyOnceWith("sealed-existing");
  expect(submit).toHaveBeenCalledTimes(1);
  expect(onVerified).not.toHaveBeenCalled();
});

it("keeps draft and discards stale acknowledgement after known rejection", async () => {
  const { user, submit } = setup();
  submit.mockResolvedValueOnce(review).mockResolvedValue({ kind: "rejected" });
  await fill(user);
  await user.click(submitButton());
  await user.click(
    screen.getByRole("button", { name: "Continue for a different person" }),
  );
  expect(screen.queryByText("••••5678")).not.toBeInTheDocument();
  expect(screen.getByLabelText("Mobile")).toHaveValue("(081) 234-5678");
  await user.click(submitButton());
  expect(submit.mock.calls[2]?.[0]).toEqual(submit.mock.calls[0]?.[0]);
});

it.each([0, 6])(
  "cannot continue a review with %i candidates",
  async (count) => {
    const { user, submit, openExisting } = setup();
    submit.mockResolvedValue({
      kind: "review",
      ackToken: "opaque-ack",
      candidates: Array.from({ length: count }, (_, index) => ({
        workspacePatientId: `sealed-${index}`,
        reason: "mobile",
      })),
    });
    await fill(user);
    await user.click(submitButton());
    expect(screen.getByRole("alert")).toHaveTextContent(
      "Could not register the patient.",
    );
    expect(
      screen.queryByRole("button", { name: "Continue for a different person" }),
    ).not.toBeInTheDocument();
    expect(openExisting).not.toHaveBeenCalled();
    expect(submit).toHaveBeenCalledTimes(1);
  },
);

it("never dispatches again after a lost response, even when status gives no authorized ref", async () => {
  const { user, submit, status, onVerified } = setup();
  submit.mockRejectedValue(new Error("private transport error"));
  const recovered = {
    kind: "committed" as const,
    workspacePatientId: "sealed-recovered",
    nativePatientId: "unexpected-extra",
  };
  status
    .mockResolvedValueOnce({ kind: "committed" })
    .mockResolvedValueOnce(recovered);
  await fill(user);
  await user.dblClick(submitButton());
  expect(submit).toHaveBeenCalledTimes(1);
  expect(submitButton()).toBeDisabled();
  expect(screen.getByLabelText("First name")).toBeDisabled();
  expect(screen.queryByText(/private transport error/)).not.toBeInTheDocument();
  await user.click(checkStatusButton());
  expect(onVerified).not.toHaveBeenCalled();
  expect(submitButton()).toBeDisabled();
  await user.click(checkStatusButton());
  const key = submit.mock.calls[0]?.[0].operationKey;
  expect(status.mock.calls).toEqual([[key], [key]]);
  expect(submit).toHaveBeenCalledTimes(1);
  expect(onVerified).toHaveBeenCalledExactlyOnceWith({
    workspacePatientId: "sealed-recovered",
  });
});

it("suppresses completion after auth-scoped unmount", async () => {
  const { user, submit, onVerified, unmount } = setup();
  let finish: (result: LivePatientRegistrationSubmitResult) => void = () => {};
  submit.mockImplementation(
    () =>
      new Promise((resolve) => {
        finish = resolve;
      }),
  );
  await fill(user);
  await user.click(submitButton());
  unmount();
  await act(async () => finish(committed));
  expect(submit).toHaveBeenCalledTimes(1);
  expect(onVerified).not.toHaveBeenCalled();
});

it("remounts during submit into same-key status and ignores the old save completion", async () => {
  const { user, submit, status, onVerified, remount, recovery } = setup();
  let finish: (result: LivePatientRegistrationSubmitResult) => void = () => {};
  submit.mockImplementation(
    () =>
      new Promise((resolve) => {
        finish = resolve;
      }),
  );
  await fill(user);
  await user.click(submitButton());
  const key = submit.mock.calls[0]?.[0].operationKey;
  remount(1);
  expect(submitButton()).toBeDisabled();
  expect(screen.getByLabelText("First name")).toHaveValue("");
  await act(async () => finish(committed));
  expect(onVerified).not.toHaveBeenCalled();
  expect(recovery.operationKey).toBe(key);
  status.mockResolvedValue({
    kind: "committed",
    workspacePatientId: "sealed-recovered",
  });
  await user.click(checkStatusButton());
  expect(status).toHaveBeenCalledExactlyOnceWith(key);
  expect(onVerified).toHaveBeenCalledExactlyOnceWith({
    workspacePatientId: "sealed-recovered",
  });
  expect(submit).toHaveBeenCalledTimes(1);
  expect(recovery.operationKey).toBeNull();
});

it("keeps the same-key lock across remounts after unknown saves and status failures", async () => {
  const { user, submit, status, onVerified, remount, recovery } = setup();
  submit.mockResolvedValue({ kind: "status_only" });
  status.mockRejectedValue(new Error("unavailable"));
  await fill(user);
  await user.click(submitButton());
  const key = submit.mock.calls[0]?.[0].operationKey;
  remount(1);
  expect(submitButton()).toBeDisabled();
  await user.click(checkStatusButton());
  remount(2);
  await user.click(submitButton());
  await user.click(checkStatusButton());
  expect(status.mock.calls).toEqual([[key], [key]]);
  expect(submit).toHaveBeenCalledTimes(1);
  expect(onVerified).not.toHaveBeenCalled();
  expect(recovery.operationKey).toBe(key);
});

it("does not dispatch when secure UUID generation returns an invalid key", async () => {
  const uuid = vi
    .spyOn(globalThis.crypto, "randomUUID")
    .mockReturnValue("invalid" as ReturnType<Crypto["randomUUID"]>);
  try {
    const { user, submit } = setup();
    await fill(user);
    await user.click(submitButton());
    expect(screen.getByRole("alert")).toHaveTextContent(
      "Could not register the patient.",
    );
    expect(submit).not.toHaveBeenCalled();
  } finally {
    uuid.mockRestore();
  }
});
