"""Enrolled production PO draft form, edit and submit actions."""

from datetime import datetime

from clinic_ui.core import purchase_contract
from clinic_ui.core.policy import PO_ROLE_CODES
from clinic_ui.core.text import is_valid_text
from clinic_ui.endpoints import production_read
from clinic_ui.endpoints.purchase_write import _rollback_or_raise

PURCHASE_ORDER = "Purchase Order"
HTTP_UNPROCESSABLE = 422
HTTP_CONFLICT = 409
VALIDATION_CODE = "VALIDATION"
STALE_CODE = "STALE_VERSION"
UNCERTAIN_CODE = "WRITE_UNCERTAIN"
MASKED = "XXXXXXXX"
_WRITE_FLAG = "clinic_ui_production_purchase_write_enabled"


def enrolled_actions_enabled(gateway, role, action):
    """Readiness gate for production bootstrap capability reporting."""
    if role not in PO_ROLE_CODES or action not in ("edit", "submit"):
        return False
    try:
        if not (
            gateway.setting(_WRITE_FLAG) is True
            and gateway.native_purchase_boundary_problem() is None
            and gateway.native_purchase_draft_install_problem() is None
        ):
            return False
        permissions = ["read", "write"]
        if action == "submit":
            permissions.append("submit")
        return all(
            gateway.frappe.has_permission(PURCHASE_ORDER, ptype=permission)
            is True
            for permission in permissions
        )
    except Exception:
        return False


def _authorize(gateway, *, action, write, csrf_token=None):
    selected = production_read.authorize_if_selected(
        gateway,
        PO_ROLE_CODES,
        strict_selection=True,
        current_actor=write,
    )
    if selected is None:
        gateway.deny()
    settings, view, role = selected
    if (
        role not in PO_ROLE_CODES
        or not enrolled_actions_enabled(gateway, role, action)
        or (write and not gateway.csrf_token_valid(csrf_token))
    ):
        gateway.deny()
    return settings, view, role


def _text(value, maximum=140):
    return (
        isinstance(value, str)
        and is_valid_text(value, maximum)
        and value
        and value == value.strip()
    )


def _number(value, *, maximum):
    try:
        return purchase_contract._require_number(
            value,
            "value",
            minimum=0.0,
            maximum=maximum,
            exclusive_minimum=True,
        )
    except purchase_contract.PurchaseContractError:
        raise


def _get_doc(gateway, name, *, for_update=False):
    return gateway.frappe.get_doc(
        PURCHASE_ORDER, name, **({"for_update": True} if for_update else {})
    )


def _doc_identity(doc, name):
    return (
        getattr(doc, "doctype", None) == PURCHASE_ORDER
        and getattr(doc, "name", None) == name
    )


def _native_version(value):
    if isinstance(value, datetime):
        try:
            value = value.isoformat(sep=" ", timespec="microseconds")
        except (TypeError, ValueError):
            return None
    return value if _text(value, 40) else None


def _owned_line(row, purchase_order):
    return (
        getattr(row, "parent", None) == purchase_order
        and getattr(row, "parenttype", None) == PURCHASE_ORDER
        and getattr(row, "parentfield", None) == "items"
    )


