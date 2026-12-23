"""Resolve the full native cashier roster for server-side certificate sharing."""

from clinic_ui.core import config, policy
from clinic_ui.core.text import is_wire_safe_text
from clinic_ui.runtime import certificate_access as access, staff_access
from clinic_ui.runtime.doctor_billing_handoff_source import _recipient_evidence

_CASHIER_ROLE = "Clinic Cashier"


def single_operating_company(f) -> bool:
    """Check operating-company cardinality without resolving a company name."""
    try:
        count = f.db.count("Company", {"is_group": 0})
        return type(count) is int and count == 1
    except Exception:
        return False


def _require_cashier_map(gateway):
    roles = dict(config._role_map(gateway.setting("clinic_ui_production_role_map")) or ())
    if _CASHIER_ROLE not in roles.get("CAS", ()):
        raise access.UnverifiedAccess


def _read_roster(gateway):
    f = gateway.frappe
    access._field_authority(
        gateway, access._GROUP_TYPE, access._MEMBERS, "read", "Table MultiSelect", access._MEMBER_TYPE,
    )
    access._field_authority(
        gateway, access._MEMBER_TYPE, "user", "read", "Link", "User", parenttype=access._GROUP_TYPE,
    )
    group = access._read(gateway, access._GROUP_TYPE, access._GROUP)
    rows = group.get(access._MEMBERS) if group is not None else None
    if not isinstance(rows, list) or not rows:
        raise access.UnverifiedAccess
    members = set()
    for row in rows:
        user = access._child_value(
            row, access._MEMBER_TYPE, access._GROUP_TYPE, access._GROUP, access._MEMBERS, "user",
        )
        if (
            user in members or user.casefold() == "everyone" or policy._is_denied_identity(user)
            or f.has_permission(
                access._MEMBER_TYPE, ptype="read", doc=row, parent_doctype=access._GROUP_TYPE,
                user=f.session.user,
            ) is not True
        ):
            raise access.UnverifiedAccess
        members.add(user)
    return members


def _verify_cashier(gateway, user, company):
    if _recipient_evidence(gateway, user, company) != {
        "authorized": True, "user": user, "role_code": "CAS", "company": company, "site": gateway.site,
    }:
        raise access.UnverifiedAccess
    # Narrow broad CAS evidence when the configured map also allows other roles.
    role_filter = {"parent": user, "parenttype": "User", "parentfield": "roles", "role": _CASHIER_ROLE}
    direct = gateway.frappe.db.get_values("Has Role", role_filter, list(role_filter), cache=False)
    if (
        not isinstance(direct, (list, tuple)) or len(direct) != 1
        or not isinstance(direct[0], (list, tuple)) or tuple(direct[0]) != tuple(role_filter.values())
    ):
        raise access.UnverifiedAccess


def resolve_recipients(gateway, company) -> tuple[str, ...]:
    """Return every verified recipient, or refuse without exposing the roster."""
    try:
        if not is_wire_safe_text(company) or not single_operating_company(gateway.frappe):
            raise access.UnverifiedAccess
        _require_cashier_map(gateway)
        f = gateway.frappe
        recipients = tuple(sorted(_read_roster(gateway)))
        for user in recipients:
            _verify_cashier(gateway, user, company)
            account = f.db.get_value("User", user, ["name", access._FOLLOW], as_dict=True, cache=False)
            if (
                not account or account.get("name") != user or account.get(access._FOLLOW) != 0
                or f.get_cached_value("User", user, access._FOLLOW) != 0
            ):
                raise access.UnverifiedAccess
        return recipients
    except Exception:
        raise access.UnverifiedAccess("Certificate recipients unavailable") from None


def authorize_reprint_actor(gateway, actor) -> str:
    """Return the verified company without consulting anyone's follow settings."""
    try:
        if not is_wire_safe_text(actor) or actor != gateway.frappe.session.user:
            raise access.UnverifiedAccess
        company = staff_access.single_company(gateway)
        if not is_wire_safe_text(company):
            raise access.UnverifiedAccess
        _require_cashier_map(gateway)
        if actor not in _read_roster(gateway):
            raise access.UnverifiedAccess
        _verify_cashier(gateway, actor, company)
        return company
    except Exception:
        raise access.UnverifiedAccess("Certificate reprint unavailable") from None
