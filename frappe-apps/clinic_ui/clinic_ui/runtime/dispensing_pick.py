"""Explicit, full-prescription native Pick List preparation."""

from datetime import datetime
from hashlib import sha256
from hmac import compare_digest
import json
import re
from typing import NamedTuple

from clinic_ui.core import policy
from clinic_ui.endpoints.linked_encounter import LinkedEncounterError
from clinic_ui.runtime.cashier_review_transaction import invoice_review_transaction
from clinic_ui.runtime.dispensing_preparation import (
    _DETAIL_FIELDS, _LINK, _LOCATION, _LOCATION_FIELDS, _PICK, _WAREHOUSE_FIELDS,
    _check_pick, _eligible_warehouse, _existing_pick, _list_names, _numeric_zero,
    _positive, _read_doc, _require_fields, _require_pick_fields, review_preparation,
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
    return {
        _LINK: order["request"], "item_code": order["item_code"], "warehouse": order["warehouse"],
        "qty": quantity, "stock_qty": quantity, "picked_qty": quantity, "conversion_factor": 1,
        "uom": order["stock_uom"], "stock_uom": order["stock_uom"],
    }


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


def _proposal(gateway, request_name, version, warehouse):
    frappe = gateway.frappe
    actor = frappe.session.user
    if not _identity(request_name) or not _identity(version) or (warehouse is not None and not _identity(warehouse)):
        raise ValueError()
    stored_roles = gateway.fresh_user_roles(actor)
    cached_roles = frappe.get_roles(actor)
    if (
        stored_roles is None or not isinstance(cached_roles, (tuple, list))
        or any(not isinstance(role, str) or not role for role in cached_roles)
        or set(stored_roles) != set(cached_roles).difference(policy.AUTOMATIC_FRAMEWORK_ROLES)
    ):
        raise ValueError()
    reviewed = review_preparation(gateway, request_name, version)
    order = {field: reviewed[field] for field in _DETAIL_FIELDS}
    if (
        order["request"] != request_name or order["version"] != version
        or not _positive(order["quantity"]) or order["quantity"] != int(order["quantity"])
        or reviewed["state"] not in ("unpicked", "draft", "submitted")
    ):
        raise ValueError()
    order["quantity"] = int(order["quantity"])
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
        pick = _existing_pick(gateway, order, actor)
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
    stock = None
    if state != "submitted":
        stock = _stock(gateway, order, actor)
        encoded = json.dumps(
            ["clinic-ui:dispensing-pick:v1", actor, result, stock, _row_values(order), facts],
            sort_keys=True, separators=(",", ":"),
        )
        result["review_token"] = sha256(encoded.encode()).hexdigest()
    return result, facts, stock


def review_pick(gateway, request_name, version, warehouse):
    try:
        return _proposal(gateway, request_name, version, warehouse)[0]
    except Exception:
        raise LinkedEncounterError("dispensing pick review unavailable") from None


def prepared_medication(gateway, request_name, version):
    """Read submitted pick and current stock evidence without reserving stock."""
    try:
        review, facts, _ = _proposal(gateway, request_name, version, None)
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


def confirm_pick(gateway, expected):
    """Reauthorize under exact locks; caller owns commit/rollback and acknowledgement."""
    try:
        if not isinstance(expected, dict) or expected.keys() != _CONFIRM_FIELDS:
            raise ValueError()
        request, version, warehouse, action, token = (
            expected[key] for key in ("request", "version", "warehouse", "action", "review_token")
        )
        if (
            not _identity(warehouse) or action not in _ACTION_STATES
            or not isinstance(token, str) or re.fullmatch("[0-9a-f]{64}", token) is None
        ):
            raise ValueError()
        selected = warehouse if action == "create" else None
        before = _proposal(gateway, request, version, selected)
        review, facts, stock = before
        if (
            review["state"] != _ACTION_STATES[action] or review["warehouse"] != warehouse
            or not compare_digest(review["review_token"], token)
        ):
            raise ValueError()

        frappe = gateway.frappe
        actor = frappe.session.user
        # This serializes Clinic writers for one prescription, not Desk
        # writers. Never lock a scan on the custom MR link.
        _lock(frappe, _REQUEST, request, version=version)
        if facts is not None:
            _lock(frappe, _PICK, facts.name, version=facts.version)
            _lock(frappe, _LOCATION, facts.row)
        _lock(frappe, _BIN, stock[0])
        with invoice_review_transaction(frappe):
            if _proposal(gateway, request, version, selected) != before:
                raise ValueError()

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
    except Exception:
        raise LinkedEncounterError("dispensing pick confirmation unavailable") from None
