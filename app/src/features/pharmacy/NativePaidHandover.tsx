import { type FormEvent, useCallback, useEffect, useId, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Button, Card } from "../../design/components";
import {
  confirmPaidHandover, type HandoverLookup, isHandoverInvoice, readPaidHandoverStatus, reviewPaidHandover,
} from "../../transport/native/dispensing";
import { captureClinicRequestContext } from "../../transport/native/frappe";
import { PickLotAllocation } from "./PickLotPreview";

type Ready = Extract<Awaited<ReturnType<typeof reviewPaidHandover>>, { state: "ready" }>;
type Result = Awaited<ReturnType<typeof confirmPaidHandover>>;
type Pending = {
  identity: HandoverLookup;
  controller: AbortController;
  isCurrent: () => boolean;
  statusStarted: boolean;
  outcome?: Result;
};
type View =
  | { state: "reviewing" | "reviewError" | "confirming" }
  | { state: "ready"; review: Ready; isCurrent: () => boolean }
  | { state: "result"; result: Result };

const visible = () => document.visibilityState !== "hidden";
const facts = ["patient_name", "medication", "item_code", "quantity", "stock_uom", "warehouse"] as const;

export function NativePaidHandover() {
  const { t } = useTranslation();
  const copy = (key: string) => t(`paidHandover.${key}`);
  const id = useId();
  const [invoice, setInvoice] = useState("");
  const [view, setView] = useState<View | null>(null);
  const [checked, setChecked] = useState<string[]>([]);
  const reviewingRequest = useRef<AbortController | null>(null);
  const pending = useRef<Pending | null>(null);
  const feedback = useRef<HTMLDivElement>(null);
  // Session-local guard: a new read must not make an attempted write replayable.
  const attempted = useRef(new Set<string>());
  const confirming = view?.state === "confirming";
  const reviewing = view?.state === "reviewing";
  const valid = isHandoverInvoice(invoice);

  const settle = useCallback(function settlePending() {
    const entry = pending.current;
    if (!entry) return;
    if (!entry.isCurrent()) {
      entry.controller.abort();
      pending.current = null;
      setInvoice("");
      setView(null);
      return;
    }
    if (!visible()) return;
    setInvoice(entry.identity.invoice);
    if (!entry.outcome) {
      setView({ state: "confirming" });
      return;
    }
    if (entry.outcome.state === "unavailable" && !entry.statusStarted) {
      // Reserve the one status call before dispatch; further visibility events
      // share this operation and never resend either POST.
      entry.statusStarted = true;
      delete entry.outcome;
      setView({ state: "confirming" });
      void readPaidHandoverStatus(entry.identity, entry.controller.signal)
        .then((result) => {
          if (pending.current !== entry) return;
          entry.outcome = result;
          settlePending();
        });
      return;
    }
    pending.current = null;
    setView({ state: "result", result: entry.outcome });
  }, []);

  useEffect(() => {
    function cancelReview() {
      reviewingRequest.current?.abort();
      reviewingRequest.current = null;
    }
    function onVisibilityChange() {
      if (visible()) {
        settle();
        return;
      }
      cancelReview();
      setInvoice("");
      setView(null);
      setChecked([]);
      settle();
    }
    document.addEventListener("visibilitychange", onVisibilityChange);
    return () => {
      document.removeEventListener("visibilitychange", onVisibilityChange);
      cancelReview();
      pending.current?.controller.abort();
      pending.current = null;
    };
  }, [settle]);

  useEffect(() => {
    if (confirming) feedback.current?.focus();
  }, [confirming]);

  function edit(value: string) {
    if (pending.current) return;
    reviewingRequest.current?.abort();
    reviewingRequest.current = null;
    setInvoice(value);
    setView(null);
    setChecked([]);
  }

  async function review(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (reviewingRequest.current || pending.current || !valid || !visible()) return;
    const controller = new AbortController();
    const isCurrent = captureClinicRequestContext();
    reviewingRequest.current = controller;
    setChecked([]);
    setView({ state: "reviewing" });
    const result = await reviewPaidHandover(invoice, controller.signal);
    if (reviewingRequest.current !== controller) return;
    reviewingRequest.current = null;
    setView(!isCurrent() || !visible() ? null : result.state === "ready"
      ? { state: "ready", review: result, isCurrent }
      : { state: "reviewError" });
  }

  const result = view?.state === "result" ? view.result : null;
  const ready = view?.state === "ready" && view.isCurrent() ? view.review : null;
  const eligible = ready?.rows.filter(({ request }) => !attempted.current.has(request)) ?? [];
  const selected = eligible.filter(({ request }) => checked.includes(request));
  const allChecked = eligible.length > 0 && selected.length === eligible.length;
  const badInvoice = invoice.length > 0 && !valid;

  function confirm() {
    if (reviewingRequest.current || pending.current || !visible() || view?.state !== "ready" ||
        invoice !== view.review.invoice) return;
    if (!view.isCurrent()) {
      edit("");
      return;
    }
    if (selected.some(({ request }) => attempted.current.has(request))) return;
    const selections = selected.map(({ request, review_token }) => ({ request, review_token }));
    const [first] = selections;
    if (!first) return;
    const grouped = selections.length > 1;
    const identity = grouped
      ? { invoice, requests: selections.map(({ request }) => request) }
      : { invoice, request: first.request };
    const evidence = grouped ? { invoice, selections } : { invoice, ...first };
    const { isCurrent } = view;
    const entry: Pending = { identity, isCurrent, controller: new AbortController(), statusStarted: false };
    pending.current = entry;
    for (const { request } of selections) attempted.current.add(request);
    setChecked([]);
    // Drop every review token. Handing over another line needs a fresh manual review.
    setView({ state: "confirming" });
    void confirmPaidHandover(evidence, entry.controller.signal)
      .then((result) => {
        if (pending.current !== entry) return;
        entry.outcome = result;
        settle();
      });
  }

  return (
    <Card title={copy("title")} hint={copy("hint")}>
      <div className="pc-stack paid-handover">
        <form className="paid-handover__action" onSubmit={review}>
          <label className="pc-field paid-handover__invoice">
            <span className="pc-field__label">{copy("invoice")}</span>
            <input value={invoice} onChange={(event) => edit(event.target.value)}
              readOnly={confirming} required autoComplete="off" spellCheck={false} autoCapitalize="none" dir="auto"
              aria-invalid={badInvoice || undefined} aria-describedby={badInvoice ? `${id}-invoice-error` : undefined} />
          </label>
          <Button type="submit" disabled={!valid || reviewing || confirming}>{copy("review")}</Button>
        </form>
        {badInvoice && <p className="pc-note" id={`${id}-invoice-error`}>{copy("invalidInvoice")}</p>}

        <div ref={feedback} tabIndex={-1} className="paid-handover__feedback">
          <div role="status" aria-atomic="true">
            {reviewing && <p className="pc-note">{copy("reviewing")}</p>}
            {confirming && <p className="pc-note">{copy("confirming")}</p>}
            {ready && <p className="pc-note">{copy(ready.rows.length ? "ready" : "empty")}</p>}
            {result?.state === "delivered" && (
              <>
                <p><strong>{copy("recorded")}</strong>{" "}
                  {"request" in result ? <bdi>{result.request}</bdi> : result.requests.map((request, index) => (
                    <span key={request}>{index > 0 && ", "}<bdi>{request}</bdi></span>
                  ))}
                </p>
                <p>{copy("deliveryNote")} <strong><bdi>{result.delivery_note}</bdi></strong></p>
                <p className="pc-note">{copy("reviewAgain")}</p>
              </>
            )}
          </div>
          {view?.state === "reviewError" && <p role="alert">{copy("reviewError")}</p>}
          {result?.state === "rejected" && <p role="alert">{copy("rejected")}</p>}
          {result?.state === "unavailable" && <p role="alert">{copy("uncertain")}</p>}
        </div>

        {eligible.length > 0 && (
          <div>
            <label className="paid-handover__check">
              <input type="checkbox" checked={allChecked}
                ref={(input) => { if (input) input.indeterminate = selected.length > 0 && !allChecked; }}
                aria-describedby={`${id}-select-all-note`}
                onChange={(event) => setChecked(event.target.checked ? eligible.map(({ request }) => request) : [])} />
              <span>{copy("selectAll")}</span>
            </label>
            <p className="pc-note" id={`${id}-select-all-note`}>{copy("selectAllNote")}</p>
          </div>
        )}
        {ready?.rows.map((row, index) => {
          const heading = `${id}-${index}`;
          const sent = attempted.current.has(row.request);
          return (
            <section className="paid-handover__line" key={row.request} aria-labelledby={heading}>
              <header className="paid-handover__line-head">
                <p className="pc-note">{copy("request")}</p>
                <h3 id={heading}><bdi>{row.request}</bdi></h3>
              </header>
              <dl className="authorized-orders-detail__facts">
                {facts.map((key) => <div key={key}><dt>{copy(key)}</dt><dd><bdi>{row[key]}</bdi></dd></div>)}
                <PickLotAllocation batchNo={row.batch_no} expiryDate={row.expiry_date} />
              </dl>
              {sent ? <p className="pc-note">{copy("attempted")}</p> : (
                <div className="paid-handover__action paid-handover__confirm">
                  <label className="paid-handover__check">
                    <input type="checkbox" checked={checked.includes(row.request)}
                      onChange={(event) => {
                        const next = event.target.checked;
                        setChecked((current) => next ? [...current, row.request] : current.filter((request) => request !== row.request));
                      }}
                      aria-labelledby={`${heading}-check ${heading}`} />
                    <span id={`${heading}-check`}>{copy("checked")}</span>
                  </label>
                </div>
              )}
            </section>
          );
        })}
        {eligible.length > 0 && (
          <div className="paid-handover__action">
            <Button variant="primary" disabled={!selected.length} onClick={confirm}>
              {t(selected.length === 1 ? "paidHandover.confirmOne" : "paidHandover.confirmMany", { count: selected.length })}
            </Button>
          </div>
        )}
      </div>
    </Card>
  );
}
