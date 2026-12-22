"""Private release evidence, not authorization or proof of pending delivery."""

import json
import re
from collections.abc import Mapping
from datetime import datetime
from hashlib import sha256


_DOCTYPE = "Medication Request"
_ACTIVE = "active-Medication Request Status"
_FIELD = "custom_dispensing_release"
_INVALID = "Invalid dispensing release evidence"
_REQUEST_FIELDS = (
    "name", "owner", "company", "order_group", "patient", "practitioner",
    "medication", "medication_item", "dosage", "dosage_form", "period",
)
_TIME = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}[ T][0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?")
_DIFF_FIELDS = {"changed", "added", "removed", "row_changed"}
_PROVENANCE_FIELDS = {"data_import", "updater_reference", "impersonated_by", "audit_user"}
# Exact en/th Version labels in the pinned "Medication Request" translation context.
_BILLING_TRANSITIONS = (("Pending", "Invoiced"), ("รอดำเนินการ", "Invoiced"))


def _text(value):
    return isinstance(value, str) and bool(value)


def _timestamp(value):
    if isinstance(value, str) and _TIME.fullmatch(value):
        value = datetime.fromisoformat(value)
    if not isinstance(value, datetime) or value.tzinfo is not None:
        raise ValueError(_INVALID)
    return value.isoformat(timespec="microseconds")


def _share_rows(shares, owner, name):
    if not isinstance(shares, list) or not shares:
        raise ValueError(_INVALID)
    rows, names, users = [], set(), set()
    for row in shares:
        if not isinstance(row, Mapping):
            raise ValueError(_INVALID)
        row_name, user = row.get("name"), row.get("user")
        if (
            not _text(row_name) or not _text(user) or row_name in names or user in users
            or row.get("owner") != owner or row.get("share_doctype") != _DOCTYPE
            or row.get("share_name") != name
            or any(
                type(row.get(field)) is not int or row[field] != expected
                for field, expected in (
                    ("read", 1), ("write", 0), ("share", 0), ("submit", 0), ("everyone", 0),
                )
            )
            or type(row.get("impersonate", 0)) is not int or row.get("impersonate", 0) != 0
        ):
            raise ValueError(_INVALID)
        names.add(row_name)
        users.add(user)
        rows.append(dict(row, creation=_timestamp(row.get("creation")), modified=_timestamp(row.get("modified"))))
    return sorted(rows, key=lambda row: row["user"])


def release_marker(request, shares, prior_version):
    """Fingerprint exact native facts with the pre-save request timestamp."""
    try:
        if type(request.qty_invoiced) not in (float, int) or request.qty_invoiced != 0:
            raise ValueError(_INVALID)
        return _prebilling_marker(request, shares, prior_version)
    except AttributeError:
        raise ValueError(_INVALID) from None


def _prebilling_marker(request, shares, prior_version):
    try:
        request_fields = {field: getattr(request, field) for field in _REQUEST_FIELDS}
        if (
            request.doctype != _DOCTYPE or request.status != _ACTIVE
            or not isinstance(request.docstatus, int) or isinstance(request.docstatus, bool)
            or request.docstatus != 1
            or type(request.quantity) is not int or request.quantity <= 0
            or not all(map(_text, request_fields.values()))
            or (request.comment is not None and not isinstance(request.comment, str))
        ):
            raise ValueError(_INVALID)
        prior = _timestamp(prior_version)
        facts = {
            "request": dict(
                request_fields, doctype=_DOCTYPE, status=_ACTIVE, docstatus=1,
                qty_invoiced=0, quantity=request.quantity, comment=request.comment,
            ),
            "shares": _share_rows(shares, request.owner, request.name),
            "prior_version": prior,
        }
        encoded = json.dumps(facts, sort_keys=True, separators=(",", ":"), allow_nan=False)
        return f"v1:{prior}:{sha256(encoded.encode()).hexdigest()}"
    except (AttributeError, TypeError, ValueError, RecursionError):
        raise ValueError(_INVALID) from None


def _unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError(_INVALID)
    return result


def _reject_constant(_value):
    raise ValueError(_INVALID)


def _field_changes(changes):
    return all(
        isinstance(change, list) and len(change) == 3 and _text(change[0])
        for change in changes
    )


def _version_diff(data):
    if not isinstance(data, str):
        raise ValueError(_INVALID)
    diff = json.loads(data, object_pairs_hook=_unique_object, parse_constant=_reject_constant)
    if (
        not isinstance(diff, dict) or diff.keys() - (_DIFF_FIELDS | _PROVENANCE_FIELDS)
        or any(diff.get(key) not in (None, False, "") for key in _PROVENANCE_FIELDS)
        or any(not isinstance(diff.get(key), list) for key in _DIFF_FIELDS)
        or not any(diff[key] for key in _DIFF_FIELDS)
        or not _field_changes(diff["changed"])
        or any(
            not isinstance(row, list) or len(row) != 2 or not _text(row[0]) or not isinstance(row[1], dict)
            for key in ("added", "removed") for row in diff[key]
        )
        or any(
            not isinstance(row, list) or len(row) != 4 or not _text(row[0])
            or type(row[1]) is not int or row[1] < 0 or not _text(row[2])
            or not isinstance(row[3], list) or not row[3] or not _field_changes(row[3])
            for row in diff["row_changed"]
        )
    ):
        raise ValueError(_INVALID)
    return diff


def _version_diffs(versions):
    if not isinstance(versions, list) or len(versions) > 10:
        raise ValueError(_INVALID)
    names = set()
    previous = None
    for index, row in enumerate(versions):
        if not isinstance(row, Mapping):
            raise ValueError(_INVALID)
        name, owner = row.get("name"), row.get("owner")
        creation = _timestamp(row.get("creation"))
        if (
            not _text(name) or name in names or not _text(owner)
            or (previous is not None and creation > previous)
            or (index == 1 and creation == previous)
        ):
            raise ValueError(_INVALID)
        names.add(name)
        previous = creation
        yield owner, creation, _version_diff(row.get("data"))


def _touches_release_field(diff):
    return any(change[0] == _FIELD for key in _DIFF_FIELDS for change in diff[key])


def _marker_only(diff, marker):
    return (
        diff["changed"] in ([[_FIELD, None, marker]], [[_FIELD, "", marker]])
        and not any(diff[key] for key in ("added", "removed", "row_changed"))
    )


def require_blank_release_history(versions):
    """Reject conflicting marker evidence within the native Version window."""
    if any(_touches_release_field(diff) for _, _, diff in _version_diffs(versions)):
        raise ValueError(_INVALID)


def verify_release_marker(request, shares, versions):
    """Require exact evidence in the native, scoped Version window."""
    try:
        marker = request.custom_dispensing_release
        if not _text(marker) or len(marker) > 140 or not marker.startswith("v1:"):
            raise ValueError(_INVALID)
        prior, _digest = marker[3:].rsplit(":", 1)
        modified = _timestamp(request.modified)
        if (
            _timestamp(prior) >= modified
            or request.modified_by != request.owner
            or marker != release_marker(request, shares, prior)
            or not versions
        ):
            raise ValueError(_INVALID)

        for index, (owner, creation, diff) in enumerate(_version_diffs(versions)):
            if index == 0:
                if owner != request.owner or creation < modified or not _marker_only(diff, marker):
                    raise ValueError(_INVALID)
            elif _touches_release_field(diff):
                raise ValueError(_INVALID)
    except (AttributeError, TypeError, ValueError, RecursionError):
        raise ValueError(_INVALID) from None
    return True


def _billing_only(diff, quantity):
    if len(diff["changed"]) != 2 or any(diff[key] for key in ("added", "removed", "row_changed")):
        return False
    changes = {field: (old, new) for field, old, new in diff["changed"]}
    if changes.keys() != {"billing_status", "qty_invoiced"} or changes["billing_status"] not in _BILLING_TRANSITIONS:
        return False
    old, new = changes["qty_invoiced"]
    if type(old) not in (int, float) or old != 0 or not isinstance(new, str):
        return False
    # Frappe v16 leaves falsy zero numeric, but formats a nonzero whole Float
    # without decimal digits, using the active number format's grouping.
    digits = str(quantity)
    grouped = format(quantity, ",")
    indian_grouped = re.sub(r"(?<=[0-9])(?=(?:[0-9]{2})*[0-9]{3}$)", ",", digits)
    return new in {digits, indian_grouped, *(grouped.replace(",", sep) for sep in (",", ".", " ", "'", ", "))}


def verify_billed_release_marker(request, shares, versions, *, invoice_actor):
    """Require owner authorization followed only by the supplied actor's full billing update."""
    try:
        marker = request.custom_dispensing_release
        if (
            not _text(invoice_actor) or request.modified_by != invoice_actor
            or request.billing_status != "Invoiced"
            or type(request.qty_invoiced) not in (float, int) or request.qty_invoiced != request.quantity
            or not _text(marker) or len(marker) > 140 or not marker.startswith("v1:")
        ):
            raise ValueError(_INVALID)
        prior, _digest = marker[3:].rsplit(":", 1)
        if marker != _prebilling_marker(request, shares, prior):
            raise ValueError(_INVALID)
        modified = _timestamp(request.modified)
        history = list(_version_diffs(versions))
        if len(history) < 2:
            raise ValueError(_INVALID)
        (billing_actor, billing_at, billing), (release_actor, release_at, release) = history[:2]
        if (
            not _timestamp(prior) < release_at < modified <= billing_at
            or billing_actor != invoice_actor or not _billing_only(billing, request.quantity)
            or release_actor != request.owner or not _marker_only(release, marker)
            or any(at >= release_at or _touches_release_field(diff) for _, at, diff in history[2:])
        ):
            raise ValueError(_INVALID)
    except (AttributeError, TypeError, ValueError, RecursionError):
        raise ValueError(_INVALID) from None
    return True
