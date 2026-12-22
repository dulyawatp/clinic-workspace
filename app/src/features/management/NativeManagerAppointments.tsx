import { useCallback, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link, useSearchParams } from "react-router-dom";
import { ROUTES } from "../../app/routes";
import { useSession } from "../../app/SessionProvider";
import { Button, Card, DataTable } from "../../design/components";
import { formatDate } from "../../i18n/format";
import { useLocale } from "../../i18n/LocaleProvider";
import {
  isManagerAppointmentDate,
  type ManagerAppointmentFilters,
  type ManagerAppointmentReport,
  managerAppointmentQuery,
  type ManagerAppointmentStatus,
  managerAppointmentStatuses,
  readNativeManagerAppointments,
} from "../../transport/native/manager-appointments";
import { financePeriodKeys } from "../../transport/native/manager-finance";
import { FilterBar, FilterField } from "../operations/ops-ui";
import "./native-manager-appointments.css";

type ResolvedPeriod = { query: string; anchor: string };

function readFilters(params: URLSearchParams): ManagerAppointmentFilters | null {
  const period = params.get("period") ?? "week";
  const anchor = params.get("anchor") ?? undefined;
  const status = params.get("status") ?? undefined;
  if (["period", "anchor", "status"].some((key) => params.getAll(key).length > 1) ||
      (period !== "week" && period !== "month") ||
      (anchor !== undefined && !isManagerAppointmentDate(anchor)) ||
      (status !== undefined && !managerAppointmentStatuses.some((entry) => entry === status))) {
    return null;
  }
  return { period, anchor, status: status as ManagerAppointmentStatus | undefined };
}

export function managementHomeWithFilters(params: URLSearchParams, resolvedAnchor?: string): string {
  const tab = params.get("tab");
  const filters = readFilters(params);
  return (params.size || resolvedAnchor) && (!tab || tab === "appointments") && filters
    ? `${ROUTES.management}?${managerAppointmentQuery({ ...filters, anchor: filters.anchor ?? resolvedAnchor })}`
    : ROUTES.management;
}

export function useNativeManagerAuthority(): string | null {
  const { status, session, authGeneration } = useSession();
  return status === "authenticated" && session?.mode === "live" &&
    session.user.roles.length === 1 && session.user.roles[0] === "MGR" &&
    session.eligibleWorkspaces?.includes("MGR")
    ? JSON.stringify([authGeneration, session.user.id, session.sessionEpoch])
    : null;
}

export function NativeManagerAppointments({ detail = false, onResolvedAnchor }: {
  detail?: boolean;
  onResolvedAnchor?: (anchor: string) => void;
}) {
  const { t } = useTranslation();
  const authority = useNativeManagerAuthority();
  const [params] = useSearchParams();
  const tab = params.get("tab");

  if (!authority || (detail && tab && tab !== "appointments")) {
    return (
      <Card title={t(detail ? "nav.reports" : "surface.MGR-02")}>
        <p className="pc-note">{t("common.unavailable")}</p>
      </Card>
    );
  }

  const filters = readFilters(params);
  const path = detail ? ROUTES.managementReports : ROUTES.management;
  return (
    <>
      <Card title={t("nav.appointments")} hint={t("managerAppointments.scope")}>
        {!filters ? (
          <div className="pc-stack">
            <p className="pc-note" role="alert">{t("managerAppointments.invalidFilters")}</p>
            <div><Link to={path}>{t("managerAppointments.resetFilters")}</Link></div>
          </div>
        ) : (
          <AppointmentScope
            key={authority}
            detail={detail}
            filters={filters}
            onResolvedAnchor={onResolvedAnchor}
          />
        )}
      </Card>
      <Card title={t("managerAppointments.otherReports")} hint={t("managerAppointments.otherReportsHint")}>
        <p className="pc-note">{t("common.unavailable")}</p>
      </Card>
    </>
  );
}

function AppointmentScope({ detail, filters, onResolvedAnchor }: {
  detail: boolean;
  filters: ManagerAppointmentFilters;
  onResolvedAnchor?: (anchor: string) => void;
}) {
  const { t } = useTranslation();
  const [params, setParams] = useSearchParams();
  const [resolved, setResolved] = useState<ResolvedPeriod | null>(null);
  const resolve = useCallback((value: ResolvedPeriod) => {
    setResolved(value);
    onResolvedAnchor?.(value.anchor);
  }, [onResolvedAnchor]);
  const query = managerAppointmentQuery(filters).toString();
  function select(next: ManagerAppointmentFilters) {
    setResolved(null);
    const query = managerAppointmentQuery(next);
    if (!detail) {
      for (const key of financePeriodKeys) {
        const value = params.get(key);
        if (value !== null) query.set(key, value);
      }
    }
    setParams(query, { replace: true });
  }
  const resolvedAnchor = resolved?.query === query ? resolved.anchor : undefined;

  return (
    <div className="pc-stack">
      <FilterBar>
        <FilterField label={t("managerAppointments.period")}>
          <select value={filters.period} onChange={(event) =>
            select({ ...filters, anchor: undefined, period: event.target.value === "month" ? "month" : "week" })
          }>
            <option value="week">{t("managerAppointments.week")}</option>
            <option value="month">{t("managerAppointments.month")}</option>
          </select>
        </FilterField>
        <FilterField label={t("managerAppointments.anchor")}>
          <input type="date" value={filters.anchor ?? ""} onChange={(event) =>
            select({ ...filters, anchor: event.target.value || undefined })
          } />
        </FilterField>
        <FilterField label={t("appointment.status")}>
          <select value={filters.status ?? ""} onChange={(event) =>
            select({
              ...filters,
              anchor: filters.anchor ?? resolvedAnchor,
              status: managerAppointmentStatuses.find((entry) => entry === event.target.value),
            })
          }>
            <option value="">{t("managerAppointments.allStatuses")}</option>
            {managerAppointmentStatuses.map((entry) => (
              <option key={entry} value={entry}>{t(`managerAppointments.status.${entry}`)}</option>
            ))}
          </select>
        </FilterField>
      </FilterBar>
      <AppointmentResults key={query} detail={detail} filters={filters} query={query} onResolved={resolve} />
    </div>
  );
}

