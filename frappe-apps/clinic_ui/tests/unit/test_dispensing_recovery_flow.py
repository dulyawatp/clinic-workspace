import sys
from types import ModuleType

import pytest

from clinic_ui.endpoints.linked_encounter import LinkedEncounterError
from clinic_ui.runtime import dispensing_handover, dispensing_pick_recovery
from .test_dispensing_history import history
from .test_dispensing_orders import VERSION, orders, billed as orders_billed
from .test_dispensing_pick import billed, confirmation, confirm, picking, review
from .test_dispensing_preparation import preparation


@pytest.fixture
def flow(picking, billed, monkeypatch):
    billed.invoice.modified = VERSION
    picking.flow_request = billed.request
    picking.flow_invoice = billed.invoice
    picking.flow_links_checked = []
    picking.flow_document_locks = []
    # Plain stock and stable persisted/cached roles are native policy inputs.
    assert (picking.item.is_stock_item, picking.item.has_batch_no, picking.item.has_serial_no) == (1, 0, 0)
    assert set(picking.stored_roles) <= set(picking.cached_roles)
    historical, child = picking.existing(status=1)
    picking.historical, picking.historical_child = historical, child
    frappe = picking.gateway.frappe
    get_doc = frappe.get_doc
    get_meta = frappe.get_meta
    get_values = frappe.db.get_values
    make_pick = picking.pick
    monkeypatch.setattr(frappe.local, "role_permissions", {}, raising=False)

    def get_meta_with_names(doctype, *, cached=True):
        meta = get_meta(doctype, cached=cached)
        if doctype == "Pick List":
            meta.name = doctype
        return meta

    def get_role_permissions(meta, user=None, is_owner=None):
        assert (meta.name, user) == ("Pick List", frappe.session.user)
        key = (meta.name, user, bool(is_owner))
        grants = {action: int(action not in picking.denied_actions) for action in ("read", "write", "cancel", "delete")}
        return frappe.local.role_permissions.setdefault(key, {"if_owner": {}, **grants})

    def get_doc_with_cancel(doctype, name, *, for_update=False):
        if for_update:
            picking.flow_document_locks.append((doctype, name))
        doc = get_doc(doctype, name, for_update=for_update)
        if (doctype, name) == ("Pick List", historical.name):
            def cancel():
                assert for_update and not picking.fresh and historical.docstatus == 1
                picking.writes.append(("cancel", name))
                historical.docstatus = child.docstatus = 2
                historical.status = "Cancelled"
                historical.modified = child.modified = "2026-12-21 10:00:00"
                picking.set_stored_pick_docstatus(child.name, 2)

            doc.cancel = cancel
        return doc

    def get_values_with_native_tables(doctype, filters, fields, **kwargs):
        if doctype in ("Stock Reservation Entry", "Stock Ledger Entry", "Serial and Batch Bundle"):
            return []
        kwargs.setdefault("limit", None)
        return get_values(doctype, filters, fields, **kwargs)

    def allocate_pick_name(name, *args, **kwargs):
        if ("Pick List", name) in picking.docs:
            name = "PICK-C"
        return make_pick(name, *args, **kwargs)

    delete_doc = ModuleType("frappe.model.delete_doc")
    delete_doc.check_if_doc_is_linked = lambda doc: picking.flow_links_checked.append(
        (picking.fresh, "link", doc.name),
    )
    delete_doc.check_if_doc_is_dynamically_linked = lambda doc: picking.flow_links_checked.append(
        (picking.fresh, "dynamic", doc.name),
    )
    monkeypatch.setitem(sys.modules, delete_doc.__name__, delete_doc)
    monkeypatch.setattr(frappe.permissions, "get_role_permissions", get_role_permissions, raising=False)
    monkeypatch.setattr(frappe, "get_meta", get_meta_with_names)
    monkeypatch.setattr(frappe, "get_doc", get_doc_with_cancel)
    monkeypatch.setattr(frappe.db, "get_values", get_values_with_native_tables)
    monkeypatch.setattr(picking, "pick", allocate_pick_name)
    monkeypatch.setattr(dispensing_pick_recovery, "invoice_review_transaction",
                        picking.runtime.invoice_review_transaction)
    return picking


