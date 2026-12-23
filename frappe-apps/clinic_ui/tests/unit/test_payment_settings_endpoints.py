from types import SimpleNamespace
from unittest.mock import Mock

import pytest


class DuplicateEntryError(NameError):
    pass


@pytest.mark.parametrize("code", ["MGR", "ADM"])
def test_payment_settings_supplement_cannot_open_a_workspace(code):
    from clinic_ui.core import admin_contract, config

    mapping = {code: ["Clinic Payment Settings Maintainer"]}
    assert config._role_map(mapping) is None
    assert admin_contract.assignable_roles(mapping, code) is None


@pytest.fixture
def settings(monkeypatch):
    from clinic_ui.endpoints import payment_settings as endpoint

    gateway = Mock()
    gateway.deny.side_effect = PermissionError
    gateway.frappe.session = SimpleNamespace(user="staff", sid="sid", data={})
    gateway.frappe.permissions.get_roles.return_value = ["Manager"]
    gateway.csrf_token_valid.side_effect = lambda token: token == "csrf"
    gateway.native_admin_company.return_value = "Clinic"
    gateway.respond_write.side_effect = lambda status, body: (status, body)
    gateway.frappe.PermissionError = PermissionError
    gateway.frappe.ValidationError = ValueError
    gateway.frappe.DoesNotExistError = LookupError
    gateway.frappe.DuplicateEntryError = DuplicateEntryError
    view = SimpleNamespace(user="staff", sid="sid")
    authorize = Mock(return_value=(SimpleNamespace(epoch_secret=b"test-epoch-secret"), view, "MGR", ("Manager",)))
    monkeypatch.setattr(endpoint.common, "begin", Mock())
    monkeypatch.setattr(endpoint.production_read, "authorize_if_selected", authorize)
    monkeypatch.setattr(endpoint.native, "options", Mock(return_value={"methods": []}))
    monkeypatch.setattr(endpoint.native, "save_settings", Mock(return_value={"created": True}))
    return endpoint, gateway, authorize


CARD = dict(company="Clinic", mode="Credit Card", modified="2026-12-22 11:00:00",
            parent="Bank Accounts - C", account_name="Card Clearing")
CASH = dict(company="Clinic", mode="Cash", modified="2026-12-22 11:00:00", account="Cash - C")


@pytest.mark.parametrize("role", ["MGR", "ADM"])
def test_read_uses_server_company_and_current_workspace(settings, role):
    endpoint, gateway, authorize = settings
    authorize.return_value = (*authorize.return_value[:2], role, ("Manager",))
    assert endpoint.options(gateway, {}, "csrf") == {"methods": []}
    assert authorize.call_args.kwargs["strict_selection"]
    endpoint.native.options.assert_called_once_with(gateway, "Clinic")
    endpoint.native.save_settings.assert_not_called()


@pytest.mark.parametrize("payload", [CASH, CARD])
def test_save_delegates_once_in_native_request_transaction(settings, payload):
    endpoint, gateway, authorize = settings
    assert endpoint.save_settings(gateway, payload, "csrf") == {"created": True}
    assert authorize.call_args.kwargs["strict_selection"]
    endpoint.native.save_settings.assert_called_once_with(gateway, "Clinic", payload)
    gateway.commit.assert_not_called()
    gateway.strip_message_channels.assert_called()


@pytest.mark.parametrize("bad", [
    {}, dict(CARD, account="A"), dict(CARD, company="Other"), dict(CARD, account_name=" "),
    dict(CARD, parent=None), dict(CARD, modified=""), dict(CARD, mode="Bank Transfer"),
    dict(CASH, account=True), dict(CASH, mode=["Cash"]), dict(CASH, ignore_permissions=True),
])
def test_invalid_payload_never_reaches_writer(settings, bad):
    endpoint, gateway, _ = settings
    assert endpoint.save_settings(gateway, bad, "csrf")[0] == 422
    endpoint.native.save_settings.assert_not_called()


@pytest.mark.parametrize("problem", ["csrf", "impersonation", "workspace", "company", "roles", "session"])
def test_denied_context_cannot_read_or_write(settings, problem):
    endpoint, gateway, authorize = settings
    if problem == "impersonation":
        gateway.frappe.session.data["impersonated_by"] = "other"
    elif problem == "workspace":
        authorize.return_value = (*authorize.return_value[:2], "CAS", ("Manager",))
    elif problem == "company":
        gateway.native_admin_company.return_value = None
    elif problem == "roles":
        gateway.frappe.permissions.get_roles.return_value = ["Other"]
    elif problem == "session":
        gateway.frappe.session.sid = "other"
    for fn, payload in [(endpoint.options, {}), (endpoint.save_settings, CARD)]:
        with pytest.raises(PermissionError):
            fn(gateway, payload, "bad" if problem == "csrf" else "csrf")
    endpoint.native.save_settings.assert_not_called()
    endpoint.native.options.assert_not_called()


@pytest.mark.parametrize("error,status", [
    (ValueError, 422), (DuplicateEntryError, 422), (RuntimeError, 409), (PermissionError, 403),
])
def test_failed_save_rolls_back_both_documents(settings, error, status):
    endpoint, gateway, _ = settings
    endpoint.native.save_settings.side_effect = error("private detail")
    if status == 403:
        with pytest.raises(PermissionError):
            endpoint.save_settings(gateway, CARD, "csrf")
    else:
        response = endpoint.save_settings(gateway, CARD, "csrf")
        assert response[0] == status and "private detail" not in str(response)
    gateway.rollback.assert_called_once()
    gateway.commit.assert_not_called()


