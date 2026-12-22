import { useEffect, useId, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Button, Card } from "../../design/components";
import { captureClinicRequestContext } from "../../transport/native/frappe";
import {
  loadPaymentSettings,
  type PaymentMethod,
  type PaymentSettings,
  type PaymentSettingsChange,
  savePaymentSettings,
} from "../../transport/native/payment-settings";
import "./payment-account-settings.css";

type Draft = {
  method: PaymentMethod;
  action: "link" | "create";
  choice: string;
  name: string;
};

export function PaymentAccountSettings() {
  const { t } = useTranslation();
  const headingId = useId();
  const heading = useRef<HTMLHeadingElement>(null);
  const pending = useRef(false);
  const [settings, setSettings] = useState<PaymentSettings | null>(null);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [review, setReview] = useState<PaymentSettingsChange | null>(null);
  const [busy, setBusy] = useState<"load" | "save" | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState<string | null>(null);

  const editing = draft !== null;
  const reviewing = review !== null;
  useEffect(() => {
    if (editing) heading.current?.focus();
  }, [editing, reviewing]);

  const modeLabel = (mode: PaymentMethod["mode"]) =>
    t(mode === "Cash" ? "paymentSettings.cash" : "paymentSettings.card");
  const target = draft?.action === "link" ? draft.method.accounts : draft?.method.parents;
  const valid = draft && target?.includes(draft.choice) &&
    (draft.action === "link" ? draft.choice !== draft.method.account : draft.name.trim() !== "");

  async function load() {
    if (pending.current) return;
    pending.current = true;
    setBusy("load");
    setSettings(null);
    setError(null);
    setSaved(null);
    const result = await loadPaymentSettings();
    if (result.ok) setSettings(result.value);
    else setError(`paymentSettings.loadError.${result.reason}`);
    setBusy(null);
    pending.current = false;
  }

  function open(method: PaymentMethod, action: Draft["action"]) {
    setDraft({ method, action, choice: "", name: "" });
    setSaved(null);
  }

  function close() {
    setDraft(null);
    setReview(null);
  }

  async function save() {
    if (!review || pending.current) return;
    pending.current = true;
    setBusy("save");
    const current = captureClinicRequestContext();
    const result = await savePaymentSettings(review);
    close();
    setSettings(null);
    if (result.ok && current()) {
      setSaved(result.value.account);
      const refreshed = await loadPaymentSettings();
      if (refreshed.ok) setSettings(refreshed.value);
      else setError(refreshed.reason === "forbidden" ? "paymentSettings.savedRefreshForbidden" : "paymentSettings.savedRefreshFailed");
    } else {
      setError(`paymentSettings.saveError.${result.ok ? "unavailable" : result.reason}`);
    }
    setBusy(null);
    pending.current = false;
  }

  return (
    <Card title={t("paymentSettings.title")} hint={t("paymentSettings.intro")}>
      <div className="pc-stack">
        {!draft && (
          <div className="pc-row">
            <Button onClick={() => void load()} disabled={busy !== null}
              variant={settings ? "secondary" : "primary"}>
              {t(settings ? "paymentSettings.reload" : "paymentSettings.load")}
            </Button>
            {settings && <p className="pc-status-line">{settings.company} · {settings.currency}</p>}
          </div>
        )}
        {busy && <p className="pc-status-line" role="status">{t(busy === "load" ? "paymentSettings.loading" : "paymentSettings.saving")}</p>}
        {saved && <p className="pc-status-line" role="status">{t("paymentSettings.saved", { account: saved })}</p>}
        {error && <p className="pc-error" role="alert">{t(error)}</p>}
        {settings && !draft && (
          settings.methods.length ? (
            <div className="payment-account-settings__methods">
              {settings.methods.map((method) => {
                const name = modeLabel(method.mode);
                const canLink = method.accounts.some((account) => account !== method.account);
                const canCreate = method.can_create && method.parents.length > 0;
                return (
                  <div className="payment-account-settings__method" key={method.mode}>
                    <div className="payment-account-settings__summary">
                      <h3>{name}</h3>
                      <p className="pc-status-line">{method.account
                        ? t("paymentSettings.linked", { account: method.account })
                        : t("paymentSettings.unlinked")}</p>
                    </div>
                    {!method.enabled ? <p className="pc-note">{t("paymentSettings.disabled")}</p>
                      : !method.can_write ? <p className="pc-note">{t("paymentSettings.readOnly")}</p>
                      : !canLink && !canCreate ? <p className="pc-note">{t("paymentSettings.noChoices")}</p>
                      : (
                        <div className="pc-row">
                          {canLink && <Button onClick={() => open(method, "link")} aria-label={t("paymentSettings.linkFor", { mode: name })}>{t("paymentSettings.link")}</Button>}
                          {canCreate && <Button onClick={() => open(method, "create")} aria-label={t("paymentSettings.createFor", { mode: name })}>{t("paymentSettings.create")}</Button>}
                        </div>
                      )}
                  </div>
                );
              })}
            </div>
          ) : <p className="pc-note">{t("paymentSettings.noMethods")}</p>
        )}
        {settings && draft && (
          <section className="pc-stack payment-account-settings__editor" aria-labelledby={headingId}>
            <h3 tabIndex={-1} ref={heading} id={headingId}>
              {t(review ? "paymentSettings.reviewTitle" : draft.action === "link" ? "paymentSettings.linkFor" : "paymentSettings.createFor",
                { mode: modeLabel(draft.method.mode) })}
            </h3>
            {review ? (
              <>
                <dl className="payment-account-settings__review">
                  <dt>{t("paymentSettings.company")}</dt><dd>{settings.company} · {settings.currency}</dd>
                  <dt>{t("paymentSettings.method")}</dt><dd>{modeLabel(draft.method.mode)}</dd>
                  <dt>{t("paymentSettings.current")}</dt><dd>{draft.method.account ?? t("paymentSettings.unlinked")}</dd>
                  {"account" in review ? (
                    <><dt>{t("paymentSettings.account")}</dt><dd>{review.account}</dd></>
                  ) : (
                    <>
                      <dt>{t("paymentSettings.parent")}</dt><dd>{review.parent}</dd>
                      <dt>{t("paymentSettings.accountName")}</dt><dd>{review.account_name}</dd>
                    </>
                  )}
                </dl>
                <p className="pc-status-line">{t("account" in review ? "paymentSettings.reviewLink" : "paymentSettings.reviewCreate")}</p>
                <div className="pc-row">
                  <Button disabled={busy !== null} onClick={() => setReview(null)}>{t("paymentSettings.back")}</Button>
                  <Button variant="primary" disabled={busy !== null} onClick={() => void save()}>{t("paymentSettings.confirm")}</Button>
                </div>
              </>
            ) : (
              <form className="pc-stack" onSubmit={(event) => {
                event.preventDefault();
                if (!valid) return;
                const { mode, modified } = draft.method;
                const selection = draft.action === "link" ? { account: draft.choice }
                  : { parent: draft.choice, account_name: draft.name.trim() };
                setReview({ company: settings.company, mode, modified, ...selection });
              }}>
                <p className="pc-status-line">{draft.action === "link"
                  ? t("paymentSettings.pickAccount")
                  : t(draft.method.type === "Bank" ? "paymentSettings.pickBankGroup" : "paymentSettings.pickCashGroup")}</p>
                <div className="pc-field-grid">
                  <label className="pc-field">
                    <span className="pc-field__label">{t(draft.action === "link" ? "paymentSettings.account" : "paymentSettings.parent")}</span>
                    <select value={draft.choice} onChange={(event) => setDraft({ ...draft, choice: event.target.value })} required>
                      <option value="" disabled>{t(draft.action === "link" ? "paymentSettings.chooseAccount" : "paymentSettings.chooseParent")}</option>
                      {target?.filter((choice) => draft.action === "create" || choice !== draft.method.account).map((choice) =>
                        <option key={choice} value={choice}>{choice}</option>)}
                    </select>
                  </label>
                  {draft.action === "create" && (
                    <label className="pc-field">
                      <span className="pc-field__label">{t("paymentSettings.accountName")}</span>
                      <input value={draft.name} onChange={(event) => setDraft({ ...draft, name: event.target.value })} maxLength={140} required />
                    </label>
                  )}
                </div>
                <div className="pc-row">
                  <Button onClick={close}>{t("paymentSettings.cancel")}</Button>
                  <Button type="submit" variant="primary" disabled={!valid}>{t("paymentSettings.review")}</Button>
                </div>
              </form>
            )}
          </section>
        )}
      </div>
    </Card>
  );
}
