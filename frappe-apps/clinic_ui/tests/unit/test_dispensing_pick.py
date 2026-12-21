from contextlib import contextmanager
from copy import deepcopy
import re
from types import MethodType, SimpleNamespace

import pytest

from clinic_ui.endpoints.linked_encounter import LinkedEncounterError
from clinic_ui.runtime.frappe_gateway import Gateway

from .test_dispensing_history import ACTOR, history
from .test_dispensing_orders import VERSION, orders
from .test_dispensing_preparation import preparation


@pytest.fixture
def picking(preparation, monkeypatch):
    # Keep real preparation, release and share checks; replace only the
    # native persistence and transaction boundaries.
    from clinic_ui.runtime import dispensing_pick

    state = preparation
    frappe = state.gateway.frappe
    state.bin = state.bin_row("BIN-A", "W-A", 6.0)
    state.warehouse("W-B")
    state.bin_row("BIN-B", "W-B", 9.0)
    state.runtime = dispensing_pick
    state.locks, state.writes, state.denied_actions = [], [], set()
    state.link_writable = True
    state.fresh = False
    state.on_fresh = state.after_save = lambda: None
    state.stale_doc = None
    state.cached_roles = (*state.roles, "Inventory Operator", "All")
    state.stored_roles = state.cached_roles[:-1]
    state.link_changes = {}
    state.fresh_masks = set()
    base_get, base_meta, base_sql = frappe.get_doc, frappe.get_meta, frappe.db.sql
    base_permission, base_list = frappe.permissions.has_permission, frappe.get_list

    def has_permission(doctype, *, ptype, **kwargs):
        if doctype == "Pick List" and ptype != "read":
            return ptype not in state.denied_actions
        return base_permission(doctype, ptype=ptype, **kwargs)

    def meta(doctype, *, cached=True):
        result = base_meta(doctype)
        if doctype in ("Pick List", "Pick List Item"):
            levels, field, masks = result.get_permlevel_access, result.get_field, result.get_masked_fields

            def access(permission, *, user, parenttype=None):
                if permission == "write":
                    assert user == ACTOR
                    assert parenttype in (None, "Pick List")
                    return [0, 2] if state.link_writable else [0]
                return levels(permission, user=user, parenttype=parenttype)

            def definition(name):
                docfield = field(name)
                if doctype == "Pick List Item" and name == "custom_medication_request" and docfield is not None:
                    vars(docfield).update(
                        fieldtype="Link", options="Medication Request", permlevel=2, reqd=0, no_copy=1,
                        print_hide=1, report_hide=1, hidden=0, read_only=0,
                        default=None, fetch_from=None, mandatory_depends_on=None,
                    )
                    if not cached:
                        vars(docfield).update(state.link_changes)
                return docfield

            result.get_permlevel_access = access
            result.get_field = definition
            if doctype == "Pick List Item" and not cached:
                result.get_masked_fields = lambda **kwargs: masks(**kwargs) + [
                    SimpleNamespace(fieldname=name) for name in state.fresh_masks
                ]
        return result

    def sql(query, params, **kwargs):
        query = " ".join(query.split())
        if query.endswith("FOR UPDATE"):
            assert not state.fresh
            match = re.fullmatch(r"SELECT (.+) FROM `tab([^`]+)` WHERE name = %s(?: LIMIT 2)? FOR UPDATE", query)
            assert match
            fields, doctype = match.groups()
            name, = params
            state.locks.append((doctype, name))
            if doctype == "Pick List Item":
                stored = base_sql(
                    "SELECT name, parent, parenttype, parentfield, custom_medication_request "
                    "FROM `tabPick List Item` WHERE name = %s LIMIT 2", params,
                )
                values = dict(zip(
                    ("name", "parent", "parenttype", "parentfield", "custom_medication_request"),
                    stored[0], strict=True,
                ))
            else:
                values = vars(state.docs[doctype, name])
            return [tuple(values[field] for field in fields.split(", "))]
        if "FROM `tabBin`" in query:
            assert query.startswith("SELECT 1 ") and "LIMIT 2" in query
            item, warehouse = params
            return [
                (1,) for name in state.bin_names
                if (state.docs["Bin", name].item_code, state.docs["Bin", name].warehouse) == (item, warehouse)
            ][:2]
        return base_sql(query, params, **kwargs)

    def get_list(doctype, *, filters, **kwargs):
        if doctype == "Bin" and "warehouse" in filters:
            assert kwargs["limit_page_length"] == 2
            return [
                {"name": name} for name in state.bin_names
                if all(getattr(state.docs["Bin", name], key) == value for key, value in filters.items())
            ][:2]
        return base_list(doctype, filters=filters, **kwargs)

    def existing(*args, **kwargs):
        pick, row = state.pick(*args, **kwargs)
        pick.modified, row.modified = "2026-12-21 09:00:00", "2026-12-21 09:00:00"
        pick.owner = ACTOR
        pick.customer = pick.customer_name = pick.material_request = pick.work_order = None
        pick.parent_warehouse = pick.amended_from = None
        row.stock_reserved_qty = row.transferred_qty = row.use_serial_batch_fields = 0
        return pick, row

    def get_doc(doctype, name, *, for_update=False):
        if doctype != "Pick List":
            return base_get(doctype, name)
        assert not (for_update and state.fresh)
        persisted = base_get(doctype, name)
        doc = deepcopy(state.stale_doc if for_update and state.stale_doc else persisted)
        doc.is_new = lambda: False

        def submit():
            assert not state.fresh
            state.writes.append(("submit", name))
            persisted.docstatus = persisted.locations[0].docstatus = 1
            persisted.status = "Open"
            persisted.modified = "2026-12-21 10:00:00"
            state.after_save()
            return doc

        doc.submit = submit
        return doc

    def new_doc(doctype, **values):
        assert doctype == "Pick List"
        doc = SimpleNamespace(doctype=doctype, docstatus=0, owner=ACTOR, name=None, locations=[], **values)
        doc.is_new = lambda: doc.name is None
        doc.append = lambda field, value: getattr(doc, field).append(SimpleNamespace(**value))

        def insert():
            assert not state.fresh
            state.writes.append(("insert", doc))
            persisted, row = existing()
            vars(persisted).update({key: value for key, value in vars(doc).items() if key not in (
                "name", "locations", "append", "insert", "is_new",
            )})
            vars(row).update(vars(doc.locations[0]))
            doc.name = persisted.name
            state.after_save()
            return doc

        doc.insert = insert
        return doc

    @contextmanager
    def fresh_review(current):
        assert current is frappe and not state.fresh and state.locks
        state.fresh_locks = state.locks[:]
        state.on_fresh()
        state.fresh = True
        try:
            yield
        finally:
            state.fresh = False

    def commit():
        pytest.fail("runtime must not commit")

    monkeypatch.setattr(dispensing_pick, "invoice_review_transaction", fresh_review)
    frappe.permissions.has_permission = has_permission
    frappe.get_meta, frappe.get_doc, frappe.get_list, frappe.new_doc = meta, get_doc, get_list, new_doc
    frappe.get_roles = lambda user: state.cached_roles
    state.gateway.fresh_user_roles = lambda user: state.stored_roles
    frappe.db.sql, frappe.db.commit = sql, commit
    for name in ("_new_dispensing_pick", "_insert_dispensing_pick", "_submit_dispensing_pick"):
        setattr(state.gateway, name, MethodType(getattr(Gateway, name), state.gateway))
    state.existing = existing
    return state


