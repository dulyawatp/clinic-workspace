import { useId, useLayoutEffect, useRef, useState, useSyncExternalStore } from "react";
import { useTranslation } from "react-i18next";
import { Button, Card } from "../../design/components";
import { captureClinicRequestContext } from "../../transport/native/frappe";
import { sameSupplierInvoiceRows } from "../../transport/native/supplier-invoices";
import {
  paySupplier,
  readSupplierInvoiceDetail,
  readSupplierMethods,
  readSupplierPayment,
  submitSupplierInvoice,
  SupplierSettlementError,
  type SupplierBill,
  type SupplierMethod,
  type SupplierPayment,
  type SupplierPaymentInput,
} from "../../transport/native/supplier-settlement";
import { SupplierInvoiceRows } from "./SupplierInvoiceDraft";

type Review = { kind: "submit"; bill: SupplierBill } | { kind: "payment"; input: SupplierPaymentInput };
type Action = "find" | "methods" | "write" | "recover";
type Problem = "find" | "methods" | "denied" | "rejected" | "unknown" | "stillUnknown" | "session";
type RetainedWrite = {
  scope: string;
  isCurrent: () => boolean;
  bill: SupplierBill;
  review: Review;
  pending: boolean;
};
// Tab memory only. Like the native payment lock, this survives route changes
// but is never sent to browser storage. An abandoned request needs readback.
let retainedWrite: RetainedWrite | null = null;
const writeListeners = new Set<() => void>();
function retainWrite(write: RetainedWrite | null) {
  retainedWrite = write;
  for (const notify of writeListeners) notify();
}
function subscribeToWrite(notify: () => void) {
  writeListeners.add(notify);
  return () => { writeListeners.delete(notify); };
}
function readRetainedWrite(scope: string) {
  return retainedWrite?.scope === scope && retainedWrite.isCurrent() ? retainedWrite : null;
}
const datePattern = /^\d{4}-\d{2}-\d{2}$/;
const validId = (value: string) => value.length > 0 && value.length <= 140 && !/[\u0000-\u001f\u007f]/.test(value);

function confirmsInvoice(found: SupplierBill, reviewed: SupplierBill) {
  return found.docstatus === 1 && !!found.modified && found.modified !== reviewed.modified &&
    found.invoice === reviewed.invoice && found.receipt === reviewed.receipt &&
    found.company === reviewed.company &&
    found.supplier === reviewed.supplier && found.bill_no === reviewed.bill_no &&
    found.bill_date === reviewed.bill_date && found.currency === reviewed.currency && found.grand_total === reviewed.grand_total &&
    ("items" in reviewed
      ? "items" in found && sameSupplierInvoiceRows(found.items, reviewed.items)
      : !("items" in found) && found.receipt_item === reviewed.receipt_item && found.item_code === reviewed.item_code &&
        found.qty === reviewed.qty && found.uom === reviewed.uom && found.rate === reviewed.rate);
}

function confirmsPayment(found: SupplierPayment | null, input: SupplierPaymentInput): found is SupplierPayment {
  return !!found?.payment && !!found.modified && found.invoice === input.invoice &&
    found.method === input.method && found.account === input.account && found.reference === input.reference &&
    found.date === input.date && found.amount === input.amount;
}

