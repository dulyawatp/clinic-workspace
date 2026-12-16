import { useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router-dom";
import { ROUTES } from "../../app/routes";
import { Button } from "../../design/components";
import type { GenericRoleResult, loadNativeGenericRoleOptions } from "../../transport/native/owner-staff";
import { ClinicRoleChoices, RoleGrantPreview } from "./ClinicRoleChoices";
import { MembershipList, type RoleOptionsFailure, type StaffIdentity } from "./StaffRoleEditor";

type Options = Awaited<ReturnType<typeof loadNativeGenericRoleOptions>>;

export function GenericStaffRoleEditor({ staff, options, loadFailure, onReload, onCancel, onSave }: {
  staff: StaffIdentity;
  options: Options | null;
  loadFailure: RoleOptionsFailure | null;
  onReload: () => void;
  onCancel: () => void;
  onSave: (options: Options, desired: string[]) => Promise<GenericRoleResult>;
}) {
  const { t } = useTranslation();
  const id = useId();
  const heading = useRef<HTMLHeadingElement>(null);
  const deltaHeading = useRef<HTMLHeadingElement>(null);
  const choicesField = useRef<HTMLFieldSetElement>(null);
  const restoreChoices = useRef(false);
  const outcome = useRef<HTMLParagraphElement>(null);
  const mounted = useRef(false);
  const sending = useRef(false);
  const [desired, setDesired] = useState<string[] | null>(null);
  const [reviewing, setReviewing] = useState(false);
  const [saving, setSaving] = useState(false);
  const [result, setResult] = useState<GenericRoleResult | null>(null);
  const original = options?.roles ?? [];
  const selection = desired ?? original;
  const added = selection.filter((role) => !original.includes(role));
  const removed = original.filter((role) => !selection.includes(role));
  const editable = options?.editContract === "checked-membership-v1";
  const failure = loadFailure ?? (result === "saved" ? null : result);

  useLayoutEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);
  useEffect(() => { heading.current?.focus(); }, []);
  useEffect(() => {
    if (reviewing) deltaHeading.current?.focus();
    else if (restoreChoices.current) {
      restoreChoices.current = false;
      const field = choicesField.current;
      (field?.querySelector<HTMLInputElement>("input:checked") ?? field?.querySelector<HTMLInputElement>("input"))?.focus();
    }
  }, [reviewing]);
  useEffect(() => { if (result || loadFailure) outcome.current?.focus(); }, [result, loadFailure]);

  async function confirm() {
    if (!options || !editable || !reviewing || !(added.length || removed.length) || failure || result || sending.current) return;
    sending.current = true;
    setSaving(true);
    const status = await onSave(options, selection);
    if (!mounted.current) return;
    setResult(status);
    setReviewing(false);
    setSaving(false);
  }

  return (
    <section className="owner-staff-edit owner-staff-assignment" aria-labelledby={`${id}-title`}>
      <h3 ref={heading} tabIndex={-1} id={`${id}-title`}>
        {t("ownerStaff.generic.title")}{options && staff.displayName !== staff.userId && <> · <bdi>{staff.displayName}</bdi></>}
      </h3>
      {options && !failure && !reviewing && <bdi className="owner-staff-id">{staff.userId}</bdi>}
      {!options && !loadFailure && <p role="status">{t("ownerStaff.rolesLoading")}</p>}
      {options && !failure && !result && (
        <>
          <h4>{t("ownerStaff.generic.current")}</h4>
          <MembershipList roles={original} />
          {!editable && <p role="status" data-testid="owner-staff-generic-readonly">{t("ownerStaff.generic.readOnly")}</p>}
          {editable && !reviewing && (
            options.choices.length ? (
              <fieldset ref={choicesField} className="owner-staff-choices">
                <legend>{t("ownerStaff.generic.after")}</legend>
                <p className="pc-field__hint">{t("ownerStaff.generic.selectionHint")}</p>
                <ClinicRoleChoices choices={options.choices} selected={selection} onSelection={(role, checked) => {
                  setDesired((current) => {
                    const next = new Set(current ?? original);
                    if (checked) next.add(role);
                    else next.delete(role);
                    return options.choices.map((choice) => choice.role).filter((item) => next.has(item));
                  });
                }} />
              </fieldset>
            ) : <p>{t("ownerStaff.generic.none")}</p>
          )}
          {reviewing && (
            <section className="owner-staff-delta" aria-labelledby={`${id}-delta`} data-testid="owner-staff-generic-delta">
              <h4 ref={deltaHeading} tabIndex={-1} id={`${id}-delta`}>{t("ownerStaff.generic.review")}</h4>
              <p>{t("ownerStaff.exact.label")}: <bdi>{staff.userId}</bdi></p>
              <p className="pc-field__hint">{t("ownerStaff.rolePreview.explanation")}</p>
              <h4>{t("ownerStaff.generic.add")}</h4>
              <RoleGrantPreview choices={options.choices.filter(({ role }) => added.includes(role))} />
              <h4>{t("ownerStaff.generic.remove")}</h4>
              <RoleGrantPreview choices={options.choices.filter(({ role }) => removed.includes(role))} />
              <p>{t("ownerStaff.generic.preserve")}</p>
            </section>
          )}
        </>
      )}
      {saving && <p role="status">{t("ownerStaff.generic.saving")}</p>}
      {failure && (
        <p ref={outcome} tabIndex={-1} role="alert" className="owner-staff-edit-alert" data-testid={`owner-staff-generic-${failure}`}>
          {t(`ownerStaff.generic.failure.${failure}`)}
        </p>
      )}
      {result === "saved" && (
        <div className="owner-staff-delta" data-testid="owner-staff-generic-result">
          <p ref={outcome} tabIndex={-1} role="status" data-testid="owner-staff-generic-saved">{t("ownerStaff.generic.saved")}</p>
          <h4>{t("ownerStaff.generic.current")}</h4>
          <MembershipList roles={selection} />
        </div>
      )}
      <div className="owner-staff-page-buttons">
        {editable && !failure && !result && (reviewing ? (
          <>
            <Button variant="primary" disabled={saving} onClick={() => void confirm()} data-testid="owner-staff-generic-save">
              {t("ownerStaff.generic.confirm")}
            </Button>
            <Button disabled={saving} onClick={() => {
              restoreChoices.current = true;
              setReviewing(false);
            }}>{t("ownerStaff.changeSelection")}</Button>
          </>
        ) : (
          <Button variant="primary" disabled={!(added.length || removed.length)} onClick={() => setReviewing(true)} data-testid="owner-staff-generic-review">
            {t("ownerStaff.generic.review")}
          </Button>
        ))}
        {(failure === "stale" || failure === "validation" || failure === "unavailable") && (
          <Button onClick={onReload}>{t("ownerStaff.reloadRoles")}</Button>
        )}
        <Button disabled={saving} onClick={onCancel}>{t(result ? "ownerStaff.generic.close" : "action.cancel")}</Button>
        {failure === "expired" && (
          <Link className="pc-button pc-button--secondary" to={`${ROUTES.login}?reason=expired`}>
            {t("page.signin.title")}
          </Link>
        )}
      </div>
    </section>
  );
}
