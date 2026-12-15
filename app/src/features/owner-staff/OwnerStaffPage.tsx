import { useEffect, useId, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router-dom";
import { ROUTES } from "../../app/routes";
import { useSession } from "../../app/SessionProvider";
import { Badge, Button, Card, PageHeader } from "../../design/components";
import { fromWire } from "../../domain/errors";
import { STAFF_ACTIONS, type StaffAction } from "../../domain/session";
import {
  canCloseUnusedOwnerReview,
  closeUnusedNativeOwnerRoleAssignment,
  listNativeOwnerStaff,
  OWNER_STAFF_PAGE_SIZE,
  type OwnerStaffPageData,
  type OwnerStaffRoleUpdate,
  reconcileNativeOwnerRoleAssignment,
  type RoleAssignmentResult,
} from "../../transport/native/owner-staff";
import { StatePanel } from "../../ui/StatePanel";
import { canViewOwnerStaff } from "./access";
import { AddCashier } from "./AddCashier";
import { AddDoctor } from "./AddDoctor";
import { AddStaff } from "./AddStaffForm";
import { DoctorInvitation } from "./DoctorInvitation";
import { StaffRoleEditor, StaffRoleReceipt } from "./StaffRoleEditor";
import "./owner-staff.css";

const reasonKeys: ReadonlyMap<string, string> = new Map([
  ["self", "ownerStaff.reason.self"],
  ["protected_identity", "ownerStaff.reason.protectedIdentity"],
  ["privileged_account", "ownerStaff.reason.privilegedAccount"],
  ["role_profile", "ownerStaff.reason.roleProfile"],
  ["user_type", "ownerStaff.reason.userType"],
  ["staff_controls_unavailable", "ownerStaff.readOnly"],
]);

type StaffIdentity = { userId: string; displayName: string };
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

function StaffWorkspace({ actions, reviewKey }: { actions: readonly StaffAction[]; reviewKey: string }) {
  const { t } = useTranslation();
  const mayList = actions.includes("list");
  const mayCreate = actions.includes("create");
  const mayGrant = actions.includes("roles");
  const mayDraft = actions.includes("practitioner");
  const maySchedule = actions.includes("schedule");
  const pageLabel = useRef<HTMLParagraphElement>(null);
  const editTrigger = useRef<HTMLButtonElement | null>(null);
  const reconciliationHeading = useRef<HTMLHeadingElement>(null);
  const invitePanelId = useId();
  const [invitationUser, setInvitationUser] = useState<string | null>(null);
  const [sendingInvitation, setSendingInvitation] = useState(false);
  const [editing, setEditing] = useState<StaffIdentity | null>(null);
  const [pendingReview, setPendingReview] = useState(() => mayGrant ? readPendingReview(reviewKey) : null);
  const [reconciliation, setReconciliation] = useState<
    "checking" | "closing" | "unknown" | "close_unverified" | "applied" | "not_applied" | null
  >(null);
  const recovering = useRef(false);
  const [receipt, setReceipt] = useState<{
    staff: StaffIdentity;
    update: OwnerStaffRoleUpdate;
  } | null>(null);
  const [request, setRequest] = useState({ start: 0 });
  const [result, setResult] = useState<
    | { kind: "loading" }
    | { kind: "ready"; page: OwnerStaffPageData }
    | { kind: "denied" | "expired" | "error" }
  >({ kind: "loading" });
  const { start } = request;

  useEffect(() => {
    if (mayGrant && pendingReview !== null && !editing) reconciliationHeading.current?.focus();
  }, [mayGrant, pendingReview, editing]);

  useEffect(() => {
    if (!mayList) return;
    const controller = new AbortController();
    void listNativeOwnerStaff(request.start, controller.signal).then(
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

  function loadAt(nextStart: number) {
    if (!mayList) return;
    setInvitationUser(null);
    setSendingInvitation(false);
    setResult({ kind: "loading" });
    setRequest({ start: nextStart });
  }

  const page = result.kind === "ready" ? result.page : null;
  const showCloseUnused = pendingReview !== null && canCloseUnusedOwnerReview(pendingReview) &&
    (reconciliation === "unknown" || reconciliation === "closing");
  const size = page?.pageSize ?? OWNER_STAFF_PAGE_SIZE;
  const previous = !editing && !sendingInvitation && start > 0 && result.kind !== "loading";
  const next = !editing && !sendingInvitation && page?.hasMore === true;

  function beginAssignment(reviewId: string) {
    if (!mayGrant || pendingReview !== null) return false;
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
    if (outcome.kind === "uncertain" || !clearPendingReview(reviewKey, reviewId)) {
      setEditing(null);
      return;
    }
    setPendingReview(null);
    if (outcome.kind === "saved" && editing) {
      setReceipt({ staff: editing, update: outcome.update });
      setEditing(null);
      loadAt(start);
    }
  }

  async function recoverAssignment(action: "check" | "close") {
    if (!mayGrant || !pendingReview || recovering.current || readPendingReview(reviewKey) !== pendingReview) return;
    if (action === "close" && reconciliation !== "unknown") return;
    recovering.current = true;
    setReconciliation(action === "close" ? "closing" : "checking");
    const status = await (action === "close"
      ? closeUnusedNativeOwnerRoleAssignment(pendingReview)
      : reconcileNativeOwnerRoleAssignment(pendingReview));
    recovering.current = false;
    if (status === "unknown" || !clearPendingReview(reviewKey, pendingReview)) {
      setReconciliation(action === "close" ? "close_unverified" : "unknown");
      return;
    }
    setPendingReview(null);
    setReconciliation(status);
    loadAt(start);
  }

  const accounts = (mayCreate || mayList || mayGrant) ? (
    <Card title={t(mayList ? "ownerStaff.directory" : "ownerStaff.accounts")} flush>
      {mayCreate && (
        <>
          <AddStaff onReload={mayList ? () => loadAt(start) : undefined} showUnavailable={!mayList} />
          <AddCashier onReload={mayList ? () => loadAt(0) : undefined} />
        </>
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

      {editing && mayGrant && (
        <StaffRoleEditor
          staff={editing}
          onCancel={() => {
            setEditing(null);
            editTrigger.current?.focus();
          }}
          onConfirm={beginAssignment}
          onOutcome={assignmentOutcome}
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
              disabled={reconciliation === "checking" || reconciliation === "closing"}
              onClick={() => void recoverAssignment("check")}
              data-testid="owner-staff-role-reconcile"
            >
              {t(reconciliation === "checking" ? "ownerStaff.reconciliation.checking" : "ownerStaff.reconcile")}
            </Button>
            {showCloseUnused && (
              <Button
                disabled={reconciliation === "closing"}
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

      {!mayList && mayGrant && pendingReview === null && (
        <p className="owner-staff-state pc-note">{t("ownerStaff.targetUnavailable")}</p>
      )}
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
            const roles = staff.roles
              .map((role) => t(`role.${role.toLowerCase()}.short`))
              .join(", ");
            const editable = staff.editable && staff.protectedReason === null;
            // Neither legacy `editable` nor the directory response's legacy
            // capability proves that a reviewed grant is available. The
            // explicit target preview is the authority for this editor.
            const canCheckEligibility = mayGrant && staff.enabled &&
              staff.protectedReason !== "self" && staff.protectedReason !== "protected_identity";
            const canReview = canCheckEligibility && pendingReview === null;
            // Directory roles are mapped codes, not proof of a linked practitioner.
            const invitationCandidate = staff.enabled && staff.roles.length === 1 && staff.roles[0] === "DOC";
            const invitationOpen = invitationUser === staff.userId;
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
                    </dd>
                  </div>
                  <div>
                    <dt>{t("ownerStaff.clinicRoles")}</dt>
                    <dd>{roles || t("ownerStaff.noClinicRoles")}</dd>
                  </div>
                  <div className="owner-staff-restriction">
                    <dt>{t("ownerStaff.restrictions")}</dt>
                    <dd>
                      {t(canCheckEligibility ? "ownerStaff.assignmentEligibility" : reasonKey)}
                      {canReview && (
                        <div className="owner-staff-edit-trigger">
                          <Button
                            aria-label={t("ownerStaff.editRolesFor", { name: staff.displayName })}
                            aria-disabled={editing?.userId === staff.userId}
                            data-testid="owner-staff-edit-roles"
                            onClick={(event) => {
                              if (editing?.userId === staff.userId) return;
                              editTrigger.current = event.currentTarget;
                              setReceipt(null);
                              setReconciliation(null);
                              setEditing(staff);
                            }}
                          >
                            {t("ownerStaff.editRoles")}
                          </Button>
                        </div>
                      )}
                    </dd>
                  </div>
                </dl>
                {invitationCandidate && (
                  <div className="owner-staff-invitation">
                    <Button
                      aria-expanded={invitationOpen}
                      aria-controls={invitationOpen ? invitePanelId : undefined}
                      aria-disabled={sendingInvitation}
                      aria-label={t(invitationOpen ? "ownerDoctor.invitation.closeFor" : "ownerDoctor.invitation.openFor", { name: staff.displayName })}
                      data-testid="owner-staff-open-doctor-invitation"
                      onClick={() => {
                        if (!sendingInvitation) setInvitationUser(invitationOpen ? null : staff.userId);
                      }}
                    >
                      {t(invitationOpen ? "ownerDoctor.invitation.close" : "ownerDoctor.invitation.open")}
                    </Button>
                    {invitationOpen && (
                      <div id={invitePanelId} data-testid="owner-staff-doctor-invitation-panel">
                        <DoctorInvitation userId={staff.userId} onPendingChange={setSendingInvitation} />
                      </div>
                    )}
                  </div>
                )}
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
                title={t(start ? "ownerStaff.emptyPage" : "ownerStaff.empty")}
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
                loadAt(start);
              }}
            />
          )}
        </div>
      ))}
    </Card>
  ) : null;

  return (
    <>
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
  const actorSession = JSON.stringify([session?.sessionEpoch, session?.user.id]);

  return (
    <div data-testid="owner-staff">
      <PageHeader
        title={t("nav.staff")}
        subtitle={allowed ? t("ownerStaff.description") : undefined}
      />
      <div className="pc-page__body">
        {allowed ? <StaffWorkspace
          key={JSON.stringify([actorSession, session.user.roles[0], actions])}
          actions={actions}
          reviewKey={`${assignmentReviewKey}:${actorSession}`}
        /> : <StaffDenied />}
      </div>
    </div>
  );
}
