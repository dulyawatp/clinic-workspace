"""Private continuity witness on the caller's current Cashier transaction."""
from contextlib import contextmanager
from uuid import uuid4

from clinic_ui.runtime.cashier_posting_guard import PostingDenied


@contextmanager
def _issue_transaction(frappe):
    """Yield a verifier for the transaction token in ``live_scope``.

    Only witnesses savepoint continuity. Does not establish read freshness
    or roll back work; the caller owns the transaction.
    """
    marker = "clinic_issue_" + uuid4().hex
    arm = "SAVEPOINT " + marker
    release = "RELEASE SAVEPOINT " + marker
    cursor = None
    active = False
    token = None

    def probe(*, final=False):
        nonlocal active, token
        if not active:
            raise PostingDenied("issue transaction witness is inactive")
        active = False
        try:
            if frappe.local.db is not db or db._conn is not connection:
                raise PostingDenied("issue transaction database or connection changed")
            cursor.execute(release)
            if not final:
                cursor.execute(arm)
        except PostingDenied:
            raise
        except Exception:
            raise PostingDenied("issue transaction continuity lost") from None
        if not final:
            if token is None:
                token = object()
            active = True
            return token

    def verify():
        return probe()

    try:
        try:
            db = frappe.local.db
            connection = db._conn
            cursor = connection.cursor()
            cursor.execute(arm)
        except Exception:
            raise PostingDenied("cannot arm issue transaction witness") from None
        active = True
        yield verify
        probe(final=True)
    except BaseException:
        active = False
        if cursor is not None:
            try:
                cursor.close()
            except BaseException:
                pass  # Preserve the caller or probe exception.
        raise
    else:
        cursor.close()
