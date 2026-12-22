import { useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Button, Card } from "../../design/components";
import { listCertificateQueue, openCertificatePdf } from "../../transport/native/certificate-queue";
import "./certificate-queue.css";

type ListResult = Awaited<ReturnType<typeof listCertificateQueue>>;
type PdfResult = Awaited<ReturnType<typeof openCertificatePdf>>;
type ListPage = Extract<ListResult, { kind: "ready" }>["value"];
type ListFailure = Exclude<ListResult["kind"], "ready">;
type PdfFailure = Exclude<PdfResult["kind"], "ready">;
type Filters = { query: string; date: string };
type Preview = { certificate: string } & (
  { kind: "loading" } | { kind: "ready"; url: string } | { kind: PdfFailure }
);
const emptyFilters: Filters = { query: "", date: "" };

export function CertificateQueue() {
  const { t } = useTranslation();
  const id = useId();
  const listing = useRef<AbortController | null>(null);
  const opening = useRef<AbortController | null>(null);
  const objectUrl = useRef<string | null>(null);
  const trigger = useRef<HTMLButtonElement | null>(null);
  const previewHeading = useRef<HTMLHeadingElement | null>(null);
  const [expanded, setExpanded] = useState(false);
  const [filters, setFilters] = useState(emptyFilters);
  const [submitted, setSubmitted] = useState(emptyFilters);
  const [page, setPage] = useState<ListPage | null>(null);
  const [loading, setLoading] = useState(false);
  const [badQuery, setBadQuery] = useState(false);
  const [failure, setFailure] = useState<ListFailure | null>(null);
  const [preview, setPreview] = useState<Preview | null>(null);

  useLayoutEffect(() => () => {
    listing.current?.abort();
    opening.current?.abort();
    if (objectUrl.current) URL.revokeObjectURL(objectUrl.current);
  }, []);

  const previewCertificate = preview?.certificate;
  const pdfReady = preview?.kind === "ready";
  useEffect(() => {
    if (previewCertificate) {
      previewHeading.current?.focus();
      previewHeading.current?.scrollIntoView?.({ block: "center" });
    }
  }, [previewCertificate]);
  useEffect(() => {
    if (pdfReady && document.activeElement === previewHeading.current) {
      previewHeading.current?.scrollIntoView?.({ block: "center" });
    }
  }, [pdfReady]);

  function closePreview(restoreFocus = false) {
    opening.current?.abort();
    opening.current = null;
    if (objectUrl.current) URL.revokeObjectURL(objectUrl.current);
    objectUrl.current = null;
    setPreview(null);
    if (restoreFocus && trigger.current?.isConnected) trigger.current.focus();
    trigger.current = null;
  }

  async function load(nextPage: number, nextFilters: Filters) {
    closePreview();
    listing.current?.abort();
    const request = new AbortController();
    listing.current = request;
    setLoading(true);
    setBadQuery(false);
    setFailure(null);
    setSubmitted(nextFilters);
    const result = await listCertificateQueue(nextPage, nextFilters.query, nextFilters.date, request.signal)
      .catch(() => ({ kind: "unavailable" } as const));
    if (request.signal.aborted || listing.current !== request) return;
    listing.current = null;
    setLoading(false);
    if (result.kind === "ready" && result.value.page === nextPage) setPage(result.value);
    else {
      setPage(null);
      setFailure(result.kind === "ready" ? "invalid" : result.kind);
    }
  }

  function toggle() {
    setExpanded(!expanded);
    if (!expanded) {
      void load(1, emptyFilters);
      return;
    }
    listing.current?.abort();
    listing.current = null;
    closePreview();
    setPage(null);
    setFilters(emptyFilters);
  }

  function search() {
    const query = filters.query.trim().toLowerCase();
    if (!/^[0-9a-f]{0,32}$/u.test(query)) {
      setBadQuery(true);
      return;
    }
    void load(1, { query, date: filters.date });
  }

  async function openPdf(certificate: string, button: HTMLButtonElement) {
    if (preview?.certificate === certificate && (preview.kind === "loading" || preview.kind === "ready")) {
      previewHeading.current?.focus();
      return;
    }
    closePreview();
    trigger.current = button;
    const request = new AbortController();
    opening.current = request;
    setPreview({ kind: "loading", certificate });
    const result = await openCertificatePdf(certificate, request.signal)
      .catch(() => ({ kind: "unavailable" } as const));
    if (request.signal.aborted || opening.current !== request) return;
    opening.current = null;
    if (result.kind !== "ready") {
      setPreview({ kind: result.kind, certificate });
      return;
    }
    try {
      // Transport validates the PDF before it returns ready. No server URL enters the viewer.
      const url = URL.createObjectURL(result.value);
      objectUrl.current = url;
      setPreview({ kind: "ready", certificate, url });
    } catch {
      setPreview({ kind: "unavailable", certificate });
    }
  }

  return (
    <Card className={`certificate-queue${expanded ? " certificate-queue--expanded" : ""}`} flush
      title={t("certificateQueue.title")} hint={t("certificateQueue.hint")} actions={
        <Button data-testid="certificate-queue-open" aria-expanded={expanded} aria-controls={`${id}-queue`} onClick={toggle}>
          {t(expanded ? "certificateQueue.collapse" : "certificateQueue.expand")}
        </Button>
      }>
      <div id={`${id}-queue`} className="certificate-queue__body" hidden={!expanded}>
        {expanded && <>
          <form className="certificate-queue__search" role="search" aria-label={t("certificateQueue.title")}
            onSubmit={(event) => { event.preventDefault(); search(); }}>
            <label className="pc-field">
              <span className="pc-field__label">{t("certificateQueue.reference")}</span>
              <input type="search" data-testid="certificate-queue-query" value={filters.query} maxLength={32}
                autoComplete="off" spellCheck={false} aria-invalid={badQuery}
                aria-describedby={badQuery ? `${id}-bad-query` : undefined} onChange={(event) => {
                  setFilters({ ...filters, query: event.target.value });
                  setBadQuery(false);
                }} />
            </label>
            <label className="pc-field">
              <span className="pc-field__label">{t("certificateQueue.releaseDate")}</span>
              <input type="date" data-testid="certificate-queue-date" value={filters.date} max="9999-12-31"
                onChange={(event) => setFilters({ ...filters, date: event.target.value })} />
            </label>
            <Button type="submit" data-testid="certificate-queue-search">{t("certificateQueue.search")}</Button>
          </form>
          {badQuery && <p className="pc-error" id={`${id}-bad-query`} role="alert">{t("certificateQueue.badQuery")}</p>}
          <p className="pc-note certificate-queue__status" role="status">
            {loading ? t("certificateQueue.loading") : page?.items.length === 0 ?
              t(submitted.query || submitted.date ? "certificateQueue.noMatches" : "certificateQueue.empty") : null}
          </p>
          {failure === "narrow" ? (
            <p className="certificate-queue__narrow" role="status" data-testid="certificate-queue-narrow">
              {t("certificateQueue.narrow")}
            </p>
          ) : failure && <p className="pc-error" role="alert">{t(`certificateQueue.${failure}`)}</p>}
          {!loading && page && page.items.length > 0 && (
            <ul className="certificate-queue__list" aria-label={t("certificateQueue.title")}>
              {page.items.map(({ certificate, releasedAt }) => (
                <li key={certificate}>
                  <div className="certificate-queue__row-details">
                    <bdi>{certificate}</bdi>
                    <p className="pc-note">{t("certificateQueue.released")}: <time dateTime={releasedAt.replace(" ", "T")}>
                      {releasedAt.slice(0, 10).split("-").reverse().join("/")} {releasedAt.slice(11, 16)}
                    </time></p>
                  </div>
                  <Button data-testid="certificate-queue-item"
                    aria-label={`${t("certificateQueue.openPdf")}: ${certificate}`}
                    aria-expanded={preview?.certificate === certificate}
                    aria-controls={`${id}-preview`} onClick={(event) => void openPdf(certificate, event.currentTarget)}>
                    {t("certificateQueue.openPdf")}
                  </Button>
                </li>
              ))}
            </ul>
          )}
          {page && (page.page > 1 || page.hasNext) && (
            <nav className="certificate-queue__pages" aria-label={t("certificateQueue.pages")}>
              <Button aria-disabled={loading || page.page === 1}
                onClick={() => { if (!loading && page.page > 1) void load(page.page - 1, submitted); }}>
                {t("certificateFormats.previous")}
              </Button>
              <span className="pc-note">{t("certificateFormats.page", { page: page.page })}</span>
              <Button data-testid="certificate-queue-next" aria-disabled={loading || !page.hasNext}
                onClick={() => { if (!loading && page.hasNext) void load(page.page + 1, submitted); }}>
                {t("certificateFormats.next")}
              </Button>
            </nav>
          )}
          <div id={`${id}-preview`} hidden={!preview}>
            {preview && (
              <section className="certificate-queue__preview" data-testid="certificate-queue-preview"
                aria-labelledby={`${id}-preview-title`} onKeyDown={(event) => {
                  if (event.key === "Escape") closePreview(true);
                }}>
                <div className="certificate-queue__preview-head">
                  <div>
                    <h3 id={`${id}-preview-title`} ref={previewHeading} tabIndex={-1}>{t("certificateQueue.preview")}</h3>
                    <bdi className="pc-note">{preview.certificate}</bdi>
                  </div>
                  <div className="certificate-queue__preview-actions">
                    <Button data-testid="certificate-queue-close" onClick={() => closePreview(true)}>{t("action.close")}</Button>
                    {preview.kind === "ready" && (
                      <a className="pc-button pc-button--primary" href={preview.url} target="_blank" rel="noopener noreferrer">
                        {t("certificateQueue.print")}
                      </a>
                    )}
                  </div>
                </div>
                {preview.kind === "ready" ? (
                  <>
                    <p className="pc-note">{t("certificateQueue.printHint")}</p>
                    {navigator.pdfViewerEnabled === true && (
                      <iframe src={preview.url} title={t("certificateQueue.preview")} referrerPolicy="no-referrer" />
                    )}
                  </>
                ) : preview.kind === "loading" ? (
                  <p className="pc-note" role="status">{t("certificateQueue.openingPdf")}</p>
                ) : (
                  <p className="pc-error" role="alert">{t(preview.kind === "unavailable" ?
                    "certificateQueue.pdfUnavailable" : `certificateQueue.${preview.kind}`)}</p>
                )}
              </section>
            )}
          </div>
        </>}
      </div>
    </Card>
  );
}
