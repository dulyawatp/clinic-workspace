"""Narrow Clinic Admin writes for native certificate access."""

from clinic_ui.core.certificate_format import format_name, validate_config
from clinic_ui.core.text import is_wire_safe_text
from clinic_ui.endpoints.certificate_formats import _error
from clinic_ui.endpoints.clinical_master_forms import _authorize
from clinic_ui.runtime import certificate_access as access
from clinic_ui.runtime.certificate_publication import check_name


def _write(gateway, operation, *args):
    f = gateway.frappe
    try:
        result = operation(gateway, *args)
    except f.PermissionError:
        gateway.rollback()
        gateway.deny()
    except f.ValidationError:
        gateway.rollback()
        return _error(gateway, 422, "VALIDATION")
    except access.OperationConflict:
        gateway.rollback()
        return _error(gateway, 409, "OPERATION_CONFLICT")
    except Exception:
        gateway.rollback()
        return _error(gateway, 503, "UNAVAILABLE")
    gateway.strip_message_channels()
    return result


def share_format(gateway, payload, csrf_token):
    _authorize(gateway, csrf_token, write=True, clinical_note_type_admin=True)
    if not isinstance(payload, dict):
        return _error(gateway, 422, "VALIDATION")
    keys = payload.keys()
    if keys == {"doctor", "format", "config"}:
        doctor, name = payload["doctor"], payload["format"]
        try:
            config = validate_config(payload["config"])
        except ValueError:
            return _error(gateway, 422, "VALIDATION")
        if not is_wire_safe_text(doctor) or config != payload["config"] or name != format_name(config):
            return _error(gateway, 422, "VALIDATION")
        return _write(gateway, access.share_format, doctor, name, config)
    if keys == {"doctor", "format", "kind", "modified"}:
        doctor, name, kind, modified = (
            payload[key] for key in ("doctor", "format", "kind", "modified")
        )
        try:
            check_name(name)
        except ValueError:
            return _error(gateway, 422, "VALIDATION")
        if (
            kind != "layout"
            or not is_wire_safe_text(doctor)
            or not is_wire_safe_text(modified, 80)
        ):
            return _error(gateway, 422, "VALIDATION")
        return _write(gateway, access.share_layout, doctor, name, modified)
    return _error(gateway, 422, "VALIDATION")


def create_cashier_group(gateway, payload, csrf_token):
    _authorize(gateway, csrf_token, write=True, clinical_note_type_admin=True)
    if not isinstance(payload, dict) or payload.keys() != {"members"}:
        return _error(gateway, 422, "VALIDATION")
    members = payload["members"]
    if (
        not isinstance(members, list) or not members
        or not all(is_wire_safe_text(member) for member in members)
        or len(members) != len(set(members))
    ):
        return _error(gateway, 422, "VALIDATION")
    return _write(gateway, access.create_cashier_group, sorted(members))
