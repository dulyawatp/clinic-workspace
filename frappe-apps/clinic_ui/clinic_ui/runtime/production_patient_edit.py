"""Native field authority and concurrency checks for enrolled Patient edits."""

from clinic_ui.core import patient_write, production_patient_ref
from clinic_ui.endpoints import production_read
from clinic_ui.runtime.production_read_gateway import exact_readable, patient_creation


ROLE_CODES = frozenset({"REC"})


def writable_fields(gateway, actor, fresh_roles, patient_id=None):
    """Return the four field definitions only under current native authority."""
    try:
        frappe = gateway.frappe
        if actor != frappe.session.user:
            return None
        # Frappe permission checks use cached roles. Refuse writes while they
        # disagree with the same fresh stored roles that authorized this REC.
        native_roles = frappe.permissions.get_roles(actor, with_standard=False)
        if not isinstance(native_roles, (tuple, list, set, frozenset)) or set(native_roles) != set(fresh_roles):
            return None
        if patient_id is None:
            if not frappe.has_permission("Patient", ptype="read", user=actor):
                return None
            can_write = gateway.native_patient_can_write()
        else:
            can_write = gateway.native_patient_can_write(patient_id)
        if can_write is not True:
            return None
        meta = frappe.get_meta("Patient")
        read = meta.get_permlevel_access("read", user=actor)
        write = meta.get_permlevel_access("write", user=actor)
        masked = meta.get_masked_fields()
        if not isinstance(masked, (list, tuple)):
            return None
        masks = {field.fieldname for field in masked}
        if any(not isinstance(name, str) or not name for name in masks):
            return None
        fields = {name: meta.get_field(name) for name in patient_write.EDITABLE_FIELDS}
        if all(
            field is not None and field.permlevel in read and field.permlevel in write
            and name not in masks
            for name, field in fields.items()
        ):
            return fields
    except Exception:
        return None
    return None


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
