import { useQuery } from "@tanstack/react-query";
import { type CSSProperties, useId, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router-dom";
import { ROUTES } from "../../app/routes";
import { useSession } from "../../app/SessionProvider";
import { type AppError, toI18nKey } from "../../domain/errors";
import { fetchNativeReceptionQueue } from "../../transport/native/appointment";
import { Button } from "../../ui/Button";
import { StatePanel } from "../../ui/StatePanel";

type Snapshot = Awaited<ReturnType<typeof fetchNativeReceptionQueue>>;
type Appointment = Snapshot["items"][number];
type Start = { time: string; withinHour: number; items: Appointment[] };

const SECONDS_PER_HOUR = 3600;

function clinicHours(items: Appointment[]) {
  const startsByHour = new Map<number, Start[]>();
  const sorted = items
    .map((item) => {
      const time =
        item.appointment_time.length === 5
          ? `${item.appointment_time}:00`
          : item.appointment_time;
      return { item, time };
    })
    .sort((a, b) => {
      if (a.time !== b.time) return a.time < b.time ? -1 : 1;
      return a.item.appointment_id < b.item.appointment_id ? -1 : 1;
    });

  for (const { item, time } of sorted) {
    const hour = Number(time.slice(0, 2));
    const withinHour = Number(time.slice(3, 5)) * 60 + Number(time.slice(6));
    const starts = startsByHour.get(hour) ?? [];
    const last = starts.at(-1);
    if (last?.withinHour === withinHour) last.items.push(item);
    else
      starts.push({
        time: time.endsWith(":00") ? time.slice(0, 5) : time,
        withinHour,
        items: [item],
      });
    startsByHour.set(hour, starts);
  }

  const hours = [...startsByHour.keys()];
  const first = hours[0];
  if (first === undefined) return [];
  return Array.from({ length: (hours.at(-1) ?? first) - first + 1 }, (_, i) => ({
    label: `${String(first + i).padStart(2, "0")}:00`,
    starts: startsByHour.get(first + i) ?? [],
  }));
}

export function ReceptionTodaySchedule() {
  const { t } = useTranslation();
  const { authGeneration, refresh } = useSession();
  const titleId = useId();
  const [listView, setListView] = useState(false);
  const [manualRefresh, setManualRefresh] = useState(false);
  const schedule = useQuery<Snapshot, AppError>({
    // Existing booking and detail mutations invalidate all live appointment reads.
    queryKey: ["live-appointments", "native-reception-today-schedule", authGeneration],
    queryFn: ({ signal }) => fetchNativeReceptionQueue(signal),
    retry: false,
    refetchOnWindowFocus: "always",
  });
  const verifying =
    manualRefresh ||
    schedule.isPending ||
    schedule.isFetching ||
    !schedule.isFetchedAfterMount;
  const snapshot = verifying || schedule.isError ? undefined : schedule.data;
  const denied = !verifying && schedule.error?.code === "FORBIDDEN";
  const expired = !verifying && schedule.error?.code === "AUTH_EXPIRED";

  return (
    <section
      aria-labelledby={titleId}
      className="reception-card reception-schedule"
    >
      <header className="reception-schedule-heading">
        <div>
          <h2 id={titleId}>{t("receptionSchedule.title")}</h2>
          {snapshot && (
            <p>{t("queue.clinicDate", { date: snapshot.clinic_date })}</p>
          )}
        </div>
        <div className="reception-schedule-actions">
          {snapshot && snapshot.items.length > 0 && (
            <Button
              variant="secondary"
              className="reception-schedule-view"
              aria-pressed={listView}
              onClick={() => setListView((value) => !value)}
            >
              {t("receptionSchedule.listView")}
            </Button>
          )}
          {!denied && !expired && (
            <Button
              variant="secondary"
              aria-disabled={verifying}
              onClick={() => {
                if (verifying) return;
                setManualRefresh(true);
                void schedule.refetch().finally(() => setManualRefresh(false));
              }}
            >
              {t("receptionSchedule.refresh")}
            </Button>
          )}
          <Link to={ROUTES.appointments} className="reception-schedule-nav">
            {t("receptionSchedule.allAppointments")}
          </Link>
        </div>
      </header>

      {verifying ? (
        <StatePanel kind="loading" title={t("common.loading")} />
      ) : schedule.isError ? (
        expired ? (
          <StatePanel
            kind="error"
            title={t(toI18nKey(schedule.error))}
            onRetry={() => void refresh()}
            retryLabel={t("action.retry")}
          />
        ) : (
          <StatePanel
            kind={denied ? "permission-denied" : "error"}
            title={t(toI18nKey(schedule.error))}
          />
        )
      ) : snapshot && snapshot.items.length > 0 ? (
        <ScheduleTimeline items={snapshot.items} listView={listView} />
      ) : (
        <StatePanel kind="empty" title={t("receptionSchedule.empty")} />
      )}
    </section>
  );
}

function ScheduleTimeline({
  items,
  listView,
}: {
  items: Appointment[];
  listView: boolean;
}) {
  const { t } = useTranslation();
  const id = useId();

  return (
    <ol
      role="list"
      aria-label={t("queue.appointments")}
      className={`reception-schedule-timeline${listView ? " is-list" : ""}`}
    >
      {clinicHours(items).map(({ label, starts }) => {
        // Time supplies the minimum grid spacing; extra rows/lines grow the
        // track rather than covering other appointments. Dots mark starts.
        const first = starts[0];
        const tracks = first
          ? [
              `calc(${first.withinHour / SECONDS_PER_HOUR} * var(--schedule-hour))`,
              ...starts.map(({ withinHour }, i) => {
                const end = starts[i + 1]?.withinHour ?? SECONDS_PER_HOUR;
                return `minmax(calc(${(end - withinHour) / SECONDS_PER_HOUR} * var(--schedule-hour)), max-content)`;
              }),
            ].join(" ")
          : undefined;

        return (
          <li
            key={label}
            className={`reception-schedule-hour${starts.length ? "" : " is-blank"}`}
          >
            <span className="reception-schedule-hour-tick" aria-hidden="true">
              {label}
            </span>
            <div
              className="reception-schedule-starts"
              style={{ gridTemplateRows: tracks }}
            >
              {starts.map(({ time, withinHour, items: appointments }, i) => {
                const timeId = `${id}-${label}-${i}`;
                return (
                  <div
                    key={time}
                    role="group"
                    aria-labelledby={timeId}
                    className="reception-schedule-start"
                    style={
                      {
                        gridRow: i + 2,
                        "--schedule-start": `${(withinHour * 100) / SECONDS_PER_HOUR}%`,
                      } as CSSProperties
                    }
                  >
                    <time id={timeId} dateTime={time}>
                      {time}
                    </time>
                    {appointments.map((appointment) => (
                      <div
                        key={appointment.appointment_id}
                        className="reception-schedule-entry"
                      >
                        <Link to={ROUTES.appointment(appointment.appointment_id)}>
                          {"patient_number" in appointment && (
                            <>
                              <strong>{appointment.patient_display_name}</strong>
                              {appointment.patient_number !== null && (
                                <span>{appointment.patient_number}</span>
                              )}
                            </>
                          )}
                          <span>{appointment.appointment_id}</span>
                        </Link>
                        <span className="reception-schedule-status">
                          {t(`managerAppointments.status.${appointment.status}`, {
                            defaultValue: appointment.status,
                          })}
                        </span>
                      </div>
                    ))}
                  </div>
                );
              })}
            </div>
          </li>
        );
      })}
    </ol>
  );
}
