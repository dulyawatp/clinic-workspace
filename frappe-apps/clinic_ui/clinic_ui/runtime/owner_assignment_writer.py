"""Private durable review store for Owner clinic role assignment.

This is storage only. It is not a route, not an activation, and it performs no
native ``User`` save. The caller authorizes the request, locks and rechecks the
native target, catalog and version, performs the additive native lifecycle and
owns every commit and rollback. Like the reception registration store, this
adapter uses the caller's existing tuple-cursor DB-API connection and its open
transaction: it never connects, never commits, never rolls back and never
retries.

One row is one opaque, expiring review bound to the exact site, actor, target
user, target version, resolved catalog, before-roles, before-profile and the
permitted addition keys. Confirmation consumes it exactly once with an exact
request digest; the outcome is finalized in the caller's transaction so a
rolled-back native save also rolls back the receipt. A read-only outcome lookup
serves lost responses without replaying anything.

Native Frappe proof is still outstanding: ``User.validate`` profile expansion
(``user.py:238-247, 275-290``), automatic user-type/module rewrites
(``user.py:433-459``), disabled-role removal (``user.py:777-781``) and the
post-save cache/realtime/version effects (``document.py:1690-1721``) are not
verified by this module or its offline tests.

Deliberate fail-closed policies at this layer: an empty addition set never
consumes a review, an outcome may never report a removed role, and the applied
outcome must equal the reviewed catalog's native additions exactly.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from clinic_ui.core import owner_clinic_role_assignment as assignment
from clinic_ui.core import role_assignment_review_schema as schema
from clinic_ui.core.text import is_valid_text


PENDING = "pending"
DISPATCHED = "dispatched"
APPLIED = "applied"
UNKNOWN = "unknown"
CLOSED = "closed"
STATES = (PENDING, DISPATCHED, APPLIED, UNKNOWN, CLOSED)

MAX_TEXT = 140
MAX_VERSION = 64
MAX_REVIEW_ID = 64
MAX_EVENT_ROLES = 256
MAX_CATALOG_KEYS = 32
MAX_ROLES_PER_KEY = 32
MAX_PROFILES = 32
MAX_CATALOG_JSON = 8192
MAX_ROLES_JSON = 8192
MAX_PROFILE_JSON = 2048
MAX_ALLOWED_JSON = 4096
MAX_OUTCOME_JSON = 8192
# A review is a short-lived confirmation token, not a durable intent.
MAX_REVIEW_LIFETIME = timedelta(minutes=30)
REVIEW_ID_RE = re.compile(r"[0-9a-f]{64}")
OUTCOME_KEYS = frozenset({
    "reviewId", "userId", "requestedAdditions", "beforeRoles", "afterRoles",
    "added", "removed", "beforeProfile", "afterProfile", "version",
})
PROFILE_KEYS = frozenset({"role_profile_name", "role_profiles"})

_SELECT = """
SELECT site, actor, review_id, target_user, target_version, catalog_digest,
       catalog_json, roles_json, profile_json, profile_digest,
       allowed_keys_json, state, expires_at, request_digest,
       requested_additions_json, outcome_json, receipt_modified,
       creation, modified
FROM `clinic_ui_role_assignment_review`
WHERE site = BINARY %s AND actor = BINARY %s AND review_id = BINARY %s
LIMIT 2
"""
_INSERT = """
INSERT INTO `clinic_ui_role_assignment_review`
    (site, actor, review_id, target_user, target_version, catalog_digest,
     catalog_json, roles_json, profile_json, profile_digest,
     allowed_keys_json, state, expires_at, request_digest,
     requested_additions_json, outcome_json, receipt_modified, creation,
     modified)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'pending', %s,
        NULL, NULL, NULL, NULL, %s, %s)
"""
_CLAIM = """
UPDATE `clinic_ui_role_assignment_review`
SET state = 'dispatched', request_digest = %s,
    requested_additions_json = %s, modified = UTC_TIMESTAMP(6)
