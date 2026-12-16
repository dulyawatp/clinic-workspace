"""``POST`` read-only external Lab catalogue search and detail.

Both entry points are catalogue-only: they require the authenticated session,
the selected workspace and the explicit same-session CSRF token, then the
caller's own native document and field authority. No named role, write
capability, feature switch or catalogue mutation is involved. Discovery in the
session payload never grants access; every request rechecks it.

Outcomes are separated deliberately:

- invalid input is the framework validation error,
- a lost or insufficient session/workspace/CSRF/native scope is the framework
  permission denial, identical for missing, unreadable and unsupported detail,
- an empty result is ``{"items": [], "hasNext": false}``,
- a bounded read that cannot prove a complete page reports ``UNAVAILABLE``
  instead of a truncated page.
"""

from clinic_ui.core.policy import SUPPORTED_ROLE_CODES
from clinic_ui.core.text import is_wire_safe_text
from clinic_ui.endpoints import common, production_read
from clinic_ui.runtime.lab_catalogue import Catalogue, CatalogueUnavailable

MAX_QUERY_LENGTH = 140
MAX_PAGE = 50
MAX_NAME_LENGTH = 140


def _authorize(gateway, csrf_token):
    common.begin(gateway)
    if (
        production_read.authorize_if_selected(
            gateway, SUPPORTED_ROLE_CODES, begun=True, strict_selection=True
        )
        is None
    ):
        gateway.deny()
    if not gateway.csrf_token_valid(csrf_token):
        gateway.deny()


def _invalid(gateway):
    gateway.frappe.throw("Invalid external lab catalogue fields.", gateway.frappe.ValidationError)


def search_labs(gateway, payload, csrf_token):
    _authorize(gateway, csrf_token)
    if (
        not isinstance(payload, dict)
        or payload.keys() != {"query", "page"}
        or not is_wire_safe_text(payload.get("query"), MAX_QUERY_LENGTH)
        or isinstance(payload.get("page"), bool)
        or type(payload.get("page")) is not int
        or not 1 <= payload["page"] <= MAX_PAGE
    ):
        _invalid(gateway)
    try:
        return Catalogue(gateway).search(payload["query"], payload["page"])
    except CatalogueUnavailable:
        return gateway.respond_write(503, {"code": "UNAVAILABLE"})


def lab_details(gateway, payload, csrf_token):
    _authorize(gateway, csrf_token)
    if (
        not isinstance(payload, dict)
        or payload.keys() != {"name"}
        or not is_wire_safe_text(payload.get("name"), MAX_NAME_LENGTH)
    ):
        _invalid(gateway)
    result = Catalogue(gateway).detail(payload["name"])
    if result is None:
        gateway.deny()
    return result
