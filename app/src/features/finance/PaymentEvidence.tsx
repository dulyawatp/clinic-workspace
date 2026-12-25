import { createContext, type ReactNode, useContext, useId, useLayoutEffect, useRef, useState, useSyncExternalStore } from "react";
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
type Upload = { stage: "attaching"; controller: AbortController } | { stage: "attached" | "unconfirmed" };
type Claim = {
  signal: AbortSignal;
  finish: (attached: boolean) => void;
  cancel: () => void;
};
const UploadScope = createContext<{
  uploads: ReadonlyMap<string, Upload>;
  claim: (key: string) => Claim | null;
} | null>(null);

function createUploadLedger() {
  let uploads = new Map<string, Upload>();
  const listeners = new Set<() => void>();
  function publish(next: Map<string, Upload>) {
    uploads = next;
    for (const notify of listeners) notify();
  }
  function cancelPending() {
    let next: Map<string, Upload> | undefined;
    for (const [key, upload] of uploads) {
      if (upload.stage !== "attaching") continue;
      upload.controller.abort();
      next ??= new Map(uploads);
      next.set(key, { stage: "unconfirmed" });
    }
    if (next) publish(next);
  }
  function claim(key: string): Claim | null {
    // Claim before dispatch: another panel's rendered state may still be stale.
    if (uploads.has(key)) return null;
    const controller = new AbortController();
    const upload = { stage: "attaching", controller } as const;
    publish(new Map(uploads).set(key, upload));
    function finish(attached: boolean) {
      if (uploads.get(key) !== upload) return;
      publish(new Map(uploads).set(key, { stage: attached ? "attached" : "unconfirmed" }));
    }
    return {
      signal: controller.signal,
      finish,
      cancel: () => { controller.abort(); finish(false); },
    };
  }
  return {
    subscribe: (notify: () => void) => {
      listeners.add(notify);
      return () => { listeners.delete(notify); };
    },
    snapshot: () => uploads,
    cancelPending,
    claim,
  };
}

// Discovery can copy the session snapshot, but preserves its user object and
// auth generation. Neither actor ID strings nor browser storage own the ledger.
const ledgers = new WeakMap<object, { generation: number; ledger: ReturnType<typeof createUploadLedger> }>();

export function PaymentEvidenceScope({ children, sessionUser, authGeneration }: {
  children: ReactNode;
  sessionUser: object;
  authGeneration: number;
}) {
  const [ledger] = useState(() => {
    const current = ledgers.get(sessionUser);
    if (current?.generation === authGeneration) return current.ledger;
    const next = createUploadLedger();
    ledgers.set(sessionUser, { generation: authGeneration, ledger: next });
    return next;
  });
  const uploads = useSyncExternalStore(ledger.subscribe, ledger.snapshot);
  useLayoutEffect(() => {
    function onVisibilityChange() {
      if (document.visibilityState === "hidden") ledger.cancelPending();
    }
    document.addEventListener("visibilitychange", onVisibilityChange);
    return () => {
      document.removeEventListener("visibilitychange", onVisibilityChange);
      ledger.cancelPending();
    };
  }, [ledger]);
  return <UploadScope.Provider value={{ uploads, claim: ledger.claim }}>{children}</UploadScope.Provider>;
}

type EvidenceProps = Target & { keepUploadOnSelectionChange?: boolean };

export function PaymentEvidence({ payment, invoice, keepUploadOnSelectionChange }: EvidenceProps) {
  const { t } = useTranslation();
  const formatsId = useId();
  const target = { payment, invoice, keepUploadOnSelectionChange };
  return (
    <Card title={t("paymentEvidence.title")} hint={t("paymentEvidence.privacy")}>
      <div className="ops-form">
        <p className="pc-note" id={formatsId}>{t("paymentEvidence.formats")}</p>
        <div className="ops-form__grid">
          <EvidenceSlot {...target} kind="slip" formatsId={formatsId} />
          <EvidenceSlot {...target} kind="photo" formatsId={formatsId} />
        </div>
      </div>
    </Card>
  );
}

function EvidenceSlot({ payment, invoice, kind, formatsId, keepUploadOnSelectionChange }: EvidenceProps & {
  kind: PaymentEvidenceKind;
  formatsId: string;
}) {
  const { t } = useTranslation();
  const titleId = useId();
  const choose = useRef<HTMLButtonElement>(null);
  const picker = useRef<HTMLInputElement>(null);
  const selectedFile = useRef<File | null>(null);
  const attempt = useRef<Claim | null>(null);
  const [isCurrent] = useState(captureClinicRequestContext);
  const [localStage, setStage] = useState<"idle" | "selected" | "invalid">("idle");
  const scope = useContext(UploadScope);
  const key = JSON.stringify([payment, invoice, kind]);
  const upload = scope?.uploads.get(key);
  const stage = upload?.stage ?? localStage;
  const locked = upload !== undefined;
  const chooseLabel = t(`paymentEvidence.${kind}.choose`);

  useLayoutEffect(() => {
    if (locked) selectedFile.current = null;
  }, [locked]);

  useLayoutEffect(() => {
    function onVisibilityChange() {
      if (document.visibilityState !== "hidden") return;
      selectedFile.current = null;
      setStage("idle");
    }
    document.addEventListener("visibilitychange", onVisibilityChange);
    return () => {
      document.removeEventListener("visibilitychange", onVisibilityChange);
      selectedFile.current = null;
      if (!keepUploadOnSelectionChange) attempt.current?.cancel();
    };
  }, [keepUploadOnSelectionChange]);

  async function attach() {
    const file = selectedFile.current;
    if (!file || locked || !isCurrent() || document.visibilityState === "hidden") return;
    selectedFile.current = null;
    setStage("idle");
    const claim = scope?.claim(key);
    if (!claim) return;
    attempt.current = claim;
    const attached = await attachPaymentEvidence({ payment, invoice, kind, file }, claim.signal);
    attempt.current = null;
    claim.finish(attached && isCurrent());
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
        disabled={locked || !scope}
        onChange={(event) => {
          const file = event.currentTarget.files?.[0];
          // The browser control must not retain the filename or file.
          event.currentTarget.value = "";
          if (locked || !scope || !isCurrent() || document.visibilityState === "hidden") return;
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
          disabled={locked || !scope}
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
