import { skipToken, useQuery } from "@tanstack/react-query";
import { useEffect, useId, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import type { NativeLimitedAppointmentRead } from "../../transport/native/appointment";
import { captureClinicRequestContext } from "../../transport/native/frappe";
import {
  AppointmentChangeError,
  availability,
  cancel,
  normalizeVersion,
  options,
  reschedule,
} from "../../transport/native/reception-appointment-changes";
import { Button } from "../../ui/Button";
import { useCapabilities } from "../shell/CapabilityProvider";
import {
  beginReceptionWrite,
  type ChangeIntent,
  receptionWriteKey,
  updateReceptionWrite,
  useReceptionWrite,
} from "./reception-appointment-write";

type Appointment = NativeLimitedAppointmentRead;
type Move = Parameters<typeof reschedule>[0];
type Target = Parameters<typeof cancel>[0];
type Field = Parameters<typeof options>[0]["field"];
type Slot = Awaited<ReturnType<typeof availability>>["slots"][number];
type LinkOption = Awaited<ReturnType<typeof options>>["options"][number];
type Receipt = Awaited<ReturnType<typeof cancel>>;
type Intent = ChangeIntent;
type Failure = AppointmentChangeError["kind"];
type Notice = {
  kind: "saved" | "observed" | "superseded";
  action: Intent["action"];
  status: string;
  appointment_date: string;
  appointment_time: string;
  verifiedTiming?: { revision: string; end: string };
};
const key = (name: string) => `receptionAppointmentChanges.${name}`;
const time = (value: string) => value.slice(0, 5);
const withSeconds = (value: string) =>
  value.length === 5 ? `${value}:00` : value;
const changeError = (error: unknown) =>
  error instanceof AppointmentChangeError ? error.kind : "uncertain";

function observed(appointment: Appointment, intent: Intent) {
  if (appointment.appointment_id !== intent.input.appointment_id) return false;
  const base = normalizeVersion(intent.input.base_modified);
  const current = normalizeVersion(appointment.modified);
  if (!base || !current || current === base) return false;
  if (intent.action === "cancel") return appointment.status === "Cancelled";
  const input = intent.input;
  return (
    appointment.appointment_date === input.appointment_date &&
    ("practitioner" in input
      ? appointment.practitioner?.id === input.practitioner &&
        (input.department === null ||
          appointment.department?.id === input.department) &&
        withSeconds(appointment.appointment_time) === input.appointment_time &&
        (!input.service_unit ||
          appointment.service_unit?.id === input.service_unit)
      : "department" in input
        ? appointment.department?.id === input.department
        : appointment.service_unit?.id === input.service_unit)
  );
}

function receiptState(
  appointment: Appointment | undefined,
  receipt: Receipt,
  baseModified: string,
) {
  if (appointment?.appointment_id !== receipt.appointment_id) return;
  const expected = normalizeVersion(receipt.modified);
  const revision = normalizeVersion(appointment.modified);
  const base = normalizeVersion(baseModified);
  if (!expected || !revision || !base) return;
  if (revision === expected) return "saved";
  // Normalized timestamps are ordered site-local wall times with a fixed
  // date/time prefix and optional fractional seconds.
  if (revision > expected && revision > base) return "superseded";
}

function settledNotice(
  receipt: Receipt,
  intent: Intent,
  kind: "saved" | "superseded",
): Notice {
  const revision = normalizeVersion(receipt.modified);
  return {
    ...receipt,
    kind,
    action: intent.action,
    verifiedTiming:
      kind === "saved" &&
      intent.action === "move" &&
      "practitioner" in intent.input &&
      revision &&
      typeof receipt.visit_end_time === "string"
        ? { revision, end: receipt.visit_end_time }
        : undefined,
  };
}

export function ReceptionAppointmentChanges({
  appointment,
  owner,
  authGeneration,
  fresh,
  readDetail,
  refreshRelated,
}: {
  appointment: Appointment;
  owner: string;
  authGeneration: number;
  fresh: boolean;
  readDetail: () => Promise<Appointment | undefined>;
  refreshRelated: () => Promise<void>;
}) {
  const { t } = useTranslation();
  const { get } = useCapabilities();
  const headingId = useId();
  const formId = useId();
  const heading = useRef<HTMLHeadingElement>(null);
  const moveButton = useRef<HTMLButtonElement | null>(null);
  const [draft, setDraft] = useState<{
    action: Intent["action"];
    context: string;
    target: Target;
  }>();
  const [failure, setFailure] = useState<Failure>();
  const [notice, setNotice] = useState<Notice>();
  const [reading, setReading] = useState(false);
  const [unconfirmed, setUnconfirmed] = useState(false);
  const [discarded, setDiscarded] = useState(false);
  const marker = receptionWriteKey(owner, appointment.appointment_id);
  const write = useReceptionWrite(marker);
  const attempt = write?.kind === "change" ? write : undefined;
  const target = {
    appointment_id: appointment.appointment_id,
    base_modified: appointment.modified,
  };
  const canMove =
    appointment.can_reschedule === true &&
    Boolean(appointment.appointment_for) &&
    get("write.appointment.reschedule") === "enabled";
  const canCancel =
    appointment.can_cancel === true &&
    get("write.appointment.cancel") === "enabled";
  const context = JSON.stringify([
    target.appointment_id,
    normalizeVersion(target.base_modified) ?? target.base_modified,
    appointment.appointment_for,
    ...[
      appointment.practitioner,
      appointment.department,
      appointment.service_unit,
    ].map((link) => (link ? [link.id, link.label] : null)),
  ]);
  const currentDraft =
    draft?.context === context &&
    (draft.action === "move" ? canMove : canCancel)
      ? draft
      : undefined;
  const expiredDraft = Boolean(draft && !currentDraft);
  const block =
    !fresh ||
    reading ||
    Boolean(write) ||
    expiredDraft ||
    failure === "stale" ||
    failure === "denied";
  const showMove = currentDraft?.action === "move";
  const showCancel = currentDraft?.action === "cancel" && !block;
  const slotFailure =
    failure === "unavailable" &&
    showMove &&
    appointment.appointment_for === "Practitioner";
  const shownNotice: Notice | undefined =
    notice ??
    (attempt?.state === "confirmed"
      ? ({
          ...attempt.result,
          kind: "saved",
          action: attempt.intent.action,
        } as const)
      : undefined);

  useEffect(() => {
    if (expiredDraft) {
      setDraft(undefined);
      setDiscarded(true);
    }
  }, [expiredDraft]);

  useEffect(() => {
    if (
      notice ||
      discarded ||
      failure === "stale" ||
      failure === "denied" ||
      attempt?.state === "uncertain"
    ) {
      heading.current?.focus();
    }
  }, [attempt?.state, discarded, failure, notice]);

  function open(action: Intent["action"]) {
    setNotice(undefined);
    setFailure(undefined);
    setDiscarded(false);
    setDraft({ action, context, target });
  }

  async function submit(intent: Intent): Promise<Failure | undefined> {
    if (
      block ||
      intent.action !== currentDraft?.action ||
      intent.input.base_modified !== currentDraft.target.base_modified ||
      (intent.action === "cancel" ? !canCancel : !canMove)
    )
      return;
    if (
      !beginReceptionWrite(marker, { kind: "change", intent, state: "sending" })
    )
      return;
    const current = captureClinicRequestContext();
    setFailure(undefined);
    if (intent.action === "cancel") setDraft(undefined);
    let result: Receipt;
    try {
      result =
        intent.action === "cancel"
          ? await cancel(intent.input)
          : await reschedule(intent.input);
    } catch (error) {
      const kind = changeError(error);
      // A write whose context changed may still have reached the server.
      if (kind === "uncertain" || !current()) {
        updateReceptionWrite(marker, {
          kind: "change",
          intent,
          state: "uncertain",
        });
        if (current()) setDraft(undefined);
        return "uncertain";
      }
      updateReceptionWrite(marker);
      setFailure(kind);
      if (kind !== "unavailable") setDraft(undefined);
      return kind;
    }
    updateReceptionWrite(marker, {
      kind: "change",
      intent,
      state: "confirmed",
      result,
    });
    if (!current()) return;
    setDraft(undefined);
    setNotice({ ...result, kind: "saved", action: intent.action });
    setReading(true);
    try {
      const read = await readDetail();
      const kind = receiptState(read, result, intent.input.base_modified);
      if (current() && kind) {
        setNotice(settledNotice(result, intent, kind));
        updateReceptionWrite(marker);
      }
    } catch {
      // Keep the confirmed-write lock until fresh detail matches the receipt.
    } finally {
      if (current()) {
        setReading(false);
        void refreshRelated();
      }
    }
  }

  async function readAgain() {
    const current = captureClinicRequestContext();
    setDraft(undefined);
    setReading(true);
    try {
      const detail = await readDetail();
      if (!current() || !detail) return;
      setFailure(undefined);
      if (attempt?.state === "confirmed") {
        const kind = receiptState(
          detail,
          attempt.result,
          attempt.intent.input.base_modified,
        );
        if (kind) {
          setNotice(settledNotice(attempt.result, attempt.intent, kind));
          updateReceptionWrite(marker);
        }
      } else if (attempt?.state === "uncertain") {
        if (observed(detail, attempt.intent)) {
          updateReceptionWrite(marker);
          setNotice({
            ...detail,
            kind: "observed",
            action: attempt.intent.action,
          });
          void refreshRelated();
        } else setUnconfirmed(true);
      }
    } catch {
      // A failed read does not settle a write.
    } finally {
      if (current()) setReading(false);
    }
  }

  if (
    !canMove &&
    !canCancel &&
    !attempt &&
    !shownNotice &&
    !failure &&
    !discarded
  )
    return null;
  const status =
    shownNotice &&
    t(`managerAppointments.status.${shownNotice.status}`, {
      defaultValue: shownNotice.status,
    });
  const timing = shownNotice?.verifiedTiming;
  const savedEnd =
    fresh &&
    timing &&
    shownNotice &&
    timing.revision === normalizeVersion(appointment.modified) &&
    appointment.status !== "Cancelled" &&
    appointment.appointment_date === shownNotice.appointment_date &&
    withSeconds(appointment.appointment_time) ===
      withSeconds(shownNotice.appointment_time)
      ? timing.end
      : undefined;
  return (
    <section
      className="reception-appointment-changes"
      aria-labelledby={headingId}
    >
      <h3 id={headingId} ref={heading} tabIndex={-1}>
        {t(key("title"))}
      </h3>
      <div role="status">
        {shownNotice && (
          <p className="reception-change-message">
            {t(
              key(
                shownNotice.kind !== "saved"
                  ? shownNotice.kind
                  : shownNotice.action === "move"
                    ? "moved"
                    : "cancelled",
              ),
              {
                status,
                date: shownNotice.appointment_date,
                time: time(shownNotice.appointment_time),
              },
            )}
          </p>
        )}
        {savedEnd && (
          <p>{t("appointmentWrite.savedEnd", { time: savedEnd })}</p>
        )}
        {unconfirmed && attempt?.state === "uncertain" && (
          <p>{t(key("notConfirmed"))}</p>
        )}
        {(attempt?.state === "sending" || reading) && (
          <p>
            {t(
              attempt?.state === "sending"
                ? "appointmentWrite.saving"
                : "common.loading",
            )}
          </p>
        )}
      </div>
      <div role="alert">
        {attempt?.state === "uncertain" && (
          <p className="reception-change-message">{t(key("uncertain"))}</p>
        )}
        {(expiredDraft || discarded) && (
          <p className="reception-change-message">{t(key("discarded"))}</p>
        )}
        {failure && (
          <p className="reception-change-message">
            {t(
              key(
                failure === "unavailable" && !slotFailure
                  ? "changeUnavailable"
                  : failure,
              ),
            )}
          </p>
        )}
        {attempt?.state === "confirmed" && !reading && (
          <p className="reception-change-message">{t(key("refreshFailed"))}</p>
        )}
      </div>
      <div className="appointment-write-actions">
        {!block && canMove && (
          <Button
            variant="secondary"
            aria-expanded={showMove}
            aria-controls={showMove ? formId : undefined}
            onClick={(event) => {
              moveButton.current = event.currentTarget;
              if (showMove) closeMove();
              else open("move");
            }}
          >
            {t(key("move"))}
          </Button>
        )}
        {!block && !showMove && canCancel && (
          <Button variant="secondary" onClick={() => open("cancel")}>
            {t(key("cancel"))}
          </Button>
        )}
        {(attempt?.state === "uncertain" ||
          attempt?.state === "confirmed" ||
          failure === "stale" ||
          failure === "denied") && (
          <Button
            variant="secondary"
            disabled={reading || !fresh}
            onClick={() => void readAgain()}
          >
            {t(key(attempt?.state === "uncertain" ? "check" : "reload"))}
          </Button>
        )}
      </div>
      {showMove && (
        <MoveForm
          id={formId}
          key={context}
          appointment={appointment}
          target={currentDraft.target}
          authGeneration={authGeneration}
          blocked={block}
          onSubmit={(input) => submit({ action: "move", input })}
          onStale={() => {
            setFailure("stale");
            void readAgain();
          }}
          onClose={closeMove}
        />
      )}
      {showCancel && (
        <CancelDialog
          appointment={appointment}
          onClose={() => setDraft(undefined)}
          onConfirm={() =>
            void submit({ action: "cancel", input: currentDraft.target })
          }
        />
      )}
    </section>
  );

  function closeMove() {
    setDraft(undefined);
    setFailure(undefined);
    if (moveButton.current?.isConnected) moveButton.current.focus();
    else heading.current?.focus();
  }
}

function MoveForm({
  id,
  appointment,
  target,
  authGeneration,
  blocked,
  onClose,
  onStale,
  onSubmit,
}: {
  id: string;
  appointment: Appointment;
  target: Target;
  authGeneration: number;
  blocked: boolean;
  onClose: () => void;
  onStale: () => void;
  onSubmit: (input: Move) => Promise<Failure | undefined>;
}) {
  const { t } = useTranslation();
  const dateId = useId();
  const slotId = useId();
  const slotHintId = useId();
  const dateInput = useRef<HTMLInputElement>(null);
  const [date, setDate] = useState(appointment.appointment_date);
  const [department, setDepartment] = useState(appointment.department);
  const [practitioner, setPractitioner] = useState(appointment.practitioner);
  const [unit, setUnit] = useState(appointment.service_unit);
  const [selectedSlot, setSelectedSlot] = useState("");
  const isPractitioner = appointment.appointment_for === "Practitioner";
  const dateOK = Boolean(
    date && (!appointment.site_today || date >= appointment.site_today),
  );
  const availabilityInput =
    isPractitioner && dateOK && practitioner
      ? {
          ...target,
          appointment_date: date,
          practitioner: practitioner.id,
          department: department?.id ?? null,
        }
      : null;
  const slots = useQuery({
    queryKey: [
      "reception-change-availability",
      authGeneration,
      availabilityInput,
    ],
    queryFn: availabilityInput
      ? ({ signal }) => availability(availabilityInput, signal)
      : skipToken,
    enabled: !blocked,
    retry: false,
    gcTime: 0,
    refetchOnWindowFocus: false,
  });
  const slotKey = (slot: Slot) =>
    JSON.stringify([slot.appointment_time, slot.service_unit]);
  const choices = slots.isSuccess && !slots.isFetching ? slots.data.slots : [];
  const slot = choices.find((choice) => slotKey(choice) === selectedSlot);
  const timingNote = slot
    ? slot.visit_end_time === null
      ? t("appointmentWrite.queueWindow")
      : slot.visit_end_time
        ? t("appointmentWrite.estimatedEnd", { time: slot.visit_end_time })
        : t("appointmentWrite.estimateUnavailable")
    : undefined;
  const proposedLink = isPractitioner
    ? practitioner
    : appointment.appointment_for === "Department"
      ? department
      : unit;
  const currentLink = isPractitioner
    ? appointment.practitioner
    : appointment.appointment_for === "Department"
      ? appointment.department
      : appointment.service_unit;
  const input = !dateOK
    ? null
    : isPractitioner
      ? availabilityInput && slot
        ? {
            ...availabilityInput,
            appointment_time: slot.appointment_time,
            service_unit: slot.service_unit,
          }
        : null
      : appointment.appointment_for === "Department" && department
        ? { ...target, appointment_date: date, department: department.id }
        : appointment.appointment_for === "Service Unit" && unit
          ? { ...target, appointment_date: date, service_unit: unit.id }
          : null;

  useEffect(() => {
    dateInput.current?.focus();
  }, []);

  function slotLabel(option: Slot) {
    const range = `${time(option.appointment_time)}–${time(option.end_time)}`;
    return option.service_unit_label
      ? `${range} · ${option.service_unit_label}`
      : range;
  }

  const linkProps = { target, authGeneration, disabled: blocked, onStale };
  return (
    <form
      id={id}
      className="appointment-write-form"
      aria-label={t(key("move"))}
      onSubmit={(event) => {
        event.preventDefault();
        if (!input || blocked) return;
        void onSubmit(input).then((failure) => {
          if (failure === "unavailable" && isPractitioner) {
            setSelectedSlot("");
            void slots.refetch();
          }
        });
      }}
    >
      <div className="appointment-form reception-change-fields">
        <label htmlFor={dateId}>
          {t(key("date"))}
          <input
            ref={dateInput}
            id={dateId}
            type="date"
            value={date}
            min={appointment.site_today}
            required
            disabled={blocked}
            onChange={(event) => {
              setDate(event.target.value);
              setSelectedSlot("");
            }}
          />
        </label>
        {(isPractitioner || appointment.appointment_for === "Department") && (
          <ChangeLink
            {...linkProps}
            field="department"
            selected={department}
            required={!isPractitioner}
            onSelect={(next) => {
              if (next?.id !== department?.id) {
                setPractitioner(undefined);
                setSelectedSlot("");
              }
              setDepartment(next);
            }}
          />
        )}
        {isPractitioner && (
          <ChangeLink
            key={department?.id ?? ""}
            {...linkProps}
            field="practitioner"
            department={department?.id}
            selected={practitioner}
            required
            onSelect={(next) => {
              setPractitioner(next);
              setSelectedSlot("");
            }}
          />
        )}
        {appointment.appointment_for === "Service Unit" && (
          <ChangeLink
            {...linkProps}
            field="service_unit"
            selected={unit}
            required
            onSelect={setUnit}
          />
        )}
        {isPractitioner && (
          <div className="appointment-write-inline">
            <label htmlFor={slotId}>
              {t("appointmentWrite.scheduleWindow")}
            </label>
            <select
              id={slotId}
              aria-describedby={slotHintId}
              value={slot ? selectedSlot : ""}
              required
              disabled={blocked || choices.length === 0}
              onChange={(event) => setSelectedSlot(event.target.value)}
            >
              <option value="">{t("patientWrite.select")}</option>
              {choices.map((choice) => (
                <option key={slotKey(choice)} value={slotKey(choice)}>
                  {slotLabel(choice)}
                </option>
              ))}
            </select>
            <div id={slotHintId} role="status">
              {!availabilityInput
                ? t(key("slotPrompt"))
                : slots.isFetching
                  ? t("common.loading")
                  : slots.isSuccess && !choices.length
                    ? t("appointmentWrite.noSlots")
                    : timingNote}
            </div>
            {slots.isError && (
              <div role="alert">
                <p>
                  {t(
                    key(
                      changeError(slots.error) === "stale"
                        ? "stale"
                        : "slotsFailed",
                    ),
                  )}
                </p>
                <Button
                  variant="secondary"
                  disabled={blocked}
                  onClick={
                    changeError(slots.error) === "stale"
                      ? onStale
                      : () => void slots.refetch()
                  }
                >
                  {t(
                    key(
                      changeError(slots.error) === "stale"
                        ? "reload"
                        : "refreshTimes",
                    ),
                  )}
                </Button>
              </div>
            )}
          </div>
        )}
      </div>
      {input && (
        <dl className="reception-change-summary">
          <div>
            <dt>{t(key("current"))}</dt>
            <dd>
              {appointment.appointment_date} ·{" "}
              {time(appointment.appointment_time)}
              {currentLink && ` · ${currentLink.label}`}
            </dd>
          </div>
          <div>
            <dt>{t(key("proposed"))}</dt>
            <dd>
              {date}
              {proposedLink && ` · ${proposedLink.label}`}
            </dd>
            {slot && (
              <dd>{t(key("proposedWindow"), { window: slotLabel(slot) })}</dd>
            )}
            {timingNote && <dd>{timingNote}</dd>}
          </div>
        </dl>
      )}
      <div className="appointment-write-actions">
        <Button type="submit" disabled={blocked || !input}>
          {t(key("save"))}
        </Button>
        <Button variant="secondary" disabled={blocked} onClick={onClose}>
          {t(key("close"))}
        </Button>
      </div>
    </form>
  );
}

function ChangeLink({
  field,
  target,
  authGeneration,
  department,
  selected,
  required,
  disabled,
  onSelect,
  onStale,
}: {
  field: Field;
  target: Target;
  authGeneration: number;
  department?: string;
  selected?: LinkOption;
  required: boolean;
  disabled: boolean;
  onSelect: (option?: LinkOption) => void;
  onStale: () => void;
}) {
  const { t } = useTranslation();
  const selectId = useId();
  const hintId = useId();
  const [search, setSearch] = useState("");
  const [query, setQuery] = useState("");
  useEffect(() => {
    const timer = window.setTimeout(() => setQuery(search.trim()), 250);
    return () => window.clearTimeout(timer);
  }, [search]);
  const input = {
    ...target,
    field,
    txt: query,
    ...(department ? { department } : {}),
  };
  const matches = useQuery({
    queryKey: ["reception-change-links", authGeneration, input],
    queryFn: ({ signal }) => options(input, signal),
    enabled: !disabled && query === search.trim(),
    retry: false,
    gcTime: 0,
    refetchOnWindowFocus: false,
  });
  const found = query === search.trim() ? (matches.data?.options ?? []) : [];
  const choices =
    selected && !found.some(({ id }) => id === selected.id)
      ? [selected, ...found]
      : found;
  const loading = !disabled && (query !== search.trim() || matches.isFetching);
  const searchLabel = t(
    field === "service_unit"
      ? key("searchUnit")
      : `appointmentWrite.search.${field}`,
  );
  const selectLabel = t(
    {
      practitioner: "appointment.doctor",
      department: required
        ? "appointmentWrite.department"
        : "appointmentWrite.optionalDepartment",
      service_unit: key("serviceUnit"),
    }[field],
  );
  return (
    <div className="appointment-write-inline">
      <label htmlFor={selectId}>{selectLabel}</label>
      <input
        type="search"
        aria-label={searchLabel}
        placeholder={searchLabel}
        autoComplete="off"
        maxLength={100}
        value={search}
        disabled={disabled}
        onChange={(event) => setSearch(event.target.value)}
      />
      <select
        id={selectId}
        value={selected?.id ?? ""}
        aria-describedby={hintId}
        required={required}
        disabled={disabled || loading || (matches.isError && !selected)}
        onChange={(event) =>
          onSelect(choices.find(({ id }) => id === event.target.value))
        }
      >
        <option value="">{t("patientWrite.select")}</option>
        {choices.map(({ id, label }) => (
          <option key={id} value={id}>
            {label}
          </option>
        ))}
      </select>
      <div id={hintId} role="status">
        {loading
          ? t("common.loading")
          : matches.isSuccess && !choices.length
            ? t("appointmentWrite.noMatches")
            : null}
      </div>
      {matches.isError && (
        <div role="alert">
          <p>
            {t(
              key(
                changeError(matches.error) === "stale"
                  ? "stale"
                  : "optionsFailed",
              ),
            )}
          </p>
          <Button
            variant="secondary"
            disabled={disabled}
            onClick={
              changeError(matches.error) === "stale"
                ? onStale
                : () => void matches.refetch()
            }
          >
            {t(
              changeError(matches.error) === "stale"
                ? key("reload")
                : "action.retry",
            )}
          </Button>
        </div>
      )}
    </div>
  );
}

function CancelDialog({
  appointment,
  onClose,
  onConfirm,
}: {
  appointment: Appointment;
  onClose: () => void;
  onConfirm: () => void;
}) {
  const { t } = useTranslation();
  const dialog = useRef<HTMLDialogElement>(null);
  const title = useId();
  const description = useId();
  useEffect(() => {
    const node = dialog.current;
    if (!node) return;
    const opener = document.activeElement;
    node.showModal();
    node.querySelector("button")?.focus();
    return () => {
      node.close();
      if (opener instanceof HTMLElement && opener.isConnected) opener.focus();
    };
  }, []);
  return (
    <dialog
      ref={dialog}
      className="appointment-check-in reception-change-dialog"
      aria-labelledby={title}
      aria-describedby={description}
      onCancel={(event) => {
        event.preventDefault();
        onClose();
      }}
    >
      <h2 id={title}>{t(key("cancelTitle"))}</h2>
      <p>
        <strong>
          {appointment.appointment_date} · {time(appointment.appointment_time)}
        </strong>
        {` ${(appointment.practitioner ?? appointment.department ?? appointment.service_unit)?.label ?? ""}`}
      </p>
      <p id={description}>{t(key("cancelEffect"))}</p>
      <div className="appointment-write-actions">
        <Button variant="secondary" onClick={onClose}>
          {t(key("keep"))}
        </Button>
        <Button variant="danger" onClick={onConfirm}>
          {t(key("confirmCancel"))}
        </Button>
      </div>
    </dialog>
  );
}
