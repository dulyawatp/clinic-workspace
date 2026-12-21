import { useEffect, useId, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { useSession } from "../../app/SessionProvider";
import { Button, Card } from "../../design/components";
import { useLocale } from "../../i18n/LocaleProvider";
import {
  checkDispensingRelease, confirmDispensingAuthorization, confirmDispensingRelease,
  reviewDispensingAuthorization, reviewDispensingRelease,
} from "../../transport/native/dispensing";
import type { LinkedMedications } from "../../transport/native/linked-encounter";
import "./doctor-dispensing-review.css";

type ReviewRow = { id: string; medication_request: string; medication: string; drug_code: string };
type Ready = Extract<Awaited<ReturnType<typeof reviewDispensingRelease>>, { state: "ready" }>;
type Preview = { state: "loading" | "unavailable" } | Ready;
type ReleaseState = "submitting" | "submitted" | "uncertain" | "checking" | "accessPresent" | "manualReview";

// Same-tab marker, not authorization. Match the linked visit pattern, with
// no stored identifiers, version, recipients, or clinical data.
function pendingKey(appointmentNumber: string, request: string, action: "pending" | "authorization" = "pending") {
  const id = JSON.stringify([appointmentNumber, request]);
  let fingerprint = 0xcbf29ce484222325n;
  for (let i = 0; i < id.length; i++) {
    fingerprint = BigInt.asUintN(64, (fingerprint ^ BigInt(id.charCodeAt(i))) * 0x100000001b3n);
  }
  return `clinic.dispensing.${action}.${fingerprint.toString(16)}`;
}

const unsavedMarkers = new Set<string>();

function isStatusOnly(key: string, onStorageFailure = true) {
  try { return unsavedMarkers.has(key) || sessionStorage.getItem(key) !== null; }
  catch { return onStorageFailure; }
}

export function DoctorDispensingReview({ appointmentNumber, visitScope, medications }: {
  appointmentNumber: string;
  visitScope: string;
  medications: LinkedMedications;
}) {
  if (medications.state !== "available") return null;
  const rows: ReviewRow[] = [];
  for (const { id, medication_request, medication, drug_code } of medications.items) {
    if (medication_request && medication && drug_code) rows.push({ id, medication_request, medication, drug_code });
  }
  if (!rows.length) return null;
  // Reset even before effects run when visit, session or exact source rows change.
  return <ReviewList key={JSON.stringify([visitScope, appointmentNumber, rows])}
    appointmentNumber={appointmentNumber} rows={rows} />;
}

function ReviewList({ appointmentNumber, rows }: { appointmentNumber: string; rows: ReviewRow[] }) {
  const { t } = useTranslation();
  const [selected, setSelected] = useState<{ id: string; preview: Preview; release?: ReleaseState } | null>(null);
  const active = useRef<AbortController | null>(null);
  const previewId = useId();
  useEffect(() => () => active.current?.abort(), []);

  async function toggle(row: ReviewRow) {
    active.current?.abort();
    if (selected?.id === row.id) {
      active.current = null;
      setSelected(null);
      return;
    }
    const controller = new AbortController();
    active.current = controller;
    setSelected({ id: row.id, preview: { state: "loading" } });
    try {
      const result = await reviewDispensingRelease(appointmentNumber, row.medication_request, controller.signal);
      if (controller.signal.aborted) return;
      setSelected({
        id: row.id,
        preview: result.state === "ready" && result.appointment_number === appointmentNumber &&
          result.request === row.medication_request && result.medication === row.medication &&
          result.item_code === row.drug_code ? result : { state: "unavailable" },
      });
    } catch {
      if (!controller.signal.aborted) setSelected({ id: row.id, preview: { state: "unavailable" } });
    } finally {
      if (active.current === controller) active.current = null;
    }
  }

  async function actOnRelease(kind: "confirm" | "check", row: ReviewRow) {
    if (active.current || selected?.id !== row.id || selected.preview.state !== "ready") return;
    if (selected.release === "accessPresent" || selected.release === "manualReview") return;
    const preview = selected.preview;
    const key = pendingKey(appointmentNumber, row.medication_request);
    if (kind === "confirm" && (selected.release || isStatusOnly(key))) return;
    const controller = new AbortController();
    active.current = controller;
    try {
      try { sessionStorage.setItem(key, "pending"); }
      catch {
        unsavedMarkers.add(key);
        if (kind === "confirm") {
          setSelected({ id: row.id, preview, release: "uncertain" });
          return;
        }
        // Readback remains available even when storage is blocked or full.
      }
      setSelected({ id: row.id, preview, release: kind === "confirm" ? "submitting" : "checking" });
      const { appointment_number, request, version, medication, item_code, recipients } = preview;
      const send = kind === "confirm" ? confirmDispensingRelease : checkDispensingRelease;
      const result = await send({ appointment_number, request, version, medication, item_code, recipients }, controller.signal);
      if (controller.signal.aborted) return;
      const matches = result.state !== "unavailable" && result.appointment_number === appointment_number &&
        result.request === request && result.version === version;
      const release = kind === "confirm" ? (matches && result.state === "submitted" ? "submitted" : "uncertain")
        : (matches && result.state === "access_present" ? "accessPresent" : "manualReview");
      setSelected({ id: row.id, preview, release });
    } catch {
      if (!controller.signal.aborted) {
        setSelected({ id: row.id, preview, release: kind === "confirm" ? "uncertain" : "manualReview" });
      }
    } finally {
      if (active.current === controller) active.current = null;
    }
  }

  return <Card className="doctor-dispensing-review" title={t("dispensingReview.title")} hint={t("dispensingReview.only")}>
    <p className="doctor-dispensing-review__recovery">{t("dispensingReview.recovery")}</p>
    <ul className="doctor-dispensing-review__orders" role="list">
      {rows.map((row) => {
        const opened = selected?.id === row.id ? selected : null;
        const preview = opened?.preview;
        const release = opened?.release;
        const hide = opened !== null;
        const statusOnly = preview?.state === "ready" && isStatusOnly(pendingKey(appointmentNumber, row.medication_request));
        const busy = release === "submitting" || release === "checking";
        const checked = release === "accessPresent" || release === "manualReview";
        const authorizationKey = pendingKey(appointmentNumber, row.medication_request, "authorization");
        return <li key={row.id}>
          <div className="doctor-dispensing-review__row">
            <div>
              <strong><bdi>{row.medication}</bdi></strong>
              <p className="pc-note"><bdi>{row.medication_request} · {row.drug_code}</bdi></p>
            </div>
            <Button variant="secondary" aria-expanded={hide} aria-controls={preview ? previewId : undefined}
              aria-label={t(hide ? "dispensingReview.hideForRequest" : "dispensingReview.reviewForRequest",
                { request: row.medication_request })}
              onClick={() => void toggle(row)}>
              {t(hide ? "dispensingReview.hide" : "dispensingReview.review")}
            </Button>
          </div>
          {preview && <div className="doctor-dispensing-review__preview" id={previewId}>
            {preview.state === "ready" && <Disclosure preview={preview} />}
            <p role="status" className="pc-note">
              {t(`dispensingReview.${release ?? (preview.state === "ready" && statusOnly ? "statusOnly" : preview.state)}`)}
            </p>
            {preview.state === "ready" && !checked && <div className="doctor-dispensing-review__actions">
              {!release && !statusOnly && <Button variant="primary" onClick={() => void actOnRelease("confirm", row)}>
                {t("dispensingReview.confirm")}
              </Button>}
              <Button variant="secondary" disabled={busy} onClick={() => void actOnRelease("check", row)}>
                {t("dispensingReview.check")}
              </Button>
            </div>}
            {(release === "accessPresent" || isStatusOnly(authorizationKey, false)) &&
              <AuthorizationReview appointmentNumber={appointmentNumber} request={row.medication_request}
                markerKey={authorizationKey} prior={release === "accessPresent" && preview.state === "ready" ? preview : null} />}
          </div>}
        </li>;
      })}
    </ul>
  </Card>;
}

function Disclosure({ preview }: { preview: Ready }) {
  const { t } = useTranslation();
  return <>
    <OrderIdentities preview={preview} />
    <Recipients title={t("dispensingReview.recipients")} recipients={preview.recipients} />
    <div className="doctor-dispensing-review__notice">
      <h3>{t("dispensingReview.disclosure")}</h3>
      <p>{t("dispensingReview.fullDocument")}</p>
      <p>{t("dispensingReview.history")}</p>
    </div>
  </>;
}

function OrderIdentities({ preview }: { preview: Ready }) {
  const { t } = useTranslation();
  return <dl className="doctor-dispensing-review__identifiers">
    <div><dt>{t("dispensingReview.appointment")}</dt><dd><bdi>{preview.appointment_number}</bdi></dd></div>
    <div><dt>{t("dispensingReview.request")}</dt><dd><bdi>{preview.request}</bdi></dd></div>
    <div><dt>{t("dispensingReview.medication")}</dt><dd><bdi>{preview.medication}</bdi></dd></div>
    <div><dt>{t("dispensingReview.itemCode")}</dt><dd><bdi>{preview.item_code}</bdi></dd></div>
    <div><dt>{t("dispensingReview.version")}</dt><dd><bdi>{preview.version}</bdi></dd></div>
  </dl>;
}

function Recipients({ title, recipients }: { title: string; recipients: string[] }) {
  return <div>
    <h3>{title}</h3>
    <ul className="doctor-dispensing-review__recipients">
      {recipients.map((recipient) => <li key={recipient}><bdi>{recipient}</bdi></li>)}
    </ul>
  </div>;
}

type AuthorizationReady = Extract<Awaited<ReturnType<typeof reviewDispensingAuthorization>>, { state: "ready" }>;
type AuthorizationPhase = { stage: "ready"; facts: AuthorizationReady } | { stage: "recorded"; version: string } | {
  stage: "idle" | "reviewing" | "unavailable" | "submitting" | "submitted" |
    "uncertain" | "checking" | "manualReview";
};

function AuthorizationReview({ appointmentNumber, request, markerKey, prior }: {
  appointmentNumber: string; request: string; markerKey: string; prior: Ready | null;
}) {
  const { t } = useTranslation();
  const [phase, setPhase] = useState<AuthorizationPhase>({ stage: "idle" });
  const active = useRef<AbortController | null>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const id = useId();
  const statusOnly = isStatusOnly(markerKey);
  const stage = phase.stage === "idle" && statusOnly ? "statusOnly" : phase.stage;
  useEffect(() => () => active.current?.abort(), []);
  useEffect(() => {
    if (stage === "ready" || stage === "submitted" || stage === "uncertain" || stage === "recorded") {
      heading.current?.focus();
    }
  }, [stage]);

  async function reviewAuthorization() {
    if (active.current) return;
    const status = isStatusOnly(markerKey);
    if (!status && !prior) return;
    const controller = new AbortController();
    active.current = controller;
    setPhase({ stage: status ? "checking" : "reviewing" });
    try {
      const result = await reviewDispensingAuthorization(appointmentNumber, request, controller.signal);
      if (controller.signal.aborted) return;
      const matchesOrder = result.state !== "unavailable" &&
        result.appointment_number === appointmentNumber && result.request === request;
      if (matchesOrder && result.state === "recorded") {
        // A fresh status read can reflect the new version after the native save.
        setPhase({ stage: "recorded", version: result.version });
      } else if (!status && !isStatusOnly(markerKey) && prior && matchesOrder && result.state === "ready" &&
        result.version === prior.version && result.medication === prior.medication && result.item_code === prior.item_code &&
        result.recipients.length === prior.recipients.length &&
        result.recipients.every((recipient, index) => recipient === prior.recipients[index])) {
        setPhase({ stage: "ready", facts: result });
      } else {
        setPhase({ stage: status || (matchesOrder && result.state === "manual_review") ? "manualReview" : "unavailable" });
      }
    } catch {
      if (!controller.signal.aborted) setPhase({ stage: status ? "manualReview" : "unavailable" });
    } finally {
      if (active.current === controller) active.current = null;
    }
  }

  async function confirmAuthorization() {
    if (active.current || !prior || phase.stage !== "ready" || isStatusOnly(markerKey)) return;
    const controller = new AbortController();
    active.current = controller;
    const { appointment_number, request, version, medication, item_code, recipients, review_token } = phase.facts;
    try {
      try { sessionStorage.setItem(markerKey, "pending"); }
      catch {
        unsavedMarkers.add(markerKey);
        setPhase({ stage: "uncertain" });
        return;
      }
      setPhase({ stage: "submitting" });
      const result = await confirmDispensingAuthorization(
        { appointment_number, request, version, medication, item_code, recipients, review_token }, controller.signal,
      );
      if (controller.signal.aborted) return;
      const matches = result.state === "submitted" && result.appointment_number === appointment_number &&
        result.request === request && result.version === version;
      setPhase({ stage: matches ? "submitted" : "uncertain" });
    } catch {
      if (!controller.signal.aborted) setPhase({ stage: "uncertain" });
    } finally {
      if (active.current === controller) active.current = null;
    }
  }

  return <section className="doctor-dispensing-review__authorization" aria-labelledby={id}>
    <h3 id={id} ref={heading} tabIndex={-1}>{t("dispensingAuthorization.title")}</h3>
    {stage === "idle" ? <p>{t("dispensingAuthorization.intro")}</p> :
      <p className="pc-note" role="status">{t(`dispensingAuthorization.${stage}`)}</p>}
    {phase.stage === "ready" && !statusOnly && <>
      <OrderIdentities preview={phase.facts} />
      <dl className="doctor-dispensing-review__identifiers">
        <div><dt>{t("dispensingAuthorization.quantity")}</dt><dd>{phase.facts.quantity}</dd></div>
        <div><dt>{t("dispensingAuthorization.dosage")}</dt><dd><bdi>{phase.facts.dosage}</bdi></dd></div>
        <div><dt>{t("dispensingAuthorization.form")}</dt><dd><bdi>{phase.facts.dosage_form}</bdi></dd></div>
        <div><dt>{t("dispensingAuthorization.period")}</dt><dd><bdi>{phase.facts.period}</bdi></dd></div>
        <div className="doctor-dispensing-review__instructions">
          <dt>{t("dispensingAuthorization.instructions")}</dt>
          <dd><bdi>{phase.facts.comment?.trim() ? phase.facts.comment : t("dispensingAuthorization.noInstructions")}</bdi></dd>
        </div>
      </dl>
      <Recipients title={t("dispensingAuthorization.recipients")} recipients={phase.facts.recipients} />
    </>}
    <div className="doctor-dispensing-review__actions">
      {stage === "idle" && <Button variant="secondary" onClick={() => void reviewAuthorization()}>
        {t("dispensingAuthorization.review")}
      </Button>}
      {stage === "ready" && !statusOnly && <Button variant="primary" onClick={() => void confirmAuthorization()}>
        {t("dispensingAuthorization.confirm")}
      </Button>}
      {statusOnly && (stage === "statusOnly" || stage === "submitted" || stage === "uncertain" || stage === "manualReview") &&
        <Button variant="secondary" onClick={() => void reviewAuthorization()}>{t("dispensingAuthorization.check")}</Button>}
      {phase.stage === "recorded" && <PharmacyShortcut request={request} version={phase.version} />}
    </div>
  </section>;
}

/**
 * Contextual shortcut for an eligible PHA account after a fresh recorded
 * authorization read. The exact request/version live only in the switch call;
 * this component never stores them, infers payment, or writes anything.
 */
function PharmacyShortcut({ request, version }: { request: string; version: string }) {
  const { locale } = useLocale();
  const { status, session, switchWorkspace } = useSession();
  const [phase, setPhase] = useState<"idle" | "switching" | "denied">("idle");
  const busy = useRef(false);
  const mounted = useRef(false);
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);
  // Native sessions carry only the active role in roles; PHA availability is
  // the negotiated eligibleWorkspaces list. Only DOC can carry a target.
  const eligible = status === "authenticated" && session?.mode === "live" &&
    session.user.roles[0] === "DOC" && session.eligibleWorkspaces?.includes("PHA") === true &&
    typeof switchWorkspace === "function";
  if (!eligible) return null;
  const label = locale === "th" ? "เปิดในห้องยา" : "Open in Pharmacy";
  const denied = locale === "th" ? "ไม่สามารถเปิดคำสั่งยาในห้องยาได้" : "Could not open this order in Pharmacy.";
  async function open() {
    if (busy.current || !switchWorkspace) return;
    busy.current = true;
    setPhase("switching");
    try {
      await switchWorkspace("PHA", { request, version });
      busy.current = false;
      if (mounted.current) setPhase("idle");
    } catch {
      busy.current = false;
      if (mounted.current) setPhase("denied");
    }
  }
  return <>
    <Button variant="secondary" aria-label={`${label}: ${request}`} disabled={phase === "switching"}
      onClick={() => void open()}>{label}</Button>
    {phase === "denied" && <p className="pc-note" role="status">{denied}</p>}
  </>;
}
