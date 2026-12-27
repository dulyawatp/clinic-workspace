"""Narrow Clinic Admin list and create for medical certificate formats."""

from clinic_ui.core.certificate_format import validate_config
from clinic_ui.core.certificate_publication import PREFIX as _LAYOUT_PREFIX, safe_title
from clinic_ui.core.text import is_wire_safe_text
from clinic_ui.endpoints.clinical_master_forms import _authorize, _write_enabled
from clinic_ui.runtime import certificate_formats as formats


def _error(gateway, status, code):
    gateway.strip_message_channels()
    return gateway.respond_write(status, {"code": code})


def list_formats(gateway, payload, csrf_token):
    # Deliberately reuse the fresh ADM gate that allows native master maintenance.
    _authorize(gateway, csrf_token, clinical_note_type_admin=True)
    if not isinstance(payload, dict) or payload.keys() - {"page", "query"}:
        return _error(gateway, 422, "VALIDATION")
    page, query = payload.get("page"), payload.get("query", "")
    if (
        type(page) is not int or page < 1 or type(query) is not str
        or len(query) > 140
    ):
        return _error(gateway, 422, "VALIDATION")
    if query:
        term = query.strip(" ")
        if not (is_wire_safe_text(term, 140) or safe_title(term.removeprefix(_LAYOUT_PREFIX))):
            return _error(gateway, 422, "VALIDATION")
    try:
        items, has_next = formats.list_formats(gateway, page, query)
        write_enabled = _write_enabled(gateway)
        if not write_enabled:
            items = [
                {**item, "canDisable": False} if item.get("kind") == "layout" else item
                for item in items
            ]
        can_create = False
        if write_enabled:
            try:
                can_create = formats.can_create(gateway)
            except gateway.frappe.PermissionError:
                pass
    except gateway.frappe.PermissionError:
        gateway.deny()
    except Exception:
        return _error(gateway, 503, "UNAVAILABLE")
    gateway.strip_message_channels()
    return {"items": items, "hasNext": has_next, "canCreate": can_create}


def create_format(gateway, payload, csrf_token):
    _authorize(gateway, csrf_token, write=True, clinical_note_type_admin=True)
    try:
        config = validate_config(
            payload["config"] if isinstance(payload, dict) and payload.keys() == {"config"} else None
        )
    except ValueError:
        return _error(gateway, 422, "VALIDATION")

    f = gateway.frappe
    try:
        result = formats.create_format(gateway, config)
    except (f.DuplicateEntryError, f.UniqueValidationError):
        gateway.rollback()
        # Fresh authority was locked in the rolled-back transaction.
        _authorize(gateway, csrf_token, write=True, clinical_note_type_admin=True)
        try:
            if formats.name_exists(gateway, config):
                return _error(gateway, 409, "OPERATION_CONFLICT")
        except f.PermissionError:
            gateway.deny()
        except Exception:
            pass
        return _error(gateway, 409, "WRITE_UNCERTAIN")
    except f.PermissionError:
        gateway.rollback()
        gateway.deny()
    except f.ValidationError:
        gateway.rollback()
        return _error(gateway, 422, "VALIDATION")
    except Exception:
        gateway.rollback()
        return _error(gateway, 409, "WRITE_UNCERTAIN")
    if result is None:
        gateway.rollback()
        return _error(gateway, 409, "WRITE_UNCERTAIN")
    gateway.strip_message_channels()
    return result
