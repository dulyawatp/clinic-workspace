import { Fragment, useEffect, useId, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Button, Card } from "../../design/components";
import { captureClinicRequestContext } from "../../transport/native/frappe";
import {
  loadTransferSetup, saveTransferSetup, type TransferSetup, type TransferSetupAction,
} from "../../transport/native/payment-settings";
import "./payment-account-settings.css";

const key = (suffix: string) => `transferSettings.${suffix}`;

const actionLabels = {
  set_default: "setDefault", create_bank: "createBank", create_group: "createGroup",
  create_ledger: "createLedger", create_destination: "createDestination",
} as const;
type EditableAction = keyof typeof actionLabels;
type Choice = { value: string; label: string };
type Review = { action: TransferSetupAction; title: string; fields: [string, string][] };
const choices = (names: string[]): Choice[] => names.map((name) => ({ value: name, label: name }));

function SearchChoice({ label, options, value, onChange }: {
  label: string; options: Choice[]; value: string; onChange: (value: string) => void;
}) {
  const { t } = useTranslation();
  const [query, setQuery] = useState("");
  const normal = (text: string) => text.normalize("NFC").trim().toLowerCase();
  const visible = options.filter((option) => normal(option.label).includes(normal(query)));
  return (
    <div className="pc-stack transfer-account-settings__choice">
      <label className="pc-field">
        <span className="pc-field__label">{t(key("searchChoice"), { field: label })}</span>
        <input type="search" value={query} autoComplete="off" onChange={(event) => {
          const next = event.target.value;
          setQuery(next);
          if (!options.some((option) => option.value === value && normal(option.label).includes(normal(next)))) onChange("");
        }} />
      </label>
      <label className="pc-field">
        <span className="pc-field__label">{label}</span>
        <select required value={value} onChange={(event) => onChange(event.target.value)}>
          <option value="" disabled>{t(key("choose"))}</option>
          {visible.map((option) => <option key={option.value} value={option.value}>{option.label}</option>)}
        </select>
      </label>
      {!visible.length && <p className="pc-note" role="status">{t(key("noMatches"))}</p>}
    </div>
  );
}

function TransferEditor({ action, setup, defaults, ledgers, onReview, onCancel }: {
  action: EditableAction; setup: TransferSetup; defaults: Choice[]; ledgers: Choice[];
  onReview: (review: Review) => void; onCancel: () => void;
}) {
  const { t } = useTranslation();
  const [selection, setSelection] = useState("");
  const [bank, setBank] = useState("");
  const [name, setName] = useState("");
  const target = action === "set_default" ? { label: "destination", options: defaults }
    : action === "create_destination" ? { label: "ledger", options: ledgers }
    : action === "create_group" || action === "create_ledger" ? { label: "parent", options: choices(setup.groups) } : null;
  const selected = target?.options.find((option) => option.value === selection);
  const nameLabel = action === "create_bank" ? "bankName" : action === "create_group" ? "groupName"
    : action === "create_ledger" ? "ledgerName" : "destinationName";
  const cleanName = name.trim();
  const valid = (!target || selected) && (action === "set_default" || cleanName !== "") &&
    (action !== "create_destination" || setup.banks.includes(bank));
  return (
    <form className="pc-stack" onSubmit={(event) => {
      event.preventDefault();
      if (!valid) return;
      const fields: Review["fields"] = [];
      if (target && selected) fields.push([target.label, selected.label]);
      if (action === "create_destination") fields.push(["bank", bank]);
      if (action !== "set_default") fields.push([nameLabel, cleanName]);
      onReview({ title: actionLabels[action], fields, action:
        action === "set_default" ? { action, destination: selection }
          : action === "create_bank" ? { action, bank_name: cleanName }
          : action === "create_destination" ? { action, account: selection, bank, account_name: cleanName }
          : { action, parent: selection, account_name: cleanName },
      });
    }}>
      {action === "set_default" && <p className="pc-note">{t(key("defaultGroupHint"))}</p>}
      {action !== "set_default" && <p className="pc-note">{t(key("nameHint"))}</p>}
      <div className="pc-field-grid transfer-account-settings__fields">
        {target && <SearchChoice label={t(key(target.label))} options={target.options} value={selection} onChange={setSelection} />}
        {action === "create_destination" && <SearchChoice label={t(key("bank"))} options={choices(setup.banks)} value={bank} onChange={setBank} />}
        {action !== "set_default" && (
          <label className="pc-field">
            <span className="pc-field__label">{t(key(nameLabel))}</span>
            <input value={name} onChange={(event) => setName(event.target.value)} maxLength={140} required />
          </label>
        )}
      </div>
      <div className="pc-row">
        <Button onClick={onCancel}>{t("paymentSettings.cancel")}</Button>
        <Button type="submit" variant="primary" disabled={!valid}>{t("paymentSettings.review")}</Button>
      </div>
    </form>
  );
}

