import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router-dom";
import { useQueryClient } from "@tanstack/react-query";
import { ROUTES } from "../../app/routes";
import { nativeWriteMarkerOwner, useSession } from "../../app/SessionProvider";
import { toI18nKey } from "../../domain/errors";
import { Button } from "../../ui/Button";
import { PageHeader } from "../../ui/PageHeader";
import { StatePanel } from "../../ui/StatePanel";
import { WriteGate } from "../../ui/WriteGate";
import type { NativeLimitedAppointmentRead } from "../../transport/native/appointment";
import { captureClinicRequestContext } from "../../transport/native/frappe";
import { normalizeVersion } from "../../transport/native/reception-appointment-changes";
import {
  cancelNativeAppointment,
  NativeAppointmentWriteError,
  noShowNativeAppointment,
  rescheduleNativeAppointment,
} from "../../transport/native/appointment-write";
import { liveAppointmentQueryKey, useLiveAppointment } from "./live-appointment";
import { NativeAppointmentCheckIn } from "./NativeAppointmentCheckIn";
import { ReturnVisitLink } from "./ReturnVisitLink";
import { NativeLabReportPanel } from "../clinical/NativeLabReports";
import { NativeVisitPhotos } from "../clinical/NativeVisitPhotos";
import { ReceptionPhotoSteps } from "../clinical/VisitPhotoCapture";
import { nativeTransportEnabled } from "../../transport/native/flag";
import { ReceptionCheckInController } from "./ReceptionCheckInController";
import { ReceptionAppointmentChanges } from "./ReceptionAppointmentChanges";

const TERMINAL_STATUSES = new Set(["Closed", "Cancelled", "No Show", "Checked Out"]);

