import { type FormEvent, useCallback, useEffect, useId, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Button, Card } from "../../design/components";
import { useLocale } from "../../i18n/LocaleProvider";
import { createCashierGroup, shareCertificateFormat } from "../../transport/native/certificate-access";
import {
  type CertificateConfig,
  type CertificateFormatFailure,
  type CertificateLayout,
  certificateFormatTitle,
  createCertificateFormat,
  listCertificateFormats,
} from "../../transport/native/certificate-formats";
import { disablePrintLayout } from "../../transport/native/print-layouts";
import { type AccessAccount, type AccessAction, CertificateAccess } from "./CertificateAccess";
import "./certificate-formats.css";

type ListResult = Awaited<ReturnType<typeof listCertificateFormats>>;
type CreateKind = Awaited<ReturnType<typeof createCertificateFormat>>["kind"];
type TextField = "title" | "clinicName" | "heading" | "statement";

const LIMITS = { title: 90, clinicName: 140, heading: 140, statement: 1000 } as const;
const TEXT_FIELDS = ["title", "clinicName", "heading", "statement"] as const;
const KINDS = ["visit", "leave", "health", "custom"] as const;

export function CertificateFormats() {
  const { t } = useTranslation();
  const { locale } = useLocale();
  const headingId = useId();
  const feedbackId = useId();
  const disableHeadingId = useId();
  const disableScopeId = useId();
  const disableHeading = useRef<HTMLHeadingElement>(null);
  const disableTrigger = useRef<HTMLButtonElement | null>(null);
  const searchInput = useRef<HTMLInputElement>(null);
  const newAction = useRef<HTMLDivElement>(null);
  const listRequest = useRef<AbortController | null>(null);
  const writeRequest = useRef<AbortController | null>(null);
  const accessRequest = useRef<AbortController | null>(null);
  const accessTrigger = useRef<HTMLButtonElement | null>(null);
  const searchTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const [list, setList] = useState<ListResult>();
  const [loading, setLoading] = useState(true);
  const [query, setQuery] = useState("");
  const [page, setPage] = useState(1);
  const [draft, setDraft] = useState<CertificateConfig>();
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<Exclude<CreateKind, "ready" | "denied" | "expired">>();
  const [invalidField, setInvalidField] = useState<TextField>();
  const [saved, setSaved] = useState("");
  const [access, setAccess] = useState<AccessAction>();
  const [accessSaving, setAccessSaving] = useState(false);
  const [accessError, setAccessError] = useState<CertificateFormatFailure>();
  const [accessSaved, setAccessSaved] = useState<{ action: AccessAction; account: string }>();
  const [shared, setShared] = useState<ReadonlyMap<string, ReadonlySet<string>>>(new Map());
  const [groupCreated, setGroupCreated] = useState(false);
  const [disableTarget, setDisableTarget] = useState<CertificateLayout>();
  const [disabling, setDisabling] = useState(false);
  const [disableFeedback, setDisableFeedback] = useState<{ name: string; title: string; kind: CertificateFormatFailure | "ready" }>();

  const load = useCallback(async (nextPage: number, nextQuery = "") => {
    if (writeRequest.current || accessRequest.current) return;
    clearTimeout(searchTimer.current);
    listRequest.current?.abort();
    const request = new AbortController();
    listRequest.current = request;
    setLoading(true);
    const result = await listCertificateFormats(nextPage, request.signal, nextQuery || undefined);
    if (request.signal.aborted) return;
    listRequest.current = null;
    setLoading(false);
    setList(result);
    setPage(nextPage);
    if (result.kind === "denied" || result.kind === "forbidden" || result.kind === "expired" ||
        (result.kind === "ready" && !result.value.canCreate)) {
      setDraft(undefined);
      setSaved("");
      setAccess(undefined);
      setAccessSaved(undefined);
    }
  }, []);

  useEffect(() => {
    void load(1);
    return () => {
      clearTimeout(searchTimer.current);
      listRequest.current?.abort();
      writeRequest.current?.abort();
      accessRequest.current?.abort();
      listRequest.current = null;
      writeRequest.current = null;
      accessRequest.current = null;
    };
  }, [load]);

  const results = list?.kind === "ready" ? list.value : undefined;
  const canCreate = results?.canCreate && error !== "forbidden";
  const blocked = error === "uncertain";
  const editorVisible = Boolean(draft && canCreate);
  const layoutAccess = access?.kind === "doctor" && "kind" in access.format;
  const layoutShareConflict = layoutAccess && accessError === "conflict";
  const accessBlocked = accessError === "uncertain" || accessError === "denied" ||
    accessError === "expired" || accessError === "forbidden" || layoutShareConflict;
  const listLocked = Boolean(disableTarget || (layoutAccess && accessError !== "uncertain"));
  const disableUncertain = disableFeedback?.kind === "uncertain";
  const titleInput = useRef<HTMLInputElement>(null);
  useEffect(() => {
    if (editorVisible) titleInput.current?.focus();
  }, [editorVisible]);
  useEffect(() => {
    if (disableTarget) disableHeading.current?.focus();
  }, [disableTarget]);

  function search(value: string) {
    if (writeRequest.current || accessRequest.current || listLocked) return;
    setQuery(value);
    if (value.trim() === query.trim()) return;
    clearTimeout(searchTimer.current);
    listRequest.current?.abort();
    setLoading(true);
    searchTimer.current = setTimeout(() => { void load(1, value.trim()); }, 300);
  }

  function openEditor() {
    if (!canCreate || loading || blocked || access || accessRequest.current || disableTarget || writeRequest.current) return;
    setSaved("");
    setError(undefined);
    setInvalidField(undefined);
    setDraft({ title: "", language: locale, kind: "visit", clinicName: "", heading: "", statement: "" });
  }

  function openAccess(action: AccessAction, trigger: HTMLButtonElement) {
    if (!canCreate || loading || editorVisible || writeRequest.current || accessBlocked || accessRequest.current || listLocked) return;
    if (action.kind === "doctor" && disableUncertain && disableFeedback.name === action.format.name) return;
    if (action.kind === "cashier" && groupCreated) return;
    accessTrigger.current = trigger;
    setAccessError(undefined);
    setAccess(action);
  }

  function closeAccess() {
    if (accessRequest.current || accessError === "uncertain") return;
    setAccess(undefined);
    if (layoutShareConflict) {
      setAccessError(undefined);
      searchInput.current?.focus();
      void load(page, query.trim());
      return;
    }
    if (!accessBlocked) setAccessError(undefined);
    (!accessBlocked && accessTrigger.current?.isConnected
      ? accessTrigger.current : newAction.current?.querySelector("button"))?.focus();
  }

  async function submitAccess(accounts: AccessAccount[]) {
    const [first] = accounts;
    if (!access || !canCreate || loading || accessBlocked || accessRequest.current ||
        writeRequest.current || !first) return;
    if (access.kind === "doctor"
      ? accounts.length !== 1 || shared.get(access.format.name)?.has(first.userId)
      : groupCreated) return;
    if (layoutAccess && access.kind === "doctor" && !results?.items.includes(access.format)) {
      setAccessError("conflict");
      return;
    }
    const request = new AbortController();
    accessRequest.current = request;
    setAccessSaving(true);
    setAccessError(undefined);
    setAccessSaved(undefined);
    const result = await (access.kind === "doctor"
      ? shareCertificateFormat(first.userId, access.format, request.signal)
      : createCashierGroup(accounts.map(({ userId }) => userId), request.signal)
    ).catch(() => ({ kind: "uncertain" as const }));
    if (request.signal.aborted) return;
    accessRequest.current = null;
    setAccessSaving(false);
    if (result.kind === "ready") {
      if (access.kind === "doctor") {
        const { name } = access.format;
        setShared((previous) => new Map(previous).set(name, new Set([...(previous.get(name) ?? []), first.userId])));
      } else {
        setGroupCreated(true);
      }
      setAccessSaved({ action: access, account: `${first.displayName} (${first.userId})` });
      setAccess(undefined);
      const trigger = accessTrigger.current;
      (access.kind === "doctor" && trigger?.isConnected ? trigger : newAction.current?.querySelector("button"))?.focus();
    } else {
      setAccessError(result.kind);
    }
  }

  function openDisable(format: CertificateLayout, trigger: HTMLButtonElement) {
    if (!format.canDisable || !results?.items.includes(format) || loading || editorVisible ||
        access || writeRequest.current || accessRequest.current || disableTarget || disableUncertain) return;
    disableTrigger.current = trigger;
    setDisableFeedback(undefined);
    setDisableTarget(format);
  }

  async function submitDisable() {
    if (!disableTarget?.canDisable || loading || disableUncertain || writeRequest.current ||
        accessRequest.current || !results?.items.includes(disableTarget)) return;
    const request = new AbortController();
    writeRequest.current = request;
    setDisabling(true);
    const { name, modified } = disableTarget;
    const result = await disablePrintLayout(name, modified, request.signal)
      .catch(() => ({ kind: "uncertain" as const }));
    if (request.signal.aborted) return;
    writeRequest.current = null;
    setDisabling(false);
    setDisableTarget(undefined);
    setDisableFeedback({ name, title: certificateFormatTitle(disableTarget), kind: result.kind });
    searchInput.current?.focus();
    if (result.kind === "ready" || result.kind === "conflict" || result.kind === "forbidden")
      void load(page, query.trim());
    if (result.kind === "denied" || result.kind === "expired") setList(result);
  }

  function change<K extends keyof CertificateConfig>(field: K, value: CertificateConfig[K]) {
    if (writeRequest.current || blocked) return;
    setDraft((current) => current && { ...current, [field]: value });
    setError(undefined);
    setInvalidField(undefined);
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!draft || !canCreate || loading || blocked || accessRequest.current || writeRequest.current) return;
    const config = {
      ...draft,
      title: draft.title.trim(),
      clinicName: draft.clinicName.trim(),
      heading: draft.heading.trim(),
      statement: draft.statement.trim(),
    };
    const invalid = TEXT_FIELDS.find((field) => !config[field] || config[field].length > LIMITS[field]);
    if (invalid) {
      setInvalidField(invalid);
      setError("invalid");
      const field = event.currentTarget.elements.namedItem(invalid);
      if (field instanceof HTMLElement) field.focus();
      return;
    }
    const request = new AbortController();
    writeRequest.current = request;
    setSaving(true);
    setError(undefined);
    setInvalidField(undefined);
    const result = await createCertificateFormat(config, request.signal);
    if (request.signal.aborted) return;
    writeRequest.current = null;
    setSaving(false);
    if (result.kind === "ready") {
      setSaved(result.value.config.title);
      setDraft(undefined);
      setQuery("");
      newAction.current?.querySelector("button")?.focus();
      void load(1);
    } else if (result.kind === "denied" || result.kind === "expired") {
      setDraft(undefined);
      setList(result);
    } else {
      if (result.kind === "forbidden") setDraft(undefined);
      if (result.kind === "conflict") {
        setInvalidField("title");
        titleInput.current?.focus();
      }
      setError(result.kind);
    }
  }

  if (list?.kind === "denied" || list?.kind === "forbidden") return null;
  const expired = list?.kind === "expired";
  const currentQuery = query.trim();
  const showRows = !loading && results && results.items.length > 0;
  const accessDisabled = loading || editorVisible || saving || accessSaving || accessBlocked || listLocked;
  const feedback = error && !expired && (
    <div className="certificate-formats__feedback">
      <p id={feedbackId} className="pc-error" role="alert">{t(`certificateFormats.${error}`)}</p>
      {blocked && <Button disabled={loading} onClick={() => { void load(1); setQuery(""); }}>
        {t("certificateFormats.refresh")}
      </Button>}
    </div>
  );

  return (
    <div className="certificate-formats" data-testid="certificate-formats">
      <Card title={t("certificateFormats.title")} hint={t("certificateFormats.description")}>
        <div className="certificate-formats__stack">
          {!expired && (
            <div className="certificate-formats__toolbar">
              <form role="search" aria-label={t("certificateFormats.search")} onSubmit={(event) => {
                event.preventDefault();
                if (!listLocked) void load(1, currentQuery);
              }}>
                <label className="pc-field">
                  <span className="pc-field__label">{t("certificateFormats.search")}</span>
                  <input ref={searchInput} type="search" data-testid="certificate-search" value={query} maxLength={90}
                    autoComplete="off" readOnly={saving || accessSaving || listLocked} onChange={(event) => search(event.target.value)} />
                </label>
              </form>
              {canCreate && (
                <div className="certificate-formats__actions">
                  {!blocked && (
                    <div ref={newAction}>
                      <Button data-testid="certificate-new" aria-expanded={editorVisible}
                        aria-disabled={loading || editorVisible || Boolean(access) || Boolean(disableTarget)} onClick={() => {
                          if (!editorVisible) openEditor();
                        }}>
                        {t("certificateFormats.new")}
                      </Button>
                    </div>
                  )}
                  <Button data-testid="certificate-cashier-group" aria-expanded={access?.kind === "cashier"}
                    aria-disabled={accessDisabled || groupCreated}
                    onClick={(event) => openAccess({ kind: "cashier" }, event.currentTarget)}>
                    {t(groupCreated ? "certificateAccess.groupCreated" : "certificateAccess.cashier")}
                  </Button>
                </div>
              )}
            </div>
          )}
          {canCreate && access && (
            <CertificateAccess
              key={access.kind === "doctor" ? access.format.name : "cashier"}
              action={access}
              saving={accessSaving}
              blocked={accessBlocked}
              loading={loading}
              error={accessError}
              shared={access.kind === "doctor" ? shared.get(access.format.name) : undefined}
              onConfirm={(accounts) => { void submitAccess(accounts); }}
              onClose={closeAccess}
            />
          )}
          {canCreate && accessSaved && (
            <p className="certificate-formats__status certificate-formats__status--saved certificate-access__success"
              data-testid="certificate-access-success" role="status">
              {accessSaved.action.kind === "doctor"
                 ? t("certificateAccess.shared", { title: certificateFormatTitle(accessSaved.action.format), account: accessSaved.account })
                : t("certificateAccess.created")}
            </p>
          )}
          {canCreate && !access && accessError && (
            <p className="pc-error certificate-access__success" role="alert">{t(`certificateAccess.${accessError}`)}</p>
          )}
          <div className="certificate-formats__status" role="status">
            {loading ? t("certificateFormats.loading") : results
              ? [
                results.items.length ? t("certificateFormats.page", { page })
                  : t(currentQuery ? "certificateFormats.noMatches" : "certificateFormats.empty"),
                 !canCreate && !results.items.some((format) => "kind" in format && format.canDisable)
                   ? t("certificateFormats.readOnly") : "",
              ].filter(Boolean).join(" · ")
              : null}
          </div>
          {list && list.kind !== "ready" && !loading && (
            <div className="certificate-formats__actions">
              <p className="pc-error" role="alert">
                {t(expired ? "certificateFormats.expired" : "certificateFormats.loadFailed")}
              </p>
              {!expired && <Button onClick={() => { void load(page, currentQuery); }}>{t("certificateFormats.refresh")}</Button>}
            </div>
          )}
          {disableFeedback && !expired && (disableFeedback.kind === "ready"
            ? <p className="certificate-formats__status certificate-formats__status--saved" role="status">
              {t("certificateFormats.layout.disableResult.ready", { title: disableFeedback.title })}
            </p>
            : <div className="certificate-formats__feedback">
              <p className="pc-error" role="alert">
                {t(`certificateFormats.layout.disableResult.${disableFeedback.kind}`, { title: disableFeedback.title })}
              </p>
              {(disableUncertain || disableFeedback.kind === "invalid" || disableFeedback.kind === "unavailable") &&
                <Button disabled={loading || listLocked || saving || accessSaving} onClick={() => void load(page, currentQuery)}>
                  {t("certificateFormats.refresh")}
                </Button>}
            </div>
          )}
          {showRows && (
            // biome-ignore lint/a11y/noRedundantRoles: Safari needs explicit list semantics with list-style: none.
            <ul className="certificate-formats__rows" role="list">
              {results.items.map((format) => {
                const layout = "kind" in format ? format : undefined;
                const title = certificateFormatTitle(format);
                const confirming = disableTarget === format;
                const shareDisabled = accessDisabled || (disableUncertain && disableFeedback.name === format.name);
                return <li key={format.name}>
                  <div className="certificate-formats__row-label">
                    <strong lang={"config" in format ? format.config.language : undefined}><bdi>{title}</bdi></strong>
                    <span>{"config" in format
                      ? `${t(`certificateFormats.kind.${format.config.kind}`)} · ${t(`certificateFormats.language.${format.config.language}`)}`
                      : t("certificateFormats.layout.published")}</span>
                  </div>
                  {(canCreate || layout?.canDisable) && <div className="certificate-formats__actions">
                    {canCreate && (
                      <Button data-testid="certificate-share-doctor"
                        aria-expanded={access?.kind === "doctor" && access.format.name === format.name}
                        aria-label={t(layout ? "certificateAccess.shareLayoutNamed" : "certificateAccess.shareNamed", { title })}
                        aria-disabled={shareDisabled}
                        onClick={(event) => openAccess({ kind: "doctor", format }, event.currentTarget)}>
                        {t("certificateAccess.doctor")}
                      </Button>
                    )}
                    {layout?.canDisable && <Button aria-label={t("certificateFormats.layout.disableNamed", { title })}
                      aria-expanded={confirming} disabled={editorVisible || saving || Boolean(access) || Boolean(disableTarget) || disableUncertain}
                      onClick={(event) => openDisable(layout, event.currentTarget)}>
                      {t("certificateFormats.layout.disable")}
                    </Button>}
                  </div>}
                  {confirming && (
                    <section className="certificate-formats__feedback certificate-formats__disable" aria-labelledby={disableHeadingId}>
                      <h3 ref={disableHeading} tabIndex={-1} id={disableHeadingId}>
                        {t("certificateFormats.layout.disableNamed", { title })}
                      </h3>
                      <p id={disableScopeId}>{t("certificateFormats.layout.disableScope")}</p>
                      <div className="certificate-formats__actions">
                        <Button variant="danger" aria-describedby={disableScopeId} disabled={disabling}
                          onClick={() => void submitDisable()}>
                          {t(disabling ? "certificateFormats.layout.disabling" : "certificateFormats.layout.confirmDisable")}
                        </Button>
                        <Button disabled={disabling} onClick={() => {
                          setDisableTarget(undefined);
                          requestAnimationFrame(() => disableTrigger.current?.focus());
                        }}>{t("certificateFormats.cancel")}</Button>
                      </div>
                    </section>
                  )}
                </li>;
              })}
            </ul>
          )}
          {results && (page > 1 || results.hasNext) && (
            <div className="certificate-formats__actions">
              <Button disabled={loading || saving || accessSaving || listLocked || page === 1}
                onClick={() => { void load(page - 1, currentQuery); }}>{t("certificateFormats.previous")}</Button>
              <Button disabled={loading || saving || accessSaving || listLocked || !results.hasNext}
                onClick={() => { void load(page + 1, currentQuery); }}>{t("certificateFormats.next")}</Button>
            </div>
          )}
          {!editorVisible && feedback}
          <div className="certificate-formats__status certificate-formats__status--saved" role="status">
            {saved && t("certificateFormats.saved", { title: saved })}
          </div>
          {draft && editorVisible && (
            <section className="certificate-formats__editor" aria-labelledby={headingId}>
              <form className="certificate-formats__stack" onSubmit={submit} noValidate>
                <h3 id={headingId}>{t("certificateFormats.new")}</h3>
                <label className="pc-field">
                  <span className="pc-field__label">{t("certificateFormats.field.title")}</span>
                  <input ref={titleInput} name="title" data-testid="certificate-title" value={draft.title} required
                    maxLength={LIMITS.title} readOnly={saving || blocked} aria-invalid={invalidField === "title"}
                    aria-describedby={invalidField === "title" ? feedbackId : undefined}
                    onChange={(event) => change("title", event.target.value)} />
                </label>
                <div className="certificate-formats__options">
                  <label className="pc-field">
                    <span className="pc-field__label">{t("certificateFormats.field.language")}</span>
                    <select data-testid="certificate-language" value={draft.language} disabled={saving || blocked}
                      onChange={(event) => change("language", event.target.value === "th" ? "th" : "en")}>
                      <option value="th">{t("certificateFormats.language.th")}</option>
                      <option value="en">{t("certificateFormats.language.en")}</option>
                    </select>
                  </label>
                  <label className="pc-field">
                    <span className="pc-field__label">{t("certificateFormats.field.kind")}</span>
                    <select data-testid="certificate-kind" value={draft.kind} disabled={saving || blocked}
                      onChange={(event) => {
                        const kind = KINDS.find((item) => item === event.target.value);
                        if (kind) change("kind", kind);
                      }}>
                      {KINDS.map((kind) => <option key={kind} value={kind}>{t(`certificateFormats.kind.${kind}`)}</option>)}
                    </select>
                  </label>
                </div>
                {(["clinicName", "heading", "statement"] as const).map((field) => {
                  const props = {
                    name: field,
                    "data-testid": `certificate-${field}`,
                    value: draft[field],
                    maxLength: LIMITS[field],
                    required: true,
                    readOnly: saving || blocked,
                    "aria-invalid": invalidField === field,
                    "aria-describedby": invalidField === field ? feedbackId : undefined,
                  };
                  return (
                    <label key={field} className="pc-field">
                      <span className="pc-field__label">{t(`certificateFormats.field.${field}`)}</span>
                      {field === "statement"
                        ? <textarea {...props} rows={4} onChange={(event) => change(field, event.target.value)} />
                        : <input {...props} onChange={(event) => change(field, event.target.value)} />}
                    </label>
                  );
                })}
                {feedback}
                <div className="certificate-formats__actions">
                  <Button variant="primary" type="submit" data-testid="certificate-save" disabled={blocked}
                    aria-disabled={loading || saving || blocked}>
                    {t(saving ? "certificateFormats.saving" : "certificateFormats.save")}
                  </Button>
                  <Button aria-disabled={saving} onClick={() => {
                    if (writeRequest.current) return;
                    setDraft(undefined);
                    if (!blocked) setError(undefined);
                    newAction.current?.querySelector("button")?.focus();
                  }}>{t(blocked ? "certificateFormats.close" : "certificateFormats.cancel")}</Button>
                </div>
              </form>
              <CertificatePreview config={draft} />
            </section>
          )}
        </div>
      </Card>
    </div>
  );
}

