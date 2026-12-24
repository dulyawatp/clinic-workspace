from contextlib import contextmanager
from copy import deepcopy
from types import SimpleNamespace

import pytest

from clinic_ui.endpoints import dispensing
from clinic_ui.endpoints.linked_encounter import LinkedEncounterError


VERSION = "2026-12-24 08:00:00"
NEXT = "2026-12-24 08:01:00"
FIELDS = ("request", "version", "pick", "pick_version", "action", "review_token")


@pytest.fixture
def recovery(monkeypatch):
    from clinic_ui.runtime import dispensing_bundle_recovery, dispensing_pick_recovery as runtime

    state = SimpleNamespace(
        locks=[], writes=[], conflicts=[], invoice_links=[], denied=set(), roles=["Pharmacy"],
        stored_roles=["Pharmacy"], fresh=False, on_fresh=lambda: None, on_pick_lock=lambda: None,
        authorized=True, external=False, write_result="persisted", rollbacks=[],
        bundle_checks=[], bundle_link_unsafe=False, bundle_readback_unsafe=False, tracked_lookups=[],
    )
    request = SimpleNamespace(
        doctype="Medication Request", name="MR", modified=VERSION, company="A", patient="PAT",
        order_group="VISIT",
    )
    line = SimpleNamespace(
        name="SI-ROW", modified=VERSION, reference_dt=request.doctype, reference_dn=request.name,
        sales_order=None, so_detail=None,
    )
    invoice = SimpleNamespace(doctype="Sales Invoice", name="SI", modified=VERSION, items=[line])
    row = SimpleNamespace(
        name="PICK-ROW", doctype="Pick List Item", parent="PICK", parenttype="Pick List",
        parentfield="locations", modified=VERSION, custom_medication_request=request.name,
        item_code="MED", warehouse="W", qty=4, stock_qty=4, picked_qty=4,
        conversion_factor=1, stock_uom="Box", uom="Box", delivered_qty=0,
        serial_no=None, batch_no=None, serial_and_batch_bundle=None,
        use_serial_batch_fields=0,
        sales_order=None, sales_order_item=None, material_request=None, material_request_item=None,
        product_bundle_item=None, transferred_qty=0, stock_reserved_qty=0, docstatus=0,
    )
    pick = SimpleNamespace(
        name="PICK", doctype="Pick List", owner="owner", modified=VERSION, docstatus=0,
        status="Draft", company="A", purpose="Delivery", pick_manually=1, per_delivered=0,
        delivery_status="Not Delivered", locations=[row], parent_warehouse=None, customer=None,
        customer_name=None, work_order=None, material_request=None, amended_from=None,
    )
    item = state.item = SimpleNamespace(
        name="MED", doctype="Item", stock_uom="Box", is_stock_item=1, has_batch_no=0, has_serial_no=0,
    )
    state.pick, state.row, state.invoice = pick, row, invoice
    docs = state.docs = {(doc.doctype, doc.name): doc for doc in (request, invoice, pick, row, item)}
    state.cached_grants = {action: "any" for action in ("read", "write", "delete", "cancel")}
    state.fresh_grants = state.cached_grants.copy()
    role_cache = {}

    def get_doc(doctype, name, *, for_update=False):
        if for_update:
            assert not state.fresh
            state.locks.append((doctype, name))
            if doctype == "Pick List":
                state.on_pick_lock()
        stored = docs[doctype, name]
        doc = deepcopy(stored)
        if doctype == "Pick List":
            def write(action):
                assert not state.fresh and for_update
                assert (doctype, name) in state.locks and docs[doctype, name] is stored
                state.writes.append((action, name))
                if state.write_result == "missing":
                    return False
                if state.write_result == "noop":
                    return None
                if action == "delete":
                    del docs[doctype, name]
                    if state.write_result != "orphan":
                        del docs["Pick List Item", row.name]
                else:
                    stored.docstatus = stored.locations[0].docstatus = 2
                    stored.status = "Cancelled"
                    stored.modified = NEXT
                    stored_row = stored.locations[0]
                    if stored_row.serial_and_batch_bundle and state.write_result != "retained_bundle":
                        stored_row.serial_and_batch_bundle = "OTHER" if state.write_result == "swapped_bundle" else None
                    if state.write_result == "row_changed":
                        stored_row.qty += 1
                    if state.write_result == "tracking_changed":
                        stored_row.use_serial_batch_fields = 0
                if state.write_result == "error":
                    raise RuntimeError("failed after native write")

            doc.delete = lambda: write("delete")
            doc.cancel = lambda: write("cancel")
        return doc

    def get_value(doctype, name, field, *, cache, for_update):
        assert field == "name" and not cache and for_update
        return docs[doctype, name].name if (doctype, name) in docs else None

    def get_values(doctype, filters, fields, *, as_dict, cache, order_by):
        assert doctype == "Delivery Note Item" and filters == {"against_sales_invoice": "SI"}
        assert fields == ["against_sales_invoice", "si_detail"] and as_dict and not cache and order_by is None
        return state.invoice_links

    def roles(user):
        assert user == frappe.session.user
        return [*state.roles, "All"]

    def meta(doctype, *, cached=True):
        if doctype == "Item":
            assert not cached
            return SimpleNamespace(name=doctype)
        assert doctype == "Pick List"
        return SimpleNamespace(name=doctype, grants=state.cached_grants if cached else state.fresh_grants)

    def role_permissions(metadata, *, user, is_owner):
        key = (metadata.name, user, bool(is_owner))
        if key not in role_cache:
            role_cache[key] = {
                action: grant == "any" or (grant == "owner" and is_owner)
                for action, grant in metadata.grants.items()
            }
        return role_cache[key]

    def permission(doctype, *, ptype, doc, user, print_logs):
        assert doctype == doc.doctype and user == frappe.session.user and not print_logs
        if doctype == "Pick List":
            grants = role_permissions(meta(doctype), user=user, is_owner=doc.owner.lower() == user.lower())
            if not grants.get(ptype):
                return False
        if doctype == "Item" and state.item.denied:
            return False
        return ptype not in state.denied

    item.denied = False
    frappe = SimpleNamespace(
        session=SimpleNamespace(user="pha", data={}), get_roles=roles, get_doc=get_doc,
        local=SimpleNamespace(role_permissions=role_cache), get_meta=meta,
        db=SimpleNamespace(get_value=get_value, get_values=get_values, commit=lambda: pytest.fail("runtime committed")),
        permissions=SimpleNamespace(has_permission=permission, get_role_permissions=role_permissions),
    )

    def review_order_source(gateway, name, version):
        if not state.authorized or (name, version) != (request.name, request.modified):
            raise ValueError()
        return dict(request=name, version=version, company="A", item_code="MED", quantity=4, stock_uom="Box"), (
            deepcopy(request)
        ), deepcopy(state.invoice)

    def check_pick(gateway, order, actor, doc, *, for_update=False):
        if (
            doc.docstatus not in (0, 1) or doc.per_delivered != 0
            or doc.locations[0].delivered_qty != 0 or doc.locations[0].sales_order is not None
        ):
            raise ValueError()
        assert actor == frappe.session.user and doc.locations[0].custom_medication_request == order["request"]
        child = doc.locations[0]
        if child.batch_no != order.get("batch_no"):
            raise ValueError()
        if child.batch_no and (
            child.use_serial_batch_fields != 1 or bool(child.serial_and_batch_bundle) != (doc.docstatus == 1)
        ):
            raise ValueError()

    def existing_pick(gateway, order, actor, *, required=True, allow_tracked=False):
        assert required
        doc = get_doc("Pick List", state.pick.name)
        state.tracked_lookups.append(allow_tracked)
        if allow_tracked:
            order = order | {"batch_no": doc.locations[0].batch_no}
        check_pick(gateway, order, actor, doc)
        return doc

    @contextmanager
    def fresh_review(current):
        assert current is frappe and not state.fresh and state.locks
        state.on_fresh()
        state.fresh = True
        try:
            yield
        finally:
            state.fresh = False

    def linked(db, doctype, filters):
        assert db is frappe.db
        return (doctype, filters) in state.conflicts

    def check_external_links(doc):
        if state.external:
            raise ValueError()

    def verify_bundle_release(gateway, doc):
        assert gateway is state.gateway and doc.docstatus == 1
        assert doc.locations[0].serial_and_batch_bundle == state.row.serial_and_batch_bundle
        state.bundle_checks.append(("release", doc.locations[0].serial_and_batch_bundle))
        if state.bundle_link_unsafe:
            raise ValueError()

    def verify_bundle_cancelled(gateway, doc, bundle_name):
        assert gateway is state.gateway and doc.docstatus == 2
        assert doc.locations[0].serial_and_batch_bundle is None
        state.bundle_checks.append(("cancelled", bundle_name))
        if state.bundle_readback_unsafe:
            raise ValueError()

    def deny():
        raise LinkedEncounterError("denied")

    def rollback():
        state.rollbacks.append(True)
        docs.clear()
        docs.update(state.before)

    # Keep recovery's native permissions, evidence settlement and action/readback
    # logic real. Stand in for independently tested source/availability helpers.
    monkeypatch.setattr(runtime, "_pick_metas", lambda gateway: (meta("Pick List", cached=False), None))
    monkeypatch.setattr("clinic_ui.runtime.dispensing_pick._require_fields", lambda *args, **kwargs: None)
    monkeypatch.setattr(runtime, "_require_fields", lambda *args, **kwargs: None)
    monkeypatch.setattr(runtime, "review_order_source", review_order_source)
    monkeypatch.setattr(runtime, "_existing_pick", existing_pick)
    monkeypatch.setattr(runtime, "_check_pick", check_pick)
    monkeypatch.setattr(runtime, "_check_external_links", check_external_links)
    monkeypatch.setattr(runtime, "_exists", linked)
    monkeypatch.setattr(runtime, "invoice_review_transaction", fresh_review)
    monkeypatch.setattr(dispensing_bundle_recovery, "verify_bundle_release", verify_bundle_release)
    monkeypatch.setattr(dispensing_bundle_recovery, "verify_bundle_cancelled", verify_bundle_cancelled)
    state.gateway = SimpleNamespace(
        frappe=frappe, fresh_user_roles=lambda actor: state.stored_roles,
        csrf_token_valid=lambda token: token == "csrf", deny=deny, rollback=rollback,
        suppress_traceback=lambda: None, mark_no_store=lambda: None, strip_message_channels=lambda: None,
    )
    state.review = lambda: runtime.review_pick_recovery(state.gateway, "MR", VERSION)
    state.confirm = lambda preview: runtime.confirm_pick_recovery(state.gateway, {key: preview[key] for key in FIELDS})
    return state


