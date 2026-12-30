"""Pure immutable contract for a minimal billing-only source handoff.

The producer is intended for an adapter that has already authorized the
assigned Doctor, exact native visit/source revision, billing catalogue, and
Cashier recipient. This module validates that evidence and sanitizes the public
projection; it performs no reads, writes, permission grants, pricing, or billing.
"""

from dataclasses import dataclass
from hashlib import sha256
import json
import math
from decimal import Decimal

from clinic_ui.core.text import is_wire_safe_text

MAX_ROWS = 50
MAX_CATALOGUE_ENTRIES = 100
NATIVE_BILLING_STATUSES = frozenset(
    {"Pending", "Partly Invoiced", "Invoiced"}
)
KINDS = frozenset({"consultation", "lab", "medication", "procedure"})
_MAX_SAFE_QUANTITY = 2**53 - 1
CATALOGUE_SOURCE = "authorized_billing_catalogue"

SOURCE_KEYS = {
    "site",
    "company",
    "appointment_number",
    "source_revision",
    "event_id",
    "event",
    "native_submit_succeeded",
    "reprojection_authorized",
    "sources",
    "catalogue",
}
PRODUCER_KEYS = {
    "user",
    "role_code",
    "site",
    "company",
    "assigned_appointment_number",
    "authorized",
}
RECIPIENT_KEYS = {"user", "role_code", "site", "company", "authorized"}
SOURCE_ROW_KEYS = {
    "source_ref",
    "appointment_number",
    "kind",
    "item_ref",
    "quantity",
    "billing_status",
    "state",
}
CATALOGUE_KEYS = {"site", "company", "authorized", "entries"}
CATALOGUE_ENTRY_KEYS = {"item_ref", "service_display", "source"}


class BillingHandoffError(ValueError):
    """The proposed handoff is not safely bound or cannot be sanitized."""


@dataclass(frozen=True)
class BillingHandoffRow:
    """Internal source row; ``source_ref`` and ``item_ref`` never reach CAS."""

    source_ref: str
    item_ref: str | None
    kind: str
    service_display: str | None
    quantity: int | float | None
    billing_status_at_snapshot: str | None
    state: str
    stock_uom: str | None = None


@dataclass(frozen=True)
class BillingHandoff:
    """Durable-policy snapshot, bound to one site/company/visit/event/recipient."""

    site: str
    company: str
    appointment_number: str
    source_revision: str
    event_id: str
    source_event: str
    producer_user: str
    recipient_user: str
    recipient_role_code: str
    idempotency_key: str
    payload_fingerprint: str
    rows: tuple[BillingHandoffRow, ...]


def _exact_keys(value, expected):
    return isinstance(value, dict) and set(value) == expected


def _text(value, *, max_length=140):
    return (
        isinstance(value, str)
        and is_wire_safe_text(value, max_length)
        and bool(value.strip())
    )


def _quantity(value, *, optional):
    if value is None and optional:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        raise BillingHandoffError("invalid quantity")
    try:
        number = float(value)
    except (ValueError, OverflowError):
        raise BillingHandoffError("invalid quantity") from None
    if not math.isfinite(number) or number <= 0:
        raise BillingHandoffError("invalid quantity")
    return value if isinstance(value, int) else number


def _catalogue(source):
    catalogue = source["catalogue"]
    if (
        not _exact_keys(catalogue, CATALOGUE_KEYS)
        or catalogue["site"] != source["site"]
        or catalogue["company"] != source["company"]
        or catalogue["authorized"] is not True
        or not isinstance(catalogue["entries"], (list, tuple))
        or not 1 <= len(catalogue["entries"]) <= MAX_CATALOGUE_ENTRIES
    ):
        raise BillingHandoffError("unauthorized billing catalogue")
    entries = {}
    request_entries = {}
    for entry in catalogue["entries"]:
        request_bound = isinstance(entry, dict) and "source_ref" in entry
        keys = CATALOGUE_ENTRY_KEYS | {"source_ref"} if request_bound else CATALOGUE_ENTRY_KEYS
        if (
            not _exact_keys(entry, keys)
            or not _text(entry["item_ref"])
            or entry["source"] != CATALOGUE_SOURCE
            or not _catalogue_display(entry["service_display"], procedure=request_bound)
        ):
            raise BillingHandoffError("invalid billing catalogue entry")
        item_ref = entry["item_ref"]
        label = entry["service_display"].strip()
        if request_bound:
            ref = entry["source_ref"]
            if not _text(ref) or ref in request_entries:
                raise BillingHandoffError("invalid request catalogue entry")
            request_entries[ref] = (item_ref, label)
        else:
            if item_ref in entries:
                raise BillingHandoffError("invalid billing catalogue entry")
            entries[item_ref] = label
    return entries, request_entries


