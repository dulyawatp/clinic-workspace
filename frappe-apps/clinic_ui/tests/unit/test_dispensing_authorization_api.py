import importlib
import json
import sys
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

import pytest

from clinic_ui.endpoints import dispensing as endpoint
from clinic_ui.runtime.frappe_gateway import Gateway


REVIEW = {"appointment_number": "APT-A", "request": "MR-A"}
IDENTITY = {**REVIEW, "version": "2026-12-20 12:00:00.000000"}
CONFIRM = {
    **IDENTITY,
    "medication": "MED-A",
    "item_code": "ITEM-A",
    "recipients": ["pha-a@example.test", "pha-b@example.test"],
    "review_token": "a1" * 32,
}
READY = {
    "state": "ready", **CONFIRM, "quantity": 2, "dosage": "DOS-A",
    "dosage_form": "FORM-A", "period": "PERIOD-A", "comment": None,
}
PRIVATE = "synthetic private native detail"


@pytest.fixture
def rpc(monkeypatch):
    local = SimpleNamespace(
        response={}, response_headers={}, message_log=[],
        flags=SimpleNamespace(disable_traceback=False, error_message=None),
    )
    session = SimpleNamespace(user="doc@example.test", data={"csrf_token": "same-session"})
    frappe = SimpleNamespace(
        whitelist=lambda **options: lambda fn: fn, session=session, local=local,
        PermissionError=PermissionError,
    )
    with patch.dict(sys.modules, {"frappe": frappe}):
        sys.modules.pop("clinic_ui.api.patients", None)
        sys.modules.pop("clinic_ui.api.dispensing", None)
        api = importlib.import_module("clinic_ui.api.dispensing")
    monkeypatch.setattr(api, "Gateway", lambda: Gateway(frappe))
    state = SimpleNamespace(
        calls=[], result={**READY, "marker": PRIVATE, "versions": [PRIVATE], "patient": PRIVATE},
        failure=None, rollback_failure=False, local=local, session=session,
    )

    def native_messages():
        assert local.response_headers["Cache-Control"] == "no-store"
        assert local.flags.disable_traceback
        local.message_log.append(PRIVATE)
        local.flags.error_message = PRIVATE
        local.response.update(_server_messages=PRIVATE, errors=[PRIVATE])

    def review(gateway, appointment_number, request_name):
        native_messages()
        state.calls.append(("review", appointment_number, request_name))
        if state.failure:
            raise state.failure
        return state.result

    def confirm(gateway, evidence):
        native_messages()
        state.calls.append(("confirm", evidence.copy()))
        if state.failure:
            raise state.failure

    def rollback():
        state.calls.append(("rollback",))
        if state.rollback_failure:
            raise RuntimeError(PRIVATE)

    frappe.db = SimpleNamespace(rollback=rollback)
    module = ModuleType("clinic_ui.runtime.dispensing_authorization")
    module.review_authorization = review
    module.confirm_authorization = confirm
    monkeypatch.setitem(sys.modules, module.__name__, module)

    def invoke(rpc_method, body=None, *, raw=None, dispatched=None, csrf="same-session", **request):
        body = (REVIEW if rpc_method == "review_authorization" else CONFIRM) if body is None else body
        data = json.dumps(body).encode() if raw is None else raw
        frappe.request = SimpleNamespace(
            **{"method": "POST", "args": {}, "form": {}, "is_json": True, **request},
            get_data=lambda: data,
        )
        frappe.get_request_header = lambda name: csrf if name == "X-Frappe-CSRF-Token" else None
        return getattr(api, rpc_method)(**(body if dispatched is None else dispatched))

    state.invoke = invoke
    return state


def assert_private_channels_cleared(rpc):
    assert rpc.local.response_headers["Cache-Control"] == "no-store"
    assert rpc.local.flags.disable_traceback
    assert rpc.local.flags.error_message is None
    assert rpc.local.message_log == []
    assert rpc.local.response == {}


@pytest.mark.parametrize("comment", [None, "Known <literal> text\nSecond line"])
def test_ready_review_projects_only_explicit_fields_without_writes(rpc, comment):
    rpc.result["comment"] = comment
    form = {"cmd": "clinic_ui.api.dispensing.review_authorization", **REVIEW}
    assert rpc.invoke("review_authorization", dispatched=form) == {**READY, "comment": comment}
    assert rpc.calls == [("review", "APT-A", "MR-A")]
    assert_private_channels_cleared(rpc)


