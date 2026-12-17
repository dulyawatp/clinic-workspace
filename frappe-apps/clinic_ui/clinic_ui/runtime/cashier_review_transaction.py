"""Read-only transaction boundary for native cashier invoice review."""

from contextlib import contextmanager


_CALLBACK_QUEUES = ("before_commit", "after_commit", "before_rollback", "after_rollback")


@contextmanager
def invoice_review_transaction(frappe):
    """Run review on a separate connection without retaining deferred work."""
    local = frappe.local
    original = local.db
    original_conn = original._conn
    request = getattr(local, "request", None)
    after_response = getattr(request, "after_response", None)
    response_count = len(after_response) if after_response is not None else 0
    deferred_commit = getattr(request, "commit_after_response", None)
    commit_count = len(deferred_commit) if deferred_commit is not None else 0
    realtime_log = getattr(local, "_realtime_log", None)
    realtime_count = len(realtime_log) if realtime_log is not None else 0

    fresh = None
    try:
        try:
            frappe.connect(set_admin_as_user=False)
        finally:
            fresh = getattr(local, "db", None)
        if fresh is None or fresh is original or (
            original_conn is not None and fresh._conn is original_conn
        ):
            raise RuntimeError("Invoice review requires a separate database")

        fresh.begin(read_only=True)
        if fresh._conn is None or fresh._conn is original_conn:
            raise RuntimeError("Invoice review requires a separate connection")
        yield

        if fresh.transaction_writes != 0 or any(len(getattr(fresh, name)) for name in _CALLBACK_QUEUES):
            raise RuntimeError("Invoice review queued transaction work")
    finally:
        try:
            if fresh is not None and fresh is not original:
                conn = fresh._conn
                if conn is None or conn is not original_conn:
                    try:
                        if conn is not None:
                            conn.rollback()
                    finally:
                        fresh.close()
        finally:
            local.db = original
            response_added = after_response.cut(response_count) if after_response is not None else []
            commit_queue = getattr(request, "commit_after_response", None)
            commit_added = commit_queue.cut(commit_count) if commit_queue is not None else []
            if deferred_commit is None and commit_queue is not None:
                del request.commit_after_response

            log = getattr(local, "_realtime_log", None)
            realtime_added = log is not None and len(log) > realtime_count
            if log is not None:
                if realtime_log is None:
                    del local._realtime_log
                else:
                    del log[realtime_count:]

    if response_added or commit_added or realtime_added:
        raise RuntimeError("Invoice review queued deferred side effects")
