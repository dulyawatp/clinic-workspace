"""Read-only transaction boundary for native cashier invoice review."""

from contextlib import contextmanager
from copy import deepcopy


_CALLBACK_QUEUES = ("before_commit", "after_commit", "before_rollback", "after_rollback")
_MISSING = object()


def _restore_registration(owner, name, prior):
    current = getattr(owner, name, _MISSING)
    if current is not prior:
        if prior is _MISSING:
            delattr(owner, name)
        else:
            setattr(owner, name, prior)
    return current


def _restore_callbacks(queue, callbacks):
    for callback in callbacks:
        queue.add(callback)


@contextmanager
def invoice_review_transaction(frappe):
    """Run review on a separate connection without retaining deferred work."""
    local = frappe.local
    original = local.db
    original_conn = original._conn
    original_queues = tuple(getattr(original, name) for name in _CALLBACK_QUEUES)

    def is_original_queue(queue):
        return any(queue is prior for prior in original_queues) or any(
            queue is getattr(original, name) for name in _CALLBACK_QUEUES
        )

    request = getattr(local, "request", _MISSING)
    request_queues = []
    for name in ("after_response", "commit_after_response"):
        queue = getattr(request, name, _MISSING)
        callbacks = []
        if queue is not _MISSING and queue is not None and not is_original_queue(queue):
            callbacks = queue.cut(0)
            _restore_callbacks(queue, callbacks)
        request_queues.append((name, queue, callbacks))
    realtime_log = getattr(local, "_realtime_log", _MISSING)
    realtime_events = realtime_log[:] if realtime_log is not _MISSING and realtime_log is not None else []
    realtime_snapshot = deepcopy(realtime_events)

    def is_original_connection(conn):
        return conn is not None and (conn is original_conn or conn is original._conn)

    fresh = None
    review_conn = None
    try:
        try:
            frappe.connect(set_admin_as_user=False)
        finally:
            fresh = getattr(local, "db", None)
        if fresh is None or fresh is original or is_original_connection(fresh._conn):
            raise RuntimeError("Invoice review requires a separate database")

        fresh.begin(read_only=True)
        review_conn = fresh._conn
        if review_conn is None or is_original_connection(review_conn):
            raise RuntimeError("Invoice review requires a separate connection")
        yield

        if (
            getattr(local, "db", None) is not fresh
            or fresh._conn is not review_conn
            or is_original_connection(review_conn)
        ):
            raise RuntimeError("Invoice review database connection changed")
        if fresh.transaction_writes != 0 or any(len(getattr(fresh, name)) for name in _CALLBACK_QUEUES):
            raise RuntimeError("Invoice review queued transaction work")
    finally:
        try:
            if fresh is not None and fresh is not original:
                conn = review_conn if review_conn is not None else fresh._conn
                if not is_original_connection(conn):
                    try:
                        if conn is not None:
                            conn.rollback()
                    finally:
                        if fresh._conn is conn:
                            fresh.close()
                        elif conn is not None:
                            conn.close()
        finally:
            local.db = original
            deferred_changed = _restore_registration(local, "request", request) is not request
            for name, queue, callbacks in request_queues:
                current = _restore_registration(request, name, queue)
                if current is not queue:
                    deferred_changed = True
                    if (
                        current is not _MISSING
                        and current is not None
                        and not is_original_queue(current)
                        and not any(current is prior for _, prior, _ in request_queues)
                    ):
                        current.cut(0)
                if queue is not _MISSING and queue is not None and not is_original_queue(queue):
                    pending = queue.cut(0)
                    _restore_callbacks(queue, callbacks)
                    if len(pending) != len(callbacks) or any(
                        before is not after for before, after in zip(callbacks, pending)
                    ):
                        deferred_changed = True

            log = _restore_registration(local, "_realtime_log", realtime_log)
            if log is not realtime_log:
                deferred_changed = True
            if realtime_log is not _MISSING and realtime_log is not None and realtime_log != realtime_snapshot:
                deferred_changed = True
                realtime_log[:] = [
                    event if event == before else before
                    for event, before in zip(realtime_events, realtime_snapshot)
                ]

    if deferred_changed:
        raise RuntimeError("Invoice review queued deferred side effects")
