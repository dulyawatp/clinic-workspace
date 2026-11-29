import { type Dispatch, type SetStateAction, useEffect, useRef } from "react";
import { useTranslation } from "react-i18next";
import { Badge, Button } from "../../design/components";
import {
  type LinkedProcedures as ProcedureProjection,
  type PrescriptionChoice,
  searchProcedureChoices,
} from "../../transport/native/linked-encounter";
import { useLinkedMasterPicker } from "./linked-master-picker";

export type ProcedureDraft = { key: number; choice: PrescriptionChoice | null };
const maxAdditions = 100;

function ProcedureChoiceText({ choice }: { choice: PrescriptionChoice }) {
  return <><span>{choice.label}</span>{choice.id !== choice.label && <small> · {choice.id}</small>}</>;
}

export function procedureChange(drafts: ProcedureDraft[], procedures: ProcedureProjection): string[] | null {
  if (procedures.state !== "available" || drafts.length > maxAdditions) return null;
  const additions = [];
  for (const { choice } of drafts) {
    if (!choice) return null;
    additions.push(choice.id);
  }
  return additions;
}

function ProcedurePicker({ appointmentRef, visitScope, draft, locked, onSelect }: {
  appointmentRef: string;
  visitScope: string;
  draft: ProcedureDraft;
  locked: boolean;
  onSelect: (choice: PrescriptionChoice | null) => void;
}) {
  const { t } = useTranslation();
  const picker = useLinkedMasterPicker("procedure-template", locked,
    (text, signal) => searchProcedureChoices(appointmentRef, text, signal),
    false, { scope: [visitScope, draft.key] });
  const input = picker.field.ref;
  useEffect(() => { input.current?.focus(); }, [input]);
  const { query } = picker;
  const denied = query.error?.code === "FORBIDDEN" || query.error?.code === "AUTH_EXPIRED";
  const selection = draft.choice ? `${picker.field.id}-selection` : undefined;
  return (
    <div className="pc-field visit-preview-stack" {...picker.container}>
      <label htmlFor={picker.field.id}>{t("linkedProcedure.template")}</label>
      {draft.choice && <p id={selection} className="pc-note"><ProcedureChoiceText choice={draft.choice} /></p>}
      <input {...picker.field} aria-describedby={selection} placeholder={t("linkedProcedure.search")} onChange={(event) => {
        picker.change(event.target.value);
        if (draft.choice) onSelect(null);
      }} />
      {picker.visible && <div id={picker.popup} className="linked-master-picker-results">
        {picker.loading
          ? <p className="pc-note" role="status">{t("common.loading")}</p>
          : query.isError
            ? <p className="pc-note" role="status">{t(denied ? "linkedRx.lookupDenied" : "linkedRx.lookupUnavailable")}</p>
            : query.data && <>
              {query.data.items.length > 0
                ? <ul className="visit-preview-choices">
                  {query.data.items.map((choice) => <li key={choice.id}>
                    <button type="button" onClick={() => { onSelect(choice); picker.choose(); }}>
                      {choice.label === choice.id ? choice.label : `${choice.label} · ${choice.id}`}
                    </button>
                  </li>)}
                </ul>
                : <p className="pc-note" role="status">{t("linkedProcedure.noMatches")}</p>}
              {!query.data.complete && <p className="pc-note" role="status">{t("linkedProcedure.narrow")}</p>}
            </>}
      </div>}
    </div>
  );
}

export function ProcedureRecovery({ drafts }: { drafts: ProcedureDraft[] }) {
  const { t } = useTranslation();
  return <section className="visit-preview-stack">
    <h4>{t("linkedProcedure.pending")}</h4>
    <ul>
      {drafts.map(({ key, choice }) => <li key={key}>{choice ? <ProcedureChoiceText choice={choice} /> : t("common.unavailable")}</li>)}
    </ul>
  </section>;
}

export function LinkedProcedures({ procedures, drafts, editable, locked, appointmentRef, visitScope, onChange }: {
  procedures: ProcedureProjection;
  drafts: ProcedureDraft[];
  editable: boolean;
  locked: boolean;
  appointmentRef: string;
  visitScope: string;
  onChange: Dispatch<SetStateAction<ProcedureDraft[]>>;
}) {
  const { t } = useTranslation();
  const nextKey = useRef(0);
  const addControl = useRef<HTMLDivElement>(null);
  const restoreFocus = useRef(false);
  useEffect(() => {
    if (!restoreFocus.current) return;
    restoreFocus.current = false;
    addControl.current?.querySelector("button")?.focus();
  }, [drafts.length]);
  if (procedures.state === "unavailable") return <p className="pc-note">{t("linkedProcedure.unavailable")}</p>;

  return <div className="visit-preview-stack">
    {!procedures.complete && <p className="pc-note" role="status">{t("linkedProcedure.truncated")}</p>}
    {procedures.complete && !procedures.items.length && !drafts.length && <p className="pc-note">{t("linkedProcedure.empty")}</p>}
    {procedures.items.map((row) => <article className="visit-preview-stack visit-prescription-row" key={row.id}>
      <div className="visit-preview-head">
        <h4>{row.procedure}</h4>
        {row.issued && <Badge tone="success">{t("linkedProcedure.issued")}</Badge>}
      </div>
      {!row.issued && <p className="pc-note">{t("linkedProcedure.noRequest")}</p>}
    </article>)}
    {editable ? <>
      {drafts.map((draft, index) => <fieldset key={draft.key} className="visit-preview-stack visit-prescription-draft">
        <legend>{t("linkedProcedure.new", { number: index + 1 })}</legend>
        <ProcedurePicker appointmentRef={appointmentRef} visitScope={visitScope} draft={draft} locked={locked}
          onSelect={(choice) => onChange((current) => current.map((row) => row.key === draft.key ? { ...row, choice } : row))} />
        <div><Button disabled={locked} onClick={() => {
          restoreFocus.current = true;
          onChange((current) => current.filter(({ key }) => key !== draft.key));
        }}>{t("linkedProcedure.remove")}</Button></div>
      </fieldset>)}
      {drafts.length > 0 && <p className="pc-note">{t("linkedProcedure.draftHint")}</p>}
      {drafts.some(({ choice }) => !choice) && <p className="pc-note">{t("linkedProcedure.incomplete")}</p>}
      <div ref={addControl}><Button disabled={locked || drafts.length >= maxAdditions} onClick={() => {
        const key = nextKey.current++;
        onChange((current) => [...current, { key, choice: null }]);
      }}>{t("linkedProcedure.add")}</Button></div>
    </> : drafts.length > 0 && <ProcedureRecovery drafts={drafts} />}
  </div>;
}
