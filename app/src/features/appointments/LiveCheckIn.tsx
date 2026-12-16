import { useState } from "react";
import { useTranslation } from "react-i18next";
import { useQueryClient } from "@tanstack/react-query";
import { useSession } from "../../app/SessionProvider";
import { Button } from "../../ui/Button";
import { WriteGate } from "../../ui/WriteGate";
import {
  type AppointmentWriteFailure,
  checkinNativeAppointment,
  NativeAppointmentWriteError,
} from "../../transport/native/appointment-write";
import { getCapability } from "../../domain/capability";
import { useCapabilities } from "../shell/CapabilityProvider";
import { useLiveAppointment } from "./live-appointment";

export type CheckInOutcome = "saving" | "confirmed" | AppointmentWriteFailure;

function failureKey(code: AppointmentWriteFailure): string {
  switch (code) {
    case "stale":
      return "appointmentWrite.stale";
    case "conflict":
      return "appointmentWrite.conflict";
    case "validation":
      return "appointmentWrite.invalid";
    case "forbidden":
    case "auth":
      return "appointmentWrite.forbidden";
    default:
      return "appointmentWrite.uncertain";
  }
}

/**
 * Check-in eligibility comes only from the versioned server detail
 * (`can_checkin`), never from a local status or date rule. Unknown, loading or
 * failed eligibility shows no check-in action.
 */
export function LiveCheckIn({
  appointmentId,
  outcome,
  onOutcome,
}: {
  appointmentId: string;
  outcome: CheckInOutcome | undefined;
  onOutcome: (outcome: CheckInOutcome) => void;
}) {
  const { t } = useTranslation();
  const { caps } = useCapabilities();
  const { session, authGeneration } = useSession();
  const queryClient = useQueryClient();
  const enabled = getCapability(caps, "write.appointment.checkin") === "enabled";
  const detail = useLiveAppointment(enabled ? appointmentId : undefined);
  const [confirmationVersion, setConfirmationVersion] = useState<string | null>(
    null,
  );
  const currentVersion = detail.data?.modified;
  const open =
    confirmationVersion !== null && confirmationVersion === currentVersion;
  // A fresh version needs a new confirmation, even if the row stays mounted.
  if (confirmationVersion !== null && currentVersion !== undefined && !open)
    setConfirmationVersion(null);
  const saving = outcome === "saving";

  if (!enabled) return null;
  if (outcome === "confirmed")
    return (
      <p role="status" className="appointment-write-success">
        {t("appointmentWrite.checkedIn")}
      </p>
    );
  if (outcome === "uncertain")
    return (
      <p role="alert" className="appointment-write-alert">
        {t(failureKey(outcome))}
      </p>
    );
  if (saving && !open)
    return (
      <span className="appointment-write-muted">
        {t("appointmentWrite.saving")}
      </span>
    );
  if (detail.isPending || detail.isFetching)
    return <span className="appointment-write-muted">{t("common.loading")}</span>;
  if (detail.isError)
    return (
      <span className="appointment-write-muted">
        {t("appointmentWrite.eligibilityUnavailable")}
      </span>
    );
  if (!detail.data.can_checkin)
    return (
      <span className="appointment-write-muted">
        {t("appointmentWrite.checkinUnavailable")}
      </span>
    );

  async function submit() {
    if (
      saving ||
      confirmationVersion === null ||
      detail.data?.can_checkin !== true ||
      detail.data.modified !== confirmationVersion
    )
      return;
    onOutcome("saving");
    let result: Exclude<CheckInOutcome, "saving">;
    try {
      await checkinNativeAppointment({
        operation_key: crypto.randomUUID(),
        workspace_appointment_id: appointmentId,
        base_modified: confirmationVersion,
      });
      result = "confirmed";
    } catch (error) {
      // A deterministic refusal is a known failure; anything else (lost,
      // unreadable) is an unknown outcome. Nothing is retried automatically.
      result =
        error instanceof NativeAppointmentWriteError ? error.code : "uncertain";
      setConfirmationVersion(null);
    }
    const blocksRetry = result === "confirmed" || result === "uncertain";
    if (blocksRetry) onOutcome(result);
    // Best-effort refresh only: it is not a reconciliation guarantee, and an
    // unknown outcome still requires the reader to check current records.
    try {
      await queryClient.invalidateQueries({
        queryKey: ["live-appointments", session?.mode, authGeneration],
      });
      await queryClient.invalidateQueries({
        queryKey: ["live-appointment", session?.mode, authGeneration],
      });
    } catch {
      // A failed refresh leaves reconciliation to the reader's next view.
    }
    if (!blocksRetry) onOutcome(result);
  }

  return (
    <div className="appointment-write-inline">
      {!open && (
        <WriteGate capability="write.appointment.checkin">
          <Button
            variant="secondary"
            onClick={() => setConfirmationVersion(currentVersion ?? null)}
          >
            {t("action.checkIn")}
          </Button>
        </WriteGate>
      )}
      {open && (
        <div role="group" aria-label={t("appointmentWrite.checkinConfirmLabel")}>
          <p>
            {t("appointmentWrite.checkinConfirm", {
              reference: appointmentId,
            })}
          </p>
          <div className="appointment-write-actions">
            <Button disabled={saving} onClick={() => void submit()}>
              {saving ? t("appointmentWrite.saving") : t("action.checkIn")}
            </Button>
            <Button
              variant="secondary"
              disabled={saving}
              onClick={() => setConfirmationVersion(null)}
            >
              {t("appointmentWrite.close")}
            </Button>
          </div>
        </div>
      )}
      {outcome !== undefined && outcome !== "saving" && (
        <p role="alert" className="appointment-write-alert">
          {t(failureKey(outcome))}
        </p>
      )}
    </div>
  );
}
