"""Explicit, full-prescription native Pick List preparation."""

from datetime import datetime
from hashlib import sha256
from hmac import compare_digest
import json
import re
from typing import NamedTuple

from clinic_ui.core import policy
from clinic_ui.endpoints.linked_encounter import LinkedEncounterError
from clinic_ui.runtime import dispensing_lot_demand, dispensing_lots, dispensing_stock
from clinic_ui.runtime.cashier_review_transaction import invoice_review_transaction
from clinic_ui.runtime.dispensing_orders import review_order_source
from clinic_ui.runtime.dispensing_settlement import _exact_doc
from clinic_ui.runtime.dispensing_stock import outstanding_quantity
from clinic_ui.runtime.visit_settlement import _money
from clinic_ui.runtime.dispensing_preparation import (
    _DETAIL_FIELDS, _LINK, _LOCATION, _LOCATION_FIELDS, _PICK, _WAREHOUSE_FIELDS,
    _check_pick, _eligible_warehouse, _existing_pick, _list_names, _numeric_zero,
    _positive, _read_doc, _require_fields, _require_pick_fields, preparation_for_order,
)
from clinic_ui.runtime.production_linked import _identity


_REQUEST = "Medication Request"
_BIN = "Bin"
_BIN_FIELDS = ("item_code", "warehouse", "company", "stock_uom", "actual_qty")
_PARENT_REFERENCES = ("customer", "customer_name", "parent_warehouse", "material_request", "work_order", "amended_from")
_ROW_ZERO = ("transferred_qty", "stock_reserved_qty")
_LINK_FLAGS = {
    "permlevel": 2, "reqd": 0, "no_copy": 1, "print_hide": 1, "report_hide": 1, "hidden": 0, "read_only": 0,
}
_CONFIRM_FIELDS = {"request", "version", "warehouse", "action", "review_token"}
_ACTION_STATES = {"create": "unpicked", "submit": "draft"}


class _PickFacts(NamedTuple):
    name: str
    version: str
    owner: str
    docstatus: int
    row: str
    row_version: str
    parent_references: tuple
    row_values: tuple


def _version(value):
    if isinstance(value, datetime):
        value = str(value)
    if not _identity(value):
        raise ValueError()
    return value


def _row_values(order):
    quantity = order["quantity"]
    values = {
        _LINK: order["request"], "item_code": order["item_code"], "warehouse": order["warehouse"],
        "qty": quantity, "stock_qty": quantity, "picked_qty": quantity, "conversion_factor": 1,
        "uom": order["stock_uom"], "stock_uom": order["stock_uom"],
    }
    if "batch_no" in order:
        values.update(batch_no=order["batch_no"], use_serial_batch_fields=1)
    return values


def _draft(gateway, order):
    pick = gateway._new_dispensing_pick(order["company"])
    pick.append("locations", _row_values(order))
    return pick


def _pick_metas(gateway):
    frappe = gateway.frappe
    parent = frappe.get_meta(_PICK, cached=False)
    location = frappe.get_meta(_LOCATION, cached=False)
    link = location.get_field(_LINK)
    if (
        link is None or (link.fieldtype, link.options) != ("Link", _REQUEST)
        or any(type(getattr(link, key, None)) is not int or getattr(link, key) != value
               for key, value in _LINK_FLAGS.items())
        or any(getattr(link, key, None) not in (None, "") for key in ("default", "fetch_from"))
        or getattr(link, "mandatory_depends_on", None)
    ):
        raise ValueError()
    _require_pick_fields(gateway, parent_meta=parent, location_meta=location)
    _require_fields(gateway, _LOCATION, _ROW_ZERO, parenttype=_PICK, meta=location)
    return parent, location


def _permit_write(gateway, doc, actor, order, action, metas):
    frappe = gateway.frappe
    for permission in ("read", "write", action):
        if not frappe.permissions.has_permission(_PICK, ptype=permission, doc=doc, user=actor, print_logs=False):
            raise ValueError()
    parent, location = metas
    # Native child permlevels are inherited from the parent; use its uncached
    # permissions rather than letting the child lookup reload a cached parent.
    levels = parent.get_permlevel_access("write", user=actor)
    for meta, doctype, fields, parenttype in (
        (parent, _PICK, ("company", "purpose", "pick_manually", "locations", "per_delivered", "delivery_status",
                         *_PARENT_REFERENCES), None),
        (location, _LOCATION, tuple(_row_values(order)), _PICK),
    ):
        _require_fields(gateway, doctype, fields, parenttype=parenttype, meta=meta)
        if any(meta.get_field(field).permlevel not in levels for field in fields):
            raise ValueError()


