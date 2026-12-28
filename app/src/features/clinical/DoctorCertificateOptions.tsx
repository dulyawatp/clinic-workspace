import { useCallback, useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { useVisitAttachmentNavigation } from "../../app/visit-attachment-navigation";
import { Button } from "../../design/components";
import { certificateLayoutPrefix } from "../../transport/native/certificate-formats";
import { issueDoctorCertificate, previewDoctorCertificate } from "../../transport/native/doctor-certificate-issue";
import { type DoctorCertificateOption, listDoctorCertificateOptions } from "../../transport/native/doctor-certificates";
import "./doctor-certificate-options.css";

type Props = { appointment: string; encounter: string; encounterModified?: string };
type Outcome = Awaited<ReturnType<typeof listDoctorCertificateOptions>>;
type Page = Extract<Outcome, { kind: "ready" }>["value"];
type IssuePayload = Parameters<typeof issueDoctorCertificate>[0];
type IssueResult = Awaited<ReturnType<typeof issueDoctorCertificate>>;
type IssueFailure = Exclude<IssueResult["kind"], "ready">;
type PreviewFailure = Exclude<Awaited<ReturnType<typeof previewDoctorCertificate>>["kind"], "ready"> | "revisionMismatch";
type Review = { payload: IssuePayload; url?: string };
const emptyDetails = { license: "", opinion: "", leaveFrom: "", leaveTo: "" };
const optionKey = (item: DoctorCertificateOption) => JSON.stringify(["kind" in item ? item.kind : "legacy", item.name]);

function isIsoDate(value: string) {
  if (!/^[0-9]{4}-[0-9]{2}-[0-9]{2}$/u.test(value) || value.startsWith("0000")) return false;
  const date = new Date(`${value}T00:00:00Z`);
  return !Number.isNaN(date.getTime()) && date.toISOString().slice(0, 10) === value;
}

export function DoctorCertificateOptions(props: Props) {
  return <CertificateOptionsPanel key={JSON.stringify([props.appointment, props.encounter])} {...props} />;
}

function CertificateOptionsPanel({ appointment, encounter, encounterModified }: Props) {
  const { t } = useTranslation();
  const id = useId();
  const request = useRef<AbortController | null>(null);
  const previewRequest = useRef<AbortController | null>(null);
  const previewUrl = useRef<string | null>(null);
  const lastEncounterModified = useRef(encounterModified);
  const issueRequest = useRef<AbortController | null>(null);
  const previewHeading = useRef<HTMLHeadingElement>(null);
  const issueHeading = useRef<HTMLHeadingElement>(null);
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [submittedQuery, setSubmittedQuery] = useState("");
  const [page, setPage] = useState<Page | null>(null);
  const [selected, setSelected] = useState<DoctorCertificateOption | null>(null);
  const [loading, setLoading] = useState(false);
  const [failure, setFailure] = useState<Exclude<Outcome["kind"], "ready"> | null>(null);
  const [details, setDetails] = useState(emptyDetails);
  const [review, setReview] = useState<Review | null>(null);
  const [previewing, setPreviewing] = useState(false);
  const [previewFailure, setPreviewFailure] = useState<PreviewFailure | null>(null);
  const [issuing, setIssuing] = useState(false);
  const [issued, setIssued] = useState("");
  const [issueFailure, setIssueFailure] = useState<IssueFailure | null>(null);
  const [detailsError, setDetailsError] = useState<"dates" | "text" | null>(null);
  const frozen = Boolean(issued) || issueFailure === "uncertain" || issueFailure === "conflict";
  const reviewLocked = Boolean(review) || issuing;
  useVisitAttachmentNavigation(false, issuing);

  const clearReview = useCallback(() => {
    previewRequest.current?.abort();
    previewRequest.current = null;
    if (previewUrl.current) URL.revokeObjectURL(previewUrl.current);
    previewUrl.current = null;
    setPreviewing(false);
    setReview(null);
    setPreviewFailure(null);
  }, []);

  useEffect(() => () => {
    request.current?.abort();
    previewRequest.current?.abort();
    if (previewUrl.current) URL.revokeObjectURL(previewUrl.current);
    issueRequest.current?.abort();
  }, []);
  useLayoutEffect(() => {
    if (lastEncounterModified.current === encounterModified) return;
    lastEncounterModified.current = encounterModified;
    if (!previewRequest.current && !previewUrl.current) {
      setPreviewFailure((failure) => failure === "revisionMismatch" ? null : failure);
      return;
    }
    clearReview();
    setPreviewFailure("conflict");
  }, [encounterModified, clearReview]);
  useEffect(() => {
    if (selected && !review && !frozen) previewHeading.current?.focus();
  }, [selected, review, frozen]);
  useEffect(() => {
    if (review || frozen || issueFailure) issueHeading.current?.focus();
  }, [review, frozen, issueFailure]);

  function choose(item: DoctorCertificateOption | null) {
    clearReview();
    setSelected(item);
    setDetails(emptyDetails);
    setDetailsError(null);
    if (!frozen) setIssueFailure(null);
  }

  function updateDetails(key: keyof typeof emptyDetails, value: string) {
    clearReview();
    setDetails((previous) => ({ ...previous, [key]: value }));
    setDetailsError(null);
    setIssueFailure(null);
  }

  async function load(nextPage: number, nextQuery: string) {
    if (reviewLocked) return;
    request.current?.abort();
    const active = new AbortController();
    request.current = active;
    setLoading(true);
    setFailure(null);
    choose(null);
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
    if (reviewLocked) return;
    setOpen(!open);
    if (!open) {
      void load(1, "");
    } else {
      request.current?.abort();
      request.current = null;
      setPage(null);
      choose(null);
      setQuery("");
    }
  }

  async function startReview() {
    if (!selected || frozen || reviewLocked || previewRequest.current) return;
    const { license, opinion, leaveFrom, leaveTo } = details;
    const isLayout = "kind" in selected;
    const hasDates = isLayout ? Boolean(leaveFrom || leaveTo) : selected.config.kind === "leave";
    if (license.length > 80 || opinion.length > 500 || /[\r\n\u2028\u2029]/u.test(`${license}${opinion}`)) {
      setDetailsError("text");
      return;
    }
    if (hasDates && (!isIsoDate(leaveFrom) || !isIsoDate(leaveTo) || leaveFrom > leaveTo)) {
      setDetailsError("dates");
      return;
    }
    setIssueFailure(null);
    const inputs = {
      appointment, encounter, format: selected.name,
      license: license.trim(), opinion: opinion.trim(), leaveFrom: hasDates ? leaveFrom : "", leaveTo: hasDates ? leaveTo : "",
    };
    if (!isLayout) {
      setReview({ payload: { ...inputs, config: selected.config } });
      return;
    }
    setPreviewFailure(null);
    const payload = { ...inputs, kind: selected.kind, modified: selected.modified };
    const active = new AbortController();
    previewRequest.current = active;
    setPreviewing(true);
    const result = await previewDoctorCertificate(payload, active.signal)
      .catch(() => ({ kind: "unavailable" } as const));
    if (active.signal.aborted || previewRequest.current !== active) return;
    previewRequest.current = null;
    setPreviewing(false);
    if (result.kind !== "ready") {
      setPreviewFailure(result.kind);
      return;
    }
    if (encounterModified !== undefined && result.encounterModified !== encounterModified) {
      setPreviewFailure("revisionMismatch");
      return;
    }
    try {
      const url = URL.createObjectURL(result.pdf);
      previewUrl.current = url;
      setReview({ url, payload: { ...payload, encounterModified: result.encounterModified, reviewToken: result.reviewToken } });
    } catch {
      setPreviewFailure("unavailable");
    }
  }

  async function confirmIssue() {
    if (!review || frozen || issueRequest.current) return;
    const active = new AbortController();
    issueRequest.current = active;
    setIssuing(true);
    const { payload } = review;
    const result = await issueDoctorCertificate(payload, active.signal).catch(() => ({ kind: "uncertain" } as const));
    if (active.signal.aborted || issueRequest.current !== active) return;
    issueRequest.current = null;
    setIssuing(false);
    clearReview();
    if (result.kind !== "ready") {
      if (result.kind === "conflict" && "kind" in payload) setPreviewFailure("conflict");
      else setIssueFailure(result.kind);
    } else {
      const receipt = result.value;
      if (receipt.appointment !== appointment || receipt.encounter !== encounter ||
          receipt.format !== payload.format || receipt.issued !== true || !receipt.certificate.trim()) {
        setIssueFailure("uncertain");
      } else {
        setIssued(receipt.certificate);
        setDetails(emptyDetails);
      }
    }
  }

  const template = selected && "config" in selected ? selected.config : null;
  const isLayout = selected && "kind" in selected;
  const selectedTitle = isLayout ? selected.name.slice(certificateLayoutPrefix.length) : template?.title;
  const needsReconciliation = issueFailure === "uncertain" || issueFailure === "conflict";
  const leave = template?.kind === "leave";
  const pdfTitle = t("doctorCertificate.pdfTitle");
  return (
    <section className="doctor-certificate-options visit-preview-card" aria-labelledby={`${id}-heading`}>
      <div className="doctor-certificate-options__head">
        <div>
          <h3 id={`${id}-heading`}>{t("doctorCertificate.title")}</h3>
          {!frozen && <p className="pc-note">{t("doctorCertificate.description")}</p>}
        </div>
        <Button data-testid="doctor-certificate-open" disabled={reviewLocked} aria-expanded={open}
          aria-controls={`${id}-options`} onClick={toggle}>
          {t(open ? "doctorCertificate.close" : "doctorCertificate.open")}
        </Button>
      </div>
      {issued && (
        <div className="doctor-certificate-options__outcome doctor-certificate-options__outcome--issued"
          role="status" data-testid="doctor-certificate-issued">
          <h4 ref={issueHeading} tabIndex={-1}>{t("doctorCertificate.issued")}</h4>
          <p><bdi>{issued}</bdi></p>
          <p className="pc-note">{t("doctorCertificate.queued")}</p>
        </div>
      )}
      {needsReconciliation && (
        <div className="doctor-certificate-options__outcome" role="alert" data-testid="doctor-certificate-uncertain">
          <h4 ref={issueHeading} tabIndex={-1}>
            {t(issueFailure === "conflict" ? "doctorCertificate.issueConflict" : "doctorCertificate.issueUncertain")}
          </h4>
          <p>{t("doctorCertificate.reconcile")}</p>
        </div>
      )}
      <div className="doctor-certificate-options__body" id={`${id}-options`} hidden={!open}>
        {open && <>
          <div hidden={reviewLocked}>
            <div role="search" aria-label={t("doctorCertificate.title")} className="doctor-certificate-options__search">
              <label className="pc-field">
                <span className="pc-field__label">{t("doctorCertificate.search")}</span>
                <input type="search" data-testid="doctor-certificate-search" autoComplete="off" maxLength={90}
                  value={query} onChange={(event) => {
                    if (previewRequest.current) clearReview();
                    setQuery(event.target.value);
                  }}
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
           {!reviewLocked && !loading && page && page.items.length > 0 && (
            <ul className="doctor-certificate-options__list" aria-label={t("doctorCertificate.title")}>
              {page.items.map((item) => {
                const config = "config" in item ? item.config : undefined;
                const active = selected !== null && optionKey(selected) === optionKey(item);
                return (
                  <li key={optionKey(item)}>
                    <Button data-testid="doctor-certificate-option" aria-pressed={active}
                      aria-controls={config ? `${id}-preview` : active && !frozen ? `${id}-details` : undefined} onClick={() => {
                        if (active) previewHeading.current?.focus();
                        else choose(item);
                      }}>
                      <bdi lang={config?.language}>{config?.title ?? item.name.slice(certificateLayoutPrefix.length)}</bdi>
                      <span className="doctor-certificate-options__option-type">
                        {t(config ? "doctorCertificate.legacyType" : "doctorCertificate.layoutType")}
                        {config && <small>{t(`certificateFormats.language.${config.language}`)}</small>}
                      </span>
                    </Button>
                  </li>
                );
              })}
            </ul>
          )}
           {!reviewLocked && page && (page.page > 1 || page.hasNext) && (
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
           {selected && !frozen && (review ? (
            <section className="doctor-certificate-options__issue" aria-labelledby={`${id}-confirm`}>
              <h4 id={`${id}-confirm`} ref={issueHeading} tabIndex={-1}>{t("doctorCertificate.confirmTitle")}</h4>
               {review.url && (
                 <div className="doctor-certificate-options__pdf">
                   <div className="doctor-certificate-options__pdf-head">
                     <p>{t("doctorCertificate.pdfHint")}</p>
                     <a className="pc-button" href={review.url} target="_blank" rel="noopener noreferrer">
                       {t("doctorCertificate.openPdf")}
                     </a>
                   </div>
                   <iframe src={`${review.url}#view=Fit`} title={pdfTitle} referrerPolicy="no-referrer" />
                 </div>
               )}
              <p>{t("doctorCertificate.confirmHint")}</p>
              <dl className="doctor-certificate-options__facts">
                 <div><dt>{t("certificateFormats.field.title")}</dt><dd><bdi lang={template?.language}>{selectedTitle}</bdi></dd></div>
                <div><dt>{t("doctorCertificate.destinationLabel")}</dt><dd>{t("doctorCertificate.destination")}</dd></div>
                 <div><dt>{t("doctorCertificate.license")}</dt><dd><bdi>{review.payload.license || t("doctorCertificate.notEntered")}</bdi></dd></div>
                 <div><dt>{t("doctorCertificate.opinion")}</dt><dd><bdi>{review.payload.opinion || t("doctorCertificate.notEntered")}</bdi></dd></div>
                 {review.payload.leaveFrom && <>
                   <div><dt>{t("doctorCertificate.leaveFrom")}</dt><dd><time dateTime={review.payload.leaveFrom}>{review.payload.leaveFrom}</time></dd></div>
                   <div><dt>{t("doctorCertificate.leaveTo")}</dt><dd><time dateTime={review.payload.leaveTo}>{review.payload.leaveTo}</time></dd></div>
                </>}
              </dl>
              <div className="doctor-certificate-options__issue-actions">
                 <Button disabled={issuing} onClick={clearReview}>{t("doctorCertificate.backToDetails")}</Button>
                <Button variant="primary" data-testid="doctor-certificate-confirm" disabled={issuing} onClick={() => void confirmIssue()}>
                  {t(issuing ? "doctorCertificate.issuing" : "doctorCertificate.confirm")}
                </Button>
              </div>
              {issuing && <p role="status" className="pc-note">{t("doctorCertificate.issuing")}</p>}
            </section>
           ) : issuing ? (
             <p role="status" className="pc-note">{t("doctorCertificate.issuing")}</p>
           ) : (
            <section className="doctor-certificate-options__issue" aria-labelledby={`${id}-details`}>
               <h4 id={`${id}-details`} ref={isLayout ? previewHeading : issueHeading} tabIndex={-1}>{t("doctorCertificate.details")}</h4>
               {isLayout && <p className="doctor-certificate-options__layout-name"><strong><bdi>{selectedTitle}</bdi></strong></p>}
              <p className="pc-note">{t("doctorCertificate.detailsHint")}</p>
              <div className="doctor-certificate-options__fields">
                <label className="pc-field">
                  <span className="pc-field__label">{t("doctorCertificate.license")}</span>
                  <input type="text" data-testid="doctor-certificate-license" maxLength={80} autoComplete="off"
                    value={details.license} onChange={(event) => updateDetails("license", event.target.value)} />
                </label>
                <label className="pc-field">
                  <span className="pc-field__label">{t("doctorCertificate.opinion")}</span>
                  <input type="text" data-testid="doctor-certificate-opinion" maxLength={500} autoComplete="off"
                    value={details.opinion} onChange={(event) => updateDetails("opinion", event.target.value)} />
                </label>
                 {(leave || isLayout) && <>
                  <label className="pc-field">
                    <span className="pc-field__label">{t("doctorCertificate.leaveFrom")}</span>
                     <input type="date" data-testid="doctor-certificate-leave-from" required={leave} value={details.leaveFrom}
                       aria-invalid={detailsError === "dates"}
                       aria-describedby={detailsError === "dates" ? `${id}-details-error` : isLayout ? `${id}-optional-dates` : undefined}
                      onChange={(event) => updateDetails("leaveFrom", event.target.value)} />
                  </label>
                  <label className="pc-field">
                    <span className="pc-field__label">{t("doctorCertificate.leaveTo")}</span>
                     <input type="date" data-testid="doctor-certificate-leave-to" required={leave} value={details.leaveTo}
                      min={details.leaveFrom || undefined}
                       aria-invalid={detailsError === "dates"}
                       aria-describedby={detailsError === "dates" ? `${id}-details-error` : isLayout ? `${id}-optional-dates` : undefined}
                      onChange={(event) => updateDetails("leaveTo", event.target.value)} />
                  </label>
                </>}
              </div>
               {isLayout && <p className="pc-note" id={`${id}-optional-dates`}>{t("doctorCertificate.optionalDates")}</p>}
              {detailsError && <p role="alert" id={`${id}-details-error`}>{t(`doctorCertificate.detailsError.${detailsError}`)}</p>}
              {issueFailure && <p role="alert">{t(`doctorCertificate.issueError.${issueFailure}`)}</p>}
               {previewFailure && <p role="alert">{t(`doctorCertificate.previewError.${previewFailure}`)}</p>}
              <div className="doctor-certificate-options__issue-actions">
                 <Button variant={isLayout ? "primary" : undefined} data-testid="doctor-certificate-review"
                   disabled={previewing} onClick={() => void startReview()}>
                   {t(isLayout ? "doctorCertificate.reviewPdf" : "doctorCertificate.review")}
                 </Button>
              </div>
               <div role="status" className="pc-note" hidden={!isLayout}>
                 {previewing ? t("doctorCertificate.previewing") : null}
               </div>
            </section>
          ))}
        </>}
      </div>
    </section>
  );
}
