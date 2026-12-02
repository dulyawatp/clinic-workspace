import { useEffect, useId, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Button, Drawer } from "../../design/components";
import {
  type LinkedPrice, type ProductChanges, readExactPrice, readSavedProduct, type SavedProduct, updateLinkedPrice, updateSavedProduct,
} from "../../transport/native/product-edit";
import { NativeStockItemPrice } from "./NativeStockItemPrice";
import "./product-setup.css";

type Feedback = "saved" | "unavailable" | "denied" | "rejected" | "stale" | "unknown" | "newer" | "locked";
function pendingKey(code: string, version: string, id?: string) {
  let hash = 0xcbf29ce484222325n;
  for (const char of JSON.stringify([code, version, ...(id ? [id] : [])]))
    hash = BigInt.asUintN(64, (hash ^ BigInt(char.codePointAt(0)!)) * 0x100000001b3n);
  return `clinic.product-edit.pending.${hash.toString(16)}`;
}

function PriceFacts({ price }: { price: LinkedPrice }) {
  const { t } = useTranslation();
  const now = new Date();
  const today = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}-${String(now.getDate()).padStart(2, "0")}`;
  return <>
    <div><strong>{price.price_list}</strong> · <bdi>{price.id}</bdi></div>
    <dl className="product-setup-price">
      <div><dt>{t("productEdit.rate")}</dt><dd><bdi>{price.currency} {price.rate}</bdi></dd></div>
      <div><dt>{t("productEdit.priceUnit")}</dt><dd>{price.uom ?? t("productEdit.noUnit")}</dd></div>
      {price.valid_from && <div><dt>{t(price.valid_from > today ? "productEdit.effectiveFrom" : "productEdit.validFrom")}</dt>
        <dd><time dateTime={price.valid_from}>{price.valid_from}</time></dd></div>}
      {price.valid_upto && <div><dt>{t("productEdit.validUntil")}</dt><dd><time dateTime={price.valid_upto}>{price.valid_upto}</time></dd></div>}
      {[
        ["customer", price.customer], ["supplier", price.supplier], ["batch", price.batch_no], ["packing", price.packing_unit],
      ].map(([key, value]) => value != null && <div key={key}><dt>{t(`productEdit.${key}`)}</dt><dd><bdi>{value}</bdi></dd></div>)}
    </dl>
  </>;
}

function LinkedPriceEditor({ code, initial, back, lock, onRead }: {
  code: string; initial: LinkedPrice; back: () => void;
  lock: (busy: boolean) => void; onRead: (price: LinkedPrice) => void;
}) {
  const { t } = useTranslation();
  const text = (key: string) => t(`productEdit.${key}`);
  const [saved, setSaved] = useState(initial);
  const [rate, setRate] = useState(String(initial.rate));
  const [feedback, setFeedback] = useState<string>(() => {
    try {
      const marker = localStorage.getItem(pendingKey(code, initial.version, initial.id));
      return marker === "stale" ? "priceStale" : marker === null ? "" : "unknown";
    }
    catch { return "locked"; }
  });
  const [recovery, setRecovery] = useState(feedback === "unknown" || feedback === "priceStale");
  const [newer, setNewer] = useState<LinkedPrice>();
  const [busy, setBusy] = useState(false);
  const active = useRef<AbortController>();
  const inFlight = useRef(false);
  const heading = useRef<HTMLHeadingElement>(null);
  const notice = useRef<HTMLParagraphElement>(null);
  const hint = useId();
  useEffect(() => {
    const controller = new AbortController();
    active.current = controller;
    heading.current?.focus();
    return () => controller.abort();
  }, []);
  useEffect(() => { if (feedback) notice.current?.focus(); }, [feedback]);

  const editable = saved.selling && saved.can_edit;
  const blocked = busy || recovery || feedback === "denied" || feedback === "locked";
  const amount = Number(rate);
  const valid = rate !== "" && Number.isFinite(amount) && Math.abs(amount) < 10 ** 12 && amount !== saved.rate;

  function accept(price: LinkedPrice) {
    setSaved(price);
    setRate(String(price.rate));
    setNewer(undefined);
    onRead(price);
    try {
      const pending = localStorage.getItem(pendingKey(code, price.version, price.id)) !== null;
      setRecovery(pending);
      setFeedback(pending ? "unknown" : "");
    } catch { setFeedback("locked"); }
  }

  async function run(action: (signal: AbortSignal) => Promise<void>) {
    const signal = active.current?.signal;
    if (!signal || signal.aborted || inFlight.current) return;
    inFlight.current = true;
    setBusy(true);
    lock(true);
    try { await action(signal); }
    finally {
      if (!signal.aborted) {
        inFlight.current = false;
        setBusy(false);
        lock(false);
      }
    }
  }

  function save() {
    if (blocked || !valid || !editable) return;
    void run(async (signal) => {
      const key = pendingKey(code, saved.version, saved.id);
      try {
        if (localStorage.getItem(key) !== null) { setFeedback("unknown"); setRecovery(true); return; }
        localStorage.setItem(key, "1");
        if (localStorage.getItem(key) !== "1") throw new Error();
      } catch { setFeedback("locked"); return; }
      const result = await updateLinkedPrice(code, saved, amount);
      if (signal.aborted) return;
      if (result.state === "ready") {
        // Update returns page one, not necessarily the selected record.
        const exact = await readExactPrice(code, saved.id, signal, result.product);
        if (signal.aborted) return;
        if (exact.state === "ready" && exact.price.version !== saved.version) {
          try { localStorage.removeItem(key); } catch { /* Keep repeat guard. */ }
          accept(exact.price);
          setFeedback("priceSaved");
          return;
        }
      } else if (result.state !== "unknown") {
        try {
          if (result.state === "stale") localStorage.setItem(key, "stale");
          else localStorage.removeItem(key);
        } catch { /* Keep repeat guard. */ }
        if (result.state === "stale") setRecovery(true);
        setFeedback(result.state === "stale" ? "priceStale" : result.state);
        return;
      }
      setRecovery(true);
      setFeedback("unknown");
    });
  }

  function check() {
    void run(async (signal) => {
      const result = await readExactPrice(code, saved.id, signal);
      if (signal.aborted) return;
      if (result.state !== "ready") { setFeedback(result.state === "notListed" ? "priceNotListed" : "priceUnavailable"); return; }
      if (result.price.version === saved.version) { setFeedback("priceUnchanged"); return; }
      setNewer(result.price);
      setFeedback("newer");
    });
  }

  return <section className="pc-stack" aria-labelledby={`${hint}-title`}>
    <div><Button onClick={back} disabled={busy}>{text("back")}</Button></div>
    <h3 ref={heading} tabIndex={-1} id={`${hint}-title`}>{text("priceDetails")}</h3>
    <PriceFacts price={saved} />
    {editable ? <form className="pc-stack" onSubmit={(event) => { event.preventDefault(); save(); }}>
      <p className="pc-note" id={hint}>{text("priceHint")}</p>
      <label className="pc-field"><span className="pc-field__label">{text("rate")}</span>
        <input type="number" step="any" value={rate} readOnly={blocked} aria-describedby={hint}
          onChange={(event) => setRate(event.target.value)} /></label>
      <div><Button type="submit" variant="primary" disabled={blocked || !valid}>{text("savePrice")}</Button></div>
    </form> : <p className="pc-note">{text("readOnly")}</p>}
    {busy && <p role="status">{t("common.loading")}</p>}
    {feedback && <p ref={notice} tabIndex={-1} role={feedback === "priceSaved" || feedback === "newer" ? "status" : "alert"}
      className={feedback === "priceSaved" || feedback === "newer" ? "pc-note" : "pc-error"}>{text(feedback)}</p>}
    {recovery && <div>{newer
      ? <Button onClick={() => accept(newer)} disabled={busy}>{text("useNewer")}</Button>
      : <Button onClick={check} disabled={busy}>{text("checkPrice")}</Button>}</div>}
  </section>;
}

export function ProductEditor({ code, close, onSaved }: { code: string; close: () => void; onSaved: () => void }) {
  const { t } = useTranslation();
  const text = (key: string) => t(`productEdit.${key}`);
  const form = useId();
  const [saved, setSaved] = useState<SavedProduct>();
  const [name, setName] = useState("");
  const [group, setGroup] = useState("");
  const [selected, setSelected] = useState<LinkedPrice>();
  const [priceBusy, setPriceBusy] = useState(false);
  const [pageBusy, setPageBusy] = useState(false);
  const [pageError, setPageError] = useState(false);
  const [busy, setBusy] = useState(true);
  const [feedback, setFeedback] = useState<Feedback>();
  const [recovery, setRecovery] = useState<"unknown" | "stale">();
  const [newer, setNewer] = useState<SavedProduct>();
  const lifetime = useRef<AbortController>();
  const inFlight = useRef(false);
  const notice = useRef<HTMLParagraphElement>(null);
  const lastPrice = useRef<string>();
  const restoreFocus = useRef(false);

  function useProduct(product: SavedProduct) {
    setSaved(product);
    setName(product.name);
    setGroup(product.group);
    setPageError(false);
    setNewer(undefined);
    try {
      const pending = localStorage.getItem(pendingKey(product.code, product.version)) !== null;
      setRecovery(pending ? "unknown" : undefined);
      setFeedback(pending ? "unknown" : undefined);
    } catch {
      setRecovery(undefined);
      setFeedback("locked");
    }
  }

  async function load(signal: AbortSignal, previous?: SavedProduct) {
    const result = await readSavedProduct(code, signal);
    if (signal.aborted) return;
    if (result.state !== "ready" || (previous && previous.uom !== result.product.uom)) {
      setFeedback(result.state === "denied" ? "denied" : "unavailable");
    } else if (!previous) useProduct(result.product);
    else if (result.product.version !== previous.version) {
      setNewer(result.product);
      setFeedback("newer");
    } else setFeedback(recovery);
  }

  useEffect(() => {
    const controller = new AbortController();
    lifetime.current = controller;
    void load(controller.signal).finally(() => { if (!controller.signal.aborted) setBusy(false); });
    return () => controller.abort();
  }, [code]);
  useEffect(() => { if (feedback) notice.current?.focus(); }, [feedback]);
  useEffect(() => {
    if (!selected && restoreFocus.current) {
      restoreFocus.current = false;
      document.getElementById(`${form}-price-${encodeURIComponent(lastPrice.current ?? "")}`)?.focus();
    }
  }, [form, selected]);

  const changes: ProductChanges = {};
  if (saved?.can_edit_item && name.trim() !== saved.name) changes.name = name.trim();
  if (saved?.can_edit_item && group !== saved.group) changes.group = group;
  const frozen = busy || pageBusy || Boolean(recovery) || feedback === "denied" || feedback === "locked";
  const valid = Boolean(saved && Object.keys(changes).length && (changes.name === undefined || changes.name) &&
    (changes.group === undefined || saved.item_groups.includes(changes.group)));

  async function save() {
    const signal = lifetime.current?.signal;
    if (!saved || !signal || signal.aborted || frozen || !valid || inFlight.current) return;
    const key = pendingKey(saved.code, saved.version);
    try {
      if (localStorage.getItem(key) !== null) {
        setRecovery("unknown"); setFeedback("unknown"); return;
      }
      localStorage.setItem(key, "1");
      if (localStorage.getItem(key) !== "1") throw new Error();
    } catch { setFeedback("locked"); return; }
    inFlight.current = true;
    setBusy(true);
    setFeedback(undefined);
    const result = await updateSavedProduct(saved, changes);
    if (result.state !== "unknown") {
      try { localStorage.removeItem(key); } catch { /* Leave conservative repeat guard. */ }
    }
    if (signal.aborted) return;
    if (result.state === "ready") {
      useProduct(result.product);
      setFeedback("saved");
      onSaved();
    } else {
      if (result.state === "unknown" || result.state === "stale") setRecovery(result.state);
      setFeedback(result.state);
    }
    inFlight.current = false;
    setBusy(false);
  }

  function check() {
    const signal = lifetime.current?.signal;
    if (!signal || signal.aborted || busy || inFlight.current) return;
    inFlight.current = true;
    setBusy(true);
    void load(signal, saved).finally(() => {
      if (!signal.aborted) { inFlight.current = false; setBusy(false); }
    });
  }

  async function loadMore() {
    const signal = lifetime.current?.signal;
    const cursor = saved?.next_price_cursor;
    if (!saved || !cursor || !signal || signal.aborted || inFlight.current) return;
    inFlight.current = true;
    setPageBusy(true);
    setPageError(false);
    const result = await readSavedProduct(code, signal, cursor);
    if (signal.aborted) return;
    if (result.state !== "ready" || !result.product.prices_available || result.product.next_price_cursor === cursor) {
      setPageError(true);
    } else {
      const next = result.product;
      setSaved({
        ...saved, prices: Array.from(new Map([...saved.prices, ...next.prices].map((price) => [price.id, price])).values()),
        next_price_cursor: next.next_price_cursor, prices_has_more: next.prices_has_more,
      });
    }
    inFlight.current = false;
    setPageBusy(false);
  }

  async function refreshLinkedPrices() {
    const signal = lifetime.current?.signal;
    if (!signal || signal.aborted) return;
    const result = await readSavedProduct(code, signal);
    if (signal.aborted || result.state !== "ready" || !result.product.prices_available) return;
    const { prices, prices_has_more, next_price_cursor } = result.product;
    setSaved((previous) => previous && { ...previous, prices_available: true, prices, prices_has_more, next_price_cursor });
  }

  return <Drawer title={text("action")} onClose={() => { if (!priceBusy && (!busy || !saved)) close(); }} footer={!selected && saved && <>
    <Button onClick={close} disabled={busy}>{t("action.cancel")}</Button>
    {saved.can_edit_item && <Button variant="primary" form={form} type="submit" disabled={frozen || !valid}>
      {busy && !recovery ? text("saving") : text("save")}
    </Button>}
  </>}>
    <div className="pc-stack product-setup-shell">
      {selected && <LinkedPriceEditor key={selected.id} code={code} initial={selected} lock={setPriceBusy}
        back={() => { restoreFocus.current = true; setSelected(undefined); }}
        onRead={(entry) => setSaved((previous) => previous && {
          ...previous, prices: previous.prices.map((row) => row.id === entry.id ? entry : row),
        })} />}
      {!selected && <>
      {!saved && (busy ? <p role="status">{t("common.loading")}</p> : null)}
      {saved && <form className="pc-stack" id={form} onSubmit={(event) => { event.preventDefault(); void save(); }}>
        <dl className="product-setup-price">
          <div><dt>{t("productSetup.code")}</dt><dd><bdi>{saved.code}</bdi></dd></div>
          <div><dt>{t("productSetup.uom")}</dt><dd><bdi>{saved.uom}</bdi></dd></div>
        </dl>
        <fieldset className="product-setup-fields" disabled={busy}>
          <legend>{t("productSetup.product")}</legend>
          <label className="pc-field"><span className="pc-field__label">{t("productSetup.name")}</span>
            <input value={name} readOnly={!saved.can_edit_item || frozen} onChange={(event) => setName(event.target.value)} /></label>
          <label className="pc-field"><span className="pc-field__label" id={`${form}-group`}>{t("productSetup.group")}</span>
            <select aria-labelledby={`${form}-group`} value={group} disabled={!saved.can_edit_item || frozen}
              onChange={(event) => setGroup(event.target.value)}>
              {[...new Set([saved.group, ...saved.item_groups])].map((item) => <option key={item} value={item}>{item}</option>)}
            </select></label>
        </fieldset>
      </form>}
      {feedback && <p ref={notice} tabIndex={-1} role={feedback === "saved" || feedback === "newer" ? "status" : "alert"}
        className={feedback === "saved" || feedback === "newer" ? "pc-note" : "pc-error"}>{text(feedback)}</p>}
      {newer && <div><Button onClick={() => useProduct(newer)} disabled={busy}>{text("useNewer")}</Button></div>}
      {!newer && (recovery || (!saved && feedback === "unavailable")) &&
        <div><Button onClick={check} disabled={busy}>{text("check")}</Button></div>}
      {saved && <section className="pc-stack" aria-labelledby={`${form}-prices`}>
        <h3 id={`${form}-prices`}>{text("sellingPrices")}</h3>
        {!saved.prices_available ? <p className="pc-note">{text("noPrice")}</p> : <>
          {saved.prices.some((price) => price.selling) ? <ul className="product-linked-prices">
            {saved.prices.filter((price) => price.selling).map((price) => <li key={price.id} className="pc-stack">
              <PriceFacts price={price} />
              <div><Button id={`${form}-price-${encodeURIComponent(price.id)}`}
                disabled={busy || pageBusy} aria-label={t("productEdit.openPriceId", { id: price.id })}
                onClick={() => { lastPrice.current = price.id; setSelected(price); }}>
                {text("openPrice")}
              </Button></div>
            </li>)}
          </ul> : !saved.prices_has_more && <p className="pc-note">{text("emptyPrices")}</p>}
          {saved.prices_has_more && <div><Button onClick={loadMore} disabled={busy || pageBusy || !saved.next_price_cursor}>
            {pageBusy ? t("common.loading") : text("loadMore")}
          </Button></div>}
          {(pageError || (saved.prices_has_more && !saved.next_price_cursor)) &&
            <p role="alert" className="pc-error">{text("moreUnavailable")}</p>}
        </>}
        <NativeStockItemPrice itemCode={saved.code} onVerified={() => { void refreshLinkedPrices(); }} />
      </section>}
      </>}
    </div>
  </Drawer>;
}
