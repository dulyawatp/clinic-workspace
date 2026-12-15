"""Private User status proposal and projected readback; no authorization or write."""

from dataclasses import dataclass, field

from clinic_ui.core.text import is_wire_safe_text
from clinic_ui.endpoints.staff_profile_edit import _expected_with_readback_audit, _project, _version


_INPUT_KEYS = {"userId", "version", "enabled"}
_DISABLE_PREFERENCES = ("thread_notify", "send_me_a_copy", "allowed_in_mentions")


class _InvalidActivation(ValueError):
    pass


class _StaleActivation(ValueError):
    pass


class _UnexpectedActivationReadback(ValueError):
    pass


@dataclass(frozen=True)
class _Proposal:
    changes: tuple[tuple[str, int], ...] = field(repr=False)
    _version: str = field(repr=False)
    _actor: str = field(repr=False)
    _expected: dict = field(repr=False)
    _reset_tables: frozenset[str] = field(repr=False)


def _snapshot(doc, error):
    try:
        meta = doc.meta
        if meta.name != "User":
            raise error
        checks = {}
        for name in ("enabled", *_DISABLE_PREFERENCES):
            definition = meta.get_field(name)
            value = getattr(doc, name, None)
            if (
                definition is None or definition.fieldname != name
                or definition.fieldtype != "Check" or definition.options not in (None, "")
                or type(definition.read_only) not in (int, bool)
                or definition.read_only != (name == "enabled")
                or getattr(definition, "is_virtual", None) or getattr(definition, "mask_readonly", None)
                or type(value) is not int or value not in (0, 1)
            ):
                raise error
            if name in _DISABLE_PREFERENCES:
                # Native Meta puts mask_readonly only on its actor-specific copies.
                mask = getattr(definition, "mask", None)
                if type(mask) not in (int, bool) or mask != 0:
                    raise error
            checks[name] = value

        version, snapshot = _project(doc, error)
        if (
            (doc.doctype, doc.name, doc.email, doc.owner) != tuple(
                snapshot[name] for name in ("doctype", "name", "email", "owner")
            )
            or _version(doc.modified) != version
            or not is_wire_safe_text(snapshot["owner"], 140)
            or "role_profile_name" not in snapshot
            or not isinstance(snapshot.get("role_profiles"), list)
            or any(type(snapshot.get(name)) is not int or snapshot[name] != value
                   for name, value in checks.items())
        ):
            raise error
        return version, snapshot
    except error:
        raise
    except Exception:
        raise error from None


def _propose(doc, body, *, actor, reset_tables=frozenset()):
    """Use an already authorized locked User and writer-corroborated table reset set."""
    if not (
        isinstance(body, dict) and set(body) == _INPUT_KEYS
        and is_wire_safe_text(body["userId"], 140)
        and is_wire_safe_text(body["version"], 64)
        and type(body["enabled"]) is bool
        and is_wire_safe_text(actor, 140)
        and body["userId"] not in (actor, "Administrator", "Guest")
    ):
        raise _InvalidActivation

    version, expected = _snapshot(doc, _InvalidActivation)
    user_id = body["userId"]
    if (
        (expected["doctype"], expected["name"], expected["email"]) != ("User", user_id, user_id)
        or not isinstance(reset_tables, frozenset)
        or not reset_tables <= {key for key, value in expected.items() if isinstance(value, list)}
    ):
        raise _InvalidActivation
    if version != body["version"]:
        raise _StaleActivation
    enabled = int(body["enabled"])
    if expected["enabled"] == enabled:
        raise _InvalidActivation

    expected["enabled"] = enabled
    if not enabled:
        # Pinned User.disable_email_fields_if_user_disabled only zeroes on disable.
        expected.update(dict.fromkeys(_DISABLE_PREFERENCES, 0))
    return _Proposal((("enabled", enabled),), version, actor, expected, reset_tables)


def _same_projection(actual, expected):
    """Do not let numeric equality hide changes such as True replacing 1."""
    if type(actual) is not type(expected):
        return False
    if isinstance(expected, dict):
        return actual.keys() == expected.keys() and all(
            _same_projection(actual[key], expected[key]) for key in expected
        )
    if isinstance(expected, list):
        return len(actual) == len(expected) and all(
            _same_projection(item, original) for item, original in zip(actual, expected)
        )
    return actual == expected


def _require_readback(proposal, doc):
    """Require only the projected status effects and exact native audits."""
    error = _UnexpectedActivationReadback
    observed = _snapshot(doc, error)
    try:
        expected = _expected_with_readback_audit(proposal, observed, error, proposal._reset_tables)
        if not _same_projection(observed[1], expected):
            raise error
    except error:
        raise
    except Exception:
        raise error from None
