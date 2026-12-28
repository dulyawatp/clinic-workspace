import { useEffect, useId, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router-dom";
import { ROUTES } from "../../app/routes";
import { fromWire } from "../../domain/errors";
import {
  type NativeDirectorySearchResult,
  searchNativeDirectory,
} from "../../transport/native/directory";
import { Button } from "../../ui/Button";
import { PageHeader } from "../../ui/PageHeader";
import { StatePanel } from "../../ui/StatePanel";

// Native directory contract bounds, including zero-based pages 0–49.
const MAX_NAME_LENGTH = 80;
const MAX_CONTACT_LENGTH = 140;
const LAST_PAGE = 49;
type Request = { query: string; page: number };
type Outcome =
  | NativeDirectorySearchResult
  | "denied"
  | "expired"
  | "rate-limited"
  | "unavailable";

export function NativeSearchContent({
  allowContactSearch,
}: {
  allowContactSearch: boolean;
}) {
  const { t } = useTranslation();
  const [text, setText] = useState("");
  const [request, setRequest] = useState<Request | null>(null);
  const [result, setResult] = useState<{
    request: Request;
    outcome: Outcome;
  } | null>(null);
  const composing = useRef(false);
  const inputRef = useRef<HTMLInputElement>(null);
  const resultRef = useRef<HTMLElement>(null);
  const inputId = useId();
  const hintId = useId();
  const titleId = useId();
  const query = text.trim();
  const maxQueryLength = allowContactSearch
    ? MAX_CONTACT_LENGTH
    : MAX_NAME_LENGTH;
  const valid =
    query.length > 0 &&
    query.length <= maxQueryLength &&
    !Array.from(query).some((character) => {
      const code = character.charCodeAt(0);
      return code < 32 || code === 127;
    });
  const outcome = result?.request === request ? result.outcome : null;

  // RequireSession keys this subtree by authGeneration. Unmount and every new
  // search/page abort the previous read; neither the query nor rows are cached.
  useEffect(() => {
    if (!request) return;
    const controller = new AbortController();
    const finish = (outcome: Outcome) => {
      if (!controller.signal.aborted) setResult({ request, outcome });
    };
    void searchNativeDirectory(
      request.query,
      request.page,
      controller.signal,
    ).then(finish, (error: unknown) => {
      const code =
        error && typeof error === "object" && "code" in error
          ? fromWire(error.code)
          : "UNKNOWN";
      finish(
        code === "FORBIDDEN"
          ? "denied"
          : code === "AUTH_EXPIRED"
            ? "expired"
            : code === "RATE_LIMITED"
              ? "rate-limited"
              : "unavailable",
      );
    });
    return () => controller.abort();
  }, [request]);

  useEffect(() => {
    if (outcome) resultRef.current?.focus();
  }, [outcome]);

  function load(next: Request | null) {
    setResult(null);
    setRequest(next);
  }

  const page = request?.page ?? 0;
  const data = outcome && typeof outcome === "object" ? outcome : null;
  const hasNext = !!data?.has_more && page < LAST_PAGE;

  return (
    <>
      <PageHeader title={t("surface.APP-03")} />
      <div className="shell-page-body">
        <section className="search-card" aria-labelledby={titleId}>
          <h2 id={titleId}>{t("surface.PAT-01")}</h2>
          <search aria-label={t("search.globalLabel")}>
            <form
              className="search-toolbar"
              onSubmit={(event) => {
                event.preventDefault();
                if (valid && !composing.current) load({ query, page: 0 });
              }}
            >
              <div className="search-field">
                <label htmlFor={inputId}>
                  {t(
                    allowContactSearch
                      ? "patients.searchLabel"
                      : "liveAppointments.patientName",
                  )}
                </label>
                <input
                  ref={inputRef}
                  id={inputId}
                  type="search"
                  autoComplete="off"
                  spellCheck={false}
                  maxLength={maxQueryLength}
                  value={text}
                  placeholder={
                    allowContactSearch
                      ? t("patientContacts.searchPlaceholder")
                      : undefined
                  }
                  aria-describedby={allowContactSearch ? hintId : undefined}
                  onChange={(event) => {
                    setText(event.target.value);
                    load(null);
                  }}
                  onCompositionStart={() => {
                    composing.current = true;
                    load(null);
                  }}
                  onCompositionEnd={() => {
                    composing.current = false;
                  }}
                />
              </div>
              <Button type="submit" disabled={!valid}>
                {t("action.search")}
              </Button>
              {text !== "" && (
                <Button
                  variant="secondary"
                  onClick={() => {
                    setText("");
                    load(null);
                    inputRef.current?.focus();
                  }}
                >
                  {t("search.clear")}
                </Button>
              )}
            </form>
          </search>
          {allowContactSearch && (
            <p id={hintId} className="search-hint">
              {t("patientContacts.searchHint")}
            </p>
          )}
          {request && !outcome && (
            <StatePanel kind="loading" title={t("common.loading")} />
          )}
          {outcome && (
            <section
              ref={resultRef}
              tabIndex={-1}
              aria-label={t("search.results")}
              className="native-search-results"
            >
              {outcome === "denied" && (
                <StatePanel
                  kind="permission-denied"
                  title={t("state.denied.title")}
                />
              )}
              {outcome === "expired" && (
                <StatePanel kind="error" title={t("errors.AUTH_EXPIRED")} />
              )}
              {outcome === "rate-limited" && (
                <StatePanel kind="error" title={t("errors.RATE_LIMITED")} />
              )}
              {outcome === "unavailable" && (
                <StatePanel kind="error" title={t("search.liveUnavailable")} />
              )}
              {data &&
                (data.items.length ? (
                  // biome-ignore lint/a11y/noRedundantRoles: Safari drops list semantics when list-style is none.
                  <ul className="native-search-results-list" role="list">
                    {data.items.map((patient) => (
                      <li key={patient.workspace_patient_id}>
                        <Link to={ROUTES.patient(patient.workspace_patient_id)}>
                          {patient.display_name}
                        </Link>
                      </li>
                    ))}
                  </ul>
                ) : (
                  <StatePanel kind="empty" title={t("linkedRx.noMatches")} />
                ))}
            </section>
          )}
          {request && (page > 0 || hasNext) && (
            <nav
              className="search-pagination"
              aria-label={t("search.pagination")}
            >
              <Button
                variant="secondary"
                disabled={page === 0}
                onClick={() => load({ ...request, page: page - 1 })}
              >
                {t("button.previous")}
              </Button>
              <span role="status">
                {t("clinical.page", { page: page + 1 })}
              </span>
              <Button
                variant="secondary"
                disabled={!hasNext}
                onClick={() => load({ ...request, page: page + 1 })}
              >
                {t("action.next")}
              </Button>
            </nav>
          )}
        </section>
      </div>
    </>
  );
}