def _pick_facts(gateway, pick):
    _require_fields(gateway, _PICK, _PARENT_REFERENCES)
    _require_fields(gateway, _LOCATION, _ROW_ZERO, parenttype=_PICK)
    row = pick.locations[0]
    if any(getattr(pick, field) not in (None, "") for field in _PARENT_REFERENCES) or any(
        not _numeric_zero(getattr(row, field)) for field in _ROW_ZERO
    ):
        raise ValueError()
    return _PickFacts(
        pick.name, _version(pick.modified), pick.owner, int(pick.docstatus),
        row.name, _version(row.modified),
        tuple(getattr(pick, field) for field in _PARENT_REFERENCES),
        tuple(getattr(row, field) for field in (*_LOCATION_FIELDS, *_ROW_ZERO)),
    )


def _stock(gateway, order, actor):
    frappe = gateway.frappe
    warehouse = order["warehouse"]
    _require_fields(gateway, "Warehouse", _WAREHOUSE_FIELDS)
    _require_fields(gateway, _BIN, _BIN_FIELDS)
    if not _eligible_warehouse(frappe, warehouse, order["company"], actor):
        raise ValueError()
    # Reject ambiguous balances even when another Bin is not visible. This is
    # anonymous, non-locking evidence; only the exact authorized Bin is locked.
    matches = frappe.db.sql(
        "SELECT 1 FROM `tabBin` WHERE item_code = %s AND warehouse = %s LIMIT 2",
        (order["item_code"], warehouse),
    )
    if not isinstance(matches, (tuple, list)) or len(matches) != 1:
        raise ValueError()
    names = _list_names(frappe, _BIN, {key: order[key] for key in ("item_code", "warehouse")}, 2)
    if len(names) != 1:
        raise ValueError()
    balance = _read_doc(frappe, _BIN, names[0], actor)
    if (
        balance is None or any(getattr(balance, key) != order[key] for key in _BIN_FIELDS[:-1])
        or not _positive(balance.actual_qty) or balance.actual_qty < order["quantity"]
    ):
        raise ValueError()
    return balance.name, balance.actual_qty


class _Proposal(NamedTuple):
    review: dict
    facts: _PickFacts | None
    stock: tuple | None
    visit: tuple
    invoice: tuple | None


