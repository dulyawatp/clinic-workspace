import { useId, useLayoutEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Button } from "../../design/components";
import { captureClinicRequestContext } from "../../transport/native/frappe";
import { viewPurchaseOrder } from "../../transport/native/purchase-draft";
import {
  NativePurchaseOrderActionsError,
  type PurchaseOrderDraft,
  readPurchaseOrderDraft,
  savePurchaseOrderDraftChanges,
  submitExistingPurchaseOrderDraft,
} from "../../transport/native/purchase-order-actions";
import { readPurchasePermission } from "../../transport/native/purchase-permission";

type Action = "load" | "save" | "submit" | "observe";
type LineValues = { qty: string; rate: string };
type Message = "saved" | "submitted" | "invalid" | "forbidden" | "unavailable" | "conflict" | "uncertain";
const observedStates = ["status.draft", "status.submitted", "status.cancelled"] as const;

export function EnrolledPurchaseOrderActions({
  canEdit,
  canSubmit,
}: {
  canEdit: boolean;
  canSubmit: boolean;
}) {
  const { t } = useTranslation();
  const id = useId();
  const [target, setTarget] = useState("");
  const [draft, setDraft] = useState<PurchaseOrderDraft | null>(null);
  const [values, setValues] = useState<LineValues[]>([]);
  const [busy, setBusy] = useState<Action | null>(null);
  const [message, setMessage] = useState<Message | null>(null);
  const [hold, setHold] = useState<"conflict" | "uncertain" | null>(null);
  const [observation, setObservation] = useState<(typeof observedStates)[number] | "unavailable" | null>(null);
  const request = useRef<AbortController | null>(null);
  const targetInput = useRef<HTMLInputElement>(null);

  useLayoutEffect(() => {
    return () => request.current?.abort();
  }, []);

  function review(snapshot: PurchaseOrderDraft | null) {
    setDraft(snapshot);
    setValues(snapshot?.items.map(({ qty, rate }) => ({ qty: String(qty), rate: String(rate) })) ?? []);
  }

  const changes = draft?.items.map(({ line_id }, index) => ({
    line_id,
    qty: Number(values[index]?.qty),
    rate: Number(values[index]?.rate),
  })) ?? [];
  const dirty = draft?.items.some(({ qty, rate }, index) =>
    changes[index]?.qty !== qty || changes[index]?.rate !== rate);
  const valid = changes.every(({ qty, rate }) =>
    Number.isFinite(qty) && qty > 0 && Number.isFinite(rate) && rate > 0);

  function chooseAnother() {
    if (request.current || hold !== "conflict") return;
    setTarget("");
    review(null);
    setHold(null);
    setMessage(null);
    targetInput.current?.focus();
  }

  async function run(action: Action) {
    if (request.current || (action === "observe" ? hold !== "uncertain" : hold === "uncertain")) return;
    if (action === "load" && dirty && !hold) return;
    const orderId = target.trim();
    if (!orderId) {
      setMessage("invalid");
      return;
    }
    if (action === "observe" && draft?.purchase_order !== orderId) return;
    if ((action === "save" || action === "submit") && (
      hold || !draft || draft.purchase_order !== orderId ||
      (action === "save" ? !canEdit || !dirty || !valid : !canSubmit || dirty)
    )) return;

    const controller = new AbortController();
    const { signal } = controller;
    const isCurrent = captureClinicRequestContext();
    request.current = controller;
    setBusy(action);
    if (action === "observe") setObservation(null);
    else setMessage(null);
    let dispatched = false;
    try {
      if (action === "observe") {
        const current = await viewPurchaseOrder(orderId);
        if (!signal.aborted) {
          setObservation(isCurrent() && current.purchase_order_id === orderId
            ? observedStates[current.docstatus] ?? "unavailable"
            : "unavailable");
        }
        return;
      }
      if (action === "load") {
        const loaded = await readPurchaseOrderDraft(orderId, signal);
        if (!signal.aborted && isCurrent()) {
          review(loaded);
          setHold(null);
        }
        return;
      }
      if (!draft) return;
      const permission = action === "save" ? "write" : "submit";
      const allowed = await readPurchasePermission("Purchase Order", permission, orderId, signal);
      if (signal.aborted) return;
      if (!allowed || !isCurrent()) {
        setMessage("forbidden");
        return;
      }
      const reviewed = { purchase_order: orderId, modified: draft.modified };
      dispatched = true;
      if (action === "save") {
        const saved = await savePurchaseOrderDraftChanges({ ...reviewed, items: changes }, signal);
        if (!signal.aborted && isCurrent()) {
          review(saved);
          setMessage("saved");
        }
      } else {
        await submitExistingPurchaseOrderDraft(reviewed, signal);
        if (!signal.aborted && isCurrent()) {
          review(null);
          setMessage("submitted");
        }
      }
      if (!signal.aborted && !isCurrent()) {
        setHold("uncertain");
        setMessage("uncertain");
      }
    } catch (failure) {
      if (signal.aborted) return;
      if (action === "observe") {
        setObservation("unavailable");
        return;
      }
      const kind = failure instanceof NativePurchaseOrderActionsError ? failure.kind : "uncertain";
      if (kind === "conflict") {
        setHold("conflict");
        setMessage("conflict");
      } else if (dispatched && (kind === "uncertain" || kind === "unavailable")) {
        setHold("uncertain");
        setMessage("uncertain");
      } else {
        if (action === "load" && !hold) review(null);
        setMessage(kind === "forbidden" || kind === "auth" ? "forbidden" : kind === "validation" ? "invalid" : "unavailable");
      }
    } finally {
      request.current = null;
      if (!signal.aborted) setBusy(null);
    }
  }

  const complete = message === "saved" || message === "submitted";

  return (
    <section className="admin-write" aria-labelledby={`${id}-title`} data-testid="enrolled-purchase-order-actions">
      <h3 id={`${id}-title`}>{t("purchaseActions.title")}</h3>
      <p className="pc-note">{t("purchaseActions.note")}</p>
      <form onSubmit={(event) => {
        event.preventDefault();
        void run("load");
      }}>
        <div className="admin-write-fields">
          <div className="admin-write-field">
            <label htmlFor={`${id}-target`}>{t("purchaseActions.order")}</label>
            <input
              id={`${id}-target`}
              ref={targetInput}
              value={target}
              maxLength={140}
              required
              disabled={!!busy}
              readOnly={!!hold}
              onChange={(event) => {
                setTarget(event.target.value);
                review(null);
                setMessage(null);
              }}
            />
          </div>
        </div>
        <div className="ops-form__actions">
          <Button type="submit" disabled={!!busy || hold === "uncertain" || !target.trim() || (!!dirty && !hold)}>
            {t(hold === "conflict" ? "purchaseActions.reload" : "purchaseActions.load")}
          </Button>
        </div>
      </form>
      {draft ? (
        <>
          <p className="pc-note">{t("purchaseActions.supplier")}: <strong>{draft.supplier}</strong></p>
          {draft.items.map(({ line_id, item_code }, index) => (
            <fieldset className="admin-write-field" key={line_id} disabled={!!busy || !!hold} style={{ minInlineSize: 0 }}>
              <legend style={{ overflowWrap: "anywhere" }}><span>{item_code}</span> · <span>{line_id}</span></legend>
              <div className="admin-write-fields">
                {(["qty", "rate"] as const).map((field) => (
                  <div className="admin-write-field" key={field}>
                    {canEdit ? (
                      <>
                        <label htmlFor={`${id}-${index}-${field}`}>{t(`purchaseActions.${field}`, { line: line_id })}</label>
                        <input
                          id={`${id}-${index}-${field}`}
                          type="number"
                          step="any"
                          value={values[index]?.[field] ?? ""}
                          onChange={(event) => {
                            const value = event.target.value;
                            setValues((latest) => latest.map((line, i) =>
                              i === index ? { ...line, [field]: value } : line));
                            setMessage(null);
                          }}
                        />
                      </>
                    ) : <p>{t(`purchaseActions.${field}`, { line: line_id })}: {values[index]?.[field]}</p>}
                  </div>
                ))}
              </div>
            </fieldset>
          ))}
          <div className="ops-form__actions">
            {canEdit ? (
              <Button type="button" disabled={!!busy || !!hold || !dirty || !valid} onClick={() => void run("save")}>
                {t("purchaseActions.save")}
              </Button>
            ) : null}
            {canSubmit ? (
              <Button type="button" disabled={!!busy || !!hold || !!dirty} onClick={() => void run("submit")}>
                {t("purchaseActions.submit")}
              </Button>
            ) : null}
          </div>
        </>
      ) : null}
      {busy ? <p role="status" className="pc-note">{t("purchaseActions.working")}</p> : null}
      {message ? (
        <p role={complete ? "status" : "alert"} className={complete ? "ops-note" : "pc-error"}>
          {t(`purchaseActions.${message}`, { id: target.trim() })}
        </p>
      ) : null}
      {hold ? (
        <div className="ops-form__actions">
          {hold === "conflict" ? (
            <Button type="button" disabled={!!busy} onClick={chooseAnother}>
              {t("purchaseActions.chooseAnother")}
            </Button>
          ) : (
            <Button type="button" disabled={!!busy} onClick={() => void run("observe")}>
              {t("purchaseActions.checkStatus")}
            </Button>
          )}
        </div>
      ) : null}
      {observation ? (
        <p role="status" className="pc-note">
          {observation === "unavailable" ? t("purchaseActions.statusUnavailable") : t("purchaseActions.observedStatus", {
            id: target.trim(),
            status: t(observation),
          })}
        </p>
      ) : null}
    </section>
  );
}
