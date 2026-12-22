"""Narrow medication billing evidence for an already-checked shared visit."""

from clinic_ui.core.cashier_billing_handoff import CATALOGUE_SOURCE, _catalogue_display
from clinic_ui.runtime.medication_billing_evidence import _identity, _revision_timestamp
from clinic_ui.runtime.medication_billing_rows import medication_billing_rows


def medication_sources(db, encounter, rows):
    """Return sorted Doctor billing rows and catalogue entries, or None."""
    limit = len(rows) + 1
    children = db.get_values(
        "Drug Prescription",
        {"parent": encounter["name"], "parenttype": "Patient Encounter", "parentfield": "drug_prescription"},
        ["name", "parent", "parenttype", "parentfield", "docstatus",
         "medication_request", "medication", "drug_code"],
        as_dict=True, cache=False, limit=limit, order_by=None,
    )
    orders = db.get_values(
        "Medication Request", {"order_group": encounter["name"]},
        ["name", "order_group", "docstatus", "patient", "company", "practitioner", "status", "billing_status",
         "medication", "medication_item", "quantity", "qty_invoiced", "number_of_repeats_allowed",
         "total_dispensable_quantity", "modified"],
        as_dict=True, cache=False, limit=limit, order_by=None,
    )
    by_request = {child["medication_request"]: child for child in children}
    if (
        not len(orders) == len(children) == len(rows)
        or not set(by_request) == set(rows) == {order["name"] for order in orders}
        or len({child["name"] for child in children}) != len(children)
    ):
        return None

    reviewed = []
    entries = {}
    links, medications, items = {}, {}, {}
    for order in orders:
        name = order["name"]
        row, child = rows[name], by_request[name]
        medication, item = order["medication"], order["medication_item"]
        quantity = order["quantity"]
        if (
            not order["billing_status"] == row.billing_status_at_snapshot == "Pending"
            or order["status"] != "active-Medication Request Status"
            or order["docstatus"] != 1
            or child["docstatus"] != 1
            or not _identity(child["name"])
            or not order["order_group"] == child["parent"] == encounter["name"]
            or child["parenttype"] != "Patient Encounter"
            or child["parentfield"] != "drug_prescription"
            or any(order[key] != encounter[key] for key in ("patient", "company", "practitioner"))
            or not _identity(medication)
            or medication != child["medication"]
            or not item == child["drug_code"] == row.item_ref
            or type(quantity) is not int
            or quantity != row.quantity
            or quantity != order["total_dispensable_quantity"]
            or not order["qty_invoiced"] == order["number_of_repeats_allowed"] == 0
        ):
            return None

        pair = (medication, item)
        if pair not in links:
            matches = db.get_values(
                "Medication Linked Item",
                {"parent": medication, "parenttype": "Medication", "parentfield": "linked_items", "item": item},
                ["parent", "parenttype", "parentfield", "item", "is_billable", "stock_uom"],
                as_dict=True, cache=False, limit=2, order_by=None,
            )
            if len(matches) != 1:
                return None
            links[pair] = matches[0]
        link = links[pair]
        is_billable = link["is_billable"]
        if (
            link["parent"] != medication
            or link["parenttype"] != "Medication"
            or link["parentfield"] != "linked_items"
            or link["item"] != item
            or link["stock_uom"] != row.stock_uom
            or not _catalogue_display(row.stock_uom)
            or type(is_billable) is not int
            or is_billable not in (0, 1)
            or row.state != ("snapshot" if is_billable else "no_charge")
        ):
            return None

        if medication not in medications:
            matches = db.get_values(
                "Medication", {"name": medication}, ["name", "modified"],
                as_dict=True, cache=False, limit=1, order_by=None,
            )
            if not matches or matches[0]["name"] != medication:
                return None
            medications[medication] = matches[0]
        if item not in items:
            matches = db.get_values(
                "Item", {"name": item},
                ["name", "item_code", "item_name", "stock_uom", "disabled", "is_stock_item", "is_sales_item"],
                as_dict=True, cache=False, limit=1, order_by=None,
            )
            if not matches or not matches[0]["name"] == matches[0]["item_code"] == item:
                return None
            items[item] = matches[0]
        item_record = items[item]
        label = item_record["item_name"]
        if (
            item_record["stock_uom"] != row.stock_uom
            or not isinstance(label, str)
            or len(label) > 80
            or not _catalogue_display(label.strip())
            or label.strip() != row.service_display
            or any(type(item_record[key]) is not int or item_record[key] != expected for key, expected in (
                ("disabled", 0), ("is_stock_item", 1), ("is_sales_item", 1),
            ))
        ):
            return None

        reviewed.append({
            "request": name, "medication": medication, "item_code": item,
            "billable": bool(is_billable), "stock_uom": link["stock_uom"], "quantity": quantity,
            # Doctor retains the request's native version and normalizes Medication.modified.
            "request_version": str(order["modified"]),
            "medication_version": _revision_timestamp(medications[medication]["modified"]),
        })
        entry = {"item_ref": item, "service_display": label.strip(), "source": CATALOGUE_SOURCE}
        if entries.setdefault(item, entry) != entry:
            return None

    billing_rows = medication_billing_rows(encounter["company"], tuple(reviewed))
    return sorted(billing_rows, key=lambda row: row["source_ref"]), [entries[item] for item in sorted(entries)]
