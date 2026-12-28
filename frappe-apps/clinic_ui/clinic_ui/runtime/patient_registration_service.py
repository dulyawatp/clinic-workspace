"""Dormant, port-injected orchestration for Patient registration.

Ports must supply an authorized preflight context, exact operation-key lookup,
the RegistrationStore interface, and transaction callbacks. The callbacks own
physical commits/rollback and must return exact ``True`` only after their named
guarantees: Tx A claim commit, Tx B reauthorization/settings recheck, staged
native write plus verified side effects/receipt, Tx B commit, and safe cleanup.
"""

from dataclasses import dataclass
from datetime import datetime

from clinic_ui.core import production_patient_ref
from clinic_ui.core.patient_registration_ack import (
    issue_duplicate_ack,
    issue_generation_duplicate_ack,
    validate_duplicate_ack,
    validate_generation_duplicate_ack,
)
from clinic_ui.core.patient_write import (
    MAX_PATIENT_ID_LENGTH,
    OPERATION_KEY_RE,
    operation_digest,
    validate_registration_create,
)
from clinic_ui.runtime.patient_registration_dispatch import (
    UnsafeRegistrationTransaction,
    dispatch_registration,
)
from clinic_ui.runtime.patient_registration_receipt import read_receipt_reference
from clinic_ui.endpoints import production_read
from clinic_ui.runtime.patient_registration_store import (
    RegistrationOperation,
    RegistrationReceipt,
)
from clinic_ui.runtime.patient_duplicate_review import (
    require_current_generation,
    review_native_contacts,
    review_native_contacts_with_generation,
)
from clinic_ui.runtime.production_read_gateway import patient_creation


_REASONS = frozenset(("mobile", "email", "both"))
_SEALED_REFERENCE_PREFIX = production_patient_ref.PREFIX


@dataclass(frozen=True, slots=True, repr=False)
class RegistrationContext:
    """Server-derived authorization, identity and secrets for one request."""

    site: str
    actor: str
    session_identity: str
    operation_secret: bytes
    clinic_authorized: bool
    csrf_authorized: bool
    settings_allowed: bool
    owner_only: bool = False


def _result(status, **values):
    return {"status": status, **values}


def _rejected(code="unavailable"):
    return _result("rejected", code=code)


def _text(value, maximum):
    return (
        isinstance(value, str)
        and bool(value)
        and len(value) <= maximum
        and value == value.strip()
        and not any(ord(character) < 32 or ord(character) == 127 for character in value)
    )


def _load_context(port, *, status=False):
    try:
        method = getattr(port, "preflight_status" if status else "preflight_registration", None)
        if not callable(method):
            return None
        context = method()
        if type(context) is not RegistrationContext:
            return None
        if (
            not _text(context.site, 140)
            or not _text(context.actor, 140)
            or not _text(context.session_identity, 512)
            or not isinstance(context.operation_secret, bytes)
            or len(context.operation_secret) < 32
            or context.clinic_authorized is not True
            or context.csrf_authorized is not True
            or context.settings_allowed is not True
            or type(context.owner_only) is not bool
        ):
            return None
        if not _context_is_current(port, context, require_create=not status):
            return None
        return context
    except Exception:
        return None


def _context_is_current(port, context, *, require_create):
    try:
        gateway = port.gateway
        frappe = gateway.frappe
        return (
            gateway.site == context.site
            and frappe.session.user == context.actor
            and port.session_identity() == context.session_identity
            and (
                not require_create
                or gateway.native_patient_can_create() is True
            )
        )
    except Exception:
        return False


def _gender_exists(port, payload):
    """Require the validated sex to resolve to one existing native Gender."""
    try:
        return port.gateway.native_gender_exists(payload["fields"]["sex"]) is True
    except Exception:
        return False