def review(state, warehouse="W-A", *, version=VERSION):
    return state.runtime.review_pick(state.gateway, "MR-B", version, warehouse)


def confirmation(preview, action):
    return {key: preview[key] for key in ("request", "version", "warehouse", "review_token")} | {"action": action}


def confirm(state, expected):
    return state.runtime.confirm_pick(state.gateway, expected)


@pytest.mark.parametrize(
    "operation,doctype,status,name",
    [
        ("insert", "Delivery Note", 0, None),
        ("submit", "Sales Order", 0, "PICK"),
        ("insert", "Pick List", 1, None),
        ("submit", "Pick List", 2, "PICK"),
        ("insert", "Pick List", False, None),
        ("submit", "Pick List", False, "PICK"),
        ("insert", "Pick List", 0, "PICK"),
        ("submit", "Pick List", 0, None),
    ],
)
def test_gateway_adapter_rejects_wrong_doctype_status_or_persistence(operation, doctype, status, name):
    def native_write():
        pytest.fail("out-of-scope native write")

    pick = SimpleNamespace(
        doctype=doctype, docstatus=status, name=name, is_new=lambda: name is None,
        insert=native_write, submit=native_write,
    )
    with pytest.raises(ValueError):
        getattr(Gateway, f"_{operation}_dispensing_pick")(None, pick)


