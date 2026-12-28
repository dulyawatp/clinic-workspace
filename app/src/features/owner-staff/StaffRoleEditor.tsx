import { useEffect, useId, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router-dom";
import { ROUTES } from "../../app/routes";
import { Button } from "../../design/components";
import {
  confirmNativeOwnerRoleAssignment,
  isProtectedStaffRoleName,
  type OwnerStaffRoleOptions,
  type OwnerStaffRoleUpdate,
  type RoleAssignmentResult,
} from "../../transport/native/owner-staff";

export type StaffIdentity = { userId: string; displayName: string };
export type RoleOptionsFailure = "denied" | "expired" | "unavailable";
type Failure = Exclude<RoleAssignmentResult["kind"], "saved" | "uncertain"> | "unavailable";

// Recognize stable assignment keys, never infer grants from workspace names.
// Native role membership always comes from the server-selected catalog.
const ownPaymentPrinterKey = "CAS_OWN_PAYMENT_PRINTER";
const knownKeys = new Set([
  "REC", "DOC", "PHA", "CAS", "MGR", "ADM",
  "PHA_BATCH_CREATOR", "PHA_BATCH_READER", "PHA_PURCHASING", "PHA_PAYMENT_METHOD_SELECTOR",
  "PHA_ACCOUNT_READER",
  "CAS_CUSTOMER_SELECTOR", "CAS_ITEM_READER", "CAS_ACCOUNT_SELECTOR",
  "CAS_INVOICE_POSTER", "CAS_PAYMENT_POSTER", ownPaymentPrinterKey,
  "PHA_ITEM_CREATOR", "PHA_ITEM_PRICE_CREATOR", "PHA_PRICE_LIST_READER",
  "PHA_MEDICATION_READER", "PHA_MEDICATION_CREATOR", "PHA_MEDICATION_WRITER",
  "PHA_MEDICATION_CLASS_READER", "PHA_DOSAGE_FORM_READER", "PHA_DISPENSING_LINK",
  "PHA_PICK_LIST_LINK", "DOC_MEDICATION_READER", "DOC_ITEM_READER", "DOC_OWN_MEDICATION_SUBMITTER",
  "CLINICAL_MASTER_MAINTAINER", "REC_PATIENT_READER", "REC_PATIENT_CREATOR", "REC_PATIENT_EDITOR",
]);
const choiceScope = new Map([
  [ownPaymentPrinterKey, "ownerStaff.ownPaymentPrinterScope"],
  ["PHA_DISPENSING_LINK", "ownerStaff.dispensingLinkScope"],
  ["PHA_PICK_LIST_LINK", "ownerStaff.pickListLinkScope"],
  ["DOC_OWN_MEDICATION_SUBMITTER", "ownerStaff.ownMedicationSubmitterScope"],
]);

function grantChoices({ allowedAdditions, currentRoles }: OwnerStaffRoleOptions) {
  const groups = new Map<string, typeof allowedAdditions>();
  for (const entry of allowedAdditions) {
    if (!knownKeys.has(entry.key)) continue;
    const group = groups.get(entry.key) ?? [];
    group.push(entry);
    groups.set(entry.key, group);
  }
  return [...groups].flatMap(([key, group]) => {
    // A key is atomic: never offer the innocuous half of a protected bundle.
    if (group.some(({ role, label }) =>
      isProtectedStaffRoleName(role) || isProtectedStaffRoleName(label)
    )) return [];
    const added = group.filter(({ role }) => !currentRoles.includes(role));
    return added.length > 0 ? [{ key, added }] : [];
  });
}

export function StaffRoleEditor(props: {
  staff: StaffIdentity;
  options: OwnerStaffRoleOptions | null;
  loadFailure: RoleOptionsFailure | null;
  onReload: () => void;
  onCancel: () => void;
  onConfirm: (reviewId: string) => boolean;
  onOutcome: (reviewId: string, result: RoleAssignmentResult) => void;
}) {
  return <RoleAssignment key={props.staff.userId} {...props} />;
}

function RoleAssignment({
  staff, options, loadFailure, onReload, onCancel, onConfirm, onOutcome,
}: Parameters<typeof StaffRoleEditor>[0]) {
  const { t } = useTranslation();
  const id = useId();
  const heading = useRef<HTMLHeadingElement>(null);
  const deltaHeading = useRef<HTMLHeadingElement>(null);
  const [selected, setSelected] = useState<string[]>([]);
  const [reviewing, setReviewing] = useState(false);
  const [saving, setSaving] = useState(false);
  const [saveFailure, setFailure] = useState<Failure | null>(null);
  const failure = loadFailure ?? saveFailure;

  useEffect(() => {
    heading.current?.focus();
  }, []);

  useEffect(() => {
    if (reviewing) deltaHeading.current?.focus();
  }, [reviewing]);

  const choices = options ? grantChoices(options) : [];
  const proposed = [...new Set(choices
    .filter(({ key }) => selected.includes(key))
    .flatMap(({ added }) => added.map(({ role }) => role)))];

  async function confirm() {
    if (!options?.reviewId || !reviewing || !proposed.length || failure || saving) return;
    const { userId, version, reviewId } = options;
    if (!onConfirm(reviewId)) {
      setFailure("unavailable");
      return;
    }
    setSaving(true);
    const result = await confirmNativeOwnerRoleAssignment(
      { userId, version, reviewId, additions: selected },
      { added: proposed, afterRoles: [...new Set([...options.currentRoles, ...proposed])] },
    );
    onOutcome(reviewId, result);
    if (result.kind !== "saved" && result.kind !== "uncertain") {
      setSaving(false);
      setReviewing(false);
      setSelected([]);
      setFailure(result.kind);
    }
  }

  return (
    <section className="owner-staff-edit owner-staff-assignment" aria-labelledby={`${id}-title`} data-testid="owner-staff-role-editor">
      <h3 ref={heading} tabIndex={-1} id={`${id}-title`}>
        {t("ownerStaff.editRoles")}{(options || !failure) && staff.displayName !== staff.userId && <> · <bdi>{staff.displayName}</bdi></>}
      </h3>
      {options && <bdi className="owner-staff-id">{staff.userId}</bdi>}
      {!options && !failure && <p role="status">{t("ownerStaff.rolesLoading")}</p>}
      {options && (
        <>
          <h4>{t("ownerStaff.currentRoles")}</h4>
          <MembershipList roles={options.currentRoles} />
          {!failure && !reviewing && choices.length > 0 && (
            <>
              <p id={`${id}-hint`}>{t("ownerStaff.rolesHint")}</p>
              <fieldset className="owner-staff-choices" aria-describedby={`${id}-hint`}>
                <legend>{t("ownerStaff.roleChoices")}</legend>
                <div className="owner-staff-choice-grid">
                  {choices.map(({ key, added }) => {
                    const scope = choiceScope.get(key);
                    const label = key === ownPaymentPrinterKey
                      ? t("ownerStaff.ownPaymentPrinterLabel")
                      : added.map(({ label }) => label).join(", ");
                    const labelId = scope ? `${id}-${key}-label` : undefined;
                    const scopeId = scope ? `${id}-${key}-scope` : undefined;
                    return (
                      <label className="owner-staff-choice" key={key}>
                        <input
                          type="checkbox"
                          checked={selected.includes(key)}
                          aria-labelledby={labelId}
                          aria-describedby={scopeId}
                          onChange={(event) => {
                            const checked = event.currentTarget.checked;
                            setSelected((current) => checked
                              ? [...current, key]
                              : current.filter((item) => item !== key));
                          }}
                        />
                        <span>
                          <bdi id={labelId}>{label}</bdi>
                          {scope && (
                            <span className="owner-staff-choice-scope" id={scopeId}>{t(scope)}</span>
                          )}
                        </span>
                      </label>
                    );
                  })}
                </div>
              </fieldset>
            </>
          )}
          {!failure && !choices.length && <p data-testid="owner-staff-role-empty">{t("ownerStaff.noRoleChoices")}</p>}
          {!failure && reviewing && (
            <section className="owner-staff-delta" aria-labelledby={`${id}-delta`} data-testid="owner-staff-role-delta">
              <h4 ref={deltaHeading} tabIndex={-1} id={`${id}-delta`}>{t("ownerStaff.proposedAdditions")}</h4>
              <MembershipList roles={proposed} />
              {selected.map((key) => {
                const scope = choiceScope.get(key);
                return scope && <p key={key}>{t(scope)}</p>;
              })}
              <p>{t("ownerStaff.preserveRoles")}</p>
            </section>
          )}
        </>
      )}
      {saving && <p role="status">{t("ownerStaff.rolesSaving")}</p>}
      {failure && (
        <p className="owner-staff-edit-alert" role="alert" data-testid={`owner-staff-role-${failure}`}>
          {t(`ownerStaff.roleFailure.${failure}`)}
        </p>
      )}
      <div className="owner-staff-page-buttons">
        {!failure && reviewing ? (
          <>
            <Button variant="primary" disabled={saving} onClick={() => void confirm()} data-testid="owner-staff-role-save">
              {t("ownerStaff.confirmAdditions")}
            </Button>
            <Button disabled={saving} onClick={() => setReviewing(false)}>{t("ownerStaff.changeSelection")}</Button>
          </>
        ) : !failure && choices.length > 0 && (
          <Button variant="primary" disabled={!proposed.length} onClick={() => setReviewing(true)} data-testid="owner-staff-role-review">
            {t("ownerStaff.reviewAdditions")}
          </Button>
        )}
        {(failure === "stale" || failure === "validation" || failure === "unavailable") && (
          <Button onClick={onReload} data-testid="owner-staff-role-reload">{t("ownerStaff.reloadRoles")}</Button>
        )}
        <Button disabled={saving} onClick={onCancel}>{t("action.cancel")}</Button>
        {failure === "expired" && (
          <Link className="pc-button pc-button--secondary" to={`${ROUTES.login}?reason=expired`}>
            {t("page.signin.title")}
          </Link>
        )}
      </div>
    </section>
  );
}

export function MembershipList({ roles }: { roles: string[] }) {
  const { t } = useTranslation();
  return roles.length ? (
    <ul className="owner-staff-memberships">
      {roles.map((role) => <li key={role}><bdi>{role}</bdi></li>)}
    </ul>
  ) : <p>{t("ownerStaff.none")}</p>;
}

export function StaffRoleReceipt({ staff, update }: { staff: StaffIdentity; update: OwnerStaffRoleUpdate }) {
  const { t } = useTranslation();
  const heading = useRef<HTMLHeadingElement>(null);
  const changed = update.added.length > 0;
  useEffect(() => {
    heading.current?.focus();
  }, []);

  return (
    <section className="owner-staff-edit owner-staff-assignment" data-testid="owner-staff-role-result">
      <h3 tabIndex={-1} ref={heading}>
        {t(changed ? "ownerStaff.rolesSaved" : "ownerStaff.currentRoles")} · <bdi>{staff.displayName}</bdi>
      </h3>
      {staff.userId !== staff.displayName && <bdi className="owner-staff-id">{staff.userId}</bdi>}
      {changed && (
        <>
          <h4>{t("ownerStaff.confirmedAdditions")}</h4>
          <MembershipList roles={update.added} />
          <h4>{t("ownerStaff.resultingRoles")}</h4>
        </>
      )}
      <MembershipList roles={update.afterRoles} />
    </section>
  );
}
