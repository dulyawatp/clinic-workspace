import { useEffect, useId, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Button } from "../../design/components";
import type { CertificateFormat } from "../../transport/native/certificate-formats";
import { listDoctorCertificateOptions } from "../../transport/native/doctor-certificates";
import "./doctor-certificate-options.css";

type Props = { appointment: string; encounter: string };
type Outcome = Awaited<ReturnType<typeof listDoctorCertificateOptions>>;
type Page = Extract<Outcome, { kind: "ready" }>["value"];

export function DoctorCertificateOptions(props: Props) {
  return <CertificateOptionsPanel key={JSON.stringify([props.appointment, props.encounter])} {...props} />;
}

function CertificateOptionsPanel({ appointment, encounter }: Props) {
  const { t } = useTranslation();
  const id = useId();
  const request = useRef<AbortController | null>(null);
  const previewHeading = useRef<HTMLHeadingElement>(null);
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [submittedQuery, setSubmittedQuery] = useState("");
  const [page, setPage] = useState<Page | null>(null);
  const [selected, setSelected] = useState<CertificateFormat | null>(null);
  const [loading, setLoading] = useState(false);
  const [failure, setFailure] = useState<Exclude<Outcome["kind"], "ready"> | null>(null);

  useEffect(() => () => request.current?.abort(), []);
  useEffect(() => {
    if (selected) previewHeading.current?.focus();
  }, [selected]);

  async function load(nextPage: number, nextQuery: string) {
    request.current?.abort();
    const active = new AbortController();
    request.current = active;
    setLoading(true);
    setFailure(null);
    setSelected(null);
    setSubmittedQuery(nextQuery);
    const result = await listDoctorCertificateOptions(appointment, encounter, nextPage, nextQuery, active.signal)
      .catch(() => ({ kind: "unavailable" } as const));
    if (active.signal.aborted || request.current !== active) return;
    request.current = null;
    setLoading(false);
    if (result.kind !== "ready") {
      setPage(null);
      setFailure(result.kind);
    } else if (result.value.appointment !== appointment || result.value.encounter !== encounter || result.value.page !== nextPage) {
      setPage(null);
      setFailure("invalid");
    } else {
      setPage(result.value);
    }
  }

  function toggle() {
    setOpen(!open);
    if (!open) {
      void load(1, "");
    } else {
      request.current?.abort();
      request.current = null;
      setPage(null);
      setSelected(null);
      setQuery("");
    }
  }

  const template = selected?.config;
  return (
    <section className="doctor-certificate-options visit-preview-card" aria-labelledby={`${id}-heading`}>
      <div className="doctor-certificate-options__head">
        <div>
          <h3 id={`${id}-heading`}>{t("doctorCertificate.title")}</h3>
          <p className="pc-note">{t("doctorCertificate.previewOnly")}</p>
        </div>
        <Button data-testid="doctor-certificate-open" aria-expanded={open} aria-controls={`${id}-options`} onClick={toggle}>
          {t(open ? "doctorCertificate.close" : "doctorCertificate.open")}
        </Button>
      </div>
      <div className="doctor-certificate-options__body" id={`${id}-options`} hidden={!open}>
        {open && <>
          <div>
            <div role="search" aria-label={t("doctorCertificate.title")} className="doctor-certificate-options__search">
              <label className="pc-field">
                <span className="pc-field__label">{t("doctorCertificate.search")}</span>
                <input type="search" data-testid="doctor-certificate-search" autoComplete="off" maxLength={90}
                  value={query} onChange={(event) => setQuery(event.target.value)}
                  onKeyDown={(event) => {
                    if (event.key !== "Enter" || event.nativeEvent.isComposing) return;
                    event.preventDefault();
                    void load(1, query.trim());
                  }} />
              </label>
              <Button data-testid="doctor-certificate-lookup" onClick={() => void load(1, query.trim())}>
                {t("doctorCertificate.lookup")}
              </Button>
            </div>
            <div role="status" className="doctor-certificate-options__status pc-note">
              {loading ? t("certificateFormats.loading") :
                page?.items.length === 0 ? t(submittedQuery ? "certificateFormats.noMatches" : "doctorCertificate.empty") : null}
            </div>
          </div>
          {failure && <p role="alert" className="pc-note">{t(`doctorCertificate.${failure}`)}</p>}
          {!loading && page && page.items.length > 0 && (
            <ul className="doctor-certificate-options__list" aria-label={t("doctorCertificate.title")}>
              {page.items.map((item) => (
                <li key={item.name}>
                  <Button data-testid="doctor-certificate-option" aria-pressed={selected?.name === item.name}
                    aria-controls={`${id}-preview`} onClick={() => setSelected(item)}>
                    <bdi lang={item.config.language}>{item.config.title}</bdi>
                    <span>{t(`certificateFormats.language.${item.config.language}`)}</span>
                  </Button>
                </li>
              ))}
            </ul>
          )}
          {page && (page.page > 1 || page.hasNext) && (
            <nav className="doctor-certificate-options__pages" aria-label={t("doctorCertificate.pages")}>
              <Button aria-disabled={loading || page.page === 1} onClick={() => {
                if (!loading && page.page > 1) void load(page.page - 1, submittedQuery);
              }}>{t("certificateFormats.previous")}</Button>
              <span className="pc-note">{t("certificateFormats.page", { page: page.page })}</span>
              <Button data-testid="doctor-certificate-next" aria-disabled={loading || !page.hasNext} onClick={() => {
                if (!loading && page.hasNext) void load(page.page + 1, submittedQuery);
              }}>{t("certificateFormats.next")}</Button>
            </nav>
          )}
          <div id={`${id}-preview`} hidden={!template}>
            {template && (
              <section className="doctor-certificate-options__preview" data-testid="doctor-certificate-preview"
                aria-labelledby={`${id}-preview-label`}>
                <h4 id={`${id}-preview-label`} ref={previewHeading} tabIndex={-1}>{t("doctorCertificate.preview")}</h4>
                <div className="doctor-certificate-options__text" lang={template.language}>
                  <p dir="auto">{template.clinicName}</p>
                  <p dir="auto"><strong>{template.heading}</strong></p>
                  <p dir="auto">{template.statement}</p>
                </div>
              </section>
            )}
          </div>
        </>}
      </div>
    </section>
  );
}
