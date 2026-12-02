import { type FormEvent, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { useSession } from "../../app/SessionProvider";
import { Button, Drawer } from "../../design/components";
import { captureClinicRequestContext } from "../../transport/native/frappe";
import {
  createStockItem, readStockItemSetupOptions, readStockItemSetupStatus,
  type StockItemDefaults, type StockItemInput, type StockItemSetupOptions, type StockItemSnapshot,
} from "../../transport/native/stock-item-setup";
import { NativeStockItemPrice } from "./NativeStockItemPrice";
import { receiptActor, type ReceiptActor } from "./receipt-write-intent";
import "./stock-item-setup.css";

type SetupAuthority = {
  options: StockItemSetupOptions & { item_defaults: StockItemDefaults }; actor: ReceiptActor; current: () => boolean;
};
type Feedback = "denied" | "rejected" | "unknown" | "conflict" | "notVerified" | "protected" | "changed" |
  "resumeMismatch" | "legacyPending";

export function useStockItemSetupAuthority(enabled: boolean) {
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
      if (current() && result.state === "ready" && result.options.can_create && result.options.item_defaults) {
        setAuthority({ options: { ...result.options, item_defaults: result.options.item_defaults }, actor: currentActor, current });
      }
    }).catch(() => { /* No authorized setup action without options. */ });
    return () => controller.abort();
  }, [scope]);
  return authority?.current() ? authority : undefined;
}

function fingerprint(value: unknown) {
  let hash = 0xcbf29ce484222325n;
  for (const char of JSON.stringify(value)) {
    hash = BigInt.asUintN(64, (hash ^ BigInt(char.codePointAt(0)!)) * 0x100000001b3n);
  }
  return hash.toString(16);
}

// Keep the original per-actor/code key. Store only a fingerprint of the request
// so reopening can check the same intent, but cannot replay or clear it with other details.
function pendingKey(actor: ReceiptActor, code: string) {
  return `clinic.stock-item-setup.pending.${fingerprint([actor, code.toUpperCase()])}`;
}

