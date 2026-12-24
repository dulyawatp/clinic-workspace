import { type FormEvent, useEffect, useId, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { useSession } from "../../app/SessionProvider";
import { Button, Drawer } from "../../design/components";
import { captureClinicRequestContext } from "../../transport/native/frappe";
import {
  createProduct, type ExistingProduct, type ProductInput, type ProductReceipt, type ProductSetupOptions,
  readExistingProduct, readProductSetupOptions,
} from "../../transport/native/product-setup";
import { receiptActor } from "./receipt-write-intent";
import "./product-setup.css";

// Persist only a per-code repeat guard, never form data or a receipt.
function writeKey(code: string) {
  let hash = 0xcbf29ce484222325n;
  for (const char of code.toUpperCase()) hash = BigInt.asUintN(64, (hash ^ BigInt(char.codePointAt(0)!)) * 0x100000001b3n);
  return `clinic.product-setup.pending.${hash.toString(16)}`;
}

type Outcome = "denied" | "rejected" | "conflict" | "unknown" | "locked" | "shelfLifeInvalid";

type MedicationAuthority = { options: ProductSetupOptions; current: () => boolean };

export function useMedicationSetupAuthority(enabled: boolean) {
  const { session, status, authGeneration } = useSession();
  const actor = enabled && status === "authenticated" && session?.user.roles.length === 1 &&
    session.user.roles[0] === "PHA" && session.sessionEpoch ? receiptActor(session) : undefined;
  const scope = actor && JSON.stringify([actor, session?.sessionEpoch, authGeneration]);
  const latest = useRef(scope);
  latest.current = scope;
  const [authority, setAuthority] = useState<MedicationAuthority>();
  useEffect(() => {
    if (!scope) return;
    const remoteCurrent = captureClinicRequestContext();
    const controller = new AbortController();
    const current = () => latest.current === scope && remoteCurrent() && !controller.signal.aborted;
    void readProductSetupOptions(controller.signal).then((result) => {
      if (!current() || result.state !== "ready") return;
      const options = result.options;
      if (options.item_groups.length && options.uoms.length && options.medication_classes.length && options.dosage_forms.length) {
        setAuthority({ options, current });
      }
    }).catch(() => { /* Without verified medication options there is no setup action. */ });
    return () => controller.abort();
  }, [scope]);
  return authority?.current() ? authority : undefined;
}

export function ProductSetup({ authority, close, onCreated }: {
  authority: MedicationAuthority; close: () => void; onCreated: () => void;
}) {
  const { t } = useTranslation();
  const id = useId();
  const { options } = authority;
  const [stockUnit, setStockUnit] = useState("");
  const [tracking, setTracking] = useState<"none" | "lot" | "expiry">("none");
  const lotAvailable = options.batch_tracking_available === true;
  const expiryAvailable = options.expiry_tracking_available === true;
  const trackLots = lotAvailable && tracking !== "none";
  const trackExpiry = trackLots && expiryAvailable && tracking === "expiry";
  const [busy, setBusy] = useState(false);
  const [outcome, setOutcome] = useState<Outcome>();
  const [receipt, setReceipt] = useState<ProductReceipt>();
  const [attemptCode, setAttemptCode] = useState("");
  const [existing, setExisting] = useState<ExistingProduct | null>();
  const [checking, setChecking] = useState(false);
  const alert = useRef<HTMLParagraphElement>(null);
  const resultNotice = useRef<HTMLDivElement>(null);
  const lookupNotice = useRef<HTMLParagraphElement>(null);
  const lifetime = useRef<AbortController>();
  const catalogLookup = useRef<AbortController>();
  const inFlight = useRef(false);
  useEffect(() => {
    const controller = new AbortController();
    lifetime.current = controller;
    return () => {
      controller.abort();
      catalogLookup.current?.abort();
    };
  }, []);
  useEffect(() => { if (outcome) alert.current?.focus(); }, [outcome]);
  useEffect(() => { if (receipt) resultNotice.current?.focus(); }, [receipt]);
  useEffect(() => { if (!checking && existing !== undefined) lookupNotice.current?.focus(); }, [checking, existing]);

  function resetCatalogLookup() {
    catalogLookup.current?.abort();
    catalogLookup.current = undefined;
    setChecking(false);
    setExisting(undefined);
  }

  function updateTracking(next: typeof tracking) {
    setTracking(next);
    if (trackExpiry && next !== "expiry") {
      setOutcome((current) => current === "shelfLifeInvalid" ? undefined : current);
    }
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const signal = lifetime.current?.signal;
    if (!authority.current() || !signal || signal.aborted || inFlight.current || receipt || outcome === "unknown" || outcome === "locked" ||
      outcome === "denied" || outcome === "conflict") return;
    resetCatalogLookup();
    const data = new FormData(event.currentTarget);
    const field = (name: string) => String(data.get(name) ?? "").trim();
    const code = field("code");
    const name = field("name");
    const group = field("group");
    const uom = field("uom");
    const rate = Number(field("rate"));
    const medicationClass = field("medication_class");
    const strength = Number(field("strength"));
    const strengthUnit = field("strength_uom");
    const dosageForm = field("dosage_form");
    const shelfLife = field("shelf_life_in_days");
    const days = Number(shelfLife);
    if (!code || !name || !options.item_groups.includes(group) || !options.uoms.includes(uom) ||
      !Number.isFinite(rate) || rate <= 0 || !options.medication_classes.includes(medicationClass) ||
      !Number.isFinite(strength) || strength <= 0 || !options.uoms.includes(strengthUnit) || !options.dosage_forms.includes(dosageForm)) {
      setOutcome("rejected");
      return;
    }
    if (trackExpiry && (!shelfLife || !Number.isInteger(days) || days < 0)) {
      setOutcome("shelfLifeInvalid");
      return;
    }
    const medication = {
      code, name, group, uom, price_list: options.price_list, rate, is_medication: true,
      medication_class: medicationClass, strength, strength_uom: strengthUnit, dosage_form: dosageForm,
    } satisfies ProductInput;
    const input: ProductInput = trackExpiry
      ? { ...medication, has_batch_no: true, has_expiry_date: true, shelf_life_in_days: days }
      : trackLots ? { ...medication, has_batch_no: true } : medication;
    const key = writeKey(code);
    setAttemptCode(code);
    try {
      if (localStorage.getItem(key) !== null) {
        setOutcome("unknown");
        return;
      }
      localStorage.setItem(key, "1");
      if (localStorage.getItem(key) !== "1") throw new Error();
    } catch {
      setOutcome("locked");
      return;
    }
    inFlight.current = true;
    setBusy(true);
    setOutcome(undefined);
    const result = await createProduct(input);
    if (signal.aborted) return;
    if (!authority.current()) {
      close();
      return;
    }
    if (result.state !== "unknown") {
      try { localStorage.removeItem(key); } catch { /* Leave conservative guard. */ }
    }
    inFlight.current = false;
    setBusy(false);
    if (result.state === "created") {
      setReceipt(result.receipt);
      onCreated();
    } else setOutcome(result.state);
  }

  async function checkCatalog() {
    const signal = lifetime.current?.signal;
    if (!authority.current() || !signal || signal.aborted || catalogLookup.current) return;
    const lookup = new AbortController();
    catalogLookup.current = lookup;
    setChecking(true);
    const result = await readExistingProduct(attemptCode, lookup.signal).catch(() => null);
    if (lookup.signal.aborted || signal.aborted || !authority.current()) return;
    catalogLookup.current = undefined;
    setExisting(result);
    setChecking(false);
  }

  const frozen = busy || outcome === "unknown" || outcome === "locked";
  function select(name: string, values: string[], onChange?: (value: string) => void) {
    return <label className="pc-field">
      <span className="pc-field__label" id={`${id}-${name}`}>{t(`productSetup.${name}`)}</span>
      <select required name={name} aria-labelledby={`${id}-${name}`} defaultValue="" onChange={(event) => onChange?.(event.target.value)}>
        <option value="" disabled>{t("productSetup.choose")}</option>
        {[...new Set(values)].map((value) => <option key={value}>{value}</option>)}
      </select>
    </label>;
  }
  return <Drawer title={t("productSetup.medicationAction")} onClose={() => { if (!inFlight.current) close(); }} footer={!receipt && <>
    <Button disabled={busy} onClick={close}>{t("action.cancel")}</Button>
    <Button form={id} type="submit" variant="primary" disabled={frozen || outcome === "denied" || outcome === "conflict"}>
      {t(busy ? "productSetup.medicationCreating" : "productSetup.medicationCreate")}
    </Button>
  </>}>
    {receipt ? <div className="pc-stack product-setup-shell" ref={resultNotice} role="status" tabIndex={-1}>
      <p>{t("productSetup.medicationCreated", { medication: receipt.medication, code: receipt.item_code })}</p>
      <p className="pc-note">{t("productSetup.noStock")}</p>
    </div> :
      <form id={id} onSubmit={(event) => void submit(event)} className="pc-stack product-setup-shell">
        <p>{t("productSetup.medicationIntro")}</p>
        <p className="pc-note">{t("productSetup.noStock")}</p>
        <fieldset className="product-setup-fields product-setup-identity" disabled={frozen}>
          <legend>{t("productSetup.product")}</legend>
          <label className="pc-field product-setup-full-on-phone"><span className="pc-field__label">{t("productSetup.code")}</span>
            <input name="code" required onChange={(event) => {
              if (outcome === "conflict" && event.target.value.trim().toUpperCase() !== attemptCode.toUpperCase()) setOutcome(undefined);
              resetCatalogLookup();
            }} /></label>
          <label className="pc-field product-setup-full-on-phone"><span className="pc-field__label">{t("productSetup.name")}</span>
            <input name="name" required /></label>
          {select("group", options.item_groups)}
          {select("uom", options.uoms, setStockUnit)}
        </fieldset>
        <fieldset className="product-setup-fields" disabled={frozen}>
          <legend>{t("productSetup.selling")}</legend>
          <dl className="product-setup-price" id={`${id}-rate`}>
            <div><dt>{t("productSetup.priceList")}</dt><dd>{options.price_list}</dd></div>
            <div><dt>{t("productSetup.pricingUnit")}</dt><dd>{stockUnit
              ? t("productSetup.perUnit", { currency: options.currency, unit: stockUnit }) : options.currency}</dd></div>
          </dl>
          <label className="pc-field"><span className="pc-field__label">{t("productSetup.rate")}</span>
            <input name="rate" type="number" min="0" step="any" required aria-describedby={`${id}-rate`} /></label>
        </fieldset>
        <fieldset className="product-setup-fields" disabled={frozen}>
          <legend>{t("productSetup.medicationDetails")}</legend>
          {select("medication_class", options.medication_classes)}
          <label className="pc-field"><span className="pc-field__label">{t("productSetup.strength")}</span>
            <input name="strength" type="number" min="0" step="any" required /></label>
          {select("strength_uom", options.uoms)}
          {select("dosage_form", options.dosage_forms)}
        </fieldset>
        {lotAvailable && <fieldset className="product-setup-fields product-setup-tracking" disabled={frozen}>
          <legend>{t("productSetup.stockTracking")}</legend>
          <label className="product-setup-toggle">
            <input type="checkbox" checked={trackLots} aria-describedby={`${id}-receipt-tracking`}
              onChange={(event) => updateTracking(event.target.checked ? "lot" : "none")} />
            {t("productSetup.trackLots")}
          </label>
          {trackLots && expiryAvailable && <div className="product-setup-tracking__expiry">
            <label className="product-setup-toggle">
              <input type="checkbox" checked={trackExpiry}
                onChange={(event) => updateTracking(event.target.checked ? "expiry" : "lot")} />
              {t("productSetup.trackExpiry")}
            </label>
            {trackExpiry && <div className="pc-field">
              <label className="pc-field__label" htmlFor={`${id}-shelf-life`}>{t("productSetup.shelfLifeDays")}</label>
              <input id={`${id}-shelf-life`} name="shelf_life_in_days" type="number" min="0" step="1" inputMode="numeric" required
                aria-describedby={`${id}-shelf-life-help`} />
              <span className="pc-note" id={`${id}-shelf-life-help`}>{t("productSetup.shelfLifeHelp")}</span>
            </div>}
          </div>}
          <p className="pc-note" id={`${id}-receipt-tracking`}>
            {t(trackExpiry ? "productSetup.expiryAtReceipt" : "productSetup.lotAtReceipt")}
          </p>
        </fieldset>}
        {outcome && <p ref={alert} className="pc-error" role="alert" tabIndex={-1}>{t(`productSetup.${outcome}`)}</p>}
        {(outcome === "unknown" || outcome === "conflict") && <div>
          <Button disabled={checking} onClick={() => void checkCatalog()}>{t(checking ? "common.loading" : "productSetup.check")}</Button>
        </div>}
        {existing !== undefined && <p ref={lookupNotice} role="status" tabIndex={-1}>{existing ? t("productSetup.medicationItemFound", {
          code: existing.item_code, name: existing.item_name, unit: existing.stock_uom,
        }) : t("productSetup.notConfirmed")}</p>}
      </form>}
  </Drawer>;
}
