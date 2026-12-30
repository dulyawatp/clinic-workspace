import { useQuery } from "@tanstack/react-query";
import { useCallback, useEffect, useId, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link, Navigate, useBeforeUnload, useBlocker, useNavigate } from "react-router-dom";
import { ROUTES } from "../../app/routes";
import { useSession } from "../../app/SessionProvider";
import { VisitAttachmentNavigation, type VisitAttachmentState } from "../../app/visit-attachment-navigation";
import { Badge, Button, Drawer } from "../../design/components";
import { formatDate } from "../../i18n/format";
import { useLocale } from "../../i18n/LocaleProvider";
import { type EncounterReadError, viewNativeEncounter } from "../../transport/native/encounter-read";
import {
  completeLinkedEncounter,
  createComplaint,
  invalidLinkedEncounter,
  type LinkedClinical,
  type LinkedEncounter,
  type LinkedEncounterWriteError,
  type LinkedNote,
  openLinkedEncounter,
  readLinkedSubmitStatus,
  saveLinkedEncounter,
  searchClinicalMaster,
} from "../../transport/native/linked-encounter";
import type { VisitAnnotationCallbacks } from "../../transport/native/visit-annotations";
import { nativeVisitAnnotationCallbacks } from "../../transport/native/visit-annotations";
import { StatePanel } from "../../ui/StatePanel";
import { useLiveAppointment } from "../appointments/live-appointment";
import { DoctorBillingHandoff } from "../finance/DoctorBillingHandoff";
import { EncounterReadFailure, EncounterStatus, SavedTerms } from "./ApprovedVisitWorkspace";
import { DoctorCertificateOptions } from "./DoctorCertificateOptions";
import { DoctorDispensingReview } from "./DoctorDispensingReview";
import { FormattedNoteEditor, FormattedNotePreview } from "./LinkedFormattedNote";
import { labChange, type LabDraft, LabRecovery, LinkedLabOrders } from "./LinkedLabOrders";
import { LinkedPrescriptions, prescriptionChange, type PrescriptionDraft, PrescriptionRecovery } from "./LinkedPrescriptions";
import { LinkedProcedures, procedureChange, type ProcedureDraft, ProcedureRecovery } from "./LinkedProcedures";
import { LinkedVisitSections } from "./LinkedVisitSections";
import { NativeLabReportPanel } from "./NativeLabReports";
import { NativeVisitPhotos } from "./NativeVisitPhotos";
import { encodeNoteText, noteContent, notePlainText, type NoteLine, parseFormattedNote, serializeFormattedNote } from "./linked-note-format";
import { useLinkedMasterPicker } from "./linked-master-picker";
import { SurfaceIcon } from "./SurfaceIcon";
import "./linked-visit.css";

type Kind = "symptoms" | "diagnoses";

type CreateFailure = "linkedEncounter.writeDenied" | "linkedEncounter.symptomRejected" | "linkedEncounter.symptomUnconfirmed";

function ClinicalMasterPicker({ kind, selected, onChange, disabled, runCreate, creating }: {
  kind: Kind;
  selected: string[];
  onChange: (values: string[]) => void;
  disabled: boolean;
  runCreate?: (action: (signal: AbortSignal) => Promise<void>) => void;
  creating?: boolean;
}) {
  const { t } = useTranslation();
  const [failedCreates, setFailedCreates] = useState(() => new Map<string, CreateFailure>());
  const doctype = kind === "symptoms" ? "Complaint" : "Diagnosis";
  const picker = useLinkedMasterPicker(doctype, disabled, (term, signal) => searchClinicalMaster(doctype, term, signal), creating);
  const { loading, query, text, visible } = picker;
  const label = picker.field.id;
  const matches = query.data?.filter((value) => !selected.includes(value)) ?? [];
  const lookupDenied = query.error?.code === "FORBIDDEN" || query.error?.code === "AUTH_EXPIRED";
  const nameKey = text.toLowerCase();
  const failure = failedCreates.get(nameKey);
  const exact = (value: string) => value.toLowerCase() === nameKey;
  const canCreate = runCreate && visible && text && !loading && query.isSuccess &&
    !failure && !query.data?.some(exact) && !selected.some(exact);

  function create() {
    if (!canCreate || !runCreate) return;
    runCreate(async (signal) => {
      try {
        const name = await createComplaint(text);
        if (signal.aborted) return;
        onChange([...selected, name]);
        picker.choose();
      } catch (error) {
        if (signal.aborted) return;
        const code = (error as EncounterReadError | undefined)?.code;
        const message = code === "FORBIDDEN" || code === "AUTH_EXPIRED" ? "linkedEncounter.writeDenied" :
          code === "VALIDATION" || code === "CONFLICT_STALE" ? "linkedEncounter.symptomRejected" :
          "linkedEncounter.symptomUnconfirmed";
        setFailedCreates((previous) => new Map(previous).set(nameKey, message));
      }
    });
  }

  return (
    <div className="visit-preview-stack">
      <div className="visit-preview-stack" {...picker.container}>
        <div className="pc-field">
          <label htmlFor={label}>{t(`workspace.${kind}`)}</label>
          <input {...picker.field} placeholder={t("linkedEncounter.search")}
            onChange={(event) => picker.change(event.target.value)} />
        </div>
        {visible && <div id={picker.popup} className="visit-preview-stack linked-master-picker-results">
          {loading ? <p className="pc-note" role="status">{t("common.loading")}</p> :
            query.isError ? <p className="pc-note" role="status">{t(lookupDenied ? "linkedRx.lookupDenied" : "linkedEncounter.searchUnavailable")}</p> :
            matches.length === 0 ? <p className="pc-note" role="status">{t("linkedEncounter.noMatches")}</p> :
            <ul className="visit-preview-choices">
              {matches.map((value) => (
                <li key={value}><button type="button" onClick={() => {
                  onChange([...selected, value]);
                  picker.choose();
                }}>{value}</button></li>
              ))}
            </ul>}
          {canCreate && <div className="visit-preview-stack">
            <p id={`${label}-create`} className="pc-note">{t("linkedEncounter.createSymptomHint", { name: text })}</p>
            <div><Button aria-describedby={`${label}-create`} onClick={create}>{t("linkedEncounter.createSymptom")}</Button></div>
          </div>}
          {failure && !query.data?.some(exact) && <>
            <p className="pc-note" role="alert">{t(failure)}</p>
            {failure !== "linkedEncounter.writeDenied" && <div>
              <Button disabled={loading} onClick={() => void query.refetch()}>{t("linkedEncounter.searchAgain")}</Button>
            </div>}
          </>}
        </div>}
        {creating && <p className="pc-note" role="status">{t("linkedEncounter.creatingSymptom")}</p>}
      </div>
      {selected.length > 0 && <ul className="visit-preview-chips">
        {selected.map((value) => (
          <li key={value}>{value}<button type="button" disabled={disabled}
            aria-label={t("workspace.removeTerm", { term: value })}
            onClick={() => onChange(selected.filter((item) => item !== value))}>×</button></li>
        ))}
      </ul>}
    </div>
  );
}

