import { type MouseEvent, type ReactNode, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link, useLocation, useNavigate, useSearchParams } from "react-router-dom";
import { Badge, Button, Card } from "../../design/components";
import { ROUTES } from "../../app/routes";
import { captureClinicRequestContext } from "../../transport/native/frappe";
import {
  readReceiptDetail, readReceipts, type ReceiptDetail, type ReceiptFilter, type ReceiptItem, type ReceiptPage, type ReceiptSummary,
} from "../../transport/native/receipt-browse";
import { type LotReceipt, readReceiptLotStatus, standaloneLotReceipt } from "../../transport/native/receipt-lots";
import { NativeReceiptDraft } from "./NativeReceiptDraft";
import { NativeDeliveryWorkspace } from "./NativeDeliveryWorkspace";
import { SupplierInvoiceDraft } from "./SupplierInvoiceDraft";
import "./receipt-items.css";

const receipts = ROUTES.pharmacyReceive;
const filters = ["all", "draft", "posted"] as const;
type ListSelection = { status: ReceiptFilter; query: string; supplier: string; offsets: number[] };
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

function ItemIdentity({ item, matches = false }: { item: ReceiptItem; matches?: boolean }) {
  const { t } = useTranslation();
  const label = <>
    <bdi>{item.item_name || item.item_code}</bdi>
    {item.item_name && item.item_name !== item.item_code && <>{" "}<bdi className="receipt-line__code">{item.item_code}</bdi></>}
  </>;
  return matches ? <mark className="receipt-line__match">
    {label}{" "}<span className="receipt-line__match-label">{t("receiptList.itemMatch")}</span>
  </mark> : <span className="receipt-line__label">{label}</span>;
}

function ItemLine({ item, matches }: { item: ReceiptItem; matches?: boolean }) {
  const { i18n } = useTranslation();
  const qty = item.qty?.toLocaleString(i18n.language, { maximumSignificantDigits: 21 });
  const quantity = [qty, item.uom].filter(Boolean).join(" ");
  return <li className="receipt-line">
    <ItemIdentity item={item} matches={matches} />
    {quantity && <bdi className="receipt-line__qty">{quantity}</bdi>}
  </li>;
}

