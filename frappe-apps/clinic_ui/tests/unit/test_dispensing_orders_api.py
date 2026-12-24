import importlib
import json
import sys
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

import pytest

from clinic_ui.runtime.frappe_gateway import Gateway


ORDER = {
    "request": "MR-A", "version": "2026-12-20 12:00:00.000000",
    "company": "COMP-A", "medication": "MED-A", "item_code": "ITEM-A",
}
IDENTITY = {key: ORDER[key] for key in ("request", "version")}
DETAIL = {
    **ORDER, "patient": "PAT-A", "patient_name": "Test Display Name", "quantity": 2,
    "dosage": "DOS-A", "dosage_form": "FORM-A", "period": "PERIOD-A",
    "comment": None, "stock_uom": "Pack",
}
PREPARATION = {
    **IDENTITY, "company": "COMP-A", "item_code": "ITEM-A", "quantity": 2, "stock_uom": "Pack",
    "state": "unpicked", "balances": [{"warehouse": "WH-A", "actual_qty": 1.5}],
}
LOT_PREVIEW = {
    "batch_no": "LOT-A", "expiry_date": "2028-02-29",
    "available_qty": 2.25, "outstanding_qty": 4, "pickable_qty": 0,
}
SELECTED_LOT = {key: LOT_PREVIEW[key] for key in ("batch_no", "expiry_date")}
PICK_REVIEW = {**IDENTITY, "warehouse": "WH-A"}
PICK_CONFIRM = {**PICK_REVIEW, "action": "create", "review_token": "a" * 64}
PICK = {
    **PICK_REVIEW, "company": "COMP-A", "item_code": "ITEM-A", "quantity": 2, "stock_uom": "Pack",
    "state": "unpicked", "pick": None, "pick_version": None, "review_token": "a" * 64,
}
RECOVERY_CONFIRM = {
    **IDENTITY, "pick": "PICK-A", "pick_version": "pick-revision",
    "action": "delete", "review_token": "b" * 64,
}
RECOVERY = {
    **RECOVERY_CONFIRM, "company": "COMP-A", "item_code": "ITEM-A", "quantity": 2, "stock_uom": "Pack",
    "warehouse": "WH-A", "batch_no": None,
}
RECOVERY_METHODS = ["review_pick_recovery", "confirm_pick_recovery"]
PRIVATE = "synthetic private native detail"


@pytest.fixture
def rpc(monkeypatch):
    local = SimpleNamespace(
        response={}, response_headers={}, message_log=[],
        flags=SimpleNamespace(disable_traceback=False, error_message=None),
    )
    session = SimpleNamespace(user="pha@example.test", sid="test-session", data={"csrf_token": "same-session"})
    frappe = SimpleNamespace(
        whitelist=lambda **options: lambda fn: fn, session=session,
        local=local, PermissionError=PermissionError,
    )
    with patch.dict(sys.modules, {"frappe": frappe}):
        sys.modules.pop("clinic_ui.api.patients", None)
        sys.modules.pop("clinic_ui.api.dispensing", None)
        api = importlib.import_module("clinic_ui.api.dispensing")
    monkeypatch.setattr(api, "Gateway", lambda: Gateway(frappe))
    state = SimpleNamespace(
        calls=[], failure=None, local=local, session=session,
        page={"items": [{**DETAIL, "marker": PRIVATE}], "has_more": True,
              "manual_review": False, "shares": [PRIVATE]},
        detail={**DETAIL, "contact": PRIVATE, "dob": PRIVATE, "notes": PRIVATE, "clinician": PRIVATE,
                "recipient": PRIVATE, "versions": [PRIVATE], "marker": PRIVATE},
        preparation=PREPARATION.copy(),
        pick=PICK.copy(), recovery=RECOVERY.copy(), write_result=None, rollback_failure=None, rollbacks=[],
    )

    def native_call(*args):
        assert local.response_headers["Cache-Control"] == "no-store"
        assert local.flags.disable_traceback
        state.calls.append(args)
        local.message_log.append(PRIVATE)
        local.flags.error_message = PRIVATE
        local.response.update(_server_messages=PRIVATE, errors=[PRIVATE])
        if state.failure:
            raise state.failure

    def orders(gateway, offset):
        native_call("orders", offset)
        return state.page

    def review(gateway, request_name, version):
        native_call("review", request_name, version)
        return state.detail

    def review_preparation(gateway, request_name, version):
        native_call("preparation", request_name, version)
        assert gateway.frappe.session is session
        return state.preparation

    module = ModuleType("clinic_ui.runtime.dispensing_orders")
    module.authorized_orders = orders
    module.review_order = review
    state.encounter = SimpleNamespace(order_group="ENC-private")
    module.review_order_source = lambda *args: (review(*args), state.encounter, None)
    monkeypatch.setitem(sys.modules, module.__name__, module)

    module = ModuleType("clinic_ui.runtime.dispensing_preparation")
    module.review_preparation = review_preparation
    monkeypatch.setitem(sys.modules, module.__name__, module)

    def review_pick(gateway, request_name, version, warehouse, *batch_args):
        assert gateway.frappe.session is session
        native_call("pick-review", request_name, version, warehouse, *batch_args)
        return state.pick

    def confirm_pick(gateway, expected):
        assert gateway.frappe.session is session
        native_call("pick-confirm", expected.copy())
        expected["version"] = PRIVATE
        return state.write_result

    def rollback():
        state.rollbacks.append(len(state.calls))
        if state.rollback_failure:
            raise state.rollback_failure

    frappe.db = SimpleNamespace(rollback=rollback)
    module = ModuleType("clinic_ui.runtime.dispensing_pick")
    module.review_pick = review_pick
    module.confirm_pick = confirm_pick
    monkeypatch.setitem(sys.modules, module.__name__, module)

    def review_pick_recovery(gateway, request_name, version):
        assert gateway.frappe.session is session
        native_call("recovery-review", request_name, version)
        return state.recovery

    def confirm_pick_recovery(gateway, expected):
        assert gateway.frappe.session is session
        native_call("recovery-confirm", expected.copy())
        expected["version"] = PRIVATE
        return state.write_result

    module = ModuleType("clinic_ui.runtime.dispensing_pick_recovery")
    module.review_pick_recovery = review_pick_recovery
    module.confirm_pick_recovery = confirm_pick_recovery
    monkeypatch.setitem(sys.modules, module.__name__, module)

    def invoke(rpc_method, body=None, *, raw=None, dispatched=None, csrf="same-session", **request):
        if body is None:
            body = {
                "authorized_orders": {"offset": 20}, "review_pick": PICK_REVIEW, "confirm_pick": PICK_CONFIRM,
                "confirm_pick_recovery": RECOVERY_CONFIRM,
            }.get(rpc_method, IDENTITY)
        data = json.dumps(body).encode() if raw is None else raw
        frappe.request = SimpleNamespace(
            **{"method": "POST", "args": {}, "form": {}, "is_json": True, **request},
            get_data=lambda: data,
        )
        frappe.get_request_header = lambda name: csrf if name == "X-Frappe-CSRF-Token" else None
        return getattr(api, rpc_method)(**(body if dispatched is None else dispatched))

    state.invoke = invoke
    return state