@pytest.mark.parametrize(("status", "action"), [(0, "delete"), (1, "cancel")])
def test_recovery_specific_native_action_without_stock(recovery, status, action):
    state = recovery
    state.pick.docstatus = state.row.docstatus = status
    state.pick.status = "Open" if status else "Draft"
    # No stock access in the fixture; shared check accepts an existing direct lot.
    state.row.batch_no = "EXPIRED"
    state.item.has_batch_no = 1
    state.row.use_serial_batch_fields = 1
    if status:
        state.row.serial_and_batch_bundle = "SABB"
        # Generic checks would reject the reciprocal backlink and owning bundle.
        state.external = True
        state.conflicts.append(("Serial and Batch Bundle", {"voucher_type": "Pick List", "voucher_no": "PICK"}))
    review = state.review()
    assert {k: v for k, v in review.items() if k != "review_token"} == dict(
        request="MR", version=VERSION, item_code="MED", quantity=4, stock_uom="Box", company="A",
        warehouse="W", pick="PICK", pick_version=VERSION, batch_no="EXPIRED", action=action,
    )
    assert state.confirm(review) is None
    assert state.locks[:3] == [("Sales Invoice", "SI"), ("Medication Request", "MR"), ("Pick List", "PICK")]
    assert state.writes == [(action, "PICK")]
    assert state.tracked_lookups == [True] * 3
    if status:
        assert state.pick.docstatus == state.row.docstatus == 2
        assert state.bundle_checks == [("release", "SABB")] * 3 + [("cancelled", "SABB")]
    else:
        assert not state.bundle_checks
        assert ("Pick List", "PICK") not in state.docs and ("Pick List Item", "PICK-ROW") not in state.docs


