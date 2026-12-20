"""Transport policy for Doctor dispensing release and Pharmacy shared history."""

from clinic_ui.endpoints import common
from clinic_ui.runtime import dispensing, dispensing_history, dispensing_status, production_linked

_RELEASE_FIELDS = {"appointment_number", "request", "version", "medication", "item_code"}


def review_release(gateway, body, csrf):
    common.begin(gateway)
    try:
        if (
            not gateway.csrf_token_valid(csrf)
            or not isinstance(body, dict) or set(body) != {"appointment_number", "request"}
            or not all(isinstance(value, str) for value in body.values())
        ):
            raise ValueError()
        preview = dispensing.review_release(gateway, body["appointment_number"], body["request"])
        return {
            "state": "ready",
            **{key: preview[key] for key in (
                "appointment_number", "request", "version", "medication", "item_code", "recipients",
            )},
        }
    except Exception:
        pass
    finally:
        gateway.strip_message_channels()
    gateway.deny()


def _require_release_evidence(gateway, body, csrf):
    common.begin(gateway)
    if (
        not gateway.csrf_token_valid(csrf)
        or gateway.frappe.session.data.get("impersonated_by")
        or not isinstance(body, dict) or set(body) != _RELEASE_FIELDS | {"recipients"}
        or not all(production_linked._identity(body[key]) for key in _RELEASE_FIELDS)
    ):
        gateway.deny()
    recipients = body["recipients"]
    if (
        not isinstance(recipients, list) or not recipients
        or not all(production_linked._identity(user) for user in recipients)
        or len(set(recipients)) != len(recipients)
    ):
        gateway.deny()


def _release_response(state, evidence):
    return {
        "state": state,
        **{key: evidence[key] for key in ("appointment_number", "request", "version")},
    }


def confirm_release(gateway, body, csrf):
    _require_release_evidence(gateway, body, csrf)
    try:
        dispensing.confirm_release(gateway, body)
        return _release_response("submitted", body)
    except Exception:
        try:
            gateway.rollback()
        except Exception:
            # Still fail the native request if an explicit rollback fails.
            pass
    finally:
        gateway.strip_message_channels()
    gateway.deny()


def release_status(gateway, body, csrf):
    _require_release_evidence(gateway, body, csrf)
    try:
        state = dispensing_status.release_status(gateway, body)
        return _release_response(state, body)
    except Exception:
        pass
    finally:
        gateway.strip_message_channels()
    gateway.deny()


def shared_history(gateway, body, csrf):
    common.begin(gateway)
    try:
        if (
            not gateway.csrf_token_valid(csrf)
            or not isinstance(body, dict) or set(body) != {"offset"}
            or type(body["offset"]) is not int or body["offset"] < 0
        ):
            raise ValueError()
        return dispensing_history.shared_history(gateway, body["offset"])
    except Exception:
        pass
    finally:
        gateway.strip_message_channels()
    gateway.deny()
