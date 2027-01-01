from contextlib import contextmanager
from decimal import Decimal
from copy import deepcopy
import re
from types import MethodType, SimpleNamespace

import pytest

from clinic_ui.endpoints.linked_encounter import LinkedEncounterError
from clinic_ui.runtime.frappe_gateway import Gateway

from .test_dispensing_history import ACTOR, history
from .test_dispensing_orders import VERSION, billed as orders_billed, orders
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
    base_values = frappe.db.get_values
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
        if "FROM `tabBin`" in query:
            assert query.startswith("SELECT 1 ") and "LIMIT 2" in query
            item, warehouse = params
            return [
                (1,) for name in state.bin_names
                if (state.docs["Bin", name].item_code, state.docs["Bin", name].warehouse) == (item, warehouse)
            ][:2]
        return base_sql(query, params, **kwargs)

    def get_values(doctype, filters, fields, **kwargs):
        if kwargs["as_dict"]:
            return base_values(doctype, filters, fields, **kwargs)
        if doctype == "Pick List Item":
            if kwargs["for_update"]:
                assert not state.fresh
                state.locks.append((doctype, filters["name"]))
            return base_values(doctype, filters, fields, **kwargs)
        assert not state.fresh
        assert kwargs == dict(as_dict=False, cache=False, order_by=None, limit=2, for_update=True)
        assert filters.keys() == {"name"}
        assert fields == (["name", "modified"] if doctype in ("Medication Request", "Pick List") else ["name"])
        state.locks.append((doctype, filters["name"]))
        return [
            tuple(getattr(doc, field) for field in fields)
            for (kind, name), doc in state.docs.items()
            if kind == doctype and name.casefold() == filters["name"].casefold()
        ][:kwargs["limit"]]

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
            row = persisted.locations[0]
            persisted.docstatus = row.docstatus = 1
            state.set_stored_pick_docstatus(row.name, 1)
            if row.batch_no:
                row.serial_and_batch_bundle = f"BUNDLE-{row.name}"
                state.stored_pick_rows[row.name]["serial_and_batch_bundle"] = row.serial_and_batch_bundle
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
            target = doc.locations[0].custom_medication_request
            persisted, row = existing("PICK-C" if target == "MR-C" else "PICK", target)
            vars(persisted).update({key: value for key, value in vars(doc).items() if key not in (
                "name", "locations", "append", "insert", "is_new",
            )})
            vars(row).update(vars(doc.locations[0]))
            state.stored_pick_rows[row.name].update(vars(doc.locations[0]))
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
    state.pick_values = frappe.db.get_values = get_values
    frappe.db.sql, frappe.db.commit = sql, commit
    for name in ("_new_dispensing_pick", "_insert_dispensing_pick", "_submit_dispensing_pick"):
        setattr(state.gateway, name, MethodType(getattr(Gateway, name), state.gateway))
    state.existing = existing
    return state


@pytest.fixture
def billed(picking, orders_billed, monkeypatch):
    db = picking.gateway.frappe.db
    billed_values = db.get_values

    def get_values(doctype, *args, **kwargs):
        if not kwargs["as_dict"] or doctype in ("Pick List", "Pick List Item"):
            return picking.pick_values(doctype, *args, **kwargs)
        return billed_values(doctype, *args, **kwargs)

    monkeypatch.setattr(db, "get_values", get_values)
    picking.locks = orders_billed.locks
    return orders_billed


def review(state, warehouse="W-A", *, version=VERSION):
    return state.runtime.review_pick(state.gateway, "MR-B", version, warehouse)


def confirmation(preview, action):
    return {key: preview[key] for key in ("request", "version", "warehouse", "review_token")} | {"action": action}


def confirm(state, expected):
    return state.runtime.confirm_pick(state.gateway, expected)


def group(picking, action):
    return {"selections": [confirmation(picking.runtime.review_pick(
        picking.gateway, name, VERSION, "W-A" if action == "create" else None,
    ), action) for name in ("MR-C", "MR-B")]}


@pytest.mark.parametrize("grouped", [False, True])
def test_batch_discovery_cannot_enable_warehouse_only_pick(picking, monkeypatch, grouped):
    from clinic_ui.runtime import dispensing_lots

    def unexpected(*args):
        pytest.fail("write proposals must not opt into lot discovery")

    monkeypatch.setattr(dispensing_lots, "available_lots", unexpected, raising=False)
    if grouped:
        picking.build("MR-C", released=True)
        picking.bin.actual_qty = 8
        expected = group(picking, "create")
    else:
        expected = confirmation(review(picking), "create")
    picking.item.has_batch_no = 1
    with pytest.raises(LinkedEncounterError, match="pick review unavailable"):
        review(picking)
    with pytest.raises(LinkedEncounterError, match="pick confirmation unavailable"):
        confirm(picking, expected)
    assert not picking.locks and not picking.writes