def _proposal(gateway, request_name, version, warehouse, batch_no=None):
    frappe = gateway.frappe
    actor = frappe.session.user
    if (
        not _identity(request_name) or not _identity(version)
        or warehouse is not None and not _identity(warehouse)
        or batch_no is not None and not _identity(batch_no)
    ):
        raise ValueError()
    stored_roles = gateway.fresh_user_roles(actor)
    cached_roles = frappe.get_roles(actor)
    if (
        stored_roles is None or not isinstance(cached_roles, (tuple, list))
        or any(not isinstance(role, str) or not role for role in cached_roles)
        or set(stored_roles) != set(cached_roles).difference(policy.AUTOMATIC_FRAMEWORK_ROLES)
    ):
        raise ValueError()
    detail, request, invoice = review_order_source(gateway, request_name, version)
    visit = (request.company, request.patient, request.order_group)
    billed = (invoice.name, _version(invoice.modified)) if invoice is not None else None
    child = None
    if invoice is not None:
        line, = (row for row in invoice.items if (row.reference_dt, row.reference_dn) == (_REQUEST, request.name))
        child = (line.name, _version(line.modified))
    reviewed = preparation_for_order(gateway, detail, batch_no=batch_no)
    order = {field: reviewed[field] for field in _DETAIL_FIELDS}
    if (
        order["request"] != request_name or order["version"] != version
        or not _positive(order["quantity"]) or order["quantity"] != int(order["quantity"])
        or reviewed["state"] not in ("unpicked", "draft", "submitted")
    ):
        raise ValueError()
    order["quantity"] = int(order["quantity"])
    if batch_no is not None:
        order["batch_no"] = batch_no
    metas = _pick_metas(gateway)
    state = reviewed["state"]
    facts = None
    if state == "unpicked":
        if warehouse is None or not any(
            balance["warehouse"] == warehouse and balance["actual_qty"] >= order["quantity"]
            for balance in reviewed["balances"]
        ):
            raise ValueError()
        order["warehouse"] = warehouse
        _permit_write(gateway, _draft(gateway, order), actor, order, "create", metas)
    else:
        if warehouse is not None:
            raise ValueError()
        pick = _existing_pick(gateway, order, actor, allow_tracked=batch_no is not None)
        if pick.docstatus != (0 if state == "draft" else 1):
            raise ValueError()
        order["warehouse"] = pick.locations[0].warehouse
        facts = _pick_facts(gateway, pick)
        if state == "draft":
            _permit_write(gateway, pick, actor, order, "submit", metas)
    result = {
        **order, "state": state, "pick": facts.name if facts else None,
        "pick_version": facts.version if facts else None, "review_token": None,
    }
    batch = None
    if batch_no is not None:
        batch = dispensing_lots.batch_evidence(gateway, order, batch_no)
        if batch.batch_no != batch_no:
            raise ValueError()
        result["expiry_date"] = batch.expiry_date
    stock = None
    if state != "submitted":
        stock = _stock(gateway, order, actor)
        evidence = ["clinic-ui:dispensing-pick:v2", actor, result, stock, _row_values(order), facts, visit, billed, child]
        if batch is not None:
            excluded = {facts.row} if facts is not None else set()
            other_bin, other_lots = dispensing_stock.outstanding_quantities(frappe.db, order, excluded, tracked=True)
            if (
                _money(stock[1]) < order["quantity"] + other_bin
                or batch.available < order["quantity"] + other_lots.get(batch_no, 0)
            ):
                raise ValueError()
            evidence.append((batch.version, batch.expiry_date, str(batch.available), str(other_bin),
                             {name: str(qty) for name, qty in other_lots.items()}))
        encoded = json.dumps(evidence, sort_keys=True, separators=(",", ":"))
        result["review_token"] = sha256(encoded.encode()).hexdigest()
    return _Proposal(result, facts, stock, visit, billed)


def review_pick(gateway, request_name, version, warehouse, batch_no=None):
    try:
        return _proposal(gateway, request_name, version, warehouse, batch_no).review
    except Exception:
        raise LinkedEncounterError("dispensing pick review unavailable") from None


def prepared_medication(gateway, request_name, version):
    """Read submitted pick and current stock evidence without reserving stock."""
    try:
        proposal = _proposal(gateway, request_name, version, None)
        review, facts = proposal.review, proposal.facts
        if review["state"] != "submitted" or facts is None or facts.docstatus != 1:
            raise ValueError()
        bin_name, actual_qty = _stock(gateway, review, gateway.frappe.session.user)
        return {
            **{field: review[field] for field in (*_DETAIL_FIELDS, "warehouse")},
            "pick": facts.name, "pick_version": facts.version, "pick_item": facts.row,
            "bin": bin_name, "actual_qty": actual_qty,
        }
    except Exception:
        raise LinkedEncounterError("prepared medication unavailable") from None


def _lock(frappe, doctype, name, *, version=None):
    # All call sites supply fixed table names. Collation cannot widen the
    # identity accepted by the app; name equality can use the primary key.
    fields = "name, modified" if version is not None else "name"
    rows = frappe.db.sql(f"SELECT {fields} FROM `tab{doctype}` WHERE name = %s FOR UPDATE", (name,))
    if len(rows) != 1 or rows[0][0] != name or (version is not None and _version(rows[0][1]) != version):
        raise ValueError()


def _checked_hydration(gateway, review, name, actor):
    frappe = gateway.frappe
    _require_pick_fields(gateway)
    # Native hydration locks children by their indexed parent, not the MR link.
    pick = frappe.get_doc(_PICK, name, for_update=True)
    if pick.doctype != _PICK or pick.name != name or not frappe.permissions.has_permission(
        _PICK, ptype="read", doc=pick, user=actor, print_logs=False,
    ):
        raise ValueError()
    _check_pick(gateway, review, actor, pick, for_update=True)
    if pick.locations[0].warehouse != review["warehouse"]:
        raise ValueError()
    return pick, _pick_facts(gateway, pick)


