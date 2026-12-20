"""Transport policy for the read-only dispensing preview."""

from clinic_ui.endpoints import common
from clinic_ui.runtime import dispensing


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
