import { useEffect, useId, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link, useNavigate } from "react-router-dom";
import { RequireSession } from "../../app/guards";
import { ROUTES } from "../../app/routes";
import {
  type PatientRegistrationScope,
  useSession,
} from "../../app/SessionProvider";
import { Badge } from "../../design/components";
import { getCapability } from "../../domain/capability";
import { type AppError, fromWire, toI18nKey } from "../../domain/errors";
import {
  type NativeDirectorySearchResult,
  searchNativeDirectory,
} from "../../transport/native/directory";
import { nativeTransportEnabled } from "../../transport/native/flag";
import { captureClinicRequestContext } from "../../transport/native/frappe";
import { fetchNativePatientDetailBody } from "../../transport/native/patient";
import { Button } from "../../ui/Button";
import { PageHeader } from "../../ui/PageHeader";
import { StatePanel } from "../../ui/StatePanel";
import { WriteGate } from "../../ui/WriteGate";
import { useCapabilities } from "../shell/CapabilityProvider";
import { useEncounterDraft } from "./EncounterDraft";
import { registrationStatusLabel } from "./LivePatientRegistrationFlow";
import {
  isSavedPatientRow,
  LivePatientRegistrationNotice,
} from "./LivePatientRegistrationNotice";
import { type LivePatient, useLivePatients } from "./live-directory";
import { PatientRow } from "./PatientRow";
import { PatientWriteForm } from "./PatientWriteForm";
import { PATIENTS_PAGE_SIZE, usePatients } from "./usePatients";

// Native name-search contract; UI pages are one-based, POST pages are zero-based.
const NATIVE_SEARCH_NAME_LIMIT = 80;
const NATIVE_SEARCH_CONTACT_LIMIT = 140;
const NATIVE_SEARCH_LAST_PAGE = 50;

function DirectoryRows({
  q,
  page,
  onPage,
}: {
  q: string;
  page: number;
  onPage: (page: number) => void;
}) {
  const { t } = useTranslation();
  const query = usePatients({ q, page });

  // A pending or empty page must still let the reader go back: without this,
  // page 2 of an empty/moving result set is a dead end.
  const previous =
    page > 1 ? (
      <div className="patients-pagination-row">
        <Button variant="secondary" onClick={() => onPage(page - 1)}>
          {t("button.previous")}
        </Button>
      </div>
    ) : null;

  if (query.isError)
    return (
      <StatePanel
        kind="error"
        title={t(toI18nKey(query.error))}
        onRetry={() => {
          void query.refetch();
        }}
        retryLabel={t("action.retry")}
      />
    );
  // Cached success is not confirmation for this observer: rows and totals stay
  // hidden during every revalidation, including cached query/page returns.
  if (query.isPending || query.isFetching || !query.isFetchedAfterMount)
    return (
      <>
        <StatePanel kind="loading" title={t("common.loading")} />
        {previous}
      </>
    );
  if (query.data.items.length === 0)
    return (
      <>
        <StatePanel
          kind="empty"
          title={t("search.noResults")}
          detail={t("search.noResultsBody")}
        />
        {previous}
      </>
    );

  const pages = Math.max(1, Math.ceil(query.data.total / PATIENTS_PAGE_SIZE));
  return (
    <>
      <div className="patients-table-wrap">
        <table className="patients-table">
          <caption className="shell-sr-only">{t("surface.PAT-01")}</caption>
          <thead>
            <tr>
              <th id="directory-name" scope="col">
                {t("search.patientName")}
              </th>
              <th id="directory-id" scope="col">
                {t("search.patientId")}
              </th>
              <th id="directory-phone" scope="col">
                {t("search.phone")}
              </th>
              <th id="directory-last-visit" scope="col">
                {t("search.lastVisit")}
              </th>
            </tr>
          </thead>
          <tbody>
            {query.data.items.map((patient) => (
              <PatientRow key={patient.id} patient={patient} />
            ))}
          </tbody>
        </table>
      </div>
      <div className="patients-pagination-row">
        <p className="patients-total" role="status">
          {t("patients.total", { total: query.data.total })}
        </p>
        <nav
          className="patients-pagination"
          aria-label={t("search.pagination")}
        >
          <Button
            variant="secondary"
            disabled={page <= 1}
            onClick={() => onPage(page - 1)}
          >
            {t("button.previous")}
          </Button>
          <span>{t("search.pageOf", { page, total: pages })}</span>
          <Button
            variant="secondary"
            disabled={page >= pages}
            onClick={() => onPage(page + 1)}
          >
            {t("action.next")}
          </Button>
        </nav>
      </div>
    </>
  );
}

