"""Ordinary-session Doctor publish and exact-visit Cashier snapshot read."""

from clinic_ui.core.text import is_valid_text
from clinic_ui.endpoints import common, production_read
from clinic_ui.endpoints.linked_encounter import LinkedEncounterError
from clinic_ui.runtime import doctor_billing_handoff_source as source
from clinic_ui.runtime.cashier_billing_handoff_store import BillingHandoffStore

_MAX_IDENTIFIER_LENGTH = 140


def _store(gateway):
    try:
        connection = gateway.frappe.db._conn
        if connection is None:
            raise ValueError()
        return BillingHandoffStore(connection)
    except Exception:
        gateway.deny()


def _text(gateway, value):
    if (
        not isinstance(value, str)
        or not is_valid_text(value, _MAX_IDENTIFIER_LENGTH)
        or value != value.strip()
    ):
        gateway.deny()
    return value


def _publish_body(gateway, body):
    if not isinstance(body, dict) or set(body) != {"appointment_number"}:
        gateway.deny()
    return _text(gateway, body["appointment_number"])


def _read_body(gateway, body):
    if not isinstance(body, dict) or set(body) != {"appointment_number"}:
        gateway.deny()
    return _text(gateway, body["appointment_number"])


def publish(gateway, body, csrf_token=None):
    """Publish one authorized completed-visit snapshot; never alter clinical docs."""
    common.begin(gateway)
    if not gateway.csrf_token_valid(csrf_token):
        gateway.deny()
    appointment_number = _publish_body(gateway, body)
    try:
        handoff = source.publish_shared_completed_encounter(
            gateway, appointment_number
        )
        result = _store(gateway).create_or_replay(handoff)
        if result.outcome not in ("created", "replayed"):
            gateway.deny()
        return {
            "appointment_number": appointment_number,
            "state": "published",
            "outcome": result.outcome,
        }
    except Exception:
        gateway.deny()
        return {"appointment_number": appointment_number, "state": "unavailable"}


def read(gateway, body, csrf_token=None):
    """Read one exact shared company snapshot for the current CAS scope."""
    common.begin(gateway)
    if not gateway.csrf_token_valid(csrf_token):
        gateway.deny()
    appointment_number = _read_body(gateway, body)
    selected = production_read.authorize_if_selected(
        gateway, frozenset({"CAS"}), begun=True, strict_selection=True
    )
    if (
        not isinstance(selected, tuple)
        or len(selected) < 3
        or selected[2] != "CAS"
        or not isinstance(getattr(selected[1], "user", None), str)
    ):
        gateway.deny()
    current_user = selected[1].user
    try:
        recipient = source.authorize_shared_handoff_scope(gateway, current_user)
        handoff = _store(gateway).read_shared_visit(recipient, appointment_number)
        if handoff is None:
            return {"state": "unavailable"}
        if (
            handoff.site != gateway.site
            or handoff.appointment_number != appointment_number
            or handoff.recipient_user != recipient["company"]
            or handoff.recipient_role_code != "CAS_SHARED"
            or recipient.get("user") != current_user
            or recipient.get("role_code") != "CAS"
            or recipient.get("site") != gateway.site
            or recipient.get("company") != handoff.company
            or recipient.get("authorized") is not True
        ):
            gateway.deny()
        return {"state": "ready", **_shared_projection(handoff)}
    except LinkedEncounterError:
        gateway.deny()
        return {"state": "unavailable"}
    except Exception:
        gateway.deny()
        return {"state": "unavailable"}


def _shared_projection(handoff):
    return {
        "appointment_number": handoff.appointment_number,
        "rows": [
            {
                "kind": row.kind,
                "service_display": row.service_display,
                "quantity": row.quantity,
                "billing_status_at_snapshot": row.billing_status_at_snapshot,
                "state": row.state,
            }
            for row in handoff.rows
        ],
    }


def queue(gateway, body, csrf_token=None):
    """Read a deterministic, bounded company-wide shared billing queue."""
    common.begin(gateway)
    if not gateway.csrf_token_valid(csrf_token):
        gateway.deny()
    if not isinstance(body, dict) or body:
        gateway.deny()
    selected = production_read.authorize_if_selected(
        gateway, frozenset({"CAS"}), begun=True, strict_selection=True
    )
    if (
        not isinstance(selected, tuple)
        or len(selected) < 3
        or selected[2] != "CAS"
        or not isinstance(getattr(selected[1], "user", None), str)
    ):
        gateway.deny()
    try:
        recipient = source.authorize_shared_handoff_scope(
            gateway, selected[1].user
        )
        handoffs, truncated = _store(gateway).read_shared_queue(recipient)
        return {
            "state": "ready",
            "items": [
                {
                    "appointment_number": handoff.appointment_number,
                    "rows": _shared_projection(handoff)["rows"],
                }
                for handoff in handoffs
            ],
            "limit": 50,
            "truncated": truncated,
        }
    except LinkedEncounterError:
        gateway.deny()
        return {"state": "unavailable", "items": [], "limit": 50, "truncated": False}
    except Exception:
        gateway.deny()
        return {"state": "unavailable", "items": [], "limit": 50, "truncated": False}
