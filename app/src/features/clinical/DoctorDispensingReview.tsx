import { useEffect, useId, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Button, Card } from "../../design/components";
import { reviewDispensingRelease } from "../../transport/native/dispensing";
import type { LinkedMedications } from "../../transport/native/linked-encounter";
import "./doctor-dispensing-review.css";

type ReviewRow = { id: string; medication_request: string; medication: string; drug_code: string };
type Ready = Extract<Awaited<ReturnType<typeof reviewDispensingRelease>>, { state: "ready" }>;
type Preview = { state: "loading" | "unavailable" } | Ready;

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
  const [selected, setSelected] = useState<{ id: string; preview: Preview } | null>(null);
  const active = useRef<AbortController | null>(null);
  const previewId = useId();
  useEffect(() => () => active.current?.abort(), []);

  async function toggle(row: ReviewRow) {
    active.current?.abort();
    if (selected?.id === row.id && selected.preview.state !== "unavailable") {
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
    }
  }

  return <Card className="doctor-dispensing-review" title={t("dispensingReview.title")} hint={t("dispensingReview.only")}>
    <ul className="doctor-dispensing-review__orders" role="list">
      {rows.map((row) => {
        const preview = selected?.id === row.id ? selected.preview : null;
        const hide = preview !== null && preview.state !== "unavailable";
        return <li key={row.id}>
          <div className="doctor-dispensing-review__row">
            <div>
              <strong><bdi>{row.medication}</bdi></strong>
              <p className="pc-note"><bdi>{row.medication_request} · {row.drug_code}</bdi></p>
            </div>
            <Button variant="secondary" aria-expanded={preview !== null} aria-controls={preview ? previewId : undefined}
              aria-label={t(hide ? "dispensingReview.hideForRequest" : "dispensingReview.reviewForRequest",
                { request: row.medication_request })}
              onClick={() => void toggle(row)}>
              {t(hide ? "dispensingReview.hide" : "dispensingReview.review")}
            </Button>
          </div>
          {preview && <div className="doctor-dispensing-review__preview" id={previewId}>
            <p role="status" className="pc-note">
              {t(preview.state === "loading" ? "dispensingReview.loading"
                : preview.state === "unavailable" ? "dispensingReview.unavailable" : "dispensingReview.ready")}
            </p>
            {preview.state === "ready" && <Disclosure preview={preview} />}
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