@pytest.mark.parametrize("state", ["recorded", "manual_review"])
def test_status_review_returns_only_state_and_current_identity(rpc, state):
    rpc.result.update(state=state, version="2026-12-21 00:00:00")
    assert rpc.invoke("review_authorization") == {
        "state": state, **REVIEW, "version": "2026-12-21 00:00:00",
    }
    assert rpc.calls == [("review", "APT-A", "MR-A")]
    assert_private_channels_cleared(rpc)


@pytest.mark.parametrize(("field", "value"), [
    ("state", "submitted"), ("appointment_number", "APT-B"), ("request", "MR-B"),
    ("version", None), ("quantity", True), ("quantity", 0), ("medication", {"name": PRIVATE}),
    ("dosage", " "), ("period", {"value": PRIVATE}), ("comment", {}),
    ("review_token", "A" * 64), ("recipients", ["a", "a"]), ("recipients", ["z", "a"]),
])
def test_malformed_review_projection_denies_without_writes(rpc, field, value):
    rpc.result[field] = value
    with pytest.raises(PermissionError, match="^Not permitted$") as denied:
        rpc.invoke("review_authorization")
    assert denied.value.__context__ is None
    assert rpc.calls == [("review", "APT-A", "MR-A")]
    assert_private_channels_cleared(rpc)


def test_confirm_writes_once_and_echoes_pre_save_identity_without_readback(rpc):
    assert rpc.invoke("confirm_authorization") == {"state": "submitted", **IDENTITY}
    assert rpc.calls == [("confirm", CONFIRM)]
    assert_private_channels_cleared(rpc)


@pytest.mark.parametrize("projection_failure", [False, True])
def test_confirm_rolls_back_if_writer_or_projection_fails(rpc, monkeypatch, projection_failure):
    def fail_projection(*args):
        raise RuntimeError(PRIVATE)

    if projection_failure:
        monkeypatch.setattr(endpoint, "_release_response", fail_projection)
    else:
        rpc.failure = RuntimeError(PRIVATE)
        rpc.rollback_failure = True
    with pytest.raises(PermissionError, match="^Not permitted$") as denied:
        rpc.invoke("confirm_authorization")
    assert denied.value.__context__ is None
    assert rpc.calls == [("confirm", CONFIRM), ("rollback",)]
    assert_private_channels_cleared(rpc)


@pytest.mark.parametrize("method", ["review_authorization", "confirm_authorization"])
@pytest.mark.parametrize("transport", [
    {"method": "GET"}, {"args": {"extra": "value"}}, {"form": {"extra": "value"}},
    {"is_json": False}, {"raw": b"["},
    {"raw": b'{"appointment_number":"APT-B","appointment_number":"APT-A","request":"MR-A"}'},
    {"dispatched": {"appointment_number": "APT-B"}}, {"csrf": None}, {"csrf": "wrong-session"},
])
def test_rejects_non_exact_transport_and_missing_csrf_before_runtime(rpc, method, transport):
    with pytest.raises(PermissionError, match="^Not permitted$"):
        rpc.invoke(method, **transport)
    assert rpc.calls == []
    assert_private_channels_cleared(rpc)


@pytest.mark.parametrize("method", ["review_authorization", "confirm_authorization"])
def test_rejects_impersonation_before_runtime(rpc, method):
    rpc.session.data["impersonated_by"] = "operator@example.test"
    with pytest.raises(PermissionError, match="^Not permitted$"):
        rpc.invoke(method)
    assert rpc.calls == []
    assert_private_channels_cleared(rpc)


@pytest.mark.parametrize(("method", "body"), [
    ("review_authorization", {"request": "MR-A"}), ("review_authorization", {**REVIEW, "version": "v"}),
    ("review_authorization", {**REVIEW, "request": " MR-A"}),
    ("confirm_authorization", {key: value for key, value in CONFIRM.items() if key != "version"}),
    ("confirm_authorization", {**CONFIRM, "version": None}),
    ("confirm_authorization", {**CONFIRM, "review_token": "A" * 64}),
    ("confirm_authorization", {**CONFIRM, "review_token": "a" * 63}),
    ("confirm_authorization", {**CONFIRM, "recipients": ["z", "a"]}),
    ("confirm_authorization", {**CONFIRM, "recipients": ["a", "a"]}),
    ("confirm_authorization", {**CONFIRM, "recipients": []}),
    *(("confirm_authorization", {**CONFIRM, field: PRIVATE})
      for field in ("marker", "custom_dispensing_release", "price", "quantity", "actor", "user", "csrf_token", "cmd")),
])
def test_denies_omitted_or_invalid_evidence_and_extra_client_fields(rpc, method, body):
    with pytest.raises(PermissionError, match="^Not permitted$"):
        rpc.invoke(method, body)
    assert rpc.calls == []
    assert_private_channels_cleared(rpc)
