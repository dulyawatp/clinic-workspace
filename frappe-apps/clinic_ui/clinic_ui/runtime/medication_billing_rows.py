"""Private billing projection of authorized Doctor medication evidence."""

from hashlib import sha256
import json

from clinic_ui.core.cashier_billing_handoff import (
    BillingHandoffError,
    MAX_ROWS,
    _MAX_SAFE_QUANTITY,
    _catalogue,
    _catalogue_display,
    _text,
)
from clinic_ui.endpoints.linked_encounter import LinkedEncounterError
from clinic_ui.runtime.medication_billing_evidence import _identity, _revision_timestamp


_REVIEWED_FIELDS = {
    "request", "medication", "item_code", "billable", "stock_uom", "medication_version",
    "request_version", "quantity",
}
_UNAVAILABLE = "medication billing rows unavailable"


def _canonical_version(value):
    return isinstance(value, str) and _revision_timestamp(value) == value


def _quantity(value):
    return type(value) is int and 1 <= value <= _MAX_SAFE_QUANTITY


def medication_billing_rows(company, reviewed):
    """Project the complete checked Doctor set without pricing or dispensing authority."""
    if (
        not _identity(company)
        or type(reviewed) is not tuple
        or len(reviewed) > MAX_ROWS
    ):
        raise LinkedEncounterError(_UNAVAILABLE)

    seen_requests = set()
    stock_uom_by_item = {}
    version_by_medication = {}
    billable_by_medication_item = {}
    result = []
    for row in reviewed:
        if (
            type(row) is not dict
            or row.keys() != _REVIEWED_FIELDS
            or not all(_identity(row[key]) for key in ("request", "medication", "item_code", "stock_uom"))
            or not _canonical_version(row["request_version"])
            or not _canonical_version(row["medication_version"])
            or type(row["billable"]) is not bool
            or not _quantity(row["quantity"])
            or row["request"] in seen_requests
        ):
            raise LinkedEncounterError(_UNAVAILABLE)
        seen_requests.add(row["request"])
        item = row["item_code"]
        medication = row["medication"]
        stock_uom = row["stock_uom"]
        medication_version = row["medication_version"]
        billable = row["billable"]
        if (
            stock_uom_by_item.setdefault(item, stock_uom) != stock_uom
            or version_by_medication.setdefault(medication, medication_version) != medication_version
            or billable_by_medication_item.setdefault((medication, item), billable) != billable
        ):
            raise LinkedEncounterError(_UNAVAILABLE)
        result.append({
            "source_ref": row["request"],
            "medication": medication,
            "item_ref": item,
            "quantity": row["quantity"],
            "stock_uom": stock_uom,
            "request_version": row["request_version"],
            "medication_version": medication_version,
            "state": "present" if billable else "no_charge",
        })
    return tuple(result)


def _mixed_source_ids(appointment, source_revision, event_id, customer, medication_rows, entries):
    evidence = json.dumps(
        [source_revision, customer, medication_rows, entries],
        sort_keys=True, separators=(",", ":"),
    ).encode()
    revision = sha256(evidence).hexdigest()
    # The native event ID already binds the encounter; do not require its raw identity here.
    event = sha256(f"{appointment}\0{event_id}\0{revision}".encode()).hexdigest()
    return revision, "reprojection-" + event


def with_medication_sources(source, reviewed, catalogue_entries, *, customer):
    """Build from checked Doctor evidence and the caller's verified native Customer name."""
    medication_rows = medication_billing_rows(source["company"], reviewed)
    if not isinstance(catalogue_entries, (tuple, list)):
        raise LinkedEncounterError(_UNAVAILABLE)
    if not medication_rows and not catalogue_entries:
        return source

    service_rows = source["sources"]
    if (
        not _text(customer)
        or source["event"] != "authorized_reprojection"
        or source["native_submit_succeeded"] is not False
        or source["reprojection_authorized"] is not True
        or len(service_rows) + len(medication_rows) > MAX_ROWS
        or any(row["kind"] == "medication" for row in service_rows)
    ):
        raise LinkedEncounterError(_UNAVAILABLE)

    medication_rows = sorted(medication_rows, key=lambda row: row["source_ref"])
    service_refs = {row["source_ref"] for row in service_rows}
    if any(
        row["source_ref"] in service_refs
        or not _text(row["source_ref"])
        or not _catalogue_display(row["stock_uom"])
        for row in medication_rows
    ):
        raise LinkedEncounterError(_UNAVAILABLE)

    base_entries = source["catalogue"]["entries"]
    mixed = {
        **source,
        "catalogue": {
            **source["catalogue"],
            "entries": [*base_entries, *catalogue_entries],
        },
    }
    try:
        _catalogue(mixed)
    except BillingHandoffError:
        raise LinkedEncounterError(_UNAVAILABLE) from None
    if {entry["item_ref"] for entry in catalogue_entries} != {row["item_ref"] for row in medication_rows}:
        raise LinkedEncounterError(_UNAVAILABLE)

    entries = sorted(catalogue_entries, key=lambda entry: entry["item_ref"])
    appointment = source["appointment_number"]
    mixed["source_revision"], mixed["event_id"] = _mixed_source_ids(
        appointment, source["source_revision"], source["event_id"], customer, medication_rows, entries,
    )
    mixed["catalogue"]["entries"] = [dict(entry) for entry in (*base_entries, *entries)]
    mixed["sources"] = [dict(row) for row in service_rows] + [{
        "source_ref": row["source_ref"],
        "appointment_number": appointment,
        "kind": "medication",
        "item_ref": row["item_ref"],
        "quantity": row["quantity"],
        "billing_status": "Pending",
        "state": row["state"],
        "stock_uom": row["stock_uom"],
    } for row in medication_rows]
    return mixed
