import sqlite3
from types import SimpleNamespace

import pytest

from clinic_ui.endpoints.linked_encounter import LinkedEncounterError
from clinic_ui.runtime import dispensing_bundles, dispensing_lots, dispensing_orders
from clinic_ui.runtime.dispensing_preparation import _check_pick, _existing_pick, _read_doc, review_preparation
from clinic_ui.runtime.frappe_gateway import Gateway

from .test_dispensing_history import ACTOR, history
from .test_dispensing_orders import VERSION, orders


@pytest.fixture
def preparation(orders):
    state = orders
    frappe = state.gateway.frappe
    base_permission = frappe.permissions.has_permission
    base_meta, base_fields = frappe.get_meta, state.gateway._fields_readable
    state.native_denied, state.masks, state.lists, state.pick_checks = set(), set(), [], []
    state.stored_checks, state.readable_picks = [], set()
    state.stored_lock_modes = []
    state.stored_pick_rows = {}
    state.link_level = True
    state.bin_names = []
    state.missing_fields = set()
    vars(state.item).update(is_stock_item=1, has_batch_no=0, has_serial_no=0, disabled=0)

    def fields_readable(meta, fields, parenttype=None, **kwargs):
        if isinstance(meta, str):
            return base_fields(meta, fields, parenttype=parenttype)
        return Gateway._fields_readable(state.gateway, meta, fields, parenttype, **kwargs)

    def meta(doctype):
        if doctype in ("Medication Request", "User Group", "User Group Member"):
            return base_meta(doctype)
        parent = "Pick List" if doctype == "Pick List Item" else None

        def levels(permission, *, user, parenttype=None):
            assert permission == "read" and user == ACTOR and parenttype == parent
            return [0, 2] if state.link_level else [0]

        def masks(*, parenttype=None):
            assert parenttype == parent
            return [SimpleNamespace(fieldname=field) for dt, field in state.masks if dt == doctype]

        return SimpleNamespace(
            get_permlevel_access=levels,
            get_masked_fields=masks,
            get_field=lambda field: None if (doctype, field) in state.missing_fields else SimpleNamespace(
                permlevel=2 if field == "custom_medication_request" else 0,
            ),
        )

    def has_permission(doctype, *, ptype, doc=None, user, print_logs, ignore_share_permissions=False):
        assert user == ACTOR and print_logs is False
        if doctype in ("Medication Request", "Company", "User Group", "Item"):
            return base_permission(doctype, ptype=ptype, doc=doc, user=user, print_logs=print_logs)
        assert doctype in ("Pick List", "Bin", "Warehouse", "Batch") and ptype == "read"
        if doc is None and doctype == "Pick List":
            assert ignore_share_permissions
        allowed = (doctype, getattr(doc, "name", None)) not in state.native_denied
        if doctype == "Pick List" and doc is not None and allowed:
            state.readable_picks.add(doc.name)
        return allowed

    def warehouse(name, **changes):
        row = dict(doctype="Warehouse", name=name, company="A", is_group=0, disabled=0)
        doc = state.docs["Warehouse", name] = SimpleNamespace(**(row | changes))
        return doc

    def bin_row(name, warehouse_name, qty, **changes):
        row = dict(
            doctype="Bin", name=name, item_code="ITEM-A", company="A", stock_uom="Box",
            warehouse=warehouse_name, actual_qty=qty, reserved_qty=99,
        )
        doc = state.docs["Bin", name] = SimpleNamespace(**(row | changes))
        state.bin_names.append(name)
        return doc

    with sqlite3.connect(":memory:") as db:
        db.execute(
            "CREATE TABLE `tabPick List Item` (name TEXT COLLATE NOCASE, parent TEXT COLLATE NOCASE, "
            "parenttype TEXT COLLATE NOCASE, parentfield TEXT COLLATE NOCASE, "
            "custom_medication_request TEXT COLLATE NOCASE, docstatus INTEGER)"
        )

        def pick(name="PICK", request="MR-B", status=0, *, visible=True, stored=None):
            row = SimpleNamespace(
                doctype="Pick List Item", name=f"{name}-1", parent=name, parenttype="Pick List",
                parentfield="locations", docstatus=status, custom_medication_request=request,
                item_code="ITEM-A", qty=4, stock_qty=4, picked_qty=4, conversion_factor=1,
                uom="Box", stock_uom="Box", warehouse="W-A", batch_no=None, serial_no=None,
                serial_and_batch_bundle=None, sales_order=None, sales_order_item=None,
                material_request=None, material_request_item=None, product_bundle_item=None,
                delivered_qty=0.0,
            )
            doc = state.docs["Pick List", name] = SimpleNamespace(
                doctype="Pick List", name=name, company="A", purpose="Delivery", pick_manually=1,
                docstatus=status, status={0: "Draft", 1: "Open", 2: "Cancelled"}[status], locations=[row],
                per_delivered=0.0, delivery_status="Not Delivered",
            )
            identity = {
                field: getattr(row, field)
                for field in ("name", "parent", "parenttype", "parentfield", "custom_medication_request", "docstatus")
            } | (stored or {})
            state.stored_pick_rows[row.name] = vars(row) | identity
            db.execute("PRAGMA query_only = OFF")
            db.execute("INSERT INTO `tabPick List Item` VALUES (?, ?, ?, ?, ?, ?)", tuple(identity.values()))
            db.execute("PRAGMA query_only = ON")
            if not visible:
                state.native_denied.add(("Pick List", name))
            return doc, row

        def set_stored_pick_docstatus(name, status):
            db.execute("PRAGMA query_only = OFF")
            db.execute("UPDATE `tabPick List Item` SET docstatus = ? WHERE name = ?", (status, name))
            db.execute("PRAGMA query_only = ON")
            state.stored_pick_rows[name]["docstatus"] = status

        def get_list(doctype, *, filters, fields, limit_page_length, order_by):
            assert fields == ["name"] and order_by == "name asc"
            state.lists.append(doctype)
            if doctype == "Pick List":
                target = filters["locations.custom_medication_request"]
                assert filters.keys() == {"name", "locations.custom_medication_request"} and target in ("MR-B", "MR-C")
                assert limit_page_length == 2
                parents = [
                    parent for (parent,) in db.execute(
                        "SELECT parent FROM `tabPick List Item` WHERE custom_medication_request = ? "
                        "AND parenttype = 'Pick List' AND parentfield = 'locations' ORDER BY parent", (target,),
                    )
                ]
                names = [
                    name for parent in parents for dt, name in state.docs
                    if dt == doctype and name.lower() == parent.lower() == filters["name"].lower()
                    and (dt, name) not in state.native_denied
                ]
            else:
                assert doctype == "Bin" and limit_page_length == 0
                assert filters == {"item_code": "ITEM-A", "company": "A", "actual_qty": [">", 0]}
                # Default fixture rows are native list candidates. Some tests change the
                # loaded docs to show why the list's filters are not readback evidence.
                names = sorted(state.bin_names)
            return [{"name": name} for name in names[:limit_page_length or None]]

        def get_values(doctype, filters, fields, *, as_dict, cache, order_by, limit, for_update=None):
            if doctype == "Pick List Item" and not as_dict:
                assert filters.keys() == {"name"} and not cache and order_by is None and limit == 2
                assert isinstance(for_update, bool)
                params = (filters["name"],)
                assert params in (("PICK-1",), ("PICK-C-1",)) and params[0][:-2] in state.readable_picks
                if fields == ["name"]:
                    assert for_update
                else:
                    assert fields == ["name", "parent", "parenttype", "parentfield", "custom_medication_request"]
                    state.stored_checks.append(params)
                    state.stored_lock_modes.append(for_update)
                return db.execute(
                    f"SELECT {', '.join(fields)} FROM `tabPick List Item` WHERE name = ? LIMIT ?", (*params, limit),
                ).fetchall()
            assert as_dict and not cache
            if doctype == "Pick List":
                assert fields == ["name", "docstatus", "status"] and order_by is None and limit == 2
                assert filters.keys() == {"name"}
                return [
                    {field: getattr(doc, field) for field in fields}
                    for (kind, name), doc in state.docs.items()
                    if kind == doctype and name.lower() == filters["name"].lower()
                ][:limit]
            if doctype == "Pick List Item":
                if filters.keys() == {"name"} and "batch_no" in fields:
                    assert order_by is None and limit == 2
                    return [
                        {field: row[field] for field in fields}
                        for row in state.stored_pick_rows.values() if row["name"].lower() == filters["name"].lower()
                    ][:limit]
                if "custom_medication_request" not in filters:
                    return []
                assert fields == ["name", "parent", "parenttype", "parentfield", "custom_medication_request", "docstatus"]
                assert order_by == "name asc" and limit == 20
                assert filters.keys() in ({"custom_medication_request"}, {"custom_medication_request", "name"})
                params = (filters["custom_medication_request"],)
                assert params in (("MR-B",), ("MR-C",))
                state.pick_checks.append(params)
                query = (
                    "SELECT name, parent, parenttype, parentfield, custom_medication_request, docstatus "
                    "FROM `tabPick List Item` WHERE custom_medication_request = ?"
                )
                if "name" in filters:
                    assert filters["name"][0] == ">"
                    query += " AND name > ?"
                    params += (filters["name"][1],)
                return [
                    dict(zip(fields, row, strict=True))
                    for row in db.execute(query + " ORDER BY name ASC LIMIT ?", (*params, limit))
                ]
            assert doctype == "Delivery Note Item" and fields == ["name"]
            assert filters.keys() in ({"against_pick_list"}, {"pick_list_item"})
            assert as_dict and not cache and order_by is None and limit == 1
            return []

        frappe.db.get_values = get_values
        frappe.get_list, frappe.get_meta = get_list, meta
        frappe.permissions.has_permission = has_permission
        state.gateway._fields_readable = fields_readable
        state.pick, state.warehouse, state.bin_row = pick, warehouse, bin_row
        state.set_stored_pick_docstatus = set_stored_pick_docstatus
        warehouse("W-A")
        yield state


