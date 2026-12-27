import { type FormEvent, useEffect, useId, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Button } from "../../design/components";
import {
  type AdminCertificateFormat,
  type CertificateFormatFailure,
  certificateFormatTitle,
} from "../../transport/native/certificate-formats";
import { listNativeOwnerStaff, type OwnerStaffPageData } from "../../transport/native/owner-staff";

export type AccessAction = { kind: "doctor"; format: AdminCertificateFormat } | { kind: "cashier" };
export type AccessAccount = OwnerStaffPageData["staff"][number];

type Props = {
  action: AccessAction;
  saving: boolean;
  blocked: boolean;
  loading: boolean;
  error?: CertificateFormatFailure;
  shared?: ReadonlySet<string>;
  onConfirm: (accounts: AccessAccount[]) => void;
  onClose: () => void;
};

export function CertificateAccess({ action, saving, blocked, loading, error, shared, onConfirm, onClose }: Props) {
  const { t } = useTranslation();
  const headingId = useId();
  const scopeId = useId();
  const searchInput = useRef<HTMLInputElement>(null);
  const searchRequest = useRef<AbortController | null>(null);
  const [query, setQuery] = useState("");
  const [matches, setMatches] = useState<AccessAccount[]>();
  const [selected, setSelected] = useState<AccessAccount[]>([]);
  const [searching, setSearching] = useState(false);
  const [searchFailed, setSearchFailed] = useState(false);
  const doctor = action.kind === "doctor";
  const layout = action.kind === "doctor" && "kind" in action.format;
  const locked = saving || blocked;

  useEffect(() => {
    searchInput.current?.focus();
    return () => searchRequest.current?.abort();
  }, []);

  function changeQuery(value: string) {
    searchRequest.current?.abort();
    searchRequest.current = null;
    setQuery(value);
    setMatches(undefined);
    setSearching(false);
    setSearchFailed(false);
  }

  async function search(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const term = query.trim();
    if (!term || locked || searchRequest.current) return;
    const request = new AbortController();
    searchRequest.current = request;
    setSearching(true);
    setSearchFailed(false);
    setMatches(undefined);
    const found = new Map<string, AccessAccount>();
    const role = doctor ? "DOC" : "CAS";
    try {
      let start = 0;
      while (!request.signal.aborted) {
        const page = await listNativeOwnerStaff(start, request.signal, term);
        for (const account of page.staff) {
          if (account.enabled && account.roles.includes(role)) found.set(account.userId, account);
        }
        if (!page.hasMore) break;
        start += page.pageSize;
      }
      if (!request.signal.aborted) setMatches([...found.values()]);
    } catch {
      if (!request.signal.aborted) setSearchFailed(true);
    } finally {
      if (!request.signal.aborted) {
        searchRequest.current = null;
        setSearching(false);
      }
    }
  }

  function choose(account: AccessAccount) {
    if (locked || shared?.has(account.userId)) return;
    setSelected((current) => current.some(({ userId }) => userId === account.userId)
      ? current.filter(({ userId }) => userId !== account.userId)
      : doctor ? [account] : [...current, account]);
  }

  const searchStatus = searching ? t("certificateAccess.searching")
    : matches?.length === 0 ? t(doctor ? "certificateAccess.noDoctors" : "certificateAccess.noCashiers")
    : undefined;

  return (
    <section className="certificate-access certificate-formats__stack" aria-labelledby={headingId}>
      <header>
        <h3 id={headingId}>{t(doctor ? "certificateAccess.doctor" : "certificateAccess.cashier")}</h3>
        {action.kind === "doctor" && (
          <p className="certificate-access__subject">
            {layout ? <><span>{t("certificateFormats.layout.published")}</span>{": "}</> : `${t("certificateAccess.template")} `}
            <strong lang={"config" in action.format ? action.format.config.language : undefined}>
              <bdi>{certificateFormatTitle(action.format)}</bdi>
            </strong>
          </p>
        )}
        <p id={scopeId}>{t(doctor ? "certificateAccess.doctorScope" : "certificateAccess.cashierScope")}</p>
      </header>
      <form className="certificate-access__search" role="search" aria-labelledby={headingId} onSubmit={search}>
        <label className="pc-field">
          <span className="pc-field__label">
            {t(doctor ? "certificateAccess.findDoctor" : "certificateAccess.findCashiers")}
          </span>
          <input ref={searchInput} data-testid="certificate-access-search" type="search" value={query}
            readOnly={locked} maxLength={140} autoComplete="off"
            onChange={(event) => changeQuery(event.target.value)} />
        </label>
        <Button type="submit" data-testid="certificate-access-find" disabled={!query.trim() || searching || locked}>
          {t("certificateAccess.find")}
        </Button>
      </form>
      <p className="certificate-formats__status" role="status">{searchStatus}</p>
      {searchFailed && <p className="pc-error" role="alert">{t("certificateAccess.searchFailed")}</p>}
      {Boolean(matches?.length) && (
        // biome-ignore lint/a11y/noRedundantRoles: Safari needs explicit list semantics with list-style: none.
        <ul className="certificate-access__choices" role="list" aria-label={t("certificateAccess.matches")}>
          {matches?.map((account) => {
            const alreadyShared = shared?.has(account.userId);
            return (
              <li key={account.userId}>
                <button type="button" className="certificate-access__choice" data-testid="certificate-access-user"
                  data-user={account.userId} disabled={locked || alreadyShared}
                  aria-pressed={selected.some(({ userId }) => userId === account.userId)}
                  onClick={() => choose(account)}>
                  <AccountLabel account={account} />
                  {alreadyShared && <span>{t("certificateAccess.alreadyShared")}</span>}
                </button>
              </li>
            );
          })}
        </ul>
      )}
      <div className="certificate-access__selection">
        <h4>{t(doctor ? "certificateAccess.selectedDoctor" : "certificateAccess.selectedCashiers")}</h4>
        {selected.length === 0
          ? <p>{t(doctor ? "certificateAccess.chooseDoctor" : "certificateAccess.chooseCashiers")}</p>
          // biome-ignore lint/a11y/noRedundantRoles: Safari needs explicit list semantics with list-style: none.
          : <ul role="list">
            {selected.map((account) => (
              <li key={account.userId}>
                <AccountLabel account={account} />
                {!locked && (
                  <Button variant="ghost" size="sm"
                    aria-label={t("certificateAccess.removeAccount", { id: account.userId })}
                    onClick={() => {
                      choose(account);
                      searchInput.current?.focus();
                    }}>
                    {t("certificateAccess.remove")}
                  </Button>
                )}
              </li>
            ))}
          </ul>}
      </div>
      {error && <p className="certificate-access__error pc-error" role="alert">
        {t(layout && error === "conflict" ? "certificateAccess.layoutConflict" : error === "uncertain"
          ? doctor ? "certificateAccess.uncertainDoctor" : "certificateAccess.uncertainCashier"
          : `certificateAccess.${error}`)}
      </p>}
      <div className="certificate-formats__actions">
        <Button variant="primary" data-testid="certificate-access-confirm" aria-describedby={scopeId}
          disabled={!selected.length || locked || loading || searching}
          onClick={() => onConfirm(selected)}>
          {t(saving ? "certificateAccess.saving" : doctor ? "certificateAccess.confirmDoctor" : "certificateAccess.confirmCashier")}
        </Button>
        <Button disabled={saving || error === "uncertain"} onClick={onClose}>
          {t(blocked ? "certificateFormats.close" : "certificateFormats.cancel")}
        </Button>
      </div>
    </section>
  );
}

function AccountLabel({ account }: { account: AccessAccount }) {
  return (
    <span className="certificate-access__identity">
      <strong><bdi>{account.displayName}</bdi></strong>
      <span><bdi>{account.userId}</bdi></span>
    </span>
  );
}
