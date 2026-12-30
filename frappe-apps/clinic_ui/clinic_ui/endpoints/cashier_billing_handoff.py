"""Ordinary-session Doctor publish and exact-visit Cashier read and pricing."""

import re

from clinic_ui.core.text import is_valid_text
from clinic_ui.endpoints import common, production_read
from clinic_ui.endpoints.linked_encounter import LinkedEncounterError
from clinic_ui.runtime import doctor_billing_handoff_source as source
from clinic_ui.runtime.cashier_billing_handoff_store import BillingHandoffStore

_MAX_IDENTIFIER_LENGTH = 140
_MONEY = re.compile(r"(?:0|[1-9][0-9]*)\.[0-9]{2}")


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


def _authorized_shared_handoff(gateway, body, csrf_token):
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
            return None
        mismatched = (
            handoff.site != gateway.site
            or handoff.appointment_number != appointment_number
            or handoff.recipient_user != recipient["company"]
            or handoff.recipient_role_code != "CAS_SHARED"
            or recipient.get("user") != current_user
            or recipient.get("role_code") != "CAS"
            or recipient.get("site") != gateway.site
            or recipient.get("company") != handoff.company
            or recipient.get("authorized") is not True
        )
    except Exception as exc:
        if gateway.is_native_permission_denial(exc):
            raise
        gateway.deny()
        return None
    if mismatched:
        gateway.deny()
    return handoff


def read(gateway, body, csrf_token=None):
    """Read one exact shared company snapshot for the current CAS scope."""
    handoff = _authorized_shared_handoff(gateway, body, csrf_token)
    if handoff is None:
        return {"state": "unavailable"}
    try:
        return {"state": "ready", **_shared_projection(handoff)}
    except Exception:
        gateway.deny()
        return {"state": "unavailable"}


def _positive_money(value):
    return (
        isinstance(value, str) and value != "0.00" and _MONEY.fullmatch(value) is not None
    )


def _complete_mixed_snapshot(rows):
    consultations = 0
    for row in rows:
        # Storage already validates the format of any present label and quantity.
        if row.service_display is None or row.quantity is None:
            return False
        if row.kind == "consultation":
            # The resolver verifies the native charge; no billing status is stored.
            if row.state != "unknown" or row.billing_status_at_snapshot is not None or row.quantity != 1:
                return False
            consultations += 1
        elif (
            row.kind not in ("lab", "medication", "procedure")
            or (
                row.state != "snapshot"
                and not (row.kind == "medication" and row.state == "no_charge")
            )
            or row.billing_status_at_snapshot != "Pending"
            or (row.kind == "medication" and row.stock_uom is None)
            or (row.kind == "procedure" and row.quantity != 1)
        ):
            return False
    return consultations == 1


def estimate(gateway, body, csrf_token=None):
    """Price every row of the currently authorized shared snapshot, without writes."""
    return _price_shared_handoff(gateway, body, csrf_token, native_mapping=False)


def preview(gateway, body, csrf_token=None):
    """Review native invoice prices for the authorized shared snapshot."""
    return _price_shared_handoff(gateway, body, csrf_token, native_mapping=True)


