"""Private decisions for native User-to-Contact jobs; neither authorizes a write."""

from dataclasses import dataclass
from enum import Enum

_METHOD = "frappe.core.doctype.user.user.create_contact"


class _Protection(Enum):
    NEVER_ENROLLED = "never_enrolled"
    PROTECTED = "protected"


class _Lookup(Enum):
    MISS = "miss"


class _Scope(Enum):
    BYPASS = "bypass"
    BLOCKED = "blocked"
    PROTECTED = "protected_needs_further_validation"


@dataclass(frozen=True, repr=False)
class _Binding:
    user_name: str
    user_creation: str
    contact_name: str
    contact_creation: str


@dataclass(frozen=True, repr=False)
class _ScopeDecision:
    scope: _Scope
    binding: _Binding | None = None
    queued_email: str | None = None


@dataclass(frozen=True, repr=False)
class _UserSnapshot:
    name: str
    email: str
    creation: str
    modified: str
    first_name: str
    last_name: str | None
    gender: str | None
    phone: str | None
    mobile_no: str | None


def _present_text(value):
    return type(value) is str and bool(value.strip())


def _valid_binding(binding):
    return type(binding) is _Binding and all(
        _present_text(value) for value in (
            binding.user_name, binding.user_creation, binding.contact_name, binding.contact_creation,
        )
    )


def _classify_scope(
    *, method, native_job, protection=None, serialized_membership=None,
    queued_name=None, queued_email=None, candidate_name=None, candidate_creation=None,
    is_insert=None, name_hit=None, email_hit=None, reverse_hit=None,
):
    """Classify only the pinned native job from trusted adapter evidence.

    Supply site protection independently of registry availability. On a protected
    site the adapter must resolve all three keys together under locks using native
    lookup semantics. MISS means proven nonmembership, including historical
    evidence; unresolved results (including tombstones) are not misses. Candidate
    name is the actual reverse key even on insert, not a guess or an absent key.
    """
    if native_job is False or (_present_text(method) and method != _METHOD):
        return _ScopeDecision(_Scope.BYPASS)

    blocked = _ScopeDecision(_Scope.BLOCKED)
    if native_job is not True or type(method) is not str or method != _METHOD:
        return blocked

    hits = (name_hit, email_hit, reverse_hit)
    if protection is _Protection.NEVER_ENROLLED:
        if serialized_membership is None and all(hit is None for hit in hits):
            return _ScopeDecision(_Scope.BYPASS)
        return blocked

    if (
        protection is not _Protection.PROTECTED
        or serialized_membership is not True
        or type(is_insert) is not bool
        or not all(_present_text(value) for value in (queued_name, queued_email, candidate_name))
        or (not is_insert and not _present_text(candidate_creation))
    ):
        return blocked
    if all(hit is _Lookup.MISS for hit in hits):
        return _ScopeDecision(_Scope.BYPASS)

    if (
        is_insert
        or not all(_valid_binding(hit) for hit in hits)
        or name_hit != email_hit
        or name_hit != reverse_hit
        or name_hit.user_name != queued_name
        or name_hit.contact_name != candidate_name
        or name_hit.contact_creation != candidate_creation
    ):
        return blocked
    return _ScopeDecision(_Scope.PROTECTED, name_hit, queued_email)


def _valid_snapshot(snapshot):
    return (
        type(snapshot) is _UserSnapshot
        and all(_present_text(value) for value in (
            snapshot.name, snapshot.email, snapshot.creation, snapshot.modified, snapshot.first_name,
        ))
        and all(value is None or type(value) is str for value in (
            snapshot.last_name, snapshot.gender, snapshot.phone, snapshot.mobile_no,
        ))
    )


def _corroborate_snapshot(
    *, scope, queued, current, execution_actor, live_actor, is_insert, contact_name, contact_creation,
):
    """Compare explicit snapshots against scope and live, locked identities.

    Actor must come from trustworthy execution evidence, not session fallback.
    Use lossless, comparable timestamp strings and exact text, without email
    normalization. A match still needs linkage, delta and worker-side gates.
    """
    if (
        type(scope) is not _ScopeDecision
        or scope.scope is not _Scope.PROTECTED
        or not _valid_binding(scope.binding)
        or not _present_text(scope.queued_email)
    ):
        return False
    binding = scope.binding
    return (
        is_insert is False
        and _present_text(execution_actor)
        and _present_text(live_actor)
        and live_actor == execution_actor
        and _present_text(contact_name)
        and _present_text(contact_creation)
        and contact_name == binding.contact_name
        and contact_creation == binding.contact_creation
        and _valid_snapshot(queued)
        and _valid_snapshot(current)
        and queued == current
        and queued.name == binding.user_name
        and queued.creation == binding.user_creation
        and queued.email == scope.queued_email
    )