def assert_clean(rpc):
    assert rpc.local.response_headers["Cache-Control"] == "no-store"
    assert rpc.local.flags.disable_traceback
    assert rpc.local.flags.error_message is None
    assert rpc.local.message_log == []
    assert rpc.local.response == {}


def test_orders_preserves_page_evidence_and_excludes_all_detail_fields(rpc):
    form = {"cmd": "clinic_ui.api.dispensing.authorized_orders", "offset": 20}
    assert rpc.invoke("authorized_orders", dispatched=form) == {
        "items": [ORDER], "has_more": True, "manual_review": False,
    }
    assert rpc.calls == [("orders", 20)]
    assert_clean(rpc)


def test_empty_but_unresolved_page_preserves_pagination_and_manual_review(rpc):
    rpc.page.update(items=[], manual_review=True)
    assert rpc.invoke("authorized_orders", {"offset": 0}) == {
        "items": [], "has_more": True, "manual_review": True,
    }
    assert rpc.calls == [("orders", 0)]
    assert_clean(rpc)


@pytest.mark.parametrize("comment", [None, "Known <literal> text\nSecond line"])
def test_review_projections_include_only_explicit_detail_fields(rpc, comment):
    rpc.detail["comment"] = comment
    detail = rpc.invoke("review_order")
    group = detail.pop("visit_group")
    assert len(group) == 64 and group == bytes.fromhex(group).hex()
    assert detail == {**DETAIL, "comment": comment}
    assert rpc.calls == [("review", "MR-A", ORDER["version"])]
    assert_clean(rpc)


def test_group_discriminator_is_scoped_to_encounter_and_session(rpc):
    first = rpc.invoke("review_order")["visit_group"]
    assert rpc.invoke("review_order")["visit_group"] == first
    rpc.encounter.order_group = "ENC-other"
    assert rpc.invoke("review_order")["visit_group"] != first
    rpc.encounter.order_group = "ENC-private"
    rpc.session.sid = "another-session"
    assert rpc.invoke("review_order")["visit_group"] != first