def test_explicit_create_writes_exactly_one_native_draft(picking):
    preview = review(picking)
    token = preview["review_token"]
    assert re.fullmatch("[0-9a-f]{64}", token)
    assert preview == {
        "request": "MR-B", "version": VERSION, "company": "A", "item_code": "ITEM-A",
        "quantity": 4, "stock_uom": "Box", "warehouse": "W-A", "state": "unpicked",
        "pick": None, "pick_version": None, "review_token": token,
    }
    assert picking.writes == picking.locks == []
    assert confirm(picking, confirmation(preview, "create")) is None
    assert picking.fresh_locks == [("Medication Request", "MR-B"), ("Bin", "BIN-A")]
    (action, draft), = picking.writes
    assert action == "insert"
    assert (draft.doctype, draft.company, draft.purpose, draft.pick_manually) == ("Pick List", "A", "Delivery", 1)
    assert getattr(draft, "customer", None) is None
    row, = draft.locations
    assert vars(row) == {
        "custom_medication_request": "MR-B", "item_code": "ITEM-A", "qty": 4, "stock_qty": 4,
        "picked_qty": 4, "conversion_factor": 1, "uom": "Box", "stock_uom": "Box", "warehouse": "W-A",
    }
    with pytest.raises(LinkedEncounterError):
        confirm(picking, confirmation(preview, "create"))
    assert len(picking.writes) == 1


def test_explicit_submit_targets_same_pick_and_row_then_returns_read_only_state(picking):
    pick, row = picking.existing()
    preview = review(picking, None)
    assert (preview["state"], preview["pick"], preview["pick_version"]) == ("draft", pick.name, pick.modified)
    assert re.fullmatch("[0-9a-f]{64}", preview["review_token"])
    assert confirm(picking, confirmation(preview, "submit")) is None
    assert picking.fresh_locks == [
        ("Medication Request", "MR-B"), ("Pick List", pick.name), ("Pick List Item", row.name), ("Bin", "BIN-A"),
    ]
    assert picking.writes == [("submit", pick.name)]
    picking.bin.actual_qty = 0
    picking.link_writable = False
    result = review(picking, None)
    assert (result["state"], result["pick"], result["pick_version"], result["review_token"]) == (
        "submitted", pick.name, pick.modified, None,
    )


def test_prepared_medication_returns_exact_submitted_pick_and_current_bin(picking):
    pick, row = picking.existing(status=1)
    picking.link_writable = False
    picking.denied_actions.update(("write", "submit"))
    result = picking.runtime.prepared_medication(picking.gateway, "MR-B", VERSION)
    assert result["pick_item"] == row.name
    assert result == {
        "request": "MR-B", "version": VERSION, "company": "A", "item_code": "ITEM-A",
        "quantity": 4, "stock_uom": "Box", "warehouse": "W-A", "pick": pick.name,
        "pick_version": pick.modified, "pick_item": row.name, "bin": "BIN-A", "actual_qty": 6.0,
    }
    assert picking.locks == picking.writes == []


@pytest.mark.parametrize("case", ["absent", "draft", "different_request"])
def test_prepared_medication_requires_submitted_pick_for_request(picking, case):
    if case == "draft":
        picking.existing()
    elif case == "different_request":
        picking.existing(request="MR-OTHER", status=1)

    with pytest.raises(LinkedEncounterError):
        picking.runtime.prepared_medication(picking.gateway, "MR-B", VERSION)
    assert picking.locks == picking.writes == []


@pytest.mark.parametrize("case", ["masked", "depleted", "insufficient", "bin_denied", "grant_revoked"])
def test_prepared_medication_rechecks_stock_and_access_after_submission(picking, case):
    picking.existing(status=1)
    if case == "masked":
        picking.masks.add(("Bin", "actual_qty"))
    elif case == "depleted":
        picking.bin.actual_qty = 0
    elif case == "insufficient":
        picking.bin.actual_qty = 3.0
    elif case == "bin_denied":
        picking.native_denied.add(("Bin", "BIN-A"))
    else:
        picking.group.user_group_members = []

    with pytest.raises(LinkedEncounterError):
        picking.runtime.prepared_medication(picking.gateway, "MR-B", VERSION)
    assert picking.locks == picking.writes == []


@pytest.mark.parametrize("change", [
    {"version": "old"}, {"warehouse": "W-B"}, {"action": "submit"}, {"review_token": "0" * 64},
    {"patient": "forbidden"},
])
def test_stale_or_mismatched_confirmation_cannot_lock_or_write(picking, change):
    expected = confirmation(review(picking), "create") | change
    with pytest.raises(LinkedEncounterError):
        confirm(picking, expected)
    assert picking.writes == picking.locks == []