def _validated_payload(body, context, *, ordinary=False):
    try:
        payload = validate_registration_create(body, ordinary=ordinary)
        digest = operation_digest(context.operation_secret, payload)
        bound = RegistrationOperation(
            context.site,
            context.actor,
            "create",
            payload["operation_key"],
            digest,
        )
        return payload, bound
    except Exception:
        return None, None


def _candidate_set(port, context, payload):
    if not _context_is_current(port, context, require_create=True):
        return None
    try:
        matches = review_native_contacts(
            port.gateway.frappe,
            payload["fields"],
            owner_only=context.owner_only,
        )
        if not isinstance(matches, (tuple, list)) or len(matches) > 5:
            return None
        ids = set()
        for match in matches:
            if (
                not isinstance(match, dict)
                or not _text(match.get("patient_id"), MAX_PATIENT_ID_LENGTH)
                or match.get("reason") not in _REASONS
                or not isinstance(match.get("contact"), str)
                or match["patient_id"] in ids
            ):
                return None
            ids.add(match["patient_id"])
        if not _context_is_current(port, context, require_create=True):
            return None
        return tuple(matches)
    except Exception:
        return None


def _ack_candidates(matches):
    return tuple(
        {"patient_id": match["patient_id"], "reason": match["reason"]}
        for match in matches
    )


def _workspace_reference(port, context, native_patient_id, saved_creation):
    try:
        gateway = port.gateway
        if gateway.site != context.site or gateway.frappe.session.user != context.actor:
            return None
        reference = read_receipt_reference(
            gateway,
            native_patient_id=native_patient_id,
            saved_creation=saved_creation,
        )
        if (
            not isinstance(reference, str)
            or not reference.startswith(_SEALED_REFERENCE_PREFIX)
            or len(reference) > 808
        ):
            return None
        decoded = production_patient_ref.decode(
            production_read.patient_ref_key(gateway),
            context.site,
            reference,
        )
        if decoded != (native_patient_id, saved_creation):
            return None
        return reference
    except Exception:
        return None


def _masked_review_candidate(match, reference):
    # A "both" match carries mobile evidence from the adapter.
    evidence = "masked_email" if match["reason"] == "email" else "masked_mobile"
    return {
        "workspace_patient_id": reference,
        evidence: match["contact"],
        "reason": match["reason"],
    }


def _review_response(port, context, bound, matches):
    try:
        token = issue_duplicate_ack(
            context.operation_secret,
            context.site,
            context.actor,
            bound.digest,
            _ack_candidates(matches),
        )
        candidates = []
        for match in matches:
            creation = patient_creation(port.gateway, match["patient_id"])
            if not isinstance(creation, datetime) or creation.tzinfo is not None:
                return None
            reference = _workspace_reference(
                port, context, match["patient_id"], creation
            )
            if reference is None:
                return None
            candidates.append(_masked_review_candidate(match, reference))
        return _result(
            "review",
            candidates=tuple(candidates),
            acknowledgement=token,
        )
    except Exception:
        return None


def _ordinary_duplicate_evidence(
    port, context, payload, bound, *, acknowledgement=None, require_empty=False,
):
    """Fresh ordinary review DTO, exact acceptance bool, or None if unavailable."""
    try:
        if context.owner_only is not False or not _context_is_current(port, context, require_create=True):
            return None
        gateway = port.gateway
        frappe = gateway.frappe
        matches = review_native_contacts_with_generation(frappe, payload["fields"])
        if not _context_is_current(port, context, require_create=True):
            return None
        ack_context = (context.operation_secret, context.site, context.actor, bound.digest)
        if acknowledgement is not None:
            return validate_generation_duplicate_ack(*ack_context, matches, acknowledgement)
        if require_empty:
            return type(matches) is tuple and not matches
        if not matches:
            return True
        token = issue_generation_duplicate_ack(*ack_context, matches)
        key = production_read.patient_ref_key(gateway)
        candidates = []
        for match in matches:
            name, generation = match["patient_id"], match["generation"]
            if not frappe.has_permission("Patient", ptype="read", doc=name, user=context.actor):
                return None
            if gateway.native_patient_view(name) is None:
                return None
            require_current_generation(frappe, name, generation)
            reference = production_patient_ref.encode(key, context.site, name, generation)
            candidates.append(_masked_review_candidate(match, reference))
        if not _context_is_current(port, context, require_create=True):
            return None
        return _result("review", candidates=tuple(candidates), acknowledgement=token)
    except Exception:
        return None