@pytest.mark.parametrize(("state", "balances"), [
    ("unpicked", [{"warehouse": "WH-A", "actual_qty": 1.5}, {"warehouse": "WH-B", "actual_qty": 2}]),
    ("unpicked", [{"warehouse": f"WH-{i}", "actual_qty": 1} for i in range(20)]),
    ("unpicked", []), ("draft", []), ("submitted", []), ("manual_review", []),
    ("unpicked", [
        {"warehouse": "WH-A", "actual_qty": 1.5, "lots": None},
        {"warehouse": "WH-B", "actual_qty": 1.5, "lots": []},
        {"warehouse": "WH-C", "actual_qty": 1.5, "lots": [
            {**LOT_PREVIEW, "batch_no": f"LOT-{i}"} for i in range(25)
        ]},
        {"warehouse": "WH-D", "actual_qty": 2, "lots": [
            {**LOT_PREVIEW, "batch_no": "LOT-0", "expiry_date": None, "available_qty": 0},
        ]},
    ]),
])
def test_preparation_returns_exact_review_without_private_native_messages(rpc, state, balances):
    rpc.preparation.update(state=state, balances=balances)
    form = {"cmd": "clinic_ui.api.dispensing.review_preparation", **IDENTITY}
    assert rpc.invoke("review_preparation", dispatched=form) == {
        "request": "MR-A", "version": "2026-12-20 12:00:00.000000",
        "company": "COMP-A", "item_code": "ITEM-A", "quantity": 2, "stock_uom": "Pack",
        "state": state, "balances": balances,
    }
    assert rpc.calls == [("preparation", "MR-A", ORDER["version"])]
    assert_clean(rpc)


@pytest.mark.parametrize(("state", "expiry"), [("draft", "2028-02-29"), ("submitted", None)])
def test_preparation_returns_selected_lot_only_for_existing_pick(rpc, state, expiry):
    rpc.preparation.update(SELECTED_LOT, state=state, balances=[], expiry_date=expiry)
    assert rpc.invoke("review_preparation") == rpc.preparation
    assert rpc.calls == [("preparation", "MR-A", ORDER["version"])]
    assert_clean(rpc)


@pytest.mark.parametrize(("state", "lot"), [
    ("unpicked", SELECTED_LOT), ("manual_review", SELECTED_LOT),
    ("draft", {"batch_no": "LOT-A"}), ("submitted", {"expiry_date": None}),
    ("draft", {**SELECTED_LOT, "batch_no": None}),
    ("draft", {**SELECTED_LOT, "expiry_date": "2027-02-29"}),
    ("submitted", {**SELECTED_LOT, "expiry_date": "20280229"}),
    ("submitted", {**SELECTED_LOT, "patient": PRIVATE}),
])
def test_preparation_rejects_unexpected_selected_lot_evidence(rpc, state, lot):
    rpc.preparation.update(lot, state=state, balances=[])
    with pytest.raises(PermissionError, match="^Not permitted$"):
        rpc.invoke("review_preparation")
    assert rpc.calls == [("preparation", "MR-A", ORDER["version"])]
    assert_clean(rpc)


@pytest.mark.parametrize("lots", [
    {}, True, [None], [LOT_PREVIEW, LOT_PREVIEW],
    [{**LOT_PREVIEW, "patient": PRIVATE}], [{**LOT_PREVIEW, "batch_no": " LOT-A"}],
    [{key: value for key, value in LOT_PREVIEW.items() if key != "expiry_date"}],
    [{**LOT_PREVIEW, "expiry_date": "2027-02-29"}], [{**LOT_PREVIEW, "expiry_date": "20280229"}],
    [{**LOT_PREVIEW, "expiry_date": "2028-02-29T00:00:00"}],
    [{**LOT_PREVIEW, "expiry_date": "0000-01-01"}],
    [{**LOT_PREVIEW, "available_qty": True}], [{**LOT_PREVIEW, "outstanding_qty": float("inf")}],
    [{**LOT_PREVIEW, "outstanding_qty": -1}], [{**LOT_PREVIEW, "pickable_qty": float("nan")}],
    [{**LOT_PREVIEW, "pickable_qty": "1"}],
    [{**LOT_PREVIEW, "available_qty": 0.5, "pickable_qty": 1}],
    [{**LOT_PREVIEW, "pickable_qty": 2}],
])
def test_preparation_rejects_malformed_lots(rpc, lots):
    rpc.preparation["balances"] = [{"warehouse": "WH-A", "actual_qty": 1.5, "lots": lots}]
    with pytest.raises(PermissionError, match="^Not permitted$") as denied:
        rpc.invoke("review_preparation")
    assert denied.value.__context__ is None
    assert rpc.calls == [("preparation", "MR-A", ORDER["version"])]
    assert_clean(rpc)


