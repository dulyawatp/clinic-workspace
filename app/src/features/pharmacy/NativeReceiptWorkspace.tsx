import { type MouseEvent, type ReactNode, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link, useLocation, useNavigate, useSearchParams } from "react-router-dom";
import { Badge, Button, Card } from "../../design/components";
import { ROUTES } from "../../app/routes";
import {
  readReceiptDetail, readReceipts, type ReceiptDetail, type ReceiptFilter, type ReceiptPage, type ReceiptSummary,
} from "../../transport/native/receipt-browse";
import { NativeReceiptDraft } from "./NativeReceiptDraft";
import { NativeReceiptItems } from "./NativeReceiptItems";
import "./receipt-items.css";

const receipts = ROUTES.pharmacyReceive;
const filters = ["all", "draft", "posted"] as const;
type ListSelection = { status: ReceiptFilter; query: string; offsets: number[] };
type Read<T> = "loading" | "unavailable" | T;

function warehouseLabel(warehouse: ReceiptSummary["warehouse"], multiple: string) {
  return warehouse?.kind === "single" ? warehouse.name : warehouse ? multiple : null;
}

function dateValue(date: string | null) {
  return date && <time dateTime={date}>{date.split("-").reverse().join("/")}</time>;
}

function amountValue(row: ReceiptSummary, locale: string) {
  return row.currency && row.grand_total !== null
    ? `${row.currency} ${row.grand_total.toLocaleString(locale, { maximumSignificantDigits: 21 })}`
    : null;
}

