import { useEffect, useId, useRef, useState, type FormEvent, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { Badge, Button } from "../../design/components";
import { captureClinicRequestContext } from "../../transport/native/frappe";
import { SYSTEM_MANAGER_ROLE } from "../../transport/native/owner-staff";
import {
  createNativeOwnerStaff,
  loadNativeOwnerStaffCreateOptions,
  type OwnerStaffCreateOptions,
  type OwnerStaffCreateInput,
  type OwnerStaffCreateResult,
} from "../../transport/native/owner-staff-create";
import { ClinicRoleChoices, RoleGrantPreview, SystemManagerChoice, SystemManagerReview } from "./ClinicRoleChoices";
import "./owner-staff.css";

type AddStaffState = OwnerStaffCreateResult | { kind: "idle" | "pending" | "stale" };

type AddStaffFormProps = OwnerStaffCreateOptions & {
  state: AddStaffState;
  onReviewAccepted: () => void;
  onSubmit: (input: OwnerStaffCreateInput) => void;
  onReload?: () => void;
};

const identityFields = [
  { name: "firstName", autoComplete: "given-name", type: "text" },
  { name: "lastName", autoComplete: "family-name", type: "text" },
  { name: "email", autoComplete: "email", type: "email" },
] as const;
type IdentityField = (typeof identityFields)[number]["name"];
type FieldName = IdentityField | "roles";
type FieldErrors = Partial<Record<FieldName, string>>;
const fieldOrder: FieldName[] = [...identityFields.map(({ name }) => name), "roles"];

export function AddStaff({ onReload, showUnavailable, cashierFallback }: {
  onReload?: () => void;
  showUnavailable: boolean;
  cashierFallback: ReactNode;
}) {
  const { t } = useTranslation();
  const [options, setOptions] = useState<(OwnerStaffCreateOptions & {
    scope: AbortSignal;
    isCurrent: () => boolean;
  }) | null>(null);
  const [loading, setLoading] = useState(true);
  const [state, setState] = useState<AddStaffState>({ kind: "idle" });
  const writing = useRef(false);

  useEffect(() => {
    const controller = new AbortController();
    const scope = controller.signal;
    const isCurrent = captureClinicRequestContext();
    void loadNativeOwnerStaffCreateOptions(scope).then(
      (data) => {
        if (!scope.aborted && isCurrent() && data?.choices.length) {
          setOptions({ ...data, scope, isCurrent });
        }
      },
      () => {
        // Without server-approved choices there is no creation form.
      },
    ).finally(() => {
      if (!scope.aborted && isCurrent()) setLoading(false);
    });
    return () => controller.abort();
  }, []);

  if (!options) return (
    <>
      {showUnavailable && (
        <p role="status" className="owner-staff-state pc-note">
          {t(loading ? "common.loading" : "ownerStaff.add.optionsUnavailable")}
        </p>
      )}
      {!loading && cashierFallback}
    </>
  );
  const { choices, systemManager, scope, isCurrent } = options;
  const offersCashier = choices.some(({ role }) => role === "Clinic Cashier");
  return (
    <>
      <AddStaffForm
        choices={choices}
        systemManager={systemManager}
        state={state}
        onReload={onReload}
        onReviewAccepted={() => {
          setState((current) => current.kind === "validation" ? { kind: "idle" } : current);
        }}
        onSubmit={async (input) => {
          if (writing.current || scope.aborted) return;
          if (!isCurrent()) {
            setState({ kind: "stale" });
            return;
          }
          writing.current = true;
          setState({ kind: "pending" });
          const result = await createNativeOwnerStaff(input);
          writing.current = false;
          if (scope.aborted) return;
          if (!isCurrent()) {
            setState({ kind: "uncertain" });
            return;
          }
          setState(result);
          if (result.kind === "created") onReload?.();
        }}
      />
      {!offersCashier && cashierFallback}
    </>
  );
}

function AddStaffForm({ choices, systemManager, state, onReviewAccepted, onSubmit, onReload }: AddStaffFormProps) {
  const { t } = useTranslation();
  const id = useId();
  const form = useRef<HTMLFormElement>(null);
  const reviewHeading = useRef<HTMLHeadingElement>(null);
  const restoreChoices = useRef(false);
  const [proposal, setProposal] = useState<OwnerStaffCreateInput | null>(null);
  const focusNext = useRef<FieldName | undefined>(undefined);
  const [identity, setIdentity] = useState({ firstName: "", lastName: "", email: "" });
  const [selectedRoles, setSelectedRoles] = useState<string[]>([]);
  const [assignSystemManager, setAssignSystemManager] = useState(false);
  const [errors, setErrors] = useState<FieldErrors>({});
  const [submittedEmail, setSubmittedEmail] = useState("");
  const pending = state.kind === "pending";
  const failure = state.kind === "denied" || state.kind === "validation" ||
    state.kind === "uncertain" || state.kind === "expired" || state.kind === "stale"
    ? state.kind
    : undefined;
  const locked = pending || state.kind === "created" || Boolean(failure && failure !== "validation");
  const duplicate = state.kind === "duplicate" &&
    identity.email.trim().toLowerCase() === submittedEmail.toLowerCase();
  const receipt = state.kind === "created" ? state.account : null;
  const reviewing = proposal !== null && !locked && !duplicate;
  const showReview = proposal !== null && (reviewing || pending);
  const fieldsDisabled = locked || showReview;
  const selectedChoices = choices.filter(({ role }) => selectedRoles.includes(role));
  const hasExclusiveChoice = choices.some(({ exclusive }) => exclusive);
  const exclusiveSelected = selectedChoices.some(({ exclusive }) => exclusive);
  const regularSelected = selectedChoices.some(({ exclusive }) => !exclusive);
  const rolesInvalid = Boolean(errors.roles);
  const rolesHelp = errors.roles ?? (
    !hasExclusiveChoice ? "rolesHint" :
      exclusiveSelected && choices.length > 1 ? "rolesExclusiveSelected" :
        regularSelected ? "rolesRegularSelected" : "rolesExclusiveHint"
  );

  useEffect(() => {
    if (!focusNext.current) return;
    form.current?.querySelector<HTMLInputElement>(`input[name="${focusNext.current}"]`)?.focus();
    focusNext.current = undefined;
  }, [errors]);

  useEffect(() => {
    if (showReview) reviewHeading.current?.focus();
    else if (restoreChoices.current) {
      restoreChoices.current = false;
      form.current?.querySelector<HTMLInputElement>('input[name="roles"]:checked')?.focus();
    }
  }, [showReview]);

  useEffect(() => {
    if (state.kind !== "idle" && state.kind !== "pending") setProposal(null);
  }, [state]);

  function clearError(name: FieldName) {
    setErrors((current) => current[name] ? { ...current, [name]: undefined } : current);
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (locked || duplicate || reviewing) return;

    const firstName = identity.firstName.trim();
    const lastName = identity.lastName.trim();
    const email = identity.email.trim();
    const emailInput = event.currentTarget.elements.namedItem("email") as HTMLInputElement;
    const roles = selectedChoices.map(({ role }) => role);
    const next: FieldErrors = {};
    if (!firstName) next.firstName = "firstNameRequired";
    if (!lastName) next.lastName = "lastNameRequired";
    if (!email) next.email = "emailRequired";
    else if (emailInput.validity.typeMismatch) next.email = "emailInvalid";
    if (!roles.length) next.roles = "rolesRequired";
    else if (exclusiveSelected && roles.length > 1) next.roles = "rolesExclusiveRequired";
    const firstInvalid = fieldOrder.find((name) => next[name]);
    if (firstInvalid) {
      focusNext.current = firstInvalid;
      setErrors(next);
      return;
    }

    onReviewAccepted();
    setProposal({
      email, firstName, lastName, roles,
      ...(systemManager && assignSystemManager && { systemManager: { expected: false, desired: true } }),
    });
  }

  return (
    <section className="owner-staff-edit owner-staff-add" aria-labelledby={`${id}-title`}>
      <h3 id={`${id}-title`}>{t("ownerStaff.add.title")}</h3>
      {state.kind !== "created" && (
        <form ref={form} noValidate onSubmit={submit} data-testid="owner-staff-add-form">
          {showReview && (
            <section className="owner-staff-delta" aria-labelledby={`${id}-review`} data-testid="owner-staff-add-review">
              <h4 ref={reviewHeading} tabIndex={-1} id={`${id}-review`}>{t("ownerStaff.add.review")}</h4>
              <p><bdi>{proposal.firstName} {proposal.lastName}</bdi> · <bdi>{proposal.email}</bdi></p>
              <p className="pc-field__hint">{t("ownerStaff.rolePreview.explanation")}</p>
               <RoleGrantPreview choices={choices.filter(({ role }) => proposal.roles.includes(role))} />
              {proposal.systemManager && <SystemManagerReview assigned={proposal.systemManager.desired} />}
            </section>
          )}
          {!showReview && <p id={`${id}-hint`}>{t("ownerStaff.add.hint")}</p>}
          <fieldset hidden={showReview} className="owner-staff-add-fields" disabled={fieldsDisabled} aria-describedby={`${id}-hint`}>
            <div className="owner-staff-add-identity">
              {identityFields.map(({ name, type, autoComplete }) => {
                const inputId = `${id}-${name}`;
                const isDuplicate = name === "email" && duplicate;
                const message = isDuplicate
                  ? t("ownerStaff.add.duplicate")
                  : errors[name] && t(`ownerStaff.add.${errors[name]}`);
                return (
                  <div className="pc-field" key={name}>
                    <label className="pc-field__label" htmlFor={inputId}>
                      {t(`ownerStaff.add.${name}`)}
                    </label>
                    <input
                      id={inputId}
                      name={name}
                      type={type}
                      autoComplete={autoComplete}
                      required
                      value={identity[name]}
                      aria-invalid={message ? true : undefined}
                      aria-describedby={message ? `${inputId}-error` : undefined}
                      onChange={(event) => {
                        if (fieldsDisabled) return;
                        const value = event.currentTarget.value;
                        setIdentity((current) => ({ ...current, [name]: value }));
                        clearError(name);
                      }}
                    />
                    {message && (
                      <p
                        id={`${inputId}-error`}
                        className="pc-error"
                        role="alert"
                        data-testid={isDuplicate ? "owner-staff-add-duplicate" : `owner-staff-add-error-${name}`}
                      >
                        {message}
                      </p>
                    )}
                  </div>
                );
              })}
            </div>
            <fieldset
              className="owner-staff-choices"
              aria-invalid={rolesInvalid || undefined}
              aria-describedby={`${id}-roles-help`}
            >
              <legend>{t("ownerStaff.roleChoices")}</legend>
              <p
                id={`${id}-roles-help`}
                className={rolesInvalid ? "pc-error" : "pc-field__hint"}
                role={rolesInvalid ? "alert" : hasExclusiveChoice ? "status" : undefined}
                data-testid="owner-staff-add-roles-help"
              >
                {t(`ownerStaff.add.${rolesHelp}`)}
              </p>
              <ClinicRoleChoices choices={choices} selected={selectedRoles} create
                errorId={rolesInvalid ? `${id}-roles-help` : undefined}
                onSelection={(role, checked) => {
                  if (fieldsDisabled) return;
                  setSelectedRoles((current) => checked
                    ? [...current, role]
                    : current.filter((selected) => selected !== role));
                  clearError("roles");
                }}
              />
            </fieldset>
            {systemManager && <SystemManagerChoice checked={assignSystemManager} onChange={setAssignSystemManager} />}
          </fieldset>
          {failure && !(failure === "validation" && showReview) && (
            <p className="owner-staff-edit-alert" role="alert" data-testid={`owner-staff-add-${failure}`}>
              {t(`ownerStaff.add.${failure === "uncertain" && !onReload ? "uncertainNoDirectory" : failure}`)}
            </p>
          )}
          <div className="owner-staff-page-buttons">
            {showReview ? <>
              <Button variant="primary" type="button" disabled={locked}
                data-testid="owner-staff-add-confirm"
                onClick={() => {
                  if (locked) return;
                  setSubmittedEmail(proposal.email);
                  onSubmit(proposal);
                }}
              >
                {t("ownerStaff.add.submit")}
              </Button>
              <Button type="button" disabled={locked} onClick={() => {
                restoreChoices.current = true;
                setProposal(null);
              }}>{t("ownerStaff.changeSelection")}</Button>
            </> : <Button
              variant="primary"
              type="submit"
              disabled={locked || duplicate}
              data-testid="owner-staff-add-submit"
            >
              {t("ownerStaff.add.review")}
            </Button>}
            {failure === "uncertain" && onReload && (
              <Button onClick={onReload} type="button" data-testid="owner-staff-add-reload">
                {t("ownerStaff.reloadDirectory")}
              </Button>
            )}
          </div>
        </form>
      )}
      <div role="status" aria-atomic="true" className="owner-staff-add-status">
        {pending && <p data-testid="owner-staff-add-pending">{t("ownerStaff.add.pending")}</p>}
        {receipt && (
          <div className="owner-staff-add-confirmation" data-testid="owner-staff-add-created">
            <p>
              <strong>{t("ownerStaff.add.created")}</strong>{" "}
              <Badge tone="success">{t("ownerStaff.enabled")}</Badge>
            </p>
            <p><bdi>{receipt.email}</bdi></p>
            <p data-testid="owner-staff-add-created-roles">
              <strong>{t("ownerStaff.add.assignedRoles")}</strong>{" "}
              <bdi>{[...receipt.roles, ...(receipt.systemManager?.assigned ? [SYSTEM_MANAGER_ROLE] : [])].join(", ")}</bdi>
            </p>
            <p>{t("ownerStaff.add.passwordSetup")}</p>
          </div>
        )}
      </div>
    </section>
  );
}
