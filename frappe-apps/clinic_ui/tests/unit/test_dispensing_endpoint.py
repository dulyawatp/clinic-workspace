import importlib
import sys
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from clinic_ui.endpoints.linked_encounter import LinkedEncounterError
from clinic_ui.runtime import dispensing
from clinic_ui.runtime.frappe_gateway import Gateway


@pytest.fixture
def rpc(monkeypatch):
    state = SimpleNamespace(
        response={}, response_headers={}, message_log=[],
        flags=SimpleNamespace(disable_traceback=False, error_message=None),
    )
    frappe = SimpleNamespace(
        whitelist=lambda **options: lambda fn: fn,
        session=SimpleNamespace(data={"csrf_token": "same-session"}),
        local=state,
        PermissionError=PermissionError,
        get_request_header=lambda name: None,
        request=SimpleNamespace(get_json=lambda **options: {}),
    )
    with patch.dict(sys.modules, {"frappe": frappe}):
        sys.modules.pop("clinic_ui.api.patients", None)
        sys.modules.pop("clinic_ui.api.dispensing", None)
        api = importlib.import_module("clinic_ui.api.dispensing")

    payload = {
        "appointment_number": "APT-A",
        "request": "MR-A",
        "version": "2026-12-20 12:00:00",
        "medication": "MED-A",
        "item_code": "ITEM-A",
        "recipients": ("pharmacy@example.test",),
    }
    calls = []

    def native_review(gateway, appointment_number, request_name):
        calls.append((appointment_number, request_name))
        assert state.response_headers["Cache-Control"] == "no-store"
        assert state.flags.disable_traceback
        state.message_log.append("private patient contact")
        state.response.update(_server_messages="private prescription", errors=["private details"])
        if state.failure is not None:
            raise state.failure
        return {**payload, "comment": "private comment", "phone": "private phone"}

    state.failure = None
    monkeypatch.setattr(api, "Gateway", lambda: Gateway(frappe))
    monkeypatch.setattr(dispensing, "review_release", native_review)
    return SimpleNamespace(api=api, frappe=frappe, calls=calls, payload=payload, state=state)


def test_ready_response_projects_only_requested_fields(rpc):
    rpc.frappe.get_request_header = lambda name: "same-session" if name == "X-Frappe-CSRF-Token" else None
    result = rpc.api.review_release(appointment_number="APT-A", request="MR-A")
    assert result == {"state": "ready", **rpc.payload}
    assert rpc.calls == [("APT-A", "MR-A")]
    assert rpc.state.message_log == []
    assert rpc.state.response == {}


@pytest.mark.parametrize("body", [
    {"appointment_number": "APT-A", "request": "MR-A", "recipients": ["other@example.test"]},
    {"appointment_number": "APT-A", "request": "MR-A", "extra": True},
    {"appointment_number": "APT-A"},
    {"appointment_number": 1, "request": "MR-A"},
    {"appointment_number": "APT-A", "request": ["MR-A"]},
])
def test_non_exact_body_refused_before_review(rpc, body):
    with pytest.raises(PermissionError, match="^Not permitted$"):
        rpc.api.review_release(**body, csrf_token="same-session")
    assert rpc.calls == []
    assert rpc.state.response_headers["Cache-Control"] == "no-store"


@pytest.mark.parametrize("token", [None, "other-session"])
def test_requires_same_session_native_csrf_before_review(rpc, token):
    with pytest.raises(PermissionError, match="^Not permitted$"):
        rpc.api.review_release(appointment_number="APT-A", request="MR-A", csrf_token=token)
    assert rpc.calls == []
    assert rpc.state.response_headers["Cache-Control"] == "no-store"


@pytest.mark.parametrize("failure", [
    LinkedEncounterError("unconfigured private company roster"),
    PermissionError("permission denied on private order"),
    RuntimeError("private native database message"),
])
def test_native_failures_and_message_channels_are_sanitized(rpc, failure):
    rpc.state.failure = failure
    with pytest.raises(PermissionError, match="^Not permitted$") as denied:
        rpc.api.review_release(appointment_number="APT-A", request="MR-A", csrf_token="same-session")
    assert denied.value.__context__ is None
    assert rpc.calls == [("APT-A", "MR-A")]
    assert rpc.state.message_log == []
    assert rpc.state.response == {}
    assert rpc.state.response_headers["Cache-Control"] == "no-store"