export function NativeReceiptWorkspace() {
  const [params] = useSearchParams();
  const receiptName = params.get("receipt");
  const entering = params.get("view") === "new";
  const { key, state } = useLocation();
  const navigate = useNavigate();
  const [input, setInput] = useState({ query: "", supplier: "" });
  const [selection, setSelection] = useState<ListSelection>({ status: "all", query: "", supplier: "", offsets: [0] });
  const returnFocus = useRef<{ origin: string; row?: string; query: string }>();

  function goBack(event: MouseEvent<HTMLAnchorElement>) {
    if (state?.receiptsOrigin !== returnFocus.current?.origin || !returnFocus.current ||
        event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    void navigate(-1);
  }

  const source = returnFocus.current;
  const detailQuery = source && source.origin === state?.receiptsOrigin && source.row === receiptName ? source.query : "";
  if (receiptName !== null) return <ReceiptDetailVisit key={key} name={receiptName} query={detailQuery} onBack={goBack} />;
  if (entering) return <>
    <ReceiptBack onBack={goBack} />
    <NativeDeliveryWorkspace key={key} />
  </>;

  function remember(row?: string) {
    returnFocus.current = { origin: key, row, query: selection.query };
  }

  return <ReceiptList
    input={input} setInput={setInput} selection={selection} setSelection={setSelection}
    origin={key} remember={remember} focusRow={returnFocus.current?.origin === key ? returnFocus.current : undefined}
  />;
}

function ReceiptList({ input, setInput, selection, setSelection, origin, remember, focusRow }: {
  input: { query: string; supplier: string }; setInput: (value: { query: string; supplier: string }) => void;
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
  const { status, query, supplier, offsets } = selection;
  const offset = offsets[offsets.length - 1] ?? 0;
  const searching = Boolean(query || supplier);
  const result = response?.selection === selection ? response.result : "loading";
  const rows = typeof result === "object" ? result.rows : [];
  const next = typeof result === "object" ? result.next_offset : null;

  useEffect(() => {
    const controller = new AbortController();
    void readReceipts({ status, query, offset, ...(supplier ? { supplier } : {}) }, controller.signal).then((result) => {
      if (!controller.signal.aborted) setResponse({ selection, result });
    }).catch(() => {
      if (!controller.signal.aborted) setResponse({ selection, result: "unavailable" });
    });
    return () => controller.abort();
  }, [selection, status, query, supplier, offset]);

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
        <form role="search" aria-label={copy("title")} className="receipt-list__search" onSubmit={(event) => {
          event.preventDefault();
          setSelection({ status, query: input.query.trim(), supplier: input.supplier.trim(), offsets: [0] });
        }}>
          <label className="pc-field">
            <span className="pc-field__label">{copy("search")}</span>
            <input type="search" value={input.query} maxLength={140} aria-describedby="receipt-list-shortcuts"
              onChange={(event) => setInput({ ...input, query: event.target.value })} />
          </label>
          <label className="pc-field">
            <span className="pc-field__label">{t("receiptSupplier.nameOrId")}</span>
            <input type="text" value={input.supplier} maxLength={140}
              onChange={(event) => setInput({ ...input, supplier: event.target.value })} />
          </label>
          <div><Button type="submit">{t("action.search")}</Button></div>
          <p id="receipt-list-shortcuts">{copy("searchShortcuts")}</p>
        </form>
        <div className="receipt-list__filters" role="group" aria-label={copy("filter")}>
          {filters.map((filter) => <Button key={filter} aria-pressed={filter === status}
            onClick={() => { if (filter !== status) setSelection({ ...selection, status: filter, offsets: [0] }); }}>
            {copy(filter)}
          </Button>)}
        </div>
      </div>

      {result === "loading" ? <p role="status" className="receipt-list__message">{copy("loading")}</p> :
        result === "unavailable" ? <div className="receipt-list__message pc-stack">
          <p role="alert">{copy("unavailable")}</p>
          <div><Button onClick={() => setSelection({ ...selection })}>{t("action.retry")}</Button></div>
        </div> : rows.length === 0 ? <p role="status" className="receipt-list__message">
          {copy(next !== null || (searching && offset > 0) ? "emptyPage" : searching ? "noMatch" : offset ? "endEmpty" : "empty")}
        </p> : <ul className="receipt-list__rows" aria-label={copy("title")}>
          {rows.map((row) => <li className="receipt-list__row" key={row.name}>
            <div className="receipt-list__identity">
              <Link ref={(element) => {
                if (element) rowLinks.current.set(row.name, element);
                else rowLinks.current.delete(row.name);
              }} to={`${receipts}?${new URLSearchParams({ receipt: row.name })}`} state={{ receiptsOrigin: origin }}
                 onClick={() => remember(row.name)}>
                <bdi>{row.supplier_name || row.supplier || copy("supplierUnavailable")}</bdi>{" "}
                <bdi className="receipt-list__id">{row.name}</bdi>
              </Link>
              {row.items.length > 0 && <ul className="receipt-lines" aria-label={copy("items")}>
                {row.items.map((item, index) => <ItemLine key={`${item.item_code}-${index}`} item={item} />)}
              </ul>}
            </div>
            <div className="receipt-list__status">
              <Badge tone={row.docstatus === 1 ? "success" : "neutral"}>{copy(row.docstatus === 1 ? "posted" : "draftRow")}</Badge>
            </div>
            <dl className="receipt-list__metadata">
              <div><dt>{t("receiptDraft.reference")}</dt><dd><bdi>{row.supplier_delivery_note ?? copy("hidden")}</bdi></dd></div>
              <div><dt>{copy("postingDate")}</dt><dd>{dateValue(row.posting_date) ?? copy("hidden")}</dd></div>
              <div>
                <dt>{t("receiptDraft.warehouse")}</dt>
                <dd><bdi>{warehouseLabel(row.warehouse, copy("multiple")) ?? copy("hidden")}</bdi></dd>
              </div>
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

function ReceiptBack({ onBack, locked }: { onBack: (event: MouseEvent<HTMLAnchorElement>) => void; locked?: boolean }) {
  const { t } = useTranslation();
  return <div><Link to={receipts} replace onClick={onBack} aria-disabled={locked || undefined}>
    {t("receiptList.back")}
  </Link></div>;
}

function ReceiptDetailVisit({ name, query, onBack }: {
  name: string; query: string; onBack: (event: MouseEvent<HTMLAnchorElement>) => void;
}) {
  const invoiceLock = useRef(false);
  const [invoiceLocked, setInvoiceLocked] = useState(false);
  return <>
    <ReceiptBack locked={invoiceLocked} onBack={(event) => {
      if (invoiceLock.current) event.preventDefault();
      else onBack(event);
    }} />
    <ReceiptDetailView name={name} query={query} invoiceLocked={invoiceLocked}
      onInvoiceLock={(locked) => {
        invoiceLock.current = locked;
        setInvoiceLocked(locked);
      }}
    />
  </>;
}

function ReceiptDetailView({ name, query, invoiceLocked, onInvoiceLock }: {
  name: string; query: string; invoiceLocked: boolean; onInvoiceLock: (locked: boolean) => void;
}) {
  const { t, i18n } = useTranslation();
  const [result, setResult] = useState<Read<ReceiptDetail & { lotReview?: LotReceipt; lotUnavailable?: boolean }>>("loading");
  const [revision, setRevision] = useState(0);
  const [openedDelivery, setOpenedDelivery] = useState<string>();
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    const controller = new AbortController();
    const sessionCurrent = captureClinicRequestContext();
    const current = () => !controller.signal.aborted && sessionCurrent();
    void readReceiptDetail(name, query, controller.signal).then(async (detail) => {
      if (!current()) return;
      if (detail.lot_review_available === true) {
        try {
          const lotReview = await readReceiptLotStatus({ name }, controller.signal);
          if (current()) {
            const item = detail.items.length === 1 ? detail.items[0] : undefined;
            const matches = lotReview && standaloneLotReceipt(lotReview) &&
              lotReview.docstatus === detail.summary.docstatus && item?.item_code === lotReview.item_code &&
              item.qty === lotReview.qty && item.uom === lotReview.stock_uom &&
              (detail.summary.posting_date === null || detail.summary.posting_date === lotReview.posting_date);
            setResult(matches ? { ...detail, lotReview } : { ...detail, lotUnavailable: true });
          }
        } catch {
          if (current()) setResult({ ...detail, lotUnavailable: true });
        }
        return;
      }
      setResult(detail);
    }).catch(() => {
      if (current()) setResult("unavailable");
    });
    return () => controller.abort();
  }, [name, query, revision]);
  useEffect(() => {
    if (result === "unavailable" || (typeof result === "object" && !result.review && !result.lotReview)) heading.current?.focus();
  }, [result]);

  function retry() {
    if (invoiceLocked) return;
    setResult("loading");
    setRevision((value) => value + 1);
  }

  if (result === "loading") return <Card><p role="status">{t("receiptList.loadingDetail")}</p></Card>;
  if (result === "unavailable") return <Card><div className="pc-stack">
    <h2 tabIndex={-1} ref={heading}>{t("receiptList.detailTitle")}</h2>
    <p role="alert">{t("receiptList.detailUnavailable")}</p>
    <div><Button onClick={retry}>{t("action.retry")}</Button></div>
  </div></Card>;

  const { summary, items, review, review_state: state, invoice_source } = result;
  const deliveryAvailable = summary.name === name &&
    "delivery_review_available" in result && result.delivery_review_available === true;
  if (deliveryAvailable && openedDelivery === name) return <NativeDeliveryWorkspace receiptName={name} />;
  const openDelivery = deliveryAvailable && <div>
    <Button disabled={invoiceLocked} onClick={() => setOpenedDelivery(name)}>{t("receiptList.openDelivery")}</Button>
  </div>;
  const explanation = state !== "available" ? t(`receiptList.${state}Review`) : undefined;
  const reviewItem = items.length === 1 && items[0]?.item_code === review?.item_code ? items[0] : undefined;
  const reviewMatches = !review || (reviewItem && reviewItem.qty === review.qty && reviewItem.uom === review.stock_uom);
  const invoiceDraft = invoice_source && !result.lotUnavailable && reviewMatches &&
    <SupplierInvoiceDraft key={JSON.stringify([invoice_source.receipt, invoice_source.receipt_modified])}
      source={invoice_source} receiptItems={items} onLock={onInvoiceLock} />;
  if (result.lotReview) return <>
    <NativeReceiptDraft directReview={{
      receipt: result.lotReview, canPost: result.lotReview.can_submit, stockVerified: false,
      postingDate: dateValue(summary.posting_date),
      itemIdentity: items[0] && <ItemIdentity item={items[0]} matches={items[0].matches_query} />,
      onReload: retry,
      postedInvoiceDraft: invoiceDraft,
    }} />
    {openDelivery}
  </>;
  if (review && !result.lotUnavailable) return <>
    <NativeReceiptDraft directReview={{
      receipt: review, canPost: state === "available", stockVerified: state === "available" || state === "stale",
      explanation, postingDate: dateValue(summary.posting_date),
      itemIdentity: reviewItem && <ItemIdentity item={reviewItem} matches={reviewItem.matches_query} />,
      postedInvoiceDraft: invoiceDraft,
    }} />
    {openDelivery}
  </>;

  const headings: Array<[string, ReactNode]> = [
    ["receiptList.total", amountValue(summary, i18n.language)],
    ["receiptDraft.warehouse", warehouseLabel(summary.warehouse, t("receiptList.multiple"))],
    ["receiptDraft.receiptId", summary.name], ["receiptDraft.supplier", summary.supplier_name || summary.supplier],
    ["receiptDraft.reference", summary.supplier_delivery_note], ["receiptList.postingDate", dateValue(summary.posting_date)],
  ];
  return <Card><div className="pc-stack">
    <h2 tabIndex={-1} ref={heading}>{t(summary.docstatus === 1 ? "receiptList.postedReview" : "receiptList.draftReadOnly")}</h2>
    {openDelivery}
    <dl className="receipt-draft-facts">
      {headings.map(([label, value]) => <div key={label}><dt>{t(label)}</dt><dd><bdi>{value ?? t("receiptList.hidden")}</bdi></dd></div>)}
    </dl>
    {items.length > 0 && <div className="receipt-detail__items">
      <h3>{t("receiptList.items")}</h3>
      <ul className="receipt-lines" aria-label={t("receiptList.items")}>
        {items.map((item, index) => <ItemLine key={`${item.item_code}-${index}`} item={item} matches={item.matches_query} />)}
      </ul>
    </div>}
    {result.lotUnavailable ? <div className="pc-stack">
      <p role="alert" className="pc-note">{t("receiptLots.unavailable")}</p>
      <div><Button onClick={retry}>{t("action.retry")}</Button></div>
    </div> : <p className="pc-note">{explanation ?? t("receiptList.unavailableReview")}</p>}
    {invoiceDraft}
  </div></Card>;
}
