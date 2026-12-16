"""Unwired definite-commit and safe-cleanup primitives for registration dispatch.

Callers pass the request's own pinned Frappe v16.54 ``Database`` object. This
module never imports frappe, connects, patches the driver, opens a savepoint,
retries or logs. Pinned ``Database.commit``/``rollback`` suppress all physical
work when ``_disable_transaction_control`` is truthy and still return ``None``,
so a normal return alone proves nothing.

Each attempt therefore appends one distinct marker to the pinned FIFO
``after_commit``/``after_rollback`` ``CallbackManager`` (its ``_functions``
``deque``) and returns exact ``True`` only when the call returned normally and
that marker ran with the same ``_conn`` and ``_cursor`` still bound. A
suppressed, unsupported or swapped surface, a physical or ``begin`` failure,
an earlier or later callback exception, or a marker that never ran all yield
``False``: the outcome is not definite. ``False`` never claims a rollback
happened and nothing is retried here; a port must escalate an unconfirmed
cleanup through the dispatcher (``UnsafeRegistrationTransaction``) and must not
turn it into a normally committing response. A definite rollback additionally
requires ``transaction_writes`` to be zero, because pinned ``rollback`` starts
the fresh transaction before its callbacks run and open work there could still
be committed at request end.

Tx A (claim only) must pass ``quiescent=True``: all four native callback queues
must be empty at entry, so no queued native callback can ride along with the
pending claim. Callback quiescence does not prove the same transaction had no
earlier native write, so the caller must separately prove that (for example
with its own ``transaction_writes`` attestation) before asking for the claim
commit. Tx B may already carry approved after-commit side effects (for example
native User Contact/self-share); those are outside this module's proof, must be
separately approved and verified, and a reached marker alone never asserts
them. ``False`` after a Tx B commit means the commit may have happened but is
unproven.
"""

from collections import deque
from types import CodeType, FunctionType
from importlib import import_module


_CALLBACK_QUEUES = ("before_commit", "after_commit", "before_rollback", "after_rollback")


class _Marker:
    """One attempt's distinct callback; records the live connection it saw."""

    __slots__ = ("_database", "connection", "cursor", "reached")

    def __init__(self, database):
        self._database = database
        self.connection = None
        self.cursor = None
        self.reached = False

    def __call__(self):
        try:
            connection = getattr(self._database, "_conn", None)
            cursor = getattr(self._database, "_cursor", None)
        except Exception:
            return
        self.connection = connection
        self.cursor = cursor
        self.reached = True


def _queues(database):
    """Return ``{name: (manager, pending deque)}`` or ``None`` for a foreign surface."""
    queues = {}
    for name in _CALLBACK_QUEUES:
        manager = getattr(database, name, None)
        pending = getattr(manager, "_functions", None)
        if type(pending) is not deque:
            return None
        queues[name] = (manager, pending)
    return queues


def _identity(database):
    connection = getattr(database, "_conn", None)
    cursor = getattr(database, "_cursor", None)
    if connection is None or cursor is None:
        return None
    return connection, cursor


def _attempt(database, method_name, queue_name, *, quiescent):
    if getattr(database, "_disable_transaction_control", 0):
        return False
    queues = _queues(database)
    if queues is None or (quiescent and any(pending for _, pending in queues.values())):
        return False
    identity = _identity(database)
    if identity is None:
        return False
    method = getattr(database, method_name, None)
    manager, pending = queues[queue_name]
    if not callable(method) or not callable(getattr(manager, "add", None)):
        return False
    marker = _Marker(database)
    try:
        manager.add(marker)
    except Exception:
        return False
    try:
        method()
    except Exception:
        return False
    finally:
        if not marker.reached:
            try:
                pending.remove(marker)
            except (ValueError, AttributeError):
                pass
    if not marker.reached:
        return False
    if marker.connection is not identity[0] or marker.cursor is not identity[1]:
        return False
    current = _identity(database)
    if current is None or current[0] is not identity[0] or current[1] is not identity[1]:
        return False
    return True


