import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Button } from "../../design/components";
import { captureClinicRequestContext } from "../../transport/native/frappe";
import {
  createReceiptBatch, deleteReceiptBatch, type ReceiptBatchCreationPolicy, type ReceiptBatchDetail, readReceiptBatch,
  validReceiptBatchIdentifier,
} from "../../transport/native/receipt-batch-master";
import { ReceiptRequestError } from "../../transport/native/receipt-draft";
import { readReceiptLotOptions } from "../../transport/native/receipt-lots";
import { NativeLotRecordDetails } from "./NativeLotRecordDetails";
import type { ReceiptLotChoice } from "./NativeReceiptLots";
import { type ReceiptActor, receiptIntentHash } from "./receipt-write-intent";

type KnownFailure = "linked" | "stale" | "conflict" | "denied" | "rejected";

// Keep only an opaque marker. Unknown writes must not be dispatched again from
// a closed picker, switched item, or reloaded page.
function masterGuardKey(kind: "create" | "delete", actor: ReceiptActor, identity: string[]) {
  return receiptIntentHash([actor, ...identity]).then((hash) => `clinic.receipt.batch.${kind}.${hash}`);
}

async function masterWrite<T>(key: string, current: () => boolean, write: () => Promise<T>):
  Promise<T | KnownFailure | "unknown"> {
  try {
    if (!current()) return "denied";
    if (localStorage.getItem(key) !== null) return "unknown";
    localStorage.setItem(key, "1");
    if (localStorage.getItem(key) !== "1") return "unknown";
  } catch { return "unknown"; }

  let result: T | KnownFailure;
  try {
    result = await write();
  } catch (error) {
    if (!(error instanceof ReceiptRequestError) || error.kind === "unavailable") return "unknown";
    result = error.conflictCode === "STALE_VERSION" ? "stale" :
      error.conflictCode === "OPERATION_CONFLICT" ? "linked" : error.kind;
  }
  if (!current()) return "unknown";
  try { localStorage.removeItem(key); } catch { /* Retain the conservative guard. */ }
  return result;
}

export function ReceiptBatchDetails({ item, lot, actor, onClose }: {
  item: string; lot: string; actor: ReceiptActor; onClose: () => void;
}) {
  const { t } = useTranslation();
  const [detail, setDetail] = useState<{ value: ReceiptBatchDetail; current: () => boolean; guard: string } | "unavailable" | "pending">();
  const [checked, setChecked] = useState<"checking" | "visible" | "unverified">();
  const life = useRef<AbortController>();
  const current = useRef<() => boolean>();
  const [origin, actorId, workspace] = actor;
  useEffect(() => {
    const controller = new AbortController();
    life.current = controller;
    const isCurrent = captureClinicRequestContext();
    current.current = isCurrent;
    void masterGuardKey("delete", [origin, actorId, workspace], [item, lot]).then(async (guard) => {
      if (controller.signal.aborted || !isCurrent()) return;
      if (localStorage.getItem(guard) !== null) { setDetail("pending"); return; }
      const value = await readReceiptBatch(lot, item, controller.signal);
      if (!controller.signal.aborted && isCurrent()) {
        setDetail(localStorage.getItem(guard) !== null ? "pending" : { value, current: isCurrent, guard });
      }
    }).catch(() => { if (!controller.signal.aborted) setDetail("unavailable"); });
    return () => controller.abort();
  }, [item, lot, origin, actorId, workspace]);

  async function checkExact() {
    const signal = life.current?.signal;
    if (!signal || signal.aborted || !current.current?.() || checked === "checking") return;
    setChecked("checking");
    try {
      await readReceiptBatch(lot, item, signal);
      if (!signal.aborted && current.current?.()) setChecked("visible");
    } catch { if (!signal.aborted) setChecked("unverified"); }
  }
  if (detail === "pending") return <section className="receipt-lots__picker" aria-label={t("receiptLots.details")}>
    <h4>{t("receiptLots.details")}</h4>
    <p><bdi>{lot}</bdi>{" · "}<bdi>{item}</bdi></p>
    <p role="status">{t(checked === "checking" ? "common.loading" :
      checked ? `receiptLots.delete_check_${checked}` : "receiptLots.delete_unknown")}</p>
    <div className="pc-row">
      <Button disabled={checked === "checking"} onClick={() => { void checkExact(); }}>{t("receiptLots.checkExact")}</Button>
      <Button variant="ghost" disabled={checked === "checking"} onClick={onClose}>{t("receiptLots.backToReceipt")}</Button>
    </div>
  </section>;
  if (!detail || detail === "unavailable") return <div className="receipt-lots__picker">
    <p role={detail ? "alert" : "status"}>{t(detail ? "receiptLots.detailsUnavailable" : "common.loading")}</p>
    <div><Button onClick={onClose}>{t("action.cancel")}</Button></div>
  </div>;
  const { value, current: isCurrent, guard } = detail;
  return <NativeLotRecordDetails record={{ lot: value.batch.name, itemCode: item, expiry: value.batch.expiry_date }}
    onClose={onClose} deleteRecord={value.can_delete && isCurrent() ? async () => {
      const result = await masterWrite(guard, isCurrent, async () => {
        await deleteReceiptBatch(value);
        return "deleted" as const;
      });
      if (result === "unknown" && !life.current?.signal.aborted) setDetail("pending");
      return result;
    } : undefined} />;
}

