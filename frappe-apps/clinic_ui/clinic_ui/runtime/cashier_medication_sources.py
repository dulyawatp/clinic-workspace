"""Narrow medication billing evidence for an already-checked shared visit."""

from clinic_ui.core.cashier_billing_handoff import CATALOGUE_SOURCE, _catalogue_display
from clinic_ui.endpoints.linked_encounter import LinkedEncounterError
from clinic_ui.runtime.medication_billing_evidence import _identity, _revision_timestamp
from clinic_ui.runtime.medication_billing_rows import medication_billing_rows


def _catalogue_evidence(db, medication, item):
    return db.sql(
        """SELECT m.name AS medication, m.modified, l.parent, l.parenttype, l.parentfield,
                  l.item, l.is_billable, l.stock_uom,
                  i.name AS item_name_key, i.item_code, i.item_name,
                  i.stock_uom AS item_stock_uom, i.disabled, i.is_stock_item, i.is_sales_item
           FROM `tabMedication Linked Item` l
           JOIN `tabMedication` m ON m.name = l.parent
           JOIN `tabItem` i ON i.name = l.item
           WHERE l.parent = %s AND l.parenttype = 'Medication' AND l.parentfield = 'linked_items'
             AND l.item = %s
           LIMIT 2""",
        (medication, item), as_dict=True,
    )


def medication_sources(db, encounter, rows):
    """Return sorted Doctor billing rows and catalogue entries, or None."""
    limit = len(rows) + 1
    children = db.sql(
        """SELECT name, parent, parenttype, parentfield, docstatus,
                  medication_request, medication, drug_code
           FROM `tabDrug Prescription`
           WHERE parent = %s AND parenttype = 'Patient Encounter' AND parentfield = 'drug_prescription'
           LIMIT %s""",
        (encounter["name"], limit), as_dict=True,
    )
    orders = db.sql(
        """SELECT name, order_group, docstatus, patient, company, practitioner, status, billing_status,
                  medication, medication_item, quantity, qty_invoiced, number_of_repeats_allowed,
                  total_dispensable_quantity, modified
           FROM `tabMedication Request` WHERE order_group = %s LIMIT %s""",
        (encounter["name"], limit), as_dict=True,
    )
    return _rebuild_sources(encounter, rows, children, orders, lambda med, item: _catalogue_evidence(db, med, item))


_CHILD_FIELDS = (
    "name", "parent", "parenttype", "parentfield", "docstatus", "medication_request",
    "medication", "drug_code",
)
_REQUEST_FIELDS = (
    "name", "order_group", "docstatus", "patient", "company", "practitioner", "status",
    "billing_status", "medication", "medication_item", "quantity", "qty_invoiced",
    "number_of_repeats_allowed", "total_dispensable_quantity", "modified",
)
_LINK_FIELDS = ("parent", "parenttype", "parentfield", "item", "is_billable", "stock_uom")


def _tuple_shape(row, fields):
    return isinstance(row, tuple) and len(row) == len(fields)


def _locked_primary(cursor, table, name, fields):
    cursor.execute(
        f"SELECT {', '.join(fields)} FROM `tab{table}` FORCE INDEX (`PRIMARY`) "
        "WHERE name = %s FOR UPDATE NOWAIT",
        (name,),
    )
    row = cursor.fetchone()
    if not _tuple_shape(row, fields) or row[0] != name:
        return None
    return {field.split(" AS ")[-1]: value for field, value in zip(fields, row)}


