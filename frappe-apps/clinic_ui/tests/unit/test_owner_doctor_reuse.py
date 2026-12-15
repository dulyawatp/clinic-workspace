"""Finish reuse transaction checks without a Frappe site."""

import unittest
from types import SimpleNamespace
from unittest import mock

from clinic_ui.endpoints import owner_doctor_finish as finish
from clinic_ui.runtime.frappe_gateway import Gateway


class PermissionDenied(Exception):
    pass


class DuplicateEntry(Exception):
    pass


class MissingDocument(Exception):
    pass


class ReuseFinishTests(unittest.TestCase):
    def setUp(self):
        self.gateway = mock.Mock()
        self.gateway.frappe.PermissionError = PermissionDenied
        self.gateway.frappe.DuplicateEntryError = DuplicateEntry
        self.gateway.frappe.DoesNotExistError = MissingDocument
        self.gateway.frappe.session = SimpleNamespace(user="owner", sid="sid")
        self.gateway.frappe.has_permission.return_value = True
        self.gateway.deny.side_effect = PermissionDenied
        self.gateway.respond_write.side_effect = lambda status, body: (status, body)
        self.gateway.owner_doctor_finish_email_valid.return_value = True
        self.gateway.owner_doctor_finish_native_user_supported.return_value = True
        self.gateway.frappe.db.exists.return_value = False
        self.gateway.frappe.db.sql.return_value = []
        meta = self.gateway.frappe.get_meta.return_value
        meta.get_permlevel_access.return_value = [0]
        meta.get_masked_fields.return_value = []
        meta.get_field.return_value = SimpleNamespace(permlevel=0, fieldtype="Link", options="Medical Department")
        self.doc = SimpleNamespace(name="doc", modified="p1", first_name="A", last_name="", status="Disabled",
                                   user_id=None, show_in_portal=0, department="dept", practitioner_schedules=[],
                                   check_permission=mock.Mock(), save=mock.Mock())
        self.source = SimpleNamespace(name="schedule", modified="s1", disabled=0, allow_video_conferencing=0,
                                      schedule_name="schedule", check_permission=mock.Mock(),
                                      save=mock.Mock(), insert=mock.Mock())
        self.permission = SimpleNamespace(user="doctor@example.test", allow="Healthcare Practitioner",
                                          for_value="doc", apply_to_all_doctypes=1, is_default=0,
                                          applicable_for=None, hide_descendants=0, check_permission=mock.Mock())
        self.user = mock.Mock()
        self.user.name = self.permission.user
        self.saved_user = SimpleNamespace(enabled=1, user_type="System User", email="doctor@example.test")
        self.gateway.owner_role_readback.return_value = (self.saved_user, ["Doctor"])
        self.gateway.frappe.get_list.return_value = [SimpleNamespace(name="permission")]
        self.gateway.frappe.get_doc.side_effect = self.get_doc
        self.body = {"mode": "reuse", "practitioner": "doc", "practitionerVersion": "p1",
                     "schedule": "schedule", "scheduleVersion": "s1", "serviceUnit": "unit",
                     "email": "doctor@example.test", "slotDigest": "a" * 64}
        self.slots = [{"day": "Monday", "from_time": "09:00:00", "to_time": "10:00:00",
                       "duration": 30.0, "maximum_appointments": 2}]
        self.review = {"slots": self.slots}
        self.gate = mock.patch.object(
            finish, "_gate", side_effect=[("company", "Doctor", "owner")] * 2)
        self.current = mock.patch.object(finish, "staff_creation_current", return_value=True)
        self.target_current = mock.patch.object(finish, "doctor_finish_current", return_value=True)
        self.preflight = mock.patch.object(finish, "_check_permission_insert")
        self.prepare = mock.patch.object(finish.owner_doctor_reuse, "prepare_review", return_value=self.review)
        self.normalized = mock.patch.object(finish.owner_doctor_reuse, "normalized_slots", return_value=self.slots)
        self.gate.start()
        self.current.start()
        self.target_current.start()
        self.preflight.start()
        self.prepare.start()
        self.normalized.start()
        self.addCleanup(self.gate.stop)
        self.addCleanup(self.current.stop)
        self.addCleanup(self.target_current.stop)
        self.addCleanup(self.preflight.stop)
        self.addCleanup(self.prepare.stop)
        self.addCleanup(self.normalized.stop)
        self.gateway.owner_doctor_finish_propose.side_effect = self.propose
        self.gateway.owner_doctor_finish_save_practitioner.side_effect = (
            lambda practitioner: Gateway.owner_doctor_finish_save_practitioner(self.gateway, practitioner)
        )

    def get_doc(self, kind, *args, **kwargs):
        if isinstance(kind, dict):
            return self.user
        return {"Healthcare Practitioner": self.doc, "Practitioner Schedule": self.source,
                "User Permission": self.permission, "Medical Department": SimpleNamespace(name="dept"),
                "Healthcare Service Unit": SimpleNamespace(name="unit", check_permission=mock.Mock())}[kind]

    def propose(self, doc, email, schedule, unit, *, reuse):
        doc.user_id = email
        doc.status = "Active"
        if reuse:
            doc.practitioner_schedules.append(SimpleNamespace(schedule=schedule, service_unit=unit))
        else:
            doc.practitioner_schedules[0].schedule = schedule

    def test_reuse_links_reviewed_source_without_publishing(self):
        result = finish.finish(self.gateway, self.body, "csrf")
        self.assertEqual(result, {"practitioner": "doc", "userId": "doctor@example.test",
                                  "schedule": "schedule", "serviceUnit": "unit",
                                  "slots": self.slots, "enabled": True})
        self.assertEqual(finish._gate.call_args_list,
                         [mock.call(self.gateway, "csrf", write=True, reuse=True)] * 2)
        finish.owner_doctor_reuse.prepare_review.assert_called_once_with(
            self.gateway.frappe, "doc", "schedule", "unit", "company", lock=True,
            practitioner_version="p1", schedule_version="s1", slot_digest="a" * 64)
        self.doc.check_permission.assert_any_call("write")
        self.gateway.owner_doctor_finish_propose.assert_called_once_with(
            self.doc, "doctor@example.test", "schedule", "unit", reuse=True)
        self.doc.save.assert_called_once_with()
        self.gateway.owner_doctor_finish_publish.assert_not_called()
        self.source.save.assert_not_called()
        self.source.insert.assert_not_called()
        self.gateway.frappe.new_doc.assert_not_called()
        self.gateway.commit.assert_called_once()

    def test_stale_review_rejected_before_user_insert(self):
        finish.owner_doctor_reuse.prepare_review.side_effect = ValueError("stale or attached")
        self.assertEqual(finish.finish(self.gateway, self.body, "csrf"), (409, {"code": "STALE_VERSION"}))
        self.gateway.owner_doctor_finish_insert_user.assert_not_called()
        self.gateway.owner_doctor_finish_propose.assert_not_called()

    def test_missing_review_document_is_stale_before_insert(self):
        finish.owner_doctor_reuse.prepare_review.side_effect = MissingDocument("missing")
        self.assertEqual(finish.finish(self.gateway, self.body, "csrf"), (409, {"code": "STALE_VERSION"}))
        self.gateway.owner_doctor_finish_insert_user.assert_not_called()

    def test_missing_target_second_read_is_stale_before_insert(self):
        self.gateway.frappe.get_doc.side_effect = MissingDocument("missing")
        self.assertEqual(finish.finish(self.gateway, self.body, "csrf"), (409, {"code": "STALE_VERSION"}))
        self.gateway.owner_doctor_finish_insert_user.assert_not_called()

    def test_revoked_review_permission_is_denied_not_stale(self):
        finish.owner_doctor_reuse.prepare_review.side_effect = PermissionDenied("revoked")
        with self.assertRaises(PermissionDenied):
            finish.finish(self.gateway, self.body, "csrf")
        self.gateway.owner_doctor_finish_insert_user.assert_not_called()

    def test_real_review_rejects_existing_attachment_before_insert(self):
        self.prepare.stop()
        self.doc.practitioner_schedules.append(SimpleNamespace(schedule="other", service_unit="unit"))
        with mock.patch.object(finish.doctor_hours, "check_field_authority"), \
                mock.patch.object(finish.doctor_hours, "_check_fields"):
            self.assertEqual(finish.finish(self.gateway, self.body, "csrf"), (409, {"code": "STALE_VERSION"}))
        self.gateway.owner_doctor_finish_insert_user.assert_not_called()
        self.gateway.owner_doctor_finish_propose.assert_not_called()

    def test_changed_second_practitioner_read_rejected_before_insert(self):
        self.doc.modified = "p2"
        self.assertEqual(finish.finish(self.gateway, self.body, "csrf"), (409, {"code": "STALE_VERSION"}))
        self.gateway.owner_doctor_finish_insert_user.assert_not_called()

    def test_revoked_practitioner_write_denied_before_insert(self):
        def check(access):
            if access == "write":
                raise PermissionDenied
        self.doc.check_permission.side_effect = check
        with self.assertRaises(PermissionDenied):
            finish.finish(self.gateway, self.body, "csrf")
        self.gateway.owner_doctor_finish_insert_user.assert_not_called()

    def test_source_change_after_link_is_uncertain_without_retry(self):
        self.source.modified = "changed"
        self.assertEqual(finish.finish(self.gateway, self.body, "csrf"), (409, {"code": "WRITE_UNCERTAIN"}))
        self.gateway.owner_doctor_finish_insert_user.assert_called_once()
        self.gateway.owner_doctor_finish_publish.assert_not_called()
        self.gateway.commit.assert_not_called()

    def test_native_role_mismatch_is_uncertain(self):
        self.gateway.owner_role_readback.return_value = (self.saved_user, ["Wrong"])
        self.assertEqual(finish.finish(self.gateway, self.body, "csrf"), (409, {"code": "WRITE_UNCERTAIN"}))
        self.gateway.commit.assert_not_called()

    def test_commit_failure_is_uncertain_without_replay(self):
        self.gateway.commit.side_effect = RuntimeError("commit result unknown")
        self.assertEqual(finish.finish(self.gateway, self.body, "csrf"), (409, {"code": "WRITE_UNCERTAIN"}))
        self.gateway.owner_doctor_finish_insert_user.assert_called_once()
        self.doc.save.assert_called_once_with()

    def test_changed_native_slots_after_link_is_uncertain(self):
        finish.owner_doctor_reuse.normalized_slots.return_value = []
        self.assertEqual(finish.finish(self.gateway, self.body, "csrf"), (409, {"code": "WRITE_UNCERTAIN"}))
        self.gateway.commit.assert_not_called()

    def test_legacy_copy_still_uses_existing_draft_path(self):
        body = {k: v for k, v in self.body.items() if k not in ("mode", "serviceUnit")}
        with mock.patch.object(finish, "_draft", side_effect=ValueError):
            self.assertEqual(finish.finish(self.gateway, body, "csrf"), (409, {"code": "STALE_VERSION"}))
        finish._gate.assert_called_once_with(self.gateway, "csrf", write=True)
        finish.owner_doctor_reuse.prepare_review.assert_not_called()

    def test_legacy_copy_publishes_new_schedule(self):
        body = {k: v for k, v in self.body.items() if k not in ("mode", "serviceUnit")}
        self.doc.modified = "p1"
        unit = SimpleNamespace(name="unit")
        self.doc.practitioner_schedules = [SimpleNamespace(schedule="schedule", service_unit="unit")]
        body["slotDigest"] = finish._slot_digest("schedule", "unit", self.slots)
        self.source.check_permission.reset_mock()
        self.gateway.owner_doctor_finish_prepare_schedule.return_value = self.source
        self.gateway.owner_doctor_finish_schedule_name.return_value = self.source.name
        with mock.patch.object(finish, "_draft", return_value=(self.doc, self.source, unit, self.slots)), \
                mock.patch.object(finish, "_slots", return_value=self.slots):
            result = finish.finish(self.gateway, body, "csrf")
        self.assertEqual(result["schedule"], "schedule")
        self.gateway.owner_doctor_finish_prepare_schedule.assert_called_once_with(self.slots)
        self.gateway.owner_doctor_finish_publish.assert_called_once_with(self.source, "schedule")
        self.doc.save.assert_called_once_with()

    def test_gateway_appends_one_child_without_saving(self):
        practitioner = mock.Mock()
        practitioner.practitioner_schedules = []
        practitioner.append.side_effect = (
            lambda field, row: practitioner.practitioner_schedules.append(SimpleNamespace(**row))
        )
        Gateway.owner_doctor_finish_propose(None, practitioner, "doctor@example.test", "schedule", "unit", reuse=True)
        practitioner.append.assert_called_once_with(
            "practitioner_schedules", {"schedule": "schedule", "service_unit": "unit"})
        self.assertEqual((practitioner.user_id, practitioner.status), ("doctor@example.test", "Active"))
        practitioner.check_permission.assert_called_once_with("write", "save")
        practitioner.save.assert_not_called()
