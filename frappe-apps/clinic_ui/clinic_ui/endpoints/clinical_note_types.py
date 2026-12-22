"""Clinic Admin Clinical Note Type list and native create."""

import re

from clinic_ui.core.text import is_wire_safe_text
from clinic_ui.endpoints.clinical_master_forms import _authorize, _write_enabled

DOCTYPE = "Clinical Note Type"
FIELD = "clinical_note_type"
PAGE_SIZE = 20


def _safe_name(name):
    return is_wire_safe_text(name, 140) and "<" not in name and ">" not in name


def _error(gateway, status, code):
    gateway.strip_message_channels()
    return gateway.respond_write(status, {"code": code})


def list_note_types(gateway, payload, csrf_token):
    _authorize(gateway, csrf_token, clinical_note_type_admin=True)
    if not isinstance(payload, dict) or payload.keys() - {"page", "query"}:
        return _error(gateway, 422, "VALIDATION")
    page, query = payload.get("page"), payload.get("query", "")
    if type(page) is not int or page < 1 or not isinstance(query, str) or len(query) > 140:
        return _error(gateway, 422, "VALIDATION")
    query = query.strip(" ")
    if query and not _safe_name(query):
        return _error(gateway, 422, "VALIDATION")
    search = {}
    if query:
        literal = re.sub(r"([\\%_])", r"\\\1", query)
        search["filters"] = {FIELD: ("like", f"%{literal}%")}
    f = gateway.frappe
    try:
        gateway.require_clinical_note_type_permission("read")
        rows = f.get_list(
            DOCTYPE, fields=[FIELD], order_by=f"{FIELD} asc, name asc",
            limit_start=(page - 1) * PAGE_SIZE, limit_page_length=PAGE_SIZE + 1,
            **search,
        )
        names = [row.get(FIELD) for row in rows]
        if len(names) > PAGE_SIZE + 1 or not all(_safe_name(name) for name in names):
            return _error(gateway, 503, "UNAVAILABLE")
        can_create = _write_enabled(gateway)
        if can_create:
            try:
                gateway.require_clinical_note_type_permission("create")
            except f.PermissionError:
                can_create = False
    except f.PermissionError:
        gateway.deny()
    except Exception:
        return _error(gateway, 503, "UNAVAILABLE")

    gateway.strip_message_channels()
    return {
        "items": names[:PAGE_SIZE], "hasNext": len(names) > PAGE_SIZE,
        "canCreate": can_create,
    }


def _read_exact(gateway, name):
    rows = gateway.frappe.get_list(
        DOCTYPE, filters={"name": name, FIELD: name}, fields=["name", FIELD],
        limit_page_length=2,
    )
    return len(rows) == 1 and rows[0].get("name") == name and rows[0].get(FIELD) == name


def create_note_type(gateway, payload, csrf_token):
    _authorize(gateway, csrf_token, write=True, clinical_note_type_admin=True)
    value = payload.get("name") if isinstance(payload, dict) and payload.keys() == {"name"} else None
    name = value.strip() if isinstance(value, str) else None
    if not _safe_name(name):
        return _error(gateway, 422, "VALIDATION")

    f = gateway.frappe
    try:
        gateway.require_clinical_note_type_permission("read")
        gateway.require_clinical_note_type_permission("create")
        doc = gateway.insert_clinical_note_type(name)
    except (f.DuplicateEntryError, f.UniqueValidationError):
        # Verification must not see writes from the failed insert. Rollback
        # also releases actor locks, so re-establish authority before querying.
        gateway.rollback()
        _authorize(gateway, csrf_token, write=True, clinical_note_type_admin=True)
        try:
            gateway.require_clinical_note_type_permission("read")
            if _read_exact(gateway, name):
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

    try:
        if doc.name == name and _read_exact(gateway, name):
            gateway.strip_message_channels()
            return {"name": name}
    except Exception:
        pass
    gateway.rollback()
    return _error(gateway, 409, "WRITE_UNCERTAIN")
