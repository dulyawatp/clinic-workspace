import { useEffect, useId, useRef, useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { Button } from "../../design/components";
import { captureClinicRequestContext } from "../../transport/native/frappe";
import {
  canCreateNativeOwnerCashier,
  createNativeOwnerCashier,
  type OwnerCashierIdentity,
  type OwnerCashierOutcome,
} from "../../transport/native/owner-cashier";

const copy = {
  en: {
    title: "Add cashier",
    hint: "Create a new account with the Clinic Cashier role.",
    review: "Review cashier details",
    reviewHeading: "Check these details before creating the cashier account",
    confirm: "Confirm cashier creation",
    edit: "Edit details",
    cancel: "Cancel",
    invalid: "Enter a first name, last name, and valid email address.",
    pending: "Creating cashier account…",
    created: "Cashier account created.",
    setup: "Sign-in is not set up here.",
    duplicate: "This email address is already in use. Check the staff directory or enter a different email address.",
    duplicateNoDirectory: "This email address is already in use. Enter a different email address.",
    validation: "The account details were not accepted. Check them before confirming again.",
    uncertain: "Could not verify whether the cashier account was created. Check the staff directory for this email. If you don’t find it, ask an administrator to verify the account before submitting again.",
    uncertainNoDirectory: "Could not verify whether the cashier account was created. Ask an administrator to check this email before submitting again.",
    expired: "Your session expired. Sign in again before adding a cashier.",
    denied: "You no longer have access to create a cashier account here.",
    reload: "Refresh staff directory",
  },
  th: {
    title: "เพิ่มแคชเชียร์",
    hint: "สร้างบัญชีใหม่พร้อมบทบาท Clinic Cashier",
    review: "ตรวจสอบข้อมูลแคชเชียร์",
    reviewHeading: "ตรวจสอบข้อมูลก่อนสร้างบัญชีแคชเชียร์",
    confirm: "ยืนยันการสร้างบัญชีแคชเชียร์",
    edit: "แก้ไขข้อมูล",
    cancel: "ยกเลิก",
    invalid: "กรอกชื่อ นามสกุล และอีเมลที่ถูกต้อง",
    pending: "กำลังสร้างบัญชีแคชเชียร์…",
    created: "สร้างบัญชีแคชเชียร์แล้ว",
    setup: "หน้านี้ไม่ได้ตั้งค่าการเข้าสู่ระบบให้บัญชีนี้",
    duplicate: "อีเมลนี้ถูกใช้แล้ว ตรวจสอบรายชื่อพนักงานหรือใช้อีเมลอื่น",
    duplicateNoDirectory: "อีเมลนี้ถูกใช้แล้ว กรุณาใช้อีเมลอื่น",
    validation: "ระบบไม่รับข้อมูลบัญชีนี้ ตรวจสอบข้อมูลก่อนยืนยันอีกครั้ง",
    uncertain: "ยืนยันไม่ได้ว่าสร้างบัญชีแคชเชียร์สำเร็จหรือไม่ ตรวจสอบอีเมลนี้ในรายชื่อพนักงาน หากไม่พบ ให้ผู้ดูแลระบบตรวจสอบบัญชีก่อนส่งอีกครั้ง",
    uncertainNoDirectory: "ยืนยันไม่ได้ว่าสร้างบัญชีแคชเชียร์สำเร็จหรือไม่ โปรดให้ผู้ดูแลระบบตรวจสอบอีเมลนี้ก่อนส่งอีกครั้ง",
    expired: "เซสชันหมดอายุ เข้าสู่ระบบอีกครั้งก่อนเพิ่มแคชเชียร์",
    denied: "คุณไม่มีสิทธิ์สร้างบัญชีแคชเชียร์จากหน้านี้แล้ว",
    reload: "โหลดรายชื่อพนักงานใหม่",
  },
};

const fields = [
  { name: "firstName", type: "text", autoComplete: "given-name" },
  { name: "lastName", type: "text", autoComplete: "family-name" },
  { name: "email", type: "email", autoComplete: "email" },
] as const;
const emptyIdentity: OwnerCashierIdentity = { firstName: "", lastName: "", email: "" };
type Step = "closed" | "edit" | "review" | "pending" | OwnerCashierOutcome;

export function AddCashier({ onReload }: { onReload?: () => void }) {
  const { t, i18n } = useTranslation();
  const text = copy[i18n.language === "th" ? "th" : "en"];
  const id = useId();
  const firstField = useRef<HTMLInputElement>(null);
  const emailField = useRef<HTMLInputElement>(null);
  const reviewHeading = useRef<HTMLHeadingElement>(null);
  const startActions = useRef<HTMLDivElement>(null);
  const [scope, setScope] = useState<{ signal: AbortSignal; isCurrent: () => boolean } | null>(null);
  const [step, setStep] = useState<Step>("closed");
  const [identity, setIdentity] = useState(emptyIdentity);
  const [duplicateEmail, setDuplicateEmail] = useState("");
  const [invalid, setInvalid] = useState(false);
  const writing = useRef(false);
  const returningToStart = useRef(false);

  useEffect(() => {
    const controller = new AbortController();
    const signal = controller.signal;
    const isCurrent = captureClinicRequestContext();
    void canCreateNativeOwnerCashier(signal).then((available) => {
      if (available && !signal.aborted && isCurrent()) setScope({ signal, isCurrent });
    });
    return () => controller.abort();
  }, []);

  useEffect(() => {
    if (step === "edit" || step === "validation") firstField.current?.focus();
    if (step === "duplicate") emailField.current?.focus();
    if (step === "review") reviewHeading.current?.focus();
    if (step === "closed" && returningToStart.current) {
      startActions.current?.querySelector("button")?.focus();
      returningToStart.current = false;
    }
  }, [step]);

  if (!scope) return null;

  const editing = step === "edit" || step === "duplicate" || step === "validation";
  const duplicate = duplicateEmail !== "" && identity.email.trim().toLowerCase() === duplicateEmail;

  function review(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const candidate = {
      firstName: identity.firstName.trim(),
      lastName: identity.lastName.trim(),
      email: identity.email.trim().toLowerCase(),
    };
    const invalidField = fields.find(({ name }) => !candidate[name] || candidate[name].length > 140);
    if (invalidField) {
      const field = event.currentTarget.elements.namedItem(invalidField.name) as HTMLInputElement;
      setInvalid(true);
      field.focus();
      return;
    }
    if (duplicate) return;
    setIdentity(candidate);
    setInvalid(false);
    setStep("review");
  }

  async function confirm() {
    if (!scope || scope.signal.aborted || writing.current || step !== "review") return;
    if (!scope.isCurrent()) {
      setStep("expired");
      return;
    }
    writing.current = true;
    setStep("pending");
    const result = await createNativeOwnerCashier(identity);
    writing.current = false;
    if (scope.signal.aborted) return;
    const outcome = scope.isCurrent() ? result : "uncertain";
    setStep(outcome);
    if (outcome === "duplicate") setDuplicateEmail(identity.email);
    if (outcome === "created") onReload?.();
  }

  return (
    <section className="owner-staff-edit owner-staff-add" aria-labelledby={`${id}-title`}>
      <h3 id={`${id}-title`}>{text.title}</h3>
      {step === "closed" && (
        <div className="owner-staff-page-buttons" ref={startActions}>
          <Button onClick={() => setStep("edit")}>{text.title}</Button>
        </div>
      )}
      {editing && (
        <form onSubmit={review}>
          <p>{text.hint}</p>
          <div className="owner-staff-add-identity">
            {fields.map(({ name, type, autoComplete }) => {
              const inputId = `${id}-cashier-${name}`;
              return (
                <div className="pc-field" key={name}>
                  <label className="pc-field__label" htmlFor={inputId}>{t(`ownerStaff.add.${name}`)}</label>
                  <input
                    ref={name === "firstName" ? firstField : name === "email" ? emailField : undefined}
                    id={inputId}
                    name={name}
                    type={type}
                    autoComplete={autoComplete}
                    maxLength={140}
                    required
                    value={identity[name]}
                    aria-invalid={name === "email" && duplicate ? true : undefined}
                    aria-describedby={name === "email" && duplicate ? `${id}-duplicate` : undefined}
                    onChange={(event) => {
                      const value = event.currentTarget.value;
                      setIdentity((current) => ({ ...current, [name]: value }));
                      setInvalid(false);
                    }}
                  />
                </div>
              );
            })}
          </div>
          {invalid && <p className="owner-staff-edit-alert" role="alert">{text.invalid}</p>}
          {duplicate && <p id={`${id}-duplicate`} className="owner-staff-edit-alert" role="alert">
            {onReload ? text.duplicate : text.duplicateNoDirectory}
          </p>}
          {step === "validation" && <p className="owner-staff-edit-alert" role="alert">{text.validation}</p>}
          <div className="owner-staff-page-buttons">
            <Button variant="primary" type="submit" disabled={duplicate}>{text.review}</Button>
            <Button onClick={() => {
              setIdentity(emptyIdentity);
              setInvalid(false);
              returningToStart.current = true;
              setStep("closed");
            }}>{text.cancel}</Button>
          </div>
        </form>
      )}
      {(step === "review" || step === "pending") && (
        <div className="owner-staff-add-confirmation">
          <h4 ref={reviewHeading} tabIndex={-1}>{text.reviewHeading}</h4>
          <dl className="owner-staff-details">
            <div><dt>{t("ownerStaff.add.firstName")}</dt><dd><bdi>{identity.firstName}</bdi></dd></div>
            <div><dt>{t("ownerStaff.add.lastName")}</dt><dd><bdi>{identity.lastName}</bdi></dd></div>
            <div><dt>{t("ownerStaff.add.email")}</dt><dd><bdi>{identity.email}</bdi></dd></div>
            <div><dt>{t("ownerStaff.add.assignedRoles")}</dt><dd><bdi>Clinic Cashier</bdi></dd></div>
          </dl>
          <p>{text.setup}</p>
          <div className="owner-staff-page-buttons">
            <Button variant="primary" onClick={confirm} disabled={step === "pending"}>{text.confirm}</Button>
            <Button onClick={() => setStep("edit")} disabled={step === "pending"}>{text.edit}</Button>
          </div>
        </div>
      )}
      <div role="status" aria-atomic="true" className="owner-staff-add-status">
        {step === "pending" && <p>{text.pending}</p>}
        {step === "created" && (
          <div className="owner-staff-add-confirmation">
            <p><strong>{text.created}</strong></p>
            <p><bdi>{identity.email}</bdi></p>
            <p>{text.setup}</p>
          </div>
        )}
      </div>
      {(step === "uncertain" || step === "expired" || step === "denied") && (
        <div className="owner-staff-edit-alert" role="alert">
          <p>{step === "uncertain" && !onReload ? text.uncertainNoDirectory : text[step]}</p>
          {step === "uncertain" && <p><bdi>{identity.email}</bdi></p>}
        </div>
      )}
      {step === "uncertain" && onReload && <Button onClick={onReload}>{text.reload}</Button>}
    </section>
  );
}
