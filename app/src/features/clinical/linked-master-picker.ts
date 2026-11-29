import { type UseQueryResult, useQuery } from "@tanstack/react-query";
import { type FocusEvent, type KeyboardEvent, useEffect, useId, useRef, useState } from "react";
import { useSession } from "../../app/SessionProvider";
import type { EncounterReadError } from "../../transport/native/encounter-read";
import "./linked-master-picker.css";

export function useLinkedMasterPicker<T>(
  doctype: string, locked: boolean, lookup: (text: string, signal: AbortSignal) => Promise<T>,
  keepOpenWhileLocked = false,
  { scope, browse }: { scope?: readonly unknown[]; browse?: UseQueryResult<T, EncounterReadError> } = {},
) {
  const { authGeneration } = useSession();
  const id = useId();
  const popup = `${id}-choices`;
  const input = useRef<HTMLInputElement>(null);
  const [open, setOpen] = useState(false);
  const [search, setSearch] = useState("");
  const [settled, setSettled] = useState("");
  const visible = open && !locked;
  const text = search.trim();

  useEffect(() => {
    if (locked && !keepOpenWhileLocked) setOpen(false);
  }, [locked, keepOpenWhileLocked]);

  useEffect(() => {
    if (!visible || !text) return;
    const timer = window.setTimeout(() => setSettled(text), 250);
    return () => window.clearTimeout(timer);
  }, [text, visible]);

  // Move off the old query as soon as it stops being relevant, so its signal can abort.
  const term = visible && (!text || settled === text) ? text : null;
  const searchQuery = useQuery<T, EncounterReadError>({
    queryKey: ["linked-master", authGeneration, doctype, term, ...(scope ?? [])],
    queryFn: ({ signal }) => lookup(term ?? "", signal),
    enabled: term !== null && !(term === "" && browse),
    retry: false,
    gcTime: 0,
    refetchOnWindowFocus: false,
  });
  const query = term === "" && browse ? browse : searchQuery;

  function dismiss() {
    input.current?.focus();
    setOpen(false);
  }

  function choose() {
    setSearch("");
    setSettled("");
    dismiss();
  }

  return {
    popup, visible, text, query, choose,
    loading: term === null || query.isPending || query.isFetching,
    field: {
      id, ref: input, type: "search", maxLength: 100, value: search, disabled: locked,
      "aria-controls": visible ? popup : undefined,
      onFocus: () => setOpen(true),
      onClick: () => setOpen(true),
    },
    change: (value: string) => {
      setSearch(value);
      setOpen(true);
    },
    container: {
      onBlur: (event: FocusEvent<HTMLDivElement>) => {
        if (!keepOpenWhileLocked && !event.currentTarget.contains(event.relatedTarget)) setOpen(false);
      },
      onKeyDown: (event: KeyboardEvent<HTMLDivElement>) => {
        if (locked) return;
        if (event.key === "Escape" && visible) {
          event.preventDefault();
          event.stopPropagation();
          dismiss();
        }
        if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
        const options = Array.from(event.currentTarget.querySelectorAll<HTMLButtonElement>("ul.visit-preview-choices button"));
        const index = options.findIndex((option) => option === event.target);
        if (event.target === input.current && event.key === "ArrowDown") {
          event.preventDefault();
          if (visible) options[0]?.focus();
          else setOpen(true);
        } else if (index >= 0) {
          event.preventDefault();
          if (event.key === "ArrowDown") options[index + 1]?.focus();
          else if (index > 0) options[index - 1]?.focus();
          else input.current?.focus();
        }
      },
    },
  };
}
