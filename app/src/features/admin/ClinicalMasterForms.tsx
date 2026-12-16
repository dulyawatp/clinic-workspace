import { type ComponentProps, type FormEvent, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { nativeWriteMarkerOwner, useSession } from "../../app/SessionProvider";
import { Button, Card } from "../../design/components";
import { hasLabCatalogueRead } from "../../domain/session";
import {
  createExternalLabTemplate,
  loadPractitionerCharge,
  type PractitionerCharge,
  savePractitionerCharge,
} from "../../transport/native/clinical-master-forms";
import "./clinical-master-forms.css";

const COPY = "clinicalMasters.";
type WriteLock = "uncertain" | "storageUnavailable";

// Fixed per-tab markers: never store identity, session, record, or payload data.
const PRACTITIONER_LOCK = "clinic.clinical-master.practitioner.pending";
const LAB_LOCK = "clinic.clinical-master.lab.pending";

function readWriteLock(key: string): WriteLock | undefined {
  try {
    const value = sessionStorage.getItem(key);
    if (value === null) return undefined;
    return value === "pending" ? "uncertain" : "storageUnavailable";
  } catch {
    return "storageUnavailable";
  }
}

function acquireWriteLock(key: string): WriteLock | undefined {
  const blocked = readWriteLock(key);
  if (blocked) return blocked;
  try {
    sessionStorage.setItem(key, "pending");
    if (readWriteLock(key) === "uncertain") return undefined;
  } catch {
    // No durable marker, so no write may be dispatched.
  }
  return "storageUnavailable";
}

function releaseWriteLock(key: string) {
  try { sessionStorage.removeItem(key); }
  catch { /* Keep the conservative same-tab lock. */ }
}

function Field({ label, ...input }: ComponentProps<"input"> & { label: string }) {
  return (
    <label className="pc-field">
      <span className="pc-field__label">{label}</span>
      <input {...input} />
    </label>
  );
}

function entry(data: FormData, field: string) {
  return String(data.get(field) ?? "").trim();
}

function Message({ error, success }: { error?: string; success?: string }) {
  return error
    ? <p className="pc-error" role="alert">{error}</p>
    : <p className="pc-note" role="status">{success}</p>;
}

export function ClinicalMasterForms() {
  const { t } = useTranslation();
  const { status, session } = useSession();
  const owner = nativeWriteMarkerOwner(session);
  if (status !== "authenticated" || !owner || session?.user.roles[0] !== "ADM" ||
      !session.eligibleWorkspaces?.includes("ADM")) {
    return (
      <>
        <Card title={t(`${COPY}practitionerTitle`)}>
          <p className="pc-note">{t(`${COPY}workspaceRequired`)}</p>
        </Card>
        <Card title={t(`${COPY}labTitle`)}>
          <p className="pc-note">{t(`${COPY}workspaceRequired`)}</p>
        </Card>
      </>
    );
  }
  return (
    <>
      <PractitionerForm key={`${owner}:practitioner`} />
      <LabForm key={`${owner}:lab`} />
    </>
  );
}

function PractitionerForm() {
  const { t } = useTranslation();
  const [name, setName] = useState("");
  const [loaded, setLoaded] = useState<PractitionerCharge>();
  const [pending, setPending] = useState<"load" | "save">();
  const active = useRef(false);
  const [error, setError] = useState<string | undefined>(() => readWriteLock(PRACTITIONER_LOCK));
  const [saved, setSaved] = useState<string>();
  const unavailable = error === "uncertain" || error === "storageUnavailable";

  async function load(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (active.current || unavailable) return;
    active.current = true;
    setPending("load");
    setLoaded(undefined);
    setError(undefined);
    setSaved(undefined);
    const result = await loadPractitionerCharge(name);
    if (result.state === "confirmed") setLoaded(result.value);
    else setError(result.state);
    active.current = false;
    setPending(undefined);
  }

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (active.current || unavailable || !loaded || loaded.name !== name) return;
    const data = new FormData(event.currentTarget);
    const blocked = acquireWriteLock(PRACTITIONER_LOCK);
    if (blocked) {
      setError(blocked);
      return;
    }
    active.current = true;
    setPending("save");
    setError(undefined);
    const result = await savePractitionerCharge({
      name: loaded.name, modified: loaded.modified, item: entry(data, "item"), rate: Number(entry(data, "rate")),
    });
    if (result.state !== "uncertain") releaseWriteLock(PRACTITIONER_LOCK);
    if (result.state === "confirmed") setSaved(result.value.name);
    else setError(result.state);
    if (result.state !== "invalid" && result.state !== "uncertain") setLoaded(undefined);
    active.current = false;
    setPending(undefined);
  }

  return (
    <Card title={t(`${COPY}practitionerTitle`)} hint={t(`${COPY}practitionerHint`)}>
      <div className="clinical-master-form">
        <form className="clinical-master-form__lookup" onSubmit={load} aria-busy={pending === "load"}>
          <Field
            label={t(`${COPY}practitionerName`)} name="name" required maxLength={140} value={name}
            disabled={!!pending || unavailable}
            onChange={(event) => {
              setName(event.target.value);
              setLoaded(undefined);
              setError(undefined);
              setSaved(undefined);
            }}
          />
          <Button type="submit" variant="secondary" disabled={!!pending || unavailable}>
            {t(`${COPY}${pending === "load" ? "loading" : "load"}`)}
          </Button>
        </form>
        {loaded && (
          <form className="clinical-master-form clinical-master-form__detail" onSubmit={save} aria-busy={pending === "save"}>
            <Field label={t(`${COPY}modified`)} value={loaded.modified} readOnly />
            <div className="pc-field-grid">
              <Field name="item" label={t(`${COPY}consultingItem`)} defaultValue={loaded.item ?? ""} maxLength={140} required disabled={!!pending || unavailable} />
              <Field name="rate" label={t(`${COPY}consultingRate`)} defaultValue={loaded.rate ?? ""} type="number" min="0" step="any" required disabled={!!pending || unavailable} />
            </div>
            <div>
              <Button type="submit" disabled={!!pending || unavailable}>
                {t(`${COPY}${pending === "save" ? "saving" : "save"}`)}
              </Button>
            </div>
          </form>
        )}
        <Message
          error={error && t(`${COPY}${error}`)}
          success={saved ? t(`${COPY}saved`, { name: saved })
            : loaded && t(`${COPY}loaded`, { name: loaded.name })}
        />
      </div>
    </Card>
  );
}

