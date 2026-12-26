import { useId, useLayoutEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router-dom";
import { ROUTES } from "../../app/routes";
import { Button } from "../../design/components";
import { captureClinicRequestContext } from "../../transport/native/frappe";
import type { ReceiptItem } from "../../transport/native/receipt-browse";
import {
  matchesSupplierInvoiceInput,
  previewSupplierInvoice,
  readSupplierInvoice,
  saveSupplierInvoice,
  SupplierInvoiceError,
  type SupplierInvoice,
  type SupplierInvoiceInput,
  type SupplierInvoiceLine,
  type SupplierInvoiceSource,
} from "../../transport/native/supplier-invoices";

type Action = "preview" | "save" | "lookup";
type Problem = "preview" | "lookup" | "denied" | "rejected" | "unknown" | "stillUnknown" | "notFound" | "session";

function matchesInvoice(found: SupplierInvoice | null, reviewed: SupplierInvoiceInput, preview: SupplierInvoice): found is SupplierInvoice {
  if (!found?.name || !found.modified) return false;
  if ("items" in reviewed) return matchesSupplierInvoiceInput(found, reviewed);
  return !("items" in found) && !("items" in preview) && found.uom === preview.uom &&
    (Object.keys(reviewed) as (keyof typeof reviewed)[]).every((key) => found[key] === reviewed[key]);
}

function matchesReceiptItems(invoice: SupplierInvoice, receiptItems?: readonly ReceiptItem[]) {
  if (!("items" in invoice)) return !receiptItems || receiptItems.length === 1;
  return !!receiptItems && receiptItems.length > 1 && invoice.items.length === receiptItems.length &&
    invoice.items.every((line, index) => {
      const item = receiptItems[index];
      return item?.item_code === line.item_code && item.qty === line.qty && item.uom === line.uom;
    });
}

function validDate(value: string) {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value) || value.startsWith("0000")) return false;
  const date = new Date(`${value}T00:00:00.000Z`);
  return Number.isFinite(date.valueOf()) && date.toISOString().slice(0, 10) === value;
}

export function SupplierInvoiceRows({ items, currency }: { items: SupplierInvoiceLine[]; currency: string }) {
  const { t } = useTranslation();
  return <ul className="receipt-lines" aria-label={t("receiptList.items")}>
    {items.map((line) => (
      <li key={line.receipt_item}>
        <dl className="receipt-draft-facts receipt-review-facts">
          {([
            ["item", line.item_code],
            ["quantity", `${line.qty} ${line.uom}`],
            ["rate", `${line.rate} ${currency}`],
          ] as const).map(([label, value]) => (
            <div key={label}><dt>{t(`supplierInvoice.${label}`)}</dt><dd><bdi>{value}</bdi></dd></div>
          ))}
        </dl>
      </li>
    ))}
  </ul>;
}

