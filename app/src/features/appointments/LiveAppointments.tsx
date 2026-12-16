import { useId, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router-dom";
import { useSession } from "../../app/SessionProvider";
import { ROUTES } from "../../app/routes";
import { getCapability } from "../../domain/capability";
import { toI18nKey } from "../../domain/errors";
import type { NativeAppointmentProjection } from "../../transport/native/appointment";
import { PageHeader } from "../../ui/PageHeader";
import { StatePanel } from "../../ui/StatePanel";
import { useCapabilities } from "../shell/CapabilityProvider";
import { type CheckInOutcome, LiveCheckIn } from "./LiveCheckIn";
import { useLiveAppointments } from "./live-appointments";

function LiveRows({
  checkinEnabled,
  projection,
  title,
}: {
  checkinEnabled: boolean;
  projection?: NativeAppointmentProjection;
  title: string;
}) {
  const { t } = useTranslation();
  const { refresh } = useSession();
  const query = useLiveAppointments(projection);
  // Rows unmount during refresh. Keep write state in this auth-scoped list.
  const [checkins, setCheckins] = useState(
    () => new Map<string, CheckInOutcome>(),
  );
  if (query.isError) {
    if (query.error.code === "AUTH_EXPIRED")
      return (
        <StatePanel
          kind="error"
          title={t(toI18nKey(query.error))}
          onRetry={() => {
            void refresh();
          }}
          retryLabel={t("action.retry")}
        />
      );
    if (query.error.retryable)
      return (
        <StatePanel
          kind="error"
          title={t(toI18nKey(query.error))}
          onRetry={() => {
            void query.refetch();
          }}
          retryLabel={t("action.retry")}
        />
      );
    return <StatePanel kind="error" title={t(toI18nKey(query.error))} />;
  }
  if (query.isPending || query.isFetching || !query.isFetchedAfterMount)
    return <StatePanel kind="loading" title={t("common.loading")} />;
  if (!query.data.length)
    return <StatePanel kind="empty" title={t("liveAppointments.empty")} />;
  const limited = query.data.some((item) => "patient_number" in item);
  const patientColumns = limited
    ? ["patientName", "patientNumber"]
    : ["patient"];
  const showCheckin = checkinEnabled && !limited;
  return (
    <div className="live-appointments-table-wrap">
      <table className="live-appointments-table">
        <caption className="shell-sr-only">{title}</caption>
        <thead>
          <tr>
            {["date", "time", ...patientColumns, "reference", "status"].map(
              (field) => (
                <th key={field} scope="col">
                  {t(`liveAppointments.${field}`)}
                </th>
              ),
            )}
            {showCheckin && (
              <th scope="col">
                <span className="shell-sr-only">
                  {t("appointmentWrite.actions")}
                </span>
              </th>
            )}
          </tr>
        </thead>
        <tbody>
          {query.data.map((item) => (
            <tr key={item.appointment_id}>
              <td data-label={t("liveAppointments.date")}>
                {item.appointment_date}
              </td>
              <td data-label={t("liveAppointments.time")}>
                {item.appointment_time}
              </td>
              {"patient_number" in item ? (
                <>
                  <td data-label={t("liveAppointments.patientName")}>
                    {item.patient_display_name}
                  </td>
                  <td data-label={t("liveAppointments.patientNumber")}>
                    {item.patient_number}
                  </td>
                </>
              ) : (
                <td data-label={t("liveAppointments.patient")}>
                  {item.workspace_patient_id}
                </td>
              )}
              <td data-label={t("liveAppointments.reference")}>
                <Link
                  className="live-appointment-link"
                  to={ROUTES.appointment(item.appointment_id)}
                >
                  {item.appointment_id}
                </Link>
              </td>
              <td data-label={t("liveAppointments.status")}>
                <span className="live-appointment-status">{item.status}</span>
              </td>
              {showCheckin && (
                <td data-label={t("appointmentWrite.actions")}>
                  <LiveCheckIn
                    appointmentId={item.appointment_id}
                    outcome={checkins.get(item.appointment_id)}
                    onOutcome={(outcome) =>
                      setCheckins((current) =>
                        new Map(current).set(item.appointment_id, outcome),
                      )
                    }
                  />
                </td>
              )}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function LiveAppointments({
  projection,
}: {
  projection?: NativeAppointmentProjection;
} = {}) {
  const { t } = useTranslation();
  const { session, authGeneration } = useSession();
  const { caps } = useCapabilities();
  const titleId = useId();
  const title = t(
    projection ? "doctor.assignedAppointments" : "liveAppointments.title",
  );
  const capability = getCapability(caps, "read.appointment");
  const checkinEnabled =
    !projection &&
    getCapability(caps, "write.appointment.checkin") === "enabled";
  const denied =
    !session?.user.roles.some((role) => role === "REC" || role === "DOC") ||
    capability === "denied" ||
    capability === "blocked_unverified";
  const blocked = denied ? (
    <StatePanel kind="permission-denied" title={t("state.denied.title")} />
  ) : capability === "error_upstream" ? (
    <StatePanel kind="error" title={t("errors.UPSTREAM_UNAVAILABLE")} />
  ) : null;
  if (!projection && blocked)
    return <div className="shell-page-body">{blocked}</div>;

  const card = (
    <section
      className="appointment-card live-appointments"
      aria-labelledby={titleId}
    >
      <div className="live-appointments-heading">
        <div>
          {!blocked && (
            <p className="live-appointments-eyebrow">
              {t("liveAppointments.live")}
            </p>
          )}
          <h2 id={titleId}>{title}</h2>
          {!blocked && <p>{t("liveAppointments.description")}</p>}
        </div>
      </div>
      {blocked ?? (
        <>
          {!projection && (
            <p className="appointment-notice">
              {t("liveAppointments.readOnly")}
            </p>
          )}
          <LiveRows
            key={`${authGeneration}:${projection ?? "default"}`}
            checkinEnabled={checkinEnabled}
            projection={projection}
            title={title}
          />
        </>
      )}
    </section>
  );
  if (projection) return card;

  return (
    <>
      <PageHeader title={title} />
      <div className="shell-page-body">{card}</div>
    </>
  );
}