def _catalogue_display(value, *, procedure=False):
    if not _text(value, max_length=80):
        return False
    # Displays are short catalogue labels, not multiline or sentence-like text.
    if len(value.split()) > 8:
        return False
    return all(
        char.isalnum() or char in " &()-/.,"
        or procedure and (
            char == "\u0e31" or "\u0e34" <= char <= "\u0e3a" or "\u0e47" <= char <= "\u0e4e"
        )
        for char in value
    )


def _validate_medication_row(row):
    if (
        not _text(row.item_ref)
        or not _catalogue_display(row.service_display)
        or not _catalogue_display(row.stock_uom)
        or type(row.quantity) is not int
        or not 1 <= row.quantity <= _MAX_SAFE_QUANTITY
        or row.billing_status_at_snapshot != "Pending"
        or row.state not in ("snapshot", "no_charge")
    ):
        raise BillingHandoffError("invalid medication snapshot row")


def _validate_procedure_row(row):
    if (
        not _text(row.item_ref)
        or not _catalogue_display(row.service_display, procedure=True)
        or (
            (type(row.quantity) is not int or row.quantity != 1)
            and not (row.state == "unknown" and row.quantity is None)
        )
        or row.state == "snapshot" and row.billing_status_at_snapshot != "Pending"
    ):
        raise BillingHandoffError("invalid procedure snapshot row")


def _validate_source_scope(rows, event, role_code):
    if any(row.kind == "procedure" for row in rows) and (
        event != "authorized_reprojection" or role_code != "CAS_SHARED"
    ):
        raise BillingHandoffError("invalid procedure snapshot scope")
    if any(row.kind == "medication" for row in rows):
        if (
            event != "authorized_reprojection"
            or role_code != "CAS_SHARED"
            or sum(row.kind == "consultation" for row in rows) != 1
        ):
            raise BillingHandoffError("invalid medication snapshot scope")
        for row in rows:
            if row.quantity is not None and (
                row.kind == "consultation" and row.quantity != 1
                or row.kind == "lab" and row.quantity > _MAX_SAFE_QUANTITY
            ):
                raise BillingHandoffError("invalid service quantity in medication snapshot")


def _validated_context(source, producer, recipient):
    if (
        not _exact_keys(source, SOURCE_KEYS)
        or not _exact_keys(producer, PRODUCER_KEYS)
        or not _exact_keys(recipient, RECIPIENT_KEYS)
    ):
        raise BillingHandoffError("unsupported handoff fields")
    for key in ("site", "company", "appointment_number", "source_revision", "event_id"):
        if not _text(source[key]):
            raise BillingHandoffError("invalid source binding")
    if (
        producer["role_code"] != "DOC"
        or not _text(producer["user"])
        or producer["site"] != source["site"]
        or producer["company"] != source["company"]
        or producer["authorized"] is not True
        or producer["assigned_appointment_number"] != source["appointment_number"]
        or recipient["role_code"] not in ("CAS", "CAS_SHARED")
        or not _text(recipient["user"])
        or recipient["authorized"] is not True
        or recipient["site"] != source["site"]
        or recipient["company"] != source["company"]
        or recipient["role_code"] == "CAS_SHARED"
        and recipient["user"] != source["company"]
    ):
        raise BillingHandoffError("unauthorized handoff participant")
    event = source["event"]
    if event == "native_submit":
        if (
            source["native_submit_succeeded"] is not True
            or source["reprojection_authorized"] is not False
        ):
            raise BillingHandoffError("native submit is not confirmed")
    elif event == "authorized_reprojection":
        if (
            source["native_submit_succeeded"] is not False
            or source["reprojection_authorized"] is not True
        ):
            raise BillingHandoffError("reprojection is not authorized")
    else:
        raise BillingHandoffError("unsupported source event")
    return event