def review(state, *, request="MR-B", version=VERSION):
    return review_preparation(state.gateway, request, version)


@pytest.mark.parametrize("for_update", [False, True])
def test_stored_child_identity_uses_conditional_native_lock(preparation, for_update):
    preparation.pick()
    pick = _read_doc(preparation.gateway.frappe, "Pick List", "PICK", ACTOR)
    order = dict(company="A", request="MR-B", item_code="ITEM-A", stock_uom="Box", quantity=4)

    _check_pick(preparation.gateway, order, ACTOR, pick, for_update=for_update)

    assert preparation.stored_lock_modes == [for_update]


@pytest.mark.parametrize("rows", [
    [],
    [("PICK-1", "PICK", "Pick List", "locations", "MR-B")] * 2,
    [("pick-1", "PICK", "Pick List", "locations", "MR-B")],
    [("PICK-1", "pick", "Pick List", "locations", "MR-B")],
    [("PICK-1", "PICK", "pick list", "locations", "MR-B")],
    [("PICK-1", "PICK", "Pick List", "Locations", "MR-B")],
    [("PICK-1", "PICK", "Pick List", "locations", "MR-C")],
], ids=["missing", "duplicate", "name", "parent", "parenttype", "parentfield", "request"])
def test_stored_child_identity_must_match_all_five_fields(preparation, monkeypatch, rows):
    preparation.pick()
    frappe = preparation.gateway.frappe
    pick = _read_doc(frappe, "Pick List", "PICK", ACTOR)
    order = dict(company="A", request="MR-B", item_code="ITEM-A", stock_uom="Box", quantity=4)
    native_values = frappe.db.get_values

    def get_values(doctype, filters, fields, **kwargs):
        result = native_values(doctype, filters, fields, **kwargs)
        return rows if doctype == "Pick List Item" and not kwargs["as_dict"] else result

    monkeypatch.setattr(frappe.db, "get_values", get_values)
    with pytest.raises(ValueError):
        _check_pick(preparation.gateway, order, ACTOR, pick)
    assert preparation.stored_lock_modes == [False]


