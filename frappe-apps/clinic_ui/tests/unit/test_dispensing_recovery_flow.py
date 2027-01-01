from copy import deepcopy
import sys
from types import ModuleType, SimpleNamespace

import pytest

from clinic_ui.endpoints import dispensing
from clinic_ui.endpoints.linked_encounter import LinkedEncounterError
from clinic_ui.runtime import dispensing_handover, dispensing_pick_recovery, dispensing_preparation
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
    # Recovery traces document locks below, including the billed invoice.
    # Keep fresh_locks limited to the separate database reads.
    picking.locks = []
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


@pytest.fixture
def tracked_draft(flow, monkeypatch):
    state = flow
    gateway = state.gateway
    frappe = gateway.frappe
    draft, row = state.historical, state.historical_child
    draft.docstatus = row.docstatus = 0
    draft.status = "Draft"
    state.item.has_batch_no = row.use_serial_batch_fields = 1
    row.batch_no = "LOT-A"
    state.set_stored_pick_docstatus(row.name, 0)
    state.stored_pick_rows[row.name].update(vars(row))
    state.docs["Batch", row.batch_no] = SimpleNamespace(
        doctype="Batch", name=row.batch_no, item=row.item_code, disabled=0, expiry_date="2000-01-01",
    )
    state.bin.actual_qty = 0
    state.flow_rollbacks = []
    state.flow_deleted = set()
    get_doc, get_list = frappe.get_doc, frappe.get_list
    get_values, get_value, sql = frappe.db.get_values, frappe.db.get_value, frappe.db.sql

    def no_availability(*args, **kwargs):
        pytest.fail("reloading or releasing a saved draft must not query availability")

    def get_doc_with_delete(doctype, name, *, for_update=False):
        doc = get_doc(doctype, name, for_update=for_update)
        if (doctype, name) == ("Pick List", draft.name):
            def delete():
                assert for_update and not state.fresh and draft.docstatus == 0
                state.writes.append(("delete", name))
                del state.docs[doctype, name]
                del state.stored_pick_rows[row.name]
                state.flow_deleted.add(row.name)

            doc.delete = delete
        return doc

    def get_values_after_delete(doctype, filters, fields, **kwargs):
        values = get_values(doctype, filters, fields, **kwargs)
        # Existing SQLite identity fixture has no DELETE hook. Mirror the native
        # child-table delete on that indexed lookup; stored allocation is removed above.
        if doctype == "Pick List Item" and "custom_medication_request" in filters:
            return [value for value in values if value["name"] not in state.flow_deleted]
        return values

    def get_value_after_delete(doctype, name, fields, **kwargs):
        if doctype in ("Pick List", "Pick List Item"):
            assert fields == "name" and kwargs == {"cache": False, "for_update": True}
            exists = (doctype, name) in state.docs if doctype == "Pick List" else name in state.stored_pick_rows
            return name if exists else None
        return get_value(doctype, name, fields, **kwargs)

    def get_list_without_availability(doctype, **kwargs):
        if doctype in ("Bin", "Batch"):
            no_availability()
        return get_list(doctype, **kwargs)

    def sql_without_availability(query, *args, **kwargs):
        if "`tabBin`" in query:
            no_availability()
        return sql(query, *args, **kwargs)

    native_batch = ModuleType("erpnext.stock.doctype.batch.batch")
    native_batch.get_batch_qty = no_availability
    monkeypatch.setitem(sys.modules, native_batch.__name__, native_batch)
    monkeypatch.setattr(frappe, "get_doc", get_doc_with_delete)
    monkeypatch.setattr(frappe, "get_list", get_list_without_availability)
    monkeypatch.setattr(frappe.db, "get_values", get_values_after_delete)
    monkeypatch.setattr(frappe.db, "get_value", get_value_after_delete)
    monkeypatch.setattr(frappe.db, "sql", sql_without_availability)
    monkeypatch.setattr(gateway, "csrf_token_valid", lambda token: token == "csrf", raising=False)
    monkeypatch.setattr(gateway, "strip_message_channels", lambda: None, raising=False)
    monkeypatch.setattr(gateway, "rollback", lambda: state.flow_rollbacks.append(True), raising=False)
    state.review_body = {"request": state.flow_request.name, "version": state.flow_request.modified}
    return state


def recovery_confirm_body(preview):
    return {key: preview[key] for key in ("request", "version", "pick", "pick_version", "action", "review_token")}


def test_saved_expired_tracked_draft_reloads_and_deletes_without_availability_or_posting(tracked_draft):
    state = tracked_draft
    gateway = state.gateway
    snapshot = deepcopy({
        key: doc for key, doc in state.docs.items() if key[0] not in ("Pick List", "Pick List Item")
    })
    prepared = dispensing.review_preparation(gateway, state.review_body, "csrf")
    assert (prepared["state"], prepared["batch_no"], prepared["expiry_date"], prepared["balances"]) == (
        "draft", "LOT-A", "2000-01-01", [],
    )
    preview = dispensing.review_pick_recovery(gateway, state.review_body, "csrf")
    assert (preview["pick"], preview["batch_no"], preview["action"]) == (state.historical.name, "LOT-A", "delete")
    assert dispensing.confirm_pick_recovery(gateway, recovery_confirm_body(preview), "csrf") == {
        **state.review_body, "action": "delete", "status": "acknowledged",
    }
    assert state.writes == [("delete", state.historical.name)] and not state.flow_rollbacks
    assert ("Pick List", state.historical.name) not in state.docs
    assert state.historical_child.name not in state.stored_pick_rows
    assert state.docs == snapshot
    with pytest.raises(LinkedEncounterError, match="review unavailable"):
        recovery_review(state)


def test_stored_malformed_batch_refuses_stale_recovery_confirmation(tracked_draft):
    state = tracked_draft
    gateway = state.gateway
    preview = dispensing.review_pick_recovery(gateway, state.review_body, "csrf")
    state.stored_pick_rows[state.historical_child.name]["batch_no"] = "lot-a"
    prepared = dispensing_preparation.review_preparation(
        gateway, state.review_body["request"], state.review_body["version"],
    )
    assert prepared["state"] == "manual_review" and "batch_no" not in prepared
    assert dispensing.review_preparation(gateway, state.review_body, "csrf") == prepared
    with pytest.raises(PermissionError, match="private permission detail"):
        dispensing.confirm_pick_recovery(gateway, recovery_confirm_body(preview), "csrf")
    assert not state.writes and state.flow_rollbacks == [True]
    assert state.historical_child.batch_no == "LOT-A"