function CertificatePreview({ config }: { config: CertificateConfig }) {
  const { t } = useTranslation();
  const paper = (key: string) => t(`certificateFormats.paper.${key}`, { lng: config.language });
  const fields = [
    ["number", "SAMPLE-001"],
    ["issued", paper("issuedDate")],
    ["patient", paper("samplePatient")],
    ["doctor", paper("sampleDoctor")],
    ["license", "DEMO-000"],
    ["visit", paper("visitDate")],
  ] as const;
  return (
    <figure className="certificate-formats__preview" data-testid="certificate-preview" aria-live="polite">
      <figcaption>
        <strong>{t("certificateFormats.preview")}</strong>
        <span>{t("certificateFormats.previewNote")}</span>
      </figcaption>
      <div className="certificate-formats__paper" lang={config.language}>
        <header>
          <p>{config.clinicName.trim() || paper("clinic")}</p>
          <h4>{config.heading.trim() || paper("heading")}</h4>
          <p className="certificate-formats__sample">{paper("sample")}</p>
        </header>
        <dl>
          {fields.map(([key, sample]) => <div key={key}><dt>{paper(key)}</dt><dd>{sample}</dd></div>)}
        </dl>
        <p className="certificate-formats__statement">{config.statement.trim() || paper("statement")}</p>
        <div>
          <strong>{paper("opinion")}</strong>
          <p>{paper("sampleOpinion")}</p>
        </div>
        {config.kind === "leave" && <div><strong>{paper("leave")}</strong><p>{paper("leaveDates")}</p></div>}
        <footer><span>{paper("signature")}</span></footer>
      </div>
    </figure>
  );
}
