"""Standalone registration dispatch sequence, not wired to live ports."""


CLAIM_CONFLICT = object()


class UnsafeRegistrationTransaction(RuntimeError):
    """Cleanup unconfirmed; request boundary must not allow implicit commit."""


def dispatch_registration(bound, port) -> str:
    """Dispatch once for a validated immutable operation already bound by caller.

    Port callbacks must give exact True only for definite success:
    - Tx A: insert just the exact pending key and canonical digest, then commit
      it. CLAIM_CONFLICT means the port proved an existing exact-scope key
      has a different digest. Same-digest replay and all other claims that
      are not definitely new go to status, not Tx B.
    - Tx B: lock and recheck the same pending key and digest, reauthorize the
      live bound actor/session including POST/CSRF and native read/create,
      separately recheck settings, then duplicate evidence including fresh
      acknowledgment, then stage the native write, applicable verified side
      effects, and receipt together and commit them. No intermediate commits.

    Port owns transaction boundaries, fresh role/permission proof, and commit
    acknowledgments. Rollback returns exact True only if it guarantees no open
    work can implicitly commit. It never undoes an acknowledged Tx A claim,
    reclaims it, or proves a commit did not happen. The request boundary must
    not catch UnsafeRegistrationTransaction into a normally committing response.
    After confirmed cleanup, uncertainty goes to separately authorized status;
    no retry here.
    """
    committed = False
    try:
        claim = port.claim_pending(bound)
        if claim is CLAIM_CONFLICT:
            return "conflict"
        if claim is not True:
            return "status_only"
        if port.commit_claim(bound) is not True:
            return "status_only"

        if port.lock_pending(bound) is not True:
            return "status_only"
        if port.reauthorize(bound) is not True:
            return "status_only"
        if port.recheck_settings(bound) is not True:
            return "status_only"
        if port.recheck_duplicates(bound) is not True:
            return "status_only"
        if port.stage_write_and_receipt(bound) is not True:
            return "status_only"
        committed = port.commit_write(bound) is True
        return "committed" if committed else "status_only"
    except Exception:
        return "status_only"
    finally:
        if not committed:
            try:
                safe_cleanup = port.rollback(bound) is True
            except Exception:
                safe_cleanup = False
            if not safe_cleanup:
                raise UnsafeRegistrationTransaction(
                    "registration transaction cleanup unconfirmed"
                ) from None
