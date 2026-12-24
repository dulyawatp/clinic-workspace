"""Explicit recovery of one exact, undelivered Clinic Pick List."""

from hashlib import sha256
from hmac import compare_digest
import json
import re
from typing import NamedTuple

from clinic_ui.core import policy
from clinic_ui.endpoints.linked_encounter import LinkedEncounterError
from clinic_ui.runtime import dispensing_bundle_recovery
from clinic_ui.runtime.cashier_estimate_sources import _exists
from clinic_ui.runtime.cashier_review_transaction import invoice_review_transaction
from clinic_ui.runtime.dispensing_orders import review_order_source
from clinic_ui.runtime.dispensing_pick import _pick_facts, _pick_metas, _version
from clinic_ui.runtime.dispensing_preparation import (
    _DETAIL_FIELDS, _LINK, _LOCATION, _LOCATION_FIELDS, _PICK, _check_pick, _existing_pick, _flag,
    _numeric_zero, _positive, _require_fields,
)
from clinic_ui.runtime.dispensing_settlement import _exact_doc
from clinic_ui.runtime.production_linked import _identity


_REQUEST = "Medication Request"
_INVOICE = "Sales Invoice"
_DN_ITEM = "Delivery Note Item"
_BUNDLE = "Serial and Batch Bundle"
_CONFIRM_FIELDS = {"request", "version", "pick", "pick_version", "action", "review_token"}
_ACTIONS = {0: "delete", 1: "cancel"}


class _Proposal(NamedTuple):
    review: dict
    facts: tuple
    invoice: tuple | None
    bundle: str | None


def _check_external_links(doc):
    from frappe.model.delete_doc import check_if_doc_is_dynamically_linked, check_if_doc_is_linked

    # Native Cancel checks submitted backlinks, and the Pick controller
    # exempts additional doctypes. Also check draft backlinks before either action.
    for target in (doc, doc.locations[0]):
        check_if_doc_is_linked(target)
        check_if_doc_is_dynamically_linked(target)


def _permit(frappe, actor, pick, action):
    permissions = ("read", "delete") if action == "delete" else ("read", "write", "cancel")
    if any(frappe.permissions.has_permission(
        _PICK, ptype=ptype, doc=pick, user=actor, print_logs=False,
    ) is not True for ptype in permissions):
        raise ValueError()


def _refresh_pick_permissions(frappe, actor, fresh):
    cached = frappe.get_meta(_PICK)
    cache = frappe.local.role_permissions
    if fresh.name != _PICK or cached.name != _PICK or not isinstance(cache, dict):
        raise ValueError()
    # Native has_permission uses cached metadata and per-user owner/nonowner
    # grants shared across DB connections. Check parity and leave fresh grants
    # in the cache for the native document-specific decision and lifecycle.
    for is_owner in (False, True):
        key = (_PICK, actor, is_owner)
        cache.pop(key, None)
        before = frappe.permissions.get_role_permissions(cached, user=actor, is_owner=is_owner)
        cache.pop(key, None)
        current = frappe.permissions.get_role_permissions(fresh, user=actor, is_owner=is_owner)
        if cache.get(key) is not current or not isinstance(current, dict) or before != current:
            raise ValueError()


def _check_item(gateway, order, row):
    frappe = gateway.frappe
    _require_fields(
        gateway, "Item", ("stock_uom", "is_stock_item", "has_batch_no", "has_serial_no"),
        meta=frappe.get_meta("Item", cached=False),
    )
    item = _exact_doc(frappe, "Item", order["item_code"])
    batch = row.batch_no if row.batch_no not in (None, "") else None
    if (
        item.stock_uom != order["stock_uom"] or not _flag(item.is_stock_item, 1)
        or not _flag(item.has_serial_no, 0)
        or not _flag(item.has_batch_no, int(batch is not None))
        or (batch is not None and not _identity(batch))
    ):
        raise ValueError()
    # Existing direct allocation is checked by _existing_pick/_check_pick;
    # no Bin, Batch availability or expiry check for recovery.
    return batch


