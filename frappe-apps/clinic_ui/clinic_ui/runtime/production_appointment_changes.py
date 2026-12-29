"""Authorization and readable detail metadata for Reception appointment changes.

This module is the Task 1 authority/metadata boundary shared with the later
native write endpoints. It deliberately reuses the enrolled Reception profile,
fresh native role parity, and native document/field permissions. It never
broadens master-document access: the current practitioner label comes from the
readable ``Patient Appointment.practitioner_name`` field, while Department and
Service Unit labels are included only when their own native read permissions
and field masks allow them.
"""

from __future__ import annotations

from datetime import date
import unicodedata

from clinic_ui.core.text import is_valid_text
from clinic_ui.runtime import production_patient_edit

APPOINTMENT_DOCTYPE = "Patient Appointment"
ACTION_STATUSES = frozenset({"Open", "Confirmed", "Checked In", "Scheduled"})
APPOINTMENT_FOR_VALUES = ("Practitioner", "Department", "Service Unit")
MAX_LINK_LENGTH = 140

# Reviewed native fields used for the current appointment selection and form.
# They are all permission level 0, unmasked in the inspected installed site.
APPOINTMENT_FIELDS = {
    "appointment_for": ("Select", APPOINTMENT_FOR_VALUES),
    "practitioner": ("Link", "Healthcare Practitioner"),
    "practitioner_name": ("Data", None),
    "department": ("Link", "Medical Department"),
    "service_unit": ("Link", "Healthcare Service Unit"),
}


def _actor(gateway, expected=None):
    try:
        actor = gateway.frappe.session.user
    except Exception:
        return None
    if not isinstance(actor, str) or not actor:
        return None
    if expected is not None and actor != expected:
        return None
    return actor


def _safe_identifier(value):
    return (
        isinstance(value, str)
        and is_valid_text(value, MAX_LINK_LENGTH)
        and value == value.strip()
    )


def _safe_label(value):
    return (
        _safe_identifier(value)
        and "<" not in value
        and ">" not in value
        and not any(unicodedata.category(char) in ("Cc", "Cf", "Cs") for char in value)
    )


def _text_value(gateway, value):
    normalizer = getattr(gateway, "_text_value", None)
    if not callable(normalizer):
        from clinic_ui.runtime.frappe_gateway import Gateway

        normalizer = Gateway._text_value
    return normalizer(value)


def _time_value(gateway, value):
    normalizer = getattr(gateway, "_time_value", None)
    if not callable(normalizer):
        from clinic_ui.runtime.frappe_gateway import Gateway

        normalizer = Gateway._time_value
    return normalizer(value)


def _read_levels(meta, actor):
    try:
        levels = meta.get_permlevel_access("read", user=actor)
    except Exception:
        return None
    if not isinstance(levels, (list, tuple, set, frozenset)):
        return None
    if any(type(level) is not int or level < 0 for level in levels):
        return None
    return set(levels)


def _masked_names(meta):
    try:
        masked = meta.get_masked_fields()
    except Exception:
        return None
    if not isinstance(masked, (list, tuple)):
        return None
    names = set()
    for field in masked:
        name = getattr(field, "fieldname", None)
        if not isinstance(name, str) or not name.strip():
            return None
        names.add(name)
    return names


def _field_readable(gateway, actor, doctype, fieldname, fieldtype, options=None):
    """Return field metadata only when the current user may read it."""
    try:
        meta = gateway.frappe.get_meta(doctype)
        levels = _read_levels(meta, actor)
        masked = _masked_names(meta)
        if levels is None or masked is None or fieldname in masked:
            return None
        definition = meta.get_field(fieldname)
        if definition is None:
            return None
        if getattr(definition, "fieldtype", None) != fieldtype:
            return None
        actual_options = getattr(definition, "options", None)
        if options is not None:
            if options == "":
                if actual_options not in (None, ""):
                    return None
            elif isinstance(options, tuple):
                if not isinstance(actual_options, str):
                    return None
                if tuple(
                    part for part in actual_options.splitlines() if part
                ) != options:
                    return None
            elif actual_options != options:
                return None
        if getattr(definition, "mask", 0):
            return None
        permlevel = getattr(definition, "permlevel", None)
        if type(permlevel) is not int or permlevel < 0 or permlevel not in levels:
            return None
        return definition
    except Exception:
        return None


def appointment_fields_readable(gateway, actor):
    """True only when all reviewed action fields are readable and unmasked."""
    if not isinstance(actor, str) or not actor:
        return False
    for fieldname, (fieldtype, options) in APPOINTMENT_FIELDS.items():
        if _field_readable(
            gateway, actor, APPOINTMENT_DOCTYPE, fieldname, fieldtype, options
        ) is None:
            return False
    return True


def _read_document(gateway, actor, doctype, name):
    try:
        if not _safe_identifier(name):
            return None
        if gateway.native_doctype_can_read(doctype, name) is not True:
            return None
        frappe = gateway.frappe
        doc = frappe.get_doc(doctype, name)
        if getattr(doc, "name", None) != name:
            return None
        permission_check = getattr(frappe, "has_permission", None)
        if callable(permission_check):
            permission = permission_check(
                doctype, ptype="read", doc=doc, user=actor
            )
            if type(permission) not in (bool, int) or permission != 1:
                return None
        return doc
    except Exception:
        return None


def _concrete_equal(gateway, doc, field, expected, *, normalize=None):
    actual = getattr(doc, field, None)
    if actual is None or expected is None:
        return False
    if normalize is None:
        return (
            isinstance(actual, str)
            and isinstance(expected, str)
            and bool(actual)
            and actual == expected
        )
    actual_value = normalize(gateway, actual)
    expected_value = normalize(gateway, expected)
    return (
        actual_value is not None
        and expected_value is not None
        and actual_value == expected_value
    )


