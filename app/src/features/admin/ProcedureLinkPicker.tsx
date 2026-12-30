import {
  type KeyboardEvent,
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { useTranslation } from "react-i18next";
import { Button } from "../../design/components";
import type {
  ClinicalMasterOutcome,
  ProcedureChoice,
  ProcedureChoices,
} from "../../transport/native/clinical-master-forms";

type Lookup = (
  query: string,
  page: number,
  signal: AbortSignal,
) => Promise<ClinicalMasterOutcome<ProcedureChoices>>;

export function procedureChoiceText(choice: ProcedureChoice) {
  return choice.label === choice.name
    ? choice.label
    : `${choice.label} · ${choice.name}`;
}

export function ProcedureLinkPicker({
  label,
  disabled,
  lookup,
  selected,
  onSelect,
}: {
  label: string;
  disabled: boolean;
  lookup: Lookup;
  selected?: ProcedureChoice;
  onSelect: (choice: ProcedureChoice | undefined) => void;
}) {
  const { t } = useTranslation();
  const id = useId();
  const input = useRef<HTMLInputElement>(null);
  const results = useRef<HTMLDivElement>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const pagerOrigin = useRef<HTMLButtonElement | undefined>(undefined);
  const [text, setText] = useState("");
  const [open, setOpen] = useState(false);
  const [page, setPage] = useState(1);
  const [reply, setReply] = useState<{
    text: string;
    page: number;
    outcome: ClinicalMasterOutcome<ProcedureChoices>;
  }>();
  const result = reply?.text === text ? reply : undefined;
  const visible = open && !!text.trim() && !disabled;
  const loading = result?.page !== page;
  const outcome = result?.outcome;
  const choices = outcome?.state === "confirmed" ? outcome.value : undefined;

  useEffect(() => {
    if (!visible) return;
    const request = new AbortController();
    const timer = window.setTimeout(async () => {
      const outcome = await lookup(text.trim(), page, request.signal);
      if (!request.signal.aborted) setReply({ text, page, outcome });
    }, 250);
    return () => {
      window.clearTimeout(timer);
      request.abort();
    };
  }, [visible, lookup, text, page]);

  useLayoutEffect(() => {
    if (loading || !pagerOrigin.current) return;
    const origin = pagerOrigin.current;
    pagerOrigin.current = undefined;
    if (!origin.isConnected && document.activeElement === document.body)
      heading.current?.focus();
  }, [loading]);

  function dismiss() {
    pagerOrigin.current = undefined;
    input.current?.focus();
    setOpen(false);
    setReply(undefined);
    setPage(1);
  }
  function keyboard(
    event: KeyboardEvent<HTMLInputElement | HTMLButtonElement>,
  ) {
    if (disabled || event.nativeEvent.isComposing) return;
    if (event.key === "Enter" && event.currentTarget === input.current)
      event.preventDefault();
    if (!visible) {
      if (
        event.key === "ArrowDown" &&
        event.currentTarget === input.current &&
        !selected &&
        text.trim()
      ) {
        event.preventDefault();
        setOpen(true);
      }
      return;
    }
    if (event.key === "Escape") {
      event.preventDefault();
      dismiss();
    }
    if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
    const options = Array.from(
      results.current?.querySelectorAll<HTMLButtonElement>("ul button") ?? [],
    );
    const index =
      event.currentTarget instanceof HTMLButtonElement
        ? options.indexOf(event.currentTarget)
        : -1;
    if (event.target === input.current && event.key === "ArrowDown") {
      event.preventDefault();
      options[0]?.focus();
    } else if (index >= 0) {
      event.preventDefault();
      if (event.key === "ArrowDown") options[index + 1]?.focus();
      else if (index > 0) options[index - 1]?.focus();
      else input.current?.focus();
    }
  }
  function go(next: number, origin: HTMLButtonElement) {
    if (loading) return;
    pagerOrigin.current = origin;
    setPage(next);
  }

  return (
    <div className="pc-field">
      <label htmlFor={id} className="pc-field__label">
        {label}
      </label>
      <input
        id={id}
        ref={input}
        type="search"
        autoComplete="off"
        value={selected ? procedureChoiceText(selected) : text}
        disabled={disabled}
        aria-describedby={`${id}-hint`}
        aria-controls={visible ? `${id}-results` : undefined}
        onKeyDown={keyboard}
        onClick={() => {
          if (!selected) setOpen(true);
        }}
        onChange={(event) => {
          onSelect(undefined);
          pagerOrigin.current = undefined;
          setText(event.target.value);
          setOpen(true);
          setReply(undefined);
          setPage(1);
        }}
      />
      <p className="pc-note procedure-picker__hint" id={`${id}-hint`}>
        {t("clinicalMasters.procedureSearchHint")}
      </p>
      {visible && (
        <div
          className="procedure-picker__results"
          id={`${id}-results`}
          ref={results}
        >
          <h3 ref={heading} tabIndex={-1}>
            {t("labCatalogue.results")}
          </h3>
          <p className="pc-note" role="status">
            {loading
              ? t("labCatalogue.searching")
              : choices
                ? choices.items.length
                  ? t("labCatalogue.found", { count: choices.items.length })
                  : t("clinicalMasters.procedureNoMatches")
                : t(
                    outcome?.state === "denied"
                      ? "clinicalMasters.denied"
                      : "clinicalMasters.procedureSearchUnavailable",
                  )}
          </p>
          {!loading && !!choices?.items.length && (
            <ul className="lab-catalogue__rows">
              {choices.items.map((choice) => (
                <li key={choice.name}>
                  <Button
                    type="button"
                    onKeyDown={keyboard}
                    onClick={() => {
                      onSelect(choice);
                      setText("");
                      dismiss();
                    }}
                  >
                    <span>{procedureChoiceText(choice)}</span>
                    {choice.item_group && (
                      <span className="pc-note">
                        {t("clinicalMasters.procedureItemGroup", {
                          group: choice.item_group,
                        })}
                      </span>
                    )}
                  </Button>
                </li>
              ))}
            </ul>
          )}
          {result && choices && (result.page > 1 || choices.has_more) && (
            <div className="lab-catalogue__pager">
              {result.page > 1 && (
                <Button
                  type="button"
                  onKeyDown={keyboard}
                  aria-disabled={loading}
                  onClick={(event) => go(page - 1, event.currentTarget)}
                >
                  {t("labCatalogue.previous")}
                </Button>
              )}
              {choices.has_more && (
                <Button
                  type="button"
                  onKeyDown={keyboard}
                  aria-disabled={loading}
                  onClick={(event) => go(page + 1, event.currentTarget)}
                >
                  {t("labCatalogue.next")}
                </Button>
              )}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
