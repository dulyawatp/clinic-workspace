import { type UseQueryResult, useQuery } from "@tanstack/react-query";
import { type Dispatch, type SetStateAction, useEffect, useId, useRef } from "react";
import { useTranslation } from "react-i18next";
import { Badge, Button } from "../../design/components";
import type { EncounterReadError } from "../../transport/native/encounter-read";
import {
  type LinkedMedication,
  type LinkedMedications,
  type MedicationChanges,
  type PrescriptionChoice,
  type PrescriptionChoices,
  searchPrescriptionChoices,
  searchPrescriptionMaster,
} from "../../transport/native/linked-encounter";
import { useLinkedMasterPicker } from "./linked-master-picker";
import { TreatmentSelection } from "./TreatmentSelection";

const doseFields = [
  ["dosage", "Prescription Dosage"],
  ["period", "Prescription Duration"],
  ["dosage_form", "Dosage Form"],
] as const;
type DoseField = typeof doseFields[number][0];
type DraftValues = Record<DoseField | "medication" | "drug_code", PrescriptionChoice | null>;
export type PrescriptionDraft = { key: number; id: string | null; values: DraftValues };
const maxAdditions = 100;
const empty = { medication: null, drug_code: null, dosage: null, period: null, dosage_form: null };
const fromId = (id: string): PrescriptionChoice => ({ id, label: id });

export function prescriptionChange(drafts: PrescriptionDraft[], medications: LinkedMedications): {
  invalid: boolean;
  changes?: MedicationChanges;
} {
  if (medications.state !== "available") return { invalid: true };
  const changes: MedicationChanges = { add: [], edit: [] };
  for (const draft of drafts) {
    const { medication, drug_code, dosage, period, dosage_form } = draft.values;
    if (!drug_code || !dosage || !period || !dosage_form) return { invalid: true };
    const dose = { dosage: dosage.id, period: period.id, dosage_form: dosage_form.id };
    if (draft.id === null) {
      if (!medication) return { invalid: true };
      changes.add.push({ medication: medication.id, drug_code: drug_code.id, ...dose });
    } else {
      const original = medications.items.find((row) => row.id === draft.id);
      if (!original?.supported || original.drug_code !== drug_code.id || original.medication_request) return { invalid: true };
      if (doseFields.some(([field]) => original[field] !== dose[field])) changes.edit.push({ id: draft.id, ...dose });
    }
  }
  if (changes.add.length > maxAdditions) return { invalid: true };
  return changes.add.length || changes.edit.length ? { invalid: false, changes } : { invalid: false };
}

function choiceText(choice: PrescriptionChoice): string {
  return choice.id === choice.label ? choice.label : `${choice.label} · ${choice.id}`;
}

function MasterPicker({ field, value, locked, onSelect, lookup, scope, browse, hint }: {
  field: keyof DraftValues;
  value: PrescriptionChoice | null;
  locked: boolean;
  onSelect: (choice: PrescriptionChoice | null) => void;
  lookup: (text: string, signal: AbortSignal) => Promise<PrescriptionChoices>;
  scope?: readonly unknown[];
  browse?: UseQueryResult<PrescriptionChoices, EncounterReadError>;
  hint?: string;
}) {
  const { t } = useTranslation();
  const picker = useLinkedMasterPicker(field, locked, lookup, false, { scope, browse });
  const { query } = picker;
  const kind = query.error?.code;
  const hintId = hint ? `${picker.field.id}-hint` : undefined;
  const selectionId = value ? `${picker.field.id}-selection` : undefined;
  const highlight = field === "medication" || field === "drug_code";
  return (
    <div className="pc-field visit-preview-stack" {...picker.container}>
      <label htmlFor={picker.field.id}>{t(`linkedRx.${field}`)}</label>
      {value && selectionId && (highlight
        ? <TreatmentSelection id={selectionId}><bdi>{choiceText(value)}</bdi></TreatmentSelection>
        : <p id={selectionId} className="pc-note">{choiceText(value)}</p>)}
      <input {...picker.field} aria-describedby={[selectionId, hintId].filter(Boolean).join(" ") || undefined}
        placeholder={t(value && highlight ? "linkedTreatment.replaceSearch" : "linkedRx.search")} onChange={(event) => {
          picker.change(event.target.value);
          if (value && field !== "drug_code") onSelect(null);
        }} />
      {hint && <p id={hintId} className="pc-note" role="status">{hint}</p>}
      {picker.visible && <div id={picker.popup} className="linked-master-picker-results">
        {picker.loading
          ? <p className="pc-note" role="status">{t("common.loading")}</p>
          : query.isError
            ? <p className="pc-note" role="status">{t(kind === "FORBIDDEN" || kind === "AUTH_EXPIRED" ? "linkedRx.lookupDenied" : "linkedRx.lookupUnavailable")}</p>
            : query.data?.items.length
              ? <ul className="visit-preview-choices">
                {query.data.items.map((choice) => <li key={choice.id}>
                  <button type="button" onClick={() => { onSelect(choice); picker.choose(); }}>{choiceText(choice)}</button>
                </li>)}
              </ul>
              : <p className="pc-note" role="status">{t("linkedRx.noMatches")}</p>}
      </div>}
    </div>
  );
}

