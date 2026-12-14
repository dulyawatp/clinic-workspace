import { type Dispatch, type SetStateAction, useEffect, useId, useRef } from "react";
import { useTranslation } from "react-i18next";
import { Badge, Button } from "../../design/components";
import { type LinkedLabTests, type PrescriptionChoice, searchLabChoices } from "../../transport/native/linked-encounter";
import { useLinkedMasterPicker } from "./linked-master-picker";
import { TreatmentSelection } from "./TreatmentSelection";

export type LabDraft = { key: number; choice: PrescriptionChoice | null };
const maxAdditions = 100;

export function labChange(drafts: LabDraft[], labs: LinkedLabTests): string[] | null {
  if (labs.state !== "available" || drafts.length > maxAdditions) return null;
  const additions: string[] = [];
  for (const { choice } of drafts) {
    if (!choice) return null;
    additions.push(choice.id);
  }
  return additions;
}

function choiceText(choice: PrescriptionChoice) {
  return choice.label === choice.id ? choice.label : `${choice.label} · ${choice.id}`;
}

function LabPicker({ appointmentRef, visitScope, draft, locked, onSelect }: {
  appointmentRef: string;
  visitScope: string;
  draft: LabDraft;
  locked: boolean;
  onSelect: (choice: PrescriptionChoice | null) => void;
}) {
  const { t } = useTranslation();
  const picker = useLinkedMasterPicker("lab-test-template", locked,
    (text, signal) => searchLabChoices(appointmentRef, text, signal), false, { scope: [visitScope, draft.key] });
  const input = picker.field.ref;
  useEffect(() => { input.current?.focus(); }, [input]);
  const { query } = picker;
  const denied = query.error?.code === "FORBIDDEN" || query.error?.code === "AUTH_EXPIRED";
  const selection = draft.choice ? `${picker.field.id}-selection` : undefined;
  return <div className="pc-field visit-preview-stack" {...picker.container}>
    <label htmlFor={picker.field.id}>{t("linkedLab.template")}</label>
    {draft.choice && selection && <TreatmentSelection id={selection}><bdi>{choiceText(draft.choice)}</bdi></TreatmentSelection>}
    <input {...picker.field} aria-describedby={selection} maxLength={100}
      placeholder={t(draft.choice ? "linkedTreatment.replaceSearch" : "linkedLab.search")} onChange={(event) => {
        picker.change(event.target.value);
        if (draft.choice) onSelect(null);
      }} />
    {picker.visible && <div id={picker.popup} className="linked-master-picker-results">
      {picker.loading ? <p className="pc-note" role="status">{t("common.loading")}</p>
        : query.isError ? <p className="pc-note" role="status">{t(denied ? "linkedRx.lookupDenied" : "linkedLab.lookupUnavailable")}</p>
        : query.data && <>
          {query.data.items.length > 0 ? <ul className="visit-preview-choices">
            {query.data.items.map((choice) => <li key={choice.id}>
              <button type="button" onClick={() => { onSelect(choice); picker.choose(); }}>{choiceText(choice)}</button>
            </li>)}
          </ul> : <p className="pc-note" role="status">{t("linkedLab.noMatches")}</p>}
          {!query.data.complete && <p className="pc-note" role="status">{t("linkedLab.narrow")}</p>}
        </>}
    </div>}
  </div>;
}

export function LabRecovery({ drafts }: { drafts: LabDraft[] }) {
  const { t } = useTranslation();
  return <section className="visit-preview-stack">
    <h4>{t("linkedLab.pending")}</h4>
    <ul>{drafts.map(({ key, choice }) =>
      <li key={key}>{choice ? <bdi>{choiceText(choice)}</bdi> : t("common.unavailable")}</li>)}</ul>
  </section>;
}

export function LinkedLabOrders({ labs, drafts, editable, locked, appointmentRef, visitScope, onChange }: {
  labs: LinkedLabTests;
  drafts: LabDraft[];
  editable: boolean;
  locked: boolean;
  appointmentRef: string;
  visitScope: string;
  onChange: Dispatch<SetStateAction<LabDraft[]>>;
}) {
  const { t } = useTranslation();
  const heading = useId();
  const nextKey = useRef(0);
  const addControl = useRef<HTMLDivElement>(null);
  const restoreFocus = useRef(false);
  useEffect(() => {
    if (!restoreFocus.current) return;
    restoreFocus.current = false;
    addControl.current?.querySelector("button")?.focus();
  }, [drafts.length]);
  return <section aria-labelledby={heading} className="visit-preview-stack">
    <h4 id={heading} className="linked-treatment-label">{t("linkedLab.orders")}</h4>
    {labs.state === "unavailable" ? <p className="pc-note">{t("linkedLab.unavailable")}</p> : <>
      {!labs.complete && <p className="pc-note" role="status">{t("linkedLab.truncated")}</p>}
      {labs.complete && !labs.items.length && !drafts.length && <p className="pc-note">{t("linkedLab.empty")}</p>}
      {labs.items.length > 0 && <ul className="visit-preview-stack linked-treatment-saved">
        {labs.items.map((row) => <li key={row.id} className="visit-preview-head visit-prescription-row">
          <bdi className="linked-treatment-name">{row.lab_test_code}</bdi>
          {row.issued ? <Badge tone="success">{t("linkedLab.issued")}</Badge> : <span className="pc-note">{t("linkedLab.notIssued")}</span>}
        </li>)}
      </ul>}
    </>}
    {editable && labs.state === "available" ? <div className="visit-preview-stack linked-treatment-editor">
      {drafts.map((draft, index) => <fieldset key={draft.key} className="visit-preview-stack visit-prescription-draft">
        <legend>{t("linkedLab.new", { number: index + 1 })}</legend>
        <LabPicker appointmentRef={appointmentRef} visitScope={visitScope} draft={draft} locked={locked}
          onSelect={(choice) => onChange((current) => current.map((row) => row.key === draft.key ? { ...row, choice } : row))} />
        <div><Button disabled={locked} onClick={() => {
          restoreFocus.current = true;
          onChange((current) => current.filter(({ key }) => key !== draft.key));
        }}>{t("linkedLab.remove")}</Button></div>
      </fieldset>)}
      {drafts.length > 0 && <p className="pc-note">{t("linkedLab.draftHint")}</p>}
      {drafts.some(({ choice }) => !choice) && <p className="pc-note">{t("linkedLab.incomplete")}</p>}
      <div ref={addControl}><Button disabled={locked || drafts.length >= maxAdditions} onClick={() => {
        const key = nextKey.current++;
        onChange((current) => [...current, { key, choice: null }]);
      }}>{t("linkedLab.add")}</Button></div>
    </div> : drafts.length > 0 && <LabRecovery drafts={drafts} />}
  </section>;
}
