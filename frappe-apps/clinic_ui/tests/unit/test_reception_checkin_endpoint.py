import hashlib
import json
import sys
import types
import unittest
from unittest.mock import Mock, patch

from clinic_ui.core.epoch import session_epoch
from clinic_ui.endpoints import reception_checkin as endpoint
from clinic_ui.runtime import production_checkin


class Gateway:
    def __init__(self):
        self.site = "clinic.local"
        self.settings = types.SimpleNamespace(epoch_secret=b"s" * 32)
        self.view = types.SimpleNamespace(sid="session", user="reception")
        epoch = session_epoch(self.settings.epoch_secret, self.site, self.view.sid)
        self.frappe = types.SimpleNamespace(local=types.SimpleNamespace(request=types.SimpleNamespace(
            headers={"X-Clinic-Workspace": "REC", "X-Clinic-Session-Epoch": epoch},
            cookies={"sid": "session"})))
        self.frappe.get_attr = self.get_attr
        self.rollbacks = 0
        self.rollback_error = None
        self.snapshot = {"modified": "version", "patient": "private patient"}
        self.writes = 0
        self.native_calls = []
        self.native_result = types.SimpleNamespace(name="apt", status="Checked In", patient="patient")
        self.profile = {"clinic_photos_installed": False, "checkin_whitelisted_override": []}

    def suppress_traceback(self): pass
    def mark_no_store(self): pass
    def strip_message_channels(self): pass
    def csrf_token_valid(self, token): return token == "csrf"
    def deny(self): raise PermissionError()
    def rollback(self):
        self.rollbacks += 1
        if self.rollback_error is not None:
            raise self.rollback_error
    def respond_write(self, status, body): return {"status_code": status, **body}
    def qualify(self, gateway, appointment_id, *, lock=False): return self.snapshot.copy()
    def perform(self, gateway, appointment_id, snapshot): self.writes += 1
    def _checkin_profile_snapshot(self): return self.profile
    def get_attr(self, path):
        self.assert_native_path = path
        def native(appointment_id):
            self.native_calls.append(appointment_id)
            if isinstance(self.native_result, Exception):
                raise self.native_result
            return self.native_result
        return native


