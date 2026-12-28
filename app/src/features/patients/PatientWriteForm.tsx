import { useEffect, useId, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { useQueryClient } from "@tanstack/react-query";
import { PATIENT_CONTACT_FIELDS, type PatientContactField } from "../../domain/patient";
import { Button } from "../../ui/Button";
import { nativeTransportEnabled } from "../../transport/native/flag";
import {
  isEnrolledPatientReference,
  PatientWriteRejectedError,
  saveNativePatient,
  type PatientWriteFailureKind,
} from "../../transport/native/patient-write";
import type { LivePatientDetail } from "./live-patient";
import {
  patientGenderLabelKey,
  usePatientGenderOptions,
} from "./use-patient-genders";

export function PatientWriteForm({
  patient,
  profileRead,
}: {
  patient?: LivePatientDetail;
  profileRead?: {
    pending: boolean;
    failed: boolean;
    reload: () => Promise<LivePatientDetail | null>;
  };
}) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const id = useId();
  const native = nativeTransportEnabled();
  const [open, setOpen] = useState(false);
  const [original, setOriginal] = useState<LivePatientDetail>();
  const [first, setFirst] = useState(patient?.first_name ?? "");
  const [last, setLast] = useState(patient?.last_name ?? "");
  const [sex, setSex] = useState(patient?.sex ?? "");
  const genders = usePatientGenderOptions(open);
  const genderItems = genders.state === "ready" ? genders.items : null;
  const [dob, setDob] = useState(patient?.dob ?? "");
  const [contactDraft, setContactDraft] = useState<Partial<Record<PatientContactField, string>>>({});
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState(false);
  const [failure, setFailure] = useState<
    PatientWriteFailureKind | "unknown" | null
  >(null);
  const [invalid, setInvalid] = useState(false);
  const [reloading, setReloading] = useState(false);
  const firstField = useRef<HTMLInputElement>(null);
  const dobField = useRef<HTMLInputElement>(null);
  const enrolled = isEnrolledPatientReference(patient?.workspace_patient_id);
  const contactFields = enrolled && original && patient
    ? PATIENT_CONTACT_FIELDS.filter(
        (field) =>
          original[field] !== undefined &&
          original.editable_contact_fields?.includes(field) &&
          patient[field] !== undefined &&
          patient.editable_contact_fields?.includes(field),
      )
    : [];
  const title = t(enrolled ? "patientWrite.enrolledEdit" : patient ? "patientWrite.edit" : "patientWrite.create");
  const wrongPatient = original !== undefined &&
    original.workspace_patient_id !== patient?.workspace_patient_id;
  const drift = enrolled && open && original?.modified !== patient?.modified;
  const needsReview = enrolled &&
    (failure === "stale" || failure === "unknown" || drift || profileRead?.failed);
  const editBlocked = wrongPatient || (enrolled && (needsReview || reloading || profileRead?.pending));
  const saveBlocked = saving || editBlocked || genderItems === null ||
    Boolean(patient && !original?.modified);

  function openEditor(record = patient) {
    if (record) {
      setOriginal({ ...record });
      setFirst(record.first_name ?? "");
      setLast(record.last_name ?? "");
      setSex(record.sex ?? "");
      setDob(record.dob ?? "");
      setContactDraft({});
      setFailure(null);
      setInvalid(false);
      setSaved(false);
    }
    setOpen(true);
  }

  useEffect(() => {
    if (enrolled && open && original) firstField.current?.focus();
  }, [enrolled, open, original]);

  async function reloadForReview() {
    if (!profileRead || reloading || saving) return;
    setReloading(true);
    try {
      const current = await profileRead.reload();
      // Never reopen from cached data after a failed read.
      if (current?.editable === true && current.modified &&
          current.workspace_patient_id === patient?.workspace_patient_id) {
        openEditor(current);
      }
    } finally {
      setReloading(false);
    }
  }

  // A stored sex the site no longer offers is never rewritten silently: the
  // selection is cleared so the reader must choose from the current list.
  useEffect(() => {
    if (!native || !open || genders.state !== "ready") return;
    if (!genders.items.includes(sex)) setSex("");
  }, [native, open, genders, sex]);

  /** Best-effort record refresh; it never changes a decided write outcome. */
  async function refreshRecords() {
    try {
      await queryClient.invalidateQueries({ queryKey: ["live-directory"] });
      await queryClient.invalidateQueries({ queryKey: ["live-patient"] });
    } catch {
      // A failed refresh leaves the reconciliation to the reader's next view.
    }
  }

  async function submit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (saveBlocked) return;
    const date = new Date(`${dob}T00:00:00Z`);
    const needsDate = !enrolled || dob !== "";
    // Native date segments may report an empty value before entry is complete.
    if (dobField.current?.validity.badInput ||
        !first.trim() || (!enrolled && !last.trim()) || !genderItems?.includes(sex) ||
        (needsDate && (!/^\d{4}-\d{2}-\d{2}$/.test(dob) || Number.isNaN(date.valueOf()) ||
          date.toISOString().slice(0, 10) !== dob || dob > new Date().toISOString().slice(0, 10)))) {
      setInvalid(true);
      return;
    }
    setInvalid(false);
    setSaved(false);
    setFailure(null);
    setSaving(true);
    let confirmed = false;
    let reconcile = false;
    const contactChanges: Partial<Record<PatientContactField, string>> = {};
    for (const field of contactFields) {
      const value = contactDraft[field];
      if (value !== undefined && value !== (original?.[field] ?? ""))
        contactChanges[field] = value;
    }
    try {
      await saveNativePatient({
        first_name: first.trim(), last_name: last.trim(), sex, dob,
        operation_key: crypto.randomUUID(),
        ...(original ? { workspace_patient_id: original.workspace_patient_id, base_modified: original.modified } : {}),
        ...contactChanges,
      });
      confirmed = true;
    } catch (error) {
      // A deterministic refusal is a known failure; anything else (lost,
      // unreadable) is an unknown outcome. Nothing is retried automatically.
      const kind = error instanceof PatientWriteRejectedError ? error.kind : "unknown";
      setFailure(kind);
      reconcile = enrolled && (kind === "stale" || kind === "unknown");
    }
    if (confirmed) {
      setSaved(true);
      setOpen(false);
    }
    // Stale or uncertain enrolled updates require an explicit fresh read,
    // never another POST with this draft.
    if (!reconcile) await refreshRecords();
    setSaving(false);
  }

  return (
    <section className="patients-write" aria-label={title}>
      {!open && !needsReview && <Button variant="secondary" disabled={enrolled && (saving || profileRead?.pending)} onClick={() => openEditor()}>{title}</Button>}
      {saved && <p role="status">{t("patientWrite.saved")}</p>}
      {failure !== null && (
        <p role="alert">
          {t(
            failure === "unknown"
              ? "patientWrite.uncertain"
              : failure === "stale" && enrolled
                ? "patientWrite.enrolledStale"
                : `patientWrite.${failure}`,
          )}
        </p>
      )}
      {drift && failure !== "stale" && failure !== "unknown" && <p role="alert">{t("patientWrite.drift")}</p>}
      {profileRead?.failed && <p role="alert">{t("patientWrite.reloadFailed")}</p>}
      {patient && !patient.modified && <p role="status">{t("patientWrite.noVersion")}</p>}
      {!open && needsReview && profileRead && (
        <Button onClick={() => void reloadForReview()} disabled={reloading || profileRead.pending}>{t(reloading ? "common.loading" : "patientWrite.reload")}</Button>
      )}
      {open && (
        <form onSubmit={(event) => void submit(event)} noValidate>
          <h3>{title}</h3>
          {!enrolled && <p>{t("patientWrite.syntheticOnly")}</p>}
          <div className="patients-write-fields">
            <div className="patients-field"><label htmlFor={`${id}-first`}>{t("patientWrite.first")}</label><input ref={firstField} id={`${id}-first`} value={first} maxLength={140} required readOnly={Boolean(editBlocked)} onChange={(event) => setFirst(event.target.value)} /></div>
            <div className="patients-field"><label htmlFor={`${id}-last`}>{t(enrolled ? "patientWrite.optionalLast" : "patientWrite.last")}</label><input id={`${id}-last`} value={last} maxLength={140} required={!enrolled} readOnly={Boolean(editBlocked)} onChange={(event) => setLast(event.target.value)} /></div>
            <div className="patients-field"><label htmlFor={`${id}-sex`}>{t("field.sex")}</label><select id={`${id}-sex`} value={sex} required disabled={genderItems === null || editBlocked} onChange={(event) => setSex(event.target.value)}><option value="">{t("patientWrite.select")}</option>{genderItems?.map((value) => { const key = patientGenderLabelKey(value); return <option key={value} value={value}>{key ? t(key) : value}</option>; })}</select></div>
            <div className="patients-field"><label htmlFor={`${id}-dob`}>{t(enrolled ? "patientWrite.optionalDob" : "profile.dob")}</label><input ref={dobField} id={`${id}-dob`} type="date" value={dob} required={!enrolled} readOnly={Boolean(editBlocked)} onChange={(event) => setDob(event.target.value)} /></div>
          </div>
          {contactFields.length > 0 && (
            <fieldset className="patients-write-contacts" aria-describedby={`${id}-contact-hint`}>
              <legend>{t("patientCreate.section.contact")}</legend>
              <div className="patients-write-fields">
                {contactFields.map((field) => (
                  <div className="patients-field" key={field}>
                    <label htmlFor={`${id}-${field}`}>{t(`patientContacts.${field}`)}</label>
                    <input
                      id={`${id}-${field}`}
                      type={field === "email" ? "email" : "tel"}
                      autoComplete="off"
                      value={contactDraft[field] ?? original?.[field] ?? ""}
                      readOnly={Boolean(editBlocked || saving)}
                      onChange={(event) => {
                        const value = event.target.value;
                        setContactDraft((draft) => ({ ...draft, [field]: value }));
                      }}
                    />
                  </div>
                ))}
              </div>
              <p id={`${id}-contact-hint`} className="patients-hint">{t("patientContacts.clearHint")}</p>
            </fieldset>
          )}
          {genders.state === "loading" && <p role="status">{t("patientGenders.loading")}</p>}
          {genders.state === "error" && <p role="alert">{t("patientGenders.error")}</p>}
          {invalid && !needsReview && <p role="alert">{t(enrolled ? "patientWrite.enrolledInvalid" : "patientWrite.invalid")}</p>}
          <div className="patients-write-actions">
            {needsReview && profileRead && (
              <Button onClick={() => void reloadForReview()} disabled={saving || reloading || profileRead.pending}>{t(reloading ? "common.loading" : "patientWrite.reload")}</Button>
            )}
            <Button type="submit" disabled={saveBlocked}>{saving ? t("patientWrite.saving") : t("patientWrite.save")}</Button>
            <Button variant="secondary" onClick={() => setOpen(false)} disabled={saving || reloading}>{t("patientWrite.close")}</Button>
          </div>
        </form>
      )}
    </section>
  );
}
