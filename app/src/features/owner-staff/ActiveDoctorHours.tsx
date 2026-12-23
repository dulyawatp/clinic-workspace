import { type FormEvent, useEffect, useId, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Button, Card } from "../../design/components";
import {
  addActiveSlot,
  type ActiveDoctorPage,
  type ActiveHours,
  type ActiveSlot,
  readActiveHours,
  searchActiveDoctors,
} from "../../transport/native/active-doctor-hours";
import { captureClinicRequestContext } from "../../transport/native/frappe";
import "./active-doctor-hours.css";

const days = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"] as const;
const fields = [
  ["from_time", "start", "time", "from"],
  ["to_time", "end", "time", "to"],
  ["duration", "duration", "number", "duration"],
  ["maximum_appointments", "capacity", "number", "maximum"],
] as const;
const emptySlot = { day: "", from_time: "", to_time: "", duration: "", maximum_appointments: "" };
type Draft = typeof emptySlot;
type Pending = "searching" | "reading" | "saving";
type Failure = Exclude<Awaited<ReturnType<typeof addActiveSlot>>["kind"], "ready"> | "overlap" | "badSlot";
type Addition = Parameters<typeof addActiveSlot>[0];
type Selection = ActiveHours["schedules"][number];

function scheduleKey(entry: Selection, entries: Selection[]) {
  return entries.filter(({ schedule }) => schedule === entry.schedule).length === 1
    ? entry.schedule
    : JSON.stringify([entry.schedule, entry.unit]);
}

function minutes(value: string) {
  return Number(value.slice(0, 2)) * 60 + Number(value.slice(3, 5));
}

function validSlot(draft: Draft): ActiveSlot | null {
  const day = days.find((value) => value === draft.day);
  const time = /^(?:[01]\d|2[0-3]):[0-5]\d$/;
  const duration = Number(draft.duration);
  const maximum = Number(draft.maximum_appointments);
  if (!day || !time.test(draft.from_time) || !time.test(draft.to_time) ||
    !Number.isFinite(duration) || duration <= 0 ||
    !Number.isSafeInteger(maximum) || maximum <= 0 ||
    duration * maximum > minutes(draft.to_time) - minutes(draft.from_time)) return null;
  return { day, from_time: draft.from_time, to_time: draft.to_time, duration, maximum_appointments: maximum };
}

function SlotDetails({ slot }: { slot: ActiveSlot }) {
  const { t } = useTranslation();
  return (
    <p className="active-hours-slot">{t("activeHours.slotDetails", {
      day: t(`ownerHours.day.${slot.day}`),
      from: slot.from_time,
      to: slot.to_time,
      duration: slot.duration,
      maximum: slot.maximum_appointments,
    })}</p>
  );
}

