"""``GET /api/method/clinic_ui.api.directory.synthetic_patients``.

Frappe wraps the returned mapping as ``{"message": {"items": [...]}}``. The
method accepts no client input: the allowlist is server-owned site
configuration and each entry is checked against the current user's native read
permission before its display name is read.
"""

import frappe

from clinic_ui.endpoints import directory as directory_endpoint
from clinic_ui.runtime.frappe_gateway import Gateway


@frappe.whitelist(methods=["POST"])
def search_patients(**_form):
    flags = frappe.local.flags
    flags.clinic_ui_directory_search_success = False
    # Deliberately read JSON body only: Frappe's kwargs may combine URL
    # parameters and form fields, which would put search terms in the URL.
    try:
        body = frappe.request.get_json(silent=True)
    except Exception:
        body = None
    if not isinstance(body, dict):
        body = {}
    result = directory_endpoint.search_patients(
        Gateway(), body.get("query"), body.get("page", 0)
    )
    flags.clinic_ui_directory_search_success = True
    return result


@frappe.whitelist(methods=["GET"])
def synthetic_patients():
    return directory_endpoint.synthetic_patients(Gateway())
