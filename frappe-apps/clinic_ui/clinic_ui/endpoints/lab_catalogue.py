"""``POST`` read-only external Lab catalogue search and detail.

Both entry points are catalogue-only: they require the authenticated session,
the selected workspace and the explicit same-session CSRF token, then the
caller's own current native authority. No named role, write capability, feature
switch or catalogue mutation is involved, and no configuration value is
authority on its own. Discovery in the session payload never grants access;
every request re-establishes it.

Outcomes are separated deliberately:

- invalid input is the framework validation error,
- a lost or insufficient session/workspace/CSRF/native scope is the framework
  permission denial, identical for missing, unreadable and unsupported detail,
- an empty result is ``{"items": [], "hasNext": false}``,
- a mandatory native lookup that fails transiently, or a bounded read that
  cannot prove a complete page, is a sanitized ``UNAVAILABLE`` (503),
- every success clears the framework's message/debug channels first, so an
  optional denied pricing probe or a native notice can never ride along.
"""

from clinic_ui.core.policy import SUPPORTED_ROLE_CODES
from clinic_ui.core.text import is_wire_safe_text
from clinic_ui.endpoints import common, production_read
from clinic_ui.runtime.lab_catalogue import Catalogue, CatalogueUnavailable

MAX_QUERY_LENGTH = 140
MAX_PAGE = 50
MAX_NAME_LENGTH = 140
UNAVAILABLE = {"code": "UNAVAILABLE"}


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
    gateway.frappe.throw(
        "Invalid external lab catalogue fields.", gateway.frappe.ValidationError
    )


def _unavailable(gateway):
    gateway.strip_message_channels()
    return gateway.respond_write(503, dict(UNAVAILABLE))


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
        result = Catalogue(gateway).search(payload["query"], payload["page"])
    except CatalogueUnavailable:
        return _unavailable(gateway)
    except gateway.frappe.PermissionError:
        raise
    except Exception:
        return _unavailable(gateway)
    gateway.strip_message_channels()
    return result


def lab_details(gateway, payload, csrf_token):
    _authorize(gateway, csrf_token)
    if (
        not isinstance(payload, dict)
        or payload.keys() != {"name"}
        or not is_wire_safe_text(payload.get("name"), MAX_NAME_LENGTH)
    ):
        _invalid(gateway)
    try:
        result = Catalogue(gateway).detail(payload["name"])
    except CatalogueUnavailable:
        return _unavailable(gateway)
    except gateway.frappe.PermissionError:
        raise
    except Exception:
        return _unavailable(gateway)
    if result is None:
        gateway.deny()
    gateway.strip_message_channels()
    return result