export function ActiveDoctorHours() {
  const { t } = useTranslation();
  const panelId = useId();
  const queryField = useRef<HTMLInputElement>(null);
  const editDay = useRef<HTMLSelectElement>(null);
  const reviewHeading = useRef<HTMLHeadingElement>(null);
  const savedMessage = useRef<HTMLParagraphElement>(null);
  const request = useRef<AbortController | null>(null);
  const currentHours = useRef<(() => boolean) | null>(null);
  const writing = useRef(false);

  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [page, setPage] = useState<ActiveDoctorPage | null>(null);
  const [doctor, setDoctor] = useState("");
  const [hours, setHours] = useState<ActiveHours | null>(null);
  const [schedule, setSchedule] = useState("");
  const [draft, setDraft] = useState<Draft>(emptySlot);
  const [review, setReview] = useState<Addition | null>(null);
  const [pending, setPending] = useState<Pending | null>(null);
  const [failure, setFailure] = useState<Failure | null>(null);
  const [saved, setSaved] = useState(false);
  const editingAgain = useRef(false);

  useEffect(() => () => request.current?.abort(), []);
  useEffect(() => {
    if (open) queryField.current?.focus();
  }, [open]);
  useEffect(() => {
    if (review) reviewHeading.current?.focus();
    else if (editingAgain.current) {
      editingAgain.current = false;
      editDay.current?.focus();
    }
  }, [review]);
  useEffect(() => {
    if (saved) savedMessage.current?.focus();
  }, [saved]);

  const selected = hours?.schedules.find((entry) => scheduleKey(entry, hours.schedules) === schedule);
  const slots = selected && [...selected.slots].sort((a, b) =>
    days.findIndex((day) => day === a.day) - days.findIndex((day) => day === b.day) ||
    a.from_time.localeCompare(b.from_time)
  );

  function resetDraft() {
    setDraft(emptySlot);
    setReview(null);
    setSaved(false);
  }

  function clearSelection() {
    currentHours.current = null;
    setDoctor("");
    setHours(null);
    setSchedule("");
    resetDraft();
  }

  function clearSearch() {
    request.current?.abort();
    setPage(null);
    setPending(null);
    setFailure(null);
    clearSelection();
  }

  async function runRequest<T>(
    stage: Pending,
    load: (signal: AbortSignal) => Promise<{ kind: "ready"; value: T } | { kind: Exclude<Failure, "overlap" | "badSlot"> }>,
    onReady: (value: T, isCurrent: () => boolean) => void,
  ) {
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    const isCurrent = captureClinicRequestContext();
    setFailure(null);
    setPending(stage);
    try {
      const result = await load(controller.signal);
      if (controller.signal.aborted) return;
      if (!isCurrent()) setFailure(stage === "saving" ? "uncertain" : "expired");
      else if (result.kind === "ready") onReady(result.value, isCurrent);
      else setFailure(result.kind);
    } catch {
      if (!controller.signal.aborted) setFailure(stage === "saving" ? "uncertain" : "unavailable");
    } finally {
      if (!controller.signal.aborted) setPending(null);
    }
  }

  function search(pageNumber: number) {
    if (writing.current || pending === "searching") return;
    clearSearch();
    void runRequest("searching", (signal) => searchActiveDoctors(pageNumber, query.trim(), signal), (value) => setPage(value));
  }

  function chooseDoctor(id: string) {
    if (writing.current) return;
    request.current?.abort();
    clearSelection();
    setDoctor(id);
    setPending(null);
    setFailure(null);
    if (!id) return;
    void runRequest("reading", (signal) => readActiveHours(id, signal), (value, isCurrent) => {
      if (value.practitioner !== id) {
        setFailure("unavailable");
        return;
      }
      currentHours.current = isCurrent;
      setHours(value);
    });
  }

  function prepare(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (writing.current || review || !hours || !selected || saved) return;
    if (!currentHours.current?.()) {
      clearSelection();
      setFailure("expired");
      return;
    }
    const slot = validSlot(draft);
    if (!slot) {
      setFailure("badSlot");
      return;
    }
    if (hours.schedules.some(({ slots }) => slots.some((old) =>
      old.day === slot.day && minutes(old.from_time) < minutes(slot.to_time) &&
      minutes(slot.from_time) < minutes(old.to_time)
    ))) {
      setFailure("overlap");
      return;
    }
    setFailure(null);
    setReview({ practitioner: hours.practitioner, schedule: selected.schedule, unit: selected.unit, version: selected.version, slot });
  }

  async function confirm() {
    if (!review || writing.current) return;
    if (!currentHours.current?.()) {
      clearSelection();
      setFailure("expired");
      return;
    }
    if (hours?.practitioner !== review.practitioner || !selected ||
      selected.schedule !== review.schedule || selected.unit !== review.unit || selected.version !== review.version) {
      clearSelection();
      setFailure("conflict");
      return;
    }
    writing.current = true;
    currentHours.current = null;
    let confirmed = false;
    try {
      await runRequest("saving", (signal) => addActiveSlot(review, signal, selected.slots), (value, isCurrent) => {
        if (value.practitioner !== review.practitioner) {
          setFailure("uncertain");
          return;
        }
        confirmed = true;
        currentHours.current = isCurrent;
        setHours(value);
        setSaved(true);
      });
    } finally {
      setReview(null);
      setDraft(emptySlot);
      if (!confirmed) clearSelection();
      writing.current = false;
    }
  }

  const saving = pending === "saving";

  return (
    <Card
      className="active-hours"
      flush
      title={t("activeHours.title")}
      hint={t("activeHours.description")}
      actions={
        <Button
          data-testid="active-hours-open"
          aria-expanded={open}
          aria-controls={panelId}
          disabled={saving}
          onClick={(event) => {
            if (writing.current) return;
            if (open) {
              clearSearch();
              setQuery("");
              event.currentTarget.focus();
            }
            setOpen(!open);
          }}
        >
          {t(open ? "action.close" : "activeHours.open")}
        </Button>
      }
    >
      <div id={panelId} hidden={!open}>
        {open && (
          <>
            <div className="active-hours-picker">
              <form className="active-hours-search" onSubmit={(event) => { event.preventDefault(); search(1); }}>
                <label className="pc-field">
                  <span className="pc-field__label">{t("activeHours.query")}</span>
                  <input
                    ref={queryField}
                    type="search"
                    data-testid="active-hours-query"
                    value={query}
                    disabled={saving}
                    onChange={(event) => {
                      clearSearch();
                      setQuery(event.target.value);
                    }}
                  />
                </label>
                <Button type="submit" data-testid="active-hours-search" disabled={saving || pending === "searching"}>
                  {t("action.search")}
                </Button>
              </form>
              <div className="active-hours-feedback" role="status">
                {pending && !saving && t(`activeHours.${pending}`)}
                {page && !page.items.length && t("activeHours.noDoctors")}
                {hours && !hours.schedules.length && t("activeHours.noSchedules")}
              </div>
              {page && (
                <>
                  {page.items.length > 0 && (
                    <section className="active-hours-results" aria-labelledby={`${panelId}-doctors`}>
                      <h3 id={`${panelId}-doctors`}>{t("activeHours.chooseDoctor")}</h3>
                      <p className="pc-note">{t("activeHours.doctorHint")}</p>
                      <ul className="active-hours-doctors" role="list">
                        {page.items.map(({ id, name }) => (
                          <li key={id}>
                            <Button className="active-hours-doctor" data-testid="active-hours-doctor"
                              aria-pressed={doctor === id} disabled={saving}
                              onClick={() => chooseDoctor(id)}>
                              <strong>{name}</strong>
                              <span>{id}</span>
                            </Button>
                          </li>
                        ))}
                      </ul>
                    </section>
                  )}
                  {(page.page > 1 || page.hasNext) && (
                    <nav className="active-hours-pager" aria-label={t("activeHours.resultsPages")}>
                      <Button onClick={() => search(page.page - 1)} disabled={saving || page.page <= 1}>{t("action.back")}</Button>
                      <span>{t("activeHours.page", { page: page.page })}</span>
                      <Button onClick={() => search(page.page + 1)} disabled={saving || !page.hasNext}>{t("action.next")}</Button>
                    </nav>
                  )}
                </>
              )}
              {hours && hours.schedules.length > 0 && (
                <label className="pc-field">
                  <span className="pc-field__label">{t("activeHours.schedule")}</span>
                  <select data-testid="active-hours-schedule" value={schedule} disabled={saving}
                    onChange={(event) => {
                      setSchedule(event.target.value);
                      resetDraft();
                      setFailure(null);
                    }}>
                    <option value="">{t("activeHours.chooseSchedule")}</option>
                    {hours.schedules.map((entry) => (
                      <option key={scheduleKey(entry, hours.schedules)} value={scheduleKey(entry, hours.schedules)}>
                        {entry.unit} · {entry.schedule}
                      </option>
                    ))}
                  </select>
                </label>
              )}
            </div>

            {hours && selected && slots && (
              <div className="active-hours-workspace">
                <section className="active-hours-current" aria-labelledby={`${panelId}-current`}>
                  <h3 id={`${panelId}-current`}>{t("activeHours.current")}</h3>
                  <p className="active-hours-context"><strong>{selected.unit}</strong> · {selected.schedule}</p>
                  {slots.length ? (
                    <ul className="active-hours-list" role="list">
                      {slots.map((slot, index) => (
                        <li key={`${slot.day}-${slot.from_time}-${index}`}><SlotDetails slot={slot} /></li>
                      ))}
                    </ul>
                  ) : <p className="pc-note">{t("activeHours.noSlots")}</p>}
                </section>

                <section className="active-hours-add" aria-labelledby={`${panelId}-add`}>
                  {saved ? (
                    <>
                      <h3 id={`${panelId}-add`}>{t("activeHours.savedTitle")}</h3>
                      <p tabIndex={-1} ref={savedMessage} role="status" data-testid="active-hours-saved">
                        {t("activeHours.saved")}
                      </p>
                    </>
                  ) : review ? (
                    <>
                      <h3 id={`${panelId}-add`} ref={reviewHeading} tabIndex={-1}>{t("activeHours.reviewTitle")}</h3>
                      <p className="active-hours-context">{hours.name} · {hours.practitioner}<br />{review.unit} · {review.schedule}</p>
                      <SlotDetails slot={review.slot} />
                      <p className="pc-note">{t("activeHours.preserve")}</p>
                      <div className="active-hours-actions">
                        <Button disabled={saving} onClick={() => {
                          editingAgain.current = true;
                          setReview(null);
                        }}>{t("activeHours.edit")}</Button>
                        <Button variant="primary" data-testid="active-hours-confirm" disabled={saving} onClick={() => void confirm()}>
                          {t(saving ? "activeHours.saving" : "activeHours.confirm")}
                        </Button>
                      </div>
                    </>
                  ) : currentHours.current && (
                    <>
                      <h3 id={`${panelId}-add`}>{t("activeHours.add")}</h3>
                      <p className="pc-note">{t("activeHours.weekly")}</p>
                      <form className="active-hours-editor" onSubmit={prepare} noValidate>
                        <label className="pc-field active-hours-day">
                          <span className="pc-field__label">{t("ownerHours.day")}</span>
                          <select ref={editDay} data-testid="active-hours-day" value={draft.day} required
                            onChange={(event) => {
                              setDraft({ ...draft, day: event.target.value });
                              setFailure(null);
                            }}>
                            <option value="">{t("activeHours.chooseDay")}</option>
                            {days.map((day) => <option key={day} value={day}>{t(`ownerHours.day.${day}`)}</option>)}
                          </select>
                        </label>
                        {fields.map(([field, label, type, testId]) => (
                          <label className="pc-field" key={field}>
                            <span className="pc-field__label">{t(`ownerHours.${label}`)}</span>
                            <input
                              type={type}
                              required
                              step={field === "duration" ? "any" : undefined}
                              data-testid={`active-hours-${testId}`}
                              value={draft[field]}
                              onChange={(event) => {
                                setDraft({ ...draft, [field]: event.target.value });
                                setFailure(null);
                              }}
                            />
                          </label>
                        ))}
                        {(failure === "badSlot" || failure === "overlap") && (
                          <p className="active-hours-inline-error" role="alert">{t(`activeHours.error.${failure}`)}</p>
                        )}
                        <div className="active-hours-actions">
                          <Button type="submit" variant="primary" data-testid="active-hours-review">{t("activeHours.review")}</Button>
                        </div>
                      </form>
                    </>
                  )}
                </section>
              </div>
            )}
            {failure && failure !== "badSlot" && failure !== "overlap" && (
              <p className="active-hours-error" role="alert">{t(`activeHours.error.${failure}`)}</p>
            )}
          </>
        )}
      </div>
    </Card>
  );
}
