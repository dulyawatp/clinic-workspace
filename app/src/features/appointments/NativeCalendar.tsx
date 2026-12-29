import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useId, useLayoutEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link, useSearchParams } from "react-router-dom";
import { ROUTES } from "../../app/routes";
import { useSession } from "../../app/SessionProvider";
import type { AppError } from "../../domain/errors";
import { isCalendarDate } from "../../transport/native/appointment";
import {
  type AppointmentCalendar,
  type AppointmentCalendarItem,
  type AppointmentCalendarView,
  fetchAppointmentCalendar,
} from "../../transport/native/appointment-calendar";
import { Button } from "../../ui/Button";
import { PageHeader } from "../../ui/PageHeader";
import { StatePanel } from "../../ui/StatePanel";
import "./native-calendar.css";

const VIEWS = ["day", "week", "list"] as const;

function dateOffset(date: string, days: number) {
  const value = new Date(`${date}T00:00:00Z`);
  value.setUTCDate(value.getUTCDate() + days);
  const next = value.toISOString().split("T")[0];
  return isCalendarDate(next) ? next : undefined;
}

interface Option {
  id: string;
  label: string;
}

function filterOptions(items: AppointmentCalendarItem[], locale: string) {
  const doctors = new Map<string, string>();
  const types = new Set<string>();
  for (const item of items) {
    if (item.practitioner)
      doctors.set(item.practitioner.id, item.practitioner.label);
    if (item.appointment_type) types.add(item.appointment_type);
  }
  const counts = new Map<string, number>();
  for (const label of doctors.values())
    counts.set(label, (counts.get(label) ?? 0) + 1);
  return {
    doctors: Array.from(doctors, ([id, name]) => ({
      id,
      label: counts.get(name) === 1 ? name : `${name} — ${id}`,
    })).sort((a, b) => a.label.localeCompare(b.label, locale)),
    types: Array.from(types, (id) => ({ id, label: id })).sort((a, b) =>
      a.label.localeCompare(b.label, locale),
    ),
  };
}

function CalendarFilter({
  field,
  options,
  selected,
  search,
  onSelect,
  onSearch,
  disabled,
}: {
  field: "doctor" | "type";
  options: Option[];
  selected: string;
  search: string;
  onSelect: (value: string) => void;
  onSearch: (value: string) => void;
  disabled: boolean;
}) {
  const { t, i18n } = useTranslation();
  const selectId = useId();
  const searchId = useId();
  const match = search.trim().toLocaleLowerCase(i18n.language);
  const choices = options.filter(
    ({ id, label }) =>
      id === selected || label.toLocaleLowerCase(i18n.language).includes(match),
  );
  return (
    <div className="native-calendar-filter">
      <div>
        <label htmlFor={searchId}>{t(`nativeCalendar.search.${field}`)}</label>
        <input
          id={searchId}
          type="search"
          value={disabled ? "" : search}
          disabled={disabled}
          autoComplete="off"
          onChange={(event) => {
            onSearch(event.target.value);
            onSelect("");
          }}
        />
      </div>
      <div>
        <label htmlFor={selectId}>{t(`appointment.${field}`)}</label>
        <select
          id={selectId}
          value={selected}
          disabled={disabled}
          onChange={(event) => onSelect(event.target.value)}
        >
          <option value="">
            {t(
              field === "doctor"
                ? "appointment.allDoctors"
                : "appointment.allTypes",
            )}
          </option>
          {choices.map(({ id, label }) => (
            <option key={id} value={id}>
              {label}
            </option>
          ))}
        </select>
      </div>
    </div>
  );
}