def assert_state(state, expected):
    result = review(state)
    assert result["state"] == expected
    assert result["balances"] == []
    assert "Bin" not in state.lists


def test_unpicked_projects_only_visible_actual_balance_for_exact_prescription(preparation):
    state = preparation
    state.pick(request="MR-A", status=1)
    state.bin_row("BIN-A", "W-A", 3.25)
    for name, changes in (
        ("W-B", {"company": "B"}), ("W-case", {"company": "a"}),
        ("W-group", {"is_group": 1}), ("W-disabled", {"disabled": 1}), ("W-hidden", {}),
    ):
        state.warehouse(name, **changes)
        state.bin_row(f"BIN-{name}", name, 12)
    state.native_denied.add(("Warehouse", "W-hidden"))

    assert review(state) == {
        "request": "MR-B", "version": VERSION, "company": "A", "item_code": "ITEM-A",
        "quantity": 4, "stock_uom": "Box", "state": "unpicked",
        "balances": [{"warehouse": "W-A", "actual_qty": 3.25}],
    }
    assert state.pick_checks == [("MR-B",)]
    assert state.lists == ["Bin"]
    assert ("Pick List", "PICK") not in state.loaded_names


def test_unpicked_can_have_no_visible_balance(preparation):
    result = review(preparation)
    assert result["state"] == "unpicked"
    assert result["balances"] == []


