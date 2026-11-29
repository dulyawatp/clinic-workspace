import { useRef } from "react";
import { useTranslation } from "react-i18next";
import { Badge, Button } from "../../design/components";
import {
  type LinkedMedication,
  type LinkedMedications,
  type MedicationChanges,
  type PrescriptionChoice,
  type PrescriptionMaster,
  searchPrescriptionMaster,
} from "../../transport/native/linked-encounter";
import { useLinkedMasterPicker } from "./linked-master-picker";

const doseFields = [
  ["dosage", "Prescription Dosage"],
  ["period", "Prescription Duration"],
  ["dosage_form", "Dosage Form"],
] as const;
type DoseField = typeof doseFields[number][0];
type DraftValues = Record<DoseField | "drug_code", PrescriptionChoice | null>;
export type PrescriptionDraft = { key: number; id: string | null; values: DraftValues };
const maxAdditions = 100;
const empty = { drug_code: null, dosage: null, period: null, dosage_form: null };
const fromId = (id: string): PrescriptionChoice => ({ id, label: id });

export function prescriptionChange(drafts: PrescriptionDraft[], medications: LinkedMedications): {
  invalid: boolean;
  changes?: MedicationChanges;
} {
  if (medications.state !== "available") return { invalid: true };
  const changes: MedicationChanges = { add: [], edit: [] };
  for (const draft of drafts) {
    const { drug_code, dosage, period, dosage_form } = draft.values;
    if (!drug_code || !dosage || !period || !dosage_form) return { invalid: true };
    const dose = { dosage: dosage.id, period: period.id, dosage_form: dosage_form.id };
    if (draft.id === null) {
      changes.add.push({ drug_code: drug_code.id, ...dose });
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

function MasterPicker({ field, doctype, value, locked, onSelect }: {
  field: keyof DraftValues;
  doctype: PrescriptionMaster;
  value: PrescriptionChoice | null;
  locked: boolean;
  onSelect: (choice: PrescriptionChoice | null) => void;
}) {
  const { t } = useTranslation();
  const picker = useLinkedMasterPicker(doctype, locked, (term, signal) => searchPrescriptionMaster(doctype, term, signal));
  const { query } = picker;
  const kind = query.error?.code;
  return (
    <div className="pc-field visit-preview-stack" {...picker.container}>
      <label htmlFor={picker.field.id}>{t(`linkedRx.${field}`)}</label>
      {value && <p className="pc-note">{choiceText(value)}</p>}
      <input {...picker.field} placeholder={t("linkedRx.search")} onChange={(event) => {
          picker.change(event.target.value);
          if (value) onSelect(null);
        }} />
      {picker.visible && <div id={picker.popup} className="linked-master-picker-results">
        {picker.loading
          ? <p className="pc-note" role="status">{t("common.loading")}</p>
          : query.isError
            ? <p className="pc-note" role="status">{t(kind === "FORBIDDEN" || kind === "AUTH_EXPIRED" ? "linkedRx.lookupDenied" : "linkedRx.lookupUnavailable")}</p>
            : query.data?.length
              ? <ul className="visit-preview-choices">
                {query.data.map((choice) => <li key={choice.id}>
                  <button type="button" onClick={() => { onSelect(choice); picker.choose(); }}>{choiceText(choice)}</button>
                </li>)}
              </ul>
              : <p className="pc-note" role="status">{t("linkedRx.noMatches")}</p>}
      </div>}
    </div>
  );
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
          {(["drug_code", ...doseFields.map(([field]) => field)] as const).map((field) => (
            <div key={field}><dt>{t(`linkedRx.${field}`)}</dt>
              <dd>{draft.values[field] ? choiceText(draft.values[field]) : t("common.unavailable")}</dd>
            </div>
          ))}
        </dl>
      </div>)}
    </section>
  );
}

export function LinkedPrescriptions({ medications, drafts, editable, locked, onChange }: {
  medications: LinkedMedications;
  drafts: PrescriptionDraft[];
  editable: boolean;
  locked: boolean;
  onChange: (drafts: PrescriptionDraft[]) => void;
}) {
  const { t } = useTranslation();
  const nextKey = useRef(0);
  const addControl = useRef<HTMLDivElement>(null);
  const focusDraft = useRef<number | null>(null);
  if (medications.state === "unavailable") return <p className="pc-note">{t("linkedRx.unavailable")}</p>;
  const editing = drafts.some(({ id }) => id !== null);

  function beginEdit(row: LinkedMedication) {
    const { id, drug_code, dosage, period, dosage_form } = row;
    if (!row.supported || row.medication_request || !drug_code || !dosage || !period || !dosage_form) return;
    const key = nextKey.current++;
    focusDraft.current = key;
    onChange([{ key, id, values: { drug_code: fromId(drug_code), dosage: fromId(dosage),
      period: fromId(period), dosage_form: fromId(dosage_form) } }]);
  }
  function select(key: number, field: keyof DraftValues, choice: PrescriptionChoice | null) {
    onChange(drafts.map((draft) => draft.key === key
      ? { ...draft, values: { ...draft.values, [field]: choice } }
      : draft));
  }

  return (
    <div className="visit-preview-stack">
      {!medications.complete && <p role="status" className="pc-note">{t("linkedRx.truncated")}</p>}
      {medications.complete && !medications.items.length && <p className="pc-note">{t("linkedRx.empty")}</p>}
      {medications.items.map((row) => (
        <article className="visit-preview-stack visit-prescription-row" key={row.id}>
          <div className="visit-preview-head">
            <h4>{row.drug_code || t("linkedRx.itemUnavailable")}</h4>
            {row.medication_request && <Badge tone="success">{t("linkedRx.issued")}</Badge>}
          </div>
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
      {editable ? <>
        {drafts.map((draft, index) => <fieldset className="visit-preview-stack visit-prescription-draft" key={draft.key}
          tabIndex={-1} ref={(element) => {
            if (element && focusDraft.current === draft.key) {
              focusDraft.current = null;
              element.focus();
            }
          }}>
          <legend>{draft.id === null ? t("linkedRx.new", { number: index + 1 }) : t("linkedRx.editTitle")}</legend>
          {draft.id === null
            ? <MasterPicker field="drug_code" doctype="Item" value={draft.values.drug_code} locked={locked}
              onSelect={(choice) => select(draft.key, "drug_code", choice)} />
            : <p className="pc-note">{t("linkedRx.fixedItem", { item: draft.values.drug_code?.id })}</p>}
          {doseFields.map(([field, doctype]) => (
            <MasterPicker key={field} field={field} doctype={doctype} value={draft.values[field]} locked={locked}
              onSelect={(choice) => select(draft.key, field, choice)} />
          ))}
          {draft.id === null && <p className="pc-note">{t("linkedRx.mappingHint")}</p>}
          <div><Button disabled={locked} onClick={() => {
            onChange(drafts.filter(({ key }) => key !== draft.key));
            if (draft.id === null) addControl.current?.querySelector("button")?.focus();
          }}>{t(draft.id === null ? "linkedRx.remove" : "linkedRx.cancelEdit")}</Button></div>
        </fieldset>)}
        {drafts.length > 0 && <p className="pc-note">{t("linkedRx.draftHint")}</p>}
        {!editing && <div ref={addControl}><Button disabled={locked || drafts.length >= maxAdditions}
          onClick={() => {
            const key = nextKey.current++;
            focusDraft.current = key;
            onChange([...drafts, { key, id: null, values: empty }]);
          }}>
          {t("linkedRx.add")}
        </Button></div>}
      </> : drafts.length > 0 && <PrescriptionRecovery drafts={drafts} />}
    </div>
  );
}