def _locked_catalogue_evidence(cursor, medication, item):
    med = _locked_primary(cursor, "Medication", medication, ("name AS medication", "modified"))
    if med is None:
        return ()
    item_record = _locked_primary(cursor, "Item", item, (
        "name AS item_name_key", "item_code", "item_name", "stock_uom AS item_stock_uom",
        "disabled", "is_stock_item", "is_sales_item",
    ))
    if item_record is None:
        return ()
    cursor.execute(
        f"SELECT {', '.join(_LINK_FIELDS)} FROM `tabMedication Linked Item` FORCE INDEX (`parent`) "
        "WHERE parent = %s AND parenttype = %s AND parentfield = %s AND item = %s "
        "LIMIT 2 FOR UPDATE NOWAIT",
        (medication, "Medication", "linked_items", item),
    )
    links = cursor.fetchall()
    if len(links) != 1 or not _tuple_shape(links[0], _LINK_FIELDS):
        return ()
    return ({**med, **dict(zip(_LINK_FIELDS, links[0])), **item_record},)


def locked_medication_sources(cursor, encounter, rows):
    """Rebuild reviewed evidence with caller-owned locks.

    Exact request locks do not prove absence of unrelated requests in the order_group.
    """
    cursor.execute(
        f"SELECT {', '.join(_CHILD_FIELDS)} FROM `tabDrug Prescription` FORCE INDEX (`parent`) "
        "WHERE parent = %s AND parenttype = %s AND parentfield = %s "
        "LIMIT %s FOR UPDATE NOWAIT",
        (encounter["name"], "Patient Encounter", "drug_prescription", len(rows) + 1),
    )
    current = cursor.fetchall()
    if len(current) != len(rows) or any(not _tuple_shape(row, _CHILD_FIELDS) for row in current):
        return None
    children = [dict(zip(_CHILD_FIELDS, row)) for row in current]
    orders = []
    for name in sorted(rows):
        order = _locked_primary(cursor, "Medication Request", name, _REQUEST_FIELDS)
        if order is None:
            return None
        orders.append(order)
    try:
        return _rebuild_sources(
            encounter, rows, children, orders,
            lambda med, item: _locked_catalogue_evidence(cursor, med, item),
        )
    except LinkedEncounterError:
        return None


def _rebuild_sources(encounter, rows, children, orders, catalogue_evidence):
    by_request = {child["medication_request"]: child for child in children}
    if (
        not len(orders) == len(children) == len(rows)
        or not set(by_request) == set(rows) == {order["name"] for order in orders}
        or len({child["name"] for child in children}) != len(children)
    ):
        return None

    reviewed = []
    entries = {}
    for order in orders:
        name = order["name"]
        row, child = rows[name], by_request[name]
        medication, item = order["medication"], order["medication_item"]
        quantity = order["quantity"]
        if (
            row.state != "snapshot"
            or not order["billing_status"] == row.billing_status_at_snapshot == "Pending"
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

        evidence = catalogue_evidence(medication, item)
        if len(evidence) != 1:
            return None
        link = evidence[0]
        label = link["item_name"]
        if (
            not link["medication"] == link["parent"] == medication
            or link["parenttype"] != "Medication"
            or link["parentfield"] != "linked_items"
            or not link["item"] == link["item_name_key"] == link["item_code"] == item
            or not link["stock_uom"] == link["item_stock_uom"] == row.stock_uom
            or not _catalogue_display(row.stock_uom)
            or not isinstance(label, str)
            or len(label) > 80
            or not _catalogue_display(label.strip())
            or label.strip() != row.service_display
            or any(type(link[key]) is not int or link[key] != expected for key, expected in (
                ("is_billable", 1), ("disabled", 0), ("is_stock_item", 1), ("is_sales_item", 1),
            ))
        ):
            return None

        reviewed.append({
            "request": name, "medication": medication, "item_code": item,
            "billable": True, "stock_uom": link["stock_uom"], "quantity": quantity,
            # Doctor retains the request's native version and normalizes Medication.modified.
            "request_version": str(order["modified"]),
            "medication_version": _revision_timestamp(link["modified"]),
        })
        entry = {"item_ref": item, "service_display": label.strip(), "source": CATALOGUE_SOURCE}
        if entries.setdefault(item, entry) != entry:
            return None

    billing_rows = medication_billing_rows(encounter["company"], tuple(reviewed))
    return sorted(billing_rows, key=lambda row: row["source_ref"]), [entries[item] for item in sorted(entries)]
