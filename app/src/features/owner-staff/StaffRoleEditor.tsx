import { useEffect, useId, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router-dom";
import { ROUTES } from "../../app/routes";
import { Button } from "../../design/components";
import { fromWire } from "../../domain/errors";
import {
  confirmNativeOwnerRoleAssignment,
  loadNativeOwnerRoleAssignment,
  type OwnerStaffRoleOptions,
  type OwnerStaffRoleUpdate,
  type RoleAssignmentResult,
} from "../../transport/native/owner-staff";

type StaffIdentity = { userId: string; displayName: string };
type Failure = Exclude<RoleAssignmentResult["kind"], "saved" | "uncertain"> | "unavailable";

// Recognize stable assignment keys, never infer grants from workspace names.
// Native role membership always comes from the server-selected catalog.
const knownKeys = new Set([
  "REC", "DOC", "PHA", "CAS", "MGR", "ADM",
  "PHA_BATCH_CREATOR", "PHA_PURCHASING", "CLINICAL_MASTER_MAINTAINER", "REC_PATIENT_READER",
]);
const forbiddenNames = new Set([
  "owner", "system manager", "administrator", "healthcare administrator",
  "clinic owner practitioner editor", "clinic owner practitioner creator",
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
      forbiddenNames.has(role.trim().toLowerCase()) || forbiddenNames.has(label.trim().toLowerCase())
    )) return [];
    const added = group.filter(({ role }) => !currentRoles.includes(role));
    return added.length > 0 ? [{ key, added }] : [];
  });
}

export function StaffRoleEditor(props: {
  staff: StaffIdentity;
  onCancel: () => void;
  onConfirm: (reviewId: string) => boolean;
  onOutcome: (reviewId: string, result: RoleAssignmentResult) => void;
}) {
  return <RoleAssignment key={props.staff.userId} {...props} />;
}

function RoleAssignment({
  staff, onCancel, onConfirm, onOutcome,
}: Parameters<typeof StaffRoleEditor>[0]) {
  const { t } = useTranslation();
  const id = useId();
  const heading = useRef<HTMLHeadingElement>(null);
  const deltaHeading = useRef<HTMLHeadingElement>(null);
  const [revision, setRevision] = useState(0);
  const [options, setOptions] = useState<OwnerStaffRoleOptions | null>(null);
  const [selected, setSelected] = useState<string[]>([]);
  const [reviewing, setReviewing] = useState(false);
  const [saving, setSaving] = useState(false);
  const [failure, setFailure] = useState<Failure | null>(null);

  useEffect(() => {
    heading.current?.focus();
    const controller = new AbortController();
    void loadNativeOwnerRoleAssignment(staff.userId, controller.signal).then(
      (data) => {
        if (!controller.signal.aborted) setOptions(data);
      },
      (error: unknown) => {
        if (controller.signal.aborted) return;
        const code = fromWire(
          error && typeof error === "object" && "code" in error ? error.code : undefined,
        );
        setFailure(code === "FORBIDDEN" ? "denied" : code === "AUTH_EXPIRED" ? "expired" : "unavailable");
      },
    );
    return () => controller.abort();
  }, [staff.userId, revision]);

  useEffect(() => {
    if (reviewing) deltaHeading.current?.focus();
  }, [reviewing]);

  const choices = options ? grantChoices(options) : [];
  const proposed = [...new Set(choices
    .filter(({ key }) => selected.includes(key))
    .flatMap(({ added }) => added.map(({ role }) => role)))];

  function reload() {
    setReviewing(false);
    setSelected([]);
    setOptions(null);
    setFailure(null);
    setRevision((current) => current + 1);
  }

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
        {t("ownerStaff.editRoles")} · <bdi>{staff.displayName}</bdi>
      </h3>
      {staff.userId !== staff.displayName && <bdi className="owner-staff-id">{staff.userId}</bdi>}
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
                  {choices.map(({ key, added }) => (
                    <label className="owner-staff-choice" key={key}>
                      <input
                        type="checkbox"
                        checked={selected.includes(key)}
                        onChange={(event) => {
                          const checked = event.currentTarget.checked;
                          setSelected((current) => checked
                            ? [...current, key]
                            : current.filter((item) => item !== key));
                        }}
                      />
                      <bdi>{added.map(({ label }) => label).join(", ")}</bdi>
                    </label>
                  ))}
                </div>
              </fieldset>
            </>
          )}
          {!failure && !choices.length && <p data-testid="owner-staff-role-empty">{t("ownerStaff.noRoleChoices")}</p>}
          {!failure && reviewing && (
            <section className="owner-staff-delta" aria-labelledby={`${id}-delta`} data-testid="owner-staff-role-delta">
              <h4 ref={deltaHeading} tabIndex={-1} id={`${id}-delta`}>{t("ownerStaff.proposedAdditions")}</h4>
              <MembershipList roles={proposed} />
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
          <Button onClick={reload} data-testid="owner-staff-role-reload">{t("ownerStaff.reloadRoles")}</Button>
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

function MembershipList({ roles }: { roles: string[] }) {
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
