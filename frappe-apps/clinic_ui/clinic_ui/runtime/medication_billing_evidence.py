"""Private read-only billing evidence for one authorized Medication Request."""

from datetime import datetime

from clinic_ui.core.text import is_valid_text
from clinic_ui.endpoints.linked_encounter import LinkedEncounterError


_MEDICATION = "Medication"
_MEDICATION_REQUEST = "Medication Request"
_LINKED_ITEM = "Medication Linked Item"
_REQUEST_FIELDS = ("medication", "medication_item")
_MEDICATION_FIELDS = ("linked_items",)
_CHILD_FIELDS = ("item", "is_billable", "stock_uom")


def _identity(value):
    return is_valid_text(value, 140) and value == value.strip()


def _revision_identifier(value):
    return (
        isinstance(value, str)
        and 0 < len(value) <= 140
        and value == value.strip()
        and value not in (".", "..")
        and not any(char in value for char in "/\\%\x00")
        and all(ord(char) >= 32 and ord(char) != 127 for char in value)
    )


def _revision_timestamp(value):
    """Normalize a native datetime or supported ISO timestamp for revisioning."""
    if isinstance(value, datetime):
        parsed = value
    elif (
        isinstance(value, str)
        and _revision_identifier(value)
        and ("T" in value or " " in value)
    ):
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            return None
    else:
        return None
    if parsed.tzinfo is not None:
        return None
    return parsed.isoformat(sep=" ")


def _row_value(row, field):
    if isinstance(row, dict):
        return row.get(field)
    return getattr(row, field, None)


def _fields_readable(gateway, meta, fields, parenttype=None):
    try:
        if parenttype is None:
            masked = meta.get_masked_fields()
        else:
            masked = meta.get_masked_fields(parenttype=parenttype)
        if not isinstance(masked, (list, tuple)) or any(
            not isinstance(getattr(item, "fieldname", None), str)
            or not item.fieldname.strip()
            for item in masked
        ):
            return False
        masked_fieldnames = {item.fieldname for item in masked}
        if parenttype is None:
            return gateway._fields_readable(
                meta, fields, masked_fieldnames=masked_fieldnames,
            ) is True
        return gateway._fields_readable(
            meta, fields, parenttype=parenttype,
            masked_fieldnames=masked_fieldnames,
        ) is True
    except Exception:
        return False


def medication_billing_evidence(gateway, request):
    """Recheck native read evidence without trusting Medication.is_billable."""
    try:
        frappe = gateway.frappe
        request.check_permission("read")
        if getattr(request, "doctype", None) != _MEDICATION_REQUEST:
            raise ValueError()
        request_name = getattr(request, "name", None)
        medication_name = getattr(request, "medication", None)
        item_code = getattr(request, "medication_item", None)
        if not all(_identity(value) for value in (request_name, medication_name, item_code)):
            raise ValueError()
        if not _fields_readable(
            gateway, frappe.get_meta(_MEDICATION_REQUEST), _REQUEST_FIELDS,
        ):
            raise ValueError()
        medication = frappe.get_doc(_MEDICATION, medication_name)
        medication.check_permission("read")
        if (
            getattr(medication, "doctype", None) != _MEDICATION
            or getattr(medication, "name", None) != medication_name
        ):
            raise ValueError()
        if not _fields_readable(
            gateway, frappe.get_meta(_MEDICATION), _MEDICATION_FIELDS,
        ):
            raise ValueError()
        if not _fields_readable(
            gateway, frappe.get_meta(_LINKED_ITEM), _CHILD_FIELDS,
            parenttype=_MEDICATION,
        ):
            raise ValueError()
        rows = getattr(medication, "linked_items", None)
        if not isinstance(rows, (list, tuple)):
            raise ValueError()
        matches = [row for row in rows if _row_value(row, "item") == item_code]
        if len(matches) != 1:
            raise ValueError()
        child = matches[0]
        child_doctype = _row_value(child, "doctype")
        if (
            child_doctype not in (None, _LINKED_ITEM)
            or _row_value(child, "parent") != medication_name
            or _row_value(child, "parenttype") != _MEDICATION
            or _row_value(child, "parentfield") != "linked_items"
        ):
            raise ValueError()
        flag = _row_value(child, "is_billable")
        if type(flag) is not int or flag not in (0, 1):
            raise ValueError()
        stock_uom = _row_value(child, "stock_uom")
        if not _identity(stock_uom):
            raise ValueError()
        revision = _revision_timestamp(getattr(medication, "modified", None))
        if revision is None:
            raise ValueError()
        return {
            "request": request_name,
            "medication": medication_name,
            "item_code": item_code,
            "billable": bool(flag),
            "stock_uom": stock_uom,
            "medication_version": revision,
        }
    except Exception:
        raise LinkedEncounterError("medication billing evidence unavailable") from None
