"""Private, offline membership checks; caller owns witness lock and continuity."""

import hmac
import struct
from dataclasses import dataclass, replace
from enum import Enum

from .staff_contact_sync import _Binding, _Lookup, _present_text, _valid_binding

_DOMAIN = b"clinic_ui.staff_contact_membership.v2/"
_SCHEMA_VERSION = 2
_LIMIT = 1024
_MAX_GENERATION = 2**64 - 1
_UNAVAILABLE = (None, None, None)
_MISSES = (_Lookup.MISS,) * 3


class _State(Enum):
    BOUND = b"\x01"


@dataclass(frozen=True, repr=False)
class _Keys:
    user: bytes
    email: bytes
    contact: bytes


@dataclass(frozen=True, repr=False)
class _Row:
    keys: _Keys
    state: _State
    user_exact: bytes
    contact_exact: bytes
    child_exact: bytes
    email_exact: bytes


@dataclass(frozen=True, repr=False)
class _Witness:
    scope: bytes
    schema: int
    key_version: int
    generation: int
    count: int
    mac: bytes


@dataclass(frozen=True, repr=False)
class _Evidence:
    """Ephemeral exact adapter evidence, never a ledger row."""

    binding: _Binding
    email: str
    child_email: str
    child_name: str
    child_creation: str


def _fixed(value):
    return type(value) is bytes and len(value) == 32


def _positive_u64(value):
    return type(value) is int and 1 <= value <= _MAX_GENERATION


def _valid_keys(keys):
    return type(keys) is _Keys and all(_fixed(value) for value in (keys.user, keys.email, keys.contact))


def _set_mac(key, witness, rows):
    """Hash fixed-width header and ordered rows; reject invalid set structure."""
    tag = hmac.new(key, _DOMAIN + b"witness\x00", "sha256")
    tag.update(witness.scope + struct.pack(
        ">BQQQ", witness.schema, witness.key_version, witness.generation, witness.count,
    ))
    seen = tuple(set() for _ in range(5))
    previous = None
    for row in rows:
        if (
            type(row) is not _Row or not _valid_keys(row.keys) or row.state is not _State.BOUND
            or not all(_fixed(value) for value in (
                row.user_exact, row.contact_exact, row.child_exact, row.email_exact,
            ))
            or (previous is not None and previous >= row.keys.user)
        ):
            return None
        previous = row.keys.user
        unique = (row.keys.email, row.keys.contact, row.user_exact, row.contact_exact, row.child_exact)
        for values, value in zip(seen, unique):
            if value in values:
                return None
            values.add(value)
        tag.update(row.keys.user + row.keys.email + row.keys.contact + row.state.value)
        tag.update(row.user_exact + row.contact_exact + row.child_exact + row.email_exact)
    return tag.digest()


def _verified(*, rows, witness, scope, key_version, key, continuity):
    if (
        continuity is not True or not _fixed(key) or not _fixed(scope)
        or not _positive_u64(key_version) or type(witness) is not _Witness
        or not _fixed(witness.scope) or not hmac.compare_digest(witness.scope, scope)
        or type(witness.schema) is not int or witness.schema != _SCHEMA_VERSION
        or not _positive_u64(witness.key_version) or witness.key_version != key_version
        or not _positive_u64(witness.generation)
        or type(witness.count) is not int or not 0 <= witness.count <= _LIMIT
        or type(rows) is not tuple or len(rows) != witness.count or not _fixed(witness.mac)
    ):
        return False
    tag = _set_mac(key, witness, rows)
    return tag is not None and hmac.compare_digest(tag, witness.mac)


def _fingerprints(key, witness, evidence):
    if (
        type(evidence) is not _Evidence or not _valid_binding(evidence.binding)
        or not all(_present_text(value) for value in (
            evidence.email, evidence.child_email, evidence.child_name, evidence.child_creation,
        ))
        or evidence.email != evidence.child_email
    ):
        return None
    binding = evidence.binding
    prefix = witness.scope + struct.pack(">Q", witness.key_version)
    exact = (
        (b"user", (binding.user_name, binding.user_creation)),
        (b"contact", (binding.contact_name, binding.contact_creation)),
        (b"email-child", (evidence.child_name, evidence.child_creation)),
        (b"email-spelling", (evidence.child_email,)),
    )
    fingerprints = []
    for domain, fields in exact:
        tag = hmac.new(key, _DOMAIN + domain + b"\x00" + prefix, "sha256")
        try:
            for field in fields:
                encoded = field.encode("utf-8")
                tag.update(struct.pack(">Q", len(encoded)))
                tag.update(encoded)
        except UnicodeEncodeError:
            return None
        fingerprints.append(tag.digest())
    return tuple(fingerprints)


def _resolve(*, rows, witness, scope, key_version, key, continuity, keys, evidence=None):
    """Return C1's name/email/reverse inputs; unavailable is never three misses.

    Supply reviewed DB-equivalent tokens for the actual queued and candidate
    identities (including insert candidate reverse key), or unavailable tokens
    if equivalence cannot be established. Exact evidence comes from locked
    facts for those same identities, not from matching tokens or request claims.
    """
    if not _valid_keys(keys) or not _verified(
        rows=rows, witness=witness, scope=scope, key_version=key_version, key=key, continuity=continuity,
    ):
        return _UNAVAILABLE

    user, email, contact = (
        next((row for row in rows if getattr(row.keys, field) == getattr(keys, field)), None)
        for field in ("user", "email", "contact")
    )
    if user is email is contact is None:
        return _MISSES
    if user is None or user is not email or user is not contact:
        return _UNAVAILABLE
    exact = _fingerprints(key, witness, evidence)
    if exact is None or not hmac.compare_digest(
        b"".join(exact), user.user_exact + user.contact_exact + user.child_exact + user.email_exact,
    ):
        return _UNAVAILABLE
    return (evidence.binding,) * 3


def _add(*, rows, witness, scope, key_version, key, continuity, keys, evidence):
    """Propose one add-only successor, not an initialization or a write.

    With the same trusted inputs as resolution, caller must hold exclusive
    witness lock through any later commit. Return None on any conflict.
    """
    if (
        not _valid_keys(keys) or not _verified(
            rows=rows, witness=witness, scope=scope, key_version=key_version, key=key, continuity=continuity,
        )
        or witness.count == _LIMIT or witness.generation == _MAX_GENERATION
    ):
        return None
    exact = _fingerprints(key, witness, evidence)
    if exact is None:
        return None
    added = _Row(keys, _State.BOUND, *exact)
    successor_rows = tuple(sorted((*rows, added), key=lambda row: row.keys.user))
    successor = replace(witness, generation=witness.generation + 1, count=witness.count + 1)
    tag = _set_mac(key, successor, successor_rows)
    if tag is None:
        return None
    return successor_rows, replace(successor, mac=tag)