WHERE site = BINARY %s AND actor = BINARY %s AND review_id = BINARY %s
  AND target_user = BINARY %s AND target_version = BINARY %s
  AND catalog_digest = BINARY %s AND profile_digest = BINARY %s
  AND state = BINARY 'pending' AND request_digest IS NULL
  AND requested_additions_json IS NULL AND outcome_json IS NULL
   AND receipt_modified IS NULL AND expires_at > UTC_TIMESTAMP(6)
"""
_CLOSE_UNUSED = """
UPDATE `clinic_ui_role_assignment_review`
SET state = 'closed', receipt_modified = UTC_TIMESTAMP(6),
    modified = UTC_TIMESTAMP(6)
WHERE site = BINARY %s AND actor = BINARY %s AND review_id = BINARY %s
  AND state = BINARY 'pending' AND request_digest IS NULL
  AND requested_additions_json IS NULL AND outcome_json IS NULL
  AND receipt_modified IS NULL AND expires_at <= UTC_TIMESTAMP(6)
"""
_UTC_NOW = "SELECT UTC_TIMESTAMP(6)"
_FINALIZE_APPLIED = """
UPDATE `clinic_ui_role_assignment_review`
SET state = 'applied', outcome_json = %s, receipt_modified = %s, modified = %s
WHERE site = BINARY %s AND actor = BINARY %s AND review_id = BINARY %s
  AND state = BINARY 'dispatched' AND request_digest = BINARY %s
"""
_FINALIZE_UNKNOWN = """
UPDATE `clinic_ui_role_assignment_review`
SET state = 'unknown', receipt_modified = %s, modified = %s
WHERE site = BINARY %s AND actor = BINARY %s AND review_id = BINARY %s
  AND state = BINARY 'dispatched' AND request_digest = BINARY %s
"""
_OUTCOME_SELECT = _SELECT


class RoleAssignmentReviewUnavailable(RuntimeError):
    """Generic storage refusal without driver, binding or identity details."""


def _unavailable():
    raise RoleAssignmentReviewUnavailable(
        "role assignment review store unavailable"
    ) from None


def canonical_json(value):
    """Canonical JSON used for every stored snapshot and every digest."""
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
        allow_nan=False,
    )


def _digest(value):
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def _encode(value, limit):
    text = canonical_json(value)
    if len(text.encode("utf-8")) > limit:
        _unavailable()
    return text


def _text(value, maximum=MAX_TEXT):
    if not is_valid_text(value, maximum) or value != value.strip():
        _unavailable()
    return value


def _timestamp(value):
    if (
        not isinstance(value, datetime) or value.tzinfo is not None
        or value.year < 1000
    ):
        _unavailable()
    return value


def _roles(value, limit=MAX_ROLES_PER_KEY, *, sort=True):
    if (
        isinstance(value, (str, bytes)) or not isinstance(value, Sequence)
        or len(value) > limit
    ):
        _unavailable()
    names = []
    for role in value:
        names.append(_text(role))
    if len(set(names)) != len(names):
        _unavailable()
    return tuple(sorted(names)) if sort else tuple(names)


def _catalog(value):
    if not isinstance(value, Mapping) or len(value) > MAX_CATALOG_KEYS:
        _unavailable()
    catalog = {}
    total = 0
    for key, roles in value.items():
        key = _text(key)
        catalog[key] = _roles(roles, sort=False)
        if not catalog[key]:
            _unavailable()
        total += len(catalog[key])
        if total > MAX_EVENT_ROLES:
            _unavailable()
    _encode(catalog, MAX_CATALOG_JSON)
    return catalog


def _profile(value):
    if not isinstance(value, Mapping) or set(value) != PROFILE_KEYS:
        _unavailable()
    name = value["role_profile_name"]
    if name is not None:
        name = _text(name)
    profiles = value["role_profiles"]
    if isinstance(profiles, (str, bytes)) or not isinstance(profiles, Sequence):
        _unavailable()
    names = [_text(profile) for profile in profiles]
    if len(set(names)) != len(names) or len(names) > MAX_PROFILES:
        _unavailable()
    snapshot = {"role_profile_name": name, "role_profiles": tuple(sorted(names))}
    _encode(snapshot, MAX_PROFILE_JSON)
    return snapshot


def _allowed_keys(value, catalog):
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        _unavailable()
    keys = []
    for key in value:
        key = _text(key)
        if key not in catalog:
            _unavailable()
        keys.append(key)
    if len(set(keys)) != len(keys):
        _unavailable()
    allowed = tuple(sorted(keys))
    _encode(list(allowed), MAX_ALLOWED_JSON)
    return allowed


def review_reconcile_status(state):
    """Map a persisted state to the endpoint's closed reconcile status."""
    if state == APPLIED:
        return "applied"
    if state == CLOSED:
        return "not_applied"
    return "unknown"


