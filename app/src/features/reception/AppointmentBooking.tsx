import { useEffect, useId, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { skipToken, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useSearchParams } from "react-router-dom";
import { ROUTES } from "../../app/routes";
import { useSession } from "../../app/SessionProvider";
import { getCapability } from "../../domain/capability";
import { Button } from "../../ui/Button";
import { WriteGate } from "../../ui/WriteGate";
import {
  AppointmentBookingError,
  createPractitionerAppointment,
  listPractitionerSlots,
  readAppointmentTypeDuration,
  searchBookingLinks,
  visitEndTime,
  type BookedAppointment,
  type BookingLinkOption,
  type PractitionerBookingLinkField,
} from "../../transport/native/appointment-booking";
import { isCalendarDate } from "../../transport/native/appointment";
import { nativeTransportEnabled } from "../../transport/native/flag";
import { useCapabilities } from "../shell/CapabilityProvider";

const fields = {
  patient: "appointment.patient",
  company: "appointment.company",
  department: "appointmentWrite.department",
  practitioner: "appointment.doctor",
  appointment_type: "appointment.type",
} satisfies Record<PractitionerBookingLinkField, string>;

function slotTime(value: string) {
  return value.replace(/^(\d{1,2}:\d{2}):00$/, "$1").padStart(5, "0");
}

const statusKeys = {
  Scheduled: "status.scheduled",
  Open: "appointmentWrite.openStatus",
  Confirmed: "status.confirmed",
  "No Show": "status.noShow",
} satisfies Record<BookedAppointment["status"], string>;

type BookingConfirmation = {
  receipt: BookedAppointment;
  timed: boolean;
  durationChanged: boolean;
};

export function AppointmentBooking() {
  const { session, authGeneration } = useSession();
  return nativeTransportEnabled() && session?.mode === "live"
    ? <AppointmentBookingForm key={authGeneration} />
    : null;
}

function AppointmentBookingForm() {
  const { t } = useTranslation();
  const { authGeneration } = useSession();
  const { caps } = useCapabilities();
  const queryClient = useQueryClient();
  const [params] = useSearchParams();
  const enabled = getCapability(caps, "write.appointment.book") === "enabled";
  const [open, setOpen] = useState(params.get("book") === "1" && enabled);
  const dateId = useId();
  const timeId = useId();
  const timeNoteId = useId();
  const [selected, setSelected] = useState<Partial<Record<PractitionerBookingLinkField, BookingLinkOption>>>({});
  const [date, setDate] = useState(() => {
    const suggested = params.get("date");
    return params.get("book") === "1" && isCalendarDate(suggested) ? suggested : "";
  });
  const [slotId, setSlotId] = useState("");
  const dispatched = useRef(false);
  const [pendingBooking, setPendingBooking] = useState<{ duration: number | null | undefined } | null>(null);
  const saving = pendingBooking !== null;
  const [failure, setFailure] = useState<AppointmentBookingError | null>(null);
  const [booked, setBooked] = useState<BookingConfirmation | null>(null);

  // Permission can change without a new auth generation. Require an explicit
  // reopen and fresh selections, without touching a dispatched write or its outcome.
  if (!enabled) {
    if (open) setOpen(false);
    if (Object.keys(selected).length > 0) setSelected({});
    if (slotId) setSlotId("");
  }

  // These links carry a workspace reference (sometimes a fixture alias),
  // not a verified Patient docname. Preserve entry/source, never prefill it.
  const selectPatientAgain = Boolean(params.get("patient"));
  const source = params.get("source");
  const sourceNote =
    source === "return" && params.get("returnSource")
      ? t("appointmentWrite.source.return")
      : source === "checkout"
        ? t("appointmentWrite.source.checkout")
        : null;

  const { patient, company, department, practitioner, appointment_type } = selected;
  const appointment = patient && company && appointment_type ? {
    patient: patient.id,
    company: company.id,
    department: department?.id ?? "",
    appointment_type: appointment_type.id,
  } : null;
  const availability = open && enabled && appointment && practitioner && date
    ? { practitioner: practitioner.id, date, appointment }
    : null;
  const slots = useQuery({
    queryKey: ["native-appointment-booking-slots", authGeneration, availability],
    queryFn: availability ? ({ signal }) => listPractitionerSlots(availability, signal) : skipToken,
    retry: false,
    gcTime: 0,
  });
  const slotOptions = new Map(slots.isSuccess ? slots.data.map((slot) => [JSON.stringify(slot), slot]) : []);
  const slot = slotOptions.get(slotId);
  const selectedType = open && enabled ? appointment_type?.id : undefined;
  const typeDuration = useQuery({
    queryKey: ["native-appointment-booking-type-duration", authGeneration, selectedType],
    queryFn: selectedType ? ({ signal }) => readAppointmentTypeDuration(selectedType, signal) : skipToken,
    retry: false,
    gcTime: 0,
  });
  const timed = slot?.appointment_based_on_check_in === 0;
  // Keep the dispatch preview on screen while the POST is pending. Reads may
  // still finish, so the latest value is ready if native validation rejects it.
  const duration = pendingBooking ? pendingBooking.duration
    : typeDuration.isPending ? undefined : typeDuration.data ?? null;
  const estimatedEnd = slot && timed && duration != null
    ? visitEndTime(slot.appointment_time, duration)
    : null;
  const timingNote = !slot ? null
    : !timed ? t("appointmentWrite.queueWindow")
    : estimatedEnd ? t("appointmentWrite.estimatedEnd", { time: estimatedEnd })
    : duration === undefined ? null : t("appointmentWrite.estimateUnavailable");
  const save = availability && slot
    ? () => createPractitionerAppointment({
      ...availability.appointment,
      practitioner: availability.practitioner,
      appointment_date: availability.date,
      slot,
    })
    : null;

  function selectLink(field: PractitionerBookingLinkField, option?: BookingLinkOption) {
    setSlotId("");
    setSelected((current) => ({
      ...current,
      [field]: option,
      ...(field === "department" && current.department?.id !== option?.id ? { practitioner: undefined } : {}),
    }));
  }

  async function submit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!enabled || dispatched.current || failure?.reason === "uncertain" || !save) return;
    dispatched.current = true;
    setPendingBooking({ duration });
    setFailure(null);
    setBooked(null);
    try {
      const receipt = await save();
      setBooked({
        receipt, timed,
        durationChanged: estimatedEnd !== null && receipt.savedDuration !== undefined && receipt.savedDuration !== duration,
      });
      setDate("");
      setSlotId("");
      setSelected({});
      setOpen(false);
    } catch (error) {
      setFailure(error instanceof AppointmentBookingError ? error : new AppointmentBookingError("uncertain"));
    } finally {
      dispatched.current = false;
      setPendingBooking(null);
      // Best-effort refresh is not reconciliation of an uncertain POST.
      void queryClient.invalidateQueries({ queryKey: ["live-appointments"] });
      void queryClient.invalidateQueries({ queryKey: ["live-appointment"] });
    }
  }

  return (
    <section className="appointment-card appointment-write-card" aria-labelledby="appointment-booking-title">
      <h2 id="appointment-booking-title">{t("appointmentWrite.bookTitle")}</h2>
      {sourceNote !== null && <p className="appointment-write-note" role="status">{sourceNote}</p>}
      {!open && (
        <WriteGate capability="write.appointment.book">
          <Button variant="secondary" onClick={() => setOpen(true)}>
            {t("appointmentWrite.openForm")}
          </Button>
        </WriteGate>
      )}
      {booked && (
        <p role="status" className="appointment-write-success">
          {t("appointmentWrite.booked")}{" "}
          <Link className="live-appointment-link" to={ROUTES.appointment(booked.receipt.id)}>{booked.receipt.id}</Link>
          {" · "}{t(statusKeys[booked.receipt.status])}
          {booked.timed && booked.receipt.savedEndTime && (
            <><br /><span>{t("appointmentWrite.savedEnd", { time: booked.receipt.savedEndTime })}</span></>
          )}
          {booked.durationChanged && (
            <><br /><span>{t("appointmentWrite.durationChanged")}</span></>
          )}
        </p>
      )}
      {failure && (
        <p role="alert" className="appointment-write-alert">
          {failure.detail ?? t({
            denied: "appointmentWrite.bookingDenied",
            validation: "appointmentWrite.bookingInvalid",
            uncertain: "appointmentWrite.uncertain",
          }[failure.reason])}
        </p>
      )}
      {open && enabled && (
        <form className="appointment-write-form" onSubmit={(event) => void submit(event)}>
          {selectPatientAgain && <p>{t("appointmentWrite.reselectPatient")}</p>}
          <div className="appointment-form">
            {(Object.keys(fields) as PractitionerBookingLinkField[]).map((field) => (
              <BookingLink
                key={field}
                field={field}
                selected={selected[field]}
                disabled={saving}
                required={field !== "department"}
                department={field === "practitioner" ? department?.id : undefined}
                onSelect={(option) => selectLink(field, option)}
              />
            ))}
            <label htmlFor={dateId}>
              {t("appointment.date")}
              <input id={dateId} type="date" value={date} required disabled={saving}
                onChange={(event) => {
                  setDate(event.target.value);
                  setSlotId("");
                }} />
            </label>
            <div className="appointment-write-inline">
              <label htmlFor={timeId}>{t("appointmentWrite.scheduleWindow")}</label>
              <select id={timeId} value={slot ? slotId : ""} required
                aria-describedby={timingNote ? timeNoteId : undefined}
                disabled={saving || slotOptions.size === 0} onChange={(event) => setSlotId(event.target.value)}>
                <option value="">{t("patientWrite.select")}</option>
                {[...slotOptions].map(([id, option]) => (
                  <option key={id} value={id}>
                    {slotTime(option.appointment_time)}–{slotTime(option.end_time)}
                    {option.service_unit ? ` · ${option.service_unit}` : ""}
                  </option>
                ))}
              </select>
              {timingNote && <p id={timeNoteId} className="appointment-write-note" role="status">{timingNote}</p>}
              {!availability ? <p>{t("appointmentWrite.slotPrompt")}</p> :
                slots.isPending ? <p role="status">{t("common.loading")}</p> :
                slots.isError ? <p role="alert">{t(
                  slots.error instanceof AppointmentBookingError && slots.error.reason === "denied"
                    ? "appointmentWrite.slotsDenied" : "appointmentWrite.slotsFailed",
                )}</p> :
                slotOptions.size === 0 ? <p role="status">{t("appointmentWrite.noSlots")}</p> : null}
            </div>
          </div>
          <div className="appointment-write-actions">
            <Button type="submit" disabled={saving || !save || failure?.reason === "uncertain"}>
              {t(saving ? "appointmentWrite.saving" : "appointmentWrite.confirmBooking")}
            </Button>
            <Button variant="secondary" disabled={saving} onClick={() => {
              setOpen(false);
              setFailure(null);
              setSlotId("");
            }}>
              {t("appointmentWrite.close")}
            </Button>
          </div>
        </form>
      )}
      {!enabled && !open && <p className="appointment-write-note">{t("appointmentWrite.bookUnavailable")}</p>}
    </section>
  );
}

