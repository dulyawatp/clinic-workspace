import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { I18nextProvider } from "react-i18next";
import { expect, it, vi } from "vitest";
import { initI18n, type Locale } from "../../i18n";
import {
  type LivePatientRegistrationDraft,
  LivePatientRegistrationForm,
} from "./LivePatientRegistrationForm";

const emptyDraft: LivePatientRegistrationDraft = {
  firstName: "",
  lastName: "",
  nickname: "",
  sex: "",
  dob: "",
  mobile: "",
  email: "",
};

const labels = {
  en: {
    nickname: "Nickname",
    mobileHint: "Enter 9–10 digits, e.g. 081-234-5678.",
  },
  th: { nickname: "ชื่อเล่น", mobileHint: "กรอกตัวเลข 9–10 หลัก เช่น 081-234-5678" },
};
const sexOptions = [{ value: "configured", label: "Configured option" }];

function Harness({
  locale,
  onSubmit,
  review,
}: {
  locale: Locale;
  onSubmit: (draft: LivePatientRegistrationDraft) => void;
  review: boolean;
}) {
  const [draft, setDraft] = useState(emptyDraft);
  return review ? null : (
    <LivePatientRegistrationForm
      value={draft}
      onChange={setDraft}
      onSubmit={onSubmit}
      labels={labels[locale]}
      sexOptions={sexOptions}
    />
  );
}

function setup(locale: Locale = "en") {
  const onSubmit = vi.fn<(draft: LivePatientRegistrationDraft) => void>();
  const i18n = initI18n(locale);
  const view = (review = false) => (
    <I18nextProvider i18n={i18n}>
      <Harness locale={locale} onSubmit={onSubmit} review={review} />
    </I18nextProvider>
  );
  const { rerender } = render(view());
  return {
    onSubmit,
    redisplay: () => {
      rerender(view(true));
      rerender(view());
    },
  };
}

it("submits a single name by keyboard, with a configured sex and formatted mobile", async () => {
  const user = userEvent.setup();
  const { onSubmit } = setup();
  const sex = screen.getByRole("combobox", { name: "Gender" });
  expect(sex).toHaveValue("");
  expect(within(sex).getAllByRole("option")).toHaveLength(2);
  await user.type(screen.getByRole("textbox", { name: "First name" }), "Ari");
  await user.selectOptions(sex, "configured");
  await user.type(
    screen.getByRole("textbox", { name: "Mobile" }),
    "(081) 234-5678{Enter}",
  );
  expect(onSubmit).toHaveBeenCalledExactlyOnceWith({
    ...emptyDraft,
    firstName: "Ari",
    sex: "configured",
    mobile: "(081) 234-5678",
  });
});

it("requires mobile even when a valid email is present", async () => {
  const user = userEvent.setup();
  const { onSubmit } = setup();
  const mobile = screen.getByRole("textbox", { name: "Mobile" });
  const email = screen.getByRole("textbox", { name: "Email (optional)" });
  expect(mobile).toHaveAttribute("type", "tel");
  expect(email).toHaveAttribute("type", "email");
  expect(mobile).toBeRequired();
  expect(email).not.toBeRequired();
  await user.type(screen.getByRole("textbox", { name: "First name" }), "Ari");
  await user.selectOptions(screen.getByRole("combobox"), "configured");
  await user.type(email, "example@example.test");
  await user.click(screen.getByRole("button", { name: "Review & register" }));
  expect(onSubmit).not.toHaveBeenCalled();
});

it("shows localized mobile guidance when the format fails", async () => {
  const user = userEvent.setup();
  const { onSubmit } = setup("th");
  await user.type(screen.getByLabelText("ชื่อ"), "อารีย์");
  await user.selectOptions(screen.getByLabelText("เพศ"), "configured");
  const mobile = screen.getByLabelText("เบอร์โทรศัพท์");
  await user.type(mobile, "+66812345678{Enter}");
  expect(onSubmit).not.toHaveBeenCalled();
  expect(mobile).toHaveAttribute("aria-invalid", "true");
  expect(screen.getByRole("alert")).toHaveTextContent(
    "กรอกตัวเลข 9–10 หลัก เช่น 081-234-5678",
  );
  await user.clear(mobile);
  await user.type(mobile, "081-234-5678{Enter}");
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  expect(onSubmit).toHaveBeenCalledTimes(1);
});

it("preserves separate name fields when Thai form returns from advisory review", async () => {
  const user = userEvent.setup();
  const { onSubmit, redisplay } = setup("th");
  const firstName = screen.getByLabelText("ชื่อ");
  const lastName = screen.getByLabelText("นามสกุล (ไม่จำเป็น)");
  const nickname = screen.getByLabelText("ชื่อเล่น (ไม่จำเป็น)");
  const sex = screen.getByLabelText("เพศ");
  expect(firstName).toBeRequired();
  expect(sex).toBeRequired();
  expect(lastName).not.toBeRequired();
  expect(nickname).not.toBeRequired();
  expect(screen.getByLabelText("วันเกิด (ไม่จำเป็น)")).toHaveAttribute(
    "type",
    "date",
  );
  await user.type(firstName, "อารีย์");
  await user.type(lastName, "ตัวอย่าง");
  await user.type(nickname, "เอ");
  await user.selectOptions(sex, "configured");
  await user.type(screen.getByLabelText("เบอร์โทรศัพท์"), "0812345678{Enter}");
  expect(onSubmit).toHaveBeenCalledExactlyOnceWith({
    ...emptyDraft,
    firstName: "อารีย์",
    lastName: "ตัวอย่าง",
    nickname: "เอ",
    sex: "configured",
    mobile: "0812345678",
  });
  redisplay();
  expect(screen.getByLabelText("ชื่อ")).toHaveValue("อารีย์");
  expect(screen.getByLabelText("นามสกุล (ไม่จำเป็น)")).toHaveValue("ตัวอย่าง");
  expect(screen.getByLabelText("ชื่อเล่น (ไม่จำเป็น)")).toHaveValue("เอ");
  expect(screen.getByLabelText("เพศ")).toHaveValue("configured");
  expect(screen.getByLabelText("เบอร์โทรศัพท์")).toHaveValue("0812345678");
});