def test_batch_preview_projects_only_authorized_warehouse_lots(preparation, monkeypatch):
    preparation.item.has_batch_no = 1
    for warehouse, qty in (("W-A", 5), ("W-B", 6), ("W-C", 7), ("W-HIDDEN", 20)):
        preparation.warehouse(warehouse)
        preparation.bin_row(f"BIN-{warehouse}", warehouse, qty)
    preparation.native_denied.add(("Warehouse", "W-HIDDEN"))
    calls = []
    lots = [{"batch_no": "LOT-A", "available_qty": 4}]

    def available_lots(gateway, order, actual_qty):
        assert gateway is preparation.gateway
        calls.append((order, actual_qty))
        if order["warehouse"] == "W-B":
            raise ValueError("private native evidence")
        return lots if order["warehouse"] == "W-A" else []

    monkeypatch.setattr(dispensing_lots, "available_lots", available_lots, raising=False)
    result = review(preparation)
    assert result["state"] == "unpicked"
    assert result.keys().isdisjoint({"batch_no", "expiry_date"})
    assert result["balances"] == [
        {"warehouse": "W-A", "actual_qty": 5, "lots": lots},
        {"warehouse": "W-B", "actual_qty": 6, "lots": None},
        {"warehouse": "W-C", "actual_qty": 7, "lots": []},
    ]
    order = dict(request="MR-B", version=VERSION, company="A", item_code="ITEM-A", stock_uom="Box", quantity=4)
    assert calls == [({**order, "warehouse": name}, qty) for name, qty in (("W-A", 5), ("W-B", 6), ("W-C", 7))]


@pytest.mark.parametrize("tracked", [True, False])
def test_batch_lookup_is_never_used_for_existing_or_untracked_pick(preparation, monkeypatch, tracked):
    def unexpected(*args):
        pytest.fail("plain stock and existing picks must not use lot discovery")

    monkeypatch.setattr(dispensing_lots, "available_lots", unexpected, raising=False)
    if tracked:
        preparation.item.has_batch_no = 1
        # Even an otherwise valid pick without a lot cannot authorize this path.
        preparation.pick(status=1)
        assert_state(preparation, "manual_review")
    else:
        preparation.bin_row("BIN-A", "W-A", 5)
        result = review(preparation)
        assert result["state"] == "unpicked"
        assert result["balances"] == [{"warehouse": "W-A", "actual_qty": 5}]


@pytest.mark.parametrize(("status", "expected"), [(0, "draft"), (1, "submitted")])
def test_full_readable_exact_pick_uses_native_docstatus(preparation, status, expected):
    preparation.pick(status=status)
    assert_state(preparation, expected)


def test_verified_cancelled_history_alone_allows_new_preparation(preparation):
    preparation.pick(status=2, visible=False)
    preparation.bin_row("BIN-A", "W-A", 5)
    result = review(preparation)
    assert result["state"] == "unpicked"
    assert result["balances"] == [{"warehouse": "W-A", "actual_qty": 5}]


def test_verified_cancelled_history_does_not_hide_late_active_pick(preparation):
    for index in range(25):
        preparation.pick(name=f"A-HISTORY-{index:02}", status=2)
    preparation.pick(status=1)
    assert_state(preparation, "submitted")


@pytest.mark.parametrize("defect", ["parent-docstatus", "parent-status", "stored-parentfield", "orphan"])
def test_unverified_cancelled_history_refuses_preparation(preparation, defect):
    pick, _ = preparation.pick(
        status=2, stored={"parentfield": "other"} if defect == "stored-parentfield" else None,
    )
    if defect == "parent-docstatus":
        pick.docstatus = 1
    elif defect == "parent-status":
        pick.status = "Open"
    elif defect == "orphan":
        del preparation.docs["Pick List", pick.name]
    assert_state(preparation, "manual_review")


@pytest.mark.parametrize(("docstatus", "status"), [
    (0, "Open"), (1, "Draft"), (1, "Partly Delivered"), (1, "Completed"), (1, "open"), (1, None),
])
def test_only_exact_active_pick_status_matches_docstatus(preparation, docstatus, status):
    pick, _ = preparation.pick(status=docstatus)
    pick.status = status
    assert_state(preparation, "manual_review")


@pytest.mark.parametrize("delivered_qty", [0.5, 4, -1, None, False, "0", float("nan"), float("inf")])
def test_open_pick_with_nonzero_or_unverifiable_delivery_requires_manual_review(preparation, delivered_qty):
    _, row = preparation.pick(status=1)
    row.delivered_qty = delivered_qty
    assert_state(preparation, "manual_review")