def _validated_rows(source, catalogue):
    rows = source["sources"]
    if not isinstance(rows, (list, tuple)) or not 1 <= len(rows) <= MAX_ROWS:
        raise BillingHandoffError("invalid source rows")
    seen = set()
    validated = []
    item_entries, request_entries = catalogue
    for row in rows:
        medication = isinstance(row, dict) and row.get("kind") == "medication"
        row_keys = SOURCE_ROW_KEYS | {"stock_uom"} if medication else SOURCE_ROW_KEYS
        if (
            not _exact_keys(row, row_keys)
            or not _text(row["source_ref"])
            or row["source_ref"] in seen
            or row["appointment_number"] != source["appointment_number"]
            or not isinstance(row["kind"], str)
            or row["kind"] not in KINDS
        ):
            raise BillingHandoffError("invalid or cross-visit source")
        seen.add(row["source_ref"])
        item_ref = row["item_ref"]
        if item_ref is not None and not _text(item_ref):
            raise BillingHandoffError("invalid billing item reference")
        billing_status = row["billing_status"]
        state = row["state"]
        procedure = row["kind"] == "procedure"
        if procedure:
            entry = request_entries.pop(row["source_ref"], None)
            if entry is None or entry[0] != item_ref:
                raise BillingHandoffError("missing exact request catalogue entry")
            display = entry[1]
        else:
            display = item_entries.get(item_ref)
        if medication:
            if state not in ("present", "no_charge"):
                raise BillingHandoffError("unsupported medication source state")
            snapshot_row = BillingHandoffRow(
                source_ref=row["source_ref"],
                item_ref=item_ref,
                kind="medication",
                service_display=display,
                quantity=row["quantity"],
                billing_status_at_snapshot=billing_status,
                state="snapshot" if state == "present" else "no_charge",
                stock_uom=row["stock_uom"],
            )
            _validate_medication_row(snapshot_row)
            validated.append(snapshot_row)
            continue
        if billing_status is not None and (
            not isinstance(billing_status, str)
            or billing_status not in NATIVE_BILLING_STATUSES
        ):
            raise BillingHandoffError("unsupported billing status")
        if state not in ("present", "unknown"):
            raise BillingHandoffError("unsupported source state")
        if state == "present" and billing_status is None:
            raise BillingHandoffError("present source lacks native billing status")
        quantity = row["quantity"] if procedure else _quantity(
            row["quantity"], optional=state == "unknown"
        )
        if display is None:
            state = "unknown"
        validated.append(
            BillingHandoffRow(
                source_ref=row["source_ref"],
                item_ref=item_ref,
                kind=row["kind"],
                service_display=display,
                quantity=quantity,
                billing_status_at_snapshot=billing_status,
                state="snapshot" if state == "present" else "unknown",
            )
        )
        if procedure:
            _validate_procedure_row(validated[-1])
    if request_entries:
        raise BillingHandoffError("orphan request catalogue entry")
    return tuple(sorted(validated, key=lambda row: (row.kind, row.source_ref)))


def _key(site, company, appointment_number, event_id, recipient_user,
         recipient_role_code="CAS"):
    parts = (site, company, appointment_number, event_id, recipient_user)
    # Keep historical private hashes byte-for-byte stable; shared identifiers
    # have a separate namespace even when their scope text matches a user.
    encoded = (
        "\0".join(("CAS_SHARED", *parts)).encode("utf-8")
        if recipient_role_code == "CAS_SHARED"
        else "\0".join(parts).encode("utf-8")
    )
    return sha256(encoded).hexdigest()