def _read_form(doc, name):
    doc.check_permission("read")
    doc.apply_fieldlevel_read_permissions()
    modified = _native_version(getattr(doc, "modified", None))
    supplier = getattr(doc, "supplier", None)
    rows = getattr(doc, "items", None)
    docstatus = getattr(doc, "docstatus", None)
    if (
        not _doc_identity(doc, name)
        or not _text(modified, 40)
        or not _text(supplier)
        or supplier == MASKED
        or type(docstatus) is not int
        or docstatus != 0
        or not isinstance(rows, (list, tuple))
        or not rows
        or len(rows) > purchase_contract.MAX_ROWS
    ):
        return None
    items = []
    seen = set()
    for row in rows:
        line_id = getattr(row, "name", None)
        item_code = getattr(row, "item_code", None)
        qty = getattr(row, "qty", None)
        rate = getattr(row, "rate", None)
        if (
            not _text(line_id)
            or line_id == MASKED
            or line_id in seen
            or not _owned_line(row, name)
            or not _text(item_code)
            or item_code == MASKED
            or qty == MASKED
            or rate == MASKED
        ):
            return None
        try:
            safe_qty = _number(qty, maximum=purchase_contract.MAX_QTY)
            safe_rate = _number(rate, maximum=purchase_contract.MAX_RATE)
        except purchase_contract.PurchaseContractError:
            return None
        seen.add(line_id)
        items.append(
            {
                "line_id": line_id,
                "item_code": item_code,
                "qty": safe_qty,
                "rate": safe_rate,
            }
        )
    return {
        "purchase_order": name,
        "modified": modified,
        "docstatus": 0,
        "supplier": supplier,
        "items": items,
    }


def form(gateway, purchase_order):
    _authorize(gateway, action="edit", write=False)
    if not _text(purchase_order):
        gateway.deny()
    try:
        doc = _get_doc(gateway, purchase_order)
        result = _read_form(doc, purchase_order)
    except Exception:
        gateway.deny()
    if result is None:
        gateway.deny()
    return result


def _validate_version(value):
    return _text(value, 40)


def _validate_edit_body(body):
    if not isinstance(body, dict) or set(body) != {
        "purchase_order",
        "modified",
        "items",
    }:
        return None
    if not _text(body.get("purchase_order")) or not _validate_version(
        body.get("modified")
    ):
        return None
    rows = body.get("items")
    if (
        not isinstance(rows, list)
        or not rows
        or len(rows) > purchase_contract.MAX_ROWS
    ):
        return None
    normalized = {}
    for row in rows:
        if (
            not isinstance(row, dict)
            or set(row) != {"line_id", "qty", "rate"}
            or not _text(row.get("line_id"))
            or row["line_id"] in normalized
        ):
            return None
        try:
            normalized[row["line_id"]] = (
                _number(row["qty"], maximum=purchase_contract.MAX_QTY),
                _number(row["rate"], maximum=purchase_contract.MAX_RATE),
            )
        except purchase_contract.PurchaseContractError:
            return None
    return body["purchase_order"], body["modified"], normalized


def _write_error(gateway, status, code):
    return gateway.respond_write(status, {"code": code})


def _load_locked(gateway, name, *, permission):
    doc = _get_doc(gateway, name, for_update=True)
    doc.check_permission("read")
    doc.check_permission("write")
    if permission == "submit":
        doc.check_permission("submit")
    return doc