def recovery_review(flow):
    request = flow.flow_request
    return dispensing_pick_recovery.review_pick_recovery(flow.gateway, request.name, request.modified)


def recover(flow, preview):
    fields = ("request", "version", "pick", "pick_version", "action", "review_token")
    return dispensing_pick_recovery.confirm_pick_recovery(
        flow.gateway, {field: preview[field] for field in fields},
    )


def test_cancel_then_create_submit_and_resolve_new_handover_pick(flow):
    old, child = flow.historical, flow.historical_child
    version = flow.flow_request.modified
    preview = recovery_review(flow)
    assert (preview["pick"], preview["action"]) == (old.name, "cancel")
    assert recover(flow, preview) is None
    assert (old.docstatus, child.docstatus, old.status) == (2, 2, "Cancelled")
    assert flow.writes == [("cancel", old.name)]
    assert flow.flow_document_locks == [
        ("Sales Invoice", flow.flow_invoice.name), ("Medication Request", flow.flow_request.name),
        ("Pick List", old.name), ("Pick List", old.name),
    ]
    assert flow.fresh_locks == [("Pick List Item", child.name)]
    assert (True, "link", old.name) in flow.flow_links_checked
    assert (True, "dynamic", child.name) in flow.flow_links_checked
    with pytest.raises(LinkedEncounterError, match="confirmation unavailable"):
        recover(flow, preview)

    unpicked = review(flow, version=version)
    assert unpicked["state"] == "unpicked"
    confirm(flow, confirmation(unpicked, "create"))
    draft = review(flow, None, version=version)
    assert draft["state"] == "draft" and draft["pick"] != old.name
    with pytest.raises(ValueError):
        dispensing_handover._pick(flow.gateway, draft, flow.gateway.frappe.session.user, for_update=False)
    confirm(flow, confirmation(draft, "submit"))
    submitted = review(flow, None, version=version)
    assert (submitted["state"], submitted["pick"]) == ("submitted", draft["pick"])
    pick, facts = dispensing_handover._pick(
        flow.gateway, submitted, flow.gateway.frappe.session.user, for_update=False,
    )
    assert (pick.name, facts.row) == (draft["pick"], pick.locations[0].name)
    assert facts.row != child.name
    assert [action for action, _ in flow.writes] == ["cancel", "insert", "submit"]
    assert flow.bin.actual_qty == 6.0 and flow.flow_invoice.status == "Unpaid"


def test_hidden_duplicate_in_fresh_recovery_blocks_cancel(flow):
    preview = recovery_review(flow)
    flow.on_fresh = lambda: flow.existing(name="PICK-C", visible=False, status=1)
    with pytest.raises(LinkedEncounterError, match="confirmation unavailable"):
        recover(flow, preview)
    assert flow.fresh_locks and not flow.writes
    assert flow.historical.docstatus == 1
    assert ("Pick List", "PICK-C") not in flow.readable_picks
    with pytest.raises(LinkedEncounterError, match="review unavailable"):
        recovery_review(flow)


def test_changed_child_revision_in_fresh_recovery_blocks_old_token(flow):
    preview = recovery_review(flow)
    flow.on_fresh = lambda: setattr(flow.historical_child, "modified", "2026-12-21 09:01:00")
    with pytest.raises(LinkedEncounterError, match="confirmation unavailable"):
        recover(flow, preview)
    assert flow.fresh_locks and not flow.writes
    assert flow.historical.docstatus == 1
    renewed = recovery_review(flow)
    assert renewed["pick_version"] == preview["pick_version"]
    assert renewed["review_token"] != preview["review_token"]