@pytest.mark.parametrize(("field", "value"), [
    ("per_delivered", 0.5), ("per_delivered", -1), ("per_delivered", None),
    ("per_delivered", False), ("per_delivered", "0"), ("per_delivered", float("nan")),
    ("per_delivered", float("inf")),
    ("delivery_status", "Partly Delivered"), ("delivery_status", "Fully Delivered"),
    ("delivery_status", "not delivered"), ("delivery_status", None),
])
def test_active_pick_with_unverifiable_parent_delivery_requires_manual_review(preparation, field, value):
    pick, _ = preparation.pick(status=1)
    setattr(pick, field, value)
    assert_state(preparation, "manual_review")


@pytest.mark.parametrize(("field", "value"), [
    ("name", "pick-1"), ("name", "OTHER"),
    ("parent", "pick"), ("parenttype", "pick list"), ("parentfield", "Locations"),
    ("custom_medication_request", "mr-b"),
])
def test_hydrated_location_cannot_hide_inexact_persisted_identity(preparation, field, value):
    preparation.pick(status=1, stored={field: value})
    assert_state(preparation, "manual_review")
    assert preparation.stored_checks == ([("PICK-1",)] if field == "name" else [])


@pytest.mark.parametrize("conflict", ["hidden", "duplicate", "case-collision", "denied-readback"])
def test_link_conflicts_do_not_become_unpicked(preparation, conflict):
    preparation.pick(request="mr-b" if conflict == "case-collision" else "MR-B", visible=conflict != "hidden")
    if conflict == "duplicate":
        preparation.pick(name="PICK-HIDDEN", visible=False)
    if conflict == "denied-readback":
        # List visibility alone is not enough for document Read.
        base_list = preparation.gateway.frappe.get_list

        def get_list(*args, **kwargs):
            rows = base_list(*args, **kwargs)
            preparation.native_denied.add(("Pick List", "PICK"))
            return rows

        preparation.gateway.frappe.get_list = get_list
    assert_state(preparation, "manual_review")
    assert preparation.stored_checks == []
    if conflict in ("hidden", "duplicate"):
        assert not any(doctype == "Pick List" for doctype, _ in preparation.loaded_names)


@pytest.mark.parametrize(("target", "field", "value"), [
    ("pick", "name", "pick"),
    ("pick", "doctype", "Other"),
    ("pick", "company", "B"),
    ("pick", "purpose", "Material Transfer"),
    ("pick", "pick_manually", 0),
    ("pick", "locations", []),
    ("row", "doctype", "Other Child"),
    ("row", "parent", "other"),
    ("row", "parenttype", "other"),
    ("row", "parentfield", "other"),
    ("row", "docstatus", 1),
    ("row", "custom_medication_request", "MR-A"),
    ("row", "item_code", "item-a"),
    ("row", "qty", 3),
    ("row", "stock_qty", 3),
    ("row", "picked_qty", 3),
    ("row", "picked_qty", float("nan")),
    ("row", "picked_qty", float("inf")),
    ("row", "picked_qty", "4"),
    ("row", "picked_qty", True),
    ("row", "conversion_factor", 2),
    ("row", "stock_uom", "Each"),
    ("row", "uom", "Each"),
    ("row", "warehouse", "W-B"),
    ("row", "batch_no", "BATCH"),
    ("row", "sales_order_item", "SO-ROW"),
    ("row", "product_bundle_item", "BUNDLE-ROW"),
])
def test_inexact_or_partial_pick_is_manual_review(preparation, target, field, value):
    pick, row = preparation.pick()
    preparation.warehouse("W-B", company="B")
    setattr(pick if target == "pick" else row, field, value)
    assert_state(preparation, "manual_review")


def test_second_unlinked_location_is_also_ambiguous(preparation):
    pick, row = preparation.pick()
    values = vars(row) | {"name": "EXTRA", "custom_medication_request": None}
    pick.locations.append(SimpleNamespace(**values))
    assert_state(preparation, "manual_review")