function AppointmentResults({ detail, filters, query, onResolved }: {
  detail: boolean;
  filters: ManagerAppointmentFilters;
  query: string;
  onResolved: (value: ResolvedPeriod) => void;
}) {
  const { t } = useTranslation();
  const { locale } = useLocale();
  const [request, setRequest] = useState<{ offset: number; anchor?: string }>({ offset: 0, anchor: filters.anchor });
  const [result, setResult] = useState<{ request: typeof request; data: ManagerAppointmentReport } | null>(null);
  const { period, status } = filters;

  // No shared cache. Workspace/epoch/filter changes remount the results before stale data can render.
  useEffect(() => {
    const controller = new AbortController();
    void readNativeManagerAppointments({ period, status, anchor: request.anchor }, request.offset, controller.signal)
      .then((data) => {
        if (controller.signal.aborted) return;
        if (data.state === "ready") onResolved({ query, anchor: data.report.start });
        setResult({ request, data });
      });
    return () => controller.abort();
  }, [period, status, query, request, onResolved]);

  const current = result?.request === request ? result.data : null;
  if (!current) return <p className="pc-note" role="status">{t("managerAppointments.loading")}</p>;
  if (current.state === "denied") return <p className="pc-note" role="alert">{t("managerAppointments.denied")}</p>;
  if (current.state === "failed") {
    return (
      <>
        <p className="pc-note" role="alert">{t("managerAppointments.failed")}</p>
        <div><Button onClick={() => setRequest({ ...request })}>{t("managerAppointments.retry")}</Button></div>
      </>
    );
  }

  const { report } = current;
  const { rows, offset, limit, filtered_total: filtered, total } = report;
  const anchor = request.anchor ?? report.start;
  const reportLink = (selectedStatus?: ManagerAppointmentStatus) =>
    `${ROUTES.managementReports}?${managerAppointmentQuery({ period, anchor, status: selectedStatus })}`;
  const number = new Intl.NumberFormat(locale).format;
  const summary = status
    ? t("managerAppointments.filteredCount", { shown: number(filtered), total: number(total) })
    : t("managerAppointments.count", { total: number(total) });

  return (
    <>
      <div role="status">
        <p className="pc-note">
          {t("managerAppointments.dateRange", {
            start: formatDate(report.start, locale),
            end: formatDate(report.end, locale),
          })}
        </p>
        <p data-manager-kpi={detail ? undefined : "appointments"}>
          <strong className={detail ? undefined : "pc-kpi__value"}>{summary}</strong>
        </p>
        {filtered === 0 && (
          <p>{t(total > 0 ? "managerAppointments.noMatches" : "managerAppointments.empty")}</p>
        )}
        {detail && offset > 0 && rows.length === 0 && filtered > 0 && (
          <p>{t("managerAppointments.emptyPage")}</p>
        )}
        {detail && rows.length > 0 && (
          <p className="pc-note">{t("managerAppointments.pageRange", {
            first: number(offset + 1), last: number(offset + rows.length), total: number(filtered),
          })}</p>
        )}
      </div>
      {total > 0 && (
        <div>
          <p className="pc-note">{t("managerAppointments.breakdown")}</p>
          <div
            className={detail ? "ops-buckets" : "ops-buckets manager-appointment-buckets"}
            role="group"
            aria-label={t("managerAppointments.breakdown")}
          >
            {report.status_counts.map(({ status: bucketStatus, count }) => {
              const label = t(`managerAppointments.status.${bucketStatus}`);
              return !detail && bucketStatus !== "Other" && count > 0 ? (
                <Link key={bucketStatus} to={reportLink(bucketStatus)}>
                  <span>{label}</span>{" "}<strong>{number(count)}</strong>
                </Link>
              ) : (
                <span key={bucketStatus}>{label}<strong>{number(count)}</strong></span>
              );
            })}
          </div>
        </div>
      )}
      {!detail ? (
        <div>
          <Link className="pc-button pc-button--secondary" to={reportLink(status)}>
            {t("managerAppointments.drilldown")}
          </Link>
        </div>
      ) : (
        <>
          {rows.length > 0 && (
            <DataTable caption={t("managerAppointments.records")} columns={[
              { key: "reference", label: t("managerAppointments.reference") },
              { key: "date", label: t("managerAppointments.date") },
              { key: "status", label: t("appointment.status") },
            ]} rows={rows.map((row) => [
              row.reference, formatDate(row.date, locale), t(`managerAppointments.status.${row.status}`),
            ])} />
          )}
          {(offset > 0 || filtered > limit) && (
            <nav className="ops-filters" aria-label={t("managerAppointments.pages")}>
              <Button disabled={offset === 0} onClick={() => setRequest({ offset: offset - limit, anchor })}>
                {t("managerAppointments.previous")}
              </Button>
              <Button disabled={offset + limit >= filtered} onClick={() => setRequest({ offset: offset + limit, anchor })}>
                {t("managerAppointments.next")}
              </Button>
            </nav>
          )}
        </>
      )}
    </>
  );
}