def submitted_batch(state):
    state.pick.docstatus = state.row.docstatus = 1
    state.pick.status = "Open"
    state.item.has_batch_no = state.row.use_serial_batch_fields = 1
    state.row.batch_no = "EXPIRED"
    state.row.serial_and_batch_bundle = "SABB"


@pytest.mark.parametrize("change", ["bundle", "revision", "permission", "external", "delivery", "sre", "sle"])
def test_submitted_batch_rechecks_identity_authority_and_conflicts_before_cancel(recovery, change):
    state = recovery
    submitted_batch(state)
    review = state.review()

    def change_while_waiting():
        if change == "bundle":
            state.row.serial_and_batch_bundle = "OTHER"
        elif change == "revision":
            state.row.modified = NEXT
        elif change == "permission":
            state.denied.add("cancel")
        elif change == "external":
            state.bundle_link_unsafe = True
        elif change == "delivery":
            state.conflicts.append(("Delivery Note Item", {"si_detail": "SI-ROW"}))
        elif change == "sre":
            state.conflicts.append(("Stock Reservation Entry", {"voucher_type": "Pick List", "voucher_no": "PICK"}))
        else:
            state.conflicts.append(("Stock Ledger Entry", {"voucher_type": "Pick List", "voucher_no": "PICK"}))

    state.on_fresh = change_while_waiting
    with pytest.raises(LinkedEncounterError):
        state.confirm(review)
    assert not state.writes