export function ReceiptBatchCreate({ item, unit, actor, policy, onCreated, onClose, initialBatchId }: {
  item: string; unit: string; actor: ReceiptActor; policy: ReceiptBatchCreationPolicy;
  onCreated: (choice: ReceiptLotChoice) => boolean; onClose: () => void;
  initialBatchId?: string;
}) {
  const { t } = useTranslation();
  const copy = (key: string) => t(`receiptLots.${key}`);
  const [batchId, setBatchId] = useState(initialBatchId ?? "");
  const fixedId = initialBatchId !== undefined;
  const [guardReady, setGuardReady] = useState(!fixedId);
  const [expiry, setExpiry] = useState("");
  const [manufacture, setManufacture] = useState("");
  const [feedback, setFeedback] = useState<"busy" | "unknown" | "denied" | "rejected" | "expiryMismatch" |
    "alreadyExists" | "failed" | "conflict" | "assigned" | "checkFailed" | "createdUnavailable">();
  const [checking, setChecking] = useState(false);
  const [found, setFound] = useState<ReceiptLotChoice>();
  const submitting = useRef(false);
  const life = useRef<AbortController>();
  const formTitle = useRef<HTMLHeadingElement>(null);
  const notice = useRef<HTMLParagraphElement>(null);
  const [origin, actorId, workspace] = actor;
  useEffect(() => {
    const controller = new AbortController();
    life.current = controller;
    return () => controller.abort();
  }, [item]);
  useEffect(() => {
    if (initialBatchId === undefined) return;
    let active = true;
    void masterGuardKey("create", [origin, actorId, workspace], [item, initialBatchId.toUpperCase()]).then((guard) => {
      if (active && localStorage.getItem(guard) !== null) setFeedback("unknown");
    }).catch(() => {
      if (active) setFeedback("unknown");
    }).finally(() => {
      if (active) setGuardReady(true);
    });
    return () => { active = false; };
  }, [initialBatchId, item, origin, actorId, workspace]);
  useEffect(() => { formTitle.current?.focus(); }, []);
  useEffect(() => { if (feedback && feedback !== "busy") notice.current?.focus(); }, [feedback]);

  const needsCheck = feedback === "unknown" || feedback === "alreadyExists" || feedback === "conflict" ||
    feedback === "checkFailed" || feedback === "createdUnavailable";
  const frozen = feedback === "busy" || needsCheck || checking;
  const ready = guardReady && policy.current() && !frozen && feedback !== "denied" && feedback !== "assigned" &&
    !(fixedId && (feedback === "expiryMismatch" || feedback === "failed")) &&
    !!batchId.trim() && (!policy.expiryRequired || !!expiry);

  async function selectable(typed: string, expected: string | null, signal: AbortSignal) {
    try {
      const { lots, may_have_more } = await readReceiptLotOptions(item, unit, typed, signal, true);
      return (!fixedId || !may_have_more) && !!lots[0] &&
        (!expected || !lots[0].expiry_date || lots[0].expiry_date === expected);
    } catch { return false; }
  }

  async function add() {
    const signal = life.current?.signal;
    if (!ready || !signal || signal.aborted || submitting.current) return;
    const typed = batchId.trim();
    if (!validReceiptBatchIdentifier(typed) || !validReceiptBatchIdentifier(item)) {
      setFeedback("rejected");
      return;
    }
    submitting.current = true;
    setFeedback("busy");
    try {
      const itemCurrent = () => policy.current() && !signal.aborted;
      const matches = await readReceiptLotOptions(item, unit, typed, signal, true);
      if (!itemCurrent()) return;
      if (fixedId && matches.may_have_more) { setFeedback("failed"); return; }
      const existing = matches.lots[0];
      if (existing) {
        setFeedback(expiry && existing.expiry_date && existing.expiry_date !== expiry ? "expiryMismatch" : "alreadyExists");
        return;
      }
      const guard = await masterGuardKey("create", actor, [item, typed.toUpperCase()]);
      const result = await masterWrite(guard, itemCurrent, () =>
        createReceiptBatch({ item, batch_id: typed,
          ...(expiry && { expiry_date: expiry }), ...(manufacture && { manufacturing_date: manufacture }) }));
      if (!itemCurrent()) return;
      if (typeof result === "object") {
        const allowed = await selectable(result.batch.name, result.batch.expiry_date, signal);
        if (!itemCurrent()) return;
        if (!allowed) setFeedback("createdUnavailable");
        else if (!onCreated({ lot: result.batch.name, expiry: result.batch.expiry_date })) setFeedback("assigned");
      }
      else setFeedback(result === "linked" ? "alreadyExists" : result === "stale" ? "conflict" : result);
    } catch {
      if (!signal.aborted) setFeedback("failed");
    } finally { submitting.current = false; }
  }

  async function checkExact() {
    const signal = life.current?.signal;
    if (!needsCheck || !signal || signal.aborted || !policy.current() || submitting.current) return;
    submitting.current = true;
    setChecking(true);
    setFound(undefined);
    try {
      const typed = batchId.trim();
      const { batch } = await readReceiptBatch(typed, item, signal);
      if (signal.aborted || !policy.current()) return;
      if (batch.batch_id !== typed || batch.disabled === true || batch.disabled === 1 ||
          (expiry && batch.expiry_date !== expiry) || (manufacture && batch.manufacturing_date !== manufacture)) {
        setFeedback(expiry && batch.expiry_date && batch.expiry_date !== expiry ? "expiryMismatch" : "checkFailed");
        return;
      }
      const allowed = await selectable(typed, batch.expiry_date, signal);
      if (!signal.aborted && policy.current()) {
        if (allowed) setFound({ lot: batch.name, expiry: batch.expiry_date });
        else setFeedback("checkFailed");
      }
    } catch {
      if (!signal.aborted) setFeedback("checkFailed");
    } finally {
      submitting.current = false;
      if (!signal.aborted) setChecking(false);
    }
  }

  return <div className="receipt-lots__picker">
    <h4 ref={formTitle} tabIndex={-1}>{copy("newLot")}</h4>
         <p className="pc-note">{copy("createScope")}</p>
        <label className="pc-field"><span className="pc-field__label">{copy("identifier")}</span>
          <input value={batchId} onChange={(event) => setBatchId(event.target.value)} maxLength={140}
            required readOnly={fixedId} disabled={frozen} />
        </label>
         {policy.showManufacture && <label className="pc-field"><span className="pc-field__label">{copy("manufacture")}</span>
           <input type="date" value={manufacture} onChange={(event) => setManufacture(event.target.value)} disabled={frozen} />
        </label>}
        {policy.showExpiry && <label className="pc-field"><span className="pc-field__label">{copy("expiry")}</span>
          <input type="date" value={expiry} onChange={(event) => setExpiry(event.target.value)} required={policy.expiryRequired} disabled={frozen} />
        </label>}
        {feedback && <p tabIndex={-1} ref={notice} role={feedback === "busy" ? "status" : "alert"}>
           {copy(feedback === "expiryMismatch" ? feedback : `create_${feedback}`)}
        </p>}
        {checking && <p role="status">{t("common.loading")}</p>}
        {found ? <div className="pc-stack">
          <p role="status">{t("receiptLots.foundExisting", { lot: found.lot })}{" · "}
            {found.expiry ? t("receiptLots.expiryValue", { expiry: found.expiry }) : copy("expiryUnavailable")}</p>
          <div><Button onClick={() => {
            if (!policy.current()) return;
            if (!onCreated(found)) { setFound(undefined); setFeedback("assigned"); }
           }}>{copy("useFound")}</Button></div>
        </div> : needsCheck ?
          <div><Button disabled={checking} onClick={() => { void checkExact(); }}>{copy("checkExact")}</Button></div> :
           <div><Button disabled={!ready} onClick={() => { void add(); }}>
             {copy("createAndUse")}
           </Button></div>}
    <div><Button variant="ghost" disabled={feedback === "busy"} onClick={onClose}>
      {fixedId ? copy("backToSearch") : t("action.cancel")}
    </Button></div>
  </div>;
}