@pytest.fixture
def tracked_structure(preparation, monkeypatch):
    state = preparation
    frappe = state.gateway.frappe
    state.tracked_order = dict(
        request="MR-B", company="A", item_code="ITEM-A", stock_uom="Box", quantity=4, batch_no="LOT-A",
    )
    state.batch = state.docs["Batch", "LOT-A"] = SimpleNamespace(
        doctype="Batch", name="LOT-A", item="ITEM-A", expiry_date="2000-01-01",
    )
    state.bundle_checks = []
    state.allocation_reads = []
    native_values = frappe.db.get_values

    def make_tracked(status):
        pick, row = state.pick(status=status)
        row.batch_no, row.use_serial_batch_fields = "LOT-A", 1
        row.serial_and_batch_bundle = "OUTBOUND" if status == 1 else None
        state.stored_allocation = vars(row).copy()
        return _read_doc(frappe, "Pick List", pick.name, ACTOR), row

    def get_values(doctype, filters, fields, **kwargs):
        if doctype == "Pick List Item" and filters == {"name": "PICK-1"} and kwargs["as_dict"]:
            assert kwargs == dict(as_dict=True, cache=False, order_by=None, limit=2)
            assert "PICK" in state.readable_picks
            state.allocation_reads.append(fields)
            return [{field: state.stored_allocation[field] for field in fields}]
        return native_values(doctype, filters, fields, **kwargs)

    def verify_bundle(gateway, pick, row, batch_no, quantity):
        state.bundle_checks.append((gateway, pick, row, batch_no, quantity))

    monkeypatch.setattr(frappe.db, "get_values", get_values)
    monkeypatch.setattr(dispensing_bundles, "verify_outward_bundle", verify_bundle)
    state.make_tracked = make_tracked
    return state


def test_expired_batch_still_has_valid_draft_structure(tracked_structure):
    state = tracked_structure
    pick, _ = state.make_tracked(0)
    assert _check_pick(state.gateway, state.tracked_order, ACTOR, pick) is None
    assert len(state.allocation_reads) == 1
    assert not state.bundle_checks


def test_tracking_opt_in_also_accepts_plain_existing_pick(preparation):
    pick, _ = preparation.pick()
    order = dict(request="MR-B", company="A", item_code="ITEM-A", stock_uom="Box", quantity=4)
    assert _existing_pick(preparation.gateway, order, ACTOR, allow_tracked=True) is pick
    assert "batch_no" not in order
    assert review(preparation).keys().isdisjoint({"batch_no", "expiry_date"})


@pytest.mark.parametrize(("status", "expected"), [(0, "draft"), (1, "submitted")])
def test_public_preparation_recognizes_existing_expired_tracked_pick(tracked_structure, status, expected):
    state = tracked_structure
    state.item.has_batch_no = 1
    pick, _ = state.make_tracked(status)
    order = {key: value for key, value in state.tracked_order.items() if key != "batch_no"}
    found = _existing_pick(state.gateway, order, ACTOR, allow_tracked=True)
    assert found is pick and "batch_no" not in order
    result = review(state)
    assert (result["state"], result["batch_no"], result["expiry_date"], result["balances"]) == (
        expected, "LOT-A", "2000-01-01", [],
    )
    state.masks.add(("Batch", "expiry_date"))
    assert "batch_no" not in review(state)
    assert_state(state, "manual_review")
    assert _existing_pick(state.gateway, order, ACTOR, allow_tracked=True) is pick
    state.masks.clear()
    state.batch.expiry_date = None
    assert review(state)["expiry_date"] is None
    state.item.has_batch_no = 0
    assert_state(state, "manual_review")


def test_submitted_batch_requires_full_structure_and_verified_bundle(tracked_structure, monkeypatch):
    state = tracked_structure
    pick, row = state.make_tracked(1)
    assert _check_pick(state.gateway, state.tracked_order, ACTOR, pick) is None
    assert state.bundle_checks == [(state.gateway, pick, row, "LOT-A", 4)]
    row.picked_qty = state.stored_allocation["picked_qty"] = 3
    with pytest.raises(ValueError):
        _check_pick(state.gateway, state.tracked_order, ACTOR, pick)
    assert len(state.bundle_checks) == 1
    row.picked_qty = state.stored_allocation["picked_qty"] = 4

    def invalid_bundle(*args):
        raise ValueError()

    monkeypatch.setattr(dispensing_bundles, "verify_outward_bundle", invalid_bundle)
    with pytest.raises(ValueError):
        _check_pick(state.gateway, state.tracked_order, ACTOR, pick)


