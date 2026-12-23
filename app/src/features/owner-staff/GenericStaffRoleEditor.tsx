import { useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router-dom";
import { ROUTES } from "../../app/routes";
import { Button } from "../../design/components";
import { ACCOUNTING_SETUP_ROLE, SYSTEM_MANAGER_ROLE, type GenericRoleResult, type loadNativeGenericRoleOptions } from "../../transport/native/owner-staff";
import { ClinicRoleChoices, RoleGrantPreview, SystemManagerChoice, SystemManagerReview } from "./ClinicRoleChoices";
import { MembershipList, type RoleOptionsFailure, type StaffIdentity } from "./StaffRoleEditor";

type Options = Awaited<ReturnType<typeof loadNativeGenericRoleOptions>>;
const clinicalMasterMaintainerRole = "Clinic Clinical Master Maintainer";

function memberships(roles: string[], systemManager?: boolean, clinicalMasterMaintainer?: boolean, accountingSetup?: boolean) {
  return [
    ...roles,
    ...(systemManager ? [SYSTEM_MANAGER_ROLE] : []),
    ...(clinicalMasterMaintainer ? [clinicalMasterMaintainerRole] : []),
    ...(accountingSetup ? [ACCOUNTING_SETUP_ROLE] : []),
  ];
}

export function GenericStaffRoleEditor({ staff, options, loadFailure, onReload, onCancel, onSave }: {
  staff: StaffIdentity;
  options: Options | null;
  loadFailure: RoleOptionsFailure | null;
  onReload: () => void;
  onCancel: () => void;
  onSave: (options: Options, desired: string[], desiredSystemManager?: boolean,
    desiredClinicalMasterMaintainer?: boolean, desiredAccountingSetup?: boolean) => Promise<GenericRoleResult>;
}) {
  const { t } = useTranslation();
  const id = useId();
  const heading = useRef<HTMLHeadingElement>(null);
  const deltaHeading = useRef<HTMLHeadingElement>(null);
  const editor = useRef<HTMLElement>(null);
  const restoreChoices = useRef(false);
  const outcome = useRef<HTMLParagraphElement>(null);
  const mounted = useRef(false);
  const sending = useRef(false);
  const [desired, setDesired] = useState<string[] | null>(null);
  const [desiredSystemManager, setDesiredSystemManager] = useState<boolean>();
  const [desiredClinicalMasterMaintainer, setDesiredClinicalMasterMaintainer] = useState<boolean>();
  const [desiredAccountingSetup, setDesiredAccountingSetup] = useState<boolean>();
  const [reviewing, setReviewing] = useState(false);
  const [saving, setSaving] = useState(false);
  const [result, setResult] = useState<GenericRoleResult | null>(null);
  const original = options?.roles ?? [];
  const selection = desired ?? original;
  const added = selection.filter((role) => !original.includes(role));
  const removed = original.filter((role) => !selection.includes(role));
  const assigned = options?.systemManager?.assigned;
  const systemManagerSelection = desiredSystemManager ?? assigned;
  const systemManagerChanged = systemManagerSelection !== assigned;
  const clinicalAssigned = options?.clinicalMasterMaintainer?.assigned;
  const clinicalSelection = desiredClinicalMasterMaintainer ?? clinicalAssigned;
  const clinicalChanged = clinicalAssigned !== undefined && clinicalSelection !== clinicalAssigned;
  const needsClinicalWithdrawal = clinicalAssigned !== undefined && clinicalSelection === true &&
    removed.includes("Item Manager");
  const accountingAssigned = options?.accountingSetup?.assigned;
  const accountingSelection = desiredAccountingSetup ?? accountingAssigned;
  const accountingChanged = accountingAssigned !== undefined && accountingSelection !== accountingAssigned;
  const ordinaryChanged = added.length > 0 || removed.length > 0;
  const removesAdmin = accountingAssigned === true &&
    options?.choices.some(({ role, clinicRole }) => clinicRole === "ADM" && removed.includes(role));
  const accountingBlock = removesAdmin ? "ownerStaff.accountingSetup.revokeFirst"
    : accountingChanged && (ordinaryChanged || systemManagerChanged || clinicalChanged)
      ? "ownerStaff.accountingSetup.saveSeparately" : undefined;
  const changed = ordinaryChanged || systemManagerChanged || clinicalChanged || accountingChanged;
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
      const field = editor.current;
      const choice = accountingChanged ? 'input[name="accountingSetup"]'
        : !ordinaryChanged && clinicalChanged ? 'input[name="clinicalMasterMaintainer"]'
        : !ordinaryChanged && systemManagerChanged ? 'input[name="systemManager"]' : "input:checked";
      (field?.querySelector<HTMLInputElement>(choice) ?? field?.querySelector<HTMLInputElement>("input"))?.focus();
    }
  }, [reviewing, ordinaryChanged, systemManagerChanged, clinicalChanged, accountingChanged]);
  useEffect(() => { if (result || loadFailure) outcome.current?.focus(); }, [result, loadFailure]);

  async function confirm() {
    if (!options || !editable || !reviewing || !changed || needsClinicalWithdrawal || accountingBlock || failure || result || sending.current) return;
    sending.current = true;
    setSaving(true);
    const status = await onSave(options, selection,
      systemManagerChanged ? systemManagerSelection : undefined,
      clinicalChanged ? clinicalSelection : undefined,
      accountingChanged ? accountingSelection : undefined);
    if (!mounted.current) return;
    setResult(status);
    setReviewing(false);
    setSaving(false);
  }

  return (
    <section ref={editor} className="owner-staff-edit owner-staff-assignment" aria-labelledby={`${id}-title`}>
      <h3 ref={heading} tabIndex={-1} id={`${id}-title`}>
        {t("ownerStaff.generic.title")}{options && staff.displayName !== staff.userId && <> · <bdi>{staff.displayName}</bdi></>}
      </h3>
      {options && !failure && !reviewing && <bdi className="owner-staff-id">{staff.userId}</bdi>}
      {!options && !loadFailure && <p role="status">{t("ownerStaff.rolesLoading")}</p>}
      {options && !failure && !result && (
        <>
          <h4>{t("ownerStaff.generic.current")}</h4>
          <MembershipList roles={memberships(original, assigned, clinicalAssigned, accountingAssigned)} />
          {!editable && <p role="status" data-testid="owner-staff-generic-readonly">{t("ownerStaff.generic.readOnly")}</p>}
          {editable && !reviewing && (
            options.choices.length ? (
              <fieldset className="owner-staff-choices">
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
            ) : assigned === undefined && clinicalAssigned === undefined && accountingAssigned === undefined
              ? <p>{t("ownerStaff.generic.none")}</p> : null
          )}
          {editable && !reviewing && systemManagerSelection !== undefined &&
            <SystemManagerChoice checked={systemManagerSelection} onChange={setDesiredSystemManager} />}
          {editable && !reviewing && clinicalSelection !== undefined && (
            <fieldset className="owner-staff-choices" data-testid="owner-staff-clinical-master-maintainer">
              <legend>{t("ownerStaff.clinicalMasterMaintainer.section")}</legend>
              <label className="owner-staff-choice">
                <input type="checkbox" name="clinicalMasterMaintainer" checked={clinicalSelection}
                  aria-describedby={`${id}-clinical-scope${needsClinicalWithdrawal ? ` ${id}-clinical-withdrawal` : ""}`}
                  onChange={(event) => setDesiredClinicalMasterMaintainer(event.currentTarget.checked)} />
                <strong>{clinicalMasterMaintainerRole}</strong>
              </label>
              <p id={`${id}-clinical-scope`} className="owner-staff-choice-scope">
                {t("ownerStaff.clinicalMasterMaintainer.effect")}
              </p>
              <div role="status">
                {needsClinicalWithdrawal && (
                  <p id={`${id}-clinical-withdrawal`} className="owner-staff-choice-scope">
                    <strong>{t("ownerStaff.clinicalMasterMaintainer.withdrawWithAdmin")}</strong>
                  </p>
                )}
              </div>
            </fieldset>
          )}
          {editable && !reviewing && accountingSelection !== undefined && (
            <fieldset className="owner-staff-choices">
              <legend>{t("ownerStaff.accountingSetup.section")}</legend>
              <label className="owner-staff-choice">
                <input type="checkbox" name="accountingSetup" checked={accountingSelection}
                  aria-describedby={`${id}-accounting-scope${accountingBlock ? ` ${id}-accounting-block` : ""}`}
                  onChange={(event) => setDesiredAccountingSetup(event.currentTarget.checked)} />
                <strong>{ACCOUNTING_SETUP_ROLE}</strong>
              </label>
              <p id={`${id}-accounting-scope`} className="owner-staff-choice-scope">
                {t("ownerStaff.accountingSetup.effect")}
              </p>
              <div role="status">
                {accountingBlock && (
                  <p id={`${id}-accounting-block`} className="owner-staff-choice-scope">
                    <strong>{t(accountingBlock)}</strong>
                  </p>
                )}
              </div>
            </fieldset>
          )}
          {reviewing && (
            <section className="owner-staff-delta" aria-labelledby={`${id}-delta`} data-testid="owner-staff-generic-delta">
              <h4 ref={deltaHeading} tabIndex={-1} id={`${id}-delta`}>{t("ownerStaff.generic.review")}</h4>
              <p>{t("ownerStaff.exact.label")}: <bdi>{staff.userId}</bdi></p>
              {ordinaryChanged && <>
                <p className="pc-field__hint">{t("ownerStaff.rolePreview.explanation")}</p>
                <h4>{t("ownerStaff.generic.add")}</h4>
                <RoleGrantPreview choices={options.choices.filter(({ role }) => added.includes(role))} />
                <h4>{t("ownerStaff.generic.remove")}</h4>
                <RoleGrantPreview choices={options.choices.filter(({ role }) => removed.includes(role))} />
                <p>{t("ownerStaff.generic.preserve")}</p>
              </>}
              {systemManagerChanged && <SystemManagerReview assigned={systemManagerSelection === true} />}
              {clinicalChanged && (
                <div className="owner-staff-role-group">
                  <h4>{t(clinicalSelection ? "ownerStaff.clinicalMasterMaintainer.grant" : "ownerStaff.clinicalMasterMaintainer.remove")}</h4>
                  <p>{t(clinicalSelection ? "ownerStaff.clinicalMasterMaintainer.effect" : "ownerStaff.clinicalMasterMaintainer.removal")}</p>
                </div>
              )}
              {accountingChanged && (
                <div className="owner-staff-role-group">
                  <h4>{t(accountingSelection ? "ownerStaff.accountingSetup.grant" : "ownerStaff.accountingSetup.remove")}</h4>
                  <p>{t(accountingSelection ? "ownerStaff.accountingSetup.effect" : "ownerStaff.accountingSetup.removal")}</p>
                </div>
              )}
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
          <MembershipList roles={memberships(selection, systemManagerSelection, clinicalSelection, accountingSelection)} />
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
          <Button variant="primary" disabled={!changed || needsClinicalWithdrawal || !!accountingBlock}
            aria-describedby={[
              ...(needsClinicalWithdrawal ? [`${id}-clinical-withdrawal`] : []),
              ...(accountingBlock ? [`${id}-accounting-block`] : []),
            ].join(" ") || undefined}
            onClick={() => setReviewing(true)} data-testid="owner-staff-generic-review">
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
