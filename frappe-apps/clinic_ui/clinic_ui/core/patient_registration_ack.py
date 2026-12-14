"""Opaque duplicate-set acknowledgements for native Patient registration."""

import hashlib
import hmac
import re
import struct
from collections.abc import Mapping
from datetime import datetime

from clinic_ui.core.patient_write import MAX_PATIENT_ID_LENGTH


class DuplicateAcknowledgementUnavailable(Exception):
    """Generic refusal for an invalid or stale duplicate acknowledgement."""


_TOKEN_RE = re.compile(r"[0-9a-f]{64}\Z")
_PAYLOAD_DIGEST_RE = re.compile(r"[0-9a-f]{64}\Z")
_REASONS = frozenset(("mobile", "email", "both"))
_DOMAIN = b"clinic_ui_patient_duplicate_ack_v1"
_GENERATION_DOMAIN = b"clinic_ui_patient_duplicate_ack_v2"
_MAX_CONTEXT_LENGTH = 140
_MAX_CANDIDATES = 5


def _fail():
    raise DuplicateAcknowledgementUnavailable(
        "duplicate acknowledgement unavailable"
    ) from None


def _exact_text_bytes(value, *, max_length):
    if (
        not isinstance(value, str)
        or not value
        or len(value) > max_length
        or value != value.strip()
        or any(ord(character) < 32 or ord(character) == 127 for character in value)
    ):
        _fail()
    try:
        return value.encode("utf-8")
    except UnicodeEncodeError:
        _fail()


def _frame(value):
    return struct.pack(">I", len(value)) + value


def _normalize_candidates(candidates, *, with_generation=False):
    if not isinstance(candidates, (list, tuple)) or not 1 <= len(candidates) <= _MAX_CANDIDATES:
        _fail()
    normalized = []
    seen = set()
    for candidate in candidates:
        if not isinstance(candidate, Mapping):
            _fail()
        if not {"patient_id", "reason"} <= set(candidate):
            _fail()
        patient_id = _exact_text_bytes(
            candidate.get("patient_id"), max_length=MAX_PATIENT_ID_LENGTH
        )
        reason = candidate.get("reason")
        if reason not in _REASONS:
            _fail()
        if patient_id in seen:
            _fail()
        seen.add(patient_id)
        reason_bytes = reason.encode("ascii")
        if with_generation:
            generation = candidate.get("generation")
            if type(generation) is not datetime or generation.tzinfo is not None:
                _fail()
            generation_bytes = generation.isoformat(timespec="microseconds").encode("ascii")
            normalized.append((patient_id, generation_bytes, reason_bytes))
        else:
            normalized.append((patient_id, reason_bytes))
    normalized.sort(key=lambda item: item[0])
    return tuple(normalized)


def _message(secret, site, actor, payload_digest, candidates, *, with_generation=False):
    if not isinstance(secret, bytes) or len(secret) < 32:
        _fail()
    site_bytes = _exact_text_bytes(site, max_length=_MAX_CONTEXT_LENGTH)
    actor_bytes = _exact_text_bytes(actor, max_length=_MAX_CONTEXT_LENGTH)
    if not isinstance(payload_digest, str) or _PAYLOAD_DIGEST_RE.fullmatch(payload_digest) is None:
        _fail()
    canonical_candidates = _normalize_candidates(candidates, with_generation=with_generation)
    message = (
        (_frame(_GENERATION_DOMAIN) if with_generation else _DOMAIN)
        + _frame(site_bytes)
        + _frame(actor_bytes)
        + _frame(payload_digest.encode("ascii"))
        + bytes((len(canonical_candidates),))
    )
    for candidate in canonical_candidates:
        message += b"".join(_frame(value) for value in candidate)
    return message


def issue_duplicate_ack(secret, site, actor, payload_digest, candidates):
    """Issue an opaque HMAC bound to exact context, operation digest and candidate set."""
    try:
        message = _message(secret, site, actor, payload_digest, candidates)
        return hmac.new(secret, message, hashlib.sha256).hexdigest()
    except Exception:
        _fail()


def validate_duplicate_ack(secret, site, actor, payload_digest, fresh_candidates, token):
    """Return whether a token exactly matches the freshly authorized candidate set."""
    try:
        if not isinstance(token, str) or _TOKEN_RE.fullmatch(token) is None:
            return False
        expected = issue_duplicate_ack(
            secret, site, actor, payload_digest, fresh_candidates
        )
        return hmac.compare_digest(expected, token)
    except Exception:
        return False


def issue_generation_duplicate_ack(secret, site, actor, payload_digest, candidates):
    """Issue an ordinary acknowledgement for exact authorized Patient generations."""
    try:
        message = _message(secret, site, actor, payload_digest, candidates, with_generation=True)
        return hmac.new(secret, message, hashlib.sha256).hexdigest()
    except Exception:
        _fail()


def validate_generation_duplicate_ack(secret, site, actor, payload_digest, fresh_candidates, token):
    """Validate only ordinary evidence against the freshly authorized generations."""
    try:
        if not isinstance(token, str) or _TOKEN_RE.fullmatch(token) is None:
            return False
        expected = issue_generation_duplicate_ack(
            secret, site, actor, payload_digest, fresh_candidates
        )
        return hmac.compare_digest(expected, token)
    except Exception:
        return False
