"""Narrow adapter for reviewed cashier writes at the native persistence edge.

This module deliberately performs no database or transaction management.
"""

from clinic_ui.runtime import cashier_posting_guard as guard
from clinic_ui.runtime.cashier_issue_admission import _require_issue_admission

_MISSING = object()


class NativeBoundaryDenied(guard.PostingDenied):
    """The native write did not satisfy the bound cashier operation."""


def _get(doc, key, default=None):
    return doc.get(key, default) if isinstance(doc, dict) else getattr(doc, key, default)


def _docstatus(doc, expected):
    value = _get(doc, "docstatus")
    return isinstance(value, int) and not isinstance(value, bool) and value == expected


class CashierPostingBoundary:
    """Bind one new native document and mediate its insert/update sequence.

    ``live_scope`` returns the guard's live scope keyword arguments.
    ``check_authority`` is a trusted server callback, invoked on every write.
    For receive, ``read_invoice`` must return a fresh trusted locked invoice.
    """

    def __init__(
        self, doc, *, actor, live_scope, check_authority, read_invoice=None,
        read_persisted_document=None,
    ):
        self.context = guard.current_context()
        existing = getattr(self.context, "_native_boundary_binding", None)
        if existing is not None:
            if existing.busy:
                existing.failed = True
            self._deny("posting context already has a native document binding")
        if actor != self.context.actor:
            self._deny("actor does not match active posting context")
        self.doc = doc
        self._document_identity = doc
        self._name = _get(doc, "name")
        if (
            not isinstance(self._name, str)
            or not self._name.strip()
            or self._name != self._name.strip()
        ):
            self._deny("native document must have a generated name")
        self.actor = actor
        self.live_scope = live_scope
        self.check_authority = check_authority
        self.read_invoice = read_invoice
        self.read_persisted_document = read_persisted_document
        self.stage = "new"
        self._insert_completed = False
        self.busy = False
        self.failed = False
        self.context._native_boundary_binding = self
        if not callable(live_scope) or not callable(check_authority):
            self._deny("trusted live scope and authority checks required")
        if self.context.operation == "receive" and not callable(read_invoice):
            raise NativeBoundaryDenied("fresh locked invoice reader required")
        if not callable(read_persisted_document):
            self._deny("trusted persisted-document reader required")

    def _deny(self, message):
        if self.context.operation == "issue":
            self.context._issue_admission = None
        raise NativeBoundaryDenied(message)

    def _assert_live_scope(self):
        if guard.current_context() is not self.context:
            raise NativeBoundaryDenied("posting context is no longer current")
        scope = self.live_scope()
        self._check_callback_state()
        if not isinstance(scope, dict):
            raise NativeBoundaryDenied("invalid live scope")
        if (
            scope.get("gateway") is not self.context.gateway
            or scope.get("actor") != self.context.actor
            or scope.get("site") != self.context.site
            or scope.get("company") != self.context.company
            or scope.get("request") is not self.context.request
            or scope.get("transaction") is not self.context.transaction
        ):
            raise NativeBoundaryDenied("live scope does not match active posting context")
        return scope

    def _authorize(self):
        scope = self._assert_live_scope()
        self._check_binding()
        if self.check_authority(self.doc, self.actor) is not True:
            raise NativeBoundaryDenied("native authority denied")
        self._check_callback_state()
        if self.context.operation == "receive":
            invoice = self.read_invoice()
            self._check_callback_state()
        else:
            invoice = None
        if self.context.operation == "issue":
            self._check_issue_scope()
            self.context.allow_invoice(self.doc, **scope)
        else:
            self.context.allow_payment(self.doc, invoice, **scope)
        for field in ("owner", "modified_by"):
            if _get(self.doc, field) != self.actor:
                raise NativeBoundaryDenied("native actor attribution mismatch")

    def _check_issue_scope(self):
        _require_issue_admission(self.context, self.doc).check_live()
        _require_issue_admission(self.context, self.doc)
        self._check_callback_state()

    def _check_binding(self):
        if (
            self.doc is not self._document_identity
            or getattr(self.context, "_native_boundary_binding", None) is not self
            or self.failed
            or self.actor != self.context.actor
            or _get(self.doc, "name") != self._name
        ):
            raise NativeBoundaryDenied("bound document identity changed")
        if any(_get(self.doc, field) != self.actor for field in ("owner", "modified_by")):
            raise NativeBoundaryDenied("native actor attribution mismatch")

    def _check_callback_state(self):
        self._check_binding()
        if self.stage == "new" and not self._insert_completed:
            if _get(self.doc, "__islocal") is not True or not _docstatus(self.doc, 0):
                raise NativeBoundaryDenied("insert stage changed during callback")
        elif self.stage == "new":
            if (
                _get(self.doc, "__islocal") is not False
                or not _docstatus(self.doc, 0)
                or _get(self.doc, "_action") == "submit"
            ):
                raise NativeBoundaryDenied("insert completion stage changed during callback")
        else:
            local = _get(self.doc, "__islocal", _MISSING)
            if (
                _get(self.doc, "_action") != "submit"
                or (local is not _MISSING and local is not False)
                or not _docstatus(self.doc, 1)
            ):
                raise NativeBoundaryDenied("submit stage changed during callback")

    def _write(self, operation, writer, *, ignore_if_duplicate=False):
        issue = self.context.operation == "issue"
        if self.busy:
            self.failed = True
            self._deny("reentrant persistence attempt")
        if ignore_if_duplicate is not False:
            self._deny("duplicate suppression is forbidden")
        if not callable(writer) or self.failed:
            self._deny("reentry, replay or failed write")
        self.busy = True
        completed = False
        try:
            self._check_binding()
            if issue:
                _require_issue_admission(self.context, self.doc)
            if operation == "insert":
                if self.stage != "new" or _get(self.doc, "__islocal") is not True:
                    raise NativeBoundaryDenied("insert must start with a local document")
                if not _docstatus(self.doc, 0):
                    raise NativeBoundaryDenied("insert must be draft")
            elif operation == "update":
                if self.stage != "inserted":
                    raise NativeBoundaryDenied("update requires successful insert")
                if _get(self.doc, "_action") != "submit":
                    raise NativeBoundaryDenied("only submit update is permitted")
                local_value = _get(self.doc, "__islocal", _MISSING)
                if local_value is not _MISSING and local_value is not False:
                    raise NativeBoundaryDenied("update cannot use local document")
                if not _docstatus(self.doc, 1):
                    raise NativeBoundaryDenied("update requires named submitted document")
                self._assert_live_scope()
                if self.check_authority(self.doc, self.actor) is not True:
                    raise NativeBoundaryDenied("native authority denied")
                self._check_binding()
                if issue:
                    self._check_issue_scope()
                persisted = self.read_persisted_document()
                self._check_binding()
                if (
                    _get(self.doc, "_action") != "submit"
                    or (
                        _get(self.doc, "__islocal", _MISSING) is not _MISSING
                        and _get(self.doc, "__islocal", _MISSING) is not False
                    )
                    or not _docstatus(self.doc, 1)
                ):
                    raise NativeBoundaryDenied("submit stage changed during persisted read")
                if (
                    _get(persisted, "doctype") != _get(self.doc, "doctype")
                    or _get(persisted, "name") != _get(self.doc, "name")
                    or _get(persisted, "owner") != self.actor
                    or not _docstatus(persisted, 0)
                ):
                    raise NativeBoundaryDenied("prior persisted draft proof failed")
            else:
                raise NativeBoundaryDenied("unsupported persistence operation")

            self._authorize()
            self._check_binding()
            if operation == "insert":
                if not _docstatus(self.doc, 0) or _get(self.doc, "__islocal") is not True:
                    raise NativeBoundaryDenied("insert stage changed during authorization")
            elif (
                _get(self.doc, "_action") != "submit"
                or (
                    _get(self.doc, "__islocal", _MISSING) is not _MISSING
                    and _get(self.doc, "__islocal", _MISSING) is not False
                )
                or not _docstatus(self.doc, 1)
            ):
                raise NativeBoundaryDenied("submit stage changed during authorization")
            name = _get(self.doc, "name")
            local = _get(self.doc, "__islocal", _MISSING)
            status = _get(self.doc, "docstatus")
            actor_fields = (_get(self.doc, "owner"), _get(self.doc, "modified_by"))
            if issue:
                _require_issue_admission(self.context, self.doc)
            writer(self.doc)
            if self.failed:
                raise NativeBoundaryDenied("nested write attempt invalidated persistence")
            self._check_binding()
            if operation == "insert" and (
                not isinstance(_get(self.doc, "name"), str) or not _get(self.doc, "name")
            ):
                raise NativeBoundaryDenied("native insert did not generate a named document")
            if _get(self.doc, "name") != name:
                raise NativeBoundaryDenied("native document name changed")
            if operation == "insert":
                if _get(self.doc, "__islocal") is not False or not _docstatus(self.doc, 0):
                    raise NativeBoundaryDenied("insert did not finish as native draft")
            elif (
                _get(self.doc, "__islocal", _MISSING) is not local
                or not _docstatus(self.doc, status)
                or _get(self.doc, "_action") != "submit"
            ):
                raise NativeBoundaryDenied("native stage changed during update")
            if actor_fields != (_get(self.doc, "owner"), _get(self.doc, "modified_by")):
                raise NativeBoundaryDenied("native actor attribution changed during write")
            if operation == "insert":
                self._insert_completed = True
            self._authorize()
            self._check_callback_state()
            self.stage = "inserted" if operation == "insert" else "updated"
            completed = True
            return self.doc
        except Exception:
            self.failed = True
            raise
        finally:
            if issue and not completed:
                self.context._issue_admission = None
            self.busy = False

    def insert(self, writer, *, ignore_if_duplicate=False):
        return self._write("insert", writer, ignore_if_duplicate=ignore_if_duplicate)

    def update(self, writer, *, ignore_if_duplicate=False):
        return self._write("update", writer, ignore_if_duplicate=ignore_if_duplicate)
