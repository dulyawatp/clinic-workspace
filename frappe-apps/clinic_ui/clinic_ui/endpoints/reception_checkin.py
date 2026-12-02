"""Production reception check-in, with opaque short-lived review confirmation.

The confirmation is a timestamp, a session-bound keyed digest of the reviewed snapshot and
an HMAC over both bound to the exact site, browser session, user, workspace,
epoch and appointment. The snapshot itself is never encoded into the value, so
the confirmation reveals no record contents and grants no authority.

Dispatch invokes the pinned Marley writer only after a keyed confirmation and
locked requalification. Native failures escape as sanitized request failures;
Frappe owns the HTTP transaction rollback.
"""

import hashlib
import hmac
import json
import time

from clinic_ui.core.epoch import session_epoch
from clinic_ui.endpoints import common, production_read
_TTL = 300


class WriteUncertain(RuntimeError):
    """A dispatched check-in failed; the request must fail, never return a body.

    Returning a normal error response would let Frappe's end-of-request commit
    persist a partial native write or run queued commit callbacks. This escapes
    to the framework, which fails the request and the sanitizer replaces the
    body with a fixed status classification.
    """


def _authorize(gateway):
    common.begin(gateway)
    result = production_read.authorize_if_selected(gateway, ("REC",), begun=True)
    if result is None:
        gateway.deny()
    settings, view, role = result
    production_read.require_browser_session(gateway, view)
    headers = gateway.frappe.local.request.headers
    epoch = session_epoch(settings.epoch_secret, gateway.site, view.sid)
    supplied = headers.get("X-Clinic-Session-Epoch")
    if (role != "REC" or headers.get("X-Clinic-Workspace") != "REC"
            or not isinstance(supplied, str)
            or not hmac.compare_digest(supplied.encode("utf-8"), epoch.encode("ascii"))):
        gateway.deny()
    return settings, view, epoch


def _valid_string(value):
    return isinstance(value, str) and 0 < len(value) <= 512


def _digest(settings, gateway, view, epoch, snapshot):
    binding = json.dumps(
        ["reception-checkin-snapshot-v2", gateway.site, view.sid, view.user, epoch, snapshot],
        sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False,
    ).encode()
    return hmac.new(settings.epoch_secret, binding, hashlib.sha256).hexdigest()


def _mac(settings, gateway, view, epoch, appointment_id, timestamp, digest):
    binding = json.dumps(["reception-checkin-v2", gateway.site, view.sid, view.user,
                          "REC", epoch, appointment_id, timestamp, digest],
                         separators=(",", ":"), ensure_ascii=True).encode()
    return hmac.new(settings.epoch_secret, binding, hashlib.sha256).hexdigest()


def eligibility(gateway, appointment_id=None, base_modified=None):
    settings, view, epoch = _authorize(gateway)
    if not _valid_string(appointment_id) or not _valid_string(base_modified):
        return {"eligible": False}
    try:
        from clinic_ui.runtime import production_checkin
        snapshot = production_checkin.qualify(gateway, appointment_id)
        if not isinstance(snapshot, dict) or snapshot.get("modified") != base_modified:
            return {"eligible": False}
        digest = _digest(settings, gateway, view, epoch, snapshot)
        timestamp = str(int(time.time()))
        signature = _mac(settings, gateway, view, epoch, appointment_id, timestamp, digest)
        return {"eligible": True, "confirmation": f"{timestamp}.{digest}.{signature}"}
    except Exception:
        gateway.strip_message_channels()
        return {"eligible": False}


def submit(gateway, body, csrf_token=None):
    settings, view, epoch = _authorize(gateway)
    if not gateway.csrf_token_valid(csrf_token):
        gateway.deny()
    if (not isinstance(body, dict) or set(body) != {"appointment_id", "confirmation"}
            or not _valid_string(body.get("appointment_id"))
            or not _valid_string(body.get("confirmation"))):
        return gateway.respond_write(422, {"code": "VALIDATION"})
    appointment_id = body["appointment_id"]
    try:
        timestamp, digest, signature = body["confirmation"].split(".")
        now = int(time.time())
        issued = int(timestamp)
        if (str(issued) != timestamp or issued > now or now - issued > _TTL
                or len(digest) != 64 or len(signature) != 64
                or not hmac.compare_digest(signature, _mac(settings, gateway, view, epoch,
                                                           appointment_id, timestamp, digest))):
            raise ValueError("invalid confirmation")
    except (ValueError, TypeError):
        return gateway.respond_write(409, {"code": "OPERATION_CONFLICT"})
    try:
        from clinic_ui.runtime import production_checkin
        snapshot = production_checkin.qualify(gateway, appointment_id, lock=True)
        matches = isinstance(snapshot, dict) and hmac.compare_digest(
            digest, _digest(settings, gateway, view, epoch, snapshot)
        )
    except Exception:
        gateway.strip_message_channels()
        return gateway.respond_write(409, {"code": "WRITE_UNCERTAIN"})
    if not matches:
        gateway.strip_message_channels()
        return gateway.respond_write(409, {"code": "OPERATION_CONFLICT"})
    return _dispatch(gateway, appointment_id)


def _after_dispatch_failure(gateway):
    """Fail the request after dispatch; Frappe owns the HTTP transaction."""
    gateway.strip_message_channels()
    raise WriteUncertain("reception check-in dispatch failed")


def _dispatch(gateway, appointment_id):
    """Call native Marley check-in once or fail the request without a body."""
    try:
        from clinic_ui.runtime import production_checkin
        result = production_checkin.perform(gateway, appointment_id)
        if (
            not isinstance(result, dict)
            or set(result) != {"appointment_id", "status"}
            or result.get("appointment_id") != appointment_id
            or not isinstance(result.get("status"), str)
            or not result["status"]
        ):
            raise ValueError("native check-in returned an invalid result")
        gateway.strip_message_channels()
        return gateway.respond_write(200, result)
    except Exception:
        _after_dispatch_failure(gateway)
