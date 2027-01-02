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
  ["from_time", "start", "from"],
  ["to_time", "end", "to"],
] as const;
type Draft = {
  weekdays: ActiveSlot["day"][];
  createSlots: boolean;
  from_time: string;
  to_time: string;
  duration: string;
  maximum: string | null;
};
const emptyDraft: Draft = {
  weekdays: [], createSlots: true, from_time: "09:00", to_time: "12:00", duration: "15", maximum: null,
};
type Pending = "searching" | "reading" | "saving";
type Failure = Exclude<Awaited<ReturnType<typeof addActiveSlot>>["kind"], "ready"> | "badSlot";
type Addition = Parameters<typeof addActiveSlot>[0];
type Review = { addition: Addition | null; rows: ActiveSlot[]; omitted: ActiveSlot[] };
type Selection = ActiveHours["schedules"][number];
const time = /^(?:[01]\d|2[0-3]):[0-5]\d$/;

function scheduleKey(entry: Selection, entries: Selection[]) {
  return entries.filter(({ schedule }) => schedule === entry.schedule).length === 1
    ? entry.schedule
    : JSON.stringify([entry.schedule, entry.unit]);
}

function minutes(value: string) {
  return Number(value.slice(0, 2)) * 60 + Number(value.slice(3, 5));
}

function clock(value: number) {
  return `${String(Math.floor(value / 60)).padStart(2, "0")}:${String(value % 60).padStart(2, "0")}`;
}

function suggestedMaximum(draft: Draft) {
  const duration = Number(draft.duration);
  if (!time.test(draft.from_time) || !time.test(draft.to_time) || !Number.isFinite(duration) || duration <= 0) return "";
  const maximum = Math.floor((minutes(draft.to_time) - minutes(draft.from_time)) / duration);
  return maximum > 0 && Number.isSafeInteger(maximum) ? String(maximum) : "";
}

function draftRows(draft: Draft): ActiveSlot[] {
  const { from_time, to_time } = draft;
  const duration = Number(draft.duration);
  if (!draft.weekdays.length || !time.test(from_time) || !time.test(to_time) ||
    !Number.isFinite(duration) || duration <= 0) return [];

  const start = minutes(from_time);
  const end = minutes(to_time);
  const weekdays = days.filter((day) => draft.weekdays.includes(day));
  if (!draft.createSlots) {
    const maximum = Number(draft.maximum ?? suggestedMaximum(draft));
    if (!Number.isSafeInteger(maximum) || maximum <= 0 || duration * maximum > end - start) return [];
    return weekdays.map((day) => ({ day, from_time, to_time, duration, maximum_appointments: maximum }));
  }

  if (!Number.isSafeInteger(duration)) return [];
  return weekdays.flatMap((day) => {
    const rows: ActiveSlot[] = [];
    for (let from = start; from + duration <= end; from += duration) {
      rows.push({
        day, from_time: clock(from), to_time: clock(from + duration),
        duration: 0, maximum_appointments: 0,
      });
    }
    return rows;
  });
}

function SlotDetails({ slot }: { slot: ActiveSlot }) {
  const { t } = useTranslation();
  const timed = slot.maximum_appointments === 0;
  return (
    <p className="active-hours-slot">{t(timed ? "activeHours.timedDetails" : "activeHours.slotDetails", {
      day: t(`ownerHours.day.${slot.day}`),
      from: slot.from_time,
      to: slot.to_time,
      duration: timed ? minutes(slot.to_time) - minutes(slot.from_time) : slot.duration,
      maximum: slot.maximum_appointments,
    })}</p>
  );
}

function SlotList({ rows, label }: { rows: ActiveSlot[]; label?: string }) {
  const list = (
    <ul className="active-hours-list" role="list">
      {rows.map((slot, index) => (
        <li key={`${slot.day}-${slot.from_time}-${index}`}><SlotDetails slot={slot} /></li>
      ))}
    </ul>
  );
  return label && rows.length > 8
    ? <div className="active-hours-list-scroll" role="group" aria-label={label} tabIndex={0}>{list}</div>
    : list;
}