@pytest.mark.parametrize("result", ["retained_bundle", "swapped_bundle", "row_changed", "tracking_changed", "unsafe"])
def test_submitted_batch_cancel_readback_requires_only_expected_changes(recovery, result):
    state = recovery
    submitted_batch(state)
    state.write_result = result
    state.bundle_readback_unsafe = result == "unsafe"
    state.before = deepcopy(state.docs)
    review = state.review()
    with pytest.raises(LinkedEncounterError, match="denied"):
        dispensing.confirm_pick_recovery(state.gateway, {key: review[key] for key in FIELDS}, "csrf")
    assert state.writes == [("cancel", "PICK")]
    assert state.rollbacks == [True]
    assert state.docs["Pick List Item", "PICK-ROW"].serial_and_batch_bundle == "SABB"


@pytest.mark.parametrize(("status", "denied"), [(0, "read"), (0, "delete"), (1, "write"), (1, "cancel")])
def test_recovery_requires_native_action_permission_at_review(recovery, status, denied):
    state = recovery
    state.pick.docstatus = state.row.docstatus = status
    state.denied.add(denied)
    with pytest.raises(LinkedEncounterError):
        state.review()


def test_draft_delete_does_not_require_cancel_or_write(recovery):
    recovery.denied.update(("cancel", "write"))
    recovery.confirm(recovery.review())


@pytest.mark.parametrize("change", ["pick", "pick_version", "action", "actor", "row", "row_version", "invoice_row"])
def test_stale_identity_never_writes(recovery, change):
    state = recovery
    review = state.review()
    if change in {"pick", "pick_version", "action"}:
        review[change] = "cancel" if change == "action" else "OTHER"
    elif change == "actor":
        state.gateway.frappe.session.user = "other"
    elif change == "row":
        state.row.name = "OTHER"
    elif change == "row_version":
        state.row.modified = NEXT
    else:
        state.invoice.items[0].modified = NEXT
    with pytest.raises(LinkedEncounterError):
        state.confirm(review)
    assert not state.writes


@pytest.mark.parametrize("revocation", ["authority", "permission", "roles"])
def test_revocation_at_write_boundary_never_writes(recovery, revocation):
    def revoke():
        if revocation == "authority":
            recovery.authorized = False
        elif revocation == "permission":
            recovery.denied.add("delete")
        else:
            recovery.stored_roles = []

    review = recovery.review()
    recovery.on_fresh = revoke
    with pytest.raises(LinkedEncounterError):
        recovery.confirm(review)
    assert not recovery.writes


