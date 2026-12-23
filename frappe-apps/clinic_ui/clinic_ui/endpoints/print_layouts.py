"""Fresh ADM authorization and error envelopes for native print layouts."""

from clinic_ui.core.text import is_wire_safe_text
from clinic_ui.endpoints.certificate_formats import _error
from clinic_ui.endpoints.clinical_master_forms import _authorize, _write_enabled
from clinic_ui.runtime import print_layouts as layouts


def list_layouts(gateway, payload, csrf_token):
    _authorize(gateway, csrf_token, clinical_note_type_admin=True)
    if not isinstance(payload, dict) or payload.keys() - {"page", "query"}:
        return _error(gateway, 422, "VALIDATION")
    page, query = payload.get("page"), payload.get("query", "")
    if (
        type(page) is not int or page < 1 or type(query) is not str
        or len(query) > 140 or (query and not is_wire_safe_text(query.strip(" "), 140))
    ):
        return _error(gateway, 422, "VALIDATION")
    try:
        items, has_next = layouts.list_layouts(gateway, page, query.strip(" "))
        can_create = False
        if _write_enabled(gateway):
            try:
                can_create = layouts.can_create(gateway)
            except gateway.frappe.PermissionError:
                pass
    except gateway.frappe.PermissionError:
        gateway.deny()
    except Exception:
        return _error(gateway, 503, "UNAVAILABLE")
    gateway.strip_message_channels()
    return {"items": items, "hasNext": has_next, "canCreate": can_create}


def load_layout(gateway, payload, csrf_token):
    _authorize(gateway, csrf_token, clinical_note_type_admin=True)
    if not isinstance(payload, dict) or payload.keys() != {"name"}:
        return _error(gateway, 422, "VALIDATION")
    f = gateway.frappe
    try:
        result = layouts.load_layout(gateway, payload["name"], _write_enabled(gateway))
    except (f.PermissionError, f.DoesNotExistError):
        gateway.deny()
    except (ValueError, f.ValidationError):
        return _error(gateway, 422, "VALIDATION")
    except Exception:
        return _error(gateway, 503, "UNAVAILABLE")
    gateway.strip_message_channels()
    return result


def _write(gateway, payload, csrf_token, fields, action):
    _authorize(gateway, csrf_token, write=True, clinical_note_type_admin=True)
    if not isinstance(payload, dict) or payload.keys() != fields:
        return _error(gateway, 422, "VALIDATION")
    f = gateway.frappe
    try:
        result = action(gateway, **payload)
    except (layouts.LayoutConflict, f.TimestampMismatchError, f.DuplicateEntryError):
        gateway.rollback()
        return _error(gateway, 409, "OPERATION_CONFLICT")
    except (f.PermissionError, f.DoesNotExistError):
        gateway.rollback()
        gateway.deny()
    except (ValueError, f.ValidationError):
        gateway.rollback()
        return _error(gateway, 422, "VALIDATION")
    except layouts.LayoutUnavailable:
        gateway.rollback()
        return _error(gateway, 503, "UNAVAILABLE")
    except Exception:
        # Includes drift between native settings snapshots.
        result = None
    if result is None:
        gateway.rollback()
        return _error(gateway, 409, "WRITE_UNCERTAIN")
    gateway.strip_message_channels()
    return result


def create_layout(gateway, payload, csrf_token):
    return _write(gateway, payload, csrf_token, {"title", "format_data"}, layouts.create_layout)


def save_draft(gateway, payload, csrf_token):
    return _write(gateway, payload, csrf_token, {"name", "modified", "format_data"}, layouts.save_draft)


def apply_draft(gateway, payload, csrf_token):
    return _write(gateway, payload, csrf_token, {"name", "modified"}, layouts.apply_draft)