class CheckinTests(unittest.TestCase):
    def setUp(self):
        self.gateway = Gateway()
        self.qualify = patch.object(production_checkin, "qualify", self.gateway.qualify)
        self.qualify.start()
        self.auth = patch.object(endpoint.production_read, "authorize_if_selected", return_value=(
            self.gateway.settings, self.gateway.view, "REC"))
        self.auth.start()
        self.addCleanup(self.qualify.stop)
        self.addCleanup(self.auth.stop)

    def confirmation(self):
        result = endpoint.eligibility(self.gateway, "apt", "version")
        self.assertTrue(result["eligible"])
        self.assertNotIn("private patient", result["confirmation"])
        return result["confirmation"]

    def call(self, token, csrf="csrf"):
        return endpoint.submit(self.gateway, {"appointment_id": "apt", "confirmation": token}, csrf)

    def test_private_snapshot_binding_is_keyed_and_session_specific(self):
        self.gateway.snapshot["patient_creation"] = "2026-11-25 09:00:00"
        initial = self.confirmation().split(".")[1]
        payload = json.dumps(self.gateway.snapshot, sort_keys=True, separators=(",", ":")).encode()
        self.assertNotEqual(initial, hashlib.sha256(payload).hexdigest())

        self.gateway.view.sid = "other-session"
        self.gateway.frappe.local.request.cookies["sid"] = self.gateway.view.sid
        self.gateway.frappe.local.request.headers["X-Clinic-Session-Epoch"] = session_epoch(
            self.gateway.settings.epoch_secret, self.gateway.site, self.gateway.view.sid
        )
        self.assertNotEqual(initial, self.confirmation().split(".")[1])

    def test_confirmation_rejects_changed_native_identity_without_changed_version(self):
        name, creation = "080-555-0100", "2026-11-25T09:00:00"
        for changed in (("080-555-0101", creation), (name, "2026-11-25T09:00:01")):
            self.gateway.snapshot = {"appointment_id": "apt", "modified": "version",
                                     "patient_identity": (name, creation)}
            review = endpoint.eligibility(self.gateway, "apt", "version")
            self.assertEqual(set(review), {"eligible", "confirmation"})
            self.assertTrue(review["eligible"])
            self.assertNotIn(name, review["confirmation"])
            self.assertNotIn(creation, review["confirmation"])
            self.gateway.snapshot["patient_identity"] = changed
            self.assertEqual(self.call(review["confirmation"]),
                             {"status_code": 409, "code": "OPERATION_CONFLICT"})
        self.assertEqual(self.gateway.native_calls, [])

    def test_valid_submit_calls_native_once_and_returns_only_native_identity_and_state(self):
        token = self.confirmation()
        result = self.call(token)
        self.assertEqual(result, {
            "status_code": 200, "appointment_id": "apt", "status": "Checked In",
        })
        self.assertEqual(self.gateway.native_calls, ["apt"])
        self.assertEqual(
            self.gateway.assert_native_path,
            "healthcare.healthcare.doctype.patient_appointment.patient_appointment.check_in_appointment",
        )
        self.assertEqual(self.gateway.rollbacks, 0)
    def test_photo_submit_dispatches_wrapper_and_requires_witness(self):
        self.gateway.profile = {
            "clinic_photos_installed": True,
            "checkin_whitelisted_override": ["clinic_photos.visit.checkin.check_in_appointment"],
        }
        self.gateway.frappe.conf = {}
        writer = Mock(return_value=self.gateway.native_result)
        witness = Mock(return_value=True)
        modules = {
            "clinic_photos": Mock(), "clinic_photos.visit": Mock(),
            "clinic_photos.visit.checkin": types.SimpleNamespace(check_in_appointment=writer),
            "clinic_photos.visit.runtime": types.SimpleNamespace(enabled_for_site=Mock(return_value=True)),
            "clinic_photos.visit.state": types.SimpleNamespace(has_checkin_witness=witness),
        }
        token = self.confirmation()
        with patch.dict(sys.modules, modules):
            self.assertEqual(self.call(token), {
                "status_code": 200, "appointment_id": "apt", "status": "Checked In",
            })
        writer.assert_called_once_with("apt")
        witness.assert_called_once_with("apt", "patient")
        self.assertEqual(self.gateway.native_calls, [])
        self.assertEqual(self.gateway.rollbacks, 0)
    def test_photo_missing_witness_raises_without_retry_or_manual_rollback(self):
        self.gateway.profile = {
            "clinic_photos_installed": True,
            "checkin_whitelisted_override": ["clinic_photos.visit.checkin.check_in_appointment"],
        }
        self.gateway.frappe.conf = {}
        writer = Mock(return_value=self.gateway.native_result)
        witness = Mock(return_value=False)
        modules = {
            "clinic_photos": Mock(), "clinic_photos.visit": Mock(),
            "clinic_photos.visit.checkin": types.SimpleNamespace(check_in_appointment=writer),
            "clinic_photos.visit.runtime": types.SimpleNamespace(enabled_for_site=Mock(return_value=True)),
            "clinic_photos.visit.state": types.SimpleNamespace(has_checkin_witness=witness),
        }
        token = self.confirmation()
        with patch.dict(sys.modules, modules), self.assertRaises(endpoint.WriteUncertain):
            self.call(token)
        writer.assert_called_once_with("apt")
        witness.assert_called_once_with("apt", "patient")
        self.assertEqual(self.gateway.native_calls, [])
        self.assertEqual(self.gateway.rollbacks, 0)

    def test_native_exception_escapes_as_sanitized_uncertain_failure_without_manual_rollback(self):
        token = self.confirmation()
        self.gateway.native_result = RuntimeError("private native exception")
        with self.assertRaises(endpoint.WriteUncertain):
            self.call(token)
        self.assertEqual(self.gateway.native_calls, ["apt"])
        self.assertEqual(self.gateway.rollbacks, 0)

    def test_csrf_denial_precedes_dispatch(self):
        token = self.confirmation()
        with self.assertRaises(PermissionError):
            self.call(token, "wrong")
        self.assertEqual(self.gateway.native_calls, [])
        self.assertEqual(self.gateway.writes, 0)
        self.assertEqual(self.gateway.rollbacks, 0)

    def test_after_dispatch_failure_raises_without_manual_rollback(self):
        with self.assertRaises(endpoint.WriteUncertain):
            endpoint._after_dispatch_failure(self.gateway)
        self.assertEqual(self.gateway.rollbacks, 0)

    def test_after_dispatch_failure_does_not_attempt_or_mask_transaction_rollback(self):
        self.gateway.rollback_error = ValueError("connection lost")
        with self.assertRaises(endpoint.WriteUncertain):
            endpoint._after_dispatch_failure(self.gateway)
        self.assertEqual(self.gateway.rollbacks, 0)

    def test_snapshot_changed_is_a_pre_dispatch_conflict(self):
        token = self.confirmation()
        self.gateway.snapshot["patient"] = "different"
        self.assertEqual(self.call(token)["code"], "OPERATION_CONFLICT")
        self.assertEqual(self.gateway.native_calls, [])
        self.assertEqual(self.gateway.rollbacks, 0)
        self.assertEqual(self.gateway.writes, 0)

    def test_locked_requalification_error_is_a_pre_dispatch_conflict(self):
        token = self.confirmation()
        def unreadable(*args, **kwargs):
            raise ValueError("secret")

        production_checkin.qualify = unreadable
        self.assertEqual(self.call(token)["code"], "WRITE_UNCERTAIN")
        self.assertEqual(self.gateway.native_calls, [])
        self.assertEqual(self.gateway.rollbacks, 0)
        self.assertEqual(self.gateway.writes, 0)

    def test_confirmation_expiry_tamper_and_session_binding(self):
        with patch.object(endpoint.time, "time", return_value=1000): token = self.confirmation()
        with patch.object(endpoint.time, "time", return_value=1301):
            self.assertEqual(self.call(token)["code"], "OPERATION_CONFLICT")
        with patch.object(endpoint.time, "time", return_value=1000):
            self.assertEqual(self.call(token[:-1] + ("0" if token[-1] != "0" else "1"))["code"], "OPERATION_CONFLICT")
            self.gateway.view.sid = "other"
            self.gateway.frappe.local.request.cookies["sid"] = "other"
            self.gateway.frappe.local.request.headers["X-Clinic-Session-Epoch"] = session_epoch(self.gateway.settings.epoch_secret, self.gateway.site, "other")
            self.assertEqual(self.call(token)["code"], "OPERATION_CONFLICT")
        self.assertEqual(self.gateway.native_calls, [])
        self.assertEqual(self.gateway.writes, 0)

    def test_strict_body_and_stale_review(self):
        self.assertFalse(endpoint.eligibility(self.gateway, "apt", "old")["eligible"])
        token = self.confirmation()
        result = endpoint.submit(self.gateway, {"appointment_id": "apt", "confirmation": token, "status": "Checked In"}, "csrf")
        self.assertEqual(result["code"], "VALIDATION")
        self.assertEqual(self.gateway.writes, 0)