function failureKey(code: string): string {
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

function LimitedAppointmentDetail({ appointment, checkIn, changes, receptionIntake }: {
  appointment: NativeLimitedAppointmentRead;
  checkIn?: React.ReactNode;
  changes?: React.ReactNode;
  receptionIntake: boolean;
}) {
  const { t } = useTranslation();
  const appointmentId = appointment.appointment_id;
  const fields = [
    ["liveAppointments.patientName", appointment.patient_display_name],
    ["liveAppointments.patientNumber", appointment.patient_number],
    ["liveAppointments.reference", appointmentId],
    ["appointment.date", appointment.appointment_date],
    ["appointment.time", appointment.appointment_time],
    ["appointment.doctor", appointment.practitioner?.label],
    ["appointmentWrite.department", appointment.department?.label],
    ["receptionAppointmentChanges.serviceUnit", appointment.service_unit?.label],
    ["appointment.status", t(`managerAppointments.status.${appointment.status}`, { defaultValue: appointment.status })],
  ] as const;
  return (
    <>
      <PageHeader
        title={t("appointment.detail")}
        breadcrumb={<Link to={ROUTES.appointments}>{t("appointment.calendar")}</Link>}
      />
      <div className="shell-page-body">
        <section className="appointment-card" aria-labelledby="live-detail-title"
          style={receptionIntake ? { maxWidth: 1200, margin: "0 auto 14px" } : undefined}>
          <h2 id="live-detail-title">{t("appointment.detail")}</h2>
          <dl className="appointment-detail-list">
            {fields.map(([label, value]) => value == null ? null : (
              <div key={label}><dt>{t(label)}</dt><dd>{value}</dd></div>
            ))}
          </dl>
          {checkIn}
          {changes}
        </section>
        {receptionIntake && (
          <div className="visit-workspace visit-preview appointment-intake">
            <section className="visit-preview-card appointment-intake-card" aria-labelledby="reception-intake-heading">
              <h2 id="reception-intake-heading">{t("appointmentIntake.confirm")}</h2>
              <NativeVisitPhotos source={{ appointment: appointmentId }}
                staffTarget={{ appointment: appointmentId }} receptionIntake />
            </section>
            <section className="visit-preview-card appointment-intake-lab" aria-labelledby="appointment-lab-reports">
              <h2 id="appointment-lab-reports">{t("labReports.title")}</h2>
              <NativeLabReportPanel context={{ kind: "appointment", id: appointmentId }}
                uploadAppointmentRef={appointmentId} />
            </section>
          </div>
        )}
      </div>
    </>
  );
}

export function LiveAppointmentPage({ id }: { id: string }) {
  const { t } = useTranslation();
  const { session, status, authGeneration } = useSession();
  const queryClient = useQueryClient();
  const detail = useLiveAppointment(id, true);
  const [open, setOpen] = useState(false);
  const [date, setDate] = useState("");
  const [time, setTime] = useState("");
  const [saving, setSaving] = useState(false);
  const [success, setSuccess] = useState<string | null>(null);
  const [failure, setFailure] = useState<string | null>(null);
  const [transition, setTransition] = useState<"cancel" | "no_show" | null>(
    null,
  );
  const [reason, setReason] = useState("");
  const [keepReceptionIntake, setKeepReceptionIntake] = useState(false);

  if (detail.isPending)
    return (
      <div className="shell-page-body">
        <StatePanel kind="loading" title={t("common.loading")} />
      </div>
    );
  if (detail.isError || !detail.data)
    return (
      <div className="shell-page-body">
        <StatePanel
          kind="error"
          title={t(toI18nKey(detail.error ?? { code: "UNKNOWN", retryable: false }))}
          onRetry={() => {
            void detail.refetch();
          }}
          retryLabel={t("action.retry")}
        />
      </div>
    );

  if ("patient_number" in detail.data) {
    const owner = nativeWriteMarkerOwner(session);
    const freshReceptionDetail = nativeTransportEnabled() && status === "authenticated" &&
      session?.mode === "live" && session.user.roles.length === 1 &&
      session.user.roles[0] === "REC" && detail.isFetchedAfterMount;
    const fresh = detail.fetchStatus === "idle";
    const receptionIntake = freshReceptionDetail && (fresh || keepReceptionIntake) &&
      detail.data.reception_intake_eligible === true;
    const appointment = detail.data;
    async function readReceptionDetail() {
      const current = captureClinicRequestContext();
      // An already-mounted intake can stay mounted during this explicit
      // readback. Never start intake from pending cached detail on entry.
      setKeepReceptionIntake(receptionIntake);
      try {
        await queryClient.cancelQueries({ queryKey: detailQueryKey, exact: true });
        if (!current()) return;
        const result = await detail.refetch({ cancelRefetch: true });
        return current() && result.isSuccess && result.data && "patient_number" in result.data
          ? result.data : undefined;
      } finally {
        setKeepReceptionIntake(false);
      }
    }
    async function refreshRelated() {
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ["live-appointments"] }),
        queryClient.invalidateQueries({ queryKey: ["native-reception-queue"] }),
        queryClient.invalidateQueries({
          queryKey: ["native-lab-reports", authGeneration, "appointment", appointment.appointment_id],
        }),
      ]);
    }
    const detailQueryKey = liveAppointmentQueryKey(session?.mode, authGeneration, id, true);
    return <LimitedAppointmentDetail appointment={appointment} receptionIntake={receptionIntake}
      changes={freshReceptionDetail && owner ? (
        <ReceptionAppointmentChanges key={`changes:${authGeneration}:${appointment.appointment_id}`}
          appointment={appointment} owner={owner} authGeneration={authGeneration}
          fresh={fresh} readDetail={readReceptionDetail} refreshRelated={refreshRelated} />
      ) : undefined}
      checkIn={freshReceptionDetail && owner ?
      <ReceptionCheckInController key={`checkin:${authGeneration}:${appointment.appointment_id}`}
        appointmentId={appointment.appointment_id} modified={appointment.modified}
        status={appointment.status} fresh={fresh} owner={owner}
        refreshAppointment={async (baseModified) => {
          const current = captureClinicRequestContext();
          const saved = await readReceptionDetail();
          if (!current()) return false;
          void refreshRelated();
          const base = normalizeVersion(baseModified);
          const revision = normalizeVersion(saved?.modified);
          return saved?.appointment_id === appointment.appointment_id &&
            saved.status === "Checked In" && Boolean(base && revision && base !== revision);
        }} /> : undefined} />;
  }
  const appointment = detail.data;
  const canReschedule = appointment.can_reschedule;
  // Display only: a terminal row has no designed source transition left. The
  // server remains the authority and refuses every ineligible target.
  const transitionUnavailable = TERMINAL_STATUSES.has(appointment.status);

  /** Best-effort record refresh; it never changes a decided write outcome. */
  async function refreshRecords() {
    try {
      await queryClient.invalidateQueries({ queryKey: ["live-appointments"] });
      await queryClient.invalidateQueries({ queryKey: ["live-appointment"] });
    } catch {
      // A failed refresh leaves reconciliation to the reader's next view.
    }
  }

  function openForm() {
    setDate(appointment.appointment_date);
    setTime(appointment.appointment_time.slice(0, 5));
    setFailure(null);
    setSuccess(null);
    setOpen(true);
  }

  async function submit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (saving) return;
    if (
      !/^\d{4}-\d{2}-\d{2}$/.test(date) ||
      !/^([01]\d|2[0-3]):[0-5]\d$/.test(time)
    ) {
      setFailure("validation");
      return;
    }
    setFailure(null);
    setSuccess(null);
    setSaving(true);
    try {
      const result = await rescheduleNativeAppointment({
        operation_key: crypto.randomUUID(),
        workspace_appointment_id: id,
        base_modified: appointment.modified,
        appointment_date: date,
        appointment_time: time,
      });
      setSuccess(
        t("appointmentWrite.rescheduled", {
          date: result.appointment.appointment_date,
          time: result.appointment.appointment_time,
        }),
      );
      setOpen(false);
    } catch (error) {
      // A deterministic refusal is a known failure; anything else (lost,
      // unreadable) is an unknown outcome. Nothing is retried automatically.
      setFailure(
        error instanceof NativeAppointmentWriteError ? error.code : "uncertain",
      );
    }
    // Best-effort refresh only: it is not a reconciliation guarantee, and an
    // unknown outcome still requires the reader to check current records.
    await refreshRecords();
    setSaving(false);
  }

  function openTransition(kind: "cancel" | "no_show") {
    setTransition(kind);
    setReason("");
    setFailure(null);
    setSuccess(null);
  }

  /**
   * One-shot cancel/no-show submit. The confirmation step is explicit, the
   * in-flight guard blocks a double submit, and the reason is required: the
   * server records it verbatim on the appointment.
   */
  async function submitTransition(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (saving || transition === null) return;
    if (reason.trim() === "" || reason.trim() !== reason) {
      setFailure("validation");
      return;
    }
    setFailure(null);
    setSuccess(null);
    setSaving(true);
    const input = {
      operation_key: crypto.randomUUID(),
      patient: appointment.workspace_patient_id,
      appointment_id: id,
      reason,
    };
    try {
      if (transition === "cancel") await cancelNativeAppointment(input);
      else await noShowNativeAppointment(input);
      setSuccess(
        t(
          transition === "cancel"
            ? "appointmentWrite.cancelled"
            : "appointmentWrite.noShowRecorded",
        ),
      );
      setTransition(null);
      setReason("");
    } catch (error) {
      // A deterministic refusal is a known failure; anything else (lost,
      // unreadable) is an unknown outcome. Nothing is retried automatically.
      setFailure(
        error instanceof NativeAppointmentWriteError ? error.code : "uncertain",
      );
    }
    // Best-effort refresh only: it is not a reconciliation guarantee, and an
    // unknown outcome still requires the reader to check current records.
    await refreshRecords();
    setSaving(false);
  }

  const receptionIntake = session?.user.roles.includes("REC") && appointment.is_fixture === false;
  const productionPolicy = appointment.encounter_launch_policy === "production" ||
    (appointment.encounter_launch_policy === undefined && appointment.native_checkin_enabled !== undefined);
  const legacyEncounterAction = appointment.encounter_launch_policy === "legacy";
  const doctorEncounterAction = session?.mode === "live" &&
    session.user.roles.length === 1 && session.user.roles[0] === "DOC" &&
    appointment.is_fixture === false;
  // Lifecycle is only a prerequisite. The linked GET verifies access and the
  // check-in witness, and requires an existing draft for a Closed appointment.
  const encounterCandidate = appointment.status === "Checked In" || appointment.status === "Closed";
  const nativeId = appointment.native_appointment_id;
  const labReports = appointment.is_fixture === false && (
    <section className={receptionIntake ? "visit-preview-card appointment-intake-lab" : "appointment-card"}
      aria-labelledby="appointment-lab-reports">
      <h2 id="appointment-lab-reports">{t("labReports.title")}</h2>
      <NativeLabReportPanel context={{ kind: "appointment", id: appointment.appointment_id }}
        uploadAppointmentRef={appointment.appointment_id} />
    </section>
  );

  return (
    <>
      <PageHeader
        title={t(receptionIntake ? "appointmentIntake.title" : "appointment.detail")}
        breadcrumb={
          <Link to={ROUTES.appointments}>{t("appointment.calendar")}</Link>
        }
      />
      <div className="shell-page-body">
        {receptionIntake && (
          <div className="visit-workspace visit-preview appointment-intake">
            <header className="visit-identity visit-preview-identity">
              <div className="visit-preview-head">
                <div className="visit-identity-heading">
                  <span className="visit-avatar" aria-hidden="true">✚</span>
                  <div><p>{t("appointmentIntake.reception")}</p>
                    <h2>{appointment.patient_display_name ?? t("appointmentIntake.patient")}</h2>
                  </div>
                </div>
              </div>
              <dl>
                <div><dt>{t("appointmentIntake.patientReference")}</dt><dd>{appointment.workspace_patient_id}</dd></div>
                <div><dt>{t("liveAppointments.reference")}</dt>
                  <dd data-testid="appointment-reference">{appointment.appointment_id}</dd></div>
                <div><dt>{t("appointment.date")} / {t("appointment.time")}</dt>
                  <dd>{appointment.appointment_date} · {appointment.appointment_time}</dd></div>
                <div><dt>{t("appointment.status")}</dt><dd>{appointment.status}</dd></div>
              </dl>
            </header>
            <section className="visit-preview-card appointment-intake-card" aria-labelledby="reception-intake-heading">
              <p className="appointment-intake-kicker">{t("appointmentIntake.beforeCapture")}</p>
              <h2 id="reception-intake-heading">{t("appointmentIntake.confirm")}</h2>
              <p className="pc-note">{t("appointmentIntake.intro")}</p>
              {detail.isFetchedAfterMount && nativeId
                ? <NativeVisitPhotos source={{ appointment: nativeId }}
                    staffTarget={{ appointment: nativeId }} receptionIntake />
                : <ReceptionPhotoSteps />}
              <div className="appointment-intake-footer">
                {appointment.native_checkin_enabled !== false && nativeId
                  ? <NativeAppointmentCheckIn key={nativeId} nativeId={nativeId} />
                  : <p className="appointment-write-note" role="status">{t("appointmentWrite.eligibilityUnavailable")}</p>}
              </div>
            </section>
            {labReports}
          </div>
        )}
        <section className="appointment-card" aria-labelledby="live-detail-title">
          <h2 id="live-detail-title" className="appointment-live-patient">
            {receptionIntake ? t("appointment.detail") : appointment.workspace_patient_id}
          </h2>
          {!receptionIntake && (
            <p
              className="appointment-patient-id appointment-live-reference"
              style={{ minWidth: 0 }}
            >
              {t("liveAppointments.reference")}:{" "}
              <span
                className="appointment-patient-id-value"
                data-testid="appointment-reference"
                style={{ minWidth: 0, overflowWrap: "anywhere" }}
              >
                {appointment.appointment_id}
              </span>
            </p>
          )}
          <dl className="appointment-detail-list">
            {!receptionIntake && <>
              <div><dt>{t("appointment.date")}</dt><dd>{appointment.appointment_date}</dd></div>
              <div><dt>{t("appointment.time")}</dt><dd>{appointment.appointment_time}</dd></div>
              <div><dt>{t("appointment.status")}</dt><dd>{appointment.status}</dd></div>
            </>}
            <div><dt>{t("appointmentWrite.version")}</dt><dd>{appointment.modified}</dd></div>
          </dl>

          <div className="appointment-actions">
            {(legacyEncounterAction || (productionPolicy && doctorEncounterAction)) && (legacyEncounterAction || encounterCandidate ? (
              <Link className={`pc-button pc-button--${receptionIntake ? "secondary" : "primary"}`} to={ROUTES.linkedVisit(appointment.appointment_id)}>
                {t("workspace.openEncounter")}
              </Link>
            ) : (
              <p className="appointment-write-note" role="status">
                {t(appointment.status === "Scheduled"
                  ? "workspace.encounterCheckInRequired"
                  : "workspace.encounterUnavailableForStatus")}
              </p>
            ))}
            {!canReschedule ? (
              <p className="appointment-write-note" role="status">
                {t("appointmentWrite.rescheduleUnavailable")}
              </p>
            ) : (
              <WriteGate capability="write.appointment.reschedule">
                <Button variant="secondary" onClick={openForm}>
                  {t("action.reschedule")}
                </Button>
              </WriteGate>
            )}
            <ReturnVisitLink
              patientId={appointment.workspace_patient_id}
              appointmentId={appointment.appointment_id}
            />
          </div>

          <div className="appointment-actions">
            {transitionUnavailable || transition !== null ? null : (
              <>
                <WriteGate capability="write.appointment.cancel">
                  <Button
                    variant="secondary"
                    onClick={() => openTransition("cancel")}
                  >
                    {t("appointment.cancel")}
                  </Button>
                </WriteGate>
                <WriteGate capability="write.appointment.no_show">
                  <Button
                    variant="secondary"
                    onClick={() => openTransition("no_show")}
                  >
                    {t("appointment.noShow")}
                  </Button>
                </WriteGate>
              </>
            )}
          </div>
          {transitionUnavailable && transition === null && (
            <p className="appointment-write-note" role="status">
              {t("appointmentWrite.actionUnavailable")}
            </p>
          )}
          {transition !== null && (
            <form
              className="appointment-write-form"
              role="group"
              aria-label={t(
                transition === "cancel"
                  ? "appointmentWrite.cancelConfirmLabel"
                  : "appointmentWrite.noShowConfirmLabel",
              )}
              onSubmit={(event) => void submitTransition(event)}
              noValidate
            >
              <p>
                {t(
                  transition === "cancel"
                    ? "appointmentWrite.cancelConfirm"
                    : "appointmentWrite.noShowConfirm",
                  { reference: appointment.appointment_id },
                )}
              </p>
              <label>
                {t("appointmentWrite.reasonLabel")}
                <textarea
                  value={reason}
                  maxLength={200}
                  required
                  onChange={(event) => setReason(event.target.value)}
                />
              </label>
              <div className="appointment-write-actions">
                <Button
                  type="submit"
                  disabled={saving || reason.trim() === ""}
                  disabledReason={
                    reason.trim() === ""
                      ? t("appointmentWrite.reasonRequired")
                      : undefined
                  }
                >
                  {saving
                    ? t("appointmentWrite.saving")
                    : t(
                        transition === "cancel"
                          ? "appointmentWrite.cancelConfirmLabel"
                          : "appointmentWrite.noShowConfirmLabel",
                      )}
                </Button>
                <Button
                  variant="secondary"
                  disabled={saving}
                  onClick={() => {
                    setTransition(null);
                    setReason("");
                  }}
                >
                  {t("appointmentWrite.close")}
                </Button>
              </div>
            </form>
          )}

          {success !== null && (
            <p role="status" className="appointment-write-success">
              {success}
            </p>
          )}
          {failure !== null && (
            <div role="alert" className="appointment-write-alert">
              <p>{t(failureKey(failure))}</p>
              <Button variant="secondary" onClick={() => void detail.refetch()}>
                {t("appointmentWrite.reload")}
              </Button>
            </div>
          )}

          {open && canReschedule && (
            <form
              className="appointment-write-form"
              onSubmit={(event) => void submit(event)}
              noValidate
            >
              <h3>{t("action.reschedule")}</h3>
              <p>{t("appointmentWrite.rescheduleScope")}</p>
              <div className="appointment-form">
                <label>
                  {t("appointment.date")}
                  <input
                    type="date"
                    value={date}
                    required
                    onChange={(event) => setDate(event.target.value)}
                  />
                </label>
                <label>
                  {t("appointment.time")}
                  <input
                    type="time"
                    value={time}
                    required
                    onChange={(event) => setTime(event.target.value)}
                  />
                </label>
              </div>
              <div className="appointment-write-actions">
                <Button
                  type="submit"
                  disabled={saving}
                >
                  {saving
                    ? t("appointmentWrite.saving")
                    : t("appointmentWrite.confirmReschedule")}
                </Button>
                <Button
                  variant="secondary"
                  disabled={saving}
                  onClick={() => setOpen(false)}
                >
                  {t("appointmentWrite.close")}
                </Button>
              </div>
            </form>
          )}
        </section>
        {!receptionIntake && detail.isFetchedAfterMount && appointment.is_fixture === false && nativeId && (
          <section className="appointment-card" aria-labelledby="appointment-visit-photos">
            <h2 id="appointment-visit-photos">{t("workspace.photos")}</h2>
            <NativeVisitPhotos source={{ appointment: nativeId }} staffTarget={{ appointment: nativeId }} />
          </section>
        )}
        {!receptionIntake && labReports}
      </div>
    </>
  );
}
