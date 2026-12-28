import { useId, useLayoutEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Button } from "../../design/components";
import {
  type LivePatientRegistrationDraft,
  LivePatientRegistrationForm,
} from "./LivePatientRegistrationForm";

type Candidate = {
  workspacePatientId: string;
  reason: "mobile" | "email" | "both";
  maskedMobile?: string;
  maskedEmail?: string;
};

type Review = {
  kind: "review";
  ackToken: string;
  candidates: readonly Candidate[];
};

export type LivePatientRegistrationSubmitResult =
  | Review
  | { kind: "committed"; workspacePatientId: string; nativePatientId: string }
  | { kind: "rejected" }
  | { kind: "status_only" };

export type LivePatientRegistrationStatusResult =
  | { kind: "committed"; workspacePatientId?: string }
  | { kind: "status_only" };

export type LivePatientRegistrationRequest = LivePatientRegistrationDraft & {
  operationKey: string;
  ackToken?: string;
};

export interface LivePatientRegistrationPort {
  // Adapter must return only server-authorized references and masked evidence.
  // Use rejected only if the attempt is known not to have dispatched a write.
  submit(
    request: LivePatientRegistrationRequest,
  ): Promise<LivePatientRegistrationSubmitResult>;
  status(operationKey: string): Promise<LivePatientRegistrationStatusResult>;
  onVerified(result: {
    workspacePatientId: string;
    nativePatientId?: string;
  }): void;
  openExisting(workspacePatientId: string): void;
}

export type LivePatientRegistrationRecovery = {
  operationKey: string | null;
  statusOnly?: boolean;
};

export function createLivePatientRegistrationRecovery(): LivePatientRegistrationRecovery {
  return { operationKey: null };
}

type Props = LivePatientRegistrationPort & {
  recovery: LivePatientRegistrationRecovery;
  sexOptions: readonly { value: string; label: string }[];
  statusOnly?: boolean;
  allowTelephone?: boolean;
};

type Phase =
  | Review
  | {
      kind:
        | "edit"
        | "submitting"
        | "checking"
        | "status_only"
        | "rejected"
        | "done";
    };

const emptyDraft: LivePatientRegistrationDraft = {
  firstName: "",
  lastName: "",
  nickname: "",
  sex: "",
  dob: "",
  mobile: "",
  email: "",
};
const draftKeys = [
  ...Object.keys(emptyDraft),
  "phone",
] as (keyof LivePatientRegistrationDraft)[];
const uuidV4 =
  /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;

const copy = {
  en: {
    nickname: "Nickname",
    mobileHint: "Enter 9–10 digits, e.g. 081-234-5678.",
    reviewBody:
      "A patient may already use this mobile number or email. Check before continuing.",
    open: "Open existing",
    proceed: "Continue for a different person",
    rejected: "Could not register the patient.",
    uncertain:
      "Registration is not confirmed. Check status before taking any further action.",
    check: "Check registration status",
    match: {
      mobile: "Matching mobile",
      email: "Matching email",
      both: "Matching mobile and email",
    },
  },
  th: {
    nickname: "ชื่อเล่น",
    mobileHint: "กรอกตัวเลข 9–10 หลัก เช่น 081-234-5678",
    reviewBody: "อาจมีผู้ป่วยใช้เบอร์โทรศัพท์หรืออีเมลนี้อยู่แล้ว โปรดตรวจสอบก่อนดำเนินการต่อ",
    open: "เปิดข้อมูลผู้ป่วยเดิม",
    proceed: "ลงทะเบียนต่อสำหรับผู้ป่วยอีกคน",
    rejected: "ไม่สามารถลงทะเบียนผู้ป่วยได้",
    uncertain: "ยังยืนยันการลงทะเบียนไม่ได้ โปรดตรวจสอบสถานะก่อนดำเนินการต่อ",
    check: "ตรวจสอบสถานะการลงทะเบียน",
    match: {
      mobile: "เบอร์โทรศัพท์ตรงกัน",
      email: "อีเมลตรงกัน",
      both: "เบอร์โทรศัพท์และอีเมลตรงกัน",
    },
  },
};

export function registrationStatusLabel(thai?: boolean) {
  return copy[thai ? "th" : "en"].check;
}

function createOperationKey() {
  try {
    const key = globalThis.crypto?.randomUUID?.();
    return typeof key === "string" && uuidV4.test(key) ? key : null;
  } catch {
    return null;
  }
}