def _appointment_matches_row(gateway, doc, appointment_id, row):
    if getattr(doc, "name", None) != appointment_id:
        return False
    if not isinstance(row, dict):
        return False
    for field in ("company", "service_unit", "patient", "status"):
        if not _concrete_equal(gateway, doc, field, row.get(field)):
            return False
    if not _concrete_equal(
        gateway, doc, "appointment_date", row.get("appointment_date"),
        normalize=_text_value,
    ):
        return False
    if not _concrete_equal(
        gateway, doc, "appointment_time", row.get("appointment_time"),
        normalize=_time_value,
    ):
        return False
    if not _concrete_equal(
        gateway, doc, "modified", row.get("modified"), normalize=_text_value
    ):
        return False
    return True


def _department_label(gateway, actor, name):
    doc = _read_document(gateway, actor, "Medical Department", name)
    if doc is None:
        return None
    if _field_readable(
        gateway, actor, "Medical Department", "department", "Data", ""
    ) is None:
        return None
    label = getattr(doc, "department", None)
    return label if _safe_label(label) else None


def _service_unit_label(gateway, actor, name):
    doc = _read_document(gateway, actor, "Healthcare Service Unit", name)
    if doc is None:
        return None
    if _field_readable(
        gateway, actor, "Healthcare Service Unit",
        "healthcare_service_unit_name", "Data", "",
    ) is not None:
        label = getattr(doc, "healthcare_service_unit_name", None)
        if _safe_label(label):
            return label
    return name if _safe_identifier(name) else None


def read_action_metadata(gateway, actor, appointment_id, row):
    """Return readable current appointment links, or ``None`` read-only fallback."""
    if (
        not isinstance(actor, str)
        or not actor
        or actor != _actor(gateway, actor)
        or not _safe_identifier(appointment_id)
        or not appointment_fields_readable(gateway, actor)
    ):
        return None
    try:
        doc = _read_document(gateway, actor, APPOINTMENT_DOCTYPE, appointment_id)
        if doc is None or not _appointment_matches_row(
            gateway, doc, appointment_id, row
        ):
            return None
        appointment_for = getattr(doc, "appointment_for", None)
        if appointment_for not in APPOINTMENT_FOR_VALUES:
            return None
        site_today = gateway.site_today()
        if not isinstance(site_today, str):
            return None
        try:
            if date.fromisoformat(site_today).isoformat() != site_today:
                return None
        except ValueError:
            return None
        metadata = {"appointment_for": appointment_for, "site_today": site_today}

        practitioner = getattr(doc, "practitioner", None)
        if practitioner not in (None, ""):
            if not _safe_identifier(practitioner):
                return None
            label = getattr(doc, "practitioner_name", None)
            if _safe_label(label):
                metadata["practitioner"] = {"id": practitioner, "label": label}
        department = getattr(doc, "department", None)
        if department not in (None, ""):
            if not _safe_identifier(department):
                return None
            label = _department_label(gateway, actor, department)
            if label is not None:
                metadata["department"] = {"id": department, "label": label}
        service_unit = getattr(doc, "service_unit", None)
        if service_unit not in (None, ""):
            if not _safe_identifier(service_unit):
                return None
            label = _service_unit_label(gateway, actor, service_unit)
            if label is not None:
                metadata["service_unit"] = {"id": service_unit, "label": label}
        return metadata
    except Exception:
        return None


def decorate_detail(gateway, appointment_id, profile, production, row, item):
    """Attach readable current-link metadata and action flags to a limited detail."""
    try:
        if not isinstance(item, dict) or not isinstance(profile, dict):
            return item
        actor = _actor(gateway)
        if actor is None:
            return item
        view = production[1] if len(production) > 1 else None
        # non-bootstrap: (settings, view, role, fresh_roles); bootstrap:
        # (settings, view, role, eligible, fresh_roles).
        fresh_roles = (
            production[4] if len(production) >= 5
            else production[3] if len(production) > 3
            else None
        )
        expected_actor = getattr(view, "user", None)
        role_ok = (
            expected_actor == actor
            and isinstance(fresh_roles, tuple)
            and production[2] == "REC"
            and production_patient_edit.roles_match(gateway, actor, fresh_roles) is True
        )
        if not role_ok:
            return item
        metadata = read_action_metadata(gateway, actor, appointment_id, row)
        if metadata is None:
            return item
        item.update(metadata)
        status = row.get("status") if isinstance(row, dict) else None
        can_write = gateway.native_appointment_can_write(appointment_id) is True
        if can_write and status in ACTION_STATUSES:
            item["can_reschedule"] = True
            item["can_cancel"] = True
        return item
    except Exception:
        return item


def enabled_for_reception(gateway, role, actor, fresh_roles):
    """Advertise the Reception reschedule/cancel surface only for a fresh caller."""
    try:
        if role != "REC" or not isinstance(actor, str) or not actor:
            return False
        if _actor(gateway, actor) is None:
            return False
        if not isinstance(fresh_roles, tuple):
            return False
        if production_patient_edit.roles_match(gateway, actor, fresh_roles) is not True:
            return False
        from clinic_ui.endpoints import appointments

        profile = appointments._reception_profile_for_roles(
            gateway, role, fresh_roles, deny=False
        )
        if not isinstance(profile, dict):
            return False
        if gateway.native_doctype_can_read(APPOINTMENT_DOCTYPE) is not True:
            return False
        if gateway.native_appointment_can_write() is not True:
            return False
        return appointment_fields_readable(gateway, actor)
    except Exception:
        return False
