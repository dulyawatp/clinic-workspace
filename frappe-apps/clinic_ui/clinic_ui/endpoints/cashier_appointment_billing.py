"""Read-only Cashier queue and native review for one appointment.

``queue`` pages native-readable appointment candidates under strict enrolled
``CAS`` authority. ``review`` accepts exactly one ``appointment_ref`` plus the
existing session/CSRF headers. An unreadable or unknown reference is denied
without revealing whether a visit exists. A readable appointment returns
``state: "unavailable"`` while native pricing cannot be run without writes.
``source_review`` separately exposes only exact consultation/linked-lab source
facts; its completeness does not extend to all visit services or collectibility.
``posted`` reads stored charge facts for one explicitly selected invoice.
"""

from clinic_ui.core import appointment_write
from clinic_ui.core.policy import INVOICE_ROLE_CODES
from clinic_ui.core.text import is_valid_text
from clinic_ui.endpoints import common, production_read
from clinic_ui.endpoints.linked_encounter import LinkedEncounterError
from clinic_ui.runtime import cashier_appointment_billing as runtime
from clinic_ui.runtime import cashier_posted_charges
from clinic_ui.runtime.production_read_gateway import exact_readable

MAX_IDENTIFIER_LENGTH = 140


def _enrolled_cashier(gateway, *, begun):
    production = production_read.authorize_if_selected(
        gateway, INVOICE_ROLE_CODES, begun=begun, strict_selection=True
    )
    if production is None:
        gateway.deny()
    settings, view, role = production
    if role not in INVOICE_ROLE_CODES:
        gateway.deny()
    return settings, view, role


def _offset(gateway, offset):
    if isinstance(offset, bool):
        gateway.deny()
        return 0
    if isinstance(offset, int):
        value = offset
    elif (
        isinstance(offset, str)
        and offset.isascii()
        and offset.isdecimal()
        and len(offset) <= 7
    ):
        value = int(offset)
    else:
        gateway.deny()
        return 0
    if not 0 <= value <= runtime.MAX_QUEUE_OFFSET:
        gateway.deny()
    return value


def _appointment_ref(gateway, body):
    if not isinstance(body, dict) or set(body) != {"appointment_ref"}:
        gateway.deny()
    value = body["appointment_ref"]
    if (
        not isinstance(value, str)
        or not is_valid_text(value, MAX_IDENTIFIER_LENGTH)
        or value != value.strip()
    ):
        gateway.deny()
    return value


def _appointment_number(gateway, body):
    if not isinstance(body, dict) or set(body) != {"appointment_number"}:
        gateway.deny()
    value = body["appointment_number"]
    if (
        not isinstance(value, str)
        or not is_valid_text(value, MAX_IDENTIFIER_LENGTH)
        or value != value.strip()
        or appointment_write.is_alias_shaped(value)
    ):
        gateway.deny()
    return value


def queue(gateway, offset=0):
    """Return ``{rows, next_offset}`` for the strict enrolled Cashier."""

    common.begin(gateway)
    settings, view, _role = _enrolled_cashier(gateway, begun=True)
    position = _offset(gateway, offset)
    # No native invoice authority means no clinical discovery at all.
    if gateway.native_finance_can_write("Sales Invoice") is not True:
        gateway.deny()
    try:
        rows, next_offset = runtime.queue_page(gateway, position)
    except LinkedEncounterError:
        gateway.deny()
        return {"rows": [], "next_offset": None}
    return {"rows": rows, "next_offset": next_offset}


def review(gateway, body, csrf_token=None):
    """Resolve one exact appointment; never run write-capable preview code."""

    common.begin(gateway)
    settings, view, _role = _enrolled_cashier(gateway, begun=True)
    if not gateway.csrf_token_valid(csrf_token):
        gateway.deny()
    appointment_ref = _appointment_ref(gateway, body)
    if gateway.native_finance_can_write("Sales Invoice") is not True:
        gateway.deny()
    try:
        runtime.resolve_visit(gateway, settings, view.user, appointment_ref)
    except LinkedEncounterError:
        gateway.deny()
        return {"appointment_ref": appointment_ref, "state": "unavailable"}
    # Marley maps charges through ERPNext get_item_details, which can insert or
    # update Item Price even on an unnamed invoice. Do not enumerate billables.
    return {"appointment_ref": appointment_ref, "state": "unavailable"}


def source_review(gateway, body, csrf_token=None):
    """Return selected-visit source facts, never the priced monetary review."""

    common.begin(gateway)
    _settings, _view, _role = _enrolled_cashier(gateway, begun=True)
    if not gateway.csrf_token_valid(csrf_token):
        gateway.deny()
    appointment_number = _appointment_number(gateway, body)
    try:
        return runtime.read_source_review(
            gateway, appointment_number
        )
    except LinkedEncounterError:
        gateway.deny()
        return {"appointment_number": appointment_number, "state": "unknown",
                "completeness": "unknown",
                "scope": ["consultation", "linked_encounter_labs"],
                "sources": []}
    except Exception:
        return {
            "appointment_number": appointment_number,
            "state": "unknown",
            "completeness": "unknown",
            "scope": ["consultation", "linked_encounter_labs"],
            "sources": [],
        }


def posted(gateway, invoice_id=None):
    """Return stored single-invoice facts or a generic unavailable response."""

    common.begin(gateway)
    _enrolled_cashier(gateway, begun=True)
    try:
        appointment = cashier_posted_charges.posted_invoice_appointment(gateway, invoice_id)
        if appointment is None or not exact_readable(gateway, "Patient Appointment", appointment):
            return {"state": "unavailable"}
        # Native link from the invoice, not a workspace alias. The adapter
        # rechecks the loaded appointment and every invoice row under actor ACL.
        projection = cashier_posted_charges.read_posted_charges(
            gateway, {"appointment": appointment}, invoice_id,
        )
        if projection is None:
            return {"state": "unavailable"}
        return {"state": "ready", **projection}
    finally:
        gateway.suppress_traceback()
