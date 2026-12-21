import { useId, useLayoutEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Card } from "../../design/components";
import { captureClinicRequestContext } from "../../transport/native/frappe";
import {
  attachPaymentEvidence,
  isPaymentEvidenceImage,
  PAYMENT_EVIDENCE_ACCEPT,
  type PaymentEvidenceKind,
} from "../../transport/native/payment-evidence";

type Target = { payment: string; invoice: string };
type Stage = "idle" | "selected" | "invalid" | "attaching" | "attached" | "unconfirmed";

export function PaymentEvidence({ payment, invoice }: Target) {
  const { t } = useTranslation();
  const formatsId = useId();
  return (
    <Card title={t("paymentEvidence.title")} hint={t("paymentEvidence.privacy")}>
      <div className="ops-form">
        <p className="pc-note" id={formatsId}>{t("paymentEvidence.formats")}</p>
        <div className="ops-form__grid">
          <EvidenceSlot payment={payment} invoice={invoice} kind="slip" formatsId={formatsId} />
          <EvidenceSlot payment={payment} invoice={invoice} kind="photo" formatsId={formatsId} />
        </div>
      </div>
    </Card>
  );
}

function EvidenceSlot({ payment, invoice, kind, formatsId }: Target & {
  kind: PaymentEvidenceKind;
  formatsId: string;
}) {
  const { t } = useTranslation();
  const titleId = useId();
  const choose = useRef<HTMLButtonElement>(null);
  const picker = useRef<HTMLInputElement>(null);
  const selectedFile = useRef<File | null>(null);
  const attempt = useRef<AbortController | null>(null);
  const [isCurrent] = useState(captureClinicRequestContext);
  const [stage, setStage] = useState<Stage>("idle");
  const locked = stage === "attaching" || stage === "attached" || stage === "unconfirmed";
  const chooseLabel = t(`paymentEvidence.${kind}.choose`);

  useLayoutEffect(() => {
    function onVisibilityChange() {
      if (document.visibilityState !== "hidden") return;
      selectedFile.current = null;
      attempt.current?.abort();
      setStage((previous) => {
        if (previous === "attaching") return "unconfirmed";
        if (previous === "selected" || previous === "invalid") return "idle";
        return previous;
      });
    }
    document.addEventListener("visibilitychange", onVisibilityChange);
    return () => {
      document.removeEventListener("visibilitychange", onVisibilityChange);
      selectedFile.current = null;
      attempt.current?.abort();
    };
  }, []);

  async function attach() {
    const file = selectedFile.current;
    if (!file || attempt.current || !isCurrent() || document.visibilityState === "hidden") return;
    const controller = new AbortController();
    attempt.current = controller;
    selectedFile.current = null;
    setStage("attaching");
    const attached = await attachPaymentEvidence({ payment, invoice, kind, file }, controller.signal);
    if (!controller.signal.aborted && isCurrent()) setStage(attached ? "attached" : "unconfirmed");
  }

  return (
    <div className="pc-field" role="group" aria-labelledby={titleId}>
      <div className="pc-field__label" id={titleId}>{t(`paymentEvidence.${kind}.title`)}</div>
      <input
        ref={picker}
        type="file"
        hidden
        accept={PAYMENT_EVIDENCE_ACCEPT}
        aria-label={chooseLabel}
        disabled={locked}
        onChange={(event) => {
          const file = event.currentTarget.files?.[0];
          // The browser control must not retain the filename or file.
          event.currentTarget.value = "";
          if (attempt.current || !isCurrent() || document.visibilityState === "hidden") return;
          selectedFile.current = file && isPaymentEvidenceImage(file) ? file : null;
          setStage(!file ? "idle" : selectedFile.current ? "selected" : "invalid");
        }}
      />
      <div className="ops-form__actions">
        <button
          ref={choose}
          type="button"
          className="pc-button pc-button--secondary"
          aria-describedby={formatsId}
          disabled={locked}
          onClick={() => picker.current?.click()}
        >
          {chooseLabel}
        </button>
        <button
          type="button"
          className="pc-button pc-button--secondary"
          disabled={stage !== "selected"}
          onClick={() => void attach()}
        >
          {t(`paymentEvidence.${kind}.attach`)}
        </button>
        {stage === "selected" && (
          <button type="button" className="pc-button pc-button--ghost" onClick={() => {
            selectedFile.current = null;
            setStage("idle");
            choose.current?.focus();
          }}>
            {t("paymentEvidence.clear")}
          </button>
        )}
      </div>
      <div role="status" className="pc-note">
        {(stage === "selected" || stage === "attaching" || stage === "attached") && t(`paymentEvidence.${stage}`)}
      </div>
      {(stage === "invalid" || stage === "unconfirmed") && (
        <p role="alert" className="pc-error">{t(`paymentEvidence.${stage}`)}</p>
      )}
    </div>
  );
}