@pytest.mark.parametrize(("available", "outstanding", "pickable", "allowed"), [
    (2, 4, 1, False),
    (2, 2, 5e-324, False),
    (2, 4, 5e-324, False),
    (4, 3, 2, False),
    (0.3, 0.2, 0.10000000000000002, False),
    (1, 5e-324, 1, False),
    (2, 4, 0, True),
    (2, 2, 0, True),
    (4, 3, 1, True),
    (0.3, 0.2, 0.1, True),
    (3e-10, 2e-10, 1e-10, True),
])
def test_preparation_caps_pickable_at_decimal_remainder(rpc, available, outstanding, pickable, allowed):
    rpc.preparation["balances"] = [{"warehouse": "WH-A", "actual_qty": 5, "lots": [{
        **LOT_PREVIEW, "available_qty": available, "outstanding_qty": outstanding, "pickable_qty": pickable,
    }]}]
    if allowed:
        assert rpc.invoke("review_preparation") == rpc.preparation
    else:
        with pytest.raises(PermissionError, match="^Not permitted$"):
            rpc.invoke("review_preparation")
    assert_clean(rpc)


def test_preparation_rejects_mixed_tracked_and_untracked_balances(rpc):
    rpc.preparation["balances"] = [
        {"warehouse": "WH-A", "actual_qty": 1.5, "lots": None},
        {"warehouse": "WH-B", "actual_qty": 1.5},
    ]
    with pytest.raises(PermissionError, match="^Not permitted$"):
        rpc.invoke("review_preparation")
    assert rpc.calls == [("preparation", "MR-A", ORDER["version"])]
    assert_clean(rpc)


@pytest.mark.parametrize("preparation", [
    None, {}, {**PREPARATION, "patient": PRIVATE},
    {**PREPARATION, "request": "MR-B"}, {**PREPARATION, "version": "wrong-version"},
    {**PREPARATION, "company": ""}, {**PREPARATION, "item_code": {}},
    {**PREPARATION, "quantity": True}, {**PREPARATION, "quantity": 0},
    {**PREPARATION, "stock_uom": " Pack"}, {**PREPARATION, "state": "available"},
    {**PREPARATION, "state": "draft"}, {**PREPARATION, "state": "submitted"},
    {**PREPARATION, "state": "manual_review"}, {**PREPARATION, "balances": {}},
    {**PREPARATION, "balances": [{"warehouse": f"WH-{i}", "actual_qty": 1} for i in range(21)]},
    {**PREPARATION, "balances": PREPARATION["balances"] * 2},
    {**PREPARATION, "balances": [{"warehouse": "WH-A", "actual_qty": 1, "note": PRIVATE}]},
    {**PREPARATION, "balances": [{"warehouse": "", "actual_qty": 1}]},
    {**PREPARATION, "balances": [{"warehouse": "WH-A"}]},
])
def test_malformed_preparation_denies_without_leaking_native_data(rpc, preparation):
    rpc.preparation = preparation
    with pytest.raises(PermissionError, match="^Not permitted$") as denied:
        rpc.invoke("review_preparation")
    assert denied.value.__context__ is None
    assert rpc.calls == [("preparation", "MR-A", ORDER["version"])]
    assert_clean(rpc)


@pytest.mark.parametrize("actual_qty", [float("nan"), float("inf"), -float("inf"), 0, -1, True, "1"])
def test_invalid_actual_quantity_denies_without_leaking_native_data(rpc, actual_qty):
    rpc.preparation["balances"] = [{"warehouse": "WH-A", "actual_qty": actual_qty}]
    with pytest.raises(PermissionError, match="^Not permitted$") as denied:
        rpc.invoke("review_preparation")
    assert denied.value.__context__ is None
    assert rpc.calls == [("preparation", "MR-A", ORDER["version"])]
    assert_clean(rpc)


@pytest.mark.parametrize("page", [
    None, {}, {"items": {}, "has_more": False, "manual_review": False},
    {"items": [{}], "has_more": False, "manual_review": False},
    {"items": [{**ORDER, "company": ""}], "has_more": False, "manual_review": False},
    {"items": [ORDER, ORDER], "has_more": False, "manual_review": False},
    {"items": [{**ORDER, "request": f"MR-{i}"} for i in range(21)],
     "has_more": False, "manual_review": False},
    {"items": [], "has_more": 0, "manual_review": False},
    {"items": [], "has_more": False, "manual_review": "false"},
])
def test_malformed_runtime_page_is_not_an_empty_queue(rpc, page):
    rpc.page = page
    with pytest.raises(PermissionError, match="^Not permitted$") as denied:
        rpc.invoke("authorized_orders")
    assert denied.value.__context__ is None
    assert rpc.calls == [("orders", 20)]
    assert_clean(rpc)


@pytest.mark.parametrize(("field", "value"), [
    ("request", "mr-a"), ("version", "2026-12-21 00:00:00"), ("patient", None),
    ("patient_name", ""), ("quantity", True), ("quantity", 0), ("dosage", " "),
    ("dosage_form", {}), ("period", []), ("stock_uom", " Pack"), ("comment", {}),
])
def test_malformed_or_mismatched_runtime_detail_never_returns_patient_fields(rpc, field, value):
    rpc.detail[field] = value
    with pytest.raises(PermissionError, match="^Not permitted$") as denied:
        rpc.invoke("review_order")
    assert denied.value.__context__ is None
    assert rpc.calls == [("review", "MR-A", ORDER["version"])]
    assert_clean(rpc)


