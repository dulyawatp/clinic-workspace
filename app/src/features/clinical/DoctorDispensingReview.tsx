import { useEffect, useId, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Button, Card } from "../../design/components";
import { checkDispensingRelease, confirmDispensingRelease, reviewDispensingRelease } from "../../transport/native/dispensing";
import type { LinkedMedications } from "../../transport/native/linked-encounter";
import "./doctor-dispensing-review.css";

type ReviewRow = { id: string; medication_request: string; medication: string; drug_code: string };
type Ready = Extract<Awaited<ReturnType<typeof reviewDispensingRelease>>, { state: "ready" }>;
type Preview = { state: "loading" | "unavailable" } | Ready;
type ReleaseState = "submitting" | "submitted" | "uncertain" | "checking" | "accessPresent" | "manualReview";

// Same-tab marker, not authorization. Match the linked visit pattern, with
// no stored identifiers, version, recipients, or clinical data.
function pendingKey(appointmentNumber: string, request: string) {
  const id = JSON.stringify([appointmentNumber, request]);
  let fingerprint = 0xcbf29ce484222325n;
  for (let i = 0; i < id.length; i++) {
    fingerprint = BigInt.asUintN(64, (fingerprint ^ BigInt(id.charCodeAt(i))) * 0x100000001b3n);
  }
  return `clinic.dispensing.pending.${fingerprint.toString(16)}`;
}

const unsavedMarkers = new Set<string>();

function isStatusOnly(key: string) {
  try { return unsavedMarkers.has(key) || sessionStorage.getItem(key) !== null; }
  catch { return true; }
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
          </div>}
        </li>;
      })}
    </ul>
  </Card>;
}

function Disclosure({ preview }: { preview: Ready }) {
  const { t } = useTranslation();
  return <>
    <dl className="doctor-dispensing-review__identifiers">
      <div><dt>{t("dispensingReview.appointment")}</dt><dd><bdi>{preview.appointment_number}</bdi></dd></div>
      <div><dt>{t("dispensingReview.request")}</dt><dd><bdi>{preview.request}</bdi></dd></div>
      <div><dt>{t("dispensingReview.medication")}</dt><dd><bdi>{preview.medication}</bdi></dd></div>
      <div><dt>{t("dispensingReview.itemCode")}</dt><dd><bdi>{preview.item_code}</bdi></dd></div>
      <div><dt>{t("dispensingReview.version")}</dt><dd><bdi>{preview.version}</bdi></dd></div>
    </dl>
    <div>
      <h3>{t("dispensingReview.recipients")}</h3>
      <ul className="doctor-dispensing-review__recipients">
        {preview.recipients.map((recipient) => <li key={recipient}><bdi>{recipient}</bdi></li>)}
      </ul>
    </div>
    <div className="doctor-dispensing-review__notice">
      <h3>{t("dispensingReview.disclosure")}</h3>
      <p>{t("dispensingReview.fullDocument")}</p>
      <p>{t("dispensingReview.history")}</p>
    </div>
  </>;
}