@dataclass(frozen=True, slots=True, repr=False)
class RoleAssignmentReview:
    """One private review snapshot; never a response DTO or log line."""

    site: str
    actor: str
    review_id: str
    target_user: str
    target_version: str
    catalog: dict
    roles: tuple
    profile: dict
    allowed_keys: tuple
    catalog_digest: str
    profile_digest: str
    state: str
    expires_at: datetime
    requested_additions: tuple = ()
    request_digest: str | None = None
    receipt_modified: datetime | None = None

    def __post_init__(self):
        _text(self.site)
        _text(self.actor)
        if (
            not isinstance(self.review_id, str)
            or REVIEW_ID_RE.fullmatch(self.review_id) is None
        ):
            _unavailable()
        _text(self.target_user)
        _text(self.target_version, MAX_VERSION)
        catalog = _catalog(self.catalog)
        roles = _roles(self.roles, MAX_EVENT_ROLES)
        profile = _profile(self.profile)
        allowed = _allowed_keys(self.allowed_keys, catalog)
        if frozenset(allowed) != assignment.assignment_allowed_keys(roles, catalog):
            _unavailable()
        if self.state not in STATES:
            _unavailable()
        _timestamp(self.expires_at)
        additions = _roles(
            self.requested_additions, MAX_CATALOG_KEYS, sort=False,
        )
        if self.state == PENDING:
            if self.request_digest is not None or additions:
                _unavailable()
            if self.receipt_modified is not None:
                _unavailable()
        elif self.state == CLOSED:
            if (
                self.request_digest is not None or additions
                or not isinstance(self.receipt_modified, datetime)
                or self.receipt_modified.tzinfo is not None
            ):
                _unavailable()
        elif (
            not isinstance(self.request_digest, str)
            or REVIEW_ID_RE.fullmatch(self.request_digest) is None
            or not additions
            or not set(additions).issubset(set(allowed))
        ):
            _unavailable()
        if self.catalog_digest != _digest(catalog):
            _unavailable()
        if self.profile_digest != _digest(profile):
            _unavailable()
        for name, value in (
            ("catalog", catalog), ("roles", roles), ("profile", profile),
            ("allowed_keys", allowed), ("requested_additions", additions),
        ):
            object.__setattr__(self, name, value)


@dataclass(frozen=True, slots=True, repr=False)
class RoleAssignmentRequest:
    """The exact confirmation delta, bound to the reviewed scope."""

    site: str
    actor: str
    review_id: str
    target_user: str
    target_version: str
    catalog_digest: str
    additions: tuple

    def __post_init__(self):
        _text(self.site)
        _text(self.actor)
        if (
            not isinstance(self.review_id, str)
            or REVIEW_ID_RE.fullmatch(self.review_id) is None
        ):
            _unavailable()
        _text(self.target_user)
        _text(self.target_version, MAX_VERSION)
        if (
            not isinstance(self.catalog_digest, str)
            or REVIEW_ID_RE.fullmatch(self.catalog_digest) is None
        ):
            _unavailable()
        additions = _roles(self.additions, MAX_CATALOG_KEYS, sort=False)
        object.__setattr__(self, "additions", additions)

    @property
    def digest(self):
        """Bind the exact target, version, catalog and requested catalog keys."""
        return _digest({
            "site": self.site,
            "actor": self.actor,
            "reviewId": self.review_id,
            "userId": self.target_user,
            "version": self.target_version,
            "catalogDigest": self.catalog_digest,
            "additions": list(self.additions),
        })


