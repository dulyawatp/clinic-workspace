import { type InputHTMLAttributes, useId, useState } from "react";
import { useTranslation } from "react-i18next";
import { Button, Card } from "../../design/components";
import "./patients.css";

export type LivePatientRegistrationDraft = {
  firstName: string;
  lastName: string;
  nickname: string;
  sex: string;
  dob: string;
  mobile: string;
  phone?: string;
  email: string;
};

export type LivePatientRegistrationLabels = {
  nickname: string;
  mobileHint: string;
};

type LivePatientRegistrationFormProps = {
  value: LivePatientRegistrationDraft;
  onChange: (draft: LivePatientRegistrationDraft) => void;
  onSubmit: (draft: LivePatientRegistrationDraft) => void;
  labels: LivePatientRegistrationLabels;
  sexOptions: readonly { value: string; label: string }[];
  disabled?: boolean;
  allowTelephone?: boolean;
};

// Accept national digits and the same formatting separators as the server.
const mobilePattern = String.raw`(?:[\x20\x28\x29\x2D]*[0-9]){9,10}[\x20\x28\x29\x2D]*`;

export function LivePatientRegistrationForm({
  value,
  onChange,
  onSubmit,
  labels,
  sexOptions,
  disabled = false,
  allowTelephone = false,
}: LivePatientRegistrationFormProps) {
  const { t } = useTranslation();
  const id = useId();
  const [mobileFormatInvalid, setMobileFormatInvalid] = useState(false);
  const selectedSex = sexOptions.some((option) => option.value === value.sex)
    ? value.sex
    : "";

  function update(field: keyof LivePatientRegistrationDraft, next: string) {
    onChange({ ...value, [field]: next });
  }

  function input(
    field: Exclude<keyof LivePatientRegistrationDraft, "sex">,
    label: string,
    attributes: Pick<
      InputHTMLAttributes<HTMLInputElement>,
      "type" | "required" | "maxLength" | "pattern"
    > = {},
    hint?: string,
  ) {
    const fieldId = `${id}-${field}`;
    const hintId = `${fieldId}-hint`;
    const invalid = field === "mobile" && mobileFormatInvalid;
    return (
      <div
        className={
          attributes.required
            ? "patient-create-field patient-create-field--required"
            : "patient-create-field"
        }
      >
        <label htmlFor={fieldId}>{label}</label>
        <input
          {...attributes}
          id={fieldId}
          value={value[field] ?? ""}
          disabled={disabled}
          aria-describedby={hint ? hintId : undefined}
          aria-invalid={invalid || undefined}
          title={hint}
          onInvalid={(event) => {
            if (field === "mobile") {
              setMobileFormatInvalid(
                event.currentTarget.validity.patternMismatch,
              );
            }
          }}
          onChange={(event) => {
            if (field === "mobile") setMobileFormatInvalid(false);
            update(field, event.target.value);
          }}
        />
        {hint && (
          <p
            id={hintId}
            className={
              invalid ? "patient-create-field-error" : "patient-create-hint"
            }
            role={invalid ? "alert" : undefined}
          >
            {hint}
          </p>
        )}
      </div>
    );
  }

  function optional(label: string) {
    return `${label} (${t("form.optional")})`;
  }

  return (
    <Card title={t("patientCreate.cardTitle")}>
      <form
        className="patient-create-form"
        aria-label={t("surface.PAT-02")}
        autoComplete="off"
        onSubmit={(event) => {
          event.preventDefault();
          if (!disabled && selectedSex) onSubmit(value);
        }}
      >
        <p className="patient-create-hint">{t("patientCreate.requiredNote")}</p>
        <div className="patient-create-grid">
          {input("firstName", t("field.first"), {
            required: true,
            maxLength: 140,
            pattern: String.raw`.*\S.*`,
          })}
          {input("lastName", optional(t("field.last")), { maxLength: 140 })}
          {input("nickname", optional(labels.nickname), { maxLength: 140 })}
          <div className="patient-create-field patient-create-field--required">
            <label htmlFor={`${id}-sex`}>{t("field.sex")}</label>
            <select
              id={`${id}-sex`}
              required
              disabled={disabled}
              value={selectedSex}
              onChange={(event) => update("sex", event.target.value)}
            >
              <option value="" disabled>
                {t("patientCreate.select")}
              </option>
              {sexOptions.map((option) => (
                <option key={option.value} value={option.value}>
                  {option.label}
                </option>
              ))}
            </select>
          </div>
          {input("dob", optional(t("field.dob")), { type: "date" })}
        </div>
        <fieldset className="patient-create-group">
          <legend>{t("patientCreate.section.contact")}</legend>
          <div className="patient-create-grid">
            {input(
              "mobile",
              t(allowTelephone ? "patientContacts.mobile" : "field.phone"),
              {
                required: true,
                type: "tel",
                maxLength: 32,
                pattern: mobilePattern,
              },
              labels.mobileHint,
            )}
            {allowTelephone &&
              input(
                "phone",
                optional(t("patientContacts.phone")),
                { type: "tel" },
                t("patientContacts.registrationPhoneHint"),
              )}
            {input("email", t("field.email"), {
              type: "email",
              maxLength: 140,
            })}
          </div>
        </fieldset>
        <div className="patient-create-actions">
          <Button type="submit" variant="primary" disabled={disabled}>
            {t("patientCreate.review")}
          </Button>
        </div>
      </form>
    </Card>
  );
}
