"""Native practitioner draft fields and validation."""

from clinic_ui.core.doctor_hours import _check_fields


_PRACTITIONER = {
    "first_name": ("Data", None), "last_name": ("Data", None),
    "practitioner_name": ("Data", None), "department": ("Link", "Medical Department"),
    "status": ("Select", None), "user_id": ("Link", "User"),
    "show_in_portal": ("Check", None),
    "practitioner_schedules": ("Table", "Practitioner Service Unit Schedule"),
}
_DEPARTMENT = {"department": ("Data", None)}


def check_field_authority(frappe, write=False):
    _check_fields(frappe, "Healthcare Practitioner", _PRACTITIONER, "read")
    _check_fields(frappe, "Medical Department", _DEPARTMENT, "read")
    if write:
        _check_fields(frappe, "Healthcare Practitioner", _PRACTITIONER, "write")


def _shared_department_field_readable(meta, actor, name):
    permissions = meta.get_permissions()
    # Native field projection falls back to all fields when ACL metadata is absent.
    if not isinstance(permissions, list) or not permissions or any(
        not isinstance(row.get("role"), str) or not row.get("role")
        or type(row.get("permlevel")) is not int or row.get("permlevel") < 0
        for row in permissions
    ):
        return False
    permitted = meta.get_permitted_fieldnames(user=actor, permission_type="read")
    return (
        isinstance(permitted, list)
        and all(isinstance(field, str) and bool(field) for field in permitted)
        and name in permitted
    )


def _draft_read_levels(frappe, doctype, fields):
    try:
        meta = frappe.get_meta(doctype)
        actor = frappe.session.user
        levels = meta.get_permlevel_access("read", user=actor)
        masks = meta.get_masked_fields()
        if (not isinstance(levels, list)
                or any(type(level) is not int or level < 0 for level in levels)
                or not isinstance(masks, list)):
            raise ValueError("Invalid read metadata")
        masked = set()
        for mask in masks:
            name = getattr(mask, "fieldname", None)
            if not isinstance(name, str) or not name or meta.get_field(name) is None:
                raise ValueError("Invalid field mask")
            masked.add(name)
        field_levels = set()
        for name, (fieldtype, options) in fields.items():
            definition = meta.get_field(name)
            if (definition is None or definition.fieldtype != fieldtype
                    or (options is not None and definition.options != options)
                    or type(definition.permlevel) is not int or definition.permlevel < 0
                    or name in masked):
                raise ValueError("Field authority unavailable")
            if definition.permlevel not in levels and not (
                doctype == "Medical Department" and definition.permlevel == 0
                and _shared_department_field_readable(meta, actor, name)
            ):
                raise ValueError("Field authority unavailable")
            field_levels.add(definition.permlevel)
        return field_levels
    except Exception as exc:
        raise frappe.PermissionError("Field authority unavailable") from exc


def check_draft_read_field_authority(frappe):
    levels = _draft_read_levels(frappe, "Healthcare Practitioner", _PRACTITIONER)
    _draft_read_levels(frappe, "Medical Department", _DEPARTMENT)
    return levels


def check_draft_create_field_authority(frappe):
    """Insert covers level 0 via native Create; elevated parent fields need Write."""
    elevated = check_draft_read_field_authority(frappe) - {0}
    try:
        if elevated:
            meta = frappe.get_meta("Healthcare Practitioner")
            write_levels = meta.get_permlevel_access("write", user=frappe.session.user)
            if (
                not isinstance(write_levels, (list, tuple))
                or any(type(level) is not int or level < 0 for level in write_levels)
                or not elevated.issubset(write_levels)
            ):
                raise ValueError("Elevated field authority unavailable")
    except Exception as exc:
        raise frappe.PermissionError("Field authority unavailable") from exc


def eligible_practitioner(doc):
    return doc.status == "Disabled" and not doc.user_id and not doc.show_in_portal


def validate_input(body):
    if not isinstance(body, dict) or set(body) != {"firstName", "lastName", "department"}:
        raise ValueError("Invalid profile")
    values = []
    for key in ("firstName", "lastName", "department"):
        value = body[key]
        if (not isinstance(value, str) or (key != "lastName" and not value.strip())
                or len(value.strip()) > 140
                or any(ord(char) < 32 or ord(char) == 127 for char in value)):
            raise ValueError("Invalid profile")
        values.append(value.strip())
    if len(" ".join(value for value in values[:2] if value)) > 140:
        raise ValueError("Invalid profile")
    return values


def present(doc):
    return {"name": doc.name, "displayName": doc.practitioner_name, "version": str(doc.modified)}