function LinkedStockPicker({ appointmentRef, scope, medication, value, locked, onSelect, onAutofill }: {
  appointmentRef: string;
  scope: readonly unknown[];
  medication: string | null;
  value: PrescriptionChoice | null;
  locked: boolean;
  onSelect: (choice: PrescriptionChoice | null) => void;
  onAutofill: (choice: PrescriptionChoice) => void;
}) {
  const { t } = useTranslation();
  const lookup = (text: string, signal: AbortSignal) => searchPrescriptionChoices(appointmentRef, text, medication, signal);
  // Only the unfiltered lookup can establish that exactly one eligible Item exists.
  const browse = useQuery<PrescriptionChoices, EncounterReadError>({
    queryKey: ["linked-stock-unfiltered", ...scope, medication],
    queryFn: ({ signal }) => lookup("", signal),
    enabled: !locked && medication !== null,
    retry: false,
    gcTime: 0,
    refetchOnWindowFocus: false,
  });
  const eligible = browse.isSuccess && !browse.isFetching && browse.data.complete ? browse.data.items : undefined;
  const onlyItem = eligible?.length === 1 ? eligible[0] : undefined;
  useEffect(() => {
    if (!locked && !value && onlyItem) onAutofill(onlyItem);
  }, [locked, value, onlyItem, onAutofill]);

  const noItems = eligible?.length === 0 && !value;
  return <MasterPicker field="drug_code" value={value} locked={locked || !medication || noItems} lookup={lookup}
    scope={[...scope, medication]} browse={browse} onSelect={onSelect}
    hint={!medication ? t("linkedRx.selectMedicationFirst") : noItems ? t("linkedRx.noLinkedItems") : undefined} />;
}

function PrescriptionDetails({ row }: { row: LinkedMedication }) {
  const { t } = useTranslation();
  const details = row.details;
  const quantity = (value: number | null, unit: string | null) =>
    (value || unit) ? [value, unit].filter((part) => part !== null && part !== "").join(" ") : null;
  const fields: [string, string | number | null][] = [
    ["dosage", row.dosage || null], ["period", row.period || null], ["dosage_form", row.dosage_form || null],
    ["comment", details.comment || null],
    ["interval", quantity(details.interval, details.interval_uom)],
    ["strength", quantity(details.strength, details.strength_uom)],
    ["repeats", details.number_of_repeats_allowed || null],
    ["intent", details.intent || null], ["priority", details.priority || null],
    ["byInterval", details.dosage_by_interval ? t("linkedRx.enabled") : null],
    ["schedule", details.update_schedule === 0 || details.update_schedule === false ? t("linkedRx.disabled") : null],
    ["request", row.medication_request || null],
  ];
  return (
    <dl className="visit-prescription-facts">
      {fields.filter(([, value], index) => index < 3 || value !== null).map(([key, value]) => (
        <div key={key}><dt>{t(`linkedRx.${key}`)}</dt><dd>{value ?? t("common.unavailable")}</dd></div>
      ))}
    </dl>
  );
}

