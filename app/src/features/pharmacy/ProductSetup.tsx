import { type FormEvent, useEffect, useId, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Button, Drawer } from "../../design/components";
import { captureClinicRequestContext } from "../../transport/native/frappe";
import {
  createProduct, type ExistingProduct, type ProductInput, type ProductReceipt, type ProductSetupOptions,
  readExistingProduct, readProductSetupOptions,
} from "../../transport/native/product-setup";
import "./product-setup.css";

// Persist only a per-code repeat guard, never form data or a receipt.
function writeKey(code: string) {
  let hash = 0xcbf29ce484222325n;
  for (const char of code.toUpperCase()) hash = BigInt.asUintN(64, (hash ^ BigInt(char.codePointAt(0)!)) * 0x100000001b3n);
  return `clinic.product-setup.pending.${hash.toString(16)}`;
}

type Outcome = "denied" | "rejected" | "conflict" | "unknown" | "locked";

export function ProductSetup({ close, onCreated, onEdit }: { close: () => void; onCreated: () => void; onEdit: (code: string) => void }) {
  const { t } = useTranslation();
  const id = useId();
  const [options, setOptions] = useState<ProductSetupOptions>();
  const [optionsState, setOptionsState] = useState<"loading" | "denied" | "unavailable">("loading");
  const [revision, setRevision] = useState(0);
  const [stockUnit, setStockUnit] = useState("");
  const [medication, setMedication] = useState(false);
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
  const inFlight = useRef(false);
  useEffect(() => {
    const controller = new AbortController();
    lifetime.current = controller;
    return () => controller.abort();
  }, []);
  useEffect(() => {
    const controller = new AbortController();
    void readProductSetupOptions(controller.signal).then((result) => {
      if (controller.signal.aborted) return;
      if (result.state === "ready") setOptions(result.options);
      else setOptionsState(result.state);
    }).catch(() => { if (!controller.signal.aborted) setOptionsState("unavailable"); });
    return () => controller.abort();
  }, [revision]);
  useEffect(() => { if (outcome) alert.current?.focus(); }, [outcome]);
  useEffect(() => { if (receipt) resultNotice.current?.focus(); }, [receipt]);
  useEffect(() => { if (!checking && existing !== undefined) lookupNotice.current?.focus(); }, [checking, existing]);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!options || inFlight.current || receipt || outcome === "unknown" || outcome === "locked" ||
      outcome === "denied" || outcome === "conflict") return;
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
    if (!code || !name || !options.item_groups.includes(group) || !options.uoms.includes(uom) ||
      !Number.isFinite(rate) || rate <= 0 || (medication && (!options.medication_classes.includes(medicationClass) ||
        !Number.isFinite(strength) || strength <= 0 || !options.uoms.includes(strengthUnit) || !options.dosage_forms.includes(dosageForm)))) {
      setOutcome("rejected");
      return;
    }
    const input: ProductInput = {
      code, name, group, uom, price_list: options.price_list, rate,
      ...(medication
        ? { is_medication: true, medication_class: medicationClass, strength, strength_uom: strengthUnit, dosage_form: dosageForm }
        : { is_medication: false }),
    };
    const key = writeKey(code);
    setAttemptCode(code);
    setExisting(undefined);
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
    const isCurrent = captureClinicRequestContext();
    const signal = lifetime.current?.signal;
    inFlight.current = true;
    setBusy(true);
    setOutcome(undefined);
    const result = await createProduct(input);
    if (result.state !== "unknown") {
      try { localStorage.removeItem(key); } catch { /* Leave conservative guard. */ }
    }
    if (signal?.aborted || !isCurrent()) return;
    inFlight.current = false;
    setBusy(false);
    if (result.state === "created") {
      setReceipt(result.receipt);
      onCreated();
    } else setOutcome(result.state);
  }

  async function checkCatalog() {
    const signal = lifetime.current?.signal;
    if (!signal || checking) return;
    const isCurrent = captureClinicRequestContext();
    setChecking(true);
    const result = await readExistingProduct(attemptCode, signal).catch(() => null);
    if (signal.aborted || !isCurrent()) return;
    setExisting(result);
    setChecking(false);
  }

  const frozen = busy || outcome === "unknown" || outcome === "locked";
  const unavailable = !options?.item_groups.length || !options.uoms.length;
  function select(name: string, values: string[], onChange?: (value: string) => void) {
    return <label className="pc-field">
      <span className="pc-field__label" id={`${id}-${name}`}>{t(`productSetup.${name}`)}</span>
      <select required name={name} aria-labelledby={`${id}-${name}`} defaultValue="" onChange={(event) => onChange?.(event.target.value)}>
        <option value="" disabled>{t("productSetup.choose")}</option>
        {[...new Set(values)].map((value) => <option key={value}>{value}</option>)}
      </select>
    </label>;
  }
  return <Drawer title={t("productSetup.action")} onClose={() => { if (!busy) close(); }} footer={receipt
    ? <Button variant="primary" onClick={() => onEdit(receipt.item_code)}>{t("productEdit.action")}</Button>
    : options && !unavailable && <>
    <Button disabled={busy} onClick={close}>{t("action.cancel")}</Button>
    <Button form={id} type="submit" variant="primary" disabled={frozen || outcome === "denied" || outcome === "conflict"}>
      {t(busy ? "productSetup.creating" : "productSetup.create")}
    </Button>
  </>}>
    {receipt ? <div className="pc-stack product-setup-shell" ref={resultNotice} role="status" tabIndex={-1}>
      <p>{t("productSetup.created", { code: receipt.item_code })}</p>
      <p className="pc-note">{t("productSetup.noStock")}</p>
    </div> : !options ? <div className="pc-stack product-setup-shell">
      <p role={optionsState === "loading" ? "status" : "alert"}>{t(optionsState === "loading"
        ? "common.loading" : `productSetup.${optionsState}`)}</p>
      {optionsState === "unavailable" && <div><Button onClick={() => {
        setOptionsState("loading");
        setRevision((value) => value + 1);
      }}>{t("action.retry")}</Button></div>}
    </div> : unavailable ? <p className="product-setup-shell" role="status">{t("productSetup.noOptions")}</p> :
      <form id={id} onSubmit={(event) => void submit(event)} className="pc-stack product-setup-shell">
        <p className="pc-note">{t("productSetup.noStock")}</p>
        <fieldset className="product-setup-fields product-setup-identity" disabled={frozen}>
          <legend>{t("productSetup.product")}</legend>
          <label className="pc-field product-setup-full-on-phone"><span className="pc-field__label">{t("productSetup.code")}</span>
            <input name="code" required onChange={(event) => {
              if (outcome === "conflict" && event.target.value.trim().toUpperCase() !== attemptCode.toUpperCase()) setOutcome(undefined);
              setExisting(undefined);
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
          <legend>{t("productSetup.medication")}</legend>
          <label className="product-setup-toggle">
            <input type="checkbox" checked={medication} onChange={(event) => setMedication(event.target.checked)}
              disabled={!options.medication_classes.length || !options.dosage_forms.length} />
            {t("productSetup.orderable")}
          </label>
          {(!options.medication_classes.length || !options.dosage_forms.length) &&
            <p className="pc-note">{t("productSetup.noMedicationOptions")}</p>}
          {medication && <>
            {select("medication_class", options.medication_classes)}
            <label className="pc-field"><span className="pc-field__label">{t("productSetup.strength")}</span>
              <input name="strength" type="number" min="0" step="any" required /></label>
            {select("strength_uom", options.uoms)}
            {select("dosage_form", options.dosage_forms)}
          </>}
        </fieldset>
        {outcome && <p ref={alert} className="pc-error" role="alert" tabIndex={-1}>{t(`productSetup.${outcome}`)}</p>}
        {(outcome === "unknown" || outcome === "conflict") && <div>
          <Button disabled={checking} onClick={() => void checkCatalog()}>{t(checking ? "common.loading" : "productSetup.check")}</Button>
        </div>}
        {existing !== undefined && <p ref={lookupNotice} role="status" tabIndex={-1}>{existing ? t("productSetup.found", {
          code: existing.item_code, name: existing.item_name, unit: existing.stock_uom,
        }) : t("productSetup.notConfirmed")}</p>}
      </form>}
  </Drawer>;
}
