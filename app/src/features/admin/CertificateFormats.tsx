import { type FormEvent, useCallback, useEffect, useId, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Button, Card } from "../../design/components";
import { useLocale } from "../../i18n/LocaleProvider";
import {
  type CertificateConfig,
  createCertificateFormat,
  listCertificateFormats,
} from "../../transport/native/certificate-formats";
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
  const newAction = useRef<HTMLDivElement>(null);
  const listRequest = useRef<AbortController | null>(null);
  const writeRequest = useRef<AbortController | null>(null);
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

  const load = useCallback(async (nextPage: number, nextQuery = "") => {
    if (writeRequest.current) return;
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
    }
  }, []);

  useEffect(() => {
    void load(1);
    return () => {
      clearTimeout(searchTimer.current);
      listRequest.current?.abort();
      writeRequest.current?.abort();
      listRequest.current = null;
      writeRequest.current = null;
    };
  }, [load]);

  const results = list?.kind === "ready" ? list.value : undefined;
  const canCreate = results?.canCreate && error !== "forbidden";
  const blocked = error === "uncertain";
  const editorVisible = Boolean(draft && canCreate);
  const titleInput = useRef<HTMLInputElement>(null);
  useEffect(() => {
    if (editorVisible) titleInput.current?.focus();
  }, [editorVisible]);

  function search(value: string) {
    if (writeRequest.current) return;
    setQuery(value);
    if (value.trim() === query.trim()) return;
    clearTimeout(searchTimer.current);
    listRequest.current?.abort();
    setLoading(true);
    searchTimer.current = setTimeout(() => { void load(1, value.trim()); }, 300);
  }

  function openEditor() {
    if (!canCreate || loading || blocked) return;
    setSaved("");
    setError(undefined);
    setInvalidField(undefined);
    setDraft({ title: "", language: locale, kind: "visit", clinicName: "", heading: "", statement: "" });
  }

  function change<K extends keyof CertificateConfig>(field: K, value: CertificateConfig[K]) {
    if (writeRequest.current || blocked) return;
    setDraft((current) => current && { ...current, [field]: value });
    setError(undefined);
    setInvalidField(undefined);
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!draft || !canCreate || loading || blocked || writeRequest.current) return;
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
                void load(1, currentQuery);
              }}>
                <label className="pc-field">
                  <span className="pc-field__label">{t("certificateFormats.search")}</span>
                  <input type="search" data-testid="certificate-search" value={query} maxLength={90}
                    autoComplete="off" readOnly={saving} onChange={(event) => search(event.target.value)} />
                </label>
              </form>
              {canCreate && !blocked && (
                <div ref={newAction}>
                  <Button data-testid="certificate-new" aria-expanded={editorVisible}
                    aria-disabled={loading || editorVisible} onClick={() => {
                      if (!editorVisible) openEditor();
                    }}>
                    {t("certificateFormats.new")}
                  </Button>
                </div>
              )}
            </div>
          )}
          <div className="certificate-formats__status" role="status">
            {loading ? t("certificateFormats.loading") : results
              ? [
                results.items.length ? t("certificateFormats.page", { page })
                  : t(currentQuery ? "certificateFormats.noMatches" : "certificateFormats.empty"),
                !canCreate ? t("certificateFormats.readOnly") : "",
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
          {showRows && (
            // biome-ignore lint/a11y/noRedundantRoles: Safari needs explicit list semantics with list-style: none.
            <ul className="certificate-formats__rows" role="list">
              {results.items.map(({ name, config }) => (
                <li key={name}>
                  <strong lang={config.language}><bdi>{config.title}</bdi></strong>
                  <span>{t(`certificateFormats.kind.${config.kind}`)} · {t(`certificateFormats.language.${config.language}`)}</span>
                </li>
              ))}
            </ul>
          )}
          {results && (page > 1 || results.hasNext) && (
            <div className="certificate-formats__actions">
              <Button disabled={loading || saving || page === 1}
                onClick={() => { void load(page - 1, currentQuery); }}>{t("certificateFormats.previous")}</Button>
              <Button disabled={loading || saving || !results.hasNext}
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
