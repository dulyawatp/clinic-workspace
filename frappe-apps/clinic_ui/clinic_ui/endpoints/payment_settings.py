"""Bind an existing or new account to the clinic's native payment method."""

from clinic_ui.core.finance_contract import ACCEPTED_PAYMENT_MODES, FinanceTargetNotEligible
from clinic_ui.core.text import is_wire_safe_text
from clinic_ui.core.write_fence import LATCH_ACTOR
from clinic_ui.core.policy import ACCOUNTING_SETUP_ROLE
from clinic_ui.endpoints import common, production_read
from clinic_ui.endpoints.linked_encounter import LinkedEncounterError
from clinic_ui.runtime import payment_settings as native
from clinic_ui.runtime import doctor_billing_handoff_source, sit_payment_slot, transfer_destinations, visit_settlement


_WORKSPACES = ("MGR", "ADM")
_FIELDS = {"company", "mode", "modified"}
_TRANSFER_FIELDS = {"company", "revision", "action"}
_TRANSFER_ACTIONS = {
    "set_default": {"destination"},
    "create_bank": {"bank_name"},
    "create_group": {"parent", "account_name"},
    "create_ledger": {"parent", "account_name"},
    "create_destination": {"account", "bank", "account_name"},
    "set_destination_enabled": {"destination", "enabled"},
}


def _actor(gateway, csrf, workspaces, *, transfer=False):
    common.begin(gateway)
    session = gateway.frappe.session
    if (not gateway.csrf_token_valid(csrf) or session.data.get("impersonated_by")
            or transfer and session.data.get("audit_user")):
        gateway.deny()
    selected = production_read.authorize_if_selected(
        gateway, workspaces, begun=True, strict_selection=True,
        include_roles=True,
    )
    if selected is None:
        gateway.deny()
    settings, view, role, roles = selected
    if (
        role not in workspaces or view.user == LATCH_ACTOR
        or view.user != session.user or view.sid != session.sid
        or set(roles) != set(gateway.frappe.permissions.get_roles(view.user, with_standard=False))
    ):
        gateway.deny()
    return settings, view.user, roles


def _admin_company(gateway):
    company = gateway.native_admin_company()
    if not company:
        gateway.deny()
    return company


def _company(gateway, csrf):
    _actor(gateway, csrf, _WORKSPACES)
    return _admin_company(gateway)


def _transfer_admin(gateway, csrf):
    settings, _, roles = _actor(gateway, csrf, ("ADM",), transfer=True)
    if ACCOUNTING_SETUP_ROLE not in roles:
        gateway.deny()
    return _admin_company(gateway), settings.epoch_secret


def options(gateway, payload, csrf):
    company = _company(gateway, csrf)
    if payload != {}:
        return gateway.respond_write(422, {"code": "VALIDATION"})
    try:
        return native.options(gateway, company)
    except gateway.frappe.PermissionError:
        gateway.deny()
    except Exception:
        return gateway.respond_write(503, {"code": "UNAVAILABLE"})
    finally:
        gateway.strip_message_channels()


def transfer_setup(gateway, payload, csrf):
    company, secret = _transfer_admin(gateway, csrf)
    if payload != {}:
        return gateway.respond_write(422, {"code": "VALIDATION"})
    try:
        return native.transfer_setup(gateway, company, secret)
    except gateway.frappe.PermissionError:
        gateway.deny()
    except Exception:
        return gateway.respond_write(503, {"code": "UNAVAILABLE"})
    finally:
        gateway.strip_message_channels()