@pytest.fixture
def lot_picking(picking, monkeypatch):
    from clinic_ui.runtime import dispensing_bundles, dispensing_lots, dispensing_stock

    picking.item.has_batch_no = 1
    picking.docs["Batch", "LOT-A"] = SimpleNamespace(doctype="Batch", name="LOT-A", item="ITEM-A")
    picking.lot_available = Decimal(8)
    picking.lot_revision = VERSION
    picking.lot_expiry = "2027-02-01"
    picking.other_lot_qty = Decimal(0)
    picking.lot_scans = []
    picking.bundle_checks = []

    def evidence(gateway, order, batch):
        assert gateway is picking.gateway and batch == order["batch_no"] == "LOT-A"
        return dispensing_lots.BatchEvidence(batch, picking.lot_revision, picking.lot_expiry, picking.lot_available)

    def competing(db, order, excluded, *, tracked):
        assert db is picking.gateway.frappe.db and tracked
        picking.lot_scans.append((picking.fresh, frozenset(excluded)))
        return picking.other_lot_qty, {"LOT-A": picking.other_lot_qty}

    def bundle(gateway, pick, row, batch, qty):
        assert (gateway, row.batch_no, batch, qty) == (picking.gateway, "LOT-A", "LOT-A", row.stock_qty)
        if row.serial_and_batch_bundle != f"BUNDLE-{row.name}":
            raise ValueError()
        picking.bundle_checks.append((pick.name, row.name))

    monkeypatch.setattr(dispensing_lots, "batch_evidence", evidence)
    monkeypatch.setattr(dispensing_lots, "batch_available", lambda gateway, order, batch: evidence(gateway, order, batch).available)
    monkeypatch.setattr(dispensing_stock, "outstanding_quantities", competing)
    monkeypatch.setattr(dispensing_bundles, "verify_outward_bundle", bundle)
    return picking


def tracked_review(picking, request="MR-B", warehouse="W-A"):
    return picking.runtime.review_pick(picking.gateway, request, VERSION, warehouse, batch_no="LOT-A")


def tracked_confirmation(preview, action):
    return {**confirmation(preview, action), "batch_no": preview["batch_no"]}


def test_explicit_lot_create_and_submit_preserve_same_allocation(lot_picking):
    state = lot_picking
    preview = tracked_review(state)
    assert (preview["state"], preview["batch_no"], preview["expiry_date"]) == ("unpicked", "LOT-A", state.lot_expiry)
    confirm(state, tracked_confirmation(preview, "create"))
    draft = tracked_review(state, warehouse=None)
    pick = state.docs["Pick List", draft["pick"]]
    row, = pick.locations
    assert (row.batch_no, row.use_serial_batch_fields, row.serial_and_batch_bundle) == ("LOT-A", 1, None)
    with pytest.raises(LinkedEncounterError, match="pick review unavailable"):
        review(state, None)
    with pytest.raises(LinkedEncounterError, match="pick review unavailable"):
        state.runtime.review_pick(state.gateway, "MR-B", VERSION, None, batch_no="LOT-WRONG")
    with pytest.raises(LinkedEncounterError, match="confirmation unavailable"):
        confirm(state, confirmation(draft, "submit"))
    confirm(state, tracked_confirmation(draft, "submit"))
    submitted = tracked_review(state, warehouse=None)
    assert (submitted["state"], submitted["pick"], submitted["batch_no"], submitted["review_token"]) == (
        "submitted", pick.name, "LOT-A", None,
    )
    assert state.bundle_checks and set(state.bundle_checks) == {(pick.name, row.name)}
    assert [action for action, _ in state.writes] == ["insert", "submit"]


def test_tracked_create_requires_fresh_child_field_permission(lot_picking):
    state = lot_picking
    token = tracked_confirmation(tracked_review(state), "create")
    state.on_fresh = lambda: state.fresh_masks.add("use_serial_batch_fields")
    with pytest.raises(LinkedEncounterError, match="confirmation unavailable"):
        confirm(state, token)
    assert state.fresh_locks and not state.writes


def test_tracked_insert_refuses_mismatched_persisted_allocation(lot_picking):
    state = lot_picking
    token = tracked_confirmation(tracked_review(state), "create")
    state.after_save = lambda: state.stored_pick_rows["PICK-1"].update(batch_no="OTHER")
    with pytest.raises(LinkedEncounterError, match="confirmation unavailable"):
        confirm(state, token)
    # Native insert ran once; existing caller owns rollback on failed readback.
    assert [action for action, _ in state.writes] == ["insert"]


