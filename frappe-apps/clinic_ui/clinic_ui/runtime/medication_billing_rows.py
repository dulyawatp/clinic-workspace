"""Private join of authorized Doctor and Pharmacy evidence from one site."""

from hashlib import sha256
import json
from math import isfinite

from clinic_ui.core.cashier_billing_handoff import (
    BillingHandoffError,
    MAX_ROWS,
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
_PREPARED_FIELDS = {
    "request", "version", "company", "item_code", "quantity", "stock_uom", "warehouse",
    "pick", "pick_version", "pick_item", "bin", "actual_qty",
}
_UNAVAILABLE = "medication billing rows unavailable"


def _canonical_version(value):
    return isinstance(value, str) and _revision_timestamp(value) == value


def _quantity(value):
    return type(value) is int and value > 0


def medication_billing_rows(company, reviewed, prepared):
    """Match complete native snapshots; do not confer pricing or dispensing authority."""
    if (
        not _identity(company)
        or type(reviewed) is not tuple
        or type(prepared) is not tuple
        or not len(reviewed) == len(prepared) <= MAX_ROWS
    ):
        raise LinkedEncounterError(_UNAVAILABLE)

    by_request = {}
    picks = set()
    pick_items = set()
    bin_by_location = {}
    bin_facts = {}
    demand = {}
    for row in prepared:
        if (
            type(row) is not dict
            or row.keys() != _PREPARED_FIELDS
            or not all(_identity(row[key]) for key in (
                "request", "company", "item_code", "stock_uom", "warehouse", "pick", "pick_item", "bin",
            ))
            or row["company"] != company
            or not _canonical_version(row["version"])
            or not _canonical_version(row["pick_version"])
            or not _quantity(row["quantity"])
            or row["request"] in by_request
            or row["pick"] in picks
            or row["pick_item"] in pick_items
        ):
            raise LinkedEncounterError(_UNAVAILABLE)
        actual_qty = row["actual_qty"]
        if (
            type(actual_qty) not in (int, float)
            or (type(actual_qty) is float and not isfinite(actual_qty))
            or actual_qty <= 0
        ):
            raise LinkedEncounterError(_UNAVAILABLE)
        bin_name = row["bin"]
        location = (row["item_code"], row["warehouse"])
        facts = (location, row["stock_uom"], actual_qty)
        if (
            bin_by_location.setdefault(location, bin_name) != bin_name
            or bin_facts.setdefault(bin_name, facts) != facts
        ):
            raise LinkedEncounterError(_UNAVAILABLE)
        demand[bin_name] = demand.get(bin_name, 0) + row["quantity"]
        if demand[bin_name] > actual_qty:
            raise LinkedEncounterError(_UNAVAILABLE)
        by_request[row["request"]] = row
        picks.add(row["pick"])
        pick_items.add(row["pick_item"])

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
        ):
            raise LinkedEncounterError(_UNAVAILABLE)
        pick = by_request.pop(row["request"], None)
        if (
            pick is None
            or pick["version"] != row["request_version"]
            or any(pick[key] != row[key] for key in ("item_code", "quantity", "stock_uom"))
        ):
            raise LinkedEncounterError(_UNAVAILABLE)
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
            "item_ref": item,
            "quantity": row["quantity"],
            "stock_uom": stock_uom,
            "request_version": row["request_version"],
            "medication_version": medication_version,
            "state": "present" if billable else "no_charge",
            "pick": pick["pick"],
            "pick_version": pick["pick_version"],
            "pick_item": pick["pick_item"],
            "warehouse": pick["warehouse"],
        })
    return tuple(result)


def with_medication_sources(source, reviewed, prepared, catalogue_entries):
    """Build from an authorized native shared source and server evidence only."""
    joined = medication_billing_rows(source["company"], reviewed, prepared)
    if not isinstance(catalogue_entries, (tuple, list)):
        raise LinkedEncounterError(_UNAVAILABLE)
    if not joined and not catalogue_entries:
        return source

    service_rows = source["sources"]
    if (
        source["event"] != "authorized_reprojection"
        or source["native_submit_succeeded"] is not False
        or source["reprojection_authorized"] is not True
        or len(service_rows) + len(joined) > MAX_ROWS
        or any(row["kind"] == "medication" for row in service_rows)
    ):
        raise LinkedEncounterError(_UNAVAILABLE)

    joined = sorted(joined, key=lambda row: row["source_ref"])
    service_refs = {row["source_ref"] for row in service_rows}
    if any(
        row["source_ref"] in service_refs
        or not _text(row["source_ref"])
        or not _catalogue_display(row["stock_uom"])
        or row["quantity"] > 9_007_199_254_740_991
        for row in joined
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
    if {entry["item_ref"] for entry in catalogue_entries} != {row["item_ref"] for row in joined}:
        raise LinkedEncounterError(_UNAVAILABLE)

    entries = sorted(catalogue_entries, key=lambda entry: entry["item_ref"])
    evidence = json.dumps(
        [source["source_revision"], joined, entries], sort_keys=True, separators=(",", ":"),
    ).encode()
    revision = sha256(evidence).hexdigest()
    appointment = source["appointment_number"]
    # The native event ID already binds the encounter; do not require its raw identity here.
    event = sha256(f"{appointment}\0{source['event_id']}\0{revision}".encode()).hexdigest()
    mixed["source_revision"] = revision
    mixed["event_id"] = "reprojection-" + event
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
    } for row in joined]
    return mixed