def _price_shared_handoff(gateway, body, csrf_token, *, native_mapping):
    try:
        handoff = _authorized_shared_handoff(gateway, body, csrf_token)
        if handoff is None:
            return {"state": "unavailable"}
        if any(row.kind in ("medication", "procedure") for row in handoff.rows) and not (
            _complete_mixed_snapshot(handoff.rows)
        ):
            return {"state": "unavailable"}

        if native_mapping:
            from clinic_ui.runtime.cashier_estimate import review_invoice_rows as price_rows
        else:
            from clinic_ui.runtime.cashier_estimate import estimate_rows as price_rows

        result = price_rows(gateway, handoff)
        if not isinstance(result, tuple) or len(result) != (3 if native_mapping else 2):
            return {"state": "unavailable"}
        prices, grand_total = result[:2]
        if (
            not isinstance(prices, tuple)
            or not prices
            or len(prices) != len(handoff.rows)
            or not _positive_money(grand_total)
        ):
            return {"state": "unavailable"}
        projection = _shared_projection(handoff)
        for row, pair in zip(projection["rows"], prices):
            if not isinstance(pair, tuple) or len(pair) != 2:
                return {"state": "unavailable"}
            if row["kind"] == "medication" and row["state"] == "no_charge":
                if pair != ("0.00", "0.00"):
                    return {"state": "unavailable"}
            elif not all(_positive_money(value) for value in pair):
                return {"state": "unavailable"}
            rate, amount = pair
            if row["quantity"] == 1 and rate != amount:
                return {"state": "unavailable"}
            row.update(rate=rate, amount=amount)
        response = {"state": "ready", **projection, "currency": "THB", "grand_total": grand_total}
        if native_mapping:
            response["basis"] = "native_mapping"
            review = _issue_review(gateway, handoff, prices, grand_total, result[2])
            if review:
                response["issue_review"] = review
        return response
    except Exception as exc:
        if gateway.is_native_permission_denial(exc):
            raise
    finally:
        gateway.strip_message_channels()
    gateway.deny()


def _issue_review(gateway, handoff, prices, total, selling_price_list):
    """A readable preview need not be issuable by this cashier."""
    from clinic_ui.runtime.cashier_visit_review import prepare_review, prices_match

    if any(row.state == "no_charge" for row in handoff.rows):
        return None
    pair = prepare_review(gateway, handoff)
    if pair is not None and pair[0].selling_price_list == selling_price_list and prices_match(pair[0], prices, total):
        return pair[2]
    return None


def _issue_handoff(gateway, body, csrf_token):
    common.begin(gateway)
    session_data = gateway.frappe.session.data
    if (
        session_data.get("audit_user") or session_data.get("impersonated_by")
        or not isinstance(body, dict) or set(body) != {"appointment_number", "issue_review"}
        or not isinstance(body["issue_review"], str)
        or not re.fullmatch(r"[0-9a-f]{64}", body["issue_review"])
    ):
        gateway.deny()
    handoff = _authorized_shared_handoff(
        gateway, {"appointment_number": body["appointment_number"]}, csrf_token,
    )
    if handoff is None:
        gateway.deny()
    return handoff


def _issued(gateway, handoff, invoice, total):
    if not _positive_money(total):
        raise ValueError("Invalid submitted total")
    return {
        "state": "issued", "appointment_number": handoff.appointment_number,
        "invoice": _text(gateway, invoice), "currency": "THB", "grand_total": total,
    }


def issue_status(gateway, body, csrf_token=None):
    """Reconcile one uncertain response without dispatching another write."""
    from clinic_ui.runtime.cashier_visit_review import read_issue_status

    handoff = _issue_handoff(gateway, body, csrf_token)
    try:
        result = read_issue_status(gateway, handoff, body["issue_review"])
        return {"state": "unavailable"} if result is None else _issued(gateway, handoff, *result)
    except Exception:
        gateway.deny()
    finally:
        gateway.strip_message_channels()


def issue(gateway, body, csrf_token=None):
    """Issue only the exact shared visit reviewed by the current cashier."""
    handoff = _issue_handoff(gateway, body, csrf_token)
    from clinic_ui.runtime.cashier_visit_issue import issue_visit

    try:
        invoice, total = issue_visit(gateway, handoff, body["issue_review"])
        return _issued(gateway, handoff, invoice, total)
    except Exception as exc:
        gateway.rollback()
        if gateway.is_native_permission_denial(exc):
            raise
        return gateway.respond_write(409, {"code": "WRITE_UNCERTAIN"})
    finally:
        gateway.strip_message_channels()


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
                **({"stock_uom": row.stock_uom} if row.kind == "medication" else {}),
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