function sameContext(a: LinkedEncounter, b: LinkedEncounter): boolean {
  return a.context.appointment === b.context.appointment && a.context.patient === b.context.patient &&
    a.context.practitioner === b.context.practitioner;
}

export function LinkedVisitWorkspace({ appointmentRef, encounterId, annotationCallbacks }: {
  appointmentRef: string;
  encounterId: string | null;
  annotationCallbacks?: VisitAnnotationCallbacks;
}) {
  const { t } = useTranslation();
  const { authGeneration, session, status } = useSession();
  const query = useQuery<LinkedEncounter, EncounterReadError>({
    queryKey: ["linked-encounter", authGeneration, appointmentRef, encounterId],
    queryFn: async ({ signal }) => {
      const result = await openLinkedEncounter(appointmentRef, signal);
      if (encounterId !== null && result.encounter?.id !== encounterId) throw invalidLinkedEncounter;
      return result;
    },
    retry: false,
    gcTime: 0,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  });
  const enrolledDoctor = status === "authenticated" && session?.mode === "live" &&
    session.user.roles.length === 1 && session.user.roles[0] === "DOC" &&
    session.eligibleWorkspaces?.includes("DOC") === true;
  if (query.isError) {
    const failure = query.error.code === "VALIDATION"
      ? <StatePanel kind="error" title={t("workspace.linkedEncounterUnavailable")} />
      : <EncounterReadFailure error={query.error} onRetry={() => void query.refetch()} />;
    if (enrolledDoctor && encounterId && (query.error.code === "VALIDATION" || query.error.code === "FORBIDDEN"))
      return <UnavailableLinkedVisitStatus appointmentRef={appointmentRef} encounterId={encounterId}
        failure={failure} refreshing={query.isFetching} refresh={() => void query.refetch()} />;
    return failure;
  }
  if (!query.data || !query.isFetchedAfterMount) return <StatePanel kind="loading" title={t("common.loading")} />;
  if (encounterId === null && query.data.encounter) {
    return <Navigate replace to={ROUTES.linkedVisit(appointmentRef, query.data.encounter.id)} />;
  }
  return <LinkedVisit initial={query.data} appointmentRef={appointmentRef} enrolledDoctor={enrolledDoctor}
    annotationCallbacks={annotationCallbacks} />;
}

function UnavailableLinkedVisitStatus({ appointmentRef, encounterId, failure, refreshing, refresh }: {
  appointmentRef: string; encounterId: string; failure: React.ReactNode; refreshing: boolean; refresh: () => void;
}) {
  const { t } = useTranslation();
  const { authGeneration, session } = useSession();
  const appointment = useLiveAppointment(appointmentRef);
  const nativeAppointment = appointment.isFetchedAfterMount && appointment.isSuccess &&
    appointment.data.is_fixture === false ? appointment.data.native_appointment_id ?? null : null;
  const status = useQuery({
    queryKey: ["linked-submit-status", authGeneration, session?.sessionEpoch, appointmentRef, nativeAppointment, encounterId],
    queryFn: ({ signal }) => {
      if (!nativeAppointment) throw invalidLinkedEncounter;
      return readLinkedSubmitStatus(appointmentRef, nativeAppointment, encounterId, signal);
    },
    enabled: nativeAppointment !== null,
    retry: false, gcTime: 0, refetchOnWindowFocus: false, refetchOnReconnect: false,
  });
  if (appointment.isFetching || (nativeAppointment && status.isFetching && !status.isFetchedAfterMount))
    return <StatePanel kind="loading" title={t("common.loading")} />;
  if (!status.isFetchedAfterMount || status.data?.docstatus !== 1 || status.isError) return failure;
  return <SubmittedDetails refreshing={refreshing} refresh={refresh} />;
}

function SubmittedDetails({ refreshing, refresh }: { refreshing: boolean; refresh: () => void }) {
  const { t } = useTranslation();
  return <div className="visit-preview-card visit-preview-actions visit-preview-stack">
    <p role="status">{t(refreshing ? "linkedEncounter.submittedRefreshing" : "linkedEncounter.submittedRefreshFailed")}</p>
    <div><Button disabled={refreshing} onClick={refresh}>{t("linkedEncounter.refreshSubmitted")}</Button></div>
  </div>;
}

type NoteEdit = {
  original: LinkedNote | null;
  text: string;
  rich?: { lines: NoteLine[]; baseline: string; html: string | null };
};
type Write = "save" | "submit";
type Operation = Write | "note" | "check" | "notes" | "symptom";
type Uncertain = { kind: "save" } | { kind: "submit"; outcome?: "rejected" | "acknowledged" };
const procedureRejectionFeedback = {
  PROCEDURE_SESSION_COUNT: "linkedProcedure.rejectedSessionCount",
  PROCEDURE_TEMPLATE_UNAVAILABLE: "linkedProcedure.rejectedTemplate",
  PROCEDURE_ORDER_UNVERIFIED: "linkedProcedure.rejectedOrder",
} as const;
type Recovery = { unavailable: boolean; uncertain: Uncertain | null };

// Same-tab recovery marker only. Do not persist record identifiers or any
// patient, note, or clinical data. This fingerprint is not authorization.
function pendingKey(kind: Write, id: string) {
  let fingerprint = 0xcbf29ce484222325n;
  for (let i = 0; i < id.length; i++) {
    fingerprint = BigInt.asUintN(64, (fingerprint ^ BigInt(id.charCodeAt(i))) * 0x100000001b3n);
  }
  return `clinic.linked.${kind}.${fingerprint.toString(16)}`;
}

function readMarker(key: string): "clear" | "pending" | "unavailable" {
  try {
    const value = sessionStorage.getItem(key);
    return value === null ? "clear" : value === "pending" ? "pending" : "unavailable";
  } catch {
    return "unavailable";
  }
}

