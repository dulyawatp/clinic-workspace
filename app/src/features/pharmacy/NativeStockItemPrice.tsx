import { type FormEvent, useEffect, useId, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { useSession } from "../../app/SessionProvider";
import { Button } from "../../design/components";
import { captureClinicRequestContext } from "../../transport/native/frappe";
import {
  createStockItemPrice, readStockItemPriceOptions, readStockItemPriceStatus,
  type StockItemPriceInput, type StockItemPriceOptions,
} from "../../transport/native/stock-item-setup";
import { receiptActor, receiptIntentHash, type ReceiptActor } from "./receipt-write-intent";
import "./stock-item-setup.css";

type Authority = { options: StockItemPriceOptions; actor: ReceiptActor; current: () => boolean };
type Feedback = "denied" | "rejected" | "unknown" | "conflict" | "notVerified" | "protected" | "resumeMismatch" | "saved";

export function NativeStockItemPrice({ itemCode, onVerified }: { itemCode: string; onVerified?: () => void }) {
  const { session, status, authGeneration } = useSession();
  const actor = status === "authenticated" && session?.user.roles.length === 1 &&
    session.user.roles[0] === "PHA" && session.sessionEpoch ? receiptActor(session) : undefined;
  const scope = actor && JSON.stringify([actor, itemCode, session?.sessionEpoch, authGeneration]);
  const latest = useRef(scope);
  latest.current = scope;
  const [authority, setAuthority] = useState<Authority>();
  useEffect(() => {
    if (!scope) return;
    const [currentActor, code] = JSON.parse(scope) as [ReceiptActor, string];
    const controller = new AbortController();
    const remoteCurrent = captureClinicRequestContext();
    const current = () => latest.current === scope && remoteCurrent() && !controller.signal.aborted;
    void readStockItemPriceOptions(code, controller.signal).then((result) => {
      if (current() && result.state === "ready" && result.value.price_lists.length) {
        setAuthority({ actor: currentActor, options: result.value, current });
      }
    });
    return () => controller.abort();
  }, [scope]);
  return authority?.current() ? <PriceForm key={scope} authority={authority} itemCode={itemCode} onVerified={onVerified} /> : null;
}

function PriceForm({ authority, itemCode, onVerified }: {
  authority: Authority; itemCode: string; onVerified?: () => void;
}) {
  const { t } = useTranslation();
  const text = (key: string) => t(`stockItemPrice.${key}`);
  const id = useId();
  const { price_lists: lists, default_price_list: defaultList } = authority.options;
  const [list, setList] = useState(lists.some(({ name }) => name === defaultList) ? defaultList! : "");
  const [opened, setOpened] = useState(false);
  const [busy, setBusy] = useState(false);
  const [feedback, setFeedback] = useState<Feedback>();
  const [attempt, setAttempt] = useState<{ input: StockItemPriceInput; key: string; marker: string }>();
  const inFlight = useRef(false);
  const life = useRef<AbortController>();
  const select = useRef<HTMLSelectElement>(null);
  const notice = useRef<HTMLParagraphElement>(null);
  const needsCheck = !!attempt && (feedback === "unknown" || feedback === "conflict" || feedback === "notVerified");
  const locked = feedback === "denied" || feedback === "protected";
  const currency = lists.find(({ name }) => name === list)?.currency;

  useEffect(() => {
    const controller = new AbortController();
    life.current = controller;
    return () => controller.abort();
  }, []);
  useEffect(() => { if (opened) select.current?.focus(); }, [opened]);
  useEffect(() => { if (feedback && !busy) notice.current?.focus(); }, [feedback, busy]);

  function clear(key: string, marker: string) {
    try { if (localStorage.getItem(key) === marker) localStorage.removeItem(key); }
    catch { /* Keep the repeat guard on storage failure. */ }
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const signal = life.current?.signal;
    if (!signal || signal.aborted || !authority.current() || inFlight.current || locked || needsCheck || !currency) return;
    const rate = String(new FormData(event.currentTarget).get("rate") ?? "");
    if (!rate.trim() || !Number.isFinite(Number(rate))) return;
    const input = { item_code: itemCode, price_list: list, price_list_rate: Number(rate) };
    inFlight.current = true;
    setBusy(true);
    setFeedback(undefined);
    try {
      let key: string;
      let marker: string;
      try {
        key = `clinic.stock-item-price.pending.${await receiptIntentHash([authority.actor, itemCode, list])}`;
        marker = await receiptIntentHash(input);
        if (signal.aborted || !authority.current()) return;
        const previous = localStorage.getItem(key);
        if (previous !== null) {
          if (previous === marker) {
            setAttempt({ input, key, marker });
            setFeedback("unknown");
          } else setFeedback("resumeMismatch");
          return;
        }
        localStorage.setItem(key, marker);
      } catch {
        if (!signal.aborted && authority.current()) setFeedback("protected");
        return;
      }
      setAttempt({ input, key, marker });
      let result: Awaited<ReturnType<typeof createStockItemPrice>>;
      try { result = await createStockItemPrice(input); }
      catch { result = { state: "unknown" }; }
      if (signal.aborted || !authority.current()) return;
      if (result.state === "created" && result.item.currency === currency) {
        clear(key, marker);
        setFeedback("saved");
        onVerified?.();
      } else if (result.state === "denied" || result.state === "rejected") {
        clear(key, marker);
        setFeedback(result.state);
      } else setFeedback(result.state === "conflict" ? "conflict" : "unknown");
    } finally {
      inFlight.current = false;
      if (!signal.aborted) setBusy(false);
    }
  }

  async function check() {
    const signal = life.current?.signal;
    if (!signal || signal.aborted || !authority.current() || inFlight.current || !attempt) return;
    inFlight.current = true;
    setBusy(true);
    try {
      const result = await readStockItemPriceStatus(attempt.input, signal);
      if (signal.aborted || !authority.current()) return;
      if (result.state === "found" && result.item.currency === currency) {
        clear(attempt.key, attempt.marker);
        setFeedback("saved");
        onVerified?.();
      } else setFeedback("notVerified");
    } finally {
      inFlight.current = false;
      if (!signal.aborted) setBusy(false);
    }
  }

  if (!opened) return <div><Button onClick={() => setOpened(true)}>{text("action")}</Button></div>;
  if (feedback === "saved") return <p ref={notice} tabIndex={-1} role="status">{text("saved")}</p>;
  return <form className="pc-stack" aria-label={text("action")} onSubmit={(event) => { void submit(event); }}>
    <p id={`${id}-note`} className="pc-note">{text("scope")}</p>
    <fieldset className="stock-item-setup__fields" disabled={locked || needsCheck || busy}>
      <label className="pc-field"><span className="pc-field__label">{text("priceList")}</span>
        <select ref={select} value={list} required onChange={(event) => setList(event.target.value)}>
          <option value="" disabled>{text("chooseList")}</option>
          {lists.map(({ name, currency }) => <option key={name} value={name}>{name} ({currency})</option>)}
        </select>
      </label>
      <label className="pc-field"><span className="pc-field__label">{text("rate")}</span>
        <input type="number" name="rate" step="any" required aria-describedby={`${id}-note`} />
      </label>
    </fieldset>
    {busy && <p role="status">{t("common.loading")}</p>}
    {feedback && <p className="pc-error" ref={notice} tabIndex={-1} role="alert">{text(feedback)}</p>}
    <div>{needsCheck
      ? <Button disabled={busy} onClick={() => { void check(); }}>{text("check")}</Button>
      : <Button type="submit" disabled={locked || busy}>{text("save")}</Button>}</div>
  </form>;
}