export function PrescriptionRecovery({ drafts }: { drafts: PrescriptionDraft[] }) {
  const { t } = useTranslation();
  return (
    <section className="visit-preview-stack">
      <h4>{t("linkedRx.pending")}</h4>
      {drafts.map((draft, index) => <div className="visit-preview-stack" key={draft.key}>
        <p className="pc-note">{draft.id ?? t("linkedRx.new", { number: index + 1 })}</p>
        <dl className="visit-prescription-facts">
          {([...(draft.id === null || draft.values.medication ? ["medication" as const] : []),
            "drug_code", ...doseFields.map(([field]) => field)] as const).map((field) => (
            <div key={field}><dt>{t(`linkedRx.${field}`)}</dt>
              <dd>{draft.values[field] ? choiceText(draft.values[field]) : t("common.unavailable")}</dd>
            </div>
          ))}
        </dl>
      </div>)}
    </section>
  );
}

export function LinkedPrescriptions({ medications, drafts, editable, locked, appointmentRef, visitScope, onChange }: {
  medications: LinkedMedications;
  drafts: PrescriptionDraft[];
  editable: boolean;
  locked: boolean;
  appointmentRef: string;
  visitScope: string;
  onChange: Dispatch<SetStateAction<PrescriptionDraft[]>>;
}) {
  const { t } = useTranslation();
  const savedHeading = useId();
  const nextKey = useRef(0);
  const addControl = useRef<HTMLDivElement>(null);
  const focusDraft = useRef<number | null>(null);
  if (medications.state === "unavailable") {
    if (!medications.display_items) return <p className="pc-note">{t("linkedRx.unavailable")}</p>;
    return <section aria-labelledby={savedHeading} className="visit-preview-stack linked-treatment-saved">
      <h4 id={savedHeading} className="linked-treatment-label">{t("linkedTreatment.savedMedications")}</h4>
      <p className="pc-note">{t("linkedRx.restricted")}</p>
      {medications.display_items.map(({ id, medication, drug_code }) => (
        <article className="visit-preview-stack visit-prescription-row" key={id}>
          <h5 className="linked-treatment-name"><bdi>{medication}</bdi></h5>
          {drug_code !== medication && <p className="pc-note"><bdi>{drug_code}</bdi></p>}
        </article>
      ))}
    </section>;
  }
  const editing = drafts.some(({ id }) => id !== null);

  function beginEdit(row: LinkedMedication) {
    const { id, medication, drug_code, dosage, period, dosage_form } = row;
    if (!row.supported || row.medication_request || !drug_code || !dosage || !period || !dosage_form) return;
    const key = nextKey.current++;
    focusDraft.current = key;
    onChange([{ key, id, values: { medication: medication ? fromId(medication) : null,
      drug_code: fromId(drug_code), dosage: fromId(dosage),
      period: fromId(period), dosage_form: fromId(dosage_form) } }]);
  }
  function select(key: number, field: keyof DraftValues, choice: PrescriptionChoice | null) {
    onChange((current) => current.map((draft) => draft.key === key
      ? { ...draft, values: { ...draft.values, [field]: choice,
        ...(field === "medication" && choice?.id !== draft.values.medication?.id && { drug_code: null }) } }
      : draft));
  }
  function selectItem(key: number, medication: string | null, choice: PrescriptionChoice | null, auto = false) {
    onChange((current) => current.map((draft) => draft.key === key && medication &&
      draft.values.medication?.id === medication && (!auto || !draft.values.drug_code)
      ? { ...draft, values: { ...draft.values, drug_code: choice } }
      : draft));
  }

  return (
    <div className="visit-preview-stack">
      {!medications.complete && <p role="status" className="pc-note">{t("linkedRx.truncated")}</p>}
      {medications.complete && !medications.items.length && <p className="pc-note">{t("linkedRx.empty")}</p>}
      {medications.items.length > 0 && <section aria-labelledby={savedHeading} className="visit-preview-stack linked-treatment-saved">
      <h4 id={savedHeading} className="linked-treatment-label">{t("linkedTreatment.savedMedications")}</h4>
      {medications.items.map((row) => (
        <article className="visit-preview-stack visit-prescription-row" key={row.id}>
          <div className="visit-preview-head">
            <h5 className="linked-treatment-name"><bdi>{row.medication || row.drug_code || t("linkedRx.itemUnavailable")}</bdi></h5>
            {row.medication_request && <Badge tone="success">{t("linkedRx.issued")}</Badge>}
          </div>
          {row.medication && row.drug_code !== row.medication && <p className="pc-note">
            <bdi>{row.drug_code || t("linkedRx.itemUnavailable")}</bdi>
          </p>}
          <PrescriptionDetails row={row} />
          {!row.medication_request && <p className="pc-note">{t("linkedRx.noRequest")}</p>}
          {!row.supported && !row.medication_request && <p className="pc-note">{t("linkedRx.unsupported")}</p>}
          {editable && row.supported && <div>
            <Button disabled={locked || drafts.length > 0} onClick={() => beginEdit(row)}>
              {t("linkedRx.edit", { id: row.id })}
            </Button>
          </div>}
        </article>
      ))}
      </section>}
      {editable ? <div className="visit-preview-stack linked-treatment-editor">
        {drafts.length > 0 && <h4 className="linked-treatment-label">{t("linkedTreatment.unsaved")}</h4>}
        {drafts.map((draft, index) => {
          const medication = draft.values.medication?.id ?? null;
          const scope = [visitScope, draft.key];
          return <fieldset className="visit-preview-stack visit-prescription-draft" key={draft.key}
            tabIndex={-1} ref={(element) => {
              if (element && focusDraft.current === draft.key) {
                focusDraft.current = null;
                element.focus();
              }
            }}>
            <legend>{draft.id === null ? t("linkedRx.new", { number: index + 1 }) : t("linkedRx.editTitle")}</legend>
            {draft.id === null
              ? <>
                <MasterPicker key={visitScope} field="medication" value={draft.values.medication} locked={locked} scope={scope}
                  lookup={(term, signal) => searchPrescriptionChoices(appointmentRef, term, null, signal)}
                  onSelect={(choice) => select(draft.key, "medication", choice)} />
                <LinkedStockPicker key={JSON.stringify([visitScope, medication])} appointmentRef={appointmentRef}
                  scope={scope} medication={medication} value={draft.values.drug_code} locked={locked}
                  onSelect={(choice) => selectItem(draft.key, medication, choice)}
                  onAutofill={(choice) => selectItem(draft.key, medication, choice, true)} />
              </>
              : <TreatmentSelection>{t("linkedRx.fixedItem", { item: draft.values.drug_code?.id })}</TreatmentSelection>}
            {doseFields.map(([field, doctype]) => (
              <MasterPicker key={field} field={field} value={draft.values[field]} locked={locked}
                lookup={async (term, signal) => ({ items: await searchPrescriptionMaster(doctype, term, signal), complete: true })}
                onSelect={(choice) => select(draft.key, field, choice)} />
            ))}
            <div><Button disabled={locked} onClick={() => {
              onChange((current) => current.filter(({ key }) => key !== draft.key));
              if (draft.id === null) addControl.current?.querySelector("button")?.focus();
            }}>{t(draft.id === null ? "linkedRx.remove" : "linkedRx.cancelEdit")}</Button></div>
          </fieldset>;
        })}
        {drafts.length > 0 && <p className="pc-note">{t("linkedRx.draftHint")}</p>}
        {!editing && <div ref={addControl}><Button disabled={locked || drafts.length >= maxAdditions}
          onClick={() => {
            const key = nextKey.current++;
            focusDraft.current = key;
            onChange((current) => [...current, { key, id: null, values: empty }]);
          }}>
          {t("linkedRx.add")}
        </Button></div>}
      </div> : drafts.length > 0 && <PrescriptionRecovery drafts={drafts} />}
    </div>
  );
}
