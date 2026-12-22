"""Production doctor options for an exact saved linked encounter."""

from clinic_ui.core.text import is_wire_safe_text
from clinic_ui.endpoints import common, production_read
from clinic_ui.endpoints.linked_encounter import LinkedEncounterError
from clinic_ui.runtime import doctor_certificates, production_linked


def _error(gateway, status, code):
    gateway.strip_message_channels()
    return gateway.respond_write(status, {"code": code})


def options(gateway, payload, csrf_token):
    common.begin(gateway)
    production = production_read.authorize_if_selected(
        gateway, frozenset({"DOC"}), begun=True, strict_selection=True,
    )
    if production is None or not gateway.csrf_token_valid(csrf_token):
        gateway.deny()

    if not isinstance(payload, dict) or payload.keys() - {"appointment", "encounter", "page", "query"}:
        return _error(gateway, 422, "VALIDATION")
    appointment, encounter, page = (payload.get(key) for key in ("appointment", "encounter", "page"))
    query = payload.get("query", "")
    if (
        not is_wire_safe_text(appointment, 140) or not is_wire_safe_text(encounter, 140)
        or type(page) is not int or page < 1 or type(query) is not str or len(query) > 140
        or (query and not is_wire_safe_text(query.strip(" "), 140))
    ):
        return _error(gateway, 422, "VALIDATION")

    actor = production[1].user
    try:
        context, _patient_ref = production_linked.read_context(gateway, appointment, actor)
        current = gateway.linked_find(context)
        # Native linked_find checks the saved document's read access and visit identity.
        if current is None or current["id"] != encounter or current["docstatus"] not in (0, 1):
            raise LinkedEncounterError("linked visit unavailable")
        items, has_next = doctor_certificates.list_formats(gateway, actor, page, query)
    except (LinkedEncounterError, gateway.frappe.PermissionError, gateway.frappe.DoesNotExistError):
        gateway.deny()
    except Exception:
        return _error(gateway, 503, "UNAVAILABLE")
    gateway.strip_message_channels()
    return {
        "appointment": appointment, "encounter": encounter, "page": page,
        "items": items, "hasNext": has_next,
    }