@pytest.mark.parametrize(("status", "action"), [(0, "delete"), (1, "cancel")])
@pytest.mark.parametrize("owned", [False, True])
@pytest.mark.parametrize("stale_metadata", [False, True])
def test_unchanged_roles_lose_recovery_grant_while_waiting(recovery, status, action, owned, stale_metadata):
    state = recovery
    state.pick.docstatus = state.row.docstatus = status
    state.pick.status = "Open" if status else "Draft"
    if owned:
        state.pick.owner = "PHA"
        state.cached_grants[action] = state.fresh_grants[action] = "owner"
    review = state.review()

    def revoke():
        state.fresh_grants.pop(action)
        if not stale_metadata:
            state.cached_grants.pop(action)

    state.on_fresh = revoke
    with pytest.raises(LinkedEncounterError):
        state.confirm(review)
    assert not state.writes and state.roles == state.stored_roles


@pytest.mark.parametrize(("field", "value"), [
    ("has_batch_no", 1), ("has_serial_no", 1), ("has_batch_no", "0"),
    ("is_stock_item", 0), ("stock_uom", "Different"), ("denied", True),
])
def test_recovery_requires_readable_matching_item_and_verified_tracking(recovery, field, value):
    setattr(recovery.item, field, value)
    with pytest.raises(LinkedEncounterError):
        recovery.review()


def test_recovery_rechecks_tracking_after_lock(recovery):
    review = recovery.review()
    recovery.on_fresh = lambda: setattr(recovery.item, "has_batch_no", 1)
    with pytest.raises(LinkedEncounterError):
        recovery.confirm(review)
    assert not recovery.writes


@pytest.mark.parametrize(("field", "value"), [
    ("custom_medication_request", "MR"), ("against_pick_list", "PICK"), ("pick_list_item", "PICK-ROW"),
    ("si_detail", "SI-ROW"),
])
def test_delivery_race_blocks_recovery_for_each_reference(recovery, field, value):
    review = recovery.review()
    recovery.on_fresh = lambda: recovery.conflicts.append(("Delivery Note Item", {field: value}))
    with pytest.raises(LinkedEncounterError):
        recovery.confirm(review)
    assert not recovery.writes


@pytest.mark.parametrize("other_line", [None, "", "UNKNOWN", "si-other", "SI-ROW"])
def test_ambiguous_invoice_header_delivery_blocks_recovery(recovery, other_line):
    recovery.invoice.items.append(SimpleNamespace(name="SI-OTHER", reference_dt="Item", reference_dn="OTHER"))
    recovery.invoice_links.append({"against_sales_invoice": "SI", "si_detail": other_line})
    with pytest.raises(LinkedEncounterError):
        recovery.review()


def test_exact_unrelated_invoice_line_delivery_does_not_block_recovery(recovery):
    recovery.invoice.items.append(SimpleNamespace(name="SI-OTHER", reference_dt="Item", reference_dn="OTHER"))
    recovery.invoice_links.append({"against_sales_invoice": "SI", "si_detail": "SI-OTHER"})
    recovery.confirm(recovery.review())
    assert recovery.writes == [("delete", "PICK")]


@pytest.mark.parametrize(("doctype", "filters"), [
    ("Stock Reservation Entry", {"from_voucher_type": "Pick List", "from_voucher_no": "PICK"}),
    ("Stock Reservation Entry", {"voucher_type": "Pick List", "voucher_detail_no": "PICK-ROW"}),
    ("Stock Ledger Entry", {"voucher_type": "Pick List", "voucher_detail_no": "PICK-ROW"}),
    ("Serial and Batch Bundle", {"voucher_type": "Pick List", "voucher_no": "PICK"}),
])
def test_native_side_effect_conflicts_block_recovery(recovery, doctype, filters):
    recovery.conflicts.append((doctype, filters))
    with pytest.raises(LinkedEncounterError):
        recovery.review()


@pytest.mark.parametrize(("target", "field", "value"), [
    ("pick", "per_delivered", 10), ("row", "delivered_qty", 4),
    ("row", "sales_order", "SO"), ("row", "serial_and_batch_bundle", "SABB"),
    ("pick", "material_request", "STOCK-REQUEST"),
])
def test_unsafe_existing_pick_blocks_recovery(recovery, target, field, value):
    setattr(getattr(recovery, target), field, value)
    with pytest.raises(LinkedEncounterError):
        recovery.review()