function CalendarResults({
  data,
  view,
  doctor,
  type,
  locale,
}: {
  data: AppointmentCalendar;
  view: AppointmentCalendarView;
  doctor: string;
  type: string;
  locale: string;
}) {
  const { t } = useTranslation();
  const heading = new Intl.DateTimeFormat(locale, {
    weekday: "short",
    day: "numeric",
    month: "long",
    timeZone: "UTC",
  });
  const items = data.items.filter(
    (item) => view === "list" || item.status !== "Cancelled",
  );
  const groups = new Map<string, AppointmentCalendarItem[]>();
  for (const item of items) {
    if (
      (doctor && item.practitioner?.id !== doctor) ||
      (type && item.appointment_type !== type)
    )
      continue;
    const rows = groups.get(item.appointment_date);
    if (rows) rows.push(item);
    else groups.set(item.appointment_date, [item]);
  }
  const dates =
    view !== "week"
      ? [...groups.keys()].sort()
      : Array.from(
          { length: 7 },
          (_, index) =>
            // Transport already validated the complete inclusive window.
            dateOffset(data.start_date, index) ?? data.end_date,
        );
  return (
    <div>
      {groups.size === 0 && (
        <div role="status">
          <StatePanel
            kind="empty"
            title={t(
              items.length
                ? "nativeCalendar.filteredEmpty"
                : "nativeCalendar.empty",
            )}
          />
        </div>
      )}
      <div className="native-calendar-results" data-view={view}>
        {dates.map((date) => {
          const rows = groups.get(date);
          return (
            <section key={date} className="native-calendar-day">
              <h3>
                <time dateTime={date}>
                  {heading.format(new Date(`${date}T00:00:00Z`))}
                </time>
              </h3>
              {rows ? (
                <ul className="native-calendar-bookings">
                  {rows
                    .sort(
                      (a, b) =>
                        a.appointment_time.localeCompare(b.appointment_time) ||
                        a.appointment_id.localeCompare(b.appointment_id),
                    )
                    .map((item) => (
                      <li key={item.appointment_id}>
                        <Link
                          to={ROUTES.appointment(item.appointment_id)}
                          className="native-calendar-entry"
                          data-cancelled={
                            item.status === "Cancelled" || undefined
                          }
                        >
                          <time dateTime={item.appointment_time}>
                            {item.appointment_time.slice(0, 5)}
                          </time>
                          <div className="native-calendar-identity">
                            {"patient_display_name" in item && (
                              <strong>{item.patient_display_name}</strong>
                            )}
                            <span className="native-calendar-reference">
                              {item.appointment_id}
                              {"patient_number" in item &&
                                item.patient_number &&
                                ` · ${item.patient_number}`}
                            </span>
                          </div>
                          <div className="native-calendar-details">
                            {item.practitioner && (
                              <span>{item.practitioner.label}</span>
                            )}
                            {item.appointment_type && (
                              <span>{item.appointment_type}</span>
                            )}
                          </div>
                          <span className="native-calendar-status">
                            {t(`managerAppointments.status.${item.status}`, {
                              defaultValue: item.status,
                            })}
                          </span>
                        </Link>
                      </li>
                    ))}
                </ul>
              ) : (
                <p className="native-calendar-muted">
                  {t("nativeCalendar.emptyDay")}
                </p>
              )}
            </section>
          );
        })}
      </div>
    </div>
  );
}