@pytest.mark.parametrize("rpc_method", [
    "authorized_orders", "review_order", "review_preparation", "review_pick", "confirm_pick", *RECOVERY_METHODS,
])
@pytest.mark.parametrize("failure_type", [RuntimeError, PermissionError])
def test_runtime_denial_or_uncertainty_has_no_private_native_message(rpc, rpc_method, failure_type):
    rpc.failure = failure_type(PRIVATE)
    with pytest.raises(PermissionError, match="^Not permitted$") as denied:
        rpc.invoke(rpc_method)
    assert denied.value.__context__ is None
    assert len(rpc.calls) == 1
    assert rpc.rollbacks == ([1] if rpc_method in ("confirm_pick", "confirm_pick_recovery") else [])
    assert_clean(rpc)


@pytest.mark.parametrize("rpc_method", [
    "authorized_orders", "review_order", "review_preparation", "review_pick", "confirm_pick", *RECOVERY_METHODS,
])
@pytest.mark.parametrize("transport", [
    {"method": "GET"}, {"args": {"offset": 0}}, {"form": {"offset": 0}}, {"is_json": False},
    {"dispatched": {"offset": 0}}, {"csrf": None}, {"csrf": "wrong-session"}, {"raw": b"["},
])
def test_transport_and_csrf_refuse_before_runtime(rpc, rpc_method, transport):
    with pytest.raises(PermissionError, match="^Not permitted$"):
        rpc.invoke(rpc_method, **transport)
    assert rpc.calls == []
    assert rpc.rollbacks == []
    assert_clean(rpc)


@pytest.mark.parametrize("rpc_method", [
    "authorized_orders", "review_order", "review_preparation", "review_pick", "confirm_pick", *RECOVERY_METHODS,
])
def test_impersonation_refused_before_runtime(rpc, rpc_method):
    rpc.session.data["impersonated_by"] = "operator@example.test"
    with pytest.raises(PermissionError, match="^Not permitted$"):
        rpc.invoke(rpc_method)
    assert rpc.calls == []
    assert rpc.rollbacks == []
    assert_clean(rpc)


@pytest.mark.parametrize(("rpc_method", "body"), [
    ("authorized_orders", {}), ("authorized_orders", {"offset": -1}),
    ("authorized_orders", {"offset": True}), ("authorized_orders", {"offset": 1.5}),
    ("authorized_orders", {"offset": "20"}), ("authorized_orders", {"offset": 20, "user": "pha@example.test"}),
    ("authorized_orders", {"offset": 20, "cmd": "clinic_ui.api.dispensing.authorized_orders"}),
    ("review_order", {"request": "MR-A"}), ("review_order", {**IDENTITY, "request": " MR-A"}),
    ("review_order", {**IDENTITY, "version": None}), ("review_order", {**IDENTITY, "patient": "PAT-A"}),
    ("review_order", {**IDENTITY, "user": "pha@example.test"}),
    ("review_preparation", {"request": "MR-A"}), ("review_preparation", {**IDENTITY, "request": " MR-A"}),
    ("review_preparation", {**IDENTITY, "version": None}), ("review_preparation", {**IDENTITY, "patient": "PAT-A"}),
    ("review_preparation", {**IDENTITY, "user": "pha@example.test"}),
    ("review_preparation", {**IDENTITY, "cmd": "clinic_ui.api.dispensing.review_preparation"}),
    ("review_pick", IDENTITY),
    ("review_pick", {**PICK_REVIEW, "patient": PRIVATE}),
    ("review_pick", {**PICK_REVIEW, "cmd": "clinic_ui.api.dispensing.review_pick"}),
    ("review_pick", {**PICK_REVIEW, "request": " MR-A"}),
    ("review_pick", {**PICK_REVIEW, "version": None}),
    ("review_pick", {**PICK_REVIEW, "warehouse": "WH-A "}),
    ("review_pick", {**PICK_REVIEW, "warehouse": []}),
    ("review_pick", {**PICK_REVIEW, "batch_no": ""}),
    ("review_pick", {**PICK_REVIEW, "batch_no": None}),
    ("review_pick", {**PICK_REVIEW, **SELECTED_LOT}),
    ("confirm_pick", {**PICK_REVIEW, "action": "create"}),
    ("confirm_pick", {**PICK_CONFIRM, "pick": "PICK-A"}),
    ("confirm_pick", {**PICK_CONFIRM, "price": 1}),
    ("confirm_pick", {**PICK_CONFIRM, "user": "pha@example.test"}),
    ("confirm_pick", {**PICK_CONFIRM, "request": " MR-A"}),
    ("confirm_pick", {**PICK_CONFIRM, "version": None}),
    ("confirm_pick", {**PICK_CONFIRM, "warehouse": None}),
    ("confirm_pick", {**PICK_CONFIRM, "warehouse": " WH-A"}),
    ("confirm_pick", {**PICK_CONFIRM, "batch_no": None}),
    ("confirm_pick", {**PICK_CONFIRM, "batch_no": " LOT-A"}),
    ("confirm_pick", {**PICK_CONFIRM, **SELECTED_LOT}),
    ("confirm_pick", {**PICK_CONFIRM, "action": "Create"}),
    ("confirm_pick", {**PICK_CONFIRM, "review_token": "A" * 64}),
    ("confirm_pick", {**PICK_CONFIRM, "review_token": "a" * 63}),
    ("review_pick_recovery", {"request": "MR-A"}),
    ("review_pick_recovery", {**IDENTITY, "request": " MR-A"}),
    ("review_pick_recovery", {**IDENTITY, "version": None}),
    ("review_pick_recovery", {**IDENTITY, "user": "pha@example.test"}),
    ("review_pick_recovery", {**IDENTITY, "pick": "PICK-A"}),
    ("confirm_pick_recovery", IDENTITY),
    ("confirm_pick_recovery", {**RECOVERY_CONFIRM, "pick": ""}),
    ("confirm_pick_recovery", {**RECOVERY_CONFIRM, "pick_version": None}),
    ("confirm_pick_recovery", {**RECOVERY_CONFIRM, "action": "submit"}),
    ("confirm_pick_recovery", {**RECOVERY_CONFIRM, "review_token": "B" * 64}),
    ("confirm_pick_recovery", {**RECOVERY_CONFIRM, "batch_no": "LOT-A"}),
    ("confirm_pick_recovery", {**RECOVERY_CONFIRM, "audit_user": "operator@example.test"}),
    ("confirm_pick_recovery", {"selections": [RECOVERY_CONFIRM]}),
])
def test_invalid_input_and_client_selected_authority_refused(rpc, rpc_method, body):
    with pytest.raises(PermissionError, match="^Not permitted$"):
        rpc.invoke(rpc_method, body)
    assert rpc.calls == []
    assert rpc.rollbacks == []
    assert_clean(rpc)


