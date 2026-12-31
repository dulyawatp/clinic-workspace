import { useId, useLayoutEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Button, Card } from "../../design/components";
import { captureClinicRequestContext } from "../../transport/native/frappe";
import {
  mapPurchaseReceiptFromOrder,
  type PurchaseOrderReceiptSource,
  readNativeProcurementDraft,
  readPurchaseOrderReceiptSource,
} from "../../transport/native/native-procurement-mapping";
import {
  PoReceiptError,
  previewPoReceipt,
  readPoReceipt,
  savePoReceipt,
  submitPoReceipt,
  type PoReceipt,
  type PoReceiptBase,
  type PoReceiptInput,
  type PoReceiptPreview,
} from "../../transport/native/po-receipts";
import { readPurchasePermission } from "../../transport/native/purchase-permission";
import { ReceiptRequestError } from "../../transport/native/receipt-draft";
import { type LotReceipt, readReceiptLotStatus } from "../../transport/native/receipt-lots";
import { NativeReceiptDraft } from "./NativeReceiptDraft";
import { SupplierInvoiceDraft } from "./SupplierInvoiceDraft";

type Stage = "search" | "prepare" | "lookup" | "lotLookup" | "save" | "submit";
type Problem = Stage | "permission" | "denied" | "notFound" | "unknown" | "stillUnknown" | "overReceiptAllowance";
type UnknownWrite = Pick<PoReceipt, "qty" | "warehouse" | "uom"> &
  ({ kind: "save" } | { kind: "submit"; name: string });

function mappedLine(document: Readonly<Record<string, unknown>>, orderId: string, lineId: string) {
  const items: unknown = document.items;
  if (!Array.isArray(items) || items.length !== 1) return null;
  const row: unknown = items[0];
  if (!row || typeof row !== "object" || !("purchase_order" in row) ||
      row.purchase_order !== orderId || !("purchase_order_item" in row) ||
      row.purchase_order_item !== lineId) return null;
  return row as Readonly<Record<string, unknown>>;
}

