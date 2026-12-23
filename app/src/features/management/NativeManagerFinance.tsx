import { type FormEvent, type MouseEvent, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link, useLocation, useSearchParams } from "react-router-dom";
import { ROUTES } from "../../app/routes";
import { useSession } from "../../app/SessionProvider";
import { Button, Card } from "../../design/components";
import { formatDate, formatDateTime } from "../../i18n/format";
import { useLocale } from "../../i18n/LocaleProvider";
import {
  type FinanceBuckets,
  type FinanceRange,
  type FinanceReport,
  financePeriodKeys,
  publishFinance,
  readFinancePreview,
  readFinanceReport,
  shiftFinanceDate,
  validFinanceRange,
} from "../../transport/native/manager-finance";
import { useNativeManagerAuthority } from "./NativeManagerAppointments";
import "./native-manager-finance.css";

const metrics = ["invoiced", "received", "outstanding"] as const;
const transferMode = "Wire Transfer";
type Metric = typeof metrics[number];
type Selection = { metric: Metric; channel?: number; day?: string };
const periods = ["today", "yesterday", "week", "month", "custom"] as const;
type Period = typeof periods[number];
const [periodKey, startKey, endKey] = financePeriodKeys;
type PeriodChoice = { period: Period; range?: FinanceRange };
type ReturnFocus = { key: string; authority: string; id: string; top: number };
let returnFocus: ReturnFocus | undefined;

function readChoice(params: URLSearchParams): PeriodChoice | null {
  if (financePeriodKeys.some((key) => params.getAll(key).length > 1)) return null;
  const period = periods.find((name) => name === (params.get(periodKey) ?? "today"));
  const start = params.get(startKey);
  const end = params.get(endKey);
  if (!period) return null;
  if (start === null && end === null && period === "today") return { period };
  return start && end && validFinanceRange({ start, end }) ? { period, range: { start, end } } : null;
}

function financeParams({ period, range }: PeriodChoice, params = new URLSearchParams()) {
  for (const key of financePeriodKeys) params.delete(key);
  if (range) {
    params.set(periodKey, period);
    params.set(startKey, range.start);
    params.set(endKey, range.end);
  }
  return params;
}

export function financeOverviewPath(params: URLSearchParams) {
  const choice = readChoice(params);
  const query = choice && financeParams(choice).toString();
  return query ? `${ROUTES.management}?${query}` : ROUTES.management;
}

function detailPath(choice: PeriodChoice, selection: Selection) {
  const query = financeParams(choice, new URLSearchParams({ tab: "finance", metric: selection.metric }));
  if (selection.channel !== undefined) query.set("channel", String(selection.channel));
  if (selection.day) query.set("day", selection.day);
  return `${ROUTES.managementReports}?${query}`;
}

function useFinanceLabels() {
  const { locale } = useLocale();
  const { t } = useTranslation();
  return {
    date: (day: string) => formatDate(day, locale),
    money: (amount: string) => {
      const [integer = "0", decimal = ""] = amount.split(".");
      const grouped = integer.replace(/\B(?=(\d{3})+(?!\d))/g, ",");
      return `${locale === "th" ? "฿" : "THB "}${grouped}.${decimal.padEnd(2, "0")}`;
    },
    published: (time: string) => formatDateTime(
      /(?:Z|[+-]\d\d:\d\d)$/.test(time) ? time : `${time}+07:00`, locale,
    ),
    mode: (mode: string) => {
      // Keep site-defined labels intact. Translate known modes only.
      if (mode === transferMode) return t("managerFinance.mode.bank transfer");
      const known = ["cash", "card", "credit card", "bank transfer"].find((name) => mode.toLowerCase() === name);
      return known ? t(`managerFinance.mode.${known}`) : mode;
    },
  };
}

function DateRange({ range }: { range: FinanceRange }) {
  const labels = useFinanceLabels();
  return <span className="pc-finance__dates">
    <time dateTime={range.start}>{labels.date(range.start)}</time>
    {range.start !== range.end && <> – <time dateTime={range.end}>{labels.date(range.end)}</time></>}
  </span>;
}

