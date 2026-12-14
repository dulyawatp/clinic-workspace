import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { I18nextProvider } from "react-i18next";
import { expect, it, vi } from "vitest";
import { initI18n, type Locale } from "../../i18n";
import {
  LivePatientRegistrationNotice,
  type VerifiedLivePatientRegistration,
} from "./LivePatientRegistrationNotice";
import type { LivePatient } from "./live-directory";

const row = { workspace_patient_id: "sealed-saved", display_name: "Ari" };
const saved = {
  workspacePatientId: "sealed-saved",
  nativePatientId: "MP-000042",
};

function setup(
  locale: Locale = "en",
  visiblePatientIds: readonly string[] = [],
) {
  const reveal = vi.fn<(id: string) => Promise<LivePatient | null>>();
  const onRevealPatient = vi.fn<(patient: LivePatient) => void>();
  const i18n = initI18n(locale);
  const notice = (
    patient: VerifiedLivePatientRegistration,
    ids: readonly string[],
  ) => (
    <I18nextProvider i18n={i18n}>
      <LivePatientRegistrationNotice
        saved={patient}
        visiblePatientIds={ids}
        reveal={reveal}
        onRevealPatient={onRevealPatient}
      />
    </I18nextProvider>
  );
  const view = render(notice(saved, visiblePatientIds));
  return {
    user: userEvent.setup(),
    reveal,
    onRevealPatient,
    unmount: view.unmount,
    update: (
      patient: VerifiedLivePatientRegistration,
      ids: readonly string[] = [],
    ) => view.rerender(notice(patient, ids)),
  };
}

const show = () => screen.getByRole("button", { name: "Show saved patient" });

it("shows verified exact native ID when the exact sealed row is loaded, without a read", () => {
  const { reveal } = setup("en", [row.workspace_patient_id]);
  expect(screen.getByRole("status")).toHaveTextContent("Patient added");
  expect(screen.getByText("MP-000042")).toBeVisible();
  expect(
    screen.queryByText(/not in the current results/),
  ).not.toBeInTheDocument();
  expect(screen.queryByRole("button")).not.toBeInTheDocument();
  expect(screen.queryByRole("link")).not.toBeInTheDocument();
  expect(reveal).not.toHaveBeenCalled();
});

it("does not infer a native ID for a Thai status recovery", () => {
  const { update, reveal } = setup("th");
  update({ workspacePatientId: "sealed-saved" });
  expect(screen.getByRole("status")).toHaveTextContent(
    "เพิ่มผู้ป่วยแล้ว — ไม่อยู่ในผลการค้นหาปัจจุบัน",
  );
  expect(screen.getByRole("button", { name: "แสดงผู้ป่วยที่บันทึก" })).toBeEnabled();
  expect(screen.queryByText("MP-000042")).not.toBeInTheDocument();
  expect(screen.queryByText("sealed-saved")).not.toBeInTheDocument();
  expect(reveal).not.toHaveBeenCalled();
});

it("uses explicit keyboard reveal once and publishes only after exact authorized read", async () => {
  const { user, reveal, onRevealPatient, update } = setup("en", [
    saved.nativePatientId,
    "SEALED-SAVED",
  ]);
  let resolve: (result: LivePatient) => void = () => {};
  reveal.mockImplementation(
    () =>
      new Promise((finish) => {
        resolve = finish;
      }),
  );
  expect(screen.getByRole("status")).toHaveTextContent(
    "Patient added — not in the current results",
  );
  expect(reveal).not.toHaveBeenCalled();
  await user.tab();
  expect(show()).toHaveFocus();
  await user.keyboard("{Enter}");
  await user.click(show());
  expect(reveal).toHaveBeenCalledExactlyOnceWith("sealed-saved");
  expect(onRevealPatient).not.toHaveBeenCalled();
  await act(async () => resolve(row));
  expect(onRevealPatient).toHaveBeenCalledExactlyOnceWith(row);
  update(saved, [row.workspace_patient_id]);
  expect(screen.queryByRole("button")).not.toBeInTheDocument();
  expect(screen.queryByRole("link")).not.toBeInTheDocument();
});

it("keeps the generic notice and never publishes a mismatched or failed read", async () => {
  const { user, reveal, onRevealPatient } = setup();
  reveal.mockResolvedValueOnce({
    workspace_patient_id: "sealed-other",
    display_name: "Private name",
  });
  reveal.mockRejectedValueOnce(new Error("Private upstream diagnostic"));
  await user.click(show());
  expect(screen.getByRole("alert")).toHaveTextContent(
    "The service is unavailable. Try again.",
  );
  expect(screen.queryByText("Private name")).not.toBeInTheDocument();
  await user.click(show());
  expect(screen.getByRole("status")).toHaveTextContent(
    "Patient added — not in the current results",
  );
  expect(
    screen.queryByText("Private upstream diagnostic"),
  ).not.toBeInTheDocument();
  expect(screen.queryByRole("link")).not.toBeInTheDocument();
  expect(onRevealPatient).not.toHaveBeenCalled();
});

it.each(["replacement", "unmount"])(
  "ignores a late read after %s",
  async (change) => {
    const { user, reveal, onRevealPatient, update, unmount } = setup();
    let resolve: (result: LivePatient) => void = () => {};
    reveal.mockImplementation(
      () =>
        new Promise((finish) => {
          resolve = finish;
        }),
    );
    await user.click(show());
    if (change === "replacement")
      update({ workspacePatientId: "sealed-replacement" });
    else unmount();
    await act(async () => resolve(row));
    expect(onRevealPatient).not.toHaveBeenCalled();
  },
);