@dataclass(frozen=True, slots=True, repr=False)
class RoleAssignmentOutcome:
    """Verified native readback for one consumed review."""

    review_id: str
    user_id: str
    requested_additions: tuple
    before_roles: tuple
    after_roles: tuple
    added: tuple
    removed: tuple
    before_profile: dict
    after_profile: dict
    version: str

    def __post_init__(self):
        if (
            not isinstance(self.review_id, str)
            or REVIEW_ID_RE.fullmatch(self.review_id) is None
        ):
            _unavailable()
        _text(self.user_id)
        object.__setattr__(
            self, "requested_additions",
            _roles(self.requested_additions, MAX_CATALOG_KEYS, sort=False),
        )
        for name in ("before_roles", "after_roles", "added", "removed"):
            object.__setattr__(
                self, name, _roles(getattr(self, name), MAX_EVENT_ROLES),
            )
        object.__setattr__(self, "before_profile", _profile(self.before_profile))
        object.__setattr__(self, "after_profile", _profile(self.after_profile))
        _text(self.version, MAX_VERSION)

    @property
    def profile_preserved(self):
        """True only when the exact profile snapshot is unchanged."""
        return self.before_profile == self.after_profile

    def as_result(self):
        return {
            "reviewId": self.review_id,
            "userId": self.user_id,
            "requestedAdditions": list(self.requested_additions),
            "beforeRoles": list(self.before_roles),
            "afterRoles": list(self.after_roles),
            "added": list(self.added),
            "removed": list(self.removed),
            "beforeProfile": {
                "role_profile_name": self.before_profile["role_profile_name"],
                "role_profiles": list(self.before_profile["role_profiles"]),
            },
            "afterProfile": {
                "role_profile_name": self.after_profile["role_profile_name"],
                "role_profiles": list(self.after_profile["role_profiles"]),
            },
            "version": self.version,
        }


@dataclass(frozen=True, slots=True, repr=False)
class ReviewProgress:
    """Read-only lost-response view; never a stored claim."""

    state: str
    outcome: RoleAssignmentOutcome | None

    @property
    def status(self):
        return review_reconcile_status(self.state)


def _outcome(value):
    if not isinstance(value, Mapping) or set(value) != OUTCOME_KEYS:
        _unavailable()
    return RoleAssignmentOutcome(
        review_id=value["reviewId"],
        user_id=value["userId"],
        requested_additions=value["requestedAdditions"],
        before_roles=value["beforeRoles"],
        after_roles=value["afterRoles"],
        added=value["added"],
        removed=value["removed"],
        before_profile=value["beforeProfile"],
        after_profile=value["afterProfile"],
        version=value["version"],
    )


def _decode(text, limit, expected):
    """Accept only canonical, bounded JSON of the expected container type."""
    if not isinstance(text, str) or not text or len(text.encode("utf-8")) > limit:
        return None
    try:
        value = json.loads(text)
    except (TypeError, ValueError):
        return None
    if type(value) is not expected:
        return None
    try:
        if canonical_json(value) != text:
            return None
    except (TypeError, ValueError):
        return None
    return value


def _scope(site, actor, review_id):
    _text(site)
    _text(actor)
    if (
        not isinstance(review_id, str)
        or REVIEW_ID_RE.fullmatch(review_id) is None
    ):
        _unavailable()
    return (site, actor, review_id)


def _read_scope(site, actor, review_id):
    """A malformed read scope is simply not a review; it never opens a cursor."""
    try:
        return _scope(site, actor, review_id)
    except RoleAssignmentReviewUnavailable:
        return None


