"""Private name-only User change evidence; callers own authority and transactions."""

from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime

from clinic_ui.core.text import is_valid_text, is_wire_safe_text


_INPUT_KEYS = {"userId", "version", "firstName", "lastName"}
_USER_FIELDS = {
    "doctype", "name", "email", "first_name", "middle_name", "last_name", "full_name",
    "owner", "creation", "enabled", "user_type", "roles",
}


class _InvalidProfileEdit(ValueError):
    pass


class _StaleProfileEdit(ValueError):
    pass


class _UnexpectedProfileReadback(ValueError):
    pass


@dataclass(frozen=True)
class _Proposal:
    changes: tuple[tuple[str, str], ...] = field(repr=False)
    _version: str = field(repr=False)
    _actor: str = field(repr=False)
    _expected: dict = field(repr=False)


def _version(value):
    if isinstance(value, datetime):
        value = str(value)
    return value if is_wire_safe_text(value, 64) else None


def _project(doc, error, *, actor=None):
    """Keep all projected persisted fields except checked per-save timestamps/actor."""
    snapshot = deepcopy(doc.as_dict(no_private_properties=True, ignore_computed_child_tables=True))
    if not _USER_FIELDS <= snapshot.keys() or not isinstance(snapshot["roles"], list):
        raise error
    version = _version(snapshot.get("modified"))
    if version is None:
        raise error

    def strip_audit(row):
        if (
            not {"modified", "modified_by"} <= row.keys()
            or (actor is not None
                and (_version(row["modified"]) != version or row["modified_by"] != actor))
        ):
            raise error
        del row["modified"], row["modified_by"]

    strip_audit(snapshot)
    for table, rows in snapshot.items():
        if not isinstance(rows, list):
            continue
        for row in rows:
            if (
                not isinstance(row, dict)
                or (row.get("parent"), row.get("parenttype"), row.get("parentfield"))
                != (snapshot["name"], "User", table)
            ):
                raise error
            strip_audit(row)
    return version, snapshot


def _propose(doc, body, *, actor):
    """Prepare exact field assignments on an already authorized, locked User."""
    if (
        not isinstance(body, dict) or set(body) != _INPUT_KEYS
        or not is_wire_safe_text(body["userId"], 140)
        or not is_wire_safe_text(body["version"], 64)
        or not is_wire_safe_text(body["firstName"], 140)
        or not (body["lastName"] == "" or is_wire_safe_text(body["lastName"], 140))
        or not is_wire_safe_text(actor, 140)
    ):
        raise _InvalidProfileEdit

    version, expected = _project(doc, _InvalidProfileEdit)
    user_id = body["userId"]
    first, middle, last = (expected[key] for key in ("first_name", "middle_name", "last_name"))
    if (
        (expected["doctype"], expected["name"], expected["email"]) != ("User", user_id, user_id)
        or not is_valid_text(first, 140)
        or (middle is not None and not isinstance(middle, str))
        or (last not in (None, "") and not is_valid_text(last, 140))
    ):
        raise _InvalidProfileEdit
    if version != body["version"]:
        raise _StaleProfileEdit

    changes = tuple(
        (key, requested)
        for key, current, requested in (
            ("first_name", first, body["firstName"]),
            ("last_name", last or "", body["lastName"]),
        )
        if requested != current
    )
    if changes:
        expected.update(changes)
        # Pinned User.set_full_name joins nonempty name parts, including middle name.
        expected["full_name"] = " ".join(
            part for part in (expected["first_name"], middle, expected["last_name"]) if part
        )
        if len(expected["full_name"]) > 140:
            raise _InvalidProfileEdit
    return _Proposal(changes, version, actor, expected)


def _require_readback(proposal, doc):
    """Require a fresh persisted readback after saving only a nonempty proposal."""
    if not proposal.changes:
        raise _UnexpectedProfileReadback
    version, actual = _project(doc, _UnexpectedProfileReadback, actor=proposal._actor)
    if version == proposal._version or actual != proposal._expected:
        raise _UnexpectedProfileReadback