export function NativeCalendar({
  workspace,
  canBook,
}: {
  workspace: "REC" | "DOC";
  canBook: boolean;
}) {
  const { t, i18n } = useTranslation();
  const { session, authGeneration, refresh } = useSession();
  const mode = session?.mode;
  const queryClient = useQueryClient();
  const [params, setParams] = useSearchParams();
  const requestedView = params.get("view");
  const view =
    requestedView === "week" || requestedView === "list"
      ? requestedView
      : "day";
  const requestedDate = params.get("date");
  const date = isCalendarDate(requestedDate) ? requestedDate : undefined;
  const [doctor, setDoctor] = useState("");
  const [type, setType] = useState("");
  const [doctorSearch, setDoctorSearch] = useState("");
  const [typeSearch, setTypeSearch] = useState("");
  const queryKey = useMemo(
    () =>
      [
        "live-appointments",
        mode,
        authGeneration,
        "calendar",
        workspace,
        view,
        date,
      ] as const,
    [mode, authGeneration, workspace, view, date],
  );
  const [resumeRead, setResumeRead] = useState<{ key: typeof queryKey }>();
  const resuming = resumeRead?.key === queryKey;
  const query = useQuery<AppointmentCalendar, AppError>({
    queryKey,
    queryFn: ({ signal }) => fetchAppointmentCalendar(view, date, signal),
    retry: false,
    gcTime: 0,
    refetchOnMount: "always",
    refetchOnWindowFocus: false,
  });

  useLayoutEffect(() => {
    let listening = true;
    let lastResume: { type: string; at: number } | undefined;
    function onResume(event: Event) {
      if (document.visibilityState !== "visible") {
        lastResume = undefined;
        return;
      }
      const now = performance.now();
      // Browsers can deliver both signals for one resume, in either order.
      // Coalesce only the paired signal, not a second explicit focus.
      if (
        lastResume &&
        lastResume.type !== event.type &&
        now - lastResume.at < 100
      ) {
        lastResume = undefined;
        return;
      }
      lastResume = { type: event.type, at: now };
      const read = { key: queryKey };
      setResumeRead(read);
      // Reset cancels the previous read and refetches only this active window.
      void queryClient.resetQueries({ queryKey, exact: true }).finally(() => {
        if (listening)
          setResumeRead((current) => (current === read ? undefined : current));
      });
    }
    window.addEventListener("focus", onResume);
    document.addEventListener("visibilitychange", onResume);
    return () => {
      listening = false;
      window.removeEventListener("focus", onResume);
      document.removeEventListener("visibilitychange", onResume);
    };
  }, [queryClient, queryKey]);

  // Withdrawal can unmount this branch without changing authGeneration.
  // Remove the scoped cache before a fast rediscovery mounts a new observer.
  useLayoutEffect(
    () => () => {
      queryClient.removeQueries({
        queryKey: [
          "live-appointments",
          mode,
          authGeneration,
          "calendar",
          workspace,
        ],
      });
    },
    [queryClient, mode, authGeneration, workspace],
  );

  const data =
    !resuming &&
    query.isSuccess &&
    query.fetchStatus === "idle" &&
    query.isFetchedAfterMount
      ? query.data
      : undefined;
  const baseDate = date ?? data?.start_date;
  const previous = baseDate && dateOffset(baseDate, view === "day" ? -1 : -7);
  const next = baseDate && dateOffset(baseDate, view === "day" ? 1 : 7);
  const locale = i18n.resolvedLanguage ?? i18n.language;
  const rangeFormat = new Intl.DateTimeFormat(locale, {
    // Match the civil year in the date input while localizing the month names.
    calendar: "gregory",
    dateStyle: "long",
    timeZone: "UTC",
  });
  const range =
    data &&
    rangeFormat.formatRange(
      new Date(`${data.start_date}T00:00:00Z`),
      new Date(`${data.end_date}T00:00:00Z`),
    );
  const options = filterOptions(data?.items ?? [], locale);
  const selectedDoctor = options.doctors.some(({ id }) => id === doctor)
    ? doctor
    : "";
  const selectedType = options.types.some(({ id }) => id === type) ? type : "";
  // Only a settled read can invalidate a choice. Pending reads expose no
  // values; a withdrawn choice must not return on a later date or refetch.
  if (data && doctor !== selectedDoctor) {
    setDoctor(selectedDoctor);
    setDoctorSearch("");
  }
  if (data && type !== selectedType) {
    setType(selectedType);
    setTypeSearch("");
  }
  const onRetry =
    query.error?.code === "AUTH_EXPIRED"
      ? () => {
          void refresh();
        }
      : query.error?.retryable
        ? () => {
            void query.refetch();
          }
        : undefined;

  function navigate(nextView: AppointmentCalendarView, nextDate?: string) {
    const nextParams = new URLSearchParams();
    if (nextView !== "day") nextParams.set("view", nextView);
    if (nextDate) nextParams.set("date", nextDate);
    if (nextParams.toString() !== params.toString()) setParams(nextParams);
    else if (!nextDate) void query.refetch();
  }

  const bookingHref =
    baseDate && canBook
      ? `${ROUTES.reception}?${new URLSearchParams({ book: "1", date: baseDate })}`
      : undefined;
  return (
    <>
      <PageHeader title={t("appointment.calendar")} />
      <div className="shell-page-body">
        <section
          className="appointment-card native-calendar"
          aria-label={t("appointment.calendar")}
        >
          <div className="native-calendar-toolbar">
            <fieldset className="native-calendar-buttons">
              <legend className="shell-sr-only">{t("appointment.view")}</legend>
              {VIEWS.map((option) => (
                <Button
                  key={option}
                  variant={view === option ? "primary" : "secondary"}
                  aria-pressed={view === option}
                  onClick={() => {
                    if (option !== view) navigate(option, baseDate);
                  }}
                >
                  {t(`appointment.${option}`)}
                </Button>
              ))}
            </fieldset>
            <fieldset className="native-calendar-buttons">
              <legend className="shell-sr-only">
                {t("nativeCalendar.dateNavigation")}
              </legend>
              <Button
                variant="secondary"
                disabled={!previous}
                onClick={() => navigate(view, previous || undefined)}
              >
                {t("nativeCalendar.previous")}
              </Button>
              <Button variant="secondary" onClick={() => navigate(view)}>
                {t("nativeCalendar.today")}
              </Button>
              <Button
                variant="secondary"
                disabled={!next}
                onClick={() => navigate(view, next || undefined)}
              >
                {t("nativeCalendar.next")}
              </Button>
              <label className="native-calendar-date">
                {t("appointment.date")}
                <input
                  type="date"
                  value={baseDate ?? ""}
                  onChange={(event) => {
                    const value = event.target.value;
                    if (!value || isCalendarDate(value))
                      navigate(view, value || undefined);
                  }}
                />
              </label>
            </fieldset>
          </div>
          <div className="native-calendar-summary">
            <div>
              <h2>
                <span role="status">{range ?? t("nativeCalendar.period")}</span>
              </h2>
              {bookingHref && (
                <p className="native-calendar-muted">
                  {t("nativeCalendar.bookingHint")}
                </p>
              )}
            </div>
            {bookingHref && (
              <Link className="pc-button pc-button--primary" to={bookingHref}>
                {t("nativeCalendar.book")}
              </Link>
            )}
          </div>
          <fieldset className="native-calendar-filters">
            <legend className="shell-sr-only">
              {t("nativeCalendar.filters")}
            </legend>
            <CalendarFilter
              field="doctor"
              options={options.doctors}
              selected={selectedDoctor}
              search={doctorSearch}
              onSelect={setDoctor}
              onSearch={setDoctorSearch}
              disabled={!data}
            />
            <CalendarFilter
              field="type"
              options={options.types}
              selected={selectedType}
              search={typeSearch}
              onSelect={setType}
              onSearch={setTypeSearch}
              disabled={!data}
            />
            <Button
              variant="secondary"
              disabled={!doctor && !type && !doctorSearch && !typeSearch}
              onClick={() => {
                setDoctor("");
                setType("");
                setDoctorSearch("");
                setTypeSearch("");
              }}
            >
              {t("nativeCalendar.clearFilters")}
            </Button>
          </fieldset>
          {!resuming && query.isError && !query.isFetching ? (
            onRetry ? (
              <StatePanel
                kind="error"
                title={t("nativeCalendar.unavailable")}
                onRetry={onRetry}
                retryLabel={t("action.retry")}
              />
            ) : (
              <StatePanel
                kind="error"
                title={t("nativeCalendar.unavailable")}
              />
            )
          ) : !data ? (
            <StatePanel kind="loading" title={t("common.loading")} />
          ) : (
            <CalendarResults
              data={data}
              view={view}
              doctor={selectedDoctor}
              type={selectedType}
              locale={locale}
            />
          )}
        </section>
      </div>
    </>
  );
}
