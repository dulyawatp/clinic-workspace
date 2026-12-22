"""Unwired issue admission on the caller's live transaction; never commits."""

from contextlib import contextmanager
from dataclasses import dataclass

from clinic_ui.runtime import cashier_posting_guard as guard
from clinic_ui.runtime.cashier_billing_handoff_store import BillingHandoffStore


def _database(context):
    return getattr(getattr(context.gateway, "frappe", None), "db", None)


def _connection(context):
    return getattr(_database(context), "_conn", None)


def _check_live(context, evidence, connection, live_scope):
    scope = live_scope()
    if (
        guard.current_context() is not context
        or context.evidence is not evidence
        or not isinstance(scope, dict)
        or not evidence.scope.matches(
            scope.get("gateway"), scope.get("actor"), scope.get("site"),
            scope.get("company"), scope.get("request"), scope.get("transaction"),
        )
        or connection is None
        or scope.get("transaction") is connection
        or scope.get("transaction") is _database(context)
        or _connection(context) is not connection
    ):
        raise guard.PostingDenied("issue admission scope changed")
    return scope


@dataclass(frozen=True)
class _IssueAdmission:
    context: object
    evidence: guard.ReviewedPosting
    connection: object
    live_scope: object
    document: object

    def check_live(self):
        return _check_live(self.context, self.evidence, self.connection, self.live_scope)


def _require_issue_admission(context, document):
    admission = getattr(context, "_issue_admission", None)
    if (
        not isinstance(admission, _IssueAdmission)
        or guard.current_context() is not context
        or context.operation != "issue" or context._mixed
        or admission.context is not context
        or admission.evidence is not context.evidence
        or admission.connection is not _connection(context)
        or admission.document is not document
    ):
        raise guard.PostingDenied("active locked issue admission required")
    return admission


@contextmanager
def _issue_admission(
    *, live_scope, check_authority, handoff_fingerprint, encounter, lab_children,
    rereview, prepare_document,
):
    """Yield the exact new document prepared after locking and native re-review.

    Trusted server use inside an active issue posting context only. ``live_scope``
    must furnish the live request and actual transaction token, not the database
    object or connection as a proxy. Before any read, ``check_authority(None,
    actor)`` must prove current issue authority without a prepared document.
    ``rereview(handoff)`` must use current native reads under the locks, not a
    cache or earlier transaction snapshot: reject missing or extra encounters,
    children, and sources, any competing invoice, and stale evidence; return a
    new full ReviewedPosting. Only then may ``prepare_document(fresh_review)``
    prepare the new native document. Neither callback owns the transaction.
    """
    context = guard.current_context()
    if context.operation != "issue":
        raise guard.PostingDenied("issue posting context required")
    if hasattr(context, "_issue_admission"):
        context._issue_admission = None
        raise guard.PostingDenied("reentrant or replayed issue admission")
    claim = object()
    context._issue_admission = claim

    try:
        from clinic_ui.runtime.cashier_source_locks import lock_visit_sources
        from clinic_ui.runtime.doctor_billing_handoff_source import authorize_shared_handoff_scope

        if not all(callable(callback) for callback in (
            live_scope, check_authority, rereview, prepare_document,
        )) or type(handoff_fingerprint) is not str or not handoff_fingerprint:
            raise guard.PostingDenied("trusted issue admission inputs required")
        evidence = context.evidence
        # A mapped draft is not a current read of competing medication invoices.
        if context._mixed or any(line.reference_type == "Medication Request" for line in evidence.invoice_lines):
            raise guard.PostingDenied("medication sources require current invoice checks")
        connection = _connection(context)

        def check():
            _check_live(context, evidence, connection, live_scope)
            if (
                context._issue_admission is not claim
                or getattr(context, "_native_boundary_binding", None) is not None
            ):
                raise guard.PostingDenied("issue admission was interrupted")

        check()
        if check_authority(None, context.actor) is not True:
            raise guard.PostingDenied("native issue authority denied")
        check()
        recipient = authorize_shared_handoff_scope(context.gateway, context.actor)
        check()
        if (
            not isinstance(recipient, dict)
            or recipient.get("user") != context.actor
            or recipient.get("site") != context.site
            or recipient.get("company") != context.company
        ):
            raise guard.PostingDenied("shared issue handoff scope mismatch")
        handoff = BillingHandoffStore(connection).read_shared_visit(recipient, evidence.appointment)
        check()
        if handoff is None or handoff.payload_fingerprint != handoff_fingerprint:
            raise guard.PostingDenied("shared issue handoff fingerprint mismatch")
        if any(row.kind == "medication" for row in handoff.rows):
            raise guard.PostingDenied("medication sources require current invoice checks")
        lock_visit_sources(connection, handoff, evidence, encounter, lab_children)
        check()
        fresh = rereview(handoff)
        check()
        if (
            type(fresh) is not guard.ReviewedPosting
            or fresh is evidence
            or type(fresh.scope) is not guard.ReviewScope
            or not fresh.scope.matches(
                context.gateway, context.actor, context.site, context.company,
                context.request, context.transaction,
            )
            or fresh != evidence
        ):
            raise guard.PostingDenied("fresh native issue review changed")
        document = prepare_document(fresh)
        check()
        if document is None:
            raise guard.PostingDenied("native issue preparation returned no document")
        context._issue_admission = _IssueAdmission(context, evidence, connection, live_scope, document)
        yield document
        scope = _require_issue_admission(context, document).check_live()
        _require_issue_admission(context, document)
        binding = getattr(context, "_native_boundary_binding", None)
        if (
            binding is None
            or binding.doc is not document
            or not binding._insert_completed
            or binding.stage != "updated"
            or binding.failed
            or binding.busy
        ):
            raise guard.PostingDenied("issue must complete native insert and submit before exit")
        context.allow_invoice(document, **scope)
        binding._check_callback_state()
    finally:
        context._issue_admission = None


@contextmanager
def _mapped_issue_admission(
    *, live_scope, check_authority, handoff_fingerprint, encounter, lab_children,
):
    """Unwired pairing only; do not use as a posting entry point.

    Mapping runs after source locks but still uses plain reads, which may see an
    earlier transaction snapshot. It does not satisfy the current-native-read
    requirement of an issue caller.
    """
    from clinic_ui.runtime.cashier_estimate import _mapped_issue_pair

    context = guard.current_context()
    pair = None

    def rereview(handoff):
        nonlocal pair
        pair = _mapped_issue_pair(context.gateway, handoff, scope=context.evidence.scope)
        return None if pair is None else pair[0]

    def prepare_document(fresh):
        nonlocal pair
        mapped, pair = pair, None
        return mapped[1] if mapped is not None and fresh is mapped[0] else None

    with _issue_admission(
        live_scope=live_scope, check_authority=check_authority, handoff_fingerprint=handoff_fingerprint,
        encounter=encounter, lab_children=lab_children, rereview=rereview, prepare_document=prepare_document,
    ) as document:
        yield document
