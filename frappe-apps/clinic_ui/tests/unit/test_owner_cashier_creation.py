"""Dedicated cashier creation through the real native authorization policy."""

from unittest.mock import ANY, Mock

import pytest

from clinic_ui.endpoints import owner_staff

from .test_staff_access import delegated_create, enrolled_create, stock_create_sources


BODY = {"email": "cashier@example.test", "firstName": "Casey", "lastName": "Cashier"}


@pytest.fixture
def cashier_gateway(enrolled_create, monkeypatch):
    gateway, _ = enrolled_create
    writer = Mock()
    rollback = Mock()
    monkeypatch.setattr(gateway, "owner_staff_create", writer)
    monkeypatch.setattr(gateway, "rollback", rollback)
    monkeypatch.setattr(gateway, "respond_write", lambda status, body: (status, body))
    return gateway, writer, rollback


def test_cashier_creation_fails_closed_until_dedicated_role_is_proven(cashier_gateway):
    gateway, writer, _ = cashier_gateway
    gateway._site_config["clinic_ui_owner_assignable_roles"]["CAS"] = ["Accounts User"]
    assert owner_staff.cashier_create_options(gateway) == (503, {"code": "UNAVAILABLE"})
    assert owner_staff.create_cashier(gateway, BODY, "csrf") == (503, {"code": "UNAVAILABLE"})
    writer.assert_not_called()


def test_cashier_create_passes_only_server_owned_role_and_filters_response(cashier_gateway):
    gateway, writer, _ = cashier_gateway
    expected = {
        "userId": BODY["email"], "email": BODY["email"],
        "enabled": True, "roles": ["Clinic Cashier"],
    }
    writer.return_value = {**expected, "internal": "never returned"}
    assert owner_staff.create_cashier(gateway, BODY, "csrf") == expected
    writer.assert_called_once_with(
        {**BODY, "roles": ["Clinic Cashier"], "send_welcome_email": 0},
        gateway.frappe.session.user, sid=gateway.frappe.session.sid,
        strict_roles=("Clinic Cashier",), reauthorize=ANY,
    )
    assert writer.call_args.kwargs["reauthorize"]()


@pytest.mark.parametrize("fields", [
    {"roles": ["Accounts User"]}, {"actor": "owner@example.test"}, {"send_welcome_email": 1},
])
def test_cashier_create_rejects_injected_authority(cashier_gateway, fields):
    gateway, writer, _ = cashier_gateway
    assert owner_staff.create_cashier(gateway, {**BODY, **fields}, "csrf") == (
        422, {"code": "VALIDATION"},
    )
    writer.assert_not_called()


@pytest.mark.parametrize("bad_context", ["csrf", "epoch", "cookie", "workspace"])
def test_cashier_create_requires_strict_same_session_context(cashier_gateway, bad_context):
    gateway, writer, _ = cashier_gateway
    request = gateway.frappe.local.request
    csrf = "csrf"
    if bad_context == "csrf":
        csrf = "old-csrf"
    elif bad_context == "epoch":
        request.headers["X-Clinic-Session-Epoch"] = "old-epoch"
    elif bad_context == "cookie":
        request.cookies["sid"] = "old-sid"
    else:
        del request.headers["X-Clinic-Workspace"]
    with pytest.raises(PermissionError):
        owner_staff.create_cashier(gateway, BODY, csrf)
    writer.assert_not_called()


@pytest.mark.parametrize("result", [
    {"code": "EMAIL_IN_USE"}, (409, {"code": "EMAIL_IN_USE"}),
    {"code": "WRITE_UNCERTAIN"}, (409, {"code": "WRITE_UNCERTAIN"}),
])
def test_native_duplicate_and_uncertain_are_not_reported_as_success(cashier_gateway, result):
    gateway, writer, _ = cashier_gateway
    writer.return_value = result
    code = result["code"] if isinstance(result, dict) else result[1]["code"]
    assert owner_staff.create_cashier(gateway, BODY, "csrf") == (409, {"code": code})
    assert writer.call_count == 1


def test_unverified_native_cashier_readback_is_uncertain_and_rolled_back(cashier_gateway):
    gateway, writer, rollback = cashier_gateway
    writer.return_value = {
        "userId": BODY["email"], "email": BODY["email"],
        "enabled": True, "roles": ["Clinic Cashier", "Accounts User"],
    }
    assert owner_staff.create_cashier(gateway, BODY, "csrf") == (
        409, {"code": "WRITE_UNCERTAIN"},
    )
    rollback.assert_called_once()
    assert writer.call_count == 1