def _check_conflicts(gateway, request, invoice, pick, bundle):
    db = gateway.frappe.db
    row = pick.locations[0]
    if row.serial_no not in (None, ""):
        raise ValueError()
    delivery_refs = {_LINK: request, "against_pick_list": pick.name, "pick_list_item": row.name}
    billed = None
    if invoice is not None:
        _require_fields(gateway, "Sales Invoice Item", ("sales_order", "so_detail"), parenttype=_INVOICE)
        line, = (line for line in invoice.items if (line.reference_dt, line.reference_dn) == (_REQUEST, request))
        if any(getattr(line, key) not in (None, "") for key in ("sales_order", "so_detail")):
            raise ValueError()
        delivery_refs["si_detail"] = line.name
        billed = (invoice.name, _version(invoice.modified), line.name, _version(line.modified))
        names = {item.name for item in invoice.items}
        if len(names) != len(invoice.items) or not all(map(_identity, names)):
            raise ValueError()
        # Partial fulfillment may have notes for other exact invoice lines.
        # A header-only, dangling or collation-only link could target this line.
        others = names - {line.name}
        linked = db.get_values(
            _DN_ITEM, {"against_sales_invoice": invoice.name}, ["against_sales_invoice", "si_detail"],
            as_dict=True, cache=False, order_by=None,
        )
        if not isinstance(linked, (tuple, list)) or any(
            hit["against_sales_invoice"] != invoice.name or hit["si_detail"] not in others for hit in linked
        ):
            raise ValueError()
    if any(_exists(db, _DN_ITEM, {field: value}) for field, value in delivery_refs.items()):
        raise ValueError()
    # Native on_cancel/on_trash can bypass or change these references.
    for doctype, prefix in (
        ("Stock Reservation Entry", ""), ("Stock Reservation Entry", "from_"),
        ("Stock Ledger Entry", ""),
    ):
        if any(_exists(db, doctype, {f"{prefix}voucher_type": _PICK, f"{prefix}{field}": value})
               for field, value in (("voucher_no", pick.name), ("voucher_detail_no", row.name))):
            raise ValueError()
    if bundle is not None:
        dispensing_bundle_recovery.verify_bundle_release(gateway, pick)
    else:
        if any(_exists(db, _BUNDLE, {"voucher_type": _PICK, field: value})
               for field, value in (("voucher_no", pick.name), ("voucher_detail_no", row.name))):
            raise ValueError()
        _check_external_links(pick)
    return billed


def _proposal(gateway, request_name, version):
    frappe = gateway.frappe
    actor = frappe.session.user
    if not all(map(_identity, (actor, request_name, version))):
        raise ValueError()
    stored_roles = gateway.fresh_user_roles(actor)
    cached_roles = frappe.get_roles(actor)
    if (
        stored_roles is None or not isinstance(cached_roles, (tuple, list))
        or any(not _identity(role) for role in cached_roles)
        or set(stored_roles) != set(cached_roles).difference(policy.AUTOMATIC_FRAMEWORK_ROLES)
    ):
        raise ValueError()
    detail, request, invoice = review_order_source(gateway, request_name, version)
    order = {field: detail[field] for field in _DETAIL_FIELDS}
    if (
        (order["request"], order["version"]) != (request_name, version)
        or not _positive(order["quantity"]) or order["quantity"] != int(order["quantity"])
    ):
        raise ValueError()
    order["quantity"] = int(order["quantity"])
    fresh, _ = _pick_metas(gateway)
    _refresh_pick_permissions(frappe, actor, fresh)
    pick = _existing_pick(gateway, order, actor, allow_tracked=True)
    facts = _pick_facts(gateway, pick)
    action = _ACTIONS[facts.docstatus]
    _permit(frappe, actor, pick, action)
    row = pick.locations[0]
    batch = _check_item(gateway, order, row)
    bundle = row.serial_and_batch_bundle
    if bundle in (None, ""):
        bundle = None
    if (batch is not None and action == "cancel") != (bundle is not None) or (
        bundle is not None and not _identity(bundle)
    ):
        raise ValueError()
    billed = _check_conflicts(gateway, request_name, invoice, pick, bundle)
    review = {
        **order, "warehouse": row.warehouse, "pick": facts.name, "pick_version": facts.version,
        "batch_no": batch, "action": action,
    }
    visit = (request.company, request.patient, request.order_group)
    evidence = json.dumps(
        ["clinic-ui:dispensing-pick-recovery:v1", actor, review, facts, visit, billed],
        sort_keys=True, separators=(",", ":"),
    )
    review["review_token"] = sha256(evidence.encode()).hexdigest()
    return _Proposal(review, facts, billed[:2] if billed else None, bundle)