@pytest.mark.parametrize("action", ["create", "submit"])
@pytest.mark.parametrize("revocation", ["stock", "stock_drift", "rights", "link", "share"])
def test_change_during_fresh_review_blocks_original_connection_write(picking, action, revocation):
    if action == "submit":
        picking.existing()
    expected = confirmation(review(picking, None if action == "submit" else "W-A"), action)

    def revoke():
        if revocation == "stock":
            picking.bin.actual_qty = 1.0
        elif revocation == "stock_drift":
            picking.bin.actual_qty = 5.0  # Still enough, no longer reviewed.
        elif revocation == "rights":
            picking.denied_actions.add(action)
        elif revocation == "link":
            picking.link_writable = False
        else:
            picking.group.user_group_members = []

    picking.on_fresh = revoke
    with pytest.raises(LinkedEncounterError):
        confirm(picking, expected)
    assert picking.locks and picking.writes == []


@pytest.mark.parametrize("action", ["create", "submit"])
def test_revocation_during_lock_wait_blocks_write_despite_cached_native_roles(picking, action):
    if action == "submit":
        picking.existing()
    expected = confirmation(review(picking, None if action == "submit" else "W-A"), action)
    picking.on_fresh = lambda: setattr(picking, "stored_roles", picking.roles)
    with pytest.raises(LinkedEncounterError):
        confirm(picking, expected)
    assert picking.locks and picking.writes == []


def test_pick_review_rejects_unreadable_stored_roles(picking):
    picking.stored_roles = None
    with pytest.raises(LinkedEncounterError):
        review(picking)
    assert picking.locks == picking.writes == []


@pytest.mark.parametrize("change", [
    {"fieldtype": "Data"}, {"options": "Medication"}, {"permlevel": 0}, {"read_only": 1},
    {"reqd": 1}, {"no_copy": 0}, {"print_hide": 0}, {"report_hide": 0}, {"hidden": 1},
    {"default": "MR-B"}, {"fetch_from": "item_code.name"}, {"mandatory_depends_on": "eval:1"},
])
def test_fresh_link_metadata_drift_blocks_write_despite_cached_schema(picking, change):
    expected = confirmation(review(picking), "create")
    picking.on_fresh = lambda: picking.link_changes.update(change)
    with pytest.raises(LinkedEncounterError):
        confirm(picking, expected)
    assert picking.locks and picking.writes == []


@pytest.mark.parametrize("field", ["delivered_qty", "stock_reserved_qty"])
def test_unreadable_saved_row_fields_prevent_create_review(picking, field):
    picking.fresh_masks.add(field)
    with pytest.raises(LinkedEncounterError):
        review(picking)
    assert picking.locks == picking.writes == []


@pytest.mark.parametrize("field", ["delivered_qty", "stock_reserved_qty"])
def test_newly_masked_saved_row_fields_prevent_insert_under_locks(picking, field):
    expected = confirmation(review(picking), "create")
    picking.on_fresh = lambda: picking.fresh_masks.add(field)
    with pytest.raises(LinkedEncounterError):
        confirm(picking, expected)
    assert picking.locks and picking.writes == []


@pytest.mark.parametrize("visible", [True, False])
def test_pick_created_after_lock_prevents_second_draft_even_if_hidden(picking, visible):
    expected = confirmation(review(picking), "create")
    picking.on_fresh = lambda: picking.existing(visible=visible)
    with pytest.raises(LinkedEncounterError):
        confirm(picking, expected)
    assert picking.locks and picking.writes == []


def test_invalid_stored_child_identity_rejects_hydrated_pick(picking):
    picking.existing(stored={"parentfield": "something_else"})
    with pytest.raises(LinkedEncounterError):
        review(picking, None)
    assert picking.writes == []


def test_stale_hydrated_draft_cannot_submit(picking):
    pick, _ = picking.existing()
    expected = confirmation(review(picking, None), "submit")
    picking.stale_doc = deepcopy(pick)
    picking.stale_doc.modified = "2026-12-21 08:00:00"
    with pytest.raises(LinkedEncounterError):
        confirm(picking, expected)
    assert picking.writes == []


@pytest.mark.parametrize("action", ["create", "submit"])
def test_native_post_save_drift_is_not_acknowledged(picking, action):
    if action == "submit":
        picking.existing()
    expected = confirmation(review(picking, None if action == "submit" else "W-A"), action)

    def drift():
        picking.docs["Pick List", "PICK"].locations[0].picked_qty = 3

    picking.after_save = drift
    with pytest.raises(LinkedEncounterError):
        confirm(picking, expected)
    assert len(picking.writes) == 1  # Caller must roll back.