function PeriodControls({ choice, today, setChoice, disabled }: {
  choice: PeriodChoice; today?: string; setChoice: (choice: PeriodChoice) => void; disabled?: boolean;
}) {
  const { t } = useTranslation();
  const [custom, setCustom] = useState(choice.period === "custom");
  const start = useRef<HTMLInputElement>(null);
  const end = useRef<HTMLInputElement>(null);
  const [invalid, setInvalid] = useState(false);
  const selected = custom ? "custom" : choice.period;

  function select(value: string) {
    if (value === "custom") {
      setCustom(true);
      return;
    }
    setCustom(false);
    setInvalid(false);
    const period = periods.find((name) => name === value);
    if (!period || !today) return;
    if (period === "today") return setChoice({ period });
    const start = period === "yesterday" ? shiftFinanceDate(today, -1)
      : period === "week" ? shiftFinanceDate(today, -6) : `${today.slice(0, 7)}-01`;
    setChoice({ period, range: { start, end: period === "yesterday" ? start : today } });
  }

  function apply(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const range = { start: start.current?.value ?? "", end: end.current?.value ?? "" };
    if (!validFinanceRange(range, today)) return setInvalid(true);
    setInvalid(false);
    setChoice({ period: "custom", range });
  }

  return <form className="pc-finance__filters" onSubmit={apply}>
    <label>{t("managerFinance.period")}
      <select value={selected} onChange={(event) => select(event.target.value)} disabled={disabled || !today}>
        {periods.map((period) => <option key={period} value={period}>{t(`managerFinance.periods.${period}`)}</option>)}
      </select>
    </label>
    {custom && <>
      <label>{t("managerFinance.start")}
        <input type="date" ref={start} defaultValue={choice.range?.start ?? today} max={today} disabled={disabled || !today} required />
      </label>
      <label>{t("managerFinance.end")}
        <input type="date" ref={end} defaultValue={choice.range?.end ?? today} max={today} disabled={disabled || !today} required />
      </label>
      <Button type="submit" variant="secondary" disabled={disabled || !today}>{t("managerFinance.apply")}</Button>
    </>}
    {invalid && <p className="pc-note" role="alert">{t("managerFinance.invalid")}</p>}
  </form>;
}

function FinanceStatus({ state, action, label = "retry" }: {
  state: string; action?: () => void; label?: "retry" | "reload" | "check" | "reset";
}) {
  const { t } = useTranslation();
  return <div className="pc-finance__notice">
    <p className="pc-note" role="status">{t(`managerFinance.state.${state}`)}</p>
    {action && <Button variant="secondary" onClick={action}>{t(`managerFinance.${label}`)}</Button>}
  </div>;
}

export function NativeManagerFinance({ detail = false }: { detail?: boolean }) {
  const authority = useNativeManagerAuthority();
  const { t } = useTranslation();
  const [params, setParams] = useSearchParams();
  const choice = readChoice(params);
  const location = useLocation();
  // A direct detail reload is read-only; a drill-down must match its pinned publication.
  const revision = typeof location.state?.financeRevision === "string" ? location.state.financeRevision : undefined;
  return <Card title={t("managerFinance.title")}>
    {!authority ? <FinanceStatus state="denied" />
      : !choice ? <FinanceStatus state="invalid" action={() =>
        setParams(financeParams({ period: "today" }, new URLSearchParams(params)), { replace: true })} label="reset" />
      : <FinanceRead key={authority}
          authority={authority} choice={choice} detail={detail} params={params} revision={revision}
          setChoice={(next) => setParams(financeParams(next, new URLSearchParams(params)), { replace: true })}
          resetChannel={() => {
            const next = new URLSearchParams(params);
            next.delete("channel");
            setParams(next, { replace: true });
          }}
        />}
  </Card>;
}

