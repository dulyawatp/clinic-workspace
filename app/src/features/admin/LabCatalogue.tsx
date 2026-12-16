import { type FormEvent, useId, useLayoutEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { useSession } from "../../app/SessionProvider";
import { Badge, Button, Card, PageHeader } from "../../design/components";
import { hasLabCatalogueRead } from "../../domain/session";
import { nativeTransportEnabled } from "../../transport/native/flag";
import {
  LAB_CATALOGUE_MAX_PAGE,
  LAB_CATALOGUE_MAX_TEXT,
  labDetails,
  searchLabs,
  type LabCatalogueDetail,
  type LabCatalogueFailure,
  type LabCataloguePage,
} from "../../transport/native/lab-catalogue";
import { classifyNativeForbidden } from "../../transport/native/session";
import "./clinical-master-forms.css";

export function useLabCatalogueAccess() {
  const { status, session } = useSession();
  return nativeTransportEnabled() && status === "authenticated" && hasLabCatalogueRead(session);
}

export function LabCatalogueRoute() {
  const { t } = useTranslation();
  const allowed = useLabCatalogueAccess();
  return (
    <div data-testid="lab-catalogue-page">
      <PageHeader title={t("labCatalogue.pageTitle")} />
      <div className="pc-page__body">
        {allowed ? <LabCatalogue /> : (
          <Card title={t("labCatalogue.title")}>
            <p className="pc-note" role="status">{t("labCatalogue.denied")}</p>
          </Card>
        )}
      </div>
    </div>
  );
}

export function LabCatalogue() {
  const { t } = useTranslation();
  const { session, authGeneration } = useSession();
  const allowed = useLabCatalogueAccess();
  if (!allowed || !session) return null;
  return (
    <Card title={t("labCatalogue.title")}>
      <Lookup key={JSON.stringify([authGeneration, session.sessionEpoch, session.user.id, session.user.roles[0]])} />
    </Card>
  );
}

type Results = LabCataloguePage & { number: number };
type Notice = Exclude<LabCatalogueFailure, "expired" | "forbidden" | "recheck"> |
  "searching" | "loadingDetails" | "empty" | "found" | "detailDenied" | "searchAgain";
type FocusTarget = { origin: Element | null; destination: "results" | "detail" };

function Lookup() {
  const { t, i18n } = useTranslation();
  const { refresh, labCatalogueReadGeneration } = useSession();
  const hintId = useId();
  const detailId = useId();
  const [query, setQuery] = useState("");
  const [results, setResults] = useState<Results>();
  const [notice, setNotice] = useState<Notice>();
  const [selected, setSelected] = useState<LabCatalogueDetail>();
  const request = useRef<AbortController | undefined>(undefined);
  const rowButton = useRef<HTMLButtonElement | undefined>(undefined);
  const resultsHeading = useRef<HTMLHeadingElement>(null);
  const detailHeading = useRef<HTMLHeadingElement>(null);
  const restoreFocus = useRef<FocusTarget | undefined>(undefined);
  const queryInput = useRef<HTMLInputElement>(null);
  const readGeneration = useRef(labCatalogueReadGeneration);

  useLayoutEffect(() => () => request.current?.abort(), []);
  useLayoutEffect(() => {
    if (readGeneration.current === labCatalogueReadGeneration) return;
    readGeneration.current = labCatalogueReadGeneration;
    request.current?.abort();
    restoreFocus.current = undefined;
    rowButton.current = undefined;
    if (document.activeElement?.closest(".lab-catalogue__results, .lab-catalogue__detail")) {
      queryInput.current?.focus();
    }
    setResults(undefined);
    setSelected(undefined);
    setNotice((current) => (current || selected || results) ? "searchAgain" : undefined);
  }, [labCatalogueReadGeneration, results, selected]);
  useLayoutEffect(() => {
    const target = restoreFocus.current;
    restoreFocus.current = undefined;
    if (!target) return;
    const active = document.activeElement;
    if (active !== target.origin && (target.origin?.isConnected || active !== document.body)) return;
    const heading = target.destination === "results" ? resultsHeading : detailHeading;
    heading.current?.focus();
  });

  function begin(next: Notice) {
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    setSelected(undefined);
    setNotice(next);
    return controller.signal;
  }

  function showFailure(kind: LabCatalogueFailure, signal: AbortSignal, isDetail = false) {
    if (kind === "expired" || kind === "recheck") {
      // Neither expiry nor an ambiguous 400 can confirm the current scope.
      // Drop local reads and recheck the session; never replay the request.
      setResults(undefined);
      setSelected(undefined);
      void refresh();
    } else if (kind === "forbidden") {
      // The response is current denial evidence. Don't let another result be
      // selected while the separate expiry check is outstanding.
      setResults(undefined);
      setNotice(isDetail ? "detailDenied" : "denied");
      void classifyNativeForbidden(signal).then(
        (reason) => {
          if (!signal.aborted && reason.code === "AUTH_EXPIRED") void refresh();
        },
        () => {
          if (!signal.aborted) setNotice("unavailable");
        },
      );
    } else {
      setNotice(isDetail && kind === "denied" ? "detailDenied" : kind);
    }
  }

  async function search(number: number, origin?: HTMLButtonElement, direction?: "previous" | "next") {
    const signal = begin("searching");
    // Keep focused pager controls mounted while waiting; don't keep their old rows.
    if (direction) setResults((current) => current && { ...current, items: [] });
    else setResults(undefined);
    const outcome = await searchLabs(query.trim(), number, signal);
    if (signal.aborted) return;
    if (outcome.kind === "ready") {
      const { value } = outcome;
      if (origin && (direction === "previous" ? number === 1 : !value.hasNext || number === LAB_CATALOGUE_MAX_PAGE)) {
        restoreFocus.current = { origin, destination: "results" };
      }
      setResults({ ...value, number });
      setNotice(value.items.length ? "found" : "empty");
    } else {
      if (origin) restoreFocus.current = { origin, destination: "results" };
      setResults(undefined);
      showFailure(outcome.kind, signal);
    }
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    void search(1);
  }

  async function inspect(name: string, origin: HTMLButtonElement) {
    if (selected?.name === name) {
      setSelected(undefined);
      return;
    }
    const focused = document.activeElement;
    const signal = begin("loadingDetails");
    rowButton.current = origin;
    const outcome = await labDetails(name, signal);
    if (signal.aborted) return;
    if (outcome.kind === "ready") {
      restoreFocus.current = { origin: focused, destination: "detail" };
      setNotice(undefined);
      setSelected(outcome.value);
    } else {
      if (outcome.kind === "denied" || outcome.kind === "expired" || outcome.kind === "forbidden") {
        restoreFocus.current = { origin: focused, destination: "results" };
        setResults(undefined);
      }
      showFailure(outcome.kind, signal, true);
    }
  }

  const searching = notice === "searching";
  const price = selected?.referencePrice;
  return (
    <div className="lab-catalogue" data-testid="lab-catalogue">
      <form className="clinical-master-form__lookup lab-catalogue__search" onSubmit={submit} noValidate>
        <label className="pc-field">
          <span className="pc-field__label">{t("labCatalogue.query")}</span>
          <input
            ref={queryInput} type="search" value={query} autoComplete="off" required
            aria-describedby={hintId}
            onChange={(event) => {
              request.current?.abort();
              setQuery(event.target.value);
              setResults(undefined);
              setSelected(undefined);
              setNotice(undefined);
            }}
          />
        </label>
        <Button type="submit" variant="primary">{t("labCatalogue.search")}</Button>
        <p id={hintId} className="pc-note lab-catalogue__hint">{t("labCatalogue.hint")}</p>
      </form>

      <div className="lab-catalogue__results">
        {(notice || results) && <h3 ref={resultsHeading} tabIndex={-1}>{t("labCatalogue.results")}</h3>}
        <p className="pc-note lab-catalogue__status" role="status">
          {notice && t(`labCatalogue.${notice}`, { count: results?.items.length ?? 0, limit: LAB_CATALOGUE_MAX_TEXT })}
        </p>
        {results && (
          <>
            {results.items.length > 0 && (
              <ul className="lab-catalogue__rows">
                {results.items.map(({ name, itemCode }) => (
                  <li key={name}>
                    <Button
                      aria-expanded={selected?.name === name}
                      aria-controls={selected?.name === name ? detailId : undefined}
                      onClick={(event) => void inspect(name, event.currentTarget)}
                    >
                      <span>{name}</span><span className="pc-note">{itemCode}</span>
                    </Button>
                  </li>
                ))}
              </ul>
            )}
            {(results.number > 1 || (results.hasNext && results.number < LAB_CATALOGUE_MAX_PAGE)) && (
              <div className="lab-catalogue__pager">
                {results.number > 1 && (
                  <Button aria-disabled={searching} onClick={(event) => {
                    if (!searching) void search(results.number - 1, event.currentTarget, "previous");
                  }}>{t("labCatalogue.previous")}</Button>
                )}
                {results.hasNext && results.number < LAB_CATALOGUE_MAX_PAGE && (
                  <Button aria-disabled={searching} onClick={(event) => {
                    if (!searching) void search(results.number + 1, event.currentTarget, "next");
                  }}>{t("labCatalogue.next")}</Button>
                )}
              </div>
            )}
          </>
        )}
      </div>

      {selected && (
        <div id={detailId} className="lab-catalogue__detail" data-testid="lab-catalogue-detail">
          <div className="lab-catalogue__detail-head">
            <h3 ref={detailHeading} tabIndex={-1}>{selected.name}</h3>
            <Badge tone={selected.disabled ? "neutral" : "success"}>
              {t(selected.disabled ? "labCatalogue.disabled" : "labCatalogue.active")}
            </Badge>
          </div>
          <dl>
            <div><dt>{t("clinicalMasters.itemCode")}</dt><dd>{selected.itemCode}</dd></div>
            <div><dt>{t("clinicalMasters.department")}</dt><dd>{selected.department || t("labCatalogue.unknown")}</dd></div>
            <div>
              <dt>{t("labCatalogue.referencePrice")}</dt>
              <dd>{price
                ? `${price.amount.toLocaleString(i18n.language, { maximumSignificantDigits: 21 })} ${price.currency}`
                : t("labCatalogue.noPrice")}</dd>
            </div>
          </dl>
          <Button onClick={() => {
            setSelected(undefined);
            rowButton.current?.focus();
          }}>{t("labCatalogue.back")}</Button>
        </div>
      )}
    </div>
  );
}
