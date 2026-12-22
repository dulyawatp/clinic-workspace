import { type FormEvent, useCallback, useEffect, useId, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Button, Card } from "../../design/components";
import { createNoteType, listNoteTypes } from "../../transport/native/clinical-note-types";
import "./clinical-note-types.css";

type ListResult = Awaited<ReturnType<typeof listNoteTypes>>;
type CreateError = Exclude<
  Awaited<ReturnType<typeof createNoteType>>["kind"],
  "ready" | "denied" | "expired"
>;

const MAX_NAME = 140;
const SEARCH_DELAY = 300;

export function ClinicalNoteTypes({ onFirstListSettled }: { onFirstListSettled?: () => void }) {
  const { t } = useTranslation();
  const feedbackId = useId();
  const active = useRef<{ controller: AbortController; kind: "list" | "create" } | null>(null);
  const searchTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const searchInput = useRef<HTMLInputElement>(null);
  const firstListSettled = useRef(false);
  const [list, setList] = useState<ListResult>();
  const [query, setQuery] = useState("");
  const [listQuery, setListQuery] = useState("");
  const [page, setPage] = useState(1);
  const [pending, setPending] = useState<"list" | "create" | undefined>("list");
  const [name, setName] = useState("");
  const [error, setError] = useState<CreateError>();
  const [saved, setSaved] = useState<string>();
  const needsRefresh = error === "uncertain";
  const busy = pending !== undefined;
  const data = list?.kind === "ready" ? list.value : undefined;

  const load = useCallback(async (nextPage: number, nextQuery = "", manual = false) => {
    if (active.current?.kind === "create") return;
    clearTimeout(searchTimer.current);
    active.current?.controller.abort();
    const controller = new AbortController();
    active.current = { controller, kind: "list" };
    setPending("list");
    const result = await listNoteTypes(nextPage, controller.signal, nextQuery || undefined);
    if (controller.signal.aborted) return;

    active.current = null;
    setPending(undefined);
    setList(result);
    setListQuery(nextQuery);
    if (result.kind === "ready") {
      setPage(nextPage);
      if (manual) setError(undefined);
    } else if (result.kind === "denied" || result.kind === "forbidden" || result.kind === "expired") {
      setName("");
      setSaved(undefined);
      setError((current) => current === "uncertain" ? current : undefined);
    }
    if (!firstListSettled.current) {
      firstListSettled.current = true;
      onFirstListSettled?.();
    }
  }, [onFirstListSettled]);

  useEffect(() => {
    void load(1);
    return () => {
      clearTimeout(searchTimer.current);
      active.current?.controller.abort();
      active.current = null;
    };
  }, [load]);

  function changeQuery(value: string) {
    if (active.current?.kind === "create") return;
    setQuery(value);
    const trimmed = value.trim();
    if (value && trimmed === query.trim()) return;
    if (!trimmed) {
      void load(1);
      return;
    }
    // Invalidate the old read now, not after the debounce.
    clearTimeout(searchTimer.current);
    active.current?.controller.abort();
    setPending("list");
    searchTimer.current = setTimeout(() => { void load(1, trimmed); }, SEARCH_DELAY);
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!data?.canCreate || busy || active.current || needsRefresh || error === "forbidden") return;
    setSaved(undefined);
    const trimmed = name.trim();
    if (!trimmed || trimmed.length > MAX_NAME) {
      setError("invalid");
      return;
    }

    const controller = new AbortController();
    active.current = { controller, kind: "create" };
    setPending("create");
    setError(undefined);
    const result = await createNoteType(trimmed, controller.signal);
    if (controller.signal.aborted) return;

    active.current = null;
    setPending(undefined);
    if (result.kind === "ready") {
      setName("");
      setSaved(result.value.name);
      void load(1, query.trim());
    } else if (result.kind === "expired" || result.kind === "denied") {
      setList(result);
      setName("");
    } else {
      setError(result.kind);
    }
  }

  if (list?.kind === "denied" || list?.kind === "forbidden") return null;

  const canCreate = data?.canCreate;
  const showActions = list?.kind !== "expired" && (canCreate || error || saved);
  const currentQuery = query.trim();
  const results = currentQuery === listQuery ? data : undefined;
  const showPager = results && (page > 1 || results.hasNext);
  const listError = list && list.kind !== "ready" && list.kind;
  const createDisabled = busy || needsRefresh || error === "forbidden";

  return (
    <div className="clinical-note-types" data-testid="clinical-note-types">
      <Card
        title={t("noteTypes.title")}
        hint={t("noteTypes.description")}
        actions={list && (
          <Button
            data-testid="note-type-refresh"
            aria-disabled={busy}
            onClick={() => { if (!busy) void load(1, currentQuery, true); }}
          >
            {t("noteTypes.refresh")}
          </Button>
        )}
      >
        <div className={`clinical-note-types__body${showActions ? " clinical-note-types__body--with-actions" : ""}`}>
          <div className="clinical-note-types__list">
            <h3>{t("noteTypes.listHeading")}</h3>
            {list && list.kind !== "expired" && (
              <form
                className="clinical-note-types__search"
                role="search"
                aria-label={t("noteTypes.searchLabel")}
                onSubmit={(event) => {
                  event.preventDefault();
                  void load(1, currentQuery);
                }}
              >
                <label className="pc-field">
                  <span className="pc-field__label">{t("noteTypes.searchLabel")}</span>
                  <input
                    ref={searchInput}
                    type="search"
                    data-testid="note-type-search"
                    value={query}
                    maxLength={MAX_NAME}
                    autoComplete="off"
                    readOnly={pending === "create"}
                    onChange={(event) => changeQuery(event.target.value)}
                  />
                </label>
                <Button
                  type="button"
                  disabled={!query || pending === "create"}
                  onClick={() => {
                    changeQuery("");
                    searchInput.current?.focus();
                  }}
                >
                  {t("noteTypes.clearSearch")}
                </Button>
              </form>
            )}
            <p className="pc-note clinical-note-types__notice" role="status">
              {pending === "list" ? t("noteTypes.loading")
                : results?.items.length ? t("noteTypes.page", { page })
                : results ? t(currentQuery ? "noteTypes.noMatches" : "noteTypes.empty") : null}
            </p>
            {!busy && listError && (
              <p className="pc-error" role="alert">
                {t(listError === "expired" ? "noteTypes.expired" : "noteTypes.loadFailed")}
              </p>
            )}
            {results && results.items.length > 0 && (
              // biome-ignore lint/a11y/noRedundantRoles: Safari drops list semantics with list-style: none.
              <ul className="clinical-note-types__rows" role="list" aria-busy={pending === "list"}>
                {results.items.map((item) => <li key={item}><bdi>{item}</bdi></li>)}
              </ul>
            )}
            {showPager && (
              <div className="clinical-note-types__pager">
                <Button
                  aria-disabled={busy || needsRefresh || page === 1}
                  onClick={() => { if (!busy && !needsRefresh && page > 1) void load(page - 1, currentQuery); }}
                >
                  {t("noteTypes.previous")}
                </Button>
                <Button
                  aria-disabled={busy || needsRefresh || !results.hasNext}
                  onClick={() => { if (!busy && !needsRefresh && results.hasNext) void load(page + 1, currentQuery); }}
                >
                  {t("noteTypes.next")}
                </Button>
              </div>
            )}
          </div>

          {showActions && (
            <div className="clinical-note-types__actions">
              {canCreate && (
                <form className="clinical-note-types__form" onSubmit={submit} noValidate>
                  <h3>{t("noteTypes.createHeading")}</h3>
                  <label className="pc-field">
                    <span className="pc-field__label">{t("noteTypes.name")}</span>
                    <input
                      data-testid="note-type-name"
                      value={name}
                      required
                      readOnly={createDisabled}
                      aria-invalid={error === "invalid" || error === "conflict"}
                      aria-describedby={error ? feedbackId : undefined}
                      onChange={(event) => {
                        setName(event.target.value);
                        setError(undefined);
                        setSaved(undefined);
                      }}
                    />
                  </label>
                  <Button type="submit" variant="primary" data-testid="note-type-create" aria-disabled={createDisabled}>
                    {t(pending === "create" ? "noteTypes.creating" : "noteTypes.create")}
                  </Button>
                </form>
              )}
              {error && (
                <p id={feedbackId} className="clinical-note-types__feedback pc-error" role="alert">
                  {t(`noteTypes.${error}`)}
                </p>
              )}
              <p className="clinical-note-types__feedback clinical-note-types__success" role="status">
                {saved && t("noteTypes.created", { name: saved })}
              </p>
            </div>
          )}
        </div>
      </Card>
    </div>
  );
}
