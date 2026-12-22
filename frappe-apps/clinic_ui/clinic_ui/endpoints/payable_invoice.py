"""Permission-filtered search for the Cashier payable invoice list."""

import re

from clinic_ui.endpoints import common, production_read
from clinic_ui.runtime.production_read_gateway import _projected_fields_readable


DOCTYPE = "Sales Invoice"
PAGE_LENGTH = 26
CORE_DOCFIELDS = ("customer", "posting_date", "currency", "grand_total", "outstanding_amount")
# Frappe projects name and docstatus as standard columns, not DocFields.
CORE_FIELDS = ("name", *CORE_DOCFIELDS, "docstatus")


def search(gateway, body, csrf):
    common.begin(gateway)
    try:
        selected = production_read.authorize_if_selected(
            gateway, ("CAS",), begun=True, strict_selection=True,
        )
        if selected is None:
            # Only the non-production lane may use legacy workspace authority.
            view = gateway.current_session
            common.require_authorized_session(gateway, view)
            headers = gateway.frappe.local.request.headers
            if headers.get("X-Clinic-Workspace") != "CAS":
                gateway.deny()
            settings = common.settings_or_deny(gateway)
            # Explicit workspace makes the legacy role gate require a matching epoch.
            common.role_or_deny(gateway, view, settings, ("CAS",))
            production_read.require_browser_session(gateway, view)
        if gateway.csrf_token_valid(csrf):
            result = _search(gateway, body)
            if result is not None:
                gateway.suppress_traceback()
                return result
    except Exception:
        # Native permission/query failures can carry private details.
        pass
    gateway.deny()


def _search(gateway, body):
    if not isinstance(body, dict) or body.keys() - {"search", "offset", "currency"}:
        return None
    term, offset = body.get("search"), body.get("offset")
    currency = body.get("currency")
    if (
        not isinstance(term, str) or not 1 <= len(term) <= 1024 or term.strip() != term
        or type(offset) is not int or offset < 0
        or ("currency" in body and (
            not isinstance(currency, str) or not re.fullmatch(r"[A-Z]{3}", currency)
        ))
    ):
        return None
    if (
        not gateway.frappe.has_permission(DOCTYPE, ptype="read")
        or not _projected_fields_readable(gateway, DOCTYPE, CORE_DOCFIELDS)
    ):
        return None

    customer_name_search = _projected_fields_readable(gateway, DOCTYPE, ("customer_name",))
    optional_fields = ["customer_name"] if customer_name_search else []
    fields = [*CORE_FIELDS[:2], *optional_fields, *CORE_FIELDS[2:]]
    search_fields = ["name", "customer", *optional_fields]
    literal = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    filters = [["docstatus", "=", 1], ["outstanding_amount", ">", 0]]
    if currency is not None:
        filters.append(["currency", "=", currency])
    rows = gateway.frappe.get_list(
        DOCTYPE,
        fields=fields,
        filters=filters,
        or_filters=[[field, "like", f"%{literal}%"] for field in search_fields],
        order_by="posting_date desc, name desc",
        limit_start=offset,
        limit_page_length=PAGE_LENGTH,
    )
    required, projected = set(CORE_FIELDS), set(fields)
    if (
        not isinstance(rows, list) or len(rows) > PAGE_LENGTH
        or any(not isinstance(row, dict) or not required <= row.keys() <= projected for row in rows)
    ):
        return None
    return {"data": rows, "customerNameSearch": customer_name_search}