@pytest.mark.parametrize(("rpc_method", "raw"), [
    ("authorized_orders", b'{"offset":0,"offset":20}'),
    ("review_order", b'{"request":"MR-B","request":"MR-A","version":"2026-12-20 12:00:00.000000"}'),
    ("review_preparation", b'{"request":"MR-B","request":"MR-A","version":"2026-12-20 12:00:00.000000"}'),
    ("review_pick", ('{"warehouse":"WH-B",' + json.dumps(PICK_REVIEW)[1:]).encode()),
    ("confirm_pick", ('{"action":"submit",' + json.dumps(PICK_CONFIRM)[1:]).encode()),
    ("review_pick_recovery", ('{"request":"MR-B",' + json.dumps(IDENTITY)[1:]).encode()),
    ("confirm_pick_recovery", ('{"action":"cancel",' + json.dumps(RECOVERY_CONFIRM)[1:]).encode()),
])
def test_duplicate_json_members_are_not_dispatched(rpc, rpc_method, raw):
    with pytest.raises(PermissionError, match="^Not permitted$"):
        rpc.invoke(rpc_method, raw=raw)
    assert rpc.calls == []
    assert rpc.rollbacks == []
    assert_clean(rpc)


@pytest.mark.parametrize(("warehouse", "existing"), [
    ("WH-A", {}),
    (None, {"state": "draft", "pick": "PICK-A", "pick_version": "draft-version"}),
    (None, {"state": "submitted", "pick": "PICK-A", "pick_version": "submitted-version", "review_token": None}),
])
def test_pick_review_returns_exact_evidence(rpc, warehouse, existing):
    body = {**IDENTITY, "warehouse": warehouse}
    rpc.pick.update(existing)
    form = {"cmd": "clinic_ui.api.dispensing.review_pick", **body}
    assert rpc.invoke("review_pick", body, dispatched=form) == {**PICK, **existing}
    assert rpc.calls == [("pick-review", "MR-A", ORDER["version"], warehouse)]
    assert rpc.rollbacks == []
    assert_clean(rpc)