export function SupplierInvoiceDraft({ source, receiptItems, onLock }: {
  source: SupplierInvoiceSource;
  receiptItems?: readonly ReceiptItem[];
  onLock: (locked: boolean) => void;
}) {
  const { t } = useTranslation();
  const heading = useId();
  const reviewHeading = useRef<HTMLHeadingElement>(null);
  const [isCurrentSession] = useState(() => captureClinicRequestContext());
  const [preview, setPreview] = useState<SupplierInvoice | null>(null);
  const [billNumber, setBillNumber] = useState("");
  const [billDate, setBillDate] = useState("");
  const [review, setReview] = useState<SupplierInvoiceInput | null>(null);
  const [recorded, setRecorded] = useState<SupplierInvoice | null>(null);
  const [stage, setStage] = useState<Action | null>(null);
  const [uncertain, setUncertain] = useState(false);
  const [problem, setProblem] = useState<Problem | null>(null);
  const active = useRef<AbortController | null>(null);
  useLayoutEffect(() => () => active.current?.abort(), []);
  useLayoutEffect(() => { if (review) reviewHeading.current?.focus(); }, [review]);

  const billNo = billNumber.trim();
  const input: SupplierInvoiceInput | null = preview && billNo &&
    !/[\u0000-\u001f\u007f]/.test(billNo) && validDate(billDate) ? {
      ...source, company: preview.company, supplier: preview.supplier, currency: preview.currency,
      grand_total: preview.grand_total, bill_no: billNo, bill_date: billDate,
      ...("items" in preview
        ? { items: preview.items.map((item) => ({ ...item })) }
        : { receipt_item: preview.receipt_item, item_code: preview.item_code, qty: preview.qty, rate: preview.rate }),
    } : null;

  async function run(action: Action) {
    if (active.current || recorded || problem === "session" || (uncertain && action !== "lookup")) return;
    if (!isCurrentSession()) {
      setProblem("session");
      return;
    }
    const reviewed = review ?? input;
    if (action !== "preview" && (!reviewed || !preview || (action === "save" && !review))) return;
    const controller = new AbortController();
    const { signal } = controller;
    const mounted = () => !signal.aborted && active.current === controller;
    const current = () => {
      if (!mounted()) return false;
      if (isCurrentSession()) return true;
      setProblem("session");
      return false;
    };
    active.current = controller;
    setStage(action);
    setProblem(null);
    onLock(true);
    let keepLocked = uncertain;
    try {
      if (action === "preview") {
        const mapped = await previewSupplierInvoice(source, signal);
        if (!current()) return;
        if (mapped.docstatus !== 0 || mapped.name || mapped.receipt !== source.receipt ||
            mapped.receipt_modified !== source.receipt_modified || !matchesReceiptItems(mapped, receiptItems)) {
          setProblem("preview");
          return;
        }
        setPreview(mapped);
      } else if (reviewed && preview) {
        const found = action === "save" ? await saveSupplierInvoice(reviewed) : await readSupplierInvoice(reviewed, signal);
        if (action === "save") keepLocked = true;
        if (!current()) return;
        if (matchesInvoice(found, reviewed, preview) && (action === "lookup" || found.docstatus === 0)) {
          setRecorded(found);
          setReview(null);
          setUncertain(false);
          keepLocked = false;
        } else if (action === "save") {
          setUncertain(true);
          setProblem("unknown");
        } else {
          setProblem(uncertain ? "stillUnknown" : "notFound");
        }
      }
    } catch (error) {
      const kind = error instanceof SupplierInvoiceError ? error.kind : undefined;
      if (action === "save" && kind !== "denied" && kind !== "rejected") keepLocked = true;
      if (!current()) return;
      if (action === "save" && keepLocked) {
        setUncertain(true);
        setProblem("unknown");
      } else {
        setProblem(uncertain ? "stillUnknown" : kind === "denied" || kind === "rejected" ? kind :
          action === "preview" ? "preview" : "lookup");
      }
    } finally {
      if (mounted()) {
        active.current = null;
        setStage(null);
        onLock(keepLocked);
      }
    }
  }

  const submitted = recorded?.docstatus === 1;
  const details = recorded ?? preview;
  const reference = recorded ?? review;
  const rows = reference && "items" in reference ? reference.items : details && "items" in details ? details.items : null;
  const facts = details && [
    ...(recorded ? [[submitted ? "submittedDocument" : "document", recorded.name]] : []),
    ["receipt", details.receipt],
    ...(submitted ? [] : [
      ["supplier", details.supplier],
      ...("items" in details ? [] : [
        ["item", details.item_code],
        ["quantity", details.qty],
        ["uom", details.uom],
        ["rate", details.rate],
      ]),
      ["total", details.grand_total],
      ["currency", details.currency],
    ]),
    ...(reference ? [["billNumber", reference.bill_no], ["billDate", reference.bill_date]] : []),
  ] as const;

  return (
    <section className="pc-stack" aria-labelledby={heading}>
      <h3 id={heading}>{t(submitted ? "supplierInvoice.submittedTitle" : "supplierInvoice.title")}</h3>
      {!submitted && <p className="pc-note">{t("supplierInvoice.draftOnly")}</p>}
      {stage && <p role="status" className="pc-note">{t(`supplierInvoice.working.${stage}`)}</p>}
      {problem && <p role="alert" className="pc-error">{t(`supplierInvoice.problem.${problem}`)}</p>}
      {problem !== "session" && <>
        {recorded && <p role="status" className="pc-note">
          {t(submitted ? "supplierInvoice.submitted" : "supplierInvoice.saved")}
        </p>}
        {!submitted && recorded?.name && <p>
          <Link to={`${ROUTES.pharmacyReceive}?invoice=${encodeURIComponent(recorded.name)}#supplier-settlement`}>
            {t("supplierSettlement.open")}
          </Link>
        </p>}
        {review && <h4 ref={reviewHeading} tabIndex={-1}>{t("supplierInvoice.reviewTitle")}</h4>}
        {facts && <dl className="receipt-draft-facts receipt-review-facts">
          {facts.map(([label, value]) => (
            <div key={label}>
              <dt>{t(`supplierInvoice.${label}`)}</dt>
              <dd><bdi>{value}</bdi></dd>
            </div>
          ))}
        </dl>}
        {!submitted && details && rows && <SupplierInvoiceRows items={rows} currency={details.currency} />}
        {!preview && <div className="ops-form__actions">
          <Button type="button" variant="secondary" disabled={!!stage} onClick={() => void run("preview")}>
            {t("supplierInvoice.preview")}
          </Button>
        </div>}
        {preview && !review && !recorded && <>
          <div className="admin-write-fields">
            <label className="admin-write-field">
              {t("supplierInvoice.billNumber")}
              <input value={billNumber} required maxLength={140} disabled={!!stage}
                onChange={(event) => { setBillNumber(event.target.value); setProblem(null); }}
              />
            </label>
            <label className="admin-write-field">
              {t("supplierInvoice.billDate")}
              <input type="date" value={billDate} required disabled={!!stage}
                onChange={(event) => { setBillDate(event.target.value); setProblem(null); }}
              />
            </label>
          </div>
          <p className="pc-note">{t("supplierInvoice.recoveryHint")}</p>
          <div className="ops-form__actions">
            <Button type="button" disabled={!!stage || !input} onClick={() => {
              if (active.current || !input) return;
              if (!isCurrentSession()) {
                setProblem("session");
                return;
              }
              setProblem(null);
              setReview(input);
            }}>{t("supplierInvoice.review")}</Button>
            <Button type="button" variant="secondary" disabled={!!stage || !input} onClick={() => void run("lookup")}>
              {t("supplierInvoice.lookup")}
            </Button>
          </div>
        </>}
        {review && !recorded && <div className="ops-form__actions">
          {uncertain ? (
            <Button type="button" disabled={!!stage} onClick={() => void run("lookup")}>
              {t("supplierInvoice.lookup")}
            </Button>
          ) : <>
            <Button type="button" variant="secondary" disabled={!!stage} onClick={() => {
              setProblem(null);
              setReview(null);
            }}>{t("supplierInvoice.edit")}</Button>
            <Button type="button" disabled={!!stage} onClick={() => void run("save")}>
              {t("supplierInvoice.confirm")}
            </Button>
          </>}
        </div>}
      </>}
    </section>
  );
}