def review_pick_recovery(gateway, request_name, version):
    try:
        return _proposal(gateway, request_name, version).review
    except Exception:
        raise LinkedEncounterError("dispensing pick recovery review unavailable") from None


def _selection(gateway, expected):
    proposal = _proposal(gateway, expected["request"], expected["version"])
    if (
        any(proposal.review[key] != expected[key] for key in _CONFIRM_FIELDS - {"review_token"})
        or not compare_digest(proposal.review["review_token"], expected["review_token"])
    ):
        raise ValueError()
    return proposal


def _verify_recovery(gateway, proposal):
    frappe = gateway.frappe
    facts = proposal.facts
    if proposal.review["action"] == "delete":
        if any(frappe.db.get_value(doctype, name, "name", cache=False, for_update=True) is not None
               for doctype, name in ((_PICK, facts.name), (_LOCATION, facts.row))):
            raise ValueError()
        return
    stored = _exact_doc(frappe, _PICK, facts.name, for_update=True)
    if stored.docstatus != 2 or stored.status != "Cancelled" or len(stored.locations) != 1:
        raise ValueError()
    row = stored.locations[0]
    result = _pick_facts(gateway, stored)
    row_values = facts.row_values
    if proposal.bundle is not None:
        if (
            row.serial_and_batch_bundle not in (None, "") or not _flag(row.use_serial_batch_fields, 1)
            or stored.company != proposal.review["company"] or stored.purpose != "Delivery"
            or not _flag(stored.pick_manually, 1) or not _numeric_zero(stored.per_delivered)
            or stored.delivery_status != "Not Delivered"
        ):
            raise ValueError()
        index = _LOCATION_FIELDS.index("serial_and_batch_bundle")
        row_values = (*row_values[:index], row.serial_and_batch_bundle, *row_values[index + 1:])
    if (
        result != facts._replace(
            version=result.version, row_version=result.row_version, docstatus=2, row_values=row_values,
        )
        or (row.doctype, row.parent, row.parenttype, row.parentfield, row.docstatus)
        != (_LOCATION, facts.name, _PICK, "locations", 2)
    ):
        raise ValueError()
    if proposal.bundle is not None:
        dispensing_bundle_recovery.verify_bundle_cancelled(gateway, stored, proposal.bundle)


def confirm_pick_recovery(gateway, expected):
    """Use native Delete/Cancel once. Caller owns rollback on any failure."""
    try:
        if (
            not isinstance(expected, dict) or expected.keys() != _CONFIRM_FIELDS
            or not all(_identity(expected[key]) for key in ("request", "version", "pick", "pick_version"))
            or expected["action"] not in _ACTIONS.values() or not isinstance(expected["review_token"], str)
            or re.fullmatch("[0-9a-f]{64}", expected["review_token"]) is None
        ):
            raise ValueError()
        frappe = gateway.frappe
        actor = frappe.session.user
        proposal = _selection(gateway, expected)
        if proposal.invoice:
            name, version = proposal.invoice
            if _version(_exact_doc(frappe, _INVOICE, name, for_update=True).modified) != version:
                raise ValueError()
        request = _exact_doc(frappe, _REQUEST, expected["request"], for_update=True)
        if _version(request.modified) != expected["version"]:
            raise ValueError()
        # Match preparation/handover order: Invoice, Request, Pick and its children.
        pick = _exact_doc(frappe, _PICK, proposal.facts.name, for_update=True)
        _check_pick(gateway, proposal.review, actor, pick, for_update=True)
        if _pick_facts(gateway, pick) != proposal.facts:
            raise ValueError()
        with invoice_review_transaction(frappe):
            if frappe.session.user != actor or _selection(gateway, expected) != proposal:
                raise ValueError()
        action = proposal.review["action"]
        _permit(frappe, actor, pick, action)
        if action == "delete":
            if pick.delete() is False:
                raise ValueError()
        else:
            pick.cancel()
        _verify_recovery(gateway, proposal)
    except Exception:
        raise LinkedEncounterError("dispensing pick recovery confirmation unavailable") from None
