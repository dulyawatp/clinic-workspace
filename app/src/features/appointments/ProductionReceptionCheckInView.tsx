import { useEffect, useId, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Button } from "../../ui/Button";

const statusKeys = {
  checking: "receptionCheckIn.checking",
  unavailable: "receptionCheckIn.unavailable",
  submitting: "receptionCheckIn.submitting",
  success: "nativeCheckIn.checkedIn",
} as const;

export function ProductionReceptionCheckInView({
  state,
  onConfirm,
}: {
  state:
    | "checking"
    | "unavailable"
    | "ready"
    | "submitting"
    | "success"
    | "uncertain";
  onConfirm: () => void;
}) {
  const { t } = useTranslation();
  const status =
    state === "ready" || state === "uncertain" ? null : statusKeys[state];

  return (
    <div>
      {state === "ready" && <ReadyCheckIn onConfirm={onConfirm} />}
      <div role="status">
        {status && (
          <p
            className={
              state === "success"
                ? "appointment-write-success"
                : "appointment-write-note"
            }
          >
            {t(status)}
          </p>
        )}
      </div>
      <div role="alert">
        {state === "uncertain" && (
          <p className="appointment-write-alert">
            {t("receptionCheckIn.uncertain")}
          </p>
        )}
      </div>
    </div>
  );
}

function ReadyCheckIn({ onConfirm }: { onConfirm: () => void }) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const dialogRef = useRef<HTMLDialogElement>(null);
  const titleId = useId();
  const descriptionId = useId();

  useEffect(() => {
    if (!open) return;
    const dialog = dialogRef.current;
    if (!dialog) return;
    const opener = document.activeElement;
    dialog.showModal();
    // Cancel comes first so opening the dialog never focuses the write action.
    dialog.querySelector("button")?.focus();
    return () => {
      dialog.close();
      if (opener instanceof HTMLElement && opener.isConnected) opener.focus();
    };
  }, [open]);

  return (
    <>
      <Button variant="secondary" onClick={() => setOpen(true)}>
        {t("action.checkIn")}
      </Button>
      {open && (
        <dialog
          ref={dialogRef}
          className="appointment-check-in"
          aria-labelledby={titleId}
          aria-describedby={descriptionId}
          onCancel={(event) => {
            event.preventDefault();
            setOpen(false);
          }}
        >
          <h2 id={titleId}>{t("receptionCheckIn.title")}</h2>
          <p id={descriptionId}>{t("receptionCheckIn.details")}</p>
          <div className="appointment-write-actions">
            <Button variant="secondary" onClick={() => setOpen(false)}>
              {t("action.cancel")}
            </Button>
            <Button
              onClick={() => {
                setOpen(false);
                onConfirm();
              }}
            >
              {t("receptionCheckIn.confirm")}
            </Button>
          </div>
        </dialog>
      )}
    </>
  );
}