class _DispatchPort:
    """Bind dispatcher callbacks to the validated payload and live context."""

    def __init__(self, port, context, payload, bound, acknowledgement):
        self.port = port
        self.context = context
        self.payload = payload
        self.bound = bound
        self.acknowledgement = acknowledgement

    @property
    def store(self):
        return self.port.store

    def claim_pending(self, bound):
        return self.port.claim_pending(bound)

    def commit_claim(self, bound):
        return self.port.commit_claim(bound)

    def lock_pending(self, bound):
        return self.port.lock_pending(bound)

    def reauthorize(self, bound):
        return (
            self.port.reauthorize(bound, self.context) is True
            and _context_is_current(self.port, self.context, require_create=True)
        )

    def recheck_settings(self, bound):
        return (
            self.port.recheck_settings(bound, self.context) is True
            and _gender_exists(self.port, self.payload)
        )

    def recheck_duplicates(self, bound):
        fresh = _candidate_set(self.port, self.context, self.payload)
        if fresh is None:
            return False
        if self.acknowledgement is None:
            return not fresh
        if not fresh:
            return False
        return validate_duplicate_ack(
            self.context.operation_secret,
            self.context.site,
            self.context.actor,
            bound.digest,
            _ack_candidates(fresh),
            self.acknowledgement,
        )

    def stage_write_and_receipt(self, bound):
        return self.port.stage_write_and_receipt(
            bound, self.payload, self.context
        ) is True

    def commit_write(self, bound):
        return self.port.commit_write(bound)

    def rollback(self, bound):
        return self.port.rollback(bound)


class _OrdinaryDispatchPort(_DispatchPort):
    def recheck_duplicates(self, bound):
        return self.port.recheck_duplicates(bound, self._fresh_duplicate_evidence)

    def _fresh_duplicate_evidence(self, bound):
        return _ordinary_duplicate_evidence(
            self.port, self.context, self.payload, bound,
            acknowledgement=self.acknowledgement,
            require_empty=self.acknowledgement is None,
        ) is True


def _receipt(port, bound):
    try:
        receipt = port.store.read_receipt(bound)
        return receipt if type(receipt) is RegistrationReceipt else None
    except Exception:
        return None


def _committed_result(port, context, receipt, *, disclose_native_id):
    reference = _workspace_reference(
        port,
        context,
        receipt.native_patient_id,
        receipt.patient_creation,
    )
    if reference is None:
        return _result("status_only")
    result = _result("committed", workspace_patient_id=reference)
    if disclose_native_id:
        result["native_patient_id"] = receipt.native_patient_id
    return result