def commit_transaction(database, *, quiescent=False):
    """Commit once and return exact ``True`` only for a definite commit.

    ``quiescent`` is required for the claim-only Tx A: every native callback
    queue must be empty at entry, so no queued native callback can be committed
    with the pending claim. Callback quiescence alone does not prove the same
    transaction had no earlier native write; the caller must prove that
    separately. Tx B passes ``False`` because approved after-commit side effects
    may already be queued; those effects remain the caller's evidence, not this
    marker's. ``False`` means the physical commit did not provably complete and
    must never be retried here.
    """
    return _attempt(database, "commit", "after_commit", quiescent=quiescent)


def rollback_transaction(database):
    """Roll back once and return exact ``True`` only for a definite rollback.

    A normal return means the pinned driver issued ``rollback`` and started a
    fresh transaction; the marker proves the same connection and cursor were
    live. Queued ``after_rollback`` callbacks run first and any failure makes
    the result ``False``. Because pinned ``rollback`` starts the fresh
    transaction before those callbacks run, ``transaction_writes`` must also be
    zero afterwards: a callback that writes leaves open work the request-end
    commit could persist, so it is not a safe cleanup. Raw-cursor writes are
    outside this proof and remain the caller's evidence. ``False`` never claims
    the rollback happened, and the caller must escalate unconfirmed cleanup
    rather than retry or answer normally.
    """
    if not _attempt(database, "rollback", "after_rollback", quiescent=False):
        return False
    return getattr(database, "transaction_writes", None) == 0


_REGISTRATION_CACHE_DOCTYPES = frozenset({"Patient", "Customer", "Contact"})
_MAX_REGISTRATION_CALLBACKS = 256
_MAX_REALTIME_EVENTS = 256


def _nested_codes(code):
    for value in code.co_consts:
        if isinstance(value, CodeType):
            yield value
            yield from _nested_codes(value)


def _registration_callback_catalog(frappe):
    """Authenticate the pinned Frappe callbacks from their installed modules."""
    try:
        document = import_module("frappe.model.document")
        realtime = import_module("frappe.realtime")
        clear_document_cache = document.clear_document_cache
        flush = realtime.flush_realtime_log
        clear = realtime.clear_realtime_log
        publish = realtime.publish_realtime
        outer = clear_document_cache.__code__
        if (
            type(clear_document_cache) is not FunctionType
            or clear_document_cache.__module__ != document.__name__
            or clear_document_cache.__name__ != "clear_document_cache"
            or outer.co_argcount != 2
            or outer.co_varnames[:2] != ("doctype", "name")
            or not {"after_commit", "after_rollback", "add"}.issubset(outer.co_names)
        ):
            return None
        closures = [
            code for code in _nested_codes(outer) if code.co_name == "clear_in_redis"
        ]
        if len(closures) != 1:
            return None
        cache_code = closures[0]
        if (
            cache_code.co_argcount != 0
            or set(cache_code.co_freevars) != {"doctype", "name"}
            or not {"cache", "delete_value", "get_document_cache_key"}.issubset(
                cache_code.co_names
            )
        ):
            return None
        for function, name, module in (
            (flush, "flush_realtime_log", realtime),
            (clear, "clear_realtime_log", realtime),
        ):
            if (
                type(function) is not FunctionType
                or function.__module__ != module.__name__
                or function.__name__ != name
            ):
                return None
        if (
            type(publish) is not FunctionType
            or publish.__module__ != realtime.__name__
            or publish.__name__ != "publish_realtime"
            or not {
                "flush_realtime_log",
                "clear_realtime_log",
                "_realtime_log",
            }.issubset(publish.__code__.co_names)
            or "after_commit" not in publish.__code__.co_varnames
            or not {"_realtime_log", "emit_via_redis", "clear_realtime_log"}.issubset(
                flush.__code__.co_names
            )
            or (
                "_realtime_log" not in clear.__code__.co_names
                and "_realtime_log" not in clear.__code__.co_consts
            )
        ):
            return None
        if getattr(frappe, "realtime", None) is not realtime:
            return None
        return {
            "cache_code": cache_code,
            "cache_globals": document.__dict__,
            "flush": flush,
            "clear": clear,
        }
    except Exception:
        return None


