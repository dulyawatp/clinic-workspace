"""Private join of authorized Doctor and Pharmacy evidence from one site."""

from math import isfinite

from clinic_ui.core.cashier_billing_handoff import MAX_ROWS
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