export function TransferAccountSettings() {
  const { t } = useTranslation();
  const headingId = useId();
  const loadId = useId();
  const heading = useRef<HTMLHeadingElement>(null);
  const opener = useRef("");
  const pending = useRef(false);
  const [setup, setSetup] = useState<TransferSetup | null>(null);
  const [editor, setEditor] = useState<EditableAction | null>(null);
  const [review, setReview] = useState<Review | null>(null);
  const [busy, setBusy] = useState<"loading" | "saving" | null>(null);
  const [loaded, setLoaded] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const editing = editor !== null;
  const reviewing = review !== null;
  useEffect(() => {
    if (editing || reviewing) heading.current?.focus();
    else if (opener.current) {
      (document.getElementById(opener.current) ?? document.getElementById(loadId))?.focus();
      opener.current = "";
    }
  }, [editing, reviewing, loadId]);

  async function load() {
    if (pending.current) return;
    const current = captureClinicRequestContext();
    pending.current = true;
    setBusy("loading");
    setSetup(null);
    setError(null);
    setSaved(false);
    const result = await loadTransferSetup();
    if (current()) {
      setLoaded(true);
      if (result.ok) setSetup(result.value);
      else setError(`loadError.${result.reason}`);
    }
    setBusy(null);
    pending.current = false;
  }

  async function save() {
    if (!setup || !review || pending.current) return;
    const current = captureClinicRequestContext();
    pending.current = true;
    setBusy("saving");
    const result = await saveTransferSetup({ company: setup.company, revision: setup.revision, ...review.action });
    setReview(null);
    setEditor(null);
    setSetup(current() && result.ok ? result.value : null);
    if (current()) {
      if (result.ok) setSaved(true);
      else setError(`saveError.${result.reason}`);
    }
    setBusy(null);
    pending.current = false;
  }

  function start(trigger: HTMLElement) {
    opener.current = trigger.id;
    setSaved(false);
  }

  const defaults = setup?.destinations
    .filter((row) => row.enabled && row.name !== setup.default_destination)
    .map((row) => ({ value: row.name, label: row.label })) ?? [];
  const ledgers = setup?.ledgers.filter((row) => !setup.destinations.some((destination) => destination.account === row.name))
    .map((row) => ({ value: row.name, label: `${row.name} · ${row.parent}` })) ?? [];
  const actions: [EditableAction, boolean][] = setup ? [
    ["set_default", setup.can_write && defaults.length > 0],
    ["create_destination", setup.can_create_destination && ledgers.length > 0 && setup.banks.length > 0],
    ["create_ledger", setup.can_create_ledger && setup.groups.length > 0],
    ["create_group", setup.can_create_ledger && setup.groups.length > 0],
    ["create_bank", setup.can_create_bank],
  ] : [];
  const overview = setup && !editor && !review;
  return (
    <Card title={t(key("title"))} hint={t(key("intro"))}>
      <div className="pc-stack transfer-account-settings">
        {!editor && !review && (
          <div className="pc-row">
            <Button id={loadId} onClick={() => void load()} disabled={busy !== null} variant={setup ? "secondary" : "primary"}>
              {t(key(loaded ? "reload" : "load"))}
            </Button>
            {setup && <p className="pc-status-line">{setup.company} · {setup.currency}</p>}
          </div>
        )}
        {busy && <p className="pc-status-line" role="status">{t(key(busy))}</p>}
        {saved && <p className="pc-status-line" role="status">{t(key("saved"))}</p>}
        {error && <p className="pc-error" role="alert">{t(key(error))}</p>}
        {overview && (
          <>
            {!setup.default_destination && <p className="pc-note">{t(key("noDefault"))}</p>}
            {setup.destinations.length ? (
              <ul className="payment-account-settings__methods transfer-account-settings__destinations">
                {setup.destinations.map((row) => (
                  <li className="payment-account-settings__method" key={row.name}>
                    <div className="payment-account-settings__summary">
                      <h3>{row.label}</h3>
                      <p className="pc-status-line">{row.account}</p>
                    </div>
                    <div className="pc-row transfer-account-settings__row-actions">
                      {row.name === setup.default_destination && <strong>{t(key("defaultStatus"))}</strong>}
                      <span className="pc-status-line">{t(key(row.enabled ? "enabled" : "disabled"))}</span>
                      {setup.can_toggle_destination && (!row.enabled || row.name !== setup.default_destination) && (
                        <Button id={`${headingId}-destination-${row.name}`} aria-label={t(key(row.enabled ? "disableFor" : "enableFor"), { name: row.label })}
                          onClick={(event) => {
                            start(event.currentTarget);
                            setReview({
                              title: row.enabled ? "disable" : "enable", fields: [["destination", row.label]],
                              action: { action: "set_destination_enabled", destination: row.name, enabled: !row.enabled },
                            });
                          }}>
                          {t(key(row.enabled ? "disable" : "enable"))}
                        </Button>
                      )}
                    </div>
                  </li>
                ))}
              </ul>
            ) : <p className="pc-note">{t(key("noDestinations"))}</p>}
            {!setup.can_write && !setup.can_create_bank && !setup.can_create_ledger &&
              !setup.can_create_destination && !setup.can_toggle_destination
              ? <p className="pc-note">{t(key("readOnly"))}</p>
              : <div className="pc-row">
                {actions.filter(([, allowed]) => allowed).map(([action]) => (
                  <Button key={action} id={`${headingId}-${action}`} variant={action === "set_default" ? "primary" : "secondary"}
                    onClick={(event) => { start(event.currentTarget); setEditor(action); }}>
                    {t(key(actionLabels[action]))}
                  </Button>
                ))}
              </div>}
          </>
        )}
        {setup && (editor || review) && (
          <section className="pc-stack payment-account-settings__editor" aria-labelledby={headingId}>
            <h3 id={headingId} ref={heading} tabIndex={-1}>
              {t(key(editor && !review ? actionLabels[editor] : "reviewTitle"))}
            </h3>
            <div hidden={review !== null}>
              {editor && <TransferEditor action={editor} setup={setup} defaults={defaults} ledgers={ledgers}
                onReview={setReview} onCancel={() => setEditor(null)} />}
            </div>
            {review && (
              <>
                <p className="pc-status-line">{t(key(review.title))}</p>
                {review.action.action === "set_default" && <p className="pc-note">{t(key("defaultGroupHint"))}</p>}
                <dl className="payment-account-settings__review">
                  <dt>{t("paymentSettings.company")}</dt><dd>{setup.company} · {setup.currency}</dd>
                  {review.fields.map(([field, value]) => (
                    <Fragment key={field}>
                      <dt>{t(key(field))}</dt><dd>{value}</dd>
                    </Fragment>
                  ))}
                </dl>
                <div className="pc-row">
                  <Button disabled={busy !== null} onClick={() => setReview(null)}>
                    {t(editor ? "paymentSettings.back" : "paymentSettings.cancel")}
                  </Button>
                  <Button variant="primary" disabled={busy !== null} onClick={() => void save()}>{t("paymentSettings.confirm")}</Button>
                </div>
              </>
            )}
          </section>
        )}
      </div>
    </Card>
  );
}