function BookingLink({
  field, selected, disabled, required, department, onSelect,
}: {
  field: PractitionerBookingLinkField;
  selected?: BookingLinkOption;
  disabled: boolean;
  required: boolean;
  department?: string;
  onSelect: (option?: BookingLinkOption) => void;
}) {
  const { t } = useTranslation();
  const { authGeneration } = useSession();
  const selectId = useId();
  const promptId = useId();
  const [search, setSearch] = useState("");
  const [settled, setSettled] = useState("");
  const text = search.trim();
  const patientLookup = field === "patient";
  const needsPatientQuery = patientLookup && text === "";
  const lookupText = patientLookup && settled !== text ? "" : settled;
  const appointmentFor = field === "appointment_type" ? "Practitioner" : undefined;
  const matches = useQuery({
    queryKey: ["native-appointment-booking-links", authGeneration, field, lookupText, department, appointmentFor],
    queryFn: patientLookup && !lookupText
      ? skipToken
      : ({ signal }) => searchBookingLinks(field, lookupText, signal, { department, appointment_for: appointmentFor }),
    enabled: !disabled && settled === text,
    retry: false,
    gcTime: 0,
  });
  useEffect(() => {
    const timer = window.setTimeout(() => setSettled(text), 250);
    return () => window.clearTimeout(timer);
  }, [text]);

  const matchesForText = settled === text ? matches.data ?? [] : [];
  const options = selected && !matchesForText.some((option) => option.id === selected.id)
    ? [selected, ...matchesForText]
    : matchesForText;
  const label = required ? t(fields[field]) : t("appointmentWrite.optionalDepartment");
  const loading = !needsPatientQuery && (settled !== text || matches.isPending);
  return (
    <div className="appointment-write-inline">
      <label htmlFor={selectId}>{label}</label>
      <input
        type="search"
        aria-label={t(`appointmentWrite.search.${field}`)}
        aria-describedby={needsPatientQuery && !disabled ? promptId : undefined}
        placeholder={t(`appointmentWrite.search.${field}`)}
        autoComplete="off"
        maxLength={100}
        value={search}
        disabled={disabled}
        onChange={(event) => {
          setSearch(event.target.value);
          onSelect();
        }}
      />
      <select id={selectId} value={selected?.id ?? ""} required={required}
        disabled={disabled || needsPatientQuery || loading || matches.isError}
        onChange={(event) => onSelect(options.find((option) => option.id === event.target.value))}>
        <option value="">{t("patientWrite.select")}</option>
        {options.map(({ id, label }) => <option key={id} value={id}>{label === id ? id : `${label} · ${id}`}</option>)}
      </select>
      {!disabled && (
        needsPatientQuery ? <p id={promptId}>{t("appointmentWrite.patientSearchPrompt")}</p> :
        loading ? <p role="status">{t("common.loading")}</p> :
        matches.isError ? <p role="alert">{t(
          matches.error instanceof AppointmentBookingError && matches.error.reason === "denied"
            ? "appointmentWrite.lookupDenied" : "errors.UPSTREAM_UNAVAILABLE"
        )}</p> :
        options.length === 0 ? <p role="status">{t("appointmentWrite.noMatches")}</p> : null
      )}
    </div>
  );
}