def test_billed_sales_order_link_blocks_recovery(recovery):
    recovery.invoice.items[0].so_detail = "SO-ROW"
    with pytest.raises(LinkedEncounterError):
        recovery.review()


def test_unrelated_external_link_blocks_recovery(recovery):
    recovery.external = True
    with pytest.raises(LinkedEncounterError):
        recovery.review()


def test_replacement_never_deleted(recovery):
    state = recovery
    review = state.review()
    replacement = deepcopy(state.pick)
    replacement.name, replacement.modified = "NEW", NEXT
    state.docs["Pick List", "NEW"] = state.pick = replacement
    with pytest.raises(LinkedEncounterError):
        state.confirm(review)
    assert not state.writes and ("Pick List", "NEW") in state.docs


def test_same_name_replacement_child_at_lock_never_deleted(recovery):
    state = recovery
    review = state.review()

    def replace_child():
        state.row.name = "REPLACEMENT-ROW"
        state.docs["Pick List Item", state.row.name] = state.docs.pop(("Pick List Item", "PICK-ROW"))

    state.on_pick_lock = replace_child
    with pytest.raises(LinkedEncounterError):
        state.confirm(review)
    assert not state.writes and ("Pick List Item", "REPLACEMENT-ROW") in state.docs


@pytest.mark.parametrize(("status", "action"), [(0, "delete"), (1, "cancel")])
def test_endpoint_projects_review_and_acknowledges_exact_confirmation(recovery, status, action):
    state = recovery
    state.pick.docstatus = state.row.docstatus = status
    state.pick.status = "Open" if status else "Draft"
    review = dispensing.review_pick_recovery(state.gateway, {"request": "MR", "version": VERSION}, "csrf")
    assert {key: value for key, value in review.items() if key != "review_token"} == dict(
        request="MR", version=VERSION, item_code="MED", quantity=4, stock_uom="Box", company="A",
        warehouse="W", pick="PICK", pick_version=VERSION, batch_no=None, action=action,
    )
    with pytest.raises(LinkedEncounterError, match="denied"):
        dispensing.confirm_pick_recovery(state.gateway, review, "csrf")
    assert not state.writes and not state.rollbacks
    assert dispensing.confirm_pick_recovery(
        state.gateway, {key: review[key] for key in FIELDS}, "csrf",
    ) == {"request": "MR", "version": VERSION, "action": action, "status": "acknowledged"}
    assert state.writes == [(action, "PICK")] and not state.rollbacks


@pytest.mark.parametrize("result", ["missing", "orphan", "error"])
def test_endpoint_rolls_back_uncertain_draft_delete(recovery, result):
    state = recovery
    state.write_result = result
    state.before = deepcopy(state.docs)
    review = dispensing.review_pick_recovery(state.gateway, {"request": "MR", "version": VERSION}, "csrf")
    with pytest.raises(LinkedEncounterError, match="denied"):
        dispensing.confirm_pick_recovery(state.gateway, {key: review[key] for key in FIELDS}, "csrf")
    assert state.writes == [("delete", "PICK")]
    assert state.rollbacks == [True]
    assert state.docs["Pick List", "PICK"].docstatus == 0
    assert state.docs["Pick List Item", "PICK-ROW"].docstatus == 0


def test_endpoint_requires_persisted_cancellation_and_rolls_back(recovery):
    state = recovery
    state.pick.docstatus = state.row.docstatus = 1
    state.write_result = "noop"
    state.before = deepcopy(state.docs)
    review = dispensing.review_pick_recovery(state.gateway, {"request": "MR", "version": VERSION}, "csrf")
    with pytest.raises(LinkedEncounterError, match="denied"):
        dispensing.confirm_pick_recovery(state.gateway, {key: review[key] for key in FIELDS}, "csrf")
    assert state.writes == [("cancel", "PICK")]
    assert state.rollbacks == [True]
    assert state.docs["Pick List", "PICK"].docstatus == 1