def save(gateway, body, csrf_token=None):
    _authorize(gateway, action="edit", write=True, csrf_token=csrf_token)
    parsed = _validate_edit_body(body)
    if parsed is None:
        return _write_error(gateway, HTTP_UNPROCESSABLE, VALIDATION_CODE)
    name, modified, edits = parsed
    try:
        doc = _load_locked(gateway, name, permission="write")
    except Exception:
        gateway.deny()
    if not _doc_identity(doc, name):
        gateway.deny()
    if (
        type(getattr(doc, "docstatus", None)) is not int
        or getattr(doc, "docstatus", None) != 0
        or _native_version(getattr(doc, "modified", None)) != modified
    ):
        return _write_error(gateway, HTTP_CONFLICT, STALE_CODE)
    rows = getattr(doc, "items", None)
    if not isinstance(rows, (list, tuple)) or len(rows) != len(edits):
        return _write_error(gateway, HTTP_UNPROCESSABLE, VALIDATION_CODE)
    native_rows = {}
    for row in rows:
        row_id = getattr(row, "name", None)
        if (
            not _text(row_id)
            or row_id in native_rows
            or not _owned_line(row, name)
        ):
            return _write_error(gateway, HTTP_UNPROCESSABLE, VALIDATION_CODE)
        native_rows[row_id] = row
    if set(edits) != set(native_rows):
        return _write_error(gateway, HTTP_UNPROCESSABLE, VALIDATION_CODE)
    for row_id, (qty, rate) in edits.items():
        native_rows[row_id].qty = qty
        native_rows[row_id].rate = rate
    try:
        gateway.save_locked_purchase_order_draft(doc)
        readback = _get_doc(gateway, name, for_update=True)
        result = _read_form(readback, name)
        if (
            result is None
            or result["docstatus"] != 0
            or result["modified"] == modified
            or result["supplier"] != getattr(doc, "supplier", None)
            or {line["line_id"] for line in result["items"]} != set(native_rows)
            or any(
                (line["qty"], line["rate"]) != edits[line["line_id"]]
                for line in result["items"]
            )
            or any(
                line["item_code"]
                != getattr(native_rows[line["line_id"]], "item_code", None)
                for line in result["items"]
            )
        ):
            raise RuntimeError("native PO draft readback mismatch")
    except Exception as error:
        _rollback_or_raise(gateway)
        if isinstance(error, getattr(gateway.frappe, "PermissionError", ())):
            gateway.deny()
        if isinstance(error, getattr(gateway.frappe, "ValidationError", ())):
            return _write_error(gateway, HTTP_UNPROCESSABLE, VALIDATION_CODE)
        return _write_error(gateway, HTTP_CONFLICT, UNCERTAIN_CODE)
    try:
        gateway.commit()
    except Exception:
        _rollback_or_raise(gateway)
        return _write_error(gateway, HTTP_CONFLICT, UNCERTAIN_CODE)
    gateway.strip_message_channels()
    return result


def submit(gateway, body, csrf_token=None):
    _authorize(gateway, action="submit", write=True, csrf_token=csrf_token)
    if (
        not isinstance(body, dict)
        or set(body) != {"purchase_order", "modified"}
        or not _text(body.get("purchase_order"))
        or not _validate_version(body.get("modified"))
    ):
        return _write_error(gateway, HTTP_UNPROCESSABLE, VALIDATION_CODE)
    name, modified = body["purchase_order"], body["modified"]
    try:
        doc = _load_locked(gateway, name, permission="submit")
    except Exception:
        gateway.deny()
    if not _doc_identity(doc, name):
        gateway.deny()
    if (
        type(getattr(doc, "docstatus", None)) is not int
        or getattr(doc, "docstatus", None) != 0
        or _native_version(getattr(doc, "modified", None)) != modified
    ):
        return _write_error(gateway, HTTP_CONFLICT, STALE_CODE)
    try:
        gateway.submit_locked_purchase_order(doc)
        readback = _get_doc(gateway, name, for_update=True)
        readback.check_permission("read")
        if _doc_identity(readback, name) is not True:
            raise RuntimeError("native PO identity changed")
        readback.apply_fieldlevel_read_permissions()
        new_modified = _native_version(getattr(readback, "modified", None))
        docstatus = getattr(readback, "docstatus", None)
        if (
            not _validate_version(new_modified)
            or new_modified == modified
            or type(docstatus) is not int
            or docstatus != 1
        ):
            raise RuntimeError("native PO submit readback mismatch")
        result = {
            "purchase_order": name,
            "modified": new_modified,
            "docstatus": 1,
        }
    except Exception as error:
        _rollback_or_raise(gateway)
        if isinstance(error, getattr(gateway.frappe, "PermissionError", ())):
            gateway.deny()
        if isinstance(error, getattr(gateway.frappe, "ValidationError", ())):
            return _write_error(gateway, HTTP_UNPROCESSABLE, VALIDATION_CODE)
        return _write_error(gateway, HTTP_CONFLICT, UNCERTAIN_CODE)
    try:
        gateway.commit()
    except Exception:
        _rollback_or_raise(gateway)
        return _write_error(gateway, HTTP_CONFLICT, UNCERTAIN_CODE)
    gateway.strip_message_channels()
    return result