@pytest.mark.parametrize(("status", "target", "field", "value"), [
    (0, "row", "batch_no", "lot-a"),
    (0, "row", "use_serial_batch_fields", 0),
    (0, "row", "use_serial_batch_fields", True),
    (0, "row", "serial_no", "SERIAL"),
    (0, "row", "sales_order", "SO-1"),
    (0, "row", "serial_and_batch_bundle", "OUTBOUND"),
    (1, "row", "serial_and_batch_bundle", None),
    (0, "batch", "item", "OTHER-ITEM"),
    (0, "batch", "name", "lot-a"),
])
def test_invalid_tracked_structure_refuses_before_bundle(tracked_structure, status, target, field, value):
    state = tracked_structure
    pick, row = state.make_tracked(status)
    setattr(row if target == "row" else state.batch, field, value)
    if target == "row":
        state.stored_allocation[field] = value
    with pytest.raises(ValueError):
        _check_pick(state.gateway, state.tracked_order, ACTOR, pick)
    assert not state.bundle_checks


@pytest.mark.parametrize("defect", ["batch-read", "batch-field", "location-mode"])
def test_tracked_structure_requires_native_permissions(tracked_structure, defect):
    state = tracked_structure
    pick, _ = state.make_tracked(0)
    if defect == "batch-read":
        state.native_denied.add(("Batch", "LOT-A"))
    elif defect == "batch-field":
        state.masks.add(("Batch", "item"))
    else:
        state.masks.add(("Pick List Item", "use_serial_batch_fields"))
    with pytest.raises(ValueError):
        _check_pick(state.gateway, state.tracked_order, ACTOR, pick)
    assert not state.allocation_reads and not state.bundle_checks


@pytest.mark.parametrize(("field", "value"), [
    ("batch_no", "LOT-B"), ("warehouse", "W-B"), ("stock_qty", 3),
    ("serial_and_batch_bundle", "DIFFERENT"), ("use_serial_batch_fields", 0),
])
def test_hydration_cannot_hide_stored_allocation_drift(tracked_structure, field, value):
    state = tracked_structure
    pick, _ = state.make_tracked(1)
    state.stored_allocation[field] = value
    with pytest.raises(ValueError):
        _check_pick(state.gateway, state.tracked_order, ACTOR, pick)
    assert len(state.allocation_reads) == 1
    assert not state.bundle_checks


@pytest.mark.parametrize("batch", [None, ""])
def test_ordinary_check_does_not_accept_tracked_rows(tracked_structure, batch):
    state = tracked_structure
    pick, _ = state.make_tracked(0)
    with pytest.raises(ValueError):
        _check_pick(state.gateway, {**state.tracked_order, "batch_no": batch}, ACTOR, pick)
    assert not state.allocation_reads and not state.bundle_checks


def test_link_outside_native_locations_is_conflict_not_visible_candidate(preparation):
    preparation.pick(stored={"parentfield": "other"})
    assert_state(preparation, "manual_review")
    assert ("Pick List", "PICK") not in preparation.loaded_names


@pytest.mark.parametrize(("doctype", "field", "has_pick"), [
    ("Pick List", "locations", False),
    ("Pick List Item", "custom_medication_request", False),
    ("Pick List", "purpose", True),
    ("Pick List", "status", True),
    ("Pick List", "per_delivered", True),
    ("Pick List", "delivery_status", True),
    ("Pick List Item", "stock_qty", True),
    ("Pick List Item", "delivered_qty", True),
    ("Pick List Item", "product_bundle_item", True),
    ("Item", "has_serial_no", False),
    ("Item", "disabled", False),
    ("Warehouse", "company", True),
    ("Warehouse", "disabled", False),
    ("Bin", "actual_qty", False),
])
def test_native_field_masks_fail_closed(preparation, doctype, field, has_pick):
    if has_pick:
        preparation.pick()
    preparation.bin_row("BIN-A", "W-A", 5)
    preparation.masks.add((doctype, field))
    assert_state(preparation, "manual_review")
    assert preparation.stored_checks == []
    if (doctype, field) in (("Pick List", "locations"), ("Pick List Item", "custom_medication_request")):
        assert preparation.pick_checks == []


@pytest.mark.parametrize(("doctype", "field"), [
    ("Pick List", "status"),
    ("Pick List", "per_delivered"),
    ("Pick List", "delivery_status"),
    ("Pick List Item", "delivered_qty"),
    ("Pick List Item", "product_bundle_item"),
    ("Item", "disabled"),
])
def test_missing_native_metadata_cannot_prove_active_preparation(preparation, doctype, field):
    preparation.pick(status=1)
    preparation.missing_fields.add((doctype, field))
    assert_state(preparation, "manual_review")


