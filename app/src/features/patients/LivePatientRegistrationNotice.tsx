import { useLayoutEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Button, Card } from "../../design/components";
import type { LivePatient } from "./live-directory";

export type VerifiedLivePatientRegistration = {
  workspacePatientId: string;
  nativePatientId?: string;
};

export type LivePatientRegistrationNoticeProps = {
  saved: VerifiedLivePatientRegistration;
  visiblePatientIds: readonly string[];
  /** Read the exact row with current authorization; do not navigate or reveal here. */
  reveal: (workspacePatientId: string) => Promise<LivePatient | null>;
  /** Add the verified row to the list in memory, not to a URL or persistent cache. */
  onRevealPatient: (patient: LivePatient) => void;
};

export function isSavedPatientRow(
  saved: VerifiedLivePatientRegistration | undefined,
  workspacePatientId: string,
) {
  return saved?.workspacePatientId === workspacePatientId;
}

const copy = {
  en: {
    added: "Patient added",
    missing: "Patient added — not in the current results",
    show: "Show saved patient",
  },
  th: {
    added: "เพิ่มผู้ป่วยแล้ว",
    missing: "เพิ่มผู้ป่วยแล้ว — ไม่อยู่ในผลการค้นหาปัจจุบัน",
    show: "แสดงผู้ป่วยที่บันทึก",
  },
};

/** Parent owns actor/session scope and must clear the notice on binding change. */
export function LivePatientRegistrationNotice(
  props: LivePatientRegistrationNoticeProps,
) {
  return <SavedNotice key={props.saved.workspacePatientId} {...props} />;
}

function SavedNotice({
  saved,
  visiblePatientIds,
  reveal,
  onRevealPatient,
}: LivePatientRegistrationNoticeProps) {
  const { i18n, t } = useTranslation();
  const labels = copy[i18n.resolvedLanguage?.startsWith("th") ? "th" : "en"];
  const visible = visiblePatientIds.some((id) => isSavedPatientRow(saved, id));
  const [state, setState] = useState<"idle" | "pending" | "failed">("idle");
  const pending = useRef(false);
  const mounted = useRef(false);

  useLayoutEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  async function show() {
    if (!mounted.current || pending.current || visible) return;
    pending.current = true;
    setState("pending");
    let next: LivePatient | null = null;
    try {
      next = await reveal(saved.workspacePatientId);
    } catch {
      // Never expose errors from the authorized reader.
    }
    if (!mounted.current) return;

    pending.current = false;
    if (!next || !isSavedPatientRow(saved, next.workspace_patient_id)) {
      setState("failed");
      return;
    }
    setState("idle");
    onRevealPatient({
      workspace_patient_id: next.workspace_patient_id,
      display_name: next.display_name,
    });
  }

  return (
    <Card>
      <p role="status">
        <strong>{visible ? labels.added : labels.missing}</strong>
        {saved.nativePatientId && (
          <>
            {" · "}
            {t("search.patientId")}: <bdi>{saved.nativePatientId}</bdi>
          </>
        )}
      </p>
      {!visible && (
        <>
          <Button
            disabled={state === "pending"}
            aria-busy={state === "pending"}
            onClick={() => void show()}
          >
            {labels.show}
          </Button>
          {state === "failed" && (
            <p role="alert">{t("errors.UPSTREAM_UNAVAILABLE")}</p>
          )}
        </>
      )}
    </Card>
  );
}
