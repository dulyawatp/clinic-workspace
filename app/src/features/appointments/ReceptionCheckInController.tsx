import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { captureClinicRequestContext } from "../../transport/native/frappe";
import {
  canSubmitReceptionCheckin,
  fetchReceptionEligibility,
  submitReceptionCheckin,
} from "../../transport/native/reception-checkin";
import { Button } from "../../ui/Button";
import { ProductionReceptionCheckInView } from "./ProductionReceptionCheckInView";
import {
  beginReceptionWrite,
  receptionWriteKey,
  updateReceptionWrite,
  useReceptionWrite,
} from "./reception-appointment-write";
export function ReceptionCheckInController({
  appointmentId,
  modified,
  owner,
  status,
  fresh = true,
  refreshAppointment,
}: {
  appointmentId: string;
  modified: string;
  owner: string;
  status?: string;
  fresh?: boolean;
  refreshAppointment?: (baseModified: string) => Promise<boolean>;
}) {
  const marker = receptionWriteKey(owner, appointmentId);
  const write = useReceptionWrite(marker);
  const attempt = write?.kind === "checkIn" ? write : undefined;
  const [eligibility, setEligibility] = useState<{
    modified: string;
    token: string | null;
    current: () => boolean;
  }>();
  const [acknowledged, setAcknowledged] = useState(false);
  const [reading, setReading] = useState(false);
  const readingRef = useRef(false);
  const success =
    acknowledged && (status === undefined || status === "Checked In");

  useEffect(() => {
    setEligibility(undefined);
    if (!fresh || write || success) return;
    let mounted = true;
    const current = captureClinicRequestContext();
    void fetchReceptionEligibility(appointmentId, modified).then(
      (result) => {
        if (mounted && current())
          setEligibility({
            modified,
            token: result.eligible ? result.confirmation : null,
            current,
          });
      },
      () => {
        if (mounted && current())
          setEligibility({ modified, token: null, current });
      },
    );
    return () => {
      mounted = false;
    };
  }, [appointmentId, modified, fresh, write, success]);

  async function readCheckedIn(baseModified: string) {
    if (readingRef.current) return;
    readingRef.current = true;
    setReading(true);
    const current = captureClinicRequestContext();
    try {
      if (
        (!refreshAppointment || (await refreshAppointment(baseModified))) &&
        current()
      ) {
        setAcknowledged(true);
        updateReceptionWrite(marker);
      }
    } catch {
      // A failed read leaves the write unresolved.
    } finally {
      readingRef.current = false;
      if (current()) setReading(false);
    }
  }

  const review =
    eligibility?.modified === modified && eligibility.current()
      ? eligibility
      : undefined;
  async function confirm() {
    if (!fresh || write || !review?.token || !review.current()) return;
    if (!canSubmitReceptionCheckin()) {
      setEligibility({ ...review, token: null });
      return;
    }
    if (
      !beginReceptionWrite(marker, {
        kind: "checkIn",
        state: "sending",
        baseModified: modified,
      })
    )
      return;
    setEligibility(undefined);
    const current = captureClinicRequestContext();
    try {
      await submitReceptionCheckin(appointmentId, review.token);
    } catch {
      updateReceptionWrite(marker, {
        kind: "checkIn",
        state: "uncertain",
        baseModified: modified,
      });
      return;
    }
    updateReceptionWrite(marker, {
      kind: "checkIn",
      state: "confirmed",
      baseModified: modified,
    });
    if (current()) await readCheckedIn(modified);
  }

  if (attempt?.state === "confirmed")
    return (
      <>
        <ProductionReceptionCheckInView state="success" onConfirm={confirm} />
        {refreshAppointment && (
          <CheckInReadback
            fresh={fresh}
            reading={reading}
            onRead={() => void readCheckedIn(attempt.baseModified)}
          />
        )}
      </>
    );
  if (attempt?.state === "uncertain" && refreshAppointment)
    return (
      <CheckInReadback
        uncertain
        fresh={fresh}
        reading={reading}
        onRead={() => void readCheckedIn(attempt.baseModified)}
      />
    );
  if (attempt)
    return (
      <ProductionReceptionCheckInView
        state={attempt.state === "sending" ? "submitting" : "uncertain"}
        onConfirm={confirm}
      />
    );
  if (success)
    return (
      <ProductionReceptionCheckInView state="success" onConfirm={confirm} />
    );
  if (!fresh || write) return null;
  return (
    <ProductionReceptionCheckInView
      state={review ? (review.token ? "ready" : "unavailable") : "checking"}
      onConfirm={confirm}
    />
  );
}

function CheckInReadback({
  uncertain,
  fresh,
  reading,
  onRead,
}: {
  uncertain?: boolean;
  fresh: boolean;
  reading: boolean;
  onRead: () => void;
}) {
  const { t } = useTranslation();
  return (
    <div>
      {uncertain && (
        <p role="alert" className="appointment-write-alert">
          {t("receptionCheckIn.uncertainClinic")}
        </p>
      )}
      <Button variant="secondary" disabled={reading || !fresh} onClick={onRead}>
        {t(
          uncertain
            ? "receptionAppointmentChanges.check"
            : "receptionAppointmentChanges.reload",
        )}
      </Button>
      {reading && <p role="status">{t("common.loading")}</p>}
    </div>
  );
}