function FinanceRead({ authority, choice, detail, params, revision, setChoice, resetChannel }: {
  authority: string; choice: PeriodChoice; detail: boolean; params: URLSearchParams;
  revision?: string; setChoice: (choice: PeriodChoice) => void; resetChannel: () => void;
}) {
  const { t } = useTranslation();
  const labels = useFinanceLabels();
  const location = useLocation();
  const [attempt, setAttempt] = useState(0);
  const [today, setToday] = useState<string>();
  const [loaded, setLoaded] = useState<{ request: string; result: Awaited<ReturnType<typeof readFinanceReport>> }>();
  const heading = useRef<HTMLHeadingElement>(null);
  const { start, end } = choice.range ?? {};
  const request = JSON.stringify([start, end, detail ? location.key : null, attempt]);
  useEffect(() => {
    const controller = new AbortController();
    void readFinanceReport(start && end ? { start, end } : undefined, controller.signal).then((result) => {
      if (controller.signal.aborted) return;
      if ("today" in result) setToday(result.today);
      setLoaded({ request, result });
    });
    return () => controller.abort();
  }, [start, end, request]);
  const result = loaded?.request === request ? loaded.result : undefined;
  const [accepted, setAccepted] = useState<string>();
  const changed = result?.state === "ready" && !!revision && revision !== result.revision && accepted !== result.revision;
  const report = result?.state === "ready" && !changed ? result : undefined;

  useEffect(() => {
    if (!report) return;
    if (detail) heading.current?.focus();
    else if (returnFocus?.key === location.key && returnFocus.authority === authority) {
      const target = document.getElementById(returnFocus.id);
      if (target) {
        const offset = target.getBoundingClientRect().top - returnFocus.top;
        if (offset) window.scrollBy({ top: offset });
        target.focus({ preventScroll: true });
      }
      returnFocus = undefined;
    }
  }, [authority, detail, location.key, report]);

  const pinned = report && { period: choice.period, range: { start: report.start, end: report.end } };
  function follow(selection: Selection, name: React.ReactNode, id: string, className?: string) {
    if (!report || !pinned) return null;
    function remember(event: MouseEvent<HTMLAnchorElement>) {
      if (detail || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      returnFocus = { key: location.key, authority, id, top: event.currentTarget.getBoundingClientRect().top };
    }
    return <Link id={id} className={className} to={detailPath(pinned, selection)}
      state={{ financeRevision: report.revision }} onClick={remember}>{name}</Link>;
  }
  const range = result && "today" in result ? result : choice.range;
  return <div className="pc-finance">
    <div className="pc-finance__context">
      {!detail && result?.state !== "denied" && <PeriodControls choice={choice} today={today} setChoice={setChoice} />}
      {(range || report) && <p className="pc-finance__stamp">
        {range && <DateRange range={range} />}
        {report && <span>{t("managerFinance.published", { at: labels.published(report.published_at) })}</span>}
      </p>}
    </div>
    {!report ? <FinanceStatus state={changed ? "changed" : result?.state ?? "loading"}
      action={changed || result?.state === "failed" || result?.state === "stale" ? () => {
        if (changed) {
          if (params.has("channel")) resetChannel();
          else { setAccepted(result.revision); setAttempt(attempt + 1); }
        } else if (!today && choice.range) setChoice({ period: "today" });
        else setAttempt(attempt + 1);
      } : undefined}
      label={changed || result?.state === "stale" ? "reload" : !today && choice.range ? "reset" : "retry"} />
      : detail ? <FinanceDetail report={report} params={params} follow={follow} heading={heading} revision={revision} />
      : <FinanceOverview report={report} follow={follow} />}
  </div>;
}

type Follow = (selection: Selection, name: React.ReactNode, id: string, className?: string) => React.ReactNode;

function FinanceOverview({ report, follow }: { report: FinanceReport; follow: Follow }) {
  const { t } = useTranslation();
  const labels = useFinanceLabels();
  const largest = report.days.flatMap((day) => [day.invoiced, day.received]).reduce(
    (max, amount) => Number(amount) > Number(max) ? amount : max, "0",
  );
  return <>
    <ul className="pc-finance__totals">
      {metrics.map((metric) => <li key={metric}>{follow({ metric }, <>
        <span>{t(`managerFinance.metric.${metric}`)}</span>
        <strong>{labels.money(report.totals[metric])}</strong>
      </>, `finance-${metric}`, "pc-finance__total")}</li>)}
    </ul>
    <div className="pc-finance__comparison">
      <div className="pc-finance__group">
        <h3>{t("managerFinance.comparison")}</h3>
        <p className="pc-finance__caption">{t("managerFinance.scale", { amount: labels.money(largest) })}</p>
        <table className="pc-finance__table pc-finance__table--comparison" aria-label={t("managerFinance.comparison")}>
          <colgroup><col className="pc-finance__date-column" /><col /><col /></colgroup>
          <thead><tr>
            <th scope="col">{t("managerFinance.day")}</th>
            {(["invoiced", "received"] as const).map((metric) => <th key={metric} scope="col" className="pc-finance__number">{t(`managerFinance.metric.${metric}`)}</th>)}
          </tr></thead>
          <tbody>{report.days.map((day) => <tr key={day.date}>
            <th scope="row">{follow({ metric: "invoiced", day: day.date }, <time dateTime={day.date}>{labels.date(day.date)}</time>, `finance-day-${day.date}`)}</th>
            {(["invoiced", "received"] as const).map((metric) => <td key={metric} className="pc-finance__number">
              {follow({ metric, day: day.date }, labels.money(day[metric]), `finance-${metric}-${day.date}`)}
              <span className={`pc-finance__bar pc-finance__bar--${metric}`} aria-hidden="true">
                {Number(day[metric]) > 0 && <span style={{ inlineSize: `${100 * Number(day[metric]) / Number(largest)}%` }} />}
              </span>
            </td>)}
          </tr>)}</tbody>
        </table>
      </div>
      <ChannelRows totals={report.totals} follow={follow} />
    </div>
  </>;
}

function ChannelRows({ totals, follow }: { totals: FinanceBuckets; follow: Follow }) {
  const { t } = useTranslation();
  const labels = useFinanceLabels();
  return <div className="pc-finance__group">
    <h3>{t("managerFinance.channels")}</h3>
    {totals.channels.length === 0 ? <p className="pc-finance__caption">{t("managerFinance.noChannels")}</p>
      : <ul className="pc-finance__channels">{totals.channels.map((channel, index) => <li key={channel.mode}>
        {follow({ metric: "received", channel: index }, <>
          <span><strong>{labels.mode(channel.mode)}</strong><small>{t("managerFinance.receipts", { count: channel.count })}</small></span>
          <span className="pc-finance__number">{labels.money(channel.amount)}</span>
        </>, `finance-channel-${index}`, "pc-finance__channel")}
      </li>)}</ul>}
  </div>;
}

function TransferAccounts({ accounts }: { accounts: FinanceBuckets["transfer_accounts"] }) {
  const { t } = useTranslation();
  const heading = t("managerFinance.transferAccounts");
  return <div className="pc-finance__group">
    <h3>{heading}</h3>
    {!accounts ? <p className="pc-finance__caption">{t("managerFinance.transferAccountsUnavailable")}</p>
      : accounts.length === 0 ? <p className="pc-finance__caption">{t("managerFinance.noAccountTransfers")}</p>
      : <FinanceTable heading={heading} first={t("managerFinance.transferAccount")} countLabel={t("managerFinance.count.received")}
          rows={accounts.map((entry) => ({ ...entry, key: entry.label }))} />}
  </div>;
}

function FinanceDetail({ report, params, follow, heading, revision }: {
  report: FinanceReport; params: URLSearchParams; follow: Follow; heading: React.RefObject<HTMLHeadingElement>;
  revision?: string;
}) {
  const { t } = useTranslation();
  const labels = useFinanceLabels();
  const metric = metrics.find((key) => key === (params.get("metric") ?? "received"));
  const channelParam = params.get("channel");
  const channel = channelParam !== null && /^\d{1,5}$/.test(channelParam) ? Number(channelParam) : undefined;
  const mode = channel === undefined ? undefined : report.totals.channels[channel]?.mode;
  const dayParam = params.get("day");
  const day = report.days.find((entry) => entry.date === dayParam);
  if (!metric || (channelParam !== null && (!mode || metric !== "received" || revision !== report.revision)) || (dayParam !== null && !day)) {
    return <FinanceStatus state="invalidSelection" />;
  }
  const values = (row: FinanceBuckets): { amount: string; count: number } => mode
    ? row.channels.find((entry) => entry.mode === mode) ?? { amount: "0.00", count: 0 }
    : { amount: row[metric], count: row[`${metric}_count`] };
  const chosen = values(day ?? report.totals);
  function back(selection: Selection, label: string) {
    return follow(selection, label, "finance-detail-back");
  }
  return <div className="pc-finance__detail">
    {(mode || day) && <p>{back({ metric, ...(day && mode ? { channel } : {}) }, day && mode ? labels.mode(mode) : t(`managerFinance.metric.${metric}`))}</p>}
    <div className="pc-finance__detail-heading">
      <h3 ref={heading} tabIndex={-1}>{day ? labels.date(day.date) : mode ? labels.mode(mode) : t(`managerFinance.metric.${metric}`)}</h3>
      <strong className="pc-finance__number">{labels.money(chosen.amount)}</strong>
    </div>
    {metric === "outstanding" && <p className="pc-finance__caption">{t("managerFinance.asOf")}</p>}
    {metric === "received" && !mode && !day && <ChannelRows totals={report.totals} follow={follow} />}
    {mode === transferMode && <TransferAccounts accounts={(day ?? report.totals).transfer_accounts} />}
    {metric === "invoiced" && <div className="pc-finance__group">
      <h3>{t("managerFinance.categories")}</h3>
      {(day ?? report.totals).categories === null ? <p className="pc-finance__caption">{t("managerFinance.noCategories")}</p>
        : (day ?? report.totals).categories?.length === 0 ? <p className="pc-finance__caption">{t("managerFinance.noCategoryRows")}</p>
        : <FinanceTable heading={t("managerFinance.categories")} first={t("managerFinance.category")} countLabel={t("managerFinance.lines")}
            rows={(day ?? report.totals).categories?.map((entry) => ({ ...entry, key: entry.category, label: t(`managerFinance.categoryNames.${entry.category}`) })) ?? []} />}
    </div>}
    {!day ? <div className="pc-finance__group">
        <h3>{t("managerFinance.daily")}</h3>
        <FinanceTable heading={t("managerFinance.daily")} first={t("managerFinance.day")} countLabel={t(`managerFinance.count.${metric}`)}
          rows={report.days.map((entry) => ({
            ...values(entry), key: entry.date, label: follow({ metric, channel, day: entry.date }, labels.date(entry.date), `finance-detail-${entry.date}`),
          }))} />
      </div>
      : <p className="pc-finance__caption">{t(`managerFinance.count.${metric}`)}: {chosen.count}</p>}
  </div>;
}

function FinanceTable({ heading, first, countLabel, rows }: {
  heading: string; first: string; countLabel: string;
  rows: { key: string; label: React.ReactNode; count: number; amount: string }[];
}) {
  const { t } = useTranslation();
  const labels = useFinanceLabels();
  return <table className="pc-finance__table" aria-label={heading}>
    <thead><tr>
      <th scope="col">{first}</th>
      <th scope="col" className="pc-finance__number">{countLabel}</th>
      <th scope="col" className="pc-finance__number">{t("managerFinance.amount")}</th>
    </tr></thead>
    <tbody>{rows.map((row) => <tr key={row.key}>
      <th scope="row">{row.label}</th>
      <td className="pc-finance__number">{row.count}</td>
      <td className="pc-finance__number">{labels.money(row.amount)}</td>
    </tr>)}</tbody>
  </table>;
}

export function CashierFinancePublication() {
  const { status, session, authGeneration } = useSession();
  const { t } = useTranslation();
  if (status !== "authenticated" || session?.mode !== "live" ||
    session.user.roles.length !== 1 || session.user.roles[0] !== "CAS" ||
    !session.eligibleWorkspaces?.includes("CAS")) return null;
  return <Card title={t("managerFinance.publishTitle")} hint={t("managerFinance.publishHint")}>
    <FinancePublisher key={JSON.stringify([authGeneration, session.sessionEpoch, session.user.id])} />
  </Card>;
}

function FinancePublisher() {
  const { t } = useTranslation();
  const [choice, setChoice] = useState<PeriodChoice>({ period: "today" });
  const [busy, setBusy] = useState(false);
  const [recheck, setRecheck] = useState<"unknown" | "publishStale" | "publishIncomplete">();
  const [attempt, setAttempt] = useState(0);
  const [today, setToday] = useState<string>();
  const [result, setResult] = useState<Awaited<ReturnType<typeof readFinancePreview>>>();
  const pending = useRef<AbortController | null>(null);
  const { start, end } = choice.range ?? {};
  useEffect(() => {
    const controller = new AbortController();
    void readFinancePreview(start && end ? { start, end } : undefined, controller.signal).then((preview) => {
      if (controller.signal.aborted) return;
      if ("today" in preview) setToday(preview.today);
      setResult(preview);
    });
    return () => controller.abort();
  }, [start, end, attempt]);
  useEffect(() => () => pending.current?.abort(), []);

  function check() {
    setRecheck(undefined);
    setResult(undefined);
    setAttempt(attempt + 1);
  }
  async function publish() {
    if (pending.current || !result || !("revision" in result)) return;
    const controller = new AbortController();
    pending.current = controller;
    setBusy(true);
    const next = await publishFinance(result, controller.signal);
    if (controller.signal.aborted) return;
    pending.current = null;
    setBusy(false);
    setRecheck(next.state === "failed" ? "unknown" : next.state === "stale" ? "publishStale"
      : next.state === "incomplete" ? "publishIncomplete" : undefined);
    setResult(next);
    if ("today" in next) setToday(next.today);
  }
  return <div className="pc-finance">
    {result?.state !== "denied" && <PeriodControls choice={choice} today={today} disabled={busy || !!recheck}
      setChoice={(next) => { setChoice(next); check(); }} />}
    {result && "start" in result && <DateRange range={result} />}
    <FinanceStatus state={busy ? "publishing" : recheck ?? (result?.state === "ready" ? "published" : result?.state ?? "loading")}
      action={!busy && (recheck || result?.state === "failed") ? check : undefined} label={recheck ? "check" : "retry"} />
    {!recheck && result && "revision" in result &&
      <div><Button onClick={() => void publish()} disabled={busy}>{t("managerFinance.publish")}</Button></div>}
  </div>;
}