export function NativeReceiptWorkspace() {
  const { t } = useTranslation();
  const [params] = useSearchParams();
  const receiptName = params.get("receipt");
  const entering = params.get("view") === "new";
  const { key, state } = useLocation();
  const navigate = useNavigate();
  const [input, setInput] = useState("");
  const [selection, setSelection] = useState<ListSelection>({ status: "all", query: "", offsets: [0] });
  const returnFocus = useRef<{ origin: string; row?: string }>();

  function goBack(event: MouseEvent<HTMLAnchorElement>) {
    if (state?.receiptsOrigin !== returnFocus.current?.origin || !returnFocus.current ||
        event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    void navigate(-1);
  }

  const back = <div><Link to={receipts} replace onClick={goBack}>{t("receiptList.back")}</Link></div>;
  if (receiptName !== null) return <>
    {back}
    <ReceiptDetailView key={receiptName} name={receiptName} />
  </>;
  if (entering) return <>
    {back}
    <NativeReceiptItems focusEntry />
  </>;

  function remember(row?: string) {
    returnFocus.current = { origin: key, row };
  }

  return <ReceiptList
    input={input} setInput={setInput} selection={selection} setSelection={setSelection}
    origin={key} remember={remember} focusRow={returnFocus.current?.origin === key ? returnFocus.current : undefined}
  />;
}

function ReceiptList({ input, setInput, selection, setSelection, origin, remember, focusRow }: {
  input: string; setInput: (value: string) => void;
  selection: ListSelection; setSelection: (value: ListSelection) => void;
  origin: string; remember: (row?: string) => void;
  focusRow?: { row?: string };
}) {
  const { t, i18n } = useTranslation();
  const copy = (key: string) => t(`receiptList.${key}`);
  const [response, setResponse] = useState<{ selection: ListSelection; result: Read<ReceiptPage> }>();
  const heading = useRef<HTMLHeadingElement>(null);
  const newReceipt = useRef<HTMLAnchorElement>(null);
  const rowLinks = useRef(new Map<string, HTMLAnchorElement>());
  const restoredFocus = useRef(false);
  const { status, query, offsets } = selection;
  const offset = offsets[offsets.length - 1] ?? 0;
  const result = response?.selection === selection ? response.result : "loading";
  const rows = typeof result === "object" ? result.rows : [];
  const next = typeof result === "object" ? result.next_offset : null;

  useEffect(() => {
    const controller = new AbortController();
    void readReceipts({ status, query, offset }, controller.signal).then((result) => {
      if (!controller.signal.aborted) setResponse({ selection, result });
    }).catch(() => {
      if (!controller.signal.aborted) setResponse({ selection, result: "unavailable" });
    });
    return () => controller.abort();
  }, [selection, status, query, offset]);

  useEffect(() => {
    if (!focusRow || restoredFocus.current || result === "loading") return;
    const target = focusRow.row ? rowLinks.current.get(focusRow.row) : newReceipt.current;
    (target ?? heading.current)?.focus();
    restoredFocus.current = true;
  }, [focusRow, result]);

  return <Card>
    <div className="receipt-list">
      <div className="receipt-list__heading">
        <h2 tabIndex={-1} ref={heading}>{copy("title")}</h2>
        <Link ref={newReceipt} className="pc-button pc-button--primary" to={`${receipts}?view=new`}
          state={{ receiptsOrigin: origin }} onClick={() => remember()}>{copy("new")}</Link>
      </div>
      <div className="receipt-list__tools">
        <div className="receipt-list__filters" role="group" aria-label={copy("filter")}>
          {filters.map((filter) => <Button key={filter} aria-pressed={filter === status}
            onClick={() => { if (filter !== status) setSelection({ ...selection, status: filter, offsets: [0] }); }}>
            {copy(filter)}
          </Button>)}
        </div>
        <form role="search" aria-label={copy("title")} className="receipt-item-search" onSubmit={(event) => {
          event.preventDefault();
          setSelection({ status, query: input.trim(), offsets: [0] });
        }}>
          <label className="pc-field">
            <span className="pc-field__label">{copy("search")}</span>
            <input type="search" value={input} maxLength={140} onChange={(event) => setInput(event.target.value)} />
          </label>
          <div><Button type="submit">{t("action.search")}</Button></div>
        </form>
      </div>

      {result === "loading" ? <p role="status" className="receipt-list__message">{copy("loading")}</p> :
        result === "unavailable" ? <div className="receipt-list__message pc-stack">
          <p role="alert">{copy("unavailable")}</p>
          <div><Button onClick={() => setSelection({ ...selection })}>{t("action.retry")}</Button></div>
        </div> : rows.length === 0 ? <p role="status" className="receipt-list__message">
          {copy(next !== null || (query && offset > 0) ? "emptyPage" : query ? "noMatch" : offset ? "endEmpty" : "empty")}
        </p> : <ul className="receipt-list__rows" aria-label={copy("title")}>
          {rows.map((row) => <li className="receipt-list__row" key={row.name}>
            <div className="receipt-list__identity">
              <Link ref={(element) => {
                if (element) rowLinks.current.set(row.name, element);
                else rowLinks.current.delete(row.name);
              }} to={`${receipts}?${new URLSearchParams({ receipt: row.name })}`} state={{ receiptsOrigin: origin }}
                onClick={() => remember(row.name)}><bdi>{row.name}</bdi></Link>
              <span>{row.supplier ? <bdi>{row.supplier}</bdi> : copy("hidden")}</span>
            </div>
            <div className="receipt-list__status">
              <Badge tone={row.docstatus === 1 ? "success" : "neutral"}>{copy(row.docstatus === 1 ? "posted" : "draftRow")}</Badge>
            </div>
            <dl className="receipt-list__metadata">
              <div>
                <dt>{t("receiptDraft.warehouse")}</dt>
                <dd><bdi>{warehouseLabel(row.warehouse, copy("multiple")) ?? copy("hidden")}</bdi></dd>
              </div>
              <div><dt>{copy("postingDate")}</dt><dd>{dateValue(row.posting_date) ?? copy("hidden")}</dd></div>
            </dl>
            <dl className="receipt-list__amount"><div>
              <dt>{copy("total")}</dt><dd><bdi>{amountValue(row, i18n.language) ?? copy("hidden")}</bdi></dd>
            </div></dl>
          </li>)}
        </ul>}

      {(offset > 0 || next !== null) && <nav className="receipt-list__pagination" aria-label={copy("pagination")}>
        <Button disabled={offset === 0 || result === "loading"}
          onClick={() => setSelection({ ...selection, offsets: offsets.slice(0, -1) })}>{t("inventoryRead.previous")}</Button>
        <span role="status">{t("inventoryRead.page", { page: offsets.length })}</span>
        <Button disabled={next === null}
          onClick={() => { if (next !== null) setSelection({ ...selection, offsets: [...offsets, next] }); }}>{t("action.next")}</Button>
      </nav>}
    </div>
  </Card>;
}

function ReceiptDetailView({ name }: { name: string }) {
  const { t, i18n } = useTranslation();
  const [result, setResult] = useState<Read<ReceiptDetail>>("loading");
  const [revision, setRevision] = useState(0);
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    const controller = new AbortController();
    void readReceiptDetail(name, controller.signal).then((detail) => {
      if (!controller.signal.aborted) setResult(detail);
    }).catch(() => {
      if (!controller.signal.aborted) setResult("unavailable");
    });
    return () => controller.abort();
  }, [name, revision]);
  useEffect(() => {
    if (result === "unavailable" || (typeof result === "object" && !result.review)) heading.current?.focus();
  }, [result]);

  function retry() {
    setResult("loading");
    setRevision((value) => value + 1);
  }

  if (result === "loading") return <Card><p role="status">{t("receiptList.loadingDetail")}</p></Card>;
  if (result === "unavailable") return <Card><div className="pc-stack">
    <h2 tabIndex={-1} ref={heading}>{t("receiptList.detailTitle")}</h2>
    <p role="alert">{t("receiptList.detailUnavailable")}</p>
    <div><Button onClick={retry}>{t("action.retry")}</Button></div>
  </div></Card>;

  const { summary, review, review_state: state } = result;
  const explanation = state !== "available" ? t(`receiptList.${state}Review`) : undefined;
  if (review) return <NativeReceiptDraft directReview={{
    receipt: review, canPost: state === "available", stockVerified: state === "available" || state === "stale",
    explanation, postingDate: dateValue(summary.posting_date),
  }} />;

  const headings: Array<[string, ReactNode]> = [
    ["receiptList.total", amountValue(summary, i18n.language)],
    ["receiptDraft.warehouse", warehouseLabel(summary.warehouse, t("receiptList.multiple"))],
    ["receiptDraft.receiptId", summary.name], ["receiptDraft.supplier", summary.supplier],
    ["receiptDraft.reference", summary.supplier_delivery_note], ["receiptList.postingDate", dateValue(summary.posting_date)],
  ];
  return <Card><div className="pc-stack">
    <h2 tabIndex={-1} ref={heading}>{t(summary.docstatus === 1 ? "receiptList.postedReview" : "receiptList.draftReadOnly")}</h2>
    <dl className="receipt-draft-facts">
      {headings.map(([label, value]) => <div key={label}><dt>{t(label)}</dt><dd><bdi>{value ?? t("receiptList.hidden")}</bdi></dd></div>)}
    </dl>
    <p className="pc-note">{explanation ?? t("receiptList.unavailableReview")}</p>
  </div></Card>;
}
