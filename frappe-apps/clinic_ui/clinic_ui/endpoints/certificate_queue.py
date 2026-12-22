"""Narrow production cashier reads of released certificates."""

import re
from datetime import date

from clinic_ui.endpoints import common, production_read
from clinic_ui.runtime.certificate_access import UnverifiedAccess

_QUERY = re.compile(r"[0-9a-fA-F]{1,32}")
_CERTIFICATE = re.compile(r"[0-9a-f]{32}")


def _authorize(gateway, csrf_token):
    common.begin(gateway)
    production = production_read.authorize_if_selected(
        gateway, frozenset({"CAS"}), begun=True, strict_selection=True,
    )
    if production is None or not gateway.csrf_token_valid(csrf_token):
        gateway.deny()
    return production[1].user


def _error(gateway, status, code):
    gateway.strip_message_channels()
    return gateway.respond_write(status, {"code": code})


def _valid_date(value):
    if type(value) is not str or len(value) != 10:
        return False
    try:
        return date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def list_queue(gateway, payload, csrf_token):
    actor = _authorize(gateway, csrf_token)
    if not isinstance(payload, dict) or payload.keys() - {"page", "query", "date"}:
        return _error(gateway, 422, "VALIDATION")
    page, query, day = payload.get("page"), payload.get("query", ""), payload.get("date", "")
    if (
        type(page) is not int or page < 1
        or ("query" in payload and (type(query) is not str or not _QUERY.fullmatch(query)))
        or ("date" in payload and not _valid_date(day))
    ):
        return _error(gateway, 422, "VALIDATION")
    try:
        from clinic_ui.runtime.certificate_queue import QueueSearchTooBroad, list_queue as read_queue

        try:
            result = read_queue(gateway, actor, page, query.lower(), day)
        except QueueSearchTooBroad:
            result = {"page": page, "narrowSearch": True}
    except (UnverifiedAccess, gateway.frappe.PermissionError):
        gateway.deny()
    except Exception:
        return _error(gateway, 503, "UNAVAILABLE")
    gateway.strip_message_channels()
    return result


def open_pdf(gateway, payload, csrf_token, audit):
    actor = _authorize(gateway, csrf_token)
    if not isinstance(payload, dict) or payload.keys() != {"certificate"}:
        return _error(gateway, 422, "VALIDATION")
    certificate = payload["certificate"]
    if type(certificate) is not str or not _CERTIFICATE.fullmatch(certificate):
        return _error(gateway, 422, "VALIDATION")
    f = gateway.frappe
    try:
        from clinic_ui.runtime.certificate_queue import open_pdf as read_pdf

        file_id, pdf = read_pdf(gateway, actor, certificate)
    except (UnverifiedAccess, f.PermissionError, f.DoesNotExistError):
        gateway.deny()
    except Exception:
        return _error(gateway, 503, "UNAVAILABLE")
    if not isinstance(pdf, bytes) or not pdf:
        return _error(gateway, 503, "UNAVAILABLE")
    try:
        audit(doctype="File", document=file_id, file_type="PDF", method="Download",
              page="Clinic Certificate Queue")
    except Exception:
        return _error(gateway, 503, "UNAVAILABLE")
    gateway.strip_message_channels()
    return pdf