def register_patient(port, body, *, duplicate_ack=None):
    """Review duplicates then dispatch exactly once through a caller-owned port."""
    context = _load_context(port)
    if context is None:
        return _rejected()
    payload, bound = _validated_payload(body, context)
    if payload is None:
        return _rejected("invalid")
    if not _gender_exists(port, payload):
        return _rejected("invalid")
    try:
        key_state = port.lookup_key(bound)
        if key_state == "conflict":
            return _rejected("conflict")
        if key_state == "same":
            receipt = _receipt(port, bound)
            if receipt is None:
                return _result("status_only")
            return _committed_result(
                port, context, receipt, disclose_native_id=False
            )
        if key_state != "new":
            # An unknown lookup cannot exclude a prior claim, so only status
            # reconciliation may proceed.
            return _result("status_only")
    except Exception:
        return _result("status_only")

    matches = _candidate_set(port, context, payload)
    if matches is None:
        return _rejected()
    if matches:
        if duplicate_ack is None:
            response = _review_response(port, context, bound, matches)
            return response if response is not None else _rejected()
        if not validate_duplicate_ack(
            context.operation_secret,
            context.site,
            context.actor,
            bound.digest,
            _ack_candidates(matches),
            duplicate_ack,
        ):
            return _rejected()
    elif duplicate_ack is not None:
        return _rejected()

    dispatch_port = _DispatchPort(
        port, context, payload, bound, duplicate_ack
    )
    try:
        result = dispatch_registration(bound, dispatch_port)
    except UnsafeRegistrationTransaction:
        raise
    except Exception:
        return _result("status_only")
    if result == "conflict":
        return _rejected("conflict")
    if result != "committed":
        return _result("status_only")
    receipt = _receipt(port, bound)
    if receipt is None:
        return _result("status_only")
    return _committed_result(port, context, receipt, disclose_native_id=True)


def register_ordinary_patient(port, binding, body, *, duplicate_ack=None):
    """Dormant ordinary create path for an exact server-bound operation."""
    # The gate imports RegistrationContext from this module.
    from clinic_ui.endpoints.patient_registration_gate import _valid_ordinary_binding

    if not _valid_ordinary_binding(binding):
        return _rejected()
    context = _load_context(port)
    if context is not binding.context:
        return _rejected()
    payload, normalized_operation = _validated_payload(body, context, ordinary=True)
    if payload is None:
        return _rejected("invalid")
    bound = binding.operation
    if normalized_operation != bound:
        return _rejected()
    if not _gender_exists(port, payload):
        return _rejected("invalid")
    try:
        key_state = port.lookup_key(bound)
        if key_state == "conflict":
            return _rejected("conflict")
        if key_state == "same":
            receipt = _receipt(port, bound)
            if receipt is None:
                return _result("status_only")
            return _committed_result(port, context, receipt, disclose_native_id=False)
        if key_state != "new":
            return _result("status_only")
    except Exception:
        return _result("status_only")

    evidence = _ordinary_duplicate_evidence(
        port, context, payload, bound, acknowledgement=duplicate_ack,
    )
    if isinstance(evidence, dict) and evidence.get("status") == "review":
        return evidence
    if evidence is not True:
        return _rejected()
    dispatch_port = _OrdinaryDispatchPort(port, context, payload, bound, duplicate_ack)
    try:
        result = dispatch_registration(bound, dispatch_port)
    except UnsafeRegistrationTransaction:
        raise
    except Exception:
        return _result("status_only")
    if result == "conflict":
        return _rejected("conflict")
    if result != "committed":
        return _result("status_only")
    receipt = _receipt(port, bound)
    if receipt is None:
        return _result("status_only")
    return _committed_result(port, context, receipt, disclose_native_id=True)


def registration_status(port, operation_key):
    """Read status by exact site/actor/key only; never dispatch or expose native ID."""
    context = _load_context(port, status=True)
    if (
        context is None
        or not isinstance(operation_key, str)
        or OPERATION_KEY_RE.fullmatch(operation_key) is None
        or operation_key.startswith("clinic-ui-")
    ):
        return _rejected()
    try:
        if not _context_is_current(port, context, require_create=False):
            return _rejected()
        if port.authorize_status(context, operation_key) is not True:
            return _rejected()
        receipt = port.store.read_status_receipt(
            site=context.site,
            actor=context.actor,
            operation_key=operation_key,
        )
    except Exception:
        return _rejected()
    if type(receipt) is not RegistrationReceipt:
        return _result("status_only")
    reference = _workspace_reference(
        port,
        context,
        receipt.native_patient_id,
        receipt.patient_creation,
    )
    if reference is None:
        return _result("status_only")
    return _result("committed", workspace_patient_id=reference)
