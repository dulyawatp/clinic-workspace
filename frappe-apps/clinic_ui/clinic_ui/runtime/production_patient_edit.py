"""Native field authority and concurrency checks for enrolled Patient edits."""

from clinic_ui.core import patient_write, production_patient_ref
from clinic_ui.endpoints import production_read
from clinic_ui.runtime.production_read_gateway import exact_readable, patient_creation


ROLE_CODES = frozenset({"REC"})
CONTACT_FIELDS = ("mobile", "phone", "email")


def roles_match(gateway, actor, fresh_roles):
    frappe = gateway.frappe
    if actor != frappe.session.user:
        return False
    # Native permission checks use cached roles. Compare with the same fresh
    # stored roles that authorized the selected Reception workspace.
    native_roles = frappe.permissions.get_roles(actor, with_standard=False)
    return isinstance(native_roles, (tuple, list, set, frozenset)) and set(native_roles) == set(fresh_roles)


def _permitted_fields(gateway, actor, names, *, write):
    try:
        meta = gateway.frappe.get_meta("Patient")
        read_levels = meta.get_permlevel_access("read", user=actor)
        levels = (
            set(read_levels).intersection(meta.get_permlevel_access("write", user=actor))
            if write else read_levels
        )
        masked = meta.get_masked_fields()
        if not isinstance(masked, (list, tuple)):
            return {}
        masks = {field.fieldname for field in masked}
        if any(not isinstance(name, str) or not name for name in masks):
            return {}
        fields = {}
        for name in names:
            field = meta.get_field(name)
            if field is not None and field.permlevel in levels and name not in masks:
                fields[name] = field
        return fields
    except Exception:
        return {}


def writable_fields(gateway, actor, fresh_roles, patient_id=None):
    """Return the four field definitions only under current native authority."""
    try:
        frappe = gateway.frappe
        if not roles_match(gateway, actor, fresh_roles):
            return None
        if patient_id is None:
            if not frappe.has_permission("Patient", ptype="read", user=actor):
                return None
            can_write = gateway.native_patient_can_write()
        else:
            can_write = gateway.native_patient_can_write(patient_id)
        if can_write is not True:
            return None
    except Exception:
        return None
    fields = _permitted_fields(gateway, actor, patient_write.EDITABLE_FIELDS, write=True)
    return fields if fields.keys() == patient_write.EDITABLE_FIELDS else None


def writable_contact_fields(gateway, actor):
    """Contact field definitions after the caller checked document write authority."""
    return _permitted_fields(gateway, actor, CONTACT_FIELDS, write=True)


def read_contacts(gateway, actor, fresh_roles, name, creation, modified, names=CONTACT_FIELDS):
    """Project authorized contacts for an already readable Patient revision."""
    try:
        if not roles_match(gateway, actor, fresh_roles):
            return {}
        readable = _permitted_fields(gateway, actor, CONTACT_FIELDS, write=False)
        selected = [field for field in names if field in readable]
        if not selected:
            return {}
        columns = ["name", "creation", "modified", *selected]
        row = gateway.frappe.db.get_value(
            "Patient", {"name": name}, columns, as_dict=True, cache=False, order_by=None,
        )
        if (
            not isinstance(row, dict) or set(row) != set(columns)
            or row["name"] != name or row["creation"] != creation
            or not patient_write.modified_matches(row["modified"], modified)
        ):
            return {}
        return {
            field: row[field] or None
            for field in selected
            if row[field] is None or isinstance(row[field], str)
        }
    except Exception:
        return {}


def resolve_readable(gateway, ref):
    decoded = production_patient_ref.decode(production_read.patient_ref_key(gateway), gateway.site, ref)
    if decoded is None:
        gateway.deny()
    name, creation = decoded
    if (
        not exact_readable(gateway, "Patient", name)
        or gateway.native_patient_can_read(name) is not True
        or patient_creation(gateway, name) != creation
    ):
        gateway.deny()
    return name, creation


def is_patient_timestamp_mismatch(frappe, exc, doc):
    """Only a mismatch in this Patient's native latest check is pre-hook."""
    error_type = getattr(frappe, "TimestampMismatchError", None)
    if error_type is None or not isinstance(exc, error_type):
        return False
    code = doc.check_if_latest.__func__.__code__
    frame = exc.__traceback__
    while frame is not None:
        if frame.tb_frame.f_code is code and frame.tb_frame.f_locals.get("self") is doc:
            return True
        frame = frame.tb_next
    return False
