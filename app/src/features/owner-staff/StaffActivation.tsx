import { useCallback, useId, useLayoutEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Badge, Button } from "../../design/components";
import { fromWire } from "../../domain/errors";
import { captureClinicRequestContext } from "../../transport/native/frappe";
import {
  activationStatus,
  type StaffActivationResult,
  type StaffActivationSnapshot,
  updateActivation,
} from "../../transport/native/owner-staff";

type Failure = "denied" | "expired" | "validation" | "stale" | "unavailable";
type Review = { kind: "review"; current: StaffActivationSnapshot } | { kind: "failure"; reason: Failure };
type Flow = Review | { kind: "loading" } | { kind: "saving" } | {
  kind: "outcome";
  result: "saved" | "uncertain";
  checking: boolean;
  observed: StaffActivationSnapshot | null;
};

type PendingActivation = {
  userId: string;
  desired: boolean;
  originScope: string;
  originIsCurrent: () => boolean;
  result: Promise<StaffActivationResult>;
  resume: boolean;
};

// Tab memory only. Workspace changes replace request context, not the actor's pending writes.
let recovery: {
  actorSession: string;
  pending: Map<string, PendingActivation>;
} | undefined;

function currentRecovery(actorSession: string) {
  return recovery?.actorSession === actorSession ? recovery : undefined;
}

export function pendingStaffActivation(actorSession: string, userId: string) {
  return currentRecovery(actorSession)?.pending.get(userId);
}

export function resumeStaffActivation(actorSession: string, scope: string) {
  const current = currentRecovery(actorSession);
  if (!current) {
    recovery = undefined;
    return undefined;
  }
  return Array.from(current.pending.values()).find((pending) => pending.resume && pending.originScope === scope);
}

function beginActivation(actorSession: string, scope: string, input: StaffActivationSnapshot) {
  const current = currentRecovery(actorSession) ?? {
    actorSession, pending: new Map<string, PendingActivation>(),
  };
  if (current.pending.has(input.userId)) return;
  recovery = current;
  const operation: PendingActivation = {
    userId: input.userId,
    desired: input.enabled,
    originScope: scope,
    originIsCurrent: captureClinicRequestContext(),
    resume: true,
    result: updateActivation(input).catch(() => "uncertain" as const),
  };
  current.pending.set(input.userId, operation);
  return operation;
}

export type StaffActivationEntry = {
  userId: string;
  desired: boolean;
  isCurrent: () => boolean;
} & ({ review: Promise<Review>; pending?: never } | { review?: never; pending: PendingActivation });

export function activationReviewFailure(error: unknown): Review {
  const code = fromWire(error && typeof error === "object" && "code" in error ? error.code : undefined);
  return { kind: "failure", reason: code === "FORBIDDEN" ? "denied" : code === "AUTH_EXPIRED" ? "expired" : "unavailable" };
}

