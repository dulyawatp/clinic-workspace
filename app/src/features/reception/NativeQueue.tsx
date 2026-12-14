import { useQuery } from "@tanstack/react-query";
import { useTranslation } from "react-i18next";
import { Link } from "react-router-dom";
import { ROUTES } from "../../app/routes";
import { useSession } from "../../app/SessionProvider";
import { type AppError, toI18nKey } from "../../domain/errors";
import { fetchNativeReceptionQueue } from "../../transport/native/appointment";
import { PageHeader } from "../../ui/PageHeader";
import { StatePanel } from "../../ui/StatePanel";

type QueueSnapshot = Awaited<ReturnType<typeof fetchNativeReceptionQueue>>;

export function NativeQueue() {
  const { t } = useTranslation();
  const { status, session } = useSession();
  const workspace = session?.user.roles[0];
  const allowed =
    status === "authenticated" &&
    session?.mode === "live" &&
    session.user.roles.length === 1 &&
    workspace === "REC";
  return (
    <>
      <PageHeader
        title={t("queue.title")}
        breadcrumb={<Link to={ROUTES.reception}>{t("nav.reception")}</Link>}
      />
      <div className="shell-page-body">
        {allowed ? (
          <NativeQueueContents workspace={workspace} />
        ) : (
          <StatePanel
            kind="permission-denied"
            title={t("state.denied.title")}
          />
        )}
      </div>
    </>
  );
}

function NativeQueueContents({ workspace }: { workspace: "REC" }) {
  const { t } = useTranslation();
  const { authGeneration, refresh } = useSession();
  const queue = useQuery<QueueSnapshot, AppError>({
    queryKey: ["native-reception-queue", workspace, authGeneration],
    queryFn: ({ signal }) => fetchNativeReceptionQueue(signal),
    retry: false,
  });

  if (queue.isError) {
    const title = t(toI18nKey(queue.error));
    if (queue.error.code === "FORBIDDEN")
      return <StatePanel kind="permission-denied" title={title} />;
    const retry =
      queue.error.code === "AUTH_EXPIRED"
        ? refresh
        : queue.error.retryable
          ? queue.refetch
          : null;
    return retry ? (
      <StatePanel
        kind="error"
        title={title}
        onRetry={() => void retry()}
        retryLabel={t("action.retry")}
      />
    ) : (
      <StatePanel kind="error" title={title} />
    );
  }
  if (queue.isPending || queue.isFetching || !queue.isFetchedAfterMount)
    return <StatePanel kind="loading" title={t("common.loading")} />;

  return (
    <section className="reception-card">
      <div className="queue-refresh">
        <span>{t("queue.clinicDate", { date: queue.data.clinic_date })}</span>
        <button type="button" onClick={() => void queue.refetch()}>
          {t("button.queue-refresh")}
        </button>
      </div>
      {queue.data.items.length === 0 ? (
        <StatePanel kind="empty" title={t("queue.clinicDateEmpty")} />
      ) : (
        <NativeQueueTable items={queue.data.items} />
      )}
    </section>
  );
}

function NativeQueueTable({ items }: { items: QueueSnapshot["items"] }) {
  const { t } = useTranslation();
  const limited = items.some((row) => "patient_number" in row);
  const time = t("queue.scheduledTime");
  const status = t("rec.status");
  const reference = t("liveAppointments.reference");
  const patientName = t("liveAppointments.patientName");
  const patientNumber = t("liveAppointments.patientNumber");

  return (
    <div className="reception-table-wrap">
      <table className="reception-table">
        <caption className="shell-sr-only">{t("queue.appointments")}</caption>
        <thead>
          <tr>
            <th scope="col">{time}</th>
            {limited && (
              <>
                <th scope="col">{patientName}</th>
                <th scope="col">{patientNumber}</th>
              </>
            )}
            <th scope="col">{reference}</th>
            <th scope="col">{status}</th>
          </tr>
        </thead>
        <tbody>
          {items.map((row) => (
            <tr key={row.appointment_id}>
              <td data-label={time}>
                <time dateTime={row.appointment_time}>
                  {row.appointment_time}
                </time>
              </td>
              {"patient_number" in row && (
                <>
                  <td data-label={patientName}>{row.patient_display_name}</td>
                  <td data-label={patientNumber}>{row.patient_number ?? ""}</td>
                </>
              )}
              <td data-label={reference}>{row.appointment_id}</td>
              <td data-label={status}>{row.status}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