export function ActiveDoctorHours() {
  const { t } = useTranslation();
  const panelId = useId();
  const queryField = useRef<HTMLInputElement>(null);
  const editDay = useRef<HTMLInputElement>(null);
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
  const [draft, setDraft] = useState<Draft>(emptyDraft);
  const [review, setReview] = useState<Review | null>(null);
  const [acknowledged, setAcknowledged] = useState(false);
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
    setDraft(emptyDraft);
    setReview(null);
    setSaved(false);
  }

  function updateDraft(change: Partial<Draft>) {
    setDraft((previous) => ({ ...previous, ...change }));
    setFailure(null);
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
    load: (signal: AbortSignal) => Promise<{ kind: "ready"; value: T } | { kind: Exclude<Failure, "badSlot"> }>,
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
    const candidates = draftRows(draft);
    if (!candidates.length) {
      setFailure("badSlot");
      return;
    }
    const loaded = hours.schedules.flatMap(({ slots }) => slots);
    const rows: ActiveSlot[] = [];
    const omitted: ActiveSlot[] = [];
    for (const slot of candidates) {
      const overlaps = loaded.some((old) => old.day === slot.day &&
        old.from_time < slot.to_time && slot.from_time < old.to_time);
      (overlaps ? omitted : rows).push(slot);
    }
    const target = { practitioner: hours.practitioner, schedule: selected.schedule, unit: selected.unit, version: selected.version };
    const first = rows[0];
    const addition = !first ? null
      : !draft.createSlots && rows.length === 1 ? { ...target, slot: first }
        : { ...target, slots: rows };
    setFailure(null);
    setAcknowledged(false);
    setReview({ addition, rows, omitted });
  }

  async function confirm() {
    if (!review?.addition || (review.omitted.length > 0 && !acknowledged) || writing.current) return;
    const { addition } = review;
    if (!currentHours.current?.()) {
      clearSelection();
      setFailure("expired");
      return;
    }
    if (hours?.practitioner !== addition.practitioner || !selected ||
      selected.schedule !== addition.schedule || selected.unit !== addition.unit || selected.version !== addition.version) {
      clearSelection();
      setFailure("conflict");
      return;
    }
    writing.current = true;
    currentHours.current = null;
    let confirmed = false;
    try {
      await runRequest("saving", (signal) => addActiveSlot(addition, signal, selected.slots), (value, isCurrent) => {
        if (value.practitioner !== addition.practitioner) {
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
      setDraft(emptyDraft);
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
                  {slots.length ? <SlotList rows={slots} label={t("activeHours.current")} />
                    : <p className="pc-note">{t("activeHours.noSlots")}</p>}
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
                      <p className="active-hours-context">{hours.name} · {hours.practitioner}<br />{selected.unit} · {selected.schedule}</p>
                      {review.rows.length > 0 && (
                        <>
                          <h4>{t("activeHours.reviewRows", { count: review.rows.length })}</h4>
                          {draft.createSlots && <p className="pc-note">{t("activeHours.timedReview")}</p>}
                          <SlotList rows={review.rows} label={t("activeHours.reviewRows", { count: review.rows.length })} />
                          <p className="pc-note">{t("activeHours.preserve")}</p>
                        </>
                      )}
                      {review.omitted.length > 0 && (
                        <div className="active-hours-omitted">
                          <h4>{t("activeHours.omittedRows", { count: review.omitted.length })}</h4>
                          <SlotList rows={review.omitted} label={t("activeHours.omittedRows", { count: review.omitted.length })} />
                          {review.rows.length ? (
                            <label className="active-hours-check">
                              <input type="checkbox" checked={acknowledged} disabled={saving}
                                onChange={(event) => setAcknowledged(event.target.checked)} />
                              <span>{t("activeHours.acknowledge")}</span>
                            </label>
                          ) : <p className="pc-note" role="alert">{t("activeHours.error.overlap")}</p>}
                        </div>
                      )}
                      <div className="active-hours-actions">
                        <Button disabled={saving} onClick={() => {
                          editingAgain.current = true;
                          setReview(null);
                        }}>{t("activeHours.edit")}</Button>
                        {review.addition && (
                          <Button variant="primary" data-testid="active-hours-confirm"
                            disabled={saving || (review.omitted.length > 0 && !acknowledged)}
                            onClick={() => void confirm()}>
                            {t(saving ? "activeHours.saving" : "activeHours.confirm")}
                          </Button>
                        )}
                      </div>
                    </>
                  ) : currentHours.current && (
                    <>
                      <h3 id={`${panelId}-add`}>{t("activeHours.add")}</h3>
                      <p className="pc-note">{t("activeHours.weekly")}</p>
                      <form className="active-hours-editor" onSubmit={prepare} noValidate>
                        <fieldset className="active-hours-days">
                          <legend className="pc-field__label">{t("activeHours.days")}</legend>
                          <div className="active-hours-day-options">
                            {days.map((day) => (
                              <label className="active-hours-check" key={day}>
                                <input type="checkbox" checked={draft.weekdays.includes(day)}
                                  ref={day === (draft.weekdays[0] ?? days[0]) ? editDay : undefined}
                                  onChange={(event) => updateDraft({
                                    weekdays: event.target.checked
                                      ? [...draft.weekdays, day]
                                      : draft.weekdays.filter((value) => value !== day),
                                  })} />
                                <span>{t(`ownerHours.day.${day}`)}</span>
                              </label>
                            ))}
                          </div>
                        </fieldset>
                        {fields.map(([field, label, testId]) => (
                          <label className="pc-field" key={field}>
                            <span className="pc-field__label">{t(`ownerHours.${label}`)}</span>
                            <input
                              type="time"
                              required
                              data-testid={`active-hours-${testId}`}
                              value={draft[field]}
                              onChange={(event) => updateDraft({ [field]: event.target.value })}
                            />
                          </label>
                        ))}
                        <div className="active-hours-mode">
                          <label className="active-hours-check">
                            <input type="checkbox" checked={draft.createSlots} aria-describedby={`${panelId}-mode`}
                              onChange={(event) => updateDraft({ createSlots: event.target.checked })} />
                            <span>{t("activeHours.createSlots")}</span>
                          </label>
                          <p className="pc-note" id={`${panelId}-mode`}>
                            {t(draft.createSlots ? "activeHours.timedHint" : "activeHours.queueHint")}
                          </p>
                        </div>
                        <label className="pc-field">
                          <span className="pc-field__label">
                            {t(draft.createSlots ? "activeHours.intervalLength" : "ownerHours.duration")}
                          </span>
                          <input type="number" required step={draft.createSlots ? 1 : "any"}
                            data-testid="active-hours-duration" value={draft.duration}
                            onChange={(event) => updateDraft({ duration: event.target.value })} />
                        </label>
                        {!draft.createSlots && (
                          <label className="pc-field">
                            <span className="pc-field__label">{t("ownerHours.capacity")}</span>
                            <input type="number" required data-testid="active-hours-maximum"
                              value={draft.maximum ?? suggestedMaximum(draft)}
                              onChange={(event) => updateDraft({ maximum: event.target.value })} />
                          </label>
                        )}
                        {failure === "badSlot" && (
                          <p className="active-hours-inline-error" role="alert">
                            {t(draft.createSlots ? "activeHours.error.badTimed" : "activeHours.error.badSlot")}
                          </p>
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
            {failure && failure !== "badSlot" && (
              <p className="active-hours-error" role="alert">{t(`activeHours.error.${failure}`)}</p>
            )}
          </>
        )}
      </div>
    </Card>
  );
}