def test_stale_payment_settings_require_reload(settings):
    endpoint, gateway, _ = settings
    endpoint.native.save_settings.side_effect = endpoint.native.StaleSettings()
    assert endpoint.save_settings(gateway, CASH, "csrf") == (409, {"code": "STALE_VERSION"})
    gateway.rollback.assert_called_once()


def test_transfer_setup_denies_manager_even_with_optional_role(settings):
    endpoint, gateway, authorize = settings
    roles = ("Manager", "Clinic Accounting Setup")
    gateway.frappe.permissions.get_roles.return_value = roles
    authorize.return_value = (*authorize.return_value[:3], roles)
    with pytest.raises(PermissionError):
        endpoint.transfer_setup(gateway, {}, "csrf")
    with pytest.raises(PermissionError):
        endpoint.save_transfer_setup(gateway, {}, "csrf")


def test_only_adm_with_optional_supplement_receives_transfer_setup(settings, monkeypatch):
    endpoint, gateway, authorize = settings
    _, view, *_ = authorize.return_value
    authorize.return_value = (*authorize.return_value[:1], view, "ADM", ("Manager",))
    with pytest.raises(PermissionError):
        endpoint.transfer_setup(gateway, {}, "csrf")
    roles = ("Manager", "Clinic Accounting Setup")
    authorize.return_value = (*authorize.return_value[:1], view, "ADM", roles)
    gateway.frappe.permissions.get_roles.return_value = roles
    native = Mock(return_value={"destinations": []})
    monkeypatch.setattr(endpoint.native, "transfer_setup", native)
    assert endpoint.transfer_setup(gateway, {}, "csrf") == {"destinations": []}
    native.assert_called_once_with(gateway, "Clinic", b"test-epoch-secret")
    endpoint.native.options.assert_not_called()


def test_transfer_options_denies_invoice_without_native_authority(settings):
    endpoint, gateway, authorize = settings
    authorize.return_value = (*authorize.return_value[:2], "CAS", ("Manager",))
    gateway.native_finance_can_read_invoice.return_value = False
    with pytest.raises(PermissionError):
        endpoint.transfer_options(gateway, {"invoice": "Invoice"}, "csrf")
    gateway.native_finance_can_read_invoice.assert_called_once_with("Invoice")


def test_transfer_options_rechecks_exact_invoice_and_uses_server_visit_scope(settings, monkeypatch):
    from decimal import Decimal

    endpoint, gateway, authorize = settings
    authorize.return_value = (*authorize.return_value[:2], "CAS", ("Manager",))
    gateway.native_finance_can_read_invoice.return_value = True
    gateway.site_today.return_value = "2026-12-23"
    invoice = SimpleNamespace(doctype="Sales Invoice", name="Invoice", status="Unpaid", outstanding_amount=100)
    gateway.frappe.get_doc.return_value = invoice
    visit = endpoint.visit_settlement
    monkeypatch.setattr(visit, "payment_authority", lambda gw: True)
    identity = Mock(return_value=(Decimal("100"), Decimal("100")))
    monkeypatch.setattr(visit, "_visit_identity", identity)
    monkeypatch.setattr(visit, "_has_conflict", lambda db, name: False)
    monkeypatch.setattr(endpoint.doctor_billing_handoff_source, "authorize_shared_handoff_scope",
                        lambda gw, actor: {"company": "Scoped Clinic"})
    destinations = Mock(return_value=[])
    monkeypatch.setattr(endpoint.transfer_destinations, "destinations", destinations)
    assert endpoint.transfer_options(gateway, {"invoice": "Invoice", "company": "Another"}, "csrf")[0] == 422
    assert endpoint.transfer_options(gateway, {"invoice": "Invoice"}, "csrf") == {
        "today": "2026-12-23", "destinations": [],
    }
    identity.assert_called_once_with(gateway, invoice, "Scoped Clinic", before_payment=True)
    destinations.assert_called_once_with(gateway, "Scoped Clinic")
    invoice.name = "Another"
    with pytest.raises(PermissionError):
        endpoint.transfer_options(gateway, {"invoice": "Invoice"}, "csrf")
    assert destinations.call_count == 1


def test_transfer_save_stale_version_rolls_back_without_cash_card_writer(settings, monkeypatch):
    endpoint, gateway, authorize = settings
    roles = ("Manager", "Clinic Accounting Setup")
    gateway.frappe.permissions.get_roles.return_value = roles
    authorize.return_value = (*authorize.return_value[:2], "ADM", roles)
    save = Mock(side_effect=endpoint.native.StaleSettings())
    monkeypatch.setattr(endpoint.native, "save_transfer_setup", save)
    payload = dict(company="Clinic", revision="old", action="set_default", destination="East - Synthetic")
    assert endpoint.save_transfer_setup(gateway, payload, "csrf") == (409, {"code": "STALE_VERSION"})
    save.assert_called_once_with(gateway, "Clinic", payload, b"test-epoch-secret")
    gateway.rollback.assert_called_once()
    endpoint.native.save_settings.assert_not_called()