@pytest.mark.parametrize("defect", ["read", "link-level"])
def test_requires_native_pick_read_and_child_permlevel_before_conflict_probe(preparation, defect):
    if defect == "read":
        preparation.native_denied.add(("Pick List", None))
    else:
        preparation.link_level = False
    assert_state(preparation, "manual_review")
    assert preparation.pick_checks == []


@pytest.mark.parametrize(("field", "value"), [
    ("is_stock_item", 0), ("has_batch_no", True), ("has_batch_no", "1"),
    ("has_serial_no", 1), ("has_serial_no", "0"),
])
def test_unverifiable_or_serial_stock_items_cannot_be_reviewed(preparation, field, value):
    setattr(preparation.item, field, value)
    assert_state(preparation, "manual_review")


@pytest.mark.parametrize("disabled", [1, False, "0", None])
@pytest.mark.parametrize("has_pick", [False, True])
def test_item_must_be_provably_enabled(preparation, disabled, has_pick):
    if has_pick:
        preparation.pick(status=1)
    preparation.item.disabled = disabled
    assert_state(preparation, "manual_review")


@pytest.mark.parametrize("quantity", [0, -1, True, "4", float("nan"), float("inf")])
def test_invalid_order_quantity_cannot_be_used_for_preparation(preparation, quantity, monkeypatch):
    # Cross the order-detail boundary with malformed evidence; authorization
    # itself is covered with the real order detail in the other tests.
    detail = dict(request="MR-B", version=VERSION, company="A", item_code="ITEM-A", stock_uom="Box", quantity=quantity)
    monkeypatch.setattr(dispensing_orders, "review_order", lambda *_: detail)
    assert_state(preparation, "manual_review")


@pytest.mark.parametrize(("field", "value"), [
    ("actual_qty", True), ("actual_qty", float("nan")), ("actual_qty", float("inf")),
    ("actual_qty", "4"), ("actual_qty", -1), ("actual_qty", 0),
    ("name", "bin-a"), ("doctype", "Other"), ("company", "B"),
    ("item_code", "item-a"), ("stock_uom", "Each"),
])
def test_invalid_listed_bin_cannot_supply_stock_evidence(preparation, field, value):
    row = preparation.bin_row("BIN-A", "W-A", 5)
    setattr(row, field, value)
    result = review(preparation)
    assert result["state"] == "manual_review"
    assert result["balances"] == []


def test_large_balance_list_checks_every_bin_and_warehouse(preparation):
    for i in range(25):
        preparation.warehouse(f"W-{i:02}")
        preparation.bin_row(f"BIN-{i:02}", f"W-{i:02}", i + 1)
    preparation.native_denied.update({("Bin", "BIN-21"), ("Warehouse", "W-22")})
    result = review(preparation)
    assert result["state"] == "unpicked"
    assert result["balances"] == [
        {"warehouse": f"W-{i:02}", "actual_qty": i + 1}
        for i in range(25) if i not in (21, 22)
    ]
    preparation.bin_row("BIN-25", "W-00", 2)
    duplicate = review(preparation)
    assert duplicate["state"] == "manual_review"
    assert duplicate["balances"] == []


def test_duplicate_bins_cannot_supply_balance_for_same_warehouse(preparation):
    preparation.bin_row("BIN-A1", "W-A", 5)
    preparation.bin_row("BIN-A2", "W-A", 6)
    result = review(preparation)
    assert result["state"] == "manual_review"
    assert result["balances"] == []


def test_bin_readback_denial_never_discloses_qty(preparation):
    preparation.bin_row("BIN-A", "W-A", 5)
    preparation.native_denied.add(("Bin", "BIN-A"))
    result = review(preparation)
    assert result["state"] == "unpicked"
    assert result["balances"] == []


def test_review_reauthorizes_named_share_after_prior_success(preparation):
    assert review(preparation)["state"] == "unpicked"
    preparation.native_shares["MR-B"] = [
        row for row in preparation.native_shares["MR-B"] if row["user"] != ACTOR
    ]
    with pytest.raises(LinkedEncounterError, match="^dispensing order unavailable$"):
        review(preparation)
    assert preparation.pick_checks == [("MR-B",)]
    assert preparation.lists == ["Bin"]


@pytest.mark.parametrize(("request_name", "version"), [("mr-b", VERSION), ("MR-B", "stale")])
def test_inexact_order_identity_denied_before_stock_access(preparation, request_name, version):
    with pytest.raises(LinkedEncounterError, match="^dispensing order unavailable$"):
        review(preparation, request=request_name, version=version)
    assert preparation.pick_checks == preparation.lists == []
