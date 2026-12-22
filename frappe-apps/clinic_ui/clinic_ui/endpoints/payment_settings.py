"""Bind an existing or new account to the clinic's native payment method."""

from clinic_ui.core.finance_contract import ACCEPTED_PAYMENT_MODES
from clinic_ui.core.text import is_wire_safe_text
from clinic_ui.core.write_fence import LATCH_ACTOR
from clinic_ui.endpoints import common, production_read
from clinic_ui.runtime import payment_settings as native


_WORKSPACES = ("MGR", "ADM")
_FIELDS = {"company", "mode", "modified"}


def _company(gateway, csrf):
    common.begin(gateway)
    session = gateway.frappe.session
    if not gateway.csrf_token_valid(csrf) or session.data.get("impersonated_by"):
        gateway.deny()
    selected = production_read.authorize_if_selected(
        gateway, _WORKSPACES, begun=True, strict_selection=True,
        include_roles=True,
    )
    if selected is None:
        gateway.deny()
    _, view, role, roles = selected
    if (
        role not in _WORKSPACES or view.user == LATCH_ACTOR
        or view.user != session.user or view.sid != session.sid
        or set(roles) != set(gateway.frappe.permissions.get_roles(view.user, with_standard=False))
    ):
        gateway.deny()
    company = gateway.native_admin_company()
    if not company:
        gateway.deny()
    return company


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