/**
 * Keep one recovery holder across route mounts for the same actor/session.
 * Parent MUST replace the holder and remount on any actor/session change.
 * Unmount suppresses old completions; it cannot cancel a write already sent.
 */
export function LivePatientRegistrationFlow({
  sexOptions,
  recovery,
  statusOnly = false,
  allowTelephone = false,
  submit,
  status,
  onVerified,
  openExisting,
}: Props) {
  const { t, i18n } = useTranslation();
  const labels = copy[i18n.resolvedLanguage?.startsWith("th") ? "th" : "en"];
  const [draft, setDraft] = useState(emptyDraft);
  const [phase, setPhase] = useState<Phase>(() => ({
    kind: recovery.operationKey === null ? "edit" : "status_only",
  }));
  const phaseRef = useRef<Phase>(phase);
  const attempt = useRef<{
    value: LivePatientRegistrationDraft;
    key: string;
  }>();
  const mounted = useRef(false);
  const reviewId = useId();
  const reviewHeading = useRef<HTMLHeadingElement>(null);
  const statusPanel = useRef<HTMLDivElement>(null);

  useLayoutEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);
  useLayoutEffect(() => {
    if (phase.kind === "review") reviewHeading.current?.focus();
    if (phase.kind === "status_only") statusPanel.current?.focus();
  }, [phase.kind]);

  function transition(next: Phase) {
    phaseRef.current = next;
    setPhase(next);
  }

  function verified(
    result: Parameters<LivePatientRegistrationPort["onVerified"]>[0],
  ) {
    try {
      onVerified(result);
    } catch {
      // Keep recovery available if the host could not handle completion.
      if (mounted.current) transition({ kind: "status_only" });
      return;
    }
    recovery.operationKey = null;
    recovery.statusOnly = false;
    if (!mounted.current) return;
    attempt.current = undefined;
    setDraft(emptyDraft);
    transition({ kind: "done" });
  }

  async function send(
    value: LivePatientRegistrationDraft,
    operationKey: string,
    ackToken?: string,
  ) {
    if (statusOnly) return;
    if (recovery.operationKey !== null) {
      transition({ kind: "status_only" });
      return;
    }
    recovery.operationKey = operationKey;
    transition({ kind: "submitting" });
    let result: LivePatientRegistrationSubmitResult | undefined;
    try {
      result = await submit({
        ...value,
        operationKey,
        ...(ackToken ? { ackToken } : {}),
      });
    } catch {
      // An exception after calling the port may mean dispatch already happened.
    }
    if (!mounted.current || recovery.operationKey !== operationKey) return;
    switch (result?.kind) {
      case "review":
        recovery.operationKey = null;
        // A stale acknowledgement must never turn into another acknowledged write.
        if (
          !ackToken &&
          result.ackToken.trim() &&
          result.candidates.length > 0 &&
          result.candidates.length <= 5 &&
          result.candidates.every((candidate) =>
            candidate.workspacePatientId.trim(),
          )
        ) {
          transition({
            kind: "review",
            ackToken: result.ackToken,
            candidates: result.candidates.map(
              ({ workspacePatientId, reason, maskedMobile, maskedEmail }) => ({
                workspacePatientId,
                reason,
                maskedMobile,
                maskedEmail,
              }),
            ),
          });
        } else {
          transition({ kind: "rejected" });
        }
        return;
      case "rejected":
        recovery.operationKey = null;
        transition({ kind: "rejected" });
        return;
      case "committed":
        if (
          result.workspacePatientId?.trim() &&
          result.nativePatientId?.trim()
        ) {
          verified({
            workspacePatientId: result.workspacePatientId,
            nativePatientId: result.nativePatientId,
          });
          return;
        }
        break;
    }
    transition({ kind: "status_only" });
  }

  function start(draft: LivePatientRegistrationDraft) {
    if (
      statusOnly ||
      !mounted.current ||
      !["edit", "rejected"].includes(phaseRef.current.kind)
    )
      return;
    if (recovery.operationKey !== null) {
      transition({ kind: "status_only" });
      return;
    }
    const { phone, ...fields } = draft;
    const value: LivePatientRegistrationDraft =
      allowTelephone && phone?.trim() ? { ...fields, phone } : fields;
    const previous = attempt.current;
    const key =
      previous &&
      draftKeys.every((field) => previous.value[field] === value[field])
        ? previous.key
        : createOperationKey();
    if (key === null) {
      transition({ kind: "rejected" });
      return;
    }
    attempt.current = { value, key };
    void send(value, key);
  }

  function continueReview() {
    const current = phaseRef.current;
    const submitted = attempt.current;
    if (!mounted.current || current.kind !== "review" || !submitted) return;
    if (!sexOptions.some((option) => option.value === submitted.value.sex)) {
      transition({ kind: "rejected" });
      return;
    }
    void send(submitted.value, submitted.key, current.ackToken);
  }

  async function checkStatus() {
    const key = recovery.operationKey;
    if (!mounted.current || phaseRef.current.kind !== "status_only" || !key)
      return;
    transition({ kind: "checking" });
    let result: LivePatientRegistrationStatusResult | undefined;
    try {
      result = await status(key);
    } catch {
      // An unavailable status read is still not proof that no write occurred.
    }
    if (!mounted.current || recovery.operationKey !== key) return;
    if (result?.kind === "committed" && result.workspacePatientId?.trim()) {
      verified({ workspacePatientId: result.workspacePatientId });
      return;
    }
    transition({ kind: "status_only" });
  }

  if (phase.kind === "done") {
    return (
      <p className="patient-create-success" role="status">
        {t("patientCreate.createdNative")}
      </p>
    );
  }

  return (
    <>
      {!statusOnly && (
        <LivePatientRegistrationForm
          value={draft}
          onChange={(value) => {
            if (
              phaseRef.current.kind !== "edit" &&
              phaseRef.current.kind !== "rejected"
            )
              return;
            setDraft(value);
            if (phaseRef.current.kind === "rejected")
              transition({ kind: "edit" });
          }}
          onSubmit={start}
          labels={labels}
          allowTelephone={allowTelephone}
          sexOptions={sexOptions}
          disabled={phase.kind !== "edit" && phase.kind !== "rejected"}
        />
      )}
      {phase.kind === "submitting" && (
        <p role="status">{t("common.loading")}</p>
      )}
      {phase.kind === "rejected" && (
        <p className="patient-create-field-error" role="alert">
          {labels.rejected}
        </p>
      )}
      {phase.kind === "review" && (
        <section className="patient-create-confirm" aria-labelledby={reviewId}>
          <h3 id={reviewId} ref={reviewHeading} tabIndex={-1}>
            {t("patientCreate.duplicateTitle")}
          </h3>
          <p className="patient-create-hint">
            {allowTelephone
              ? t("patientContacts.reviewDescription")
              : labels.reviewBody}
          </p>
          <ol>
            {phase.candidates.map((candidate, index) => (
              <li key={candidate.workspacePatientId}>
                <p>
                  {allowTelephone && candidate.reason !== "email"
                    ? t(
                        candidate.reason === "mobile"
                          ? "patientContacts.reviewMobile"
                          : "patientContacts.reviewBoth",
                      )
                    : labels.match[candidate.reason]}
                </p>
                {candidate.maskedMobile && (
                  <p dir="ltr">{candidate.maskedMobile}</p>
                )}
                {candidate.maskedEmail && (
                  <p dir="ltr">{candidate.maskedEmail}</p>
                )}
                <Button
                  aria-label={`${labels.open} ${index + 1}`}
                  onClick={() => {
                    if (mounted.current && phaseRef.current === phase) {
                      transition({ kind: "edit" });
                      openExisting(candidate.workspacePatientId);
                    }
                  }}
                >
                  {labels.open}
                </Button>
              </li>
            ))}
          </ol>
          <div className="patient-create-actions">
            <Button
              onClick={() => {
                if (phaseRef.current === phase) transition({ kind: "edit" });
              }}
            >
              {t("patientCreate.backToEdit")}
            </Button>
            <Button variant="primary" onClick={continueReview}>
              {labels.proceed}
            </Button>
          </div>
        </section>
      )}
      {(phase.kind === "status_only" || phase.kind === "checking") && (
        <div className="patient-create-confirm" ref={statusPanel} tabIndex={-1}>
          <p className="patient-create-hint" role="status">
            {phase.kind === "checking" ? t("common.loading") : labels.uncertain}
          </p>
          <div className="patient-create-actions">
            <Button
              onClick={() => void checkStatus()}
              disabled={phase.kind === "checking"}
            >
              {labels.check}
            </Button>
          </div>
        </div>
      )}
    </>
  );
}