def _cache_callback(callback, cache_code, cache_globals):
    if (
        type(callback) is not FunctionType
        or callback.__code__ is not cache_code
        or callback.__globals__ is not cache_globals
    ):
        return False
    closure = callback.__closure__
    if closure is None or len(closure) != len(cache_code.co_freevars):
        return False
    try:
        values = {
            name: cell.cell_contents
            for name, cell in zip(cache_code.co_freevars, closure, strict=True)
        }
    except Exception:
        return False
    doctype = values.get("doctype")
    name = values.get("name")
    return (
        doctype in _REGISTRATION_CACHE_DOCTYPES
        and isinstance(name, str)
        and 0 < len(name) <= 140
        and name == name.strip()
        and not any(ord(char) < 32 or ord(char) == 127 for char in name)
    )


def _link_count_callback(callback):
    module_name = "frappe.model.utils.link_count"
    name = "flush_local_link_count"
    if (
        type(callback) is not FunctionType
        or callback.__module__ != module_name
        or callback.__name__ != name
        or callback.__qualname__ != name
    ):
        return False

    module = import_module(module_name)
    code = callback.__code__
    return (
        callback is module.flush_local_link_count
        and module.__name__ == module_name
        and callback.__globals__ is module.__dict__
        and code.co_filename == module.__file__
        and code.co_name == name
        and code.co_argcount == code.co_kwonlyargcount == 0
        and callback.__closure__ is None
        and "_link_count" in code.co_consts
        and {"frappe", "local", "cache", "get_value", "set_value"}.issubset(code.co_names)
    )


def _valid_realtime_log(log):
    if type(log) is not list or len(log) > _MAX_REALTIME_EVENTS:
        return False
    for item in log:
        if type(item) is not list or len(item) != 3:
            return False
        event, message, room = item
        if (
            not isinstance(event, str)
            or not event
            or len(event) > 140
            or (message is not None and type(message) is not dict)
            or (room is not None and not isinstance(room, str))
        ):
            return False
    return True


def commit_registration_write(frappe):
    """Commit Tx B only after fencing native callbacks and queued realtime data.

    The only retained callbacks are exact installed Frappe document-cache
    closures for bounded named Patient/Customer/Contact documents. Known
    realtime flush/clear callbacks and their validated request-local event log
    are removed so no event can broadcast native identifiers after registration.
    The native sampled link-count flush is removed so it cannot persist metadata.
    """
    try:
        database = frappe.db
        queues = _queues(database)
        catalog = _registration_callback_catalog(frappe)
        if queues is None or catalog is None:
            return False
        if queues["before_commit"][1] or queues["before_rollback"][1]:
            return False
        after_commit = queues["after_commit"][1]
        after_rollback = queues["after_rollback"][1]
        if (
            len(after_commit) > _MAX_REGISTRATION_CALLBACKS
            or len(after_rollback) > _MAX_REGISTRATION_CALLBACKS
        ):
            return False

        flush_count = 0
        clear_count = 0
        link_count_flush = None
        for callback in after_commit:
            if callback is catalog["flush"]:
                flush_count += 1
            elif not _cache_callback(
                callback, catalog["cache_code"], catalog["cache_globals"]
            ):
                if link_count_flush is not None or not _link_count_callback(callback):
                    return False
                link_count_flush = callback
        for callback in after_rollback:
            if callback is catalog["clear"]:
                clear_count += 1
            elif not _cache_callback(
                callback, catalog["cache_code"], catalog["cache_globals"]
            ):
                return False
        if flush_count > 1 or clear_count > 1 or flush_count != clear_count:
            return False

        local = frappe.local
        missing = object()
        log = getattr(local, "_realtime_log", missing)
        if log is missing:
            if flush_count or clear_count:
                return False
        elif (
            not _valid_realtime_log(log)
            or flush_count != 1
            or clear_count != 1
        ):
            return False

        # Mutate only after the full four-queue and local-log checks succeed.
        if flush_count:
            after_commit.remove(catalog["flush"])
            after_rollback.remove(catalog["clear"])
        if log is not missing:
            delattr(local, "_realtime_log")
        if link_count_flush is not None:
            after_commit.remove(link_count_flush)
        return _attempt(database, "commit", "after_commit", quiescent=False)
    except Exception:
        return False