def _fingerprint(source, producer, rows):
    payload = {
        "site": source["site"],
        "company": source["company"],
        "appointment_number": source["appointment_number"],
        "source_revision": source["source_revision"],
        "event_id": source["event_id"],
        "event": source["event"],
        "producer_user": producer["user"],
        "rows": [
            {
                "source_ref": row.source_ref,
                "item_ref": row.item_ref,
                "kind": row.kind,
                "service_display": row.service_display,
                "quantity": row.quantity,
                "billing_status_at_snapshot": row.billing_status_at_snapshot,
                "state": row.state,
                **({"stock_uom": row.stock_uom} if row.kind == "medication" else {}),
            }
            for row in rows
        ],
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    return sha256(encoded).hexdigest()


def produce_handoff(
    source,
    producer,
    recipient,
    *,
    current_source_revision,
    existing_handoffs=(),
):
    """Validate trusted server evidence and return an immutable billing snapshot.

    Adapters must freshly authorize the current recipient session at issue/read
    time. This durable contract binds the recipient identity and site/company
    policy, not a short-lived session epoch.
    """
    event = _validated_context(source, producer, recipient)
    catalogue = _catalogue(source)
    rows = _validated_rows(source, catalogue)
    _validate_source_scope(rows, event, recipient["role_code"])
    key = _key(
        source["site"],
        source["company"],
        source["appointment_number"],
        source["event_id"],
        recipient["user"],
        recipient["role_code"],
    )
    fingerprint = _fingerprint(source, producer, rows)
    if not isinstance(existing_handoffs, (list, tuple)):
        raise BillingHandoffError("invalid existing handoffs")
    if any(not isinstance(prior, BillingHandoff) for prior in existing_handoffs):
        raise BillingHandoffError("invalid existing handoff record")
    matches = [
        prior
        for prior in existing_handoffs
        if prior.idempotency_key == key
    ]
    if len(matches) > 1:
        raise BillingHandoffError("ambiguous prior handoff")
    if matches:
        prior = matches[0]
        if prior.payload_fingerprint == fingerprint:
            if any(row.kind in ("medication", "procedure") for row in rows):
                validate_handoff(prior)
            return prior
        raise BillingHandoffError("conflicting retry")
    if (
        not _text(current_source_revision)
        or source["source_revision"] != current_source_revision
    ):
        raise BillingHandoffError("stale source revision")
    return BillingHandoff(
        site=source["site"],
        company=source["company"],
        appointment_number=source["appointment_number"],
        source_revision=source["source_revision"],
        event_id=source["event_id"],
        source_event=event,
        producer_user=producer["user"],
        recipient_user=recipient["user"],
        recipient_role_code=recipient["role_code"],
        idempotency_key=key,
        payload_fingerprint=fingerprint,
        rows=rows,
    )


def validate_handoff(handoff):
    """Recheck a deserialized/private contract before persistence or projection."""
    if (
        type(handoff) is not BillingHandoff
        or not all(
            _text(value)
            for value in (
                handoff.site,
                handoff.company,
                handoff.appointment_number,
                handoff.source_revision,
                handoff.event_id,
                handoff.producer_user,
                handoff.recipient_user,
            )
        )
        or handoff.recipient_role_code not in ("CAS", "CAS_SHARED")
        or handoff.recipient_role_code == "CAS_SHARED"
        and handoff.recipient_user != handoff.company
        or handoff.source_event not in ("native_submit", "authorized_reprojection")
        or not isinstance(handoff.rows, tuple)
        or not 1 <= len(handoff.rows) <= MAX_ROWS
    ):
        raise BillingHandoffError("invalid handoff contract")
    seen = set()
    for row in handoff.rows:
        if (
            type(row) is not BillingHandoffRow
            or not _text(row.source_ref)
            or row.source_ref in seen
            or not isinstance(row.kind, str)
            or row.kind not in KINDS
        ):
            raise BillingHandoffError("invalid handoff row")
        seen.add(row.source_ref)
        if row.kind == "medication":
            _validate_medication_row(row)
            continue
        procedure = row.kind == "procedure"
        if (
            row.stock_uom is not None
            or row.item_ref is not None and not _text(row.item_ref)
            or row.service_display is not None
            and not _catalogue_display(row.service_display, procedure=procedure)
            or row.billing_status_at_snapshot is not None
            and (
                not isinstance(row.billing_status_at_snapshot, str)
                or row.billing_status_at_snapshot not in NATIVE_BILLING_STATUSES
            )
            or row.state not in ("snapshot", "unknown")
        ):
            raise BillingHandoffError("invalid handoff row")
        if procedure:
            _validate_procedure_row(row)
        else:
            _quantity(row.quantity, optional=row.state == "unknown")
        if row.state == "snapshot" and (
            row.service_display is None or row.billing_status_at_snapshot is None
        ):
            raise BillingHandoffError("incomplete snapshot row")
    _validate_source_scope(handoff.rows, handoff.source_event, handoff.recipient_role_code)
    source = {
        "site": handoff.site,
        "company": handoff.company,
        "appointment_number": handoff.appointment_number,
        "source_revision": handoff.source_revision,
        "event_id": handoff.event_id,
        "event": handoff.source_event,
    }
    producer = {"user": handoff.producer_user}
    if (
        handoff.idempotency_key
        != _key(
            handoff.site,
            handoff.company,
            handoff.appointment_number,
            handoff.event_id,
            handoff.recipient_user,
            handoff.recipient_role_code,
        )
        or handoff.payload_fingerprint != _fingerprint(source, producer, handoff.rows)
    ):
        raise BillingHandoffError("handoff integrity mismatch")
    return handoff


def cashier_projection(handoff, recipient):
    """Reauthorize the durable recipient policy and return the minimal projection.

    The caller supplies fresh server-side authorization for this read; no
    session epoch is persisted or required by the durable handoff.
    """
    if (
        not isinstance(handoff, BillingHandoff)
        or not _exact_keys(recipient, RECIPIENT_KEYS)
        or recipient["authorized"] is not True
        or recipient["user"] != handoff.recipient_user
        or recipient["role_code"] != handoff.recipient_role_code
        or recipient["site"] != handoff.site
        or recipient["company"] != handoff.company
    ):
        raise BillingHandoffError("invalid handoff")
    validate_handoff(handoff)
    return {
        "appointment_number": handoff.appointment_number,
        "scope": "selected_billing_sources",
        "freshness": "snapshot_only",
        "rows": [
            {
                "kind": row.kind,
                "service_display": row.service_display,
                "quantity": row.quantity,
                "billing_status_at_snapshot": row.billing_status_at_snapshot,
                "state": row.state,
                **({"stock_uom": row.stock_uom} if row.kind == "medication" else {}),
            }
            for row in handoff.rows
        ],
    }