def _review_selection(gateway, expected):
    if not isinstance(expected, dict) or expected.keys() not in (_CONFIRM_FIELDS, _CONFIRM_FIELDS | {"batch_no"}):
        raise ValueError()
    request, version, warehouse, action, token = (
        expected[key] for key in ("request", "version", "warehouse", "action", "review_token")
    )
    if (
        not _identity(warehouse) or action not in _ACTION_STATES
        or not isinstance(token, str) or re.fullmatch("[0-9a-f]{64}", token) is None
        or "batch_no" in expected and not _identity(expected["batch_no"])
    ):
        raise ValueError()
    selected = warehouse if action == "create" else None
    before = _proposal(gateway, request, version, selected, expected.get("batch_no"))
    review = before.review
    if (
        review["state"] != _ACTION_STATES[action] or review["warehouse"] != warehouse
        or not compare_digest(review["review_token"], token)
    ):
        raise ValueError()
    return before


def _write_pick(gateway, actor, action, review, facts):
    metas = _pick_metas(gateway)
    if action == "create":
        pick = _draft(gateway, review)
        _permit_write(gateway, pick, actor, review, "create", metas)
        gateway._insert_dispensing_pick(pick)
        name = pick.name
    else:
        name = review["pick"]
        pick, hydrated = _checked_hydration(gateway, review, name, actor)
        if hydrated != facts:
            raise ValueError()
        _permit_write(gateway, pick, actor, review, "submit", metas)
        gateway._submit_dispensing_pick(pick)
    if not _identity(name):
        raise ValueError()
    pick, stored = _checked_hydration(gateway, review, name, actor)
    if pick.docstatus != (0 if action == "create" else 1) or (
        facts is not None and stored.row != facts.row
    ):
        raise ValueError()


def confirm_pick(gateway, expected):
    """Check every selection before the first write; caller owns rollback."""
    try:
        rows = expected["selections"] if expected.keys() == {"selections"} else [expected]
        rows = sorted(rows, key=lambda row: row["request"])
        if len({row["request"] for row in rows}) != len(rows):
            raise ValueError()
        action, = {row["action"] for row in rows}
        frappe = gateway.frappe
        actor = frappe.session.user
        proposals = [_review_selection(gateway, row) for row in rows]
        visit, = {proposal.visit for proposal in proposals}
        if len(rows) > 1 and not all(map(_identity, visit)):
            raise ValueError()
        demand = {}
        for proposal in proposals:
            name, available = proposal.stock
            demand[name] = demand.get(name, 0) + proposal.review["quantity"]
            if demand[name] > available:
                raise ValueError()

        for name, version in sorted({p.invoice for p in proposals if p.invoice}):
            locked = _exact_doc(frappe, "Sales Invoice", name, for_update=True)
            if _version(locked.modified) != version:
                raise ValueError()
        for row in rows:
            _lock(frappe, _REQUEST, row["request"], version=row["version"])
        for proposal in proposals:
            facts = proposal.facts
            if facts is not None:
                _lock(frappe, _PICK, facts.name, version=facts.version)
                _lock(frappe, _LOCATION, facts.row)
        for name in sorted(demand):
            _lock(frappe, _BIN, name)
        with invoice_review_transaction(frappe):
            if [_review_selection(gateway, row) for row in rows] != proposals:
                raise ValueError()
            # Other staff's picks may consume this Bin without changing its quantity.
            # Selected drafts already count in demand; never subtract them twice.
            tracked = [p for p in proposals if "batch_no" in p.review]
            ordinary = [p for p in proposals if "batch_no" not in p.review]
            plain_bins = {p.stock[0]: p for p in ordinary}
            if any(p.stock[0] in plain_bins for p in tracked):
                raise ValueError()
            selected = {p.facts.row for p in ordinary if p.facts is not None}
            for name, proposal in plain_bins.items():
                other = outstanding_quantity(frappe.db, proposal.review, selected)
                if _money(proposal.stock[1]) < demand[name] + other:
                    raise ValueError()
            if tracked:
                dispensing_lot_demand.check_lot_demand(gateway, [
                    (p.review, p.stock[1], p.facts.row if p.facts is not None else None) for p in tracked
                ])
        for proposal in proposals:
            _write_pick(gateway, actor, action, proposal.review, proposal.facts)
    except Exception:
        raise LinkedEncounterError("dispensing pick confirmation unavailable") from None
