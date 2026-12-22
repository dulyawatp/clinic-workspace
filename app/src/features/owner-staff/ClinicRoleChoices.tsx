import { useId } from "react";
import { useTranslation } from "react-i18next";
import { SYSTEM_MANAGER_ROLE, type StaffRoleAnnotations } from "../../transport/native/owner-staff";

type Choice = StaffRoleAnnotations & { role: string; label: string; exclusive?: boolean };
type Props = {
  choices: Choice[];
  selected: string[];
  onSelection: (role: string, checked: boolean) => void;
  create?: boolean;
  errorId?: string;
};

export function SystemManagerChoice({ checked, onChange }: {
  checked: boolean;
  onChange: (checked: boolean) => void;
}) {
  const { t } = useTranslation();
  const id = useId();
  return (
    <fieldset className="owner-staff-choices">
      <legend>{t("ownerStaff.systemManager.section")}</legend>
      <label className="owner-staff-choice">
        <input type="checkbox" name="systemManager" checked={checked} aria-describedby={id}
          onChange={(event) => onChange(event.currentTarget.checked)} />
        <strong>{SYSTEM_MANAGER_ROLE}</strong>
      </label>
      <p id={id} className="owner-staff-choice-scope">{t("ownerStaff.systemManager.effect")}</p>
    </fieldset>
  );
}

export function SystemManagerReview({ assigned }: { assigned: boolean }) {
  const { t } = useTranslation();
  return (
    <div className="owner-staff-role-group owner-staff-system-manager-review">
      <h4>{t(assigned ? "ownerStaff.systemManager.grant" : "ownerStaff.systemManager.remove")}</h4>
      <p>{t(assigned ? "ownerStaff.systemManager.effect" : "ownerStaff.systemManager.removal")}</p>
    </div>
  );
}

function clinicRoleKey(code: Choice["clinicRole"]) {
  return code ? `role.${code.toLowerCase()}.short` : "ownerStaff.rolePreview.unmapped";
}

export function ClinicRoleChoices({ choices, selected, onSelection, create, errorId }: Props) {
  const { t } = useTranslation();
  const id = useId();
  const groups = new Map<Choice["clinicRole"], Choice[]>();
  for (const choice of choices) {
    const code = choice.clinicRole ?? null;
    const group = groups.get(code) ?? [];
    group.push(choice);
    groups.set(code, group);
  }
  const picked = create ? choices.filter(({ role }) => selected.includes(role)) : [];
  const alone = picked.some(({ exclusive }) => exclusive);
  return (
    <div className="owner-staff-role-groups">
      {Array.from(groups, ([code, group]) => {
        const heading = `${id}-${code ?? "unmapped"}`;
        return (
          <div className="owner-staff-role-group" key={heading} role="group" aria-labelledby={heading}>
            <h4 id={heading}>{t(clinicRoleKey(code))}</h4>
            <div className="owner-staff-choice-grid">
              {group.map(({ role, label, exclusive }, index) => {
                const checked = selected.includes(role);
                const disabled = Boolean(create && !checked && (alone || (exclusive && picked.length)));
                const labelId = `${heading}-${index}`;
                return (
                  <label className="owner-staff-choice" key={role}>
                    <input
                      type="checkbox"
                      name="roles"
                      value={role}
                      checked={checked}
                      disabled={disabled}
                      aria-labelledby={labelId}
                      aria-describedby={[errorId, label !== role && `${labelId}-native`].filter(Boolean).join(" ") || undefined}
                      onChange={(event) => {
                        if (!disabled) onSelection(role, event.currentTarget.checked);
                      }}
                    />
                    <span className="owner-staff-add-choice-label">
                      <span id={labelId}>
                        <bdi>{label}</bdi>
                        {create && exclusive && (
                          <span className="owner-staff-add-choice-note">{t("ownerStaff.add.roleChooseAlone")}</span>
                        )}
                      </span>
                      {label !== role && <bdi id={`${labelId}-native`} className="owner-staff-add-choice-note">{role}</bdi>}
                    </span>
                  </label>
                );
              })}
            </div>
          </div>
        );
      })}
    </div>
  );
}

export function RoleGrantPreview({ choices }: { choices: Choice[] }) {
  const { t } = useTranslation();
  if (!choices.length) return <p>{t("ownerStaff.none")}</p>;
  return (
    <ul className="owner-staff-grant-list">
      {choices.map(({ role, clinicRole, permissionSummary }) => (
        <li key={role}>
          <p>{t(clinicRoleKey(clinicRole))} · <strong><bdi>{role}</bdi></strong></p>
          {!permissionSummary ? (
            <p className="pc-field__hint">{t("ownerStaff.rolePreview.unavailable")}</p>
          ) : !permissionSummary.length ? (
            <p className="pc-field__hint">{t("ownerStaff.rolePreview.empty")}</p>
          ) : (
            <ul className="owner-staff-grant-rows">
              {permissionSummary.map(({ doctype, level, ifOwner, actions }, index) => (
                <li key={index}>
                  <bdi>{doctype}</bdi>
                  <span>
                    {actions.length
                      ? actions.map((action) => t(`ownerStaff.rolePreview.${action}`)).join(" · ")
                      : t("ownerStaff.rolePreview.empty")}
                  </span>
                  <span>
                    {t("ownerStaff.rolePreview.level", { level })}
                    {ifOwner && <> · {t("ownerStaff.rolePreview.ownerOnly")}</>}
                  </span>
                </li>
              ))}
            </ul>
          )}
        </li>
      ))}
    </ul>
  );
}