function LabForm() {
  const { t } = useTranslation();
  const { session } = useSession();
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | undefined>(() => readWriteLock(LAB_LOCK));
  const [saved, setSaved] = useState<string>();
  const disabled = pending || error === "uncertain" || error === "storageUnavailable" || error === "denied";

  async function create(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (disabled) return;
    const form = event.currentTarget;
    const data = new FormData(form);
    const blocked = acquireWriteLock(LAB_LOCK);
    if (blocked) {
      setError(blocked);
      return;
    }
    setPending(true);
    setError(undefined);
    setSaved(undefined);
    const result = await createExternalLabTemplate({
      name: entry(data, "name"), department: entry(data, "department"), item_code: entry(data, "item_code"),
      item_group: entry(data, "item_group"), rate: Number(entry(data, "rate")),
    });
    if (result.state !== "uncertain") releaseWriteLock(LAB_LOCK);
    if (result.state === "confirmed") {
      form.reset();
      setSaved(result.value.name);
    } else setError(result.state);
    setPending(false);
  }

  return (
    <Card title={t(`${COPY}labTitle`)} hint={t(`${COPY}labHint`)}>
      <form className="clinical-master-form" onSubmit={create} aria-busy={pending}>
        <div className="pc-field-grid">
          <Field name="name" label={t(`${COPY}testName`)} maxLength={140} required disabled={disabled} />
          <Field name="department" label={t(`${COPY}department`)} maxLength={140} required disabled={disabled} />
        </div>
        <div className="pc-field-grid">
          <Field name="item_code" label={t(`${COPY}itemCode`)} maxLength={140} required disabled={disabled} />
          <Field name="item_group" label={t(`${COPY}itemGroup`)} maxLength={140} required disabled={disabled} />
        </div>
        <div className="pc-field-grid clinical-master-form__detail">
          <Field label={t(`${COPY}billable`)} value={t(`${COPY}billableValue`)} readOnly />
          <Field name="rate" label={t(`${COPY}rate`)} type="number" min="0" step="any" required disabled={disabled} />
          <Field label={t(`${COPY}resultFormat`)} value={t(`${COPY}noResult`)} readOnly />
        </div>
        <div><Button type="submit" disabled={disabled}>{t(`${COPY}${pending ? "creating" : "create"}`)}</Button></div>
        <Message error={error && t(`${COPY}${error === "uncertain" && hasLabCatalogueRead(session) ? "labUncertain" : error}`)}
          success={saved && t(`${COPY}created`, { name: saved })} />
      </form>
    </Card>
  );
}