def save_transfer_setup(gateway, payload, csrf):
    company, secret = _transfer_admin(gateway, csrf)
    action = payload.get("action") if isinstance(payload, dict) else None
    if (
        not isinstance(action, str) or action not in _TRANSFER_ACTIONS
        or set(payload) != _TRANSFER_FIELDS | _TRANSFER_ACTIONS[action]
        or not all(type(value) is bool if key == "enabled" else is_wire_safe_text(value, 140)
                   for key, value in payload.items())
        or payload["company"] != company
    ):
        return gateway.respond_write(422, {"code": "VALIDATION"})
    try:
        gateway.reset_native_read_snapshot()
        return native.save_transfer_setup(gateway, company, payload, secret)
    except Exception as exc:
        gateway.rollback()
        if isinstance(exc, gateway.frappe.PermissionError):
            gateway.deny()
        if isinstance(exc, native.StaleSettings):
            return gateway.respond_write(409, {"code": "STALE_VERSION"})
        if isinstance(exc, (ValueError, FinanceTargetNotEligible, gateway.frappe.ValidationError,
                            gateway.frappe.DuplicateEntryError)):
            return gateway.respond_write(422, {"code": "VALIDATION"})
        return gateway.respond_write(409, {"code": "WRITE_UNCERTAIN"})
    finally:
        gateway.strip_message_channels()


def transfer_options(gateway, payload, csrf):
    _, actor, _ = _actor(gateway, csrf, ("CAS",), transfer=True)
    if not isinstance(payload, dict) or set(payload) != {"invoice"} or not is_wire_safe_text(payload["invoice"], 140):
        return gateway.respond_write(422, {"code": "VALIDATION"})
    try:
        if (gateway.site == sit_payment_slot.SITE
                or gateway.native_finance_can_read_invoice(payload["invoice"]) is not True
                or not visit_settlement.payment_authority(gateway)):
            gateway.deny()
        frappe = gateway.frappe
        scope = doctor_billing_handoff_source.authorize_shared_handoff_scope(gateway, actor)
        company = scope["company"]
        invoice = frappe.get_doc(visit_settlement.INVOICE, payload["invoice"])
        if (invoice.doctype, invoice.name) != (visit_settlement.INVOICE, payload["invoice"]):
            gateway.deny()
        identity = visit_settlement._visit_identity(gateway, invoice, company, before_payment=True)
        grand, rounded = identity[-2:]
        due = rounded or grand
        if (
            grand is None or grand <= 0 or due <= 0
            or visit_settlement._money(invoice.outstanding_amount) != due
            or invoice.status not in visit_settlement.UNPAID_STATUSES
            or visit_settlement._has_conflict(frappe.db, invoice.name)
        ):
            raise FinanceTargetNotEligible()
        # Users with both ledger rights post through the legacy lane, which
        # cannot transfer. Still check the exact visit above.
        legacy = (gateway.native_doctype_can_read("GL Entry") is True
                  and gateway.native_doctype_can_read("Payment Ledger Entry") is True)
        choices = [] if legacy else transfer_destinations.destinations(gateway, company)
        return {"today": gateway.site_today(), "destinations": choices}
    except (LinkedEncounterError, gateway.frappe.PermissionError, gateway.frappe.DoesNotExistError):
        gateway.deny()
    except FinanceTargetNotEligible:
        return gateway.respond_write(422, {"code": "VALIDATION"})
    except Exception:
        return gateway.respond_write(503, {"code": "UNAVAILABLE"})
    finally:
        gateway.strip_message_channels()


def save_settings(gateway, payload, csrf):
    company = _company(gateway, csrf)
    if (
        not isinstance(payload, dict)
        or set(payload) not in (_FIELDS | {"account"}, _FIELDS | {"parent", "account_name"})
        or not all(is_wire_safe_text(value, 140) for value in payload.values())
        or payload["company"] != company or payload["mode"] not in ACCEPTED_PAYMENT_MODES
    ):
        return gateway.respond_write(422, {"code": "VALIDATION"})
    try:
        # Frappe commits the successful POST. A refused binding must not leave
        # the newly inserted account behind.
        return native.save_settings(gateway, company, payload)
    except Exception as exc:
        gateway.rollback()
        if isinstance(exc, gateway.frappe.PermissionError):
            gateway.deny()
        if isinstance(exc, native.StaleSettings):
            return gateway.respond_write(409, {"code": "STALE_VERSION"})
        if isinstance(exc, (ValueError, gateway.frappe.ValidationError, gateway.frappe.DuplicateEntryError)):
            return gateway.respond_write(422, {"code": "VALIDATION"})
        return gateway.respond_write(409, {"code": "WRITE_UNCERTAIN"})
    finally:
        gateway.strip_message_channels()