@pytest.mark.parametrize("field", ["lot_revision", "lot_expiry", "lot_available", "other_lot_qty"])
def test_tracked_review_token_binds_fresh_native_evidence(lot_picking, field):
    state = lot_picking
    before = tracked_confirmation(tracked_review(state), "create")
    value = {"lot_revision": "2026-12-21 08:00:00", "lot_expiry": "2027-02-02",
             "lot_available": Decimal(7), "other_lot_qty": Decimal(1)}[field]
    state.on_fresh = lambda: setattr(state, field, value)
    with pytest.raises(LinkedEncounterError, match="confirmation unavailable"):
        confirm(state, before)
    assert state.fresh_locks and not state.writes


def test_tracked_group_checks_total_lot_and_excludes_only_exact_drafts(lot_picking):
    state = lot_picking
    state.build("MR-C", released=True)
    state.bin.actual_qty = 8
    state.lot_available = Decimal(4)
    expected = {"selections": [tracked_confirmation(tracked_review(state, name), "create") for name in ("MR-B", "MR-C")]}
    with pytest.raises(LinkedEncounterError, match="confirmation unavailable"):
        confirm(state, expected)
    assert state.fresh_locks and not state.writes
    state.lot_available = Decimal(8)
    expected = {"selections": [tracked_confirmation(tracked_review(state, name), "create") for name in ("MR-B", "MR-C")]}
    confirm(state, expected)
    expected = {"selections": [
        tracked_confirmation(tracked_review(state, name, warehouse=None), "submit") for name in ("MR-B", "MR-C")
    ]}
    confirm(state, expected)
    assert state.lot_scans[-1] == (True, {"PICK-1", "PICK-C-1"})
    assert [action for action, _ in state.writes] == ["insert", "insert", "submit", "submit"]


def test_ordinary_pick_rejects_an_explicit_lot(picking):
    preview = review(picking)
    token = {**confirmation(preview, "create"), "batch_no": "LOT-A"}
    with pytest.raises(LinkedEncounterError, match="pick review unavailable"):
        tracked_review(picking)
    with pytest.raises(LinkedEncounterError, match="confirmation unavailable"):
        confirm(picking, token)
    assert not picking.locks and not picking.writes


def test_group_preparation_separate_native_picks_for_same_sku(picking):
    picking.build("MR-C", released=True)
    picking.bin.actual_qty = 8
    confirm(picking, group(picking, "create"))
    assert picking.fresh_locks == [("Medication Request", "MR-B"), ("Medication Request", "MR-C"), ("Bin", "BIN-A")]
    assert [doc.locations[0].custom_medication_request for action, doc in picking.writes] == ["MR-B", "MR-C"]
    confirm(picking, group(picking, "submit"))
    assert picking.writes[2:] == [("submit", "PICK"), ("submit", "PICK-C")]


def test_group_stock_demand_checked_before_first_pick(picking):
    picking.build("MR-C", released=True)
    with pytest.raises(LinkedEncounterError):
        confirm(picking, group(picking, "create"))
    assert not picking.writes


def test_same_patient_other_encounter_cannot_enter_group(picking):
    picking.build("MR-C", released=True, encounter="ENC-other")
    picking.bin.actual_qty = 8
    expected = group(picking, "create")
    with pytest.raises(LinkedEncounterError):
        confirm(picking, expected)
    assert not picking.writes


@pytest.mark.parametrize("action", ["create", "submit"])
def test_second_pick_failure_denies_and_rolls_back_entire_group(picking, action):
    from clinic_ui.endpoints import dispensing
    from unittest.mock import Mock

    picking.build("MR-C", released=True)
    picking.bin.actual_qty = 8
    if action == "submit":
        picking.existing()
        picking.existing("PICK-C", "MR-C")
    expected = group(picking, action)
    gateway = picking.gateway
    gateway.csrf_token_valid = lambda token: token == "csrf"
    gateway.mark_no_store = gateway.suppress_traceback = gateway.strip_message_channels = Mock()
    gateway.rollback = Mock()
    gateway.deny = Mock(side_effect=PermissionError)

    def fail_second():
        if len(picking.writes) == 2:
            raise ValueError()

    picking.after_save = fail_second
    with pytest.raises(PermissionError):
        dispensing.confirm_pick(gateway, expected, "csrf")
    assert len(picking.writes) == 2
    gateway.rollback.assert_called_once_with()