export function NativeStockItemSetup({ authority, close, onVerified, onFindInReceipt }: {
  authority: SetupAuthority; close: () => void; onVerified?: () => void;
  onFindInReceipt?: (item: StockItemSnapshot) => void;
}) {
  const { t } = useTranslation();
  const copy = (key: string, values?: Record<string, string>) => t(`stockItemSetup.${key}`, values);
  const { item_groups: groups, uoms: units, item_defaults: defaults, batch_tracking_available: canTrackBatch } = authority.options;
  const [maintainStock, setMaintainStock] = useState(defaults.is_stock_item);
  const [hasBatch, setHasBatch] = useState(defaults.has_batch_no);
  const [hasExpiry, setHasExpiry] = useState(defaults.has_expiry_date);
  const [shelfLife, setShelfLife] = useState(defaults.shelf_life_in_days === 0 ? "" : String(defaults.shelf_life_in_days));
  const showBatch = maintainStock && canTrackBatch;
  const batchEnabled = showBatch && hasBatch;
  const expiryEnabled = batchEnabled && hasExpiry;
  const [busy, setBusy] = useState(false);
  const [feedback, setFeedback] = useState<Feedback>();
  const [attempt, setAttempt] = useState<StockItemInput>();
  const [item, setItem] = useState<StockItemSnapshot>();
  const life = useRef<AbortController>();
  const inFlight = useRef(false);
  const notice = useRef<HTMLParagraphElement>(null);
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
    const input: StockItemInput = {
      code: field("code"), name: field("name"), group: field("group"), uom: field("uom"),
      is_stock_item: maintainStock, is_purchase_item: fields.has("is_purchase_item"), is_sales_item: fields.has("is_sales_item"),
      has_batch_no: hasBatch, has_expiry_date: hasExpiry, shelf_life_in_days: Number(shelfLife),
    };
    if (!input.code || !input.name || !groups.includes(input.group) || !units.includes(input.uom) ||
        !Number.isSafeInteger(input.shelf_life_in_days)) {
      setFeedback("rejected");
      return;
    }
    const key = pendingKey(authority.actor, input.code);
    const marker = `fields:${fingerprint(input)}`;
    try {
      const pending = localStorage.getItem(key);
      if (pending) {
        if (pending === marker) {
          setAttempt(input);
          setFeedback("unknown");
        } else setFeedback(pending.startsWith("fields:") ? "resumeMismatch" : "legacyPending");
        return;
      }
      localStorage.setItem(key, marker);
    } catch {
      setFeedback("protected");
      return;
    }
    setAttempt(input);
    inFlight.current = true;
    setBusy(true);
    setFeedback(undefined);
    try {
      const result = await createStockItem(input);
      if (signal.aborted) return;
      if (!authority.current()) { setFeedback("changed"); return; }
      if (result.state === "created") {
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
      const result = await readStockItemSetupStatus(attempt, signal);
      if (signal.aborted) return;
      if (!authority.current()) { setFeedback("changed"); return; }
      if (result.state === "found") {
        showVerified(result.item, pendingKey(authority.actor, attempt.code));
      } else setFeedback("notVerified");
    } catch {
      if (!signal.aborted) setFeedback("notVerified");
    } finally {
      inFlight.current = false;
      if (!signal.aborted) setBusy(false);
    }
  }

  function choice(name: string, label: string, choices: string[], placeholder: string) {
    return <label className="pc-field"><span className="pc-field__label">{copy(label)}</span>
      <select name={name} required defaultValue="">
        <option value="" disabled>{copy(placeholder)}</option>
        {choices.map((value) => <option key={value}>{value}</option>)}
      </select>
    </label>;
  }

  return <Drawer title={copy("action")} onClose={() => { if (!inFlight.current) close(); }}>
    {item ? <div className="pc-stack stock-item-setup">
      <p ref={notice} tabIndex={-1} role={current ? "status" : "alert"}>
        {current ? copy("verified", { code: item.code }) : copy("changed")}
      </p>
      <dl className="stock-item-setup__facts">
        <div><dt>{copy("code")}</dt><dd><bdi>{item.code}</bdi></dd></div>
        <div><dt>{copy("name")}</dt><dd>{item.name}</dd></div>
        <div><dt>{copy("uom")}</dt><dd>{item.uom}</dd></div>
        {item.has_batch_no && <div><dt>{copy("batch")}</dt><dd>{copy(item.has_expiry_date ? "expiry" : "noExpiry")}</dd></div>}
      </dl>
      <p className="pc-note">{copy("scope")}</p>
      <div className="stock-item-setup__actions">
        {current && onFindInReceipt && item.is_stock_item && item.is_purchase_item && <Button onClick={() => {
          if (authority.current()) onFindInReceipt(item);
        }}>{copy("find")}</Button>}
      </div>
      {current && <NativeStockItemPrice itemCode={item.code} />}
    </div> : <form className="pc-stack stock-item-setup" onSubmit={(event) => { void submit(event); }}>
      <p className="pc-note">{copy("scope")}</p>
      <fieldset className="stock-item-setup__fields" disabled={busy || !current || needsCheck || feedback === "denied" || feedback === "protected"}>
        <label className="pc-field"><span className="pc-field__label">{copy("code")}</span>
          <input name="code" required maxLength={140} />
        </label>
        <label className="pc-field"><span className="pc-field__label">{copy("name")}</span>
          <input name="name" required maxLength={140} />
        </label>
        {choice("group", "group", groups, "chooseGroup")}
        {choice("uom", "uom", units, "chooseUnit")}
        <fieldset className="stock-item-setup__tracking">
          <legend className="pc-field__label">{copy("itemSettings")}</legend>
          <div className="stock-item-setup__actions">
            <label><input type="checkbox" checked={maintainStock} onChange={(event) => {
              setMaintainStock(event.target.checked);
              if (!event.target.checked) setHasBatch(false);
            }} /> {copy("maintainStock")}</label>
            <label><input type="checkbox" name="is_purchase_item" defaultChecked={defaults.is_purchase_item} /> {copy("purchase")}</label>
            <label><input type="checkbox" name="is_sales_item" defaultChecked={defaults.is_sales_item} /> {copy("sales")}</label>
          </div>
          {showBatch && <div className="stock-item-setup__actions">
            <label><input type="checkbox" checked={hasBatch}
              onChange={(event) => setHasBatch(event.target.checked)} /> {copy("batch")}</label>
            {batchEnabled && <label><input type="checkbox" checked={hasExpiry}
              onChange={(event) => setHasExpiry(event.target.checked)} /> {copy("expiry")}</label>}
          </div>}
          {expiryEnabled && <label className="pc-field"><span className="pc-field__label">{copy("shelfLife")}</span>
            <input type="number" step="1" value={shelfLife} onChange={(event) => setShelfLife(event.target.value)} />
          </label>}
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
