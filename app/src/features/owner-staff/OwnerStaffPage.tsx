import { useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router-dom";
import { ROUTES } from "../../app/routes";
import { useSession } from "../../app/SessionProvider";
import { Badge, Button, Card, PageHeader } from "../../design/components";
import { fromWire } from "../../domain/errors";
import { STAFF_ACTIONS, type StaffAction, type StaffRoleMode } from "../../domain/session";
import { captureClinicRequestContext } from "../../transport/native/frappe";
import {
  activationOptions,
  canCloseUnusedOwnerReview,
  closeUnusedNativeOwnerRoleAssignment,
  listNativeOwnerStaff,
  loadNativeGenericRoleOptions,
  loadNativeOwnerRoleAssignment,
  OWNER_STAFF_PAGE_SIZE,
  type OwnerStaffPageData,
  type OwnerStaffRoleUpdate,
  type OwnerStaffRoleOptions,
  reconcileNativeOwnerRoleAssignment,
  type RoleAssignmentResult,
  updateNativeGenericRoles,
} from "../../transport/native/owner-staff";
import { StatePanel } from "../../ui/StatePanel";
import { canViewOwnerStaff, staffRoleModesFor } from "./access";
import { ActiveDoctorHours } from "./ActiveDoctorHours";
import { AddCashier } from "./AddCashier";
import { AddDoctor } from "./AddDoctor";
import { AddStaff } from "./AddStaffForm";
import { GenericStaffRoleEditor } from "./GenericStaffRoleEditor";
import {
  type StaffActivationEntry,
  activationReviewFailure,
  pendingStaffActivation,
  resumeStaffActivation,
  StaffActivation,
} from "./StaffActivation";
import { StaffRoleEditor, StaffRoleReceipt, type RoleOptionsFailure, type StaffIdentity } from "./StaffRoleEditor";
import "./owner-staff.css";

const reasonKeys: ReadonlyMap<string, string> = new Map([
  ["self", "ownerStaff.reason.self"],
  ["protected_identity", "ownerStaff.reason.protectedIdentity"],
  ["privileged_account", "ownerStaff.reason.privilegedAccount"],
  ["role_profile", "ownerStaff.reason.roleProfile"],
  ["user_type", "ownerStaff.reason.userType"],
  ["staff_controls_unavailable", "ownerStaff.readOnly"],
]);

type GenericOptions = Awaited<ReturnType<typeof loadNativeGenericRoleOptions>>;
type Editing = { staff: StaffIdentity; revision: number; failure: RoleOptionsFailure | null } & (
  | { mode: "generic"; options: GenericOptions | null }
  | { mode: "reviewed"; options: OwnerStaffRoleOptions | null }
);
const assignmentReviewKey = "clinic.ownerStaff.assignmentReview";

function readPendingReview(key: string): string | null {
  try {
    return sessionStorage.getItem(key);
  } catch {
    return null; // Confirmation independently requires a durable marker.
  }
}

function clearPendingReview(key: string, reviewId: string) {
  try {
    const stored = sessionStorage.getItem(key);
    if (stored === null) return true;
    if (stored !== reviewId) return false;
    sessionStorage.removeItem(key);
    return true;
  } catch {
    return false;
  }
}

function StaffDenied() {
  const { t } = useTranslation();
  return (
    <div data-testid="owner-staff-denied">
      <StatePanel
        kind="permission-denied"
        title={t("state.denied.title")}
        detail={t("ownerStaff.denied")}
      />
      <p>
        <Link className="pc-button pc-button--secondary" to={ROUTES.home}>
          {t("action.goMyHome")}
        </Link>
      </p>
    </div>
  );
}

function StaffWorkspace({ actions, roleModes, reviewKey, actorSession, activationScope }: {
  actions: readonly StaffAction[];
  roleModes: readonly StaffRoleMode[];
  reviewKey: string;
  actorSession: string;
  activationScope: string;
}) {
  const { t } = useTranslation();
  const { staffGenericWritePending: genericSaving, hasPendingStaffGenericWrite, beginStaffGenericWrite } = useSession();
  const mayList = actions.includes("list");
  const mayCreate = actions.includes("create");
  const mayGrant = roleModes.includes("reviewed");
  const mayEdit = roleModes.includes("generic");
  const mayDraft = actions.includes("practitioner");
  const maySchedule = actions.includes("schedule");
  const pageLabel = useRef<HTMLParagraphElement>(null);
  const searchInput = useRef<HTMLInputElement>(null);
  const searchId = useId();
  const editTrigger = useRef<HTMLButtonElement | null>(null);
  const activationRequest = useRef<AbortController | null>(null);
  const activationTrigger = useRef<HTMLButtonElement | null>(null);
  const [activation, setActivation] = useState<StaffActivationEntry | null>(null);
  const reconciliationHeading = useRef<HTMLHeadingElement>(null);
  const [editing, setEditing] = useState<Editing | null>(null);
  const [exactAccount, setExactAccount] = useState("");
  const [searchDraft, setSearchDraft] = useState("");
  const optionRequest = useRef<AbortController | null>(null);
  const optionRevision = useRef(0);
  const [pendingReview, setPendingReview] = useState(() => readPendingReview(reviewKey));
  const [reconciliation, setReconciliation] = useState<
    "checking" | "closing" | "unknown" | "close_unverified" | "applied" | "not_applied" | null
  >(null);
  const recovering = useRef(false);
  const ownsReview = useRef(false);
  const [receipt, setReceipt] = useState<{
    staff: StaffIdentity;
    update: OwnerStaffRoleUpdate;
  } | null>(null);
  const [request, setRequest] = useState({ start: 0, query: "" });
  const [result, setResult] = useState<
    | { kind: "loading" }
    | { kind: "ready"; page: OwnerStaffPageData }
    | { kind: "denied" | "expired" | "error" }
  >({ kind: "loading" });
  const { start, query } = request;

  useLayoutEffect(() => {
    ownsReview.current = true;
    const pending = resumeStaffActivation(actorSession, activationScope);
    if (mayList && pending && readPendingReview(reviewKey) === null) {
      const controller = new AbortController();
      const contextCurrent = captureClinicRequestContext();
      activationRequest.current = controller;
      setActivation({
        userId: pending.userId, desired: pending.desired, pending,
        isCurrent: () => !controller.signal.aborted && contextCurrent(),
      });
    }
    return () => {
      ownsReview.current = false;
      optionRequest.current?.abort();
      activationRequest.current?.abort();
    };
  }, [activationScope, actorSession, mayList, reviewKey]);

  useEffect(() => {
    if (mayGrant && pendingReview !== null && !editing) reconciliationHeading.current?.focus();
  }, [mayGrant, pendingReview, editing]);

  useEffect(() => {
    if (!mayList) return;
    const controller = new AbortController();
    const listing = request.query
      ? listNativeOwnerStaff(request.start, controller.signal, request.query)
      : listNativeOwnerStaff(request.start, controller.signal);
    void listing.then(
      (page) => {
        if (!controller.signal.aborted) setResult({ kind: "ready", page });
      },
      (error: unknown) => {
        if (controller.signal.aborted) return;
        const code = fromWire(
          error && typeof error === "object" && "code" in error
            ? error.code
            : undefined,
        );
        if (code === "FORBIDDEN") setResult({ kind: "denied" });
        else if (code === "AUTH_EXPIRED") setResult({ kind: "expired" });
        else setResult({ kind: "error" });
      },
    );
    return () => controller.abort();
  }, [mayList, request]);

  function loadAt(nextStart?: number, nextQuery?: string) {
    if (!mayList) return;
    setResult({ kind: "loading" });
    setRequest((current) => ({
      start: nextStart ?? current.start,
      query: nextQuery ?? current.query,
    }));
  }

  const page = result.kind === "ready" ? result.page : null;
  const showCloseUnused = pendingReview !== null && canCloseUnusedOwnerReview(pendingReview) &&
    (reconciliation === "unknown" || reconciliation === "closing");
  const size = page?.pageSize ?? OWNER_STAFF_PAGE_SIZE;
  const previous = !editing && !activation && start > 0 && result.kind !== "loading";
  const next = !editing && !activation && page?.hasMore === true;

  function openActivation(staff: OwnerStaffPageData["staff"][number], trigger: HTMLButtonElement) {
    if (!ownsReview.current || !mayList || editing || activationRequest.current ||
      pendingReview !== null || hasPendingStaffGenericWrite() || readPendingReview(reviewKey) !== null) return;
    const controller = new AbortController();
    const contextCurrent = captureClinicRequestContext();
    activationRequest.current = controller;
    activationTrigger.current = trigger;
    const { userId } = staff;
    const isCurrent = () => !controller.signal.aborted && contextCurrent();
    const pending = pendingStaffActivation(actorSession, userId);
    if (pending) {
      pending.resume = true;
      setActivation({ userId, desired: pending.desired, pending, isCurrent });
      return;
    }
    const desired = !staff.enabled;
    const review = activationOptions(userId, desired, controller.signal).then(
      (current) => ({ kind: "review" as const, current }),
      activationReviewFailure,
    );
    setActivation({ userId, desired, review, isCurrent });
  }

  function closeActivation(refresh: boolean) {
    activationRequest.current?.abort();
    activationRequest.current = null;
    setActivation(null);
    const trigger = activationTrigger.current;
    activationTrigger.current = null;
    if (refresh || !trigger?.isConnected) pageLabel.current?.focus();
    else trigger.focus();
    if (refresh) loadAt();
  }

  function openRoleOperation(mode: StaffRoleMode, staff: StaffIdentity, trigger?: HTMLButtonElement) {
    if (!ownsReview.current || activationRequest.current || !roleModes.includes(mode) ||
      pendingStaffActivation(actorSession, staff.userId) || hasPendingStaffGenericWrite() ||
      readPendingReview(reviewKey) !== null) return;
    if (trigger) editTrigger.current = trigger;
    optionRequest.current?.abort();
    const controller = new AbortController();
    optionRequest.current = controller;
    const revision = ++optionRevision.current;
    const initial = { staff, revision, options: null, failure: null };
    setEditing({ ...initial, mode });
    setReceipt(null);
    setReconciliation(null);
    const fail = (error: unknown) => {
      if (controller.signal.aborted) return;
      const code = fromWire(error && typeof error === "object" && "code" in error ? error.code : undefined);
      setEditing({
        ...initial, mode,
        failure: code === "FORBIDDEN" ? "denied" : code === "AUTH_EXPIRED" ? "expired" : "unavailable",
      });
    };
    // Dispatch from the explicit operation button, never from effects or selection.
    if (mode === "reviewed") {
      void loadNativeOwnerRoleAssignment(staff.userId, controller.signal).then((options) => {
        if (!controller.signal.aborted) setEditing({ ...initial, mode, options });
      }, fail);
    } else {
      void loadNativeGenericRoleOptions(staff.userId, controller.signal).then((options) => {
        if (!controller.signal.aborted) setEditing({ ...initial, mode, options });
      }, fail);
    }
  }

  function cancelRoleOperation() {
    optionRequest.current?.abort();
    setEditing(null);
    editTrigger.current?.focus();
  }

  function beginAssignment(reviewId: string) {
    if (!ownsReview.current || !mayGrant || hasPendingStaffGenericWrite() || pendingReview !== null) return false;
    try {
      // Keep only the actor-bound receipt, never target/version/roles or a
      // payload that could be replayed. Persist before sending the POST.
      if (sessionStorage.getItem(reviewKey) !== null) return false;
      sessionStorage.setItem(reviewKey, reviewId);
    } catch {
      return false;
    }
    setPendingReview(reviewId);
    return true;
  }

  function assignmentOutcome(reviewId: string, outcome: RoleAssignmentResult) {
    // A replacement workspace owns recovery now. Leave its exact marker intact.
    if (!ownsReview.current) return;
    if (outcome.kind === "uncertain" || !clearPendingReview(reviewKey, reviewId)) {
      setEditing(null);
      return;
    }
    setPendingReview(null);
    if (outcome.kind === "saved" && editing) {
      setReceipt({ staff: editing.staff, update: outcome.update });
      setEditing(null);
      loadAt();
    }
  }

  async function recoverAssignment(action: "check" | "close") {
    if (!mayGrant || !pendingReview || hasPendingStaffGenericWrite() || recovering.current || readPendingReview(reviewKey) !== pendingReview) return;
    if (action === "close" && reconciliation !== "unknown") return;
    recovering.current = true;
    setReconciliation(action === "close" ? "closing" : "checking");
    const status = await (action === "close"
      ? closeUnusedNativeOwnerRoleAssignment(pendingReview)
      : reconcileNativeOwnerRoleAssignment(pendingReview));
    if (!ownsReview.current) return;
    recovering.current = false;
    if (status === "unknown" || !clearPendingReview(reviewKey, pendingReview)) {
      setReconciliation(action === "close" ? "close_unverified" : "unknown");
      return;
    }
    setPendingReview(null);
    setReconciliation(status);
    loadAt();
  }

  const exactAccountId = useId();
  const validExactAccount = exactAccount.length > 0 && exactAccount.length <= 140 &&
    exactAccount === exactAccount.trim() && !/[\x00-\x1f\x7f]/.test(exactAccount);
  const roleActionsBlocked = pendingReview !== null || genericSaving || Boolean(activation);
  const exactButtonsBlocked = roleActionsBlocked || Boolean(editing) || !validExactAccount ||
    Boolean(pendingStaffActivation(actorSession, exactAccount));
  const accounts = (mayCreate || mayList || mayGrant || mayEdit) ? (
    <Card title={t(mayList ? "ownerStaff.directory" : "ownerStaff.accounts")} flush>
      {mayCreate && (
        <AddStaff
          onReload={mayList ? () => loadAt() : undefined}
          showUnavailable={!mayList}
          cashierFallback={<AddCashier onReload={mayList ? () => loadAt(0) : undefined} />}
        />
      )}
      {mayList && result.kind !== "denied" && result.kind !== "expired" && (
        <form
          className="owner-staff-search"
          role="search"
          aria-labelledby={`${searchId}-label`}
          onSubmit={(event) => {
            event.preventDefault();
            if (editing || activationRequest.current) return;
            const term = searchDraft.trim();
            setSearchDraft(term);
            if (term !== query) loadAt(0, term);
          }}
        >
          <label id={`${searchId}-label`} className="pc-field__label" htmlFor={searchId}>
            {t("ownerStaff.search.label")}
          </label>
          <div className="owner-staff-search-controls">
            <div className="pc-field">
              <input
                ref={searchInput}
                id={searchId}
                type="search"
                autoComplete="off"
                enterKeyHint="search"
                maxLength={140}
                value={searchDraft}
                disabled={Boolean(editing || activation)}
                aria-describedby={`${searchId}-hint`}
                onChange={(event) => setSearchDraft(event.target.value)}
                data-testid="owner-staff-search"
              />
            </div>
            <div className="owner-staff-search-actions">
              <Button type="submit" variant="primary" disabled={Boolean(editing || activation)} data-testid="owner-staff-search-submit">
                {t("action.search")}
              </Button>
              <Button
                type="button"
                disabled={Boolean(editing || activation) || (!searchDraft && !query)}
                data-testid="owner-staff-search-clear"
                onClick={() => {
                  setSearchDraft("");
                  if (query) loadAt(0, "");
                  searchInput.current?.focus();
                }}
              >
                {t("action.clear")}
              </Button>
            </div>
          </div>
          <p id={`${searchId}-hint`} className="pc-field__hint">{t("ownerStaff.search.hint")}</p>
        </form>
      )}
      {mayList && result.kind !== "denied" && result.kind !== "expired" && <nav
        className="owner-staff-pager"
        aria-label={t("ownerStaff.pagination")}
      >
        <p
          ref={pageLabel}
          tabIndex={-1}
          className="owner-staff-page-label"
          role="status"
          aria-atomic="true"
          data-testid="owner-staff-page-status"
        >
          <strong>{t("ownerStaff.page", { page: start / size + 1 })}</strong>
          {page && page.staff.length > 0 && (
            <span>
              {t("ownerStaff.range", {
                first: page.start + 1,
                last: page.start + page.staff.length,
              })}
            </span>
          )}
          {query && <span>{t("ownerStaff.search.applied", { query })}</span>}
        </p>
        <div className="owner-staff-page-buttons">
          <Button
            aria-disabled={!previous}
            onClick={() => {
              if (previous) loadAt(start - size);
            }}
            data-testid="owner-staff-previous"
          >
            {t("ownerStaff.previous")}
          </Button>
          <Button
            aria-disabled={!next}
            onClick={() => {
              if (next) loadAt(start + size);
            }}
            data-testid="owner-staff-next"
          >
            {t("ownerStaff.next")}
          </Button>
        </div>
      </nav>}

      {!mayList && (mayGrant || mayEdit) && (
        <section className="owner-staff-state owner-staff-assignment" aria-labelledby={`${exactAccountId}-heading`}>
          <h3 id={`${exactAccountId}-heading`} className="owner-staff-exact-title">{t("ownerStaff.exact.title")}</h3>
          <div className="pc-field">
            <label className="pc-field__label" htmlFor={exactAccountId}>{t("ownerStaff.exact.label")}</label>
            <input
              id={exactAccountId}
              value={exactAccount}
              disabled={roleActionsBlocked || Boolean(editing)}
              maxLength={140}
              autoComplete="off"
              autoCapitalize="none"
              spellCheck={false}
              aria-describedby={`${exactAccountId}-hint`}
              onChange={(event) => setExactAccount(event.currentTarget.value)}
              data-testid="owner-staff-exact-account"
            />
          </div>
          <p id={`${exactAccountId}-hint`} className="pc-field__hint">{t("ownerStaff.exact.hint")}</p>
          <div className="owner-staff-page-buttons">
            {roleModes.map((mode) => (
              <Button
                key={mode}
                aria-disabled={exactButtonsBlocked}
                data-testid={mode === "generic" ? "owner-staff-generic-roles" : "owner-staff-edit-roles"}
                onClick={(event) => {
                  if (exactButtonsBlocked) return;
                  openRoleOperation(mode, { userId: exactAccount, displayName: exactAccount }, event.currentTarget);
                  setExactAccount("");
                }}
              >
                {t(mode === "generic" ? "ownerStaff.generic.open" : "ownerStaff.editRoles")}
              </Button>
            ))}
          </div>
        </section>
      )}
      {mayEdit && !mayGrant && pendingReview !== null &&
        <p className="owner-staff-state" role="status">{t("ownerStaff.generic.pendingReviewed")}</p>}
      {editing?.mode === "reviewed" && (
        <StaffRoleEditor
          key={editing.revision}
          staff={editing.staff}
          options={editing.options}
          loadFailure={editing.failure}
          onReload={() => openRoleOperation("reviewed", editing.staff)}
          onCancel={cancelRoleOperation}
          onConfirm={beginAssignment}
          onOutcome={assignmentOutcome}
        />
      )}
      {editing?.mode === "generic" && (
        <GenericStaffRoleEditor
          key={editing.revision}
          staff={editing.staff}
          options={editing.options}
          loadFailure={editing.failure}
          onReload={() => openRoleOperation("generic", editing.staff)}
          onCancel={cancelRoleOperation}
          onSave={async (options, desired, desiredSystemManager, desiredClinicalMasterMaintainer, desiredAccountingSetup) => {
            if (!ownsReview.current || !mayEdit || readPendingReview(reviewKey) !== null) return "validation";
            const release = beginStaffGenericWrite();
            if (!release) return "validation";
            try {
              const status = await updateNativeGenericRoles(
                options, desired, desiredSystemManager, desiredClinicalMasterMaintainer, desiredAccountingSetup,
              );
              if (ownsReview.current && status === "saved") loadAt();
              return status;
            } finally {
              release();
            }
          }}
        />
      )}
      {activation && (
        <StaffActivation
          {...activation}
          actorSession={actorSession}
          scope={activationScope}
          mayConfirm={() => ownsReview.current && mayList && !editing && pendingReview === null && !hasPendingStaffGenericWrite() &&
            readPendingReview(reviewKey) === null}
          onClose={closeActivation}
        />
      )}
      {mayGrant && pendingReview !== null && !editing && (
        <section className="owner-staff-edit owner-staff-assignment" aria-labelledby="owner-staff-review-outcome">
          <h3 id="owner-staff-review-outcome" ref={reconciliationHeading} tabIndex={-1}>
            {t("ownerStaff.reconciliation.title")}
          </h3>
          <p role="status">{t("ownerStaff.roleFailure.uncertain")}</p>
          {reconciliation === "unknown" && (
            <p className="owner-staff-edit-alert" role="alert" data-testid="owner-staff-role-unknown">
              {t("ownerStaff.reconciliation.unknown")}
            </p>
          )}
          {reconciliation === "close_unverified" && (
            <p className="owner-staff-edit-alert" role="alert" data-testid="owner-staff-role-close-unverified">
              {t("ownerStaff.reconciliation.closeUnverified")}
            </p>
          )}
          {showCloseUnused && (
            <p id="owner-staff-close-unused-hint">{t("ownerStaff.reconciliation.closeHint")}</p>
          )}
          <div className="owner-staff-page-buttons">
            <Button
              variant="primary"
              disabled={genericSaving || reconciliation === "checking" || reconciliation === "closing"}
              onClick={() => void recoverAssignment("check")}
              data-testid="owner-staff-role-reconcile"
            >
              {t(reconciliation === "checking" ? "ownerStaff.reconciliation.checking" : "ownerStaff.reconcile")}
            </Button>
            {showCloseUnused && (
              <Button
                disabled={genericSaving || reconciliation === "closing"}
                onClick={() => void recoverAssignment("close")}
                aria-describedby="owner-staff-close-unused-hint"
                data-testid="owner-staff-role-close-unused"
              >
                {t(reconciliation === "closing" ? "ownerStaff.reconciliation.closing" : "ownerStaff.reconciliation.closeUnused")}
              </Button>
            )}
          </div>
        </section>
      )}
      {(reconciliation === "applied" || reconciliation === "not_applied") && (
        <p className="owner-staff-edit" role="status" data-testid={`owner-staff-role-${reconciliation}`}>
          {t(`ownerStaff.reconciliation.${reconciliation}`)}
        </p>
      )}
      {receipt && <StaffRoleReceipt staff={receipt.staff} update={receipt.update} />}

      {mayList && (result.kind === "denied" ? <StaffDenied /> : result.kind === "expired" ? (
        <div className="owner-staff-state" data-testid="owner-staff-expired">
          <StatePanel kind="error" title={t("errors.AUTH_EXPIRED")} />
          <Link className="pc-button pc-button--secondary" to={`${ROUTES.login}?reason=expired`}>
            {t("page.signin.title")}
          </Link>
        </div>
      ) : page && page.staff.length > 0 ? (
        <ul className="owner-staff-list" data-testid="owner-staff-list">
          {page.staff.map((staff) => {
            const accountStatus = staff.enabled
              ? "ownerStaff.enabled"
              : "ownerStaff.disabled";
            const pendingActivation = pendingStaffActivation(actorSession, staff.userId);
            const roles = staff.roles
              .map((role) => t(`role.${role.toLowerCase()}.short`))
              .join(", ");
            const editable = staff.editable && staff.protectedReason === null;
            // Neither legacy `editable` nor the directory response's legacy
            // capability proves that a reviewed grant is available. The
            // explicit target preview is the authority for this editor.
            const canCheckEligibility = !pendingActivation && mayGrant && staff.enabled &&
              staff.protectedReason !== "self" && staff.protectedReason !== "protected_identity";
            const canInspect = !pendingActivation && mayEdit && staff.enabled &&
              staff.protectedReason !== "self" && staff.protectedReason !== "protected_identity";
            const reasonKey = staff.protectedReason
              ? (reasonKeys.get(staff.protectedReason) ??
                "ownerStaff.restricted")
              : editable
                ? "ownerStaff.noRestrictionReported"
                : "ownerStaff.readOnly";
            return (
              <li
                key={staff.userId}
                className="owner-staff-row"
                data-testid="owner-staff-row"
              >
                <div className="owner-staff-identity">
                  <h3>
                    <bdi>{staff.displayName}</bdi>
                  </h3>
                  {staff.userId !== staff.displayName && (
                    <bdi className="owner-staff-id">{staff.userId}</bdi>
                  )}
                </div>
                <dl className="owner-staff-details">
                  <div>
                    <dt>{t("ownerStaff.accountStatus")}</dt>
                    <dd>
                      <Badge tone={staff.enabled ? "success" : "neutral"}>
                        {t(accountStatus)}
                      </Badge>
                      <div className="owner-staff-edit-trigger">
                        <Button
                          aria-label={t(pendingActivation ? "ownerStaff.activation.checkFor" : "ownerStaff.activation.reviewFor", { userId: staff.userId })}
                          aria-disabled={roleActionsBlocked || Boolean(editing)}
                          data-testid="owner-staff-activation-review"
                          onClick={(event) => openActivation(staff, event.currentTarget)}
                        >
                          {t(pendingActivation ? "ownerStaff.activation.check" : "ownerStaff.activation.review")}
                        </Button>
                      </div>
                    </dd>
                  </div>
                  <div>
                    <dt>{t("ownerStaff.clinicRoles")}</dt>
                    <dd>{roles || t("ownerStaff.noClinicRoles")}</dd>
                  </div>
                  <div className="owner-staff-restriction">
                    <dt>{t("ownerStaff.restrictions")}</dt>
                    <dd>
                      {t(canCheckEligibility || canInspect ? "ownerStaff.assignmentEligibility" : reasonKey)}
                      {(canInspect || canCheckEligibility) && pendingReview === null && (
                        <div className="owner-staff-edit-trigger owner-staff-page-buttons">
                          {canInspect && (
                            <Button
                              aria-label={t("ownerStaff.generic.openFor", { name: staff.displayName })}
                              aria-disabled={roleActionsBlocked || (editing?.mode === "generic" && editing.staff.userId === staff.userId)}
                              data-testid="owner-staff-generic-roles"
                              onClick={(event) => {
                                if (roleActionsBlocked || (editing?.mode === "generic" && editing.staff.userId === staff.userId)) return;
                                openRoleOperation("generic", staff, event.currentTarget);
                              }}
                            >
                              {t("ownerStaff.generic.open")}
                            </Button>
                          )}
                          {canCheckEligibility && (
                            <Button
                              aria-label={t("ownerStaff.editRolesFor", { name: staff.displayName })}
                              aria-disabled={roleActionsBlocked || (editing?.mode === "reviewed" && editing.staff.userId === staff.userId)}
                              data-testid="owner-staff-edit-roles"
                              onClick={(event) => {
                                if (roleActionsBlocked || (editing?.mode === "reviewed" && editing.staff.userId === staff.userId)) return;
                                openRoleOperation("reviewed", staff, event.currentTarget);
                              }}
                            >
                              {t("ownerStaff.editRoles")}
                            </Button>
                          )}
                        </div>
                      )}
                    </dd>
                  </div>
                </dl>
              </li>
            );
          })}
        </ul>
      ) : (
        <div
          className="owner-staff-state"
          data-testid={`owner-staff-${result.kind === "ready" ? "empty" : result.kind}`}
        >
          {result.kind === "loading" && (
            <StatePanel kind="loading" title={t("ownerStaff.loading")} />
          )}
          {result.kind === "ready" && (
            <div role="status">
              <StatePanel
                kind="empty"
                title={t(start ? "ownerStaff.emptyPage" : query ? "ownerStaff.search.empty" : "ownerStaff.empty")}
              />
            </div>
          )}
          {result.kind === "error" && (
            <StatePanel
              kind="error"
              title={t("ownerStaff.error")}
              retryLabel={t("action.retry")}
              onRetry={() => {
                pageLabel.current?.focus();
                loadAt();
              }}
            />
          )}
        </div>
      ))}
    </Card>
  ) : null;

  return (
    <>
      {actions.includes("activeSchedule") && <ActiveDoctorHours />}
      {(mayDraft || maySchedule) && (
        <AddDoctor mayDraft={mayDraft} maySchedule={maySchedule} onFinished={() => loadAt(0)} />
      )}
      {accounts}
    </>
  );
}

export function OwnerStaffRoute() {
  const { t } = useTranslation();
  const { session } = useSession();
  const allowed = session && canViewOwnerStaff(session);
  const actions = STAFF_ACTIONS.filter((action) => session?.staffActions?.includes(action));
  const roleModes = allowed ? staffRoleModesFor(session) : [];
  const actorSession = JSON.stringify([session?.sessionEpoch, session?.user.id]);
  const activationScope = JSON.stringify([actorSession, session?.user.roles[0], session?.defaultCompany]);

  return (
    <div data-testid="owner-staff">
      <PageHeader
        title={t("nav.staff")}
        subtitle={allowed ? t("ownerStaff.description") : undefined}
      />
      <div className="pc-page__body">
        {allowed ? <StaffWorkspace
          key={JSON.stringify([activationScope, actions, roleModes])}
          actions={actions}
          roleModes={roleModes}
          reviewKey={`${assignmentReviewKey}:${actorSession}`}
          actorSession={actorSession}
          activationScope={activationScope}
        /> : <StaffDenied />}
      </div>
    </div>
  );
}
