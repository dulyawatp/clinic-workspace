"""Optional projection of the signed-in actor's native Permission Manager report."""

from clinic_ui.core.owner_clinic_role_assignment import native_permission_mapping
from clinic_ui.core.text import is_wire_safe_text
from clinic_ui.runtime.staff_access import safe_discovery_probe

_ACTIONS = ("read", "create", "write", "submit")


def _project(native_rows, role):
    if not isinstance(native_rows, list):
        return None
    summary = []
    for native in native_rows:
        row = native_permission_mapping(native)
        if row is None or row.get("role") != role:
            return None
        parent = row.get("parent")
        level = row.get("permlevel")
        linked = row.get("linked_doctypes")
        if (
            not is_wire_safe_text(parent)
            or type(level) is not int or level < 0
            # The native method leaves these annotations absent for a missing parent.
            or not isinstance(linked, list) or parent not in linked
            or not {"is_submittable", "in_create"}.issubset(row)
            or any(
                type(row.get(flag)) not in (bool, int) or row[flag] not in (0, 1)
                for flag in ("if_owner", *_ACTIONS)
            )
        ):
            return None
        summary.append({
            "doctype": parent,
            "level": level,
            "ifOwner": bool(row["if_owner"]),
            "actions": [action for action in _ACTIONS if row[action]],
        })
    return sorted(summary, key=lambda row: (row["doctype"], row["level"], row["ifOwner"]))


def annotate_choices(gateway, view, choices):
    """Annotate only caller-authorized choices; inspection cannot change the catalogue."""
    for choice in choices:
        summary = None

        def inspect():
            nonlocal summary
            session = gateway.frappe.session
            if (
                (session.user, session.sid) != (view.user, view.sid)
                or not gateway._staff_active_actor()
            ):
                return False
            from frappe.core.page.permission_manager.permission_manager import get_permissions

            # Only this guarded native entry selects the standard/custom rows.
            role = choice["role"]
            summary = _project(get_permissions(role=role), role)
            return summary is not None

        choice["permissionSummary"] = summary if safe_discovery_probe(gateway, inspect) else None
    return choices