function readRecovery(saveKey: string, draftSubmitKey: string | null): Recovery {
  const save = readMarker(saveKey);
  const submit = draftSubmitKey ? readMarker(draftSubmitKey) : "clear";
  const unavailable = save === "unavailable" || submit === "unavailable";
  const uncertain = unavailable ? null : submit === "pending" ? { kind: "submit" } as const :
    save === "pending" ? { kind: "save" } as const : null;
  return { unavailable, uncertain };
}

function clearPending(key: string) {
  try { sessionStorage.removeItem(key); }
  catch { /* Leave a conservative lock if storage becomes unavailable. */ }
}

function LinkedVisit({ initial, appointmentRef, enrolledDoctor, annotationCallbacks }: {
  initial: LinkedEncounter; appointmentRef: string; enrolledDoctor: boolean; annotationCallbacks?: VisitAnnotationCallbacks;
}) {
  const { t } = useTranslation();
  const { locale } = useLocale();
  const { authGeneration, session, status } = useSession();
  const navigate = useNavigate();
  const [record, setRecord] = useState(initial);
  const [clinical, setClinical] = useState<LinkedClinical>({});
  const [edit, setEdit] = useState<NoteEdit | null>(null);
  const [noteError, setNoteError] = useState<"noteDenied" | "noteRejected" | null>(null);
  const [prescriptions, setPrescriptions] = useState<PrescriptionDraft[]>([]);
  const [procedureDrafts, setProcedureDrafts] = useState<ProcedureDraft[]>([]);
  const [labDrafts, setLabDrafts] = useState<LabDraft[]>([]);
  const [attachments, setAttachments] = useState(() => new Map<string, VisitAttachmentState>());
  const recordAttachment = useCallback((id: string, state: VisitAttachmentState | null) => {
    setAttachments((current) => {
      if (!state && !current.has(id)) return current;
      const next = new Map(current);
      if (state) next.set(id, state);
      else next.delete(id);
      return next;
    });
  }, []);
  const [confirm, setConfirm] = useState(false);
  const [busy, setBusy] = useState<Operation | null>(null);
  const saveKey = pendingKey("save", initial.context.appointment);
  const submitKey = initial.encounter && pendingKey("submit", initial.encounter.id);
  const [recovery, setRecovery] = useState(() => readRecovery(saveKey, initial.encounter?.docstatus === 0 ? submitKey : null));
  const { unavailable: recoveryUnavailable, uncertain } = recovery;
  const [feedback, setFeedback] = useState<string | null>(null);
  const [pageError, setPageError] = useState(false);
  const inFlight = useRef(false);
  const readLifetime = useRef<AbortController | null>(null);
  const confirmLabel = useId();
  const notePrompts = useId();
  const noteTrigger = useRef<HTMLButtonElement | null>(null);
  const addNote = useRef<HTMLDivElement>(null);
  const confirmation = useRef<HTMLDivElement>(null);
  const patientHeading = useRef<HTMLHeadingElement>(null);
  const allowCanonicalReplace = useRef(false);
  const exitPrompt = useRef<HTMLDivElement>(null);
  const exitTrigger = useRef<HTMLElement | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    readLifetime.current = controller;
    return () => controller.abort();
  }, []);
  useEffect(() => {
    if (submitKey && initial.encounter?.docstatus === 1) clearPending(submitKey);
  }, [submitKey, initial.encounter?.docstatus]);

  const { context, encounter, notes, medications, procedures, lab_tests: labs } = record;
  const encounterId = encounter?.id;
  const visitScope = JSON.stringify([authGeneration, session?.sessionEpoch, appointmentRef, encounterId]);
  const appointment = useLiveAppointment(appointmentRef);
  // Confirm the original ref resolves to the same non-fixture native appointment.
  const confirmedNativeAppointment = appointment.isFetchedAfterMount && !appointment.isError &&
    appointment.data?.is_fixture === false && appointment.data.native_appointment_id === context.appointment;
  const labUploadRef = confirmedNativeAppointment ? appointmentRef : undefined;
  const identity = useQuery({
    queryKey: ["linked-visit-identity", authGeneration, encounterId],
    queryFn: ({ signal }) => encounterId ? viewNativeEncounter(encounterId, signal) : null,
    enabled: Boolean(encounterId),
    retry: false,
    gcTime: 0,
  });
  const detail = identity.isFetchedAfterMount && !identity.isError && identity.data?.patientId === context.patient
    ? identity.data : null;
  const completed = encounter?.docstatus === 1;
  const canReviewPrescriptions = medications.state === "available" && medications.complete;
  const canReviewProcedures = procedures.state === "available" && procedures.complete;
  const legacySubmit = status === "authenticated" && session?.mode === "live" && session.eligibleWorkspaces === undefined;
  const issueAllowed = record.can_issue !== false && (legacySubmit || (enrolledDoctor && record.can_issue === true));
  const savedDraft = encounter?.docstatus === 0;
  const canSubmit = savedDraft && issueAllowed &&
    (record.can_issue === true || (canReviewPrescriptions && canReviewProcedures));
  const unsupportedPrescriptions = record.can_issue === false &&
    medications.items.some((row) => !row.supported && !row.medication_request);
  const submitBlockReason = !savedDraft || canSubmit ? null :
    !canReviewPrescriptions ? medications.display_items ? "linkedRx.restrictedSubmit" : "linkedRx.reviewBeforeSubmit" :
      !canReviewProcedures ? "linkedProcedure.reviewBeforeSubmit" :
        unsupportedPrescriptions ? "linkedRx.unsupportedSubmit" : "linkedProcedure.submitUnavailable";
  useEffect(() => {
    if (confirm) confirmation.current?.focus();
    else if (completed && initial.encounter?.docstatus === 0) patientHeading.current?.focus();
  }, [confirm, completed, initial.encounter?.docstatus]);

  const readLocked = Boolean(busy || uncertain || confirm);
  const locked = readLocked || recoveryUnavailable;
  const readOnly = completed || recoveryUnavailable;
  const showEmptyComposer = !enrolledDoctor && !readOnly && notes.state === "available" && !notes.items.length && notes.next_offset === null;
  const noteDialog = enrolledDoctor && edit !== null;
  useEffect(() => {
    if (noteDialog || busy || !noteTrigger.current) return;
    const trigger = noteTrigger.current;
    noteTrigger.current = null;
    const fallback = addNote.current?.querySelector("button");
    (trigger.isConnected && !trigger.disabled ? trigger :
      fallback && !fallback.disabled ? fallback : patientHeading.current)?.focus();
  }, [noteDialog, busy]);
  const hasClinicalChanges = Object.keys(clinical).length > 0;
  const dirty = hasClinicalChanges || edit !== null || prescriptions.length > 0 || procedureDrafts.length > 0 || labDrafts.length > 0;
  const attachmentStates = [...attachments.values()];
  const attachmentDirty = attachmentStates.some((state) => state.dirty);
  const attachmentBusy = attachmentStates.some((state) => state.busy);
  const attachmentModal = attachmentStates.some((state) => state.modal);
  const attachmentBlocked = attachmentDirty || attachmentBusy;
  const writeBusy = attachmentBusy || busy === "save" || busy === "submit" || busy === "note" || busy === "symptom" || busy === "check";
  const leavingUnsafe = dirty || attachmentDirty || writeBusy;
  const blocker = useBlocker(({ currentLocation, nextLocation }) =>
    leavingUnsafe && !allowCanonicalReplace.current &&
    (currentLocation.pathname !== nextLocation.pathname || currentLocation.search !== nextLocation.search));
  const exitBlocked = blocker.state === "blocked";
  useEffect(() => {
    if (blocker.state !== "blocked") return;
    // Drawing uses a modal dialog, so the inline encounter prompt would be inert.
    if (attachmentModal || noteDialog) {
      if (writeBusy) {
        window.alert(t("linkedWorkspace.leaveBusy"));
        blocker.reset();
      } else if (window.confirm(t("linkedWorkspace.leaveHint"))) blocker.proceed();
      else blocker.reset();
      return;
    }
    const focused = document.activeElement;
    if (!exitPrompt.current?.contains(focused)) {
      exitTrigger.current = focused instanceof HTMLElement ? focused : null;
      exitPrompt.current?.focus();
    }
  }, [blocker, attachmentModal, noteDialog, writeBusy, t]);
  const medication = prescriptions.length ? prescriptionChange(prescriptions, medications) : null;
  const procedureAdditions = procedureDrafts.length ? procedureChange(procedureDrafts, procedures) : undefined;
  const labAdditions = labDrafts.length ? labChange(labDrafts, labs) : undefined;
  const noteChanged = edit && (edit.rich ? edit.rich.html !== null && edit.rich.html !== edit.rich.baseline :
    edit.text !== (edit.original ? noteContent(edit.original.text).text : ""));
  const noteInput = noteChanged ? {
    id: edit.original?.id ?? null, modified: edit.original?.modified ?? null,
    text: edit.rich?.html ?? encodeNoteText(edit.text),
  } : null;
  const canSaveNote = noteDialog && savedDraft && notes.state === "available" &&
    !locked && !attachmentBlocked && Boolean(noteInput && edit.text.trim());
  const saveInput: LinkedClinical = {
    ...clinical,
    ...(medication?.changes && { medications: medication.changes }),
    ...(procedureAdditions && { procedures: procedureAdditions }),
    ...(labAdditions && { lab_tests: labAdditions }),
    ...(!enrolledDoctor && noteInput && { note: noteInput }),
  };
  const cannotSave = medication?.invalid || procedureAdditions === null || labAdditions === null ||
    (encounter !== null && !hasClinicalChanges && !noteChanged && !medication?.changes && !procedureAdditions && !labAdditions) ||
    Boolean(edit && ((!edit.rich && !edit.text.trim()) || edit.rich?.html === null || (noteChanged && !edit.text.trim())));
  useBeforeUnload((event) => {
    if (leavingUnsafe) {
      event.preventDefault();
      event.returnValue = "";
    }
  });

  async function run(operation: Operation, action: (signal: AbortSignal) => Promise<void>) {
    const signal = readLifetime.current?.signal;
    if (inFlight.current || !signal || signal.aborted) return;
    inFlight.current = true;
    setBusy(operation);
    try {
      await action(signal);
    } finally {
      inFlight.current = false;
      if (!signal.aborted) setBusy(null);
    }
  }

  function accept(next: LinkedEncounter) {
    setConfirm(false);
    setRecovery({ unavailable: false, uncertain: null });
    setClinical({});
    setEdit(null);
    setPrescriptions([]);
    setProcedureDrafts([]);
    setLabDrafts([]);
    setPageError(false);
    setRecord(next);
    if (next.encounter && (!encounter || next.encounter.docstatus === 1)) {
      if (blocker.state === "blocked") blocker.reset();
      allowCanonicalReplace.current = true;
      try {
        void navigate(ROUTES.linkedVisit(appointmentRef, next.encounter.id), { replace: true });
      } finally {
        allowCanonicalReplace.current = false;
      }
    }
  }

  function verifyIdentity(next: LinkedEncounter) {
    if (!sameContext(record, next) || (encounter && next.encounter?.id !== encounter.id)) throw invalidLinkedEncounter;
  }

  async function refreshSubmitted(signal: AbortSignal, statusAlreadyChecked = false) {
    if (!encounter) return;
    try {
      const next = await openLinkedEncounter(appointmentRef, signal);
      verifyIdentity(next);
      if (next.encounter?.docstatus !== 1) throw invalidLinkedEncounter;
      if (signal.aborted) return;
      if (submitKey) clearPending(submitKey);
      accept(next);
    } catch {
      // The write is already confirmed. A separate read cannot undo it.
      if (!statusAlreadyChecked && !signal.aborted)
        await readLinkedSubmitStatus(appointmentRef, context.appointment, encounter.id, signal).catch(() => null);
    }
  }

  async function reconcile(recovery: Uncertain, signal: AbortSignal) {
    setFeedback(null);
    const { kind } = recovery;
    const outcome = recovery.kind === "submit" ? recovery.outcome : undefined;
    if (kind === "submit" && enrolledDoctor && encounter) {
      try {
        if (outcome === "acknowledged") {
          await refreshSubmitted(signal);
          return;
        }
        const status = await readLinkedSubmitStatus(appointmentRef, context.appointment, encounter.id, signal);
        if (signal.aborted) return;
        if (status.docstatus === 1) {
          setRecovery({ unavailable: false, uncertain: { kind, outcome: "acknowledged" } });
          await refreshSubmitted(signal, true);
        } else if (outcome === "rejected") {
          const next = await openLinkedEncounter(appointmentRef, signal);
          verifyIdentity(next);
          if (signal.aborted) return;
          if (next.encounter?.docstatus !== status.docstatus || next.encounter.modified !== status.modified) throw invalidLinkedEncounter;
          accept({ ...next, can_issue: status.can_issue });
        } else {
          // A draft read can race a submitted request. Never unlock or replay it.
          setFeedback("linkedEncounter.stillDraft");
        }
      } catch {
        if (!signal.aborted && outcome !== "acknowledged") setFeedback(outcome === "rejected"
          ? "linkedEncounter.rejectedRefreshFailed" : "linkedEncounter.statusUnconfirmed");
      }
      return;
    }
    try {
      const next = await openLinkedEncounter(appointmentRef, signal);
      verifyIdentity(next);
      if (signal.aborted) return;
      if (kind === "submit" && (next.encounter?.docstatus === 1 || outcome === "rejected")) {
        if (submitKey) clearPending(submitKey);
        accept(next);
      } else {
        // Current data, even identical values at a newer version, cannot
        // establish whether an ambiguous save request has finished.
        setFeedback(kind === "submit" ? "linkedEncounter.stillDraft" :
          dirty ? "linkedEncounter.saveUnconfirmed" : "linkedEncounter.saveUnverified");
      }
    } catch {
      if (!signal.aborted) setFeedback("linkedEncounter.statusUnconfirmed");
    }
  }

  function persist(kind: Write | "note") {
    if (readOnly || uncertain || attachmentBlocked || (kind === "submit" && (!encounter || !canSubmit || dirty || !confirm))) return;
    if (kind === "save" && (noteDialog || confirm || cannotSave || (noteChanged && notes.state !== "available"))) return;
    if (kind === "note" && (!canSaveNote || !noteInput || !encounter)) return;
    const key = kind === "submit" ? submitKey : saveKey;
    if (!key) return;
    void run(kind, async (signal) => {
      setFeedback(null);
      if (kind === "note") setNoteError(null);
      const currentRecovery = readRecovery(saveKey, submitKey);
      if (currentRecovery.unavailable || currentRecovery.uncertain) {
        setConfirm(false);
        setRecovery(currentRecovery);
        return;
      }
      try {
        sessionStorage.setItem(key, "pending");
        if (readMarker(key) !== "pending") throw new Error();
      } catch {
        clearPending(key);
        setConfirm(false);
        setRecovery({ unavailable: true, uncertain: null });
        return;
      }
      try {
        let next: LinkedEncounter;
        if (kind === "submit" && encounter) {
          const result = await completeLinkedEncounter(appointmentRef, encounter.id, encounter.modified,
            enrolledDoctor ? context.appointment : undefined);
          if (signal.aborted) return;
          if (result.state === "acknowledged") {
            setConfirm(false);
            setRecovery({ unavailable: false, uncertain: { kind, outcome: "acknowledged" } });
            await refreshSubmitted(signal);
            return;
          }
          next = result.visit;
        } else {
          next = await saveLinkedEncounter(appointmentRef, encounter?.modified ?? null,
            kind === "note" && noteInput ? { note: noteInput } : saveInput);
        }
        verifyIdentity(next);
        if (next.encounter?.docstatus !== (kind === "submit" ? 1 : 0)) throw invalidLinkedEncounter;
        if (kind === "note" && next.encounter?.modified !== encounter?.modified) throw invalidLinkedEncounter;
        clearPending(key);
        if (signal.aborted) return;
        if (kind === "note") {
          // Note-only receipt refreshes the note list, never the encounter or
          // the baseline of any other pending changes.
          setRecord((current) => ({ ...current, notes: next.notes }));
          setEdit(null);
          setPageError(false);
          setFeedback(next.notes.state === "available" ? "linkedEncounter.noteSaved" : "linkedEncounter.noteSavedWithoutList");
          return;
        }
        accept(next);
        if (kind === "save" && encounter) setFeedback("linkedEncounter.saved");
      } catch (error) {
        const writeError = error as LinkedEncounterWriteError | undefined;
        const code = writeError?.code;
        const denied = code === "FORBIDDEN" || code === "AUTH_EXPIRED";
        const rejected = code === "VALIDATION" || code === "CONFLICT_STALE";
        if (denied || rejected) clearPending(key);
        if (signal.aborted) return;
        setConfirm(false);
        if (kind === "note" && (denied || rejected)) {
          setNoteError(denied ? "noteDenied" : "noteRejected");
          return;
        }
        if (denied) {
          setFeedback("linkedEncounter.writeDenied");
          if (kind === "submit" && enrolledDoctor)
            setRecovery({ unavailable: false, uncertain: { kind, outcome: "rejected" } });
        } else if (rejected) {
          const reason = code === "VALIDATION" ? writeError?.procedureRejection : undefined;
          setFeedback(reason ? procedureRejectionFeedback[reason] : "linkedEncounter.writeRejected");
          if (kind === "submit") setRecovery({ unavailable: false, uncertain: { kind, outcome: "rejected" } });
        } else {
          const pending: Uncertain = { kind: kind === "submit" ? "submit" : "save" };
          setRecovery({ unavailable: false, uncertain: pending });
          await reconcile(pending, signal);
        }
      }
    });
  }

  function loadNotes() {
    if (notes.next_offset === null || readLocked) return;
    const offset = notes.next_offset;
    void run("notes", async (signal) => {
      setPageError(false);
      try {
        const next = await openLinkedEncounter(appointmentRef, signal, offset);
        verifyIdentity(next);
        if (next.encounter?.modified !== encounter?.modified ||
            next.encounter?.docstatus !== encounter?.docstatus) throw invalidLinkedEncounter;
        if (signal.aborted) return;
        const newer = next.notes;
        const seen = new Set(notes.items.map(({ id }) => id));
        setRecord({ ...record, can_issue: next.can_issue, notes: newer.state === "unavailable" ? newer : {
          ...newer, items: [...notes.items, ...newer.items.filter(({ id }) => !seen.has(id))],
        } });
        if (newer.state === "unavailable") setEdit(null);
      } catch {
        if (!signal.aborted) setPageError(true);
      }
    });
  }

  const leavePrompt = blocker.state === "blocked" && !attachmentModal && !noteDialog &&
    <div className="linked-visit-leave" role="group" aria-label={t("linkedWorkspace.leaveTitle")} ref={exitPrompt} tabIndex={-1}>
      <p>{t(writeBusy ? "linkedWorkspace.leaveBusy" : "linkedWorkspace.leaveHint")}</p>
      <div className="pc-row">
        <Button variant="primary" onClick={() => {
          blocker.reset();
          if (exitTrigger.current?.isConnected && exitTrigger.current !== document.body) exitTrigger.current.focus();
          else patientHeading.current?.focus();
        }}>{t("linkedWorkspace.stay")}</Button>
        {!writeBusy && <Button variant="secondary" onClick={() => blocker.proceed()}>{t("linkedWorkspace.discardLeave")}</Button>}
      </div>
    </div>;

  if (uncertain && !noteDialog) {
    const submitted = uncertain.kind === "submit" && uncertain.outcome === "acknowledged";
    if (submitted) return <>{leavePrompt}<SubmittedDetails refreshing={Boolean(busy)}
      refresh={() => void run("check", (signal) => reconcile(uncertain, signal))} /></>;
    const notice = feedback ?? (busy ? "linkedEncounter.checking" :
      uncertain.kind === "submit" ? "linkedEncounter.stillDraft" : "linkedEncounter.saveUnverified");
    return (
      <div className="visit-preview-card visit-preview-actions visit-preview-stack">
        {leavePrompt}
        <p role={busy && !feedback ? "status" : "alert"}>{t(notice)}</p>
        <div><Button disabled={Boolean(busy)} onClick={() => void run("check", (signal) => reconcile(uncertain, signal))}>
          {t(busy ? "common.loading" : "linkedEncounter.check")}
        </Button></div>
        {uncertain.kind === "save" && dirty && (
          <div className="visit-preview-stack">
            {(["symptoms", "diagnoses"] as const).map((kind) => clinical[kind] &&
              <SavedTerms key={kind} kind={kind} items={clinical[kind]} />)}
            {edit && <div className="pc-field">
              <label>{t("workspace.narrative")}<textarea readOnly value={edit.text} /></label>
            </div>}
            {prescriptions.length > 0 && <PrescriptionRecovery drafts={prescriptions} />}
            {procedureDrafts.length > 0 && <ProcedureRecovery drafts={procedureDrafts} />}
            {labDrafts.length > 0 && <LabRecovery drafts={labDrafts} />}
          </div>
        )}
      </div>
    );
  }
  if (!initial.encounter && encounter) return <StatePanel kind="loading" title={t("common.loading")} />;

  const pendingMedications = confirm && canSubmit ? medications.items.filter((row) => !row.medication_request) : [];
  const pendingProcedures = confirm && canSubmit ? procedures.items.filter((row) => !row.issued) : [];
  const pendingLabOrders = enrolledDoctor && confirm && canSubmit ? labs.items.filter((row) => !row.issued) : [];
  const canReviewLabOrders = !enrolledDoctor || (labs.state === "available" && labs.complete);
  const completeOrderDisplay = canReviewPrescriptions && canReviewProcedures && canReviewLabOrders;
  const noteEditor = edit?.rich ? <FormattedNoteEditor lines={edit.rich.lines} disabled={locked} onChange={(value) => {
    setEdit((previous) => previous?.rich ? {
      ...previous, text: value?.text ?? previous.text, rich: { ...previous.rich, html: value?.html ?? null },
    } : previous);
  }} /> : <label className="pc-field">{t("workspace.narrative")}
    <textarea rows={6} aria-describedby={noteDialog || !readOnly ? notePrompts : undefined}
      value={edit?.text ?? ""} readOnly={recoveryUnavailable || (noteDialog && Boolean(uncertain))}
      disabled={noteDialog ? Boolean(busy) : readLocked}
      onChange={(event) => {
        const text = event.target.value;
        setEdit(showEmptyComposer && text === "" ? null : edit ? { ...edit, text } : { original: null, text });
      }} />
  </label>;
  function closeNote() {
    if (busy) return;
    setEdit(null);
    setNoteError(null);
  }
  const completedNativeVisit = enrolledDoctor && completed && confirmedNativeAppointment &&
    appointment.data?.status === "Closed";
  // Use the current projection for an already completed visit, or the verified read after local submission.
  const dispensingVisit = initial.encounter?.docstatus === 1 ? initial : record;
  return (
    <VisitAttachmentNavigation.Provider value={recordAttachment}>
    <div className="visit-workspace visit-preview linked-visit">
      <header className="visit-identity visit-preview-identity linked-visit-identity">
        <div className="linked-visit-identity-row">
          <div className="visit-identity-heading">
            <span className="visit-avatar" aria-hidden="true"><SurfaceIcon name="users" /></span>
            <div className="linked-visit-patient">
              <h2 ref={patientHeading} tabIndex={-1}><bdi>{detail?.patientName ?? context.patient}</bdi></h2>
              {encounter ? <EncounterStatus status={encounter.docstatus} /> : <Badge tone="warning">{t("linkedEncounter.unsaved")}</Badge>}
            </div>
          </div>
          <div className="linked-visit-header-links">
            <Link className="pc-button pc-button--secondary" to={ROUTES.patientHistory(context.patient)}>
              {t("workspace.patientHistory")}
            </Link>
            {enrolledDoctor && <Link className="pc-button pc-button--secondary" to={ROUTES.visitCharges(context.appointment)}
              target="_blank" rel="noopener noreferrer">
              {t("visitCharges.title")} <span className="linked-visit-new-tab">{t("visitCharges.newTab")}</span>
            </Link>}
          </div>
        </div>
        <dl>
          <div><dt>{t("liveAppointments.reference")}</dt><dd><bdi>{context.appointment}</bdi></dd></div>
          <div><dt>{t("clinical.practitioner")}</dt><dd><bdi>{context.practitioner}</bdi></dd></div>
          {detail?.encounterDate && <div><dt>{t("clinical.started")}</dt><dd>
            <time dateTime={detail.encounterDate}>{formatDate(detail.encounterDate, locale)}</time>
          </dd></div>}
          {encounter && <div><dt>{t("clinical.encounterId")}</dt><dd><bdi>{encounter.id}</bdi></dd></div>}
        </dl>
      </header>
      {completedNativeVisit && (
        <DoctorBillingHandoff appointmentNumber={context.appointment} />
      )}
      {completedNativeVisit && sameContext(initial, record) && initial.encounter?.id === encounterId && (
        <DoctorDispensingReview appointmentNumber={context.appointment}
          visitScope={JSON.stringify([visitScope, session?.user.id, dispensingVisit.encounter?.modified])}
          medications={dispensingVisit.medications} />
      )}
      <LinkedVisitSections
        details={<div className="visit-preview-stack">
          <div className="visit-preview-fields">
            {(["symptoms", "diagnoses"] as const).map((kind) => readOnly
              ? <SavedTerms key={kind} kind={kind} items={clinical[kind] ?? encounter?.[kind] ?? []} />
              : <ClinicalMasterPicker key={kind} kind={kind} selected={clinical[kind] ?? encounter?.[kind] ?? []}
                runCreate={kind === "symptoms" ? (action) => void run("symptom", action) : undefined}
                creating={kind === "symptoms" && busy === "symptom"}
                disabled={locked} onChange={(values) => setClinical((prev) => ({ ...prev, [kind]: values }))} />)}
          </div>
          <details className="visit-preview-details">
            <summary>{t("workspace.moreDetails")}</summary>
            <p className="pc-note">{t("nativeEncounter.commentUnavailable")}</p>
          </details>
        </div>}
        note={notes.state === "unavailable" ? <p className="pc-note">{t("workspace.savedNoteUnavailable")}</p> :
          <div className="visit-preview-stack">
            {!enrolledDoctor && !readOnly && <>
              <p className="pc-note">{t("linkedEncounter.noteSaveHint")}</p>
              <p id={notePrompts} className="visit-preview-prompts">{t("workspace.notePrompts")}</p>
            </>}
            {!notes.items.length && !showEmptyComposer && <p className="pc-note">{t("linkedEncounter.noNotes")}</p>}
            {notes.items.map((item) => {
              const content = noteContent(item.text);
              const lines = content.rich ? parseFormattedNote(item.text) : null;
              return <article className="visit-preview-stack visit-linked-note" key={item.id}>
                <h4>{item.id}</h4>
                {lines ? <FormattedNotePreview lines={lines} /> :
                  <p className="visit-linked-note-text">{content.text || t("linkedEncounter.noNoteText")}</p>}
                {content.rich && !lines && <p className="pc-note">{t("linkedEncounter.formattedNote")}</p>}
                {(!content.rich || lines) && !readOnly && (!enrolledDoctor || savedDraft) && <div>
                  <Button variant="secondary" disabled={locked || (!enrolledDoctor && edit !== null)}
                    onClick={(event) => {
                      const html = lines && serializeFormattedNote(lines);
                      if (enrolledDoctor) noteTrigger.current = event.currentTarget;
                      setNoteError(null);
                      setEdit(lines && html
                        ? { original: item, text: notePlainText(lines), rich: { lines, baseline: html, html } }
                        : { original: item, text: content.text });
                    }}>
                    {t("linkedEncounter.editNote", { id: item.id })}
                  </Button>
                </div>}
              </article>;
            })}
            {pageError && <p role="alert">{t("linkedEncounter.notesLoadFailed")}</p>}
            {notes.next_offset !== null && <div><Button variant="secondary" disabled={readLocked || edit !== null} onClick={loadNotes}>
              {t(busy === "notes" ? "common.loading" : "linkedEncounter.moreNotes")}
            </Button></div>}
            {enrolledDoctor ? !readOnly && (savedDraft
              ? <div ref={addNote}><Button variant="secondary" disabled={locked} onClick={(event) => {
                noteTrigger.current = event.currentTarget;
                setNoteError(null);
                setEdit({ original: null, text: "" });
              }}>{t("linkedEncounter.addNote")}</Button></div>
              : <p className="pc-note">{t("linkedEncounter.noteNeedsDraft")}</p>)
              : !completed && (edit || showEmptyComposer ? (
              <div className="pc-field">
                {noteEditor}
                {edit && !recoveryUnavailable &&
                  <div><Button variant="secondary" disabled={locked} onClick={() => setEdit(null)}>
                    {t("linkedEncounter.discardNote")}
                  </Button></div>}
              </div>
            ) : !recoveryUnavailable && <div><Button variant="secondary" disabled={locked} onClick={() => setEdit({ original: null, text: "" })}>
              {t("linkedEncounter.addNote")}
            </Button></div>)}
          </div>}
        medications={<LinkedPrescriptions medications={medications} drafts={prescriptions} editable={!readOnly}
          appointmentRef={appointmentRef} visitScope={visitScope} locked={locked} onChange={setPrescriptions} />}
        procedures={<LinkedProcedures procedures={procedures} drafts={procedureDrafts} editable={!readOnly}
          appointmentRef={appointmentRef} visitScope={visitScope} locked={locked} onChange={setProcedureDrafts} />}
        photos={confirmedNativeAppointment
           ? <NativeVisitPhotos source={{ appointment: context.appointment }} comparison allowAfter
            drawing={encounter?.docstatus === 0
              ? { callbacks: annotationCallbacks ?? nativeVisitAnnotationCallbacks, writesBlocked: locked } : undefined}
            staffTarget={(encounter === null && session?.user.roles.includes("DOC")) || encounter?.docstatus === 0
              ? { appointment: context.appointment, ...(encounter && { encounter: encounter.id }) } : undefined} />
          : undefined}
        lab={<>
          {enrolledDoctor && <LinkedLabOrders labs={labs} drafts={labDrafts} editable={!readOnly}
            appointmentRef={appointmentRef} visitScope={visitScope} locked={locked} onChange={setLabDrafts} />}
          <NativeLabReportPanel context={encounter
            ? { kind: "encounter", id: encounter.id }
            : { kind: "appointment", id: appointmentRef }} uploadAppointmentRef={labUploadRef} />
        </>}
      />
      {enrolledDoctor && confirmedNativeAppointment && encounter && (savedDraft || completed) &&
        sameContext(initial, record) && initial.encounter?.id === encounter.id && (
          <DoctorCertificateOptions key={visitScope} appointment={context.appointment} encounter={encounter.id}
            encounterModified={encounter.modified} />
        )}
      {(feedback || !completed || exitBlocked) && (
        <div className={`linked-visit-actionbar${confirm || exitBlocked ? " linked-visit-actionbar--expanded" : ""}`}>
          {leavePrompt}
          {recoveryUnavailable && <p role="alert">{t("linkedEncounter.recoveryUnavailable")}</p>}
          {feedback && <p role={feedback === "linkedEncounter.saved" || feedback === "linkedEncounter.noteSaved" ||
            feedback === "linkedEncounter.noteSavedWithoutList" ? "status" : "alert"}>{t(feedback)}</p>}
          {!completed && attachmentBlocked && <p className="pc-note" id={`${confirmLabel}-attachment`}>
            {t("linkedWorkspace.finishAttachment")}
          </p>}
          {confirm && canSubmit ? (
            <div role="group" aria-labelledby={confirmLabel} aria-describedby={`${confirmLabel}-warning ${confirmLabel}-orders`}
              className="linked-visit-review visit-preview-stack" ref={confirmation} tabIndex={-1}>
              <h2 id={confirmLabel}>{t("linkedEncounter.submit")}</h2>
              <p id={`${confirmLabel}-warning`}>{t("linkedEncounter.confirmHint")}</p>
              <div id={`${confirmLabel}-orders`} className="visit-preview-stack">
                <p className="pc-note">{t("linkedRx.submitWarning")}</p>
                {(procedures.items.length > 0 || !canReviewProcedures) && <p className="pc-note">{t("linkedProcedure.submitWarning")}</p>}
                {(pendingLabOrders.length > 0 || !canReviewLabOrders) && <p className="pc-note">{t("linkedLab.submitWarning")}</p>}
                {!completeOrderDisplay && <p className="pc-note">{t("linkedEncounter.incompleteOrderDisplay")}</p>}
              </div>
              {pendingMedications.length + pendingProcedures.length + pendingLabOrders.length > 0
                ? <div className="linked-visit-review-orders">
                  {pendingMedications.length > 0 && <div>
                    <h3>{t("workspace.medications")}</h3>
                    <ul>{pendingMedications.map((row) =>
                      <li key={row.id}><bdi>{row.drug_code || t("linkedRx.itemUnavailable")}</bdi></li>)}</ul>
                  </div>}
                  {pendingProcedures.length > 0 && <div>
                    <h3>{t("workspace.procedures")}</h3>
                    <ul>{pendingProcedures.map((row) => <li key={row.id}><bdi className="linked-procedure-name">{row.procedure}</bdi></li>)}</ul>
                  </div>}
                  {pendingLabOrders.length > 0 && <div>
                    <h3>{t("linkedLab.orders")}</h3>
                    <ul>{pendingLabOrders.map((row) => <li key={row.id}><bdi>{row.lab_test_code}</bdi></li>)}</ul>
                  </div>}
                </div>
                : completeOrderDisplay && <p className="pc-note">{t("linkedWorkspace.noPendingOrders")}</p>}
              <div className="pc-row">
                <Button variant="primary" disabled={Boolean(busy) || attachmentBlocked}
                  aria-describedby={attachmentBlocked ? `${confirmLabel}-attachment` : undefined}
                  onClick={() => persist("submit")}>{t("linkedEncounter.confirm")}</Button>
                <Button variant="secondary" disabled={Boolean(busy)} onClick={() => {
                  setConfirm(false);
                  requestAnimationFrame(() => document.getElementById(`${confirmLabel}-trigger`)?.focus());
                }}>{t("linkedEncounter.back")}</Button>
              </div>
            </div>
          ) : !readOnly && <>
            <div className="linked-visit-actionrow">
              <div className="linked-visit-actionstatus">
                <p>{t(dirty ? "linkedWorkspace.unsavedChanges" : encounter ? "linkedWorkspace.upToDate" : "linkedWorkspace.notSaved")}</p>
                {encounter && canSubmit && dirty && <p className="pc-note" id={`${confirmLabel}-dirty`}>{t("linkedEncounter.saveBeforeSubmit")}</p>}
                {submitBlockReason && <p className="pc-note linked-treatment-submit-reason" id={`${confirmLabel}-blocked`}>
                  {t(submitBlockReason)}
                </p>}
              </div>
              <div className="pc-row">
                <Button variant={canSubmit && !dirty ? "secondary" : "primary"} disabled={locked || noteDialog || cannotSave || attachmentBlocked}
                  aria-describedby={attachmentBlocked ? `${confirmLabel}-attachment` : undefined}
                  onClick={() => persist("save")}>{t(busy === "save" ? "linkedEncounter.saving" : "linkedEncounter.save")}</Button>
                {savedDraft && <Button id={`${confirmLabel}-trigger`} variant={dirty || !canSubmit ? "secondary" : "primary"}
                  aria-describedby={[canSubmit && dirty && `${confirmLabel}-dirty`, attachmentBlocked && `${confirmLabel}-attachment`,
                    submitBlockReason && `${confirmLabel}-blocked`]
                    .filter(Boolean).join(" ") || undefined}
                  disabled={!canSubmit || locked || dirty || attachmentBlocked} onClick={() => setConfirm(true)}>
                  {t("linkedEncounter.submit")}
                </Button>}
              </div>
            </div>
          </>}
        </div>
      )}
      {noteDialog && encounter && <Drawer
        title={t(edit.original ? "linkedEncounter.noteEditTitle" : "linkedEncounter.addNote")}
        onClose={closeNote}
        footer={<>
          <Button variant="secondary" disabled={Boolean(busy)} onClick={closeNote}>{t("action.cancel")}</Button>
          <Button variant="primary" type="submit" form={`${notePrompts}-form`} disabled={!canSaveNote}>
            {t(busy === "note" ? "linkedEncounter.saving" : "linkedEncounter.saveNote")}
          </Button>
        </>}
      >
        <form id={`${notePrompts}-form`} className="visit-preview-stack" onSubmit={(event) => {
          event.preventDefault();
          persist("note");
        }}>
          <dl className="native-lab-facts">
            <div><dt>{t("clinical.patient")}</dt><dd><bdi>{detail?.patientName ?? context.patient}</bdi></dd></div>
            <div><dt>{t("clinical.encounterId")}</dt><dd><bdi>{encounter.id}</bdi></dd></div>
          </dl>
          <p id={notePrompts} className="visit-preview-prompts">{t("workspace.notePrompts")}</p>
          {noteEditor}
          {uncertain ? <>
            <p className="pc-note" role="alert">{t("linkedEncounter.noteUnconfirmed")}</p>
            <div><Button variant="secondary" disabled={Boolean(busy)}
              onClick={() => void run("check", (signal) => reconcile(uncertain, signal))}>
              {t(busy === "check" ? "common.loading" : "linkedEncounter.check")}
            </Button></div>
          </> : recoveryUnavailable ? <p className="pc-note" role="alert">{t("linkedEncounter.recoveryUnavailable")}</p>
            : noteError && <p className="pc-note" role="alert">{t(`linkedEncounter.${noteError}`)}</p>}
        </form>
      </Drawer>}
    </div>
    </VisitAttachmentNavigation.Provider>
  );
}