export function SupplierSettlement({ scope, handoff }: {
  scope: string;
  handoff: { invoice: string | null; visit: string };
}) {
  const { t } = useTranslation();
  const [isCurrentSession] = useState(() => captureClinicRequestContext());
  const [number, setNumber] = useState("");
  const [openedBill, setBill] = useState<SupplierBill | null>(null);
  const [methods, setMethods] = useState<SupplierMethod[] | null>(null);
  const [method, setMethod] = useState("");
  const [amount, setAmount] = useState("");
  const [date, setDate] = useState("");
  const [reference, setReference] = useState("");
  const [payment, setPayment] = useState<SupplierPayment | null>(null);
  const [plannedReview, setReview] = useState<Review | null>(null);
  const [problem, setProblem] = useState<Problem | null>(null);
  const [stage, setStage] = useState<Action | null>(null);
  const write = useSyncExternalStore(subscribeToWrite, () => readRetainedWrite(scope));
  const review = write?.review ?? plannedReview;
  const bill = review?.kind === "submit" ? review.bill : write?.bill ?? openedBill;
  const active = useRef<AbortController | null>(null);
  const openFromLink = useRef<(invoice: string) => void>();
  const focusReview = useRef<HTMLHeadingElement>(null);
  const panel = useRef<HTMLDivElement>(null);
  const amountHint = useId();

  useLayoutEffect(() => () => {
    active.current?.abort();
    active.current = null;
  }, []);
  useLayoutEffect(() => {
    if (retainedWrite && !readRetainedWrite(scope)) retainWrite(null);
  }, [scope]);
  useLayoutEffect(() => { if (review) focusReview.current?.focus(); }, [review]);

  function resetPayment() {
    setMethods(null);
    setMethod("");
    setAmount("");
    setDate("");
    setReference("");
  }

  const selected = methods?.find((choice) => choice.method === method);
  const outstanding = bill?.outstanding;
  const canPay = bill?.docstatus === 1 && bill.can_pay && typeof outstanding === "number" && outstanding > 0;
  const enteredAmount = Number(amount);
  const validAmount = canPay && Number.isFinite(enteredAmount) && enteredAmount > 0 && enteredAmount <= outstanding;
  const paymentInput: SupplierPaymentInput | null =
    bill && bill.outstanding !== null && selected && validAmount && datePattern.test(date) && validId(reference.trim())
      ? { invoice: bill.invoice, modified: bill.modified, outstanding: bill.outstanding,
          method: selected.method, account: selected.account, amount: enteredAmount, date, reference: reference.trim() }
      : null;

  async function run(action: Action, invoice = number.trim()) {
    const lock = readRetainedWrite(scope);
    if (active.current || (lock && (lock.pending || action !== "recover")) || problem === "session") return;
    if (!isCurrentSession()) {
      setProblem("session");
      return;
    }
    const reviewed = action === "recover" ? lock?.review : plannedReview;
    if (action === "find" && !validId(invoice)) return;
    if (action === "methods" && (!bill || !canPay)) return;
    if ((action === "write" || action === "recover") && (!reviewed || !bill)) return;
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
    if (action === "find") {
      setNumber(invoice);
      setBill(null);
      setReview(null);
      setPayment(null);
      resetPayment();
    }
    const dispatched = action === "write" && reviewed && bill
      ? { scope, isCurrent: isCurrentSession, review: reviewed, bill, pending: true } : null;
    if (dispatched) retainWrite(dispatched);
    try {
      if (action === "find") {
        const found = await readSupplierInvoiceDetail({ invoice }, signal);
        if (current()) {
          if (found.invoice === invoice) setBill(found);
          else setProblem("find");
        }
        return;
      }
      if (action === "methods" && bill) {
        const choices = await readSupplierMethods({ invoice: bill.invoice }, signal);
        if (current()) {
          setPayment(null);
          setMethods(choices);
        }
        return;
      }
      if (reviewed?.kind === "submit") {
        const { invoice: reviewedInvoice, modified } = reviewed.bill;
        const found = action === "write"
          ? await submitSupplierInvoice({ invoice: reviewedInvoice, modified })
          : await readSupplierInvoiceDetail({ invoice: reviewedInvoice }, signal);
        if (!current()) return;
        if (!confirmsInvoice(found, reviewed.bill)) {
          setProblem(action === "write" ? "unknown" : "stillUnknown");
          return;
        }
        setBill(found);
      } else if (reviewed?.kind === "payment") {
        const found = action === "write"
          ? await paySupplier(reviewed.input)
          : await readSupplierPayment(reviewed.input, signal);
        if (!current()) return;
        if (!confirmsPayment(found, reviewed.input)) {
          setProblem(action === "write" ? "unknown" : "stillUnknown");
          return;
        }
        setPayment(found);
        if (bill) setBill({ ...bill, outstanding: found.outstanding, modified: found.modified });
        resetPayment();
      }
      setReview(null);
      if (bill) setNumber(bill.invoice);
      if (retainedWrite === (dispatched ?? lock)) retainWrite(null);
    } catch (error) {
      const kind = error instanceof SupplierSettlementError ? error.kind : undefined;
      const refused = kind === "denied" || kind === "rejected";
      // A definitive refusal resolves this dispatch even if its route is gone.
      if (dispatched && refused && retainedWrite === dispatched) retainWrite(null);
      if (!current()) return;
      if (action === "recover" || (action === "write" && !refused)) {
        setProblem(action === "write" ? "unknown" : "stillUnknown");
        return;
      }
      if (action === "write") {
        setBill(null);
        setReview(null);
        resetPayment();
      }
      setProblem(refused ? kind : action === "methods" ? "methods" : "find");
    } finally {
      if (dispatched && retainedWrite === dispatched) {
        retainWrite(dispatched.isCurrent() ? { ...dispatched, pending: false } : null);
      }
      if (mounted()) {
        active.current = null;
        setStage(null);
      }
    }
  }
  useLayoutEffect(() => {
    openFromLink.current = (invoice) => {
      if (readRetainedWrite(scope) || active.current || problem === "session") return;
      panel.current?.focus();
      void run("find", invoice);
    };
  });
  useLayoutEffect(() => {
    if (handoff.invoice) openFromLink.current?.(handoff.invoice);
  }, [handoff.invoice, handoff.visit]);

  const sourceLocked = !!stage || !!write || problem === "session";
  const visibleStage = stage ?? (write?.pending ? "write" : null);
  const visibleProblem = problem ?? (write && !write.pending && !stage ? "unknown" : null);
  const facts = bill && [
    ["number", bill.invoice],
    ["company", bill.company],
    ["supplier", bill.supplier],
    ["billNumber", bill.bill_no],
    ["billDate", bill.bill_date],
    ["receipt", bill.receipt],
    ...("items" in bill ? [] : [
      ["item", bill.item_code],
      ["quantity", `${bill.qty} ${bill.uom}`],
      ["rate", `${bill.rate} ${bill.currency}`],
    ]),
    ["total", `${bill.grand_total} ${bill.currency}`],
    ...(bill.outstanding === null ? [] : [["outstanding", `${bill.outstanding} ${bill.currency}`]]),
  ];
  const rows = bill && "items" in bill && <SupplierInvoiceRows items={bill.items} currency={bill.currency} />;

  return (
    <Card title={t("supplierSettlement.title")} hint={t("supplierSettlement.hint")}>
      <div className="pc-stack" id="supplier-settlement" tabIndex={-1} ref={panel}>
        <form onSubmit={(event) => { event.preventDefault(); void run("find"); }}>
          <div className="admin-write-fields">
            <label className="admin-write-field">
              {t("supplierSettlement.number")}
              <input value={write?.bill.invoice ?? number} onChange={(event) => setNumber(event.target.value)}
                maxLength={140} required disabled={sourceLocked} />
            </label>
          </div>
          <div className="ops-form__actions">
            <Button type="submit" variant="secondary" disabled={sourceLocked || !validId(number.trim())}>
              {t("supplierSettlement.find")}
            </Button>
          </div>
        </form>
        {visibleStage && <p className="pc-note" role="status">{t(`supplierSettlement.working.${visibleStage}`)}</p>}
        {visibleProblem && <p className="pc-error" role="alert">{t(`supplierSettlement.problem.${visibleProblem}`)}</p>}
        {bill && problem !== "session" && <>
          <h3>{t(bill.docstatus === 0 ? "supplierSettlement.draft" : "supplierSettlement.submitted")}</h3>
          <dl className="receipt-draft-facts receipt-review-facts">
            {facts?.map(([label, value]) => (
              <div key={label}><dt>{t(`supplierSettlement.${label}`)}</dt><dd><bdi>{value}</bdi></dd></div>
            ))}
          </dl>
          {review?.kind !== "submit" && rows}
          {payment && <p role="status" className="pc-note">
            {t("supplierSettlement.paymentRecorded")}: <bdi>{payment.payment}</bdi>
          </p>}

          {!review && bill.docstatus === 0 && bill.can_submit && <div className="ops-form__actions">
            <Button type="button" disabled={!!stage} onClick={() => {
              setProblem(null);
              setReview({
                kind: "submit",
                bill: "items" in bill ? { ...bill, items: bill.items.map((item) => ({ ...item })) } : bill,
              });
            }}>{t("supplierSettlement.reviewSubmit")}</Button>
          </div>}
          {!review && canPay && methods === null && <div className="ops-form__actions">
            <Button type="button" disabled={!!stage} onClick={() => void run("methods")}>
              {t("supplierSettlement.beginPayment")}
            </Button>
          </div>}
          {!review && methods && canPay && (methods.length === 0
            ? <p className="pc-note">{t("supplierSettlement.noMethods")}</p>
            : <>
              <p className="pc-note">{t("supplierSettlement.paymentNote")}</p>
              <div className="admin-write-fields">
                <label className="admin-write-field">
                  {t("supplierSettlement.method")}
                  <select value={method} required disabled={!!stage} onChange={(event) => setMethod(event.target.value)}>
                    <option value="">{t("supplierSettlement.chooseMethod")}</option>
                    {methods.map((choice) => <option key={choice.method} value={choice.method}>{choice.method}</option>)}
                  </select>
                </label>
                {selected && <p className="pc-note">{t("supplierSettlement.account")}: <bdi>{selected.account}</bdi></p>}
                <label className="admin-write-field">
                  {t("supplierSettlement.amount")}
                  <input type="number" min={0} max={bill.outstanding ?? undefined} step="any"
                    value={amount} required disabled={!!stage} aria-invalid={amount !== "" && !validAmount}
                    aria-describedby={amountHint} onChange={(event) => setAmount(event.target.value)} />
                </label>
                <p id={amountHint} className="pc-note">{t("supplierSettlement.amountHint", { currency: bill.currency })}</p>
                <label className="admin-write-field">
                  {t("supplierSettlement.date")}
                  <input type="date" value={date} required disabled={!!stage} onChange={(event) => setDate(event.target.value)} />
                </label>
                <label className="admin-write-field">
                  {t("supplierSettlement.reference")}
                  <input value={reference} maxLength={140} required disabled={!!stage} onChange={(event) => setReference(event.target.value)} />
                </label>
              </div>
              <div className="ops-form__actions">
                <Button type="button" disabled={!!stage || !paymentInput} onClick={() => {
                  if (paymentInput) setReview({ kind: "payment", input: paymentInput });
                }}>{t("supplierSettlement.reviewPayment")}</Button>
              </div>
            </>)}

          {review && <>
            <h4 ref={focusReview} tabIndex={-1}>
              {t(review.kind === "submit" ? "supplierSettlement.reviewSubmit" : "supplierSettlement.reviewPayment")}
            </h4>
            <p className="pc-note">{t(review.kind === "submit" ? "supplierSettlement.submitNote" : "supplierSettlement.paymentNote")}</p>
            {review.kind === "submit" && rows}
            {review.kind === "payment" && <dl className="receipt-draft-facts receipt-review-facts">
              {([
                ["amount", `${review.input.amount} ${bill.currency}`],
                ["method", review.input.method],
                ["account", review.input.account],
                ["date", review.input.date],
                ["reference", review.input.reference],
              ] as const).map(([label, value]) => (
                <div key={label}><dt>{t(`supplierSettlement.${label}`)}</dt><dd><bdi>{value}</bdi></dd></div>
              ))}
            </dl>}
            <div className="ops-form__actions">
              {write
                ? !write.pending && <Button type="button" disabled={!!stage} onClick={() => void run("recover")}>
                  {t(review.kind === "submit" ? "supplierSettlement.checkSubmit" : "supplierSettlement.checkPayment")}
                </Button>
                : <>
                  <Button type="button" variant="secondary" disabled={!!stage} onClick={() => setReview(null)}>
                    {t("supplierSettlement.back")}
                  </Button>
                  <Button type="button" disabled={!!stage} onClick={() => void run("write")}>
                    {t(review.kind === "submit" ? "supplierSettlement.confirmSubmit" : "supplierSettlement.confirmPayment")}
                  </Button>
                </>}
            </div>
          </>}
        </>}
      </div>
    </Card>
  );
}
