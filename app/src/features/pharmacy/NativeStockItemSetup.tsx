import { type FormEvent, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { useSession } from "../../app/SessionProvider";
import { Button, Drawer } from "../../design/components";
import { captureClinicRequestContext } from "../../transport/native/frappe";
import { readReceiptBatchPolicy, type ReceiptBatchCreationPolicy } from "../../transport/native/receipt-batch-master";
import {
  createStockItem, readStockItemSetupOptions, readStockItemSetupStatus,
  type StockItemInput, type StockItemSnapshot,
} from "../../transport/native/stock-item-setup";
import type { ReceiptLotChoice } from "./NativeReceiptLots";
import { ReceiptBatchCreate } from "./NativeReceiptLotMaster";
import { receiptActor, type ReceiptActor } from "./receipt-write-intent";
import "./stock-item-setup.css";

type SetupAuthority = {
  groups: string[]; units: string[]; actor: ReceiptActor; current: () => boolean;
};
type Feedback = "denied" | "rejected" | "unknown" | "conflict" | "notVerified" | "protected" | "changed";

export function useStockItemSetupAuthority(enabled: boolean): SetupAuthority | undefined {
  const { session, status, authGeneration } = useSession();
  const actor = enabled && status === "authenticated" && session?.user.roles.length === 1 &&
    session.user.roles[0] === "PHA" && session.sessionEpoch ? receiptActor(session) : undefined;
  const scope = actor && JSON.stringify([actor, session?.sessionEpoch, authGeneration]);
  const latest = useRef(scope);
  latest.current = scope;
  const [authority, setAuthority] = useState<SetupAuthority>();
  useEffect(() => {
    if (!scope) return;
    const currentActor = JSON.parse(scope)[0] as ReceiptActor;
    const remoteCurrent = captureClinicRequestContext();
    const controller = new AbortController();
    const current = () => latest.current === scope && remoteCurrent() && !controller.signal.aborted;
    void readStockItemSetupOptions(controller.signal).then((result) => {
      if (!current() || result.state !== "ready" || result.options.can_create !== true ||
          !result.options.item_groups.length || !result.options.uoms.length) return;
      setAuthority({ groups: result.options.item_groups, units: result.options.uoms, actor: currentActor, current });
    }).catch(() => { /* No authorized options means no setup entry. */ });
    return () => controller.abort();
  }, [scope]);
  return authority?.current() ? authority : undefined;
}

// Remember only a per-actor/code marker, not the form contents. Reopening setup
// cannot turn an unresolved write into another create.
function pendingKey(actor: ReceiptActor, code: string) {
  let hash = 0xcbf29ce484222325n;
  for (const char of JSON.stringify([actor, code.toUpperCase()])) {
    hash = BigInt.asUintN(64, (hash ^ BigInt(char.codePointAt(0)!)) * 0x100000001b3n);
  }
  return `clinic.stock-item-setup.pending.${hash.toString(16)}`;
}

function matches(input: StockItemInput, item: StockItemSnapshot) {
  return input.code === item.code && input.name === item.name &&
    input.group === item.group && input.uom === item.uom &&
    input.tracking === item.tracking && input.track_expiry === item.track_expiry;
}

export function NativeStockItemSetup({ authority, close, onVerified, onFindInReceipt }: {
  authority: SetupAuthority; close: () => void; onVerified?: () => void;
  onFindInReceipt?: (item: StockItemSnapshot) => void;
}) {
  const { t } = useTranslation();
  const copy = (key: string, values?: Record<string, string>) => t(`stockItemSetup.${key}`, values);
  const [tracking, setTracking] = useState<StockItemInput["tracking"]>("ordinary");
  const [busy, setBusy] = useState(false);
  const [feedback, setFeedback] = useState<Feedback>();
  const [attempt, setAttempt] = useState<StockItemInput>();
  const [item, setItem] = useState<StockItemSnapshot>();
  const [policy, setPolicy] = useState<ReceiptBatchCreationPolicy>();
  const [batchUnavailable, setBatchUnavailable] = useState(false);
  const [addingBatch, setAddingBatch] = useState(false);
  const [batch, setBatch] = useState<ReceiptLotChoice>();
  const life = useRef<AbortController>();
  const inFlight = useRef(false);
  const notice = useRef<HTMLParagraphElement>(null);
  const addBatch = useRef<HTMLButtonElement>(null);
  const focusBatchTrigger = useRef(false);
  const current = authority.current();
  const message = !current ? "changed" : feedback;
  const needsCheck = !!attempt && (feedback === "unknown" || feedback === "notVerified" || feedback === "conflict");
  useEffect(() => {
    const controller = new AbortController();
    life.current = controller;
    return () => controller.abort();
  }, []);
  useEffect(() => {
    if (message || item) notice.current?.focus();
  }, [message, item]);
  useEffect(() => {
    if (addingBatch || !focusBatchTrigger.current) return;
    focusBatchTrigger.current = false;
    if (batch) notice.current?.focus();
    else addBatch.current?.focus();
  }, [addingBatch, batch]);
  useEffect(() => {
    if (item?.tracking !== "batch") return;
    const controller = new AbortController();
    const current = () => !controller.signal.aborted && authority.current();
    void readReceiptBatchPolicy(item.code, controller.signal).then((value) => {
      if (!current()) return;
      if (value.can_create !== true || !value.has_batch_no || value.naming !== "manual" ||
          value.has_expiry_date == null || value.shelf_life_in_days == null ||
          Boolean(value.has_expiry_date) !== item.track_expiry) {
        setBatchUnavailable(true);
        return;
      }
      setPolicy({ showExpiry: Boolean(value.has_expiry_date),
        expiryRequired: Boolean(value.has_expiry_date) && value.shelf_life_in_days === 0,
        manufactureRequired: value.shelf_life_in_days > 0, current });
    }).catch(() => { if (current()) setBatchUnavailable(true); });
    return () => controller.abort();
  }, [authority, item]);

  function showVerified(result: StockItemSnapshot, key: string) {
    try { localStorage.removeItem(key); } catch { /* Keep unresolved marker on storage failure. */ }
    setFeedback(undefined);
    setItem(result);
    onVerified?.();
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const signal = life.current?.signal;
    if (!authority.current() || !signal || signal.aborted || inFlight.current || item || needsCheck ||
        feedback === "denied" || feedback === "protected") return;
    const fields = new FormData(event.currentTarget);
    const field = (name: string) => String(fields.get(name) ?? "").trim();
    const input: StockItemInput = { code: field("code"), name: field("name"), group: field("group"),
      uom: field("uom"), tracking, track_expiry: tracking === "batch" && fields.has("track_expiry") };
    if (!input.code || !input.name || !authority.groups.includes(input.group) || !authority.units.includes(input.uom)) {
      setFeedback("rejected");
      return;
    }
    const key = pendingKey(authority.actor, input.code);
    setAttempt(input);
    try {
      if (localStorage.getItem(key)) {
        setFeedback("unknown");
        return;
      }
      localStorage.setItem(key, "1");
    } catch {
      setFeedback("protected");
      return;
    }
    inFlight.current = true;
    setBusy(true);
    setFeedback(undefined);
    try {
      const result = await createStockItem(input);
      if (signal.aborted) return;
      if (!authority.current()) { setFeedback("changed"); return; }
      if (result.state === "created" && matches(input, result.item)) {
        showVerified(result.item, key);
      } else if (result.state === "denied" || result.state === "rejected") {
        localStorage.removeItem(key);
        setFeedback(result.state);
      } else setFeedback(result.state === "conflict" ? "conflict" : "unknown");
    } catch {
      if (!signal.aborted) setFeedback("unknown");
    } finally {
      inFlight.current = false;
      if (!signal.aborted) setBusy(false);
    }
  }

  async function check() {
    const signal = life.current?.signal;
    if (!attempt || !signal || signal.aborted || !authority.current() || inFlight.current) return;
    inFlight.current = true;
    setBusy(true);
    try {
      const result = await readStockItemSetupStatus(attempt.code, signal);
      if (signal.aborted) return;
      if (!authority.current()) { setFeedback("changed"); return; }
      if (result.state === "found" && matches(attempt, result.item)) {
        showVerified(result.item, pendingKey(authority.actor, attempt.code));
      } else setFeedback("notVerified");
    } catch {
      if (!signal.aborted) setFeedback("notVerified");
    } finally {
      inFlight.current = false;
      if (!signal.aborted) setBusy(false);
    }
  }

  return <Drawer title={copy("action")} onClose={() => { if (!inFlight.current) close(); }}>
    {addingBatch && item && policy ? <>
      {!current && <p role="alert" className="pc-error">{copy("changed")}</p>}
      <ReceiptBatchCreate item={item.code} unit={item.uom} actor={authority.actor} policy={policy} standalone
        onBusyChange={(value) => { inFlight.current = value; setBusy(value); }}
        onCreated={(choice) => {
          setBatch(choice);
          focusBatchTrigger.current = true;
          setAddingBatch(false);
          return true;
        }}
        onClose={() => { focusBatchTrigger.current = true; setAddingBatch(false); }} />
    </> : item ? <div className="pc-stack stock-item-setup">
      <p ref={notice} tabIndex={-1} role={current ? "status" : "alert"}>
        {current ? batch ? copy("batchVerified", { lot: batch.lot }) : copy("verified", { code: item.code }) : copy("changed")}
      </p>
      <dl className="stock-item-setup__facts">
        <div><dt>{copy("code")}</dt><dd><bdi>{item.code}</bdi></dd></div>
        <div><dt>{copy("name")}</dt><dd>{item.name}</dd></div>
        <div><dt>{copy("uom")}</dt><dd>{item.uom}</dd></div>
        <div><dt>{copy("tracking")}</dt><dd>{copy(item.tracking)}</dd></div>
      </dl>
      <p className="pc-note">{copy("scope")}</p>
      {current && batchUnavailable && <p role="status" className="pc-note">{copy("batchNotAllowed")}</p>}
      <div className="stock-item-setup__actions">
        {current && policy?.current() && <button ref={addBatch} type="button" className="pc-button pc-button--secondary"
          onClick={() => { if (policy.current()) setAddingBatch(true); }}>
          {copy("addBatch")}
        </button>}
        {current && onFindInReceipt && <Button onClick={() => {
          if (authority.current()) onFindInReceipt(item);
        }}>{copy("find")}</Button>}
      </div>
    </div> : <form className="pc-stack stock-item-setup" onSubmit={(event) => { void submit(event); }}>
      <p className="pc-note">{copy("scope")}</p>
      <fieldset className="stock-item-setup__fields" disabled={busy || !current || needsCheck || feedback === "denied" || feedback === "protected"}>
        <label className="pc-field"><span className="pc-field__label">{copy("code")}</span>
          <input name="code" required maxLength={140} />
        </label>
        <label className="pc-field"><span className="pc-field__label">{copy("name")}</span>
          <input name="name" required maxLength={140} />
        </label>
        <label className="pc-field"><span className="pc-field__label">{copy("group")}</span>
          <select name="group" required defaultValue="">
            <option value="" disabled>{copy("chooseGroup")}</option>
            {authority.groups.map((group) => <option key={group}>{group}</option>)}
          </select>
        </label>
        <label className="pc-field"><span className="pc-field__label">{copy("uom")}</span>
          <select name="uom" required defaultValue="">
            <option value="" disabled>{copy("chooseUnit")}</option>
            {authority.units.map((unit) => <option key={unit}>{unit}</option>)}
          </select>
        </label>
        <fieldset className="stock-item-setup__tracking">
          <legend className="pc-field__label">{copy("tracking")}</legend>
          <div className="stock-item-setup__actions">
            <label><input type="radio" name="tracking" checked={tracking === "ordinary"}
              onChange={() => setTracking("ordinary")} /> {copy("ordinary")}</label>
            <label><input type="radio" name="tracking" checked={tracking === "batch"}
              onChange={() => setTracking("batch")} /> {copy("batch")}</label>
          </div>
          {tracking === "batch" && <label><input type="checkbox" name="track_expiry" /> {copy("expiry")}</label>}
        </fieldset>
      </fieldset>
      {busy && <p role="status">{t("common.loading")}</p>}
      {message && <p ref={notice} tabIndex={-1} role="alert" className="pc-error">{copy(message)}</p>}
      <div className="stock-item-setup__actions">
        {needsCheck ? <Button disabled={!current || busy} onClick={() => { void check(); }}>{copy("check")}</Button> :
          <Button type="submit" variant="primary" disabled={!current || busy || feedback === "denied" || feedback === "protected"}>
            {copy("create")}
          </Button>}
      </div>
    </form>}
  </Drawer>;
}