export function StaffActivation({ actorSession, scope, userId, desired, review, pending, isCurrent, mayConfirm, onClose }: StaffActivationEntry & {
  actorSession: string;
  scope: string;
  mayConfirm: () => boolean;
  onClose: (refresh: boolean) => void;
}) {
  const { t } = useTranslation();
  const id = useId();
  const heading = useRef<HTMLHeadingElement>(null);
  const read = useRef<AbortController | null>(null);
  const [operation, setOperation] = useState(pending);
  const [flow, setFlow] = useState<Flow>({ kind: pending ? "saving" : "loading" });

  useLayoutEffect(() => {
    heading.current?.focus();
  }, [flow.kind]);

  const check = useCallback((result: "saved" | "uncertain") => {
    if (read.current || !isCurrent()) return;
    const controller = new AbortController();
    read.current = controller;
    setFlow({ kind: "outcome", result, checking: true, observed: null });
    const finish = (observed: StaffActivationSnapshot | null) => {
      if (!controller.signal.aborted && isCurrent()) {
        read.current = null;
        setFlow({ kind: "outcome", result, checking: false, observed });
      }
    };
    void activationStatus(userId, controller.signal).then(finish, () => finish(null));
  }, [isCurrent, userId]);

  useLayoutEffect(() => {
    let listening = true;
    if (operation) {
      void operation.result.then((reply) => {
        if (!listening || !isCurrent()) return;
        // Wait for the original POST but never present its reply in a replacement context.
        const result = operation.originScope === scope && operation.originIsCurrent() ? reply : "uncertain";
        if (result === "saved" || result === "uncertain") check(result);
        else setFlow({ kind: "failure", reason: result });
      });
    } else {
      void review?.then((result) => {
        if (listening && isCurrent()) setFlow(result);
      });
    }
    return () => {
      listening = false;
      read.current?.abort();
      read.current = null;
    };
  }, [operation, review, isCurrent, check, scope]);

  function confirm() {
    if (flow.kind !== "review" || !isCurrent() || !mayConfirm()) return;
    const write = beginActivation(actorSession, scope, { ...flow.current, enabled: desired });
    if (!write) return;
    setOperation(write);
    setFlow({ kind: "saving" });
  }

  const badge = (enabled: boolean) => (
    <Badge tone={enabled ? "success" : "neutral"}>{t(enabled ? "ownerStaff.enabled" : "ownerStaff.disabled")}</Badge>
  );
  const resolved = flow.kind === "outcome" && flow.observed !== null &&
    (flow.result === "saved" || flow.observed.enabled === desired);
  const closeableOutcome = flow.kind === "outcome" && !flow.checking;
  function close() {
    if (flow.kind === "saving" || (flow.kind === "outcome" && !closeableOutcome)) return;
    if (operation && pendingStaffActivation(actorSession, userId) === operation) {
      if (resolved || flow.kind === "failure") currentRecovery(actorSession)?.pending.delete(userId);
      else operation.resume = false;
    }
    onClose(Boolean(operation));
  }

  return (
    <section className="owner-staff-edit owner-staff-assignment" aria-labelledby={`${id}-title`} data-testid="owner-staff-activation">
      <h3 id={`${id}-title`} ref={heading} tabIndex={-1} data-testid="owner-staff-activation-title">
        {t(flow.kind === "outcome" || flow.kind === "saving" ? "ownerStaff.activation.outcome" : "ownerStaff.activation.review")}
      </h3>
      <p><bdi>{userId}</bdi></p>
      {flow.kind === "loading" && <p role="status">{t("ownerStaff.activation.loading")}</p>}
      {flow.kind === "saving" && <p role="status">{t("ownerStaff.activation.saving")}</p>}
      {flow.kind === "review" && (
        <>
          <dl className="owner-staff-activation-status">
            <div><dt>{t("ownerStaff.activation.current")}</dt><dd>{badge(flow.current.enabled)}</dd></div>
            <div><dt>{t("ownerStaff.activation.requested")}</dt><dd>{badge(desired)}</dd></div>
          </dl>
          <p id={`${id}-warning`} className="owner-staff-activation-warning">
            {t(desired ? "ownerStaff.activation.enableWarning" : "ownerStaff.activation.disableWarning")}
          </p>
        </>
      )}
      {flow.kind === "failure" && (
        <p role="alert" className="owner-staff-edit-alert">{t(`ownerStaff.activation.${flow.reason}`)}</p>
      )}
      {flow.kind === "outcome" && (
        <>
          {flow.result === "uncertain" && <p>{t("ownerStaff.activation.uncertain")}</p>}
          <dl className="owner-staff-activation-status">
            <div><dt>{t("ownerStaff.activation.requested")}</dt><dd>{badge(desired)}</dd></div>
          </dl>
          <div role="status" aria-atomic="true">
            {flow.checking ? <p>{t("ownerStaff.activation.checking")}</p> : flow.observed ? (
              <dl className="owner-staff-activation-status">
                <div><dt>{t("ownerStaff.activation.current")}</dt><dd data-testid="owner-staff-activation-observed">{badge(flow.observed.enabled)}</dd></div>
              </dl>
            ) : <p>{t("ownerStaff.activation.unknown")}</p>}
          </div>
          {!flow.checking && !resolved && <p>{t("ownerStaff.activation.readOnly")}</p>}
        </>
      )}
      <div className="owner-staff-page-buttons">
        {(flow.kind === "loading" || flow.kind === "review" || flow.kind === "failure" || closeableOutcome) && (
          <Button onClick={close} data-testid="owner-staff-activation-close">
            {t(flow.kind === "loading" || flow.kind === "review" ? "action.cancel" : "action.close")}
          </Button>
        )}
        {flow.kind === "review" && (
          <Button variant={desired ? "primary" : "danger"} aria-describedby={`${id}-warning`} onClick={confirm}>
            {t(desired ? "ownerStaff.activation.confirmEnable" : "ownerStaff.activation.confirmDisable")}
          </Button>
        )}
        {flow.kind === "outcome" && (
          <Button aria-disabled={flow.checking} onClick={() => check(flow.result)}>
            {t("ownerStaff.activation.check")}
          </Button>
        )}
      </div>
    </section>
  );
}