@pytest.mark.parametrize(("warehouse", "existing", "expiry"), [
    ("WH-A", {}, "2028-02-29"),
    (None, {"state": "draft", "pick": "PICK-A", "pick_version": "draft-version"}, None),
    (None, {"state": "submitted", "pick": "PICK-A", "pick_version": "v", "review_token": None}, None),
])
def test_pick_review_passes_exact_selected_lot_to_native(rpc, warehouse, existing, expiry):
    body = {**IDENTITY, "warehouse": warehouse, "batch_no": "LOT-A"}
    rpc.pick.update(existing, batch_no="LOT-A", expiry_date=expiry)
    assert rpc.invoke("review_pick", body) == rpc.pick
    assert rpc.calls == [("pick-review", "MR-A", ORDER["version"], warehouse, "LOT-A")]
    assert_clean(rpc)


@pytest.mark.parametrize("lot", [
    {}, {"batch_no": "LOT-A"}, {"expiry_date": None},
    {**SELECTED_LOT, "batch_no": "lot-a"}, {**SELECTED_LOT, "expiry_date": "2027-02-29"},
    {**SELECTED_LOT, "expiry_date": False}, {**SELECTED_LOT, "patient": PRIVATE},
])
def test_pick_review_rejects_missing_substituted_or_malformed_selected_lot(rpc, lot):
    rpc.pick.update(lot)
    with pytest.raises(PermissionError, match="^Not permitted$"):
        rpc.invoke("review_pick", {**PICK_REVIEW, "batch_no": "LOT-A"})
    assert rpc.calls == [("pick-review", "MR-A", ORDER["version"], "WH-A", "LOT-A")]
    assert_clean(rpc)


@pytest.mark.parametrize(("warehouse", "preview"), [
    ("WH-A", None), ("WH-A", {}), ("WH-A", {**PICK, "patient": PRIVATE}),
    ("WH-A", {**PICK, **SELECTED_LOT}),
    ("WH-A", {**PICK, "request": "mr-a"}), ("WH-A", {**PICK, "version": "stale"}),
    ("WH-A", {**PICK, "warehouse": "WH-B"}), ("WH-A", {**PICK, "warehouse": None}),
    ("WH-A", {**PICK, "company": ""}), ("WH-A", {**PICK, "item_code": {}}),
    ("WH-A", {**PICK, "stock_uom": " Pack"}), ("WH-A", {**PICK, "quantity": True}),
    ("WH-A", {**PICK, "quantity": 0}), ("WH-A", {**PICK, "quantity": 2.0}),
    ("WH-A", {**PICK, "state": "manual_review"}), ("WH-A", {**PICK, "pick": "PICK-A"}),
    ("WH-A", {**PICK, "pick_version": "unexpected"}), ("WH-A", {**PICK, "review_token": None}),
    (None, PICK),
    ("WH-A", {**PICK, "state": "draft", "pick": "PICK-A", "pick_version": "draft-version"}),
    (None, {**PICK, "state": "draft", "pick": "", "pick_version": "draft-version"}),
    (None, {**PICK, "state": "draft", "pick": "PICK-A", "pick_version": None}),
    (None, {**PICK, "state": "draft", "pick": "PICK-A", "pick_version": "v", "review_token": "A" * 64}),
    (None, {**PICK, "state": "submitted", "pick": "PICK-A", "pick_version": "v"}),
    (None, {**PICK, "state": "submitted", "pick": "PICK-A", "pick_version": " v", "review_token": None}),
])
def test_pick_review_denies_malformed_or_mismatched_runtime_evidence(rpc, warehouse, preview):
    rpc.pick = preview
    with pytest.raises(PermissionError, match="^Not permitted$") as denied:
        rpc.invoke("review_pick", {**IDENTITY, "warehouse": warehouse})
    assert denied.value.__context__ is None
    assert rpc.calls == [("pick-review", "MR-A", ORDER["version"], warehouse)]
    assert rpc.rollbacks == []
    assert_clean(rpc)


@pytest.mark.parametrize("action", ["create", "submit"])
@pytest.mark.parametrize("lot", [{}, {"batch_no": "LOT-A"}])
def test_pick_confirmation_acknowledges_without_echoing_native_data_or_token(rpc, action, lot):
    body = {**PICK_CONFIRM, **lot, "action": action}
    form = {"cmd": "clinic_ui.api.dispensing.confirm_pick", **body}
    assert rpc.invoke("confirm_pick", body, dispatched=form) == {
        **IDENTITY, "action": action, "status": "acknowledged",
    }
    assert rpc.calls == [("pick-confirm", body)]
    assert rpc.rollbacks == []
    assert_clean(rpc)


@pytest.mark.parametrize("lot", [{}, {"batch_no": "LOT-A"}])
def test_group_pick_confirm_is_one_native_transaction(rpc, lot):
    body = {"selections": [PICK_CONFIRM, {**PICK_CONFIRM, **lot, "request": "MR-C", "review_token": "b" * 64}]}
    assert rpc.invoke("confirm_pick", body) == {
        "requests": [PICK_CONFIRM["request"], "MR-C"], "action": "create", "status": "acknowledged",
    }
    assert rpc.calls == [("pick-confirm", body)]
    assert_clean(rpc)