@pytest.mark.parametrize("status", ["Paid", "Unpaid"])
def test_billed_preparation_creates_and_submits_without_settling(picking, billed, status):
    billed.invoice.modified = VERSION
    billed.invoice.status = status
    version = billed.request.modified
    confirm(picking, confirmation(review(picking, version=version), "create"))
    confirm(picking, confirmation(review(picking, None, version=version), "submit"))
    assert [action for action, _ in picking.writes] == ["insert", "submit"]
    assert billed.invoice.status == status and billed.line.delivered_qty == 0
    assert picking.locks == [
        ("Sales Invoice", "SI-1"), ("Medication Request", "MR-B"), ("Bin", "BIN-A"),
        ("Pick List Item", "PICK-1"),
        ("Sales Invoice", "SI-1"), ("Medication Request", "MR-B"), ("Pick List", "PICK"),
        ("Pick List Item", "PICK-1"), ("Bin", "BIN-A"), ("Pick List Item", "PICK-1"),
        ("Pick List Item", "PICK-1"),
    ]


def test_billed_pick_locks_invoice_before_request_and_detects_fresh_change(picking, billed):
    billed.invoice.modified = VERSION
    expected = confirmation(review(picking, version=billed.request.modified), "create")
    picking.on_fresh = lambda: setattr(billed.invoice, "modified", "2026-12-22 11:00:00")
    with pytest.raises(LinkedEncounterError):
        confirm(picking, expected)
    assert picking.fresh_locks == [("Sales Invoice", "SI-1"), ("Medication Request", "MR-B"), ("Bin", "BIN-A")]
    assert picking.writes == []


def test_replaced_invoice_child_invalidates_pick_even_if_header_unchanged(picking, billed):
    billed.invoice.modified = VERSION
    expected = confirmation(review(picking, version=billed.request.modified), "create")
    picking.on_fresh = lambda: setattr(billed.line, "name", "SII-REPLACEMENT")
    with pytest.raises(LinkedEncounterError):
        confirm(picking, expected)
    assert not picking.writes


def test_concurrent_hidden_pick_consumes_stock_before_group_write(picking, monkeypatch):
    picking.build("MR-C", released=True)
    picking.bin.actual_qty = 8
    expected = group(picking, "create")
    db = picking.gateway.frappe.db
    original = db.get_values
    stock_demand = []
    outstanding_quantity = picking.runtime.outstanding_quantity

    def record_outstanding(*args):
        quantity = outstanding_quantity(*args)
        stock_demand.append(quantity)
        return quantity
    monkeypatch.setattr(picking.runtime, "outstanding_quantity", record_outstanding)

    def get_values(doctype, filters, fields, **kwargs):
        if picking.fresh and doctype == "Pick List Item" and filters == {
            "item_code": "ITEM-A", "warehouse": "W-A", "docstatus": ["in", [0, 1]],
        }:
            return [dict(name="OTHER-ITEM", parent="OTHER", parenttype="Pick List", parentfield="locations",
                         item_code="ITEM-A", warehouse="W-A", docstatus=1, stock_uom="Box",
                         stock_qty=4, picked_qty=4, delivered_qty=0)]
        if picking.fresh and doctype == "Pick List" and filters == {"name": ["in", ["OTHER"]]}:
            return [dict(name="OTHER", company="A", docstatus=1)]
        return original(doctype, filters, fields, **kwargs)

    db.get_values = get_values
    with pytest.raises(LinkedEncounterError):
        confirm(picking, expected)
    assert stock_demand == [4]
    assert picking.fresh_locks and not picking.writes


@pytest.mark.parametrize("link, value", [("against_pick_list", "PICK"), ("pick_list_item", "PICK-1")])
def test_hidden_delivery_link_after_draft_review_stops_submit(picking, billed, link, value):
    billed.invoice.modified = VERSION
    picking.existing()
    expected = confirmation(review(picking, None, version=billed.request.modified), "submit")
    picking.on_fresh = lambda: billed.rows.append(SimpleNamespace(
        doctype="Delivery Note Item", name="DNI-hidden", **{link: value},
    ))
    with pytest.raises(LinkedEncounterError):
        confirm(picking, expected)
    assert not picking.writes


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


@pytest.mark.parametrize("rows", [
    [],
    [("MR-B", VERSION), ("MR-B", VERSION)],
    [("mr-b", VERSION)],
    [("MR-B", "2026-12-20 00:00:00")],
], ids=["missing", "duplicate", "wrong-case", "stale"])
def test_request_lock_requires_exact_current_row_before_write(picking, monkeypatch, rows):
    expected = confirmation(review(picking), "create")
    db = picking.gateway.frappe.db
    native_values = db.get_values

    def get_values(doctype, filters, fields, **kwargs):
        result = native_values(doctype, filters, fields, **kwargs)
        return rows if doctype == "Medication Request" and not kwargs["as_dict"] else result

    monkeypatch.setattr(db, "get_values", get_values)
    with pytest.raises(LinkedEncounterError):
        confirm(picking, expected)
    assert picking.locks == [("Medication Request", "MR-B")]
    assert picking.writes == []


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