function LiveDirectoryRows({
  q,
  page,
  onPage,
  onDraft,
  registration,
  useNativeNameSearch,
}: {
  q: string;
  page: number;
  onPage: (page: number) => void;
  onDraft?: (patient: {
    display_name: string;
    workspace_patient_id: string;
  }) => void;
  registration?: PatientRegistrationScope;
  useNativeNameSearch: boolean;
}) {
  const { t } = useTranslation();
  const { refresh } = useSession();
  const query = useLivePatients();
  const nativeName = useNativeNameSearch ? q.trim() : "";
  const [response, setResponse] = useState<{
    version: number;
    result: NativeDirectorySearchResult | AppError;
  } | null>(null);
  const [searchVersion, setSearchVersion] = useState(0);
  const searchResult =
    response?.version === searchVersion ? response.result : null;
  // Input edits (including composition) unmount these rows until settled.
  // RequireSession unmounts them on auth changes; no shared cache holds names or results.
  useEffect(() => {
    if (!nativeName) return;
    const controller = new AbortController();
    const current = captureClinicRequestContext();
    const finish = (result: NativeDirectorySearchResult | AppError) => {
      if (!controller.signal.aborted && current())
        setResponse({ version: searchVersion, result });
    };
    void searchNativeDirectory(nativeName, page - 1, controller.signal).then(
      finish,
      (error: unknown) =>
        finish(
          error && typeof error === "object" && "code" in error
            ? {
                code: fromWire(error.code),
                retryable: "retryable" in error && error.retryable === true,
              }
            : { code: "UPSTREAM_UNAVAILABLE", retryable: true },
        ),
    );
    return () => controller.abort();
  }, [nativeName, page, searchVersion]);

  const [revealed, setRevealed] = useState<LivePatient | null>(null);
  const saved = registration?.active ? registration.saved : null;
  const savedRow =
    revealed && saved && isSavedPatientRow(saved, revealed.workspace_patient_id)
      ? revealed
      : null;
  const search = q.trim().toLocaleLowerCase();
  const filtered = (query.data ?? []).filter(
    (patient) =>
      patient.display_name.toLocaleLowerCase().includes(search) ||
      patient.workspace_patient_id.toLocaleLowerCase().includes(search),
  );
  const pages = Math.max(1, Math.ceil(filtered.length / PATIENTS_PAGE_SIZE));
  useEffect(() => {
    if (!nativeName && query.isSuccess && !query.isFetching && page > pages)
      onPage(pages);
  }, [nativeName, query.isSuccess, query.isFetching, page, pages, onPage]);
  const remoteData =
    searchResult && "items" in searchResult ? searchResult : null;
  const error = nativeName
    ? searchResult && "code" in searchResult
      ? searchResult
      : null
    : query.error;
  const pending = nativeName
    ? !searchResult
    : query.isPending || query.isFetching || !query.isFetchedAfterMount;
  const currentPage = nativeName ? page : Math.min(page, pages);

  function changePage(next: number) {
    if (nativeName) {
      setResponse(null);
      setSearchVersion((version) => version + 1);
    }
    onPage(next);
  }

  const pagination = (
    <div className="patients-pagination-row" key="live-pagination">
      {!nativeName && (
        <p className="patients-total" role="status">
          {t("patients.total", { total: filtered.length })}
        </p>
      )}
      <nav className="patients-pagination" aria-label={t("search.pagination")}>
        <Button
          variant="secondary"
          disabled={currentPage <= 1}
          onClick={() => changePage(currentPage - 1)}
        >
          {t("button.previous")}
        </Button>
        <span>
          {nativeName
            ? t("clinical.page", { page: currentPage })
            : t("search.pageOf", { page: currentPage, total: pages })}
        </span>
        <Button
          variant="secondary"
          disabled={
            nativeName
              ? !remoteData?.has_more || page >= NATIVE_SEARCH_LAST_PAGE
              : currentPage >= pages
          }
          onClick={() => changePage(currentPage + 1)}
        >
          {t("action.next")}
        </Button>
      </nav>
    </div>
  );
  if (error || pending) {
    const retry =
      error?.code === "AUTH_EXPIRED"
        ? () => void refresh()
        : error?.retryable
          ? () => {
              if (nativeName) setSearchVersion((version) => version + 1);
              else void query.refetch();
            }
          : null;
    const errorTitle = error ? t(toI18nKey(error)) : null;
    return (
      <>
        {errorTitle === null ? (
          <StatePanel kind="loading" title={t("common.loading")} />
        ) : retry ? (
          <StatePanel
            kind="error"
            title={errorTitle}
            onRetry={retry}
            retryLabel={t("action.retry")}
          />
        ) : (
          <StatePanel kind="error" title={errorTitle} />
        )}
        {nativeName && page > 1 ? pagination : null}
      </>
    );
  }
  const pageItems = nativeName
    ? remoteData?.items ?? []
    : filtered.slice(
        (currentPage - 1) * PATIENTS_PAGE_SIZE,
        currentPage * PATIENTS_PAGE_SIZE,
      );
  const items =
    savedRow &&
    !pageItems.some(
      (row) => row.workspace_patient_id === savedRow.workspace_patient_id,
    )
      ? [savedRow, ...pageItems]
      : pageItems;
  return (
    <>
      {saved && (
        <LivePatientRegistrationNotice
          saved={saved}
          visiblePatientIds={items.map((row) => row.workspace_patient_id)}
          reveal={async (id) => {
            if (!registration?.active) return null;
            const current = captureClinicRequestContext();
            const row = await fetchNativePatientDetailBody(
              id,
              new AbortController().signal,
            );
            if (
              !registration.active ||
              !current() ||
              !row ||
              typeof row !== "object" ||
              !("workspace_patient_id" in row) ||
              row.workspace_patient_id !== id ||
              !("display_name" in row) ||
              typeof row.display_name !== "string" ||
              !row.display_name.trim()
            )
              return null;
            return { workspace_patient_id: id, display_name: row.display_name };
          }}
          onRevealPatient={(row) => {
            if (registration?.active) setRevealed(row);
          }}
        />
      )}
      {items.length === 0 ? (
        <StatePanel
          kind="empty"
          title={t(search ? "patients.liveNoMatches" : "patients.liveEmpty")}
        />
      ) : (
        <div className="patients-table-wrap">
          <table className="patients-table">
            <caption className="shell-sr-only">{t("surface.PAT-01")}</caption>
            <thead>
              <tr>
                <th id="directory-name" scope="col">
                  {t("search.patientName")}
                </th>
                <th id="directory-reference" scope="col">
                  {t("patients.workspaceReference")}
                </th>
                {onDraft && <th scope="col">{t("encounterDraft.actions")}</th>}
              </tr>
            </thead>
            <tbody>
              {items.map((patient) => (
                <tr className="patients-row" key={patient.workspace_patient_id}>
                  <td
                    headers="directory-name"
                    data-label={t("search.patientName")}
                    className="patients-name"
                  >
                    <div>
                      <span className="patients-name-text">
                        {patient.display_name}
                      </span>
                      {isSavedPatientRow(
                        saved ?? undefined,
                        patient.workspace_patient_id,
                      ) && (
                        <Badge tone="success">
                          {t("patientCreate.createdNative")}
                        </Badge>
                      )}
                      <Link
                        className="patients-open"
                        to={ROUTES.patient(patient.workspace_patient_id)}
                        aria-label={`${t("action.openRecord")} · ${patient.display_name} · ${patient.workspace_patient_id}`}
                      >
                        {t("action.openRecord")}
                      </Link>
                    </div>
                  </td>
                  <td
                    headers="directory-reference"
                    data-label={t("patients.workspaceReference")}
                    className="patients-id"
                  >
                    {patient.workspace_patient_id}
                  </td>
                  {onDraft && (
                    <td data-label={t("encounterDraft.actions")}>
                      <Button
                        variant="secondary"
                        onClick={() => onDraft(patient)}
                        aria-label={t("encounterDraft.select", {
                          name: patient.display_name,
                          reference: patient.workspace_patient_id,
                        })}
                      >
                        {t("encounterDraft.title")}
                      </Button>
                    </td>
                  )}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {pagination}
    </>
  );
}

function DirectoryContent() {
  const { i18n, t } = useTranslation();
  const { caps } = useCapabilities();
  const { session, authGeneration, patientRegistration } = useSession();
  const navigate = useNavigate();
  const live = session?.mode === "live";
  const native = nativeTransportEnabled();
  const nativeLive = native && live;
  const useNativeNameSearch =
    nativeLive &&
    session.user.roles.length === 1 &&
    session.user.roles[0] === "REC";
  const useNativeContactSearch = useNativeNameSearch && session.patientContacts === true;
  const strictRegistration =
    nativeLive && patientRegistration?.active
      ? patientRegistration
      : undefined;
  const canRegister =
    strictRegistration !== undefined &&
    getCapability(caps, "write.patient.register") === "enabled";
  const canRecover =
    strictRegistration !== undefined &&
    strictRegistration.recovery.operationKey !== null;
  const thai = i18n.resolvedLanguage?.startsWith("th");
  const [text, setText] = useState("");
  const [settledText, setSettledText] = useState<string | null>("");
  const [page, setPage] = useState(1);
  const [composing, setComposing] = useState(false);
  const inputRef = useRef<HTMLInputElement>(null);
  const inputId = useId();
  const hintId = useId();
  const canDraft =
    !native &&
    live &&
    session.user.roles.includes("DOC") &&
    getCapability(caps, "write.encounter.draft") === "enabled";
  const draft = useEncounterDraft(canDraft ? session?.user.id : undefined);

  useEffect(() => {
    if (composing) return;
    const timer = window.setTimeout(() => setSettledText(text), 300);
    return () => window.clearTimeout(timer);
  }, [text, composing]);

  function changeText(value: string) {
    setText(value);
    setSettledText(null);
    setPage(1);
  }

  const directoryHeader = <PageHeader title={t("surface.PAT-01")} />;

  const capability = getCapability(caps, "read.patient");
  const listingDenied =
    (live &&
      !session.user.roles.some(
        (role) => role === "DOC" || role === "REC" || role === "NUR",
      )) ||
    capability === "denied" ||
    capability === "blocked_unverified";
  if (listingDenied || capability === "error_upstream")
    return (
      <>
        {nativeLive && directoryHeader}
        <div className="shell-page-body">
          {listingDenied ? (
            <StatePanel
              kind="permission-denied"
              title={t("state.denied.title")}
              detail={t("state.denied.body", { resource: t("surface.PAT-01") })}
            />
          ) : (
            <StatePanel kind="error" title={t("errors.UPSTREAM_UNAVAILABLE")} />
          )}
        </div>
      </>
    );

  return (
    <>
      {directoryHeader}
      <div className="shell-page-body">
        <section
          className="patients-card"
          aria-labelledby="patients-directory-title"
        >
          <h2 id="patients-directory-title">{t("surface.PAT-01")}</h2>
          <form
            className="patients-toolbar"
            onSubmit={(event) => event.preventDefault()}
          >
            <div className="patients-field">
              <label htmlFor={inputId}>{t("patients.searchLabel")}</label>
              <input
                ref={inputRef}
                id={inputId}
                type="search"
                autoComplete="off"
                maxLength={
                  useNativeContactSearch
                    ? NATIVE_SEARCH_CONTACT_LIMIT
                    : useNativeNameSearch
                      ? NATIVE_SEARCH_NAME_LIMIT
                      : undefined
                }
                spellCheck={useNativeNameSearch ? false : undefined}
                value={text}
                placeholder={t(
                  useNativeContactSearch
                    ? "patientContacts.searchPlaceholder"
                    : useNativeNameSearch
                      ? "liveAppointments.patientName"
                      : live
                        ? "patients.liveSearchPlaceholder"
                        : "search.globalPlaceholder",
                )}
                aria-describedby={hintId}
                onChange={(event) => changeText(event.target.value)}
                onCompositionStart={() => {
                  setComposing(true);
                  setSettledText(null);
                }}
                onCompositionEnd={() => setComposing(false)}
              />
            </div>
            {text !== "" && (
              <Button
                variant="secondary"
                onClick={() => {
                  changeText("");
                  inputRef.current?.focus();
                }}
              >
                {t("search.clear")}
              </Button>
            )}
            {!live && (
              <WriteGate
                capability="write.patient.create"
                reason={t("patients.registerBlocked")}
              >
                <Button onClick={() => navigate(ROUTES.patientNew)}>
                  {t("action.register")}
                </Button>
              </WriteGate>
            )}
            {(canRegister || canRecover) && (
              <Link
                className="pc-button pc-button--primary"
                to={ROUTES.patientNew}
              >
                {canRecover
                  ? registrationStatusLabel(thai)
                  : thai
                    ? "เพิ่มผู้ป่วย"
                    : "Add patient"}
              </Link>
            )}
          </form>
          <p id={hintId} className="patients-hint">
            {useNativeContactSearch ? t("patientContacts.searchHint") : useNativeNameSearch
              ? thai
                ? "ค้นหาด้วยชื่อผู้ป่วย"
                : "Search by patient name."
               : canRegister
                ? thai
                  ? "ค้นหาด้วยชื่อหรือรหัสอ้างอิงพื้นที่ทำงาน"
                  : "Search by name or workspace reference."
                : t(live ? "patients.liveSearchHint" : "patients.searchHint")}
          </p>
          {!canRegister &&
            !canRecover &&
            live &&
            nativeTransportEnabled() &&
            getCapability(caps, "write.patient.create") === "enabled" && (
              <PatientWriteForm />
            )}
          {canDraft && draft.panel}
          {settledText !== null && !composing ? (
            live ? (
              <LiveDirectoryRows
                key={strictRegistration ? authGeneration : undefined}
                q={settledText}
                page={page}
                onPage={setPage}
                onDraft={canDraft ? draft.select : undefined}
                 registration={strictRegistration}
                 useNativeNameSearch={useNativeNameSearch}
              />
            ) : (
              <DirectoryRows
                key={`${settledText}#${page}`}
                q={settledText}
                page={page}
                onPage={setPage}
              />
            )
          ) : (
            <StatePanel kind="loading" title={t("common.loading")} />
          )}
        </section>
      </div>
    </>
  );
}

export function PatientDirectoryPage() {
  return (
    <RequireSession>
      <DirectoryContent />
    </RequireSession>
  );
}