def _receipt_shape(state, request_digest, requested_additions_json, outcome_json,
                   receipt_modified):
    """Reject contradictory persisted receipts before they can be trusted."""
    if state == PENDING:
        return (
            request_digest is None and requested_additions_json is None
            and outcome_json is None and receipt_modified is None
        )
    if state == CLOSED:
        return (
            request_digest is None and requested_additions_json is None
            and outcome_json is None and isinstance(receipt_modified, datetime)
            and receipt_modified.tzinfo is None
        )
    if _decode(requested_additions_json, MAX_CATALOG_JSON, list) is None:
        return False
    if (
        not isinstance(request_digest, str)
        or REVIEW_ID_RE.fullmatch(request_digest) is None
    ):
        return False
    if state == DISPATCHED:
        return outcome_json is None and receipt_modified is None
    if (
        not isinstance(receipt_modified, datetime)
        or receipt_modified.tzinfo is not None
    ):
        return False
    if state == APPLIED:
        return isinstance(outcome_json, str) and bool(outcome_json)
    if state == UNKNOWN:
        return outcome_json is None
    return False


def _bindings_match(review, request):
    return (
        type(review) is RoleAssignmentReview
        and type(request) is RoleAssignmentRequest
        and request.site == review.site
        and request.actor == review.actor
        and request.review_id == review.review_id
        and request.target_user == review.target_user
        and request.target_version == review.target_version
        and request.catalog_digest == review.catalog_digest
        and bool(request.additions)
        and set(request.additions).issubset(set(review.allowed_keys))
    )


def _outcome_matches(review, request, outcome):
    """Require the exact reviewed delta, unchanged profile and set equality."""
    if type(outcome) is not RoleAssignmentOutcome:
        return False
    native = {
        role
        for key in request.additions
        for role in review.catalog.get(key, ())
    }
    before = set(review.roles)
    return (
        outcome.review_id == review.review_id
        and outcome.user_id == review.target_user
        and tuple(outcome.requested_additions) == tuple(request.additions)
        and set(outcome.before_roles) == before
        and len(outcome.before_roles) == len(before)
        and outcome.before_profile == review.profile
        and outcome.after_profile == review.profile
        and not outcome.removed
        and set(outcome.after_roles) == before | native
        and len(outcome.after_roles) == len(before | native)
        and set(outcome.added) == native - before
        and len(outcome.added) == len(native - before)
        # A real delta must bump the native version. Only an exact duplicate
        # grant, where every reviewed native role was already present, is a
        # no-op that may keep the reviewed version because nothing was saved.
        and (
            outcome.version != review.target_version
            or (native - before) == set()
        )
        and set(native).issubset(set(outcome.after_roles))
    )