export function NativePoReceiptReview() {
  const { t } = useTranslation();
  const [input, setInput] = useState("");
  const [source, setSource] = useState<PurchaseOrderReceiptSource | null>(null);
  const [lineId, setLineId] = useState("");
  const [review, setReview] = useState<Readonly<Record<string, unknown>> | null>(null);
  const [preview, setPreview] = useState<PoReceiptPreview | null>(null);
  const [manualLocked, setManualLocked] = useState(false);
  const [deliveryNote, setDeliveryNote] = useState("");
  const [quantity, setQuantity] = useState("");
  const [draftReview, setDraftReview] = useState<PoReceiptInput | null>(null);
  const [receipt, setReceipt] = useState<PoReceipt | null>(null);
  const [recoveredLot, setRecoveredLot] = useState<LotReceipt | null>(null);
  const [reviewPosting, setReviewPosting] = useState(false);
  const [uncertain, setUncertain] = useState<UnknownWrite | null>(null);
  const [stage, setStage] = useState<Stage | null>(null);
  const [problem, setProblem] = useState<Problem | null>(null);
  const active = useRef<AbortController | null>(null);
  const invoiceLock = useRef(false);
  const [invoiceLocked, setInvoiceLocked] = useState(false);
  const quantityHint = useId();

  useLayoutEffect(() => {
    return () => active.current?.abort();
  }, []);

  function resetDetails() {
    setReview(null);
    setPreview(null);
    setDeliveryNote("");
    setQuantity("");
    setDraftReview(null);
    setReceipt(null);
    setRecoveredLot(null);
    setReviewPosting(false);
  }

  function clearReview() {
    active.current?.abort();
    active.current = null;
    resetDetails();
    setStage(null);
    setProblem(null);
  }

  const orderId = input.trim();
  const line = source?.items.find((item) => item.lineId === lineId);
  const base: PoReceiptBase | null = source?.purchaseOrder === orderId && source.company &&
    source.modified && line ? {
      purchase_order: orderId, purchase_order_item: line.lineId, po_modified: source.modified,
      company: source.company, supplier: source.supplier, item_code: line.itemCode,
    } : null;
  const note = deliveryNote.trim();
  const qty = Number(quantity);
  const validNote = !!note && !/[\u0000-\u001f\u007f]/.test(note);
  const validQuantity = !!preview && Number.isFinite(qty) && qty > 0;
  const canReviewDraft = !!base && validNote && validQuantity;
  const canPost = receipt?.docstatus === 0 && receipt.can_submit && !!receipt.name &&
    !!receipt.modified && !!receipt.supplier_delivery_note;
  // Search remains cancellable by editing the query, before any line is selected.
  const manual = preview?.batch_mode === "manual" ? preview : null;
  const lockSource = invoiceLocked || manualLocked || !!uncertain || (!!stage && stage !== "search");

  async function run(action: Stage) {
    if (active.current || invoiceLock.current || manualLocked || !orderId || (uncertain && action !== "lookup")) return;
    if (action === "prepare" && (source?.purchaseOrder !== orderId || !line || receipt || draftReview)) return;
    if ((action === "lookup" || action === "lotLookup") && (!base || !validNote || receipt || recoveredLot)) return;
    if (action === "save" && (!draftReview || !preview || receipt)) return;
    if (action === "submit" && (!base || !canPost || !reviewPosting)) return;
    const controller = new AbortController();
    const { signal } = controller;
    const isCurrent = captureClinicRequestContext();
    const current = () => !signal.aborted && active.current === controller && isCurrent();
    let attempted: UnknownWrite | undefined;
    active.current = controller;
    setProblem(null);
    setStage(action);
    if (action === "search") {
      resetDetails();
      setSource(null);
      setLineId("");
    }

    try {
      if (action === "search") {
        const found = await readPurchaseOrderReceiptSource(orderId, signal);
        if (current()) {
          if (found.purchaseOrder === orderId) setSource(found);
          else setProblem("search");
        }
        return;
      }
      if (action === "lotLookup" && base) {
        const { purchase_order, purchase_order_item, po_modified, company, supplier } = base;
        const found = await readReceiptLotStatus({
          purchase_order, purchase_order_item, po_modified, company, supplier, supplier_delivery_note: note,
        }, signal);
        if (!current()) return;
        if (found) {
          setRecoveredLot(found);
          setPreview(null);
          setDraftReview(null);
          setReview(null);
        } else setProblem("notFound");
        return;
      }
      if (action === "lookup" && base) {
        const found = await readPoReceipt({ ...base, supplier_delivery_note: note }, signal);
        if (!current()) return;
        const confirmsPost = uncertain?.kind !== "submit" ||
          (found?.docstatus === 1 && found.name === uncertain.name);
        const matchesReview = !uncertain || (found?.qty === uncertain.qty &&
          found.warehouse === uncertain.warehouse && found.uom === uncertain.uom);
        if (found && confirmsPost && matchesReview) {
          setReceipt(found);
          setPreview(null);
          setDraftReview(null);
          setUncertain(null);
        } else {
          setProblem(uncertain ? "stillUnknown" : "notFound");
        }
        return;
      }
      if (action === "save" && draftReview && preview) {
        attempted = { kind: "save", qty: draftReview.qty, warehouse: draftReview.warehouse, uom: preview.uom };
        const saved = await savePoReceipt(draftReview);
        if (current()) {
          setReceipt(saved);
          setPreview(null);
          setDraftReview(null);
        }
        return;
      }
      if (action === "submit" && receipt && base && receipt.name && receipt.modified && receipt.supplier_delivery_note) {
        attempted = {
          kind: "submit", name: receipt.name, qty: receipt.qty, warehouse: receipt.warehouse, uom: receipt.uom,
        };
        setReviewPosting(false);
        const posted = await submitPoReceipt({
          ...base, po_modified: receipt.po_modified, name: receipt.name, modified: receipt.modified,
          supplier_delivery_note: receipt.supplier_delivery_note, qty: receipt.qty, warehouse: receipt.warehouse,
        });
        if (current()) setReceipt(posted);
        return;
      }
      setReview(null);
      setPreview(null);
      const allowed = await readPurchasePermission("Purchase Receipt", "create", undefined, signal);
      if (!current()) return;
      if (allowed !== true) {
        setProblem("permission");
        return;
      }
      if (base) {
        const prepared = await previewPoReceipt(base, signal);
        if (current()) setPreview(prepared);
        return;
      }
      const draft = await mapPurchaseReceiptFromOrder(orderId, lineId, signal);
      if (!current()) return;
      const row = mappedLine(readNativeProcurementDraft(draft), orderId, lineId);
      if (row) setReview(row);
      else setProblem("prepare");
    } catch (error) {
      if (!current()) return;
      const kind = error instanceof PoReceiptError || error instanceof ReceiptRequestError ? error.kind : undefined;
      if (attempted) {
        setReceipt(null);
        setDraftReview(null);
        setPreview(null);
        if (kind !== "denied" && kind !== "rejected") {
          setUncertain(attempted);
          setProblem("unknown");
          return;
        }
      }
      setProblem(uncertain ? "stillUnknown" : kind === "denied" ? "denied" :
        action === "submit" && error instanceof PoReceiptError && error.reason === "OVER_RECEIPT_ALLOWANCE"
          ? "overReceiptAllowance" : action);
    } finally {
      if (!signal.aborted && active.current === controller) {
        active.current = null;
        setStage(null);
      }
    }
  }

  const details = manual ? null : receipt ?? (draftReview && preview ? { ...preview, ...draftReview } : preview) ?? review;
  const facts = details && [
    ...(receipt ? [[t("poReceiptReview.receipt"), receipt.name]] : []),
    ...(receipt || draftReview ? [[t("poReceiptReview.deliveryNote"), receipt?.supplier_delivery_note ?? draftReview?.supplier_delivery_note]] : []),
    ...(draftReview && preview ? [[t("poReceiptReview.availableQuantity"), preview.qty]] : []),
    [t(receipt || draftReview ? "poReceiptReview.receivedQuantity" : base ? "poReceiptReview.availableQuantity" : "poReceiptReview.quantity"), details.qty],
    [t("poReceiptReview.uom"), details.uom],
    [t("receiptDraft.warehouse"), details.warehouse],
  ] as const;

  return (
    <Card
      title={t("poReceiptReview.title")}
      hint={t("poReceiptReview.hint")}
    >
      <div className="pc-stack">
        <form onSubmit={(event) => {
          event.preventDefault();
          void run("search");
        }}>
          <div className="admin-write-fields">
            <label className="admin-write-field">
              {t("purchaseActions.order")}
              <input
                value={input}
                maxLength={140}
                required
                disabled={lockSource}
                onChange={(event) => {
                  if (lockSource || invoiceLock.current) return;
                  clearReview();
                  setInput(event.target.value);
                  setSource(null);
                  setLineId("");
                }}
              />
            </label>
          </div>
          <div className="ops-form__actions">
            <Button type="submit" disabled={!!stage || lockSource || !orderId}>
              {t("poReceiptReview.find")}
            </Button>
          </div>
        </form>
        {source && <>
          <p className="pc-note">
            {t("receiptDraft.supplier")}: <bdi>{source.supplier}</bdi>
          </p>
          {source.items.length ? <>
            <div className="admin-write-fields">
              <label className="admin-write-field">
                {t("poReceiptReview.lineField")}
                <select value={lineId} disabled={lockSource} onChange={(event) => {
                  if (lockSource || invoiceLock.current) return;
                  clearReview();
                  setLineId(event.target.value);
                }}>
                  <option value="">{t("poReceiptReview.selectLine")}</option>
                  {source.items.map(({ lineId: nativeId, itemCode, label }, index) => (
                    <option value={nativeId} key={nativeId}>
                      {t("poReceiptReview.line", { number: index + 1, item: itemCode })}{label ? ` · ${label}` : ""}
                    </option>
                  ))}
                </select>
              </label>
            </div>
            {base && !receipt && !manual && !recoveredLot && <div className="admin-write-fields">
              <label className="admin-write-field">
                {t("poReceiptReview.deliveryNote")}
                <input value={deliveryNote} maxLength={140} disabled={!!stage || !!uncertain || !!draftReview}
                  onChange={(event) => {
                    setDeliveryNote(event.target.value);
                    setProblem(null);
                  }}
                />
              </label>
            </div>}
            {!receipt && !recoveredLot && <div className="ops-form__actions">
              {!uncertain && !draftReview && <Button type="button" variant={preview ? "secondary" : "primary"}
                disabled={!!stage || !line || manualLocked} onClick={() => void run("prepare")}>
                {t("poReceiptReview.prepare")}
              </Button>}
              {base && !manual && <Button type="button" variant="secondary" disabled={!!stage || !validNote}
                onClick={() => void run("lookup")}>
                {t("poReceiptReview.lookup")}
              </Button>}
              {base && !manual && !uncertain && <Button type="button" variant="secondary" disabled={!!stage || !validNote}
                onClick={() => void run("lotLookup")}>
                {t("poReceiptReview.manualLookup")}
              </Button>}
            </div>}
          </> : <p className="pc-note">{t("poReceiptReview.empty")}</p>}
        </>}
        {stage && <p role="status" className="pc-note">{t("purchaseActions.working")}</p>}
        {problem && (
          <p role="alert" className="pc-error">
            {t(`poReceiptReview.problem.${problem}`)}
          </p>
        )}
        {facts && <>
          <h3>{t(reviewPosting ? "poReceiptReview.postReview" : receipt
            ? "poReceiptReview.receipt" : draftReview ? "poReceiptReview.draftReview" : "poReceiptReview.results")}</h3>
          {receipt && !stage && <p role="status" className="pc-note">
            {t(receipt.docstatus === 1 ? "poReceiptReview.posted" : "poReceiptReview.saved")}
          </p>}
          <dl className="receipt-draft-facts receipt-review-facts">
            {facts.map(([label, value]) => (
              <div key={label}>
                <dt>{label}</dt>
                <dd><bdi>{(typeof value === "string" && value !== "") || (typeof value === "number" && Number.isFinite(value))
                  ? value : "—"}</bdi></dd>
              </div>
            ))}
          </dl>
        </>}
        {manual && <NativeReceiptDraft poPreview={manual} initialReference={deliveryNote} lockItem={setManualLocked} />}
        {recoveredLot && <NativeReceiptDraft directReview={{
          receipt: recoveredLot, readOnly: true, canPost: false, stockVerified: false, postingDate: recoveredLot.posting_date,
        }} />}
        {preview && !manual && !draftReview && !uncertain && <>
          <p className="pc-note">{t("poReceiptReview.automaticBatch")}</p>
          <div className="admin-write-fields">
            <label className="admin-write-field">
              {t("poReceiptReview.receivedQuantity")}
              <input type="number" step="any" min={0} value={quantity} disabled={!!stage}
                aria-invalid={quantity !== "" && !validQuantity}
                aria-describedby={quantityHint}
                onChange={(event) => setQuantity(event.target.value)}
              />
            </label>
            <p id={quantityHint} className={quantity !== "" && !validQuantity ? "pc-error" : "pc-note"}>
              {t("poReceiptReview.positiveQuantity")} {t("poReceiptReview.quantityCheckedAtPosting")}
            </p>
          </div>
          <div className="ops-form__actions">
            <Button type="button" variant="primary" disabled={!!stage || !canReviewDraft} onClick={() => {
              if (active.current || !canReviewDraft || !base || !preview) return;
              setProblem(null);
              setDraftReview({ ...base, supplier_delivery_note: note, qty, warehouse: preview.warehouse });
            }}>{t("poReceiptReview.reviewDraft")}</Button>
          </div>
        </>}
        {draftReview && <>
          <p className="pc-note">{t("poReceiptReview.quantityCheckedAtPosting")}</p>
          <div className="ops-form__actions">
            <Button type="button" variant="secondary" disabled={!!stage}
              onClick={() => setDraftReview(null)}>{t("poReceiptReview.editDraft")}</Button>
            <Button type="button" variant="primary" disabled={!!stage}
              onClick={() => void run("save")}>{t("poReceiptReview.saveDraft")}</Button>
          </div>
        </>}
        {canPost && !uncertain && <>
          <p className="pc-note">{t(reviewPosting ? "poReceiptReview.postWarning" : "poReceiptReview.automaticBatch")}</p>
          {reviewPosting && <p className="pc-note">{t("poReceiptReview.quantityCheckedAtPosting")}</p>}
          <div className="ops-form__actions">
            {reviewPosting ? <>
              <Button type="button" variant="secondary" disabled={!!stage}
                onClick={() => setReviewPosting(false)}>{t("poReceiptReview.backToDraft")}</Button>
              <Button type="button" variant="primary" disabled={!!stage}
                onClick={() => void run("submit")}>{t("poReceiptReview.confirmPost")}</Button>
            </> : <Button type="button" variant="primary" disabled={!!stage || !base}
              onClick={() => setReviewPosting(true)}>{t("poReceiptReview.reviewPosting")}</Button>}
          </div>
        </>}
        {receipt?.docstatus === 1 && receipt.name && receipt.modified && (
          <SupplierInvoiceDraft key={JSON.stringify([receipt.name, receipt.modified])}
            source={{ receipt: receipt.name, receipt_modified: receipt.modified }}
            onLock={(locked) => {
              invoiceLock.current = locked;
              setInvoiceLocked(locked);
            }}
          />
        )}
        {!manual && !receipt && !recoveredLot && !uncertain && (!base || !!preview) &&
          <p className="pc-note">{t("poReceiptReview.notSaved")}</p>}
      </div>
    </Card>
  );
}