@pytest.mark.parametrize("other", [PICK_CONFIRM, dict(PICK_CONFIRM, request="MR-C", qty=1),
                                    dict(PICK_CONFIRM, **SELECTED_LOT, request="MR-C"),
                                    dict(PICK_CONFIRM, request="MR-C", batch_no=""),
                                    dict(PICK_CONFIRM, request="MR-C", action="submit")])
def test_invalid_group_pick_does_not_dispatch(rpc, other):
    with pytest.raises(PermissionError):
        rpc.invoke("confirm_pick", {"selections": [PICK_CONFIRM, other]})
    assert not rpc.calls


def test_unexpected_pick_confirmation_result_rolls_back_and_denies(rpc):
    rpc.write_result = {"patient": PRIVATE}
    with pytest.raises(PermissionError, match="^Not permitted$") as denied:
        rpc.invoke("confirm_pick")
    assert denied.value.__context__ is None
    assert rpc.calls == [("pick-confirm", PICK_CONFIRM)]
    assert rpc.rollbacks == [1]
    assert_clean(rpc)


def test_pick_confirmation_rollback_failure_still_denies_without_leaking_messages(rpc):
    rpc.failure = RuntimeError(PRIVATE)
    rpc.rollback_failure = RuntimeError(PRIVATE)
    with pytest.raises(PermissionError, match="^Not permitted$") as denied:
        rpc.invoke("confirm_pick")
    assert denied.value.__context__ is None
    assert rpc.calls == [("pick-confirm", PICK_CONFIRM)]
    assert rpc.rollbacks == [1]
    assert_clean(rpc)


@pytest.mark.parametrize("rpc_method", RECOVERY_METHODS)
def test_recovery_audit_user_refused_before_runtime(rpc, rpc_method):
    rpc.session.data["audit_user"] = "operator@example.test"
    with pytest.raises(PermissionError, match="^Not permitted$"):
        rpc.invoke(rpc_method)
    assert rpc.calls == []
    assert rpc.rollbacks == []
    assert_clean(rpc)


@pytest.mark.parametrize(("action", "batch_no"), [("delete", None), ("cancel", "LOT-A")])
def test_pick_recovery_review_returns_exact_evidence(rpc, action, batch_no):
    rpc.recovery.update(action=action, batch_no=batch_no)
    form = {"cmd": "clinic_ui.api.dispensing.review_pick_recovery", **IDENTITY}
    assert rpc.invoke("review_pick_recovery", dispatched=form) == {**RECOVERY, "action": action, "batch_no": batch_no}
    assert rpc.calls == [("recovery-review", "MR-A", ORDER["version"])]
    assert rpc.rollbacks == []
    assert_clean(rpc)


@pytest.mark.parametrize(("field", "value"), [
    ("patient", PRIVATE), ("request", "MR-B"), ("version", "stale"), ("company", None),
    ("item_code", ""), ("stock_uom", ""), ("warehouse", None), ("quantity", True), ("quantity", 0),
    ("pick", None), ("pick_version", " stale"), ("batch_no", []), ("batch_no", ""),
    ("action", "submit"), ("review_token", None),
])
def test_pick_recovery_review_denies_unexpected_evidence(rpc, field, value):
    rpc.recovery[field] = value
    with pytest.raises(PermissionError, match="^Not permitted$") as denied:
        rpc.invoke("review_pick_recovery")
    assert denied.value.__context__ is None
    assert rpc.calls == [("recovery-review", "MR-A", ORDER["version"])]
    assert rpc.rollbacks == []
    assert_clean(rpc)


@pytest.mark.parametrize("action", ["delete", "cancel"])
def test_pick_recovery_confirm_acknowledges_without_echoing_native_data_or_token(rpc, action):
    body = {**RECOVERY_CONFIRM, "action": action}
    form = {"cmd": "clinic_ui.api.dispensing.confirm_pick_recovery", **body}
    assert rpc.invoke("confirm_pick_recovery", body, dispatched=form) == {
        **IDENTITY, "action": action, "status": "acknowledged",
    }
    assert rpc.calls == [("recovery-confirm", body)]
    assert rpc.rollbacks == []
    assert_clean(rpc)


@pytest.mark.parametrize("rollback_failure", [None, RuntimeError(PRIVATE)])
def test_unexpected_recovery_confirmation_result_attempts_rollback_and_denies(rpc, rollback_failure):
    rpc.write_result = {"patient": PRIVATE}
    rpc.rollback_failure = rollback_failure
    with pytest.raises(PermissionError, match="^Not permitted$") as denied:
        rpc.invoke("confirm_pick_recovery")
    assert denied.value.__context__ is None
    assert rpc.calls == [("recovery-confirm", RECOVERY_CONFIRM)]
    assert rpc.rollbacks == [1]
    assert_clean(rpc)