class RoleAssignmentReviewStore:
    """Use the live request's existing tuple-cursor connection and its transaction.

    Caller owns schema attestation, authorization, target locking, the native
    save, and every transaction boundary and cleanup. Never connect, use
    Frappe's logging SQL wrapper, commit, roll back or retry here.
    """

    _select = _SELECT
    _insert = _INSERT
    _claim = _CLAIM
    _finalize_applied = _FINALIZE_APPLIED
    _finalize_unknown = _FINALIZE_UNKNOWN
    _outcome_select = _OUTCOME_SELECT
    _close_unused = _CLOSE_UNUSED
    _utc_now = _UTC_NOW

    def __init__(self, connection):
        self._connection = connection

    def _execute(self, sql, params, *, read=False):
        try:
            cursor = self._connection.cursor()
            try:
                cursor.execute(sql, params)
                rows = cursor.fetchall() if read else None
                return cursor.rowcount, rows
            finally:
                cursor.close()
        except Exception:
            _unavailable()

    def _changed(self, sql, params):
        count, _ = self._execute(sql, params)
        return type(count) is int and count == 1

    def schema_ready(self):
        """Attest only the reviewed dedicated DDL; never install it."""
        try:
            count, rows = self._execute(schema.SHOW_CREATE, (), read=True)
            return type(count) is int and count == 1 and schema.reviewed_definition(rows)
        except RoleAssignmentReviewUnavailable:
            return False

    def issue_review(self, *, site, actor, target_user, target_version,
                     catalog, roles, profile, allowed_keys, created_at,
                     expires_at, review_id=None):
        """Insert one pending review bound to the exact resolved snapshot."""
        _scope(site, actor, review_id or "0" * MAX_REVIEW_ID)
        if review_id is not None and (
            not isinstance(review_id, str)
            or REVIEW_ID_RE.fullmatch(review_id) is None
        ):
            _unavailable()
        _text(target_user)
        _text(target_version, MAX_VERSION)
        catalog = _catalog(catalog)
        roles = _roles(roles, MAX_EVENT_ROLES)
        profile = _profile(profile)
        allowed = _allowed_keys(allowed_keys, catalog)
        _timestamp(created_at)
        _timestamp(expires_at)
        if not created_at < expires_at <= created_at + MAX_REVIEW_LIFETIME:
            _unavailable()
        if review_id is None:
            review_id = secrets.token_hex(32)
        review = RoleAssignmentReview(
            site=site, actor=actor, review_id=review_id,
            target_user=target_user, target_version=target_version,
            catalog=catalog, roles=roles, profile=profile,
            allowed_keys=allowed, catalog_digest=_digest(catalog),
            profile_digest=_digest(profile), state=PENDING,
            expires_at=expires_at,
        )
        if not self._changed(self._insert, (
            review.site, review.actor, review.review_id, review.target_user,
            review.target_version, review.catalog_digest,
            _encode(review.catalog, MAX_CATALOG_JSON),
            _encode(list(review.roles), MAX_ROLES_JSON),
            _encode(review.profile, MAX_PROFILE_JSON), review.profile_digest,
            _encode(list(review.allowed_keys), MAX_ALLOWED_JSON),
            review.expires_at, created_at, created_at,
        )):
            _unavailable()
        return review

    def read_review(self, *, site, actor, review_id):
        """Read the exact actor-bound review without a row lock or write."""
        params = _read_scope(site, actor, review_id)
        if params is None:
            return None
        count, rows = self._execute(self._select, params, read=True)
        return self._row(count, rows, params)

    def lock_review(self, *, site, actor, review_id):
        """Read the exact actor-bound review under a row lock."""
        params = _read_scope(site, actor, review_id)
        if params is None:
            return None
        count, rows = self._execute(
            self._select + " FOR UPDATE", params, read=True,
        )
        return self._row(count, rows, params)

    def claim(self, review, request, *, now):
        """Consume the pending review exactly once for the exact request."""
        if not _bindings_match(review, request):
            return False
        if review.state != PENDING:
            return False
        _timestamp(now)
        return self._changed(self._claim, (
            request.digest, _encode(list(request.additions), MAX_CATALOG_JSON),
            review.site, review.actor, review.review_id,
            review.target_user, review.target_version, review.catalog_digest,
            review.profile_digest,
        ))

    def close_unused_review(self, *, site, actor, review_id):
        """Durably close only an expired, still-unclaimed exact review."""
        review = self.lock_review(site=site, actor=actor, review_id=review_id)
        if review is None:
            return None
        if review.state == CLOSED:
            return review
        if review.state != PENDING:
            return None
        count, rows = self._execute(self._utc_now, (), read=True)
        if (
            type(count) is not int or count != 1
            or not isinstance(rows, (list, tuple)) or len(rows) != 1
            or type(rows[0]) is not tuple or len(rows[0]) != 1
        ):
            return None
        db_now = rows[0][0]
        if not isinstance(db_now, datetime) or db_now.tzinfo is not None:
            return None
        if review.expires_at > db_now:
            return None
        if not self._changed(self._close_unused, (
            review.site, review.actor, review.review_id,
        )):
            return None
        return RoleAssignmentReview(
            site=review.site, actor=review.actor, review_id=review.review_id,
            target_user=review.target_user, target_version=review.target_version,
            catalog=review.catalog, roles=review.roles, profile=review.profile,
            allowed_keys=review.allowed_keys, catalog_digest=review.catalog_digest,
            profile_digest=review.profile_digest, state=CLOSED,
            expires_at=review.expires_at, receipt_modified=db_now,
        )

    def finalize_applied(self, review, request, outcome, *, now):
        """Stage the verified exact readback in the caller's transaction."""
        if not _bindings_match(review, request):
            return False
        if type(outcome) is not RoleAssignmentOutcome:
            try:
                outcome = _outcome(outcome)
            except RoleAssignmentReviewUnavailable:
                return False
        if not _outcome_matches(review, request, outcome):
            return False
        _timestamp(now)
        return self._changed(self._finalize_applied, (
            _encode(outcome.as_result(), MAX_OUTCOME_JSON), now, now,
            review.site, review.actor, review.review_id, request.digest,
        ))

    def finalize_unknown(self, review, request, *, now):
        """Stage a consumed-but-unproven terminal in the caller's transaction."""
        if not _bindings_match(review, request):
            return False
        _timestamp(now)
        return self._changed(self._finalize_unknown, (
            now, now, review.site, review.actor, review.review_id,
            request.digest,
        ))

    def read_outcome(self, *, site, actor, review_id):
        """Read-only lost-response view bound to the exact consumed request.

        An ``applied`` row is trusted only when its outcome replays the stored
        review and the exact stored request: same review id, target, before
        roles, both profile representations, requested additions in order, the
        recomputed request digest and the reviewed catalog's native delta.
        """
        params = _read_scope(site, actor, review_id)
        if params is None:
            return None
        count, rows = self._execute(self._outcome_select, params, read=True)
        review = self._row(count, rows, params)
        if review is None:
            return None
        if review.state != APPLIED:
            return ReviewProgress(state=review.state, outcome=None)
        payload = rows[0][15]
        value = _decode(payload, MAX_OUTCOME_JSON, dict)
        if value is None:
            return None
        try:
            outcome = _outcome(value)
            request = RoleAssignmentRequest(
                site=review.site, actor=review.actor,
                review_id=review.review_id, target_user=review.target_user,
                target_version=review.target_version,
                catalog_digest=review.catalog_digest,
                additions=review.requested_additions,
            )
        except RoleAssignmentReviewUnavailable:
            return None
        if request.digest != review.request_digest:
            return None
        if not _outcome_matches(review, request, outcome):
            return None
        return ReviewProgress(state=review.state, outcome=outcome)

    @staticmethod
    def _row(count, rows, params):
        if (
            type(count) is not int or count != 1
            or not isinstance(rows, (list, tuple)) or len(rows) != 1
            or type(rows[0]) is not tuple or len(rows[0]) != 19
            or tuple(rows[0][:3]) != params
        ):
            return None
        (
            site, actor, review_id, target_user, target_version, catalog_digest,
            catalog_json, roles_json, profile_json, profile_digest,
            allowed_keys_json, state, expires_at, request_digest,
            requested_additions_json, outcome_json, receipt_modified,
            _creation, _modified,
        ) = rows[0]
        if not _receipt_shape(
            state, request_digest, requested_additions_json, outcome_json,
            receipt_modified,
        ):
            return None
        catalog = _decode(catalog_json, MAX_CATALOG_JSON, dict)
        roles = _decode(roles_json, MAX_ROLES_JSON, list)
        profile = _decode(profile_json, MAX_PROFILE_JSON, dict)
        allowed = _decode(allowed_keys_json, MAX_ALLOWED_JSON, list)
        if catalog is None or roles is None or profile is None or allowed is None:
            return None
        additions = ()
        if requested_additions_json is not None:
            consumed = _decode(
                requested_additions_json, MAX_CATALOG_JSON, list,
            )
            if consumed is None:
                return None
            additions = tuple(consumed)
        try:
            return RoleAssignmentReview(
                site=site, actor=actor, review_id=review_id,
                target_user=target_user, target_version=target_version,
                catalog=catalog, roles=tuple(roles), profile=profile,
                allowed_keys=tuple(allowed), catalog_digest=catalog_digest,
                profile_digest=profile_digest, state=state,
                expires_at=expires_at, requested_additions=additions,
                request_digest=request_digest, receipt_modified=receipt_modified,
            )
        except RoleAssignmentReviewUnavailable:
            return None
