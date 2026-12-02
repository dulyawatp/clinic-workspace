import {
  cleanup,
  fireEvent,
  render,
  screen,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ComponentProps } from "react";
import { I18nextProvider } from "react-i18next";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { initI18n, type Locale } from "../../i18n";
import { installDialogMethods } from "../../test/dialog";
import { ProductionReceptionCheckInView } from "./ProductionReceptionCheckInView";

type State = ComponentProps<typeof ProductionReceptionCheckInView>["state"];

let restoreDialog: () => void;
beforeEach(() => {
  restoreDialog = installDialogMethods();
});
afterEach(() => {
  cleanup();
  restoreDialog();
});

function renderView(state: State, locale: Locale = "en") {
  const onConfirm = vi.fn();
  const i18n = initI18n(locale);
  const view = (next: State) => (
    <I18nextProvider i18n={i18n}>
      <ProductionReceptionCheckInView state={next} onConfirm={onConfirm} />
    </I18nextProvider>
  );
  const { rerender } = render(view(state));
  return { onConfirm, setState: (next: State) => rerender(view(next)) };
}

it("requires explicit confirmation, focuses Cancel first, and never offers a practitioner picker", async () => {
  const user = userEvent.setup();
  const { onConfirm, setState } = renderView("ready");
  const opener = screen.getByRole("button", { name: "Check in" });
  await user.tab();
  expect(opener).toHaveFocus();
  await user.keyboard("{Enter}");

  const dialog = screen.getByRole("dialog", {
    name: "Check in this appointment?",
  });
  expect(dialog).toHaveAccessibleDescription(
    "This records the patient’s arrival. The assigned practitioner stays the same.",
  );
  expect(within(dialog).getByRole("button", { name: "Cancel" })).toHaveFocus();
  expect(
    dialog.querySelector(
      "input, select, textarea, [role='combobox'], [role='listbox']",
    ),
  ).toBeNull();
  expect(onConfirm).not.toHaveBeenCalled();

  await user.tab();
  expect(
    within(dialog).getByRole("button", { name: "Confirm check-in" }),
  ).toHaveFocus();
  await user.keyboard("{Enter}");
  expect(onConfirm).toHaveBeenCalledTimes(1);
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();

  setState("submitting");
  expect(screen.getByRole("status")).toHaveTextContent(
    "Checking in this appointment…",
  );
  expect(screen.queryByRole("button")).not.toBeInTheDocument();
});

it("cancels without submitting and restores focus after either dismissal path", async () => {
  const user = userEvent.setup();
  const { onConfirm } = renderView("ready");
  const opener = screen.getByRole("button", { name: "Check in" });
  await user.click(opener);
  await user.click(
    within(screen.getByRole("dialog")).getByRole("button", { name: "Cancel" }),
  );
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  expect(opener).toHaveFocus();

  await user.keyboard("{Enter}");
  const dialog = screen.getByRole("dialog");
  // jsdom does not implement the browser's Escape-to-cancel behavior.
  fireEvent(dialog, new Event("cancel", { cancelable: true }));
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  expect(opener).toHaveFocus();
  expect(onConfirm).not.toHaveBeenCalled();
});

it("discards an open confirmation when availability changes", async () => {
  const user = userEvent.setup();
  const { onConfirm, setState } = renderView("ready");
  await user.click(screen.getByRole("button", { name: "Check in" }));
  expect(screen.getByRole("dialog")).toBeInTheDocument();

  setState("unavailable");
  expect(screen.getByRole("status")).toHaveTextContent(
    "Check-in is unavailable for this appointment.",
  );
  expect(screen.queryByRole("button")).not.toBeInTheDocument();
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();

  setState("ready");
  expect(screen.getByRole("button", { name: "Check in" })).toBeInTheDocument();
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  expect(onConfirm).not.toHaveBeenCalled();
});

it.each([
  ["checking", "Checking whether this appointment can be checked in…"],
  ["unavailable", "Check-in is unavailable for this appointment."],
  ["submitting", "Checking in this appointment…"],
  ["success", "Checked in"],
] as const)("renders %s as a status without an action", (state, message) => {
  const { onConfirm } = renderView(state);
  expect(screen.getByRole("status")).toHaveTextContent(message);
  expect(screen.queryByRole("button")).not.toBeInTheDocument();
  expect(onConfirm).not.toHaveBeenCalled();
});

it.each([
  [
    "en",
    "Check-in could not be confirmed. Verify the appointment in Frappe before attempting check-in again.",
  ],
  [
    "th",
    "ยังยืนยันการรับเข้าตรวจไม่ได้ โปรดตรวจสอบนัดหมายใน Frappe ก่อนดำเนินการรับเข้าตรวจอีกครั้ง",
  ],
] as const)(
  "shows Frappe verification guidance and no retry after an uncertain outcome in %s",
  (locale, message) => {
    const { onConfirm, setState } = renderView("submitting", locale);
    const alert = screen.getByRole("alert");
    setState("uncertain");
    expect(alert).toHaveTextContent(message);
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
    expect(screen.queryByRole("link")).not.toBeInTheDocument();
    expect(onConfirm).not.toHaveBeenCalled();
  },
);

it("shows Thai labels and confirmation details in the ready state", async () => {
  const user = userEvent.setup();
  const { onConfirm } = renderView("ready", "th");
  await user.click(screen.getByRole("button", { name: "รับเข้าตรวจ" }));
  const dialog = screen.getByRole("dialog", {
    name: "รับผู้ป่วยเข้าตรวจตามนัดหมายนี้หรือไม่?",
  });
  expect(dialog).toHaveAccessibleDescription(
    "ระบบจะบันทึกว่าผู้ป่วยมาถึงแล้ว โดยไม่เปลี่ยนผู้ตรวจที่กำหนดไว้",
  );
  await user.click(
    within(dialog).getByRole("button", { name: "ยืนยันการรับเข้าตรวจ" }),
  );
  expect(onConfirm).toHaveBeenCalledTimes(1);
});
