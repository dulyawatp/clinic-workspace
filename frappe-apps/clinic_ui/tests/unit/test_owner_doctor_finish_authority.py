"""Offline authority and mutation-order checks for doctor completion.

No Frappe site, database or mail transport is used.
"""

import sys
import unittest
from types import SimpleNamespace
from unittest import mock

from clinic_ui.endpoints import owner_doctor_finish as finish


class PermissionDenied(Exception):
    pass


class DuplicateEntry(Exception):
    pass


class MissingDocument(Exception):
    pass


def _eligible(*roles):
    return SimpleNamespace(get_all_roles=lambda: list(roles))


class DoctorFinishGateTests(unittest.TestCase):
    """The caller gate follows the selected workspace's native authority."""

    def gateway(self):
        gateway = mock.Mock()
        gateway.site = "site"
        gateway.setting.side_effect = lambda key: {
            "clinic_ui_owner_doctor_finish_hooks_reviewed_site": "site",
        }.get(key)
        gateway.deny.side_effect = PermissionDenied
        gateway._staff_role_map.return_value = {"DOC": ("Doctor",)}
        gateway._fields_readable.return_value = True
        gateway.owner_staff_create_authorized.return_value = True
        gateway.frappe.has_permission.return_value = True
        gateway.frappe.db.exists.return_value = False
        gateway.frappe.get_meta.return_value = SimpleNamespace(permissions=[], is_submittable=True)
        gateway.frappe.get_doc.return_value = SimpleNamespace(
            disabled=0, desk_access=1, check_permission=mock.Mock())
        return gateway

    def gate(self, gateway, *, eligible=None, view=None, **kwargs):
        view = view or SimpleNamespace(user="nurse@example.test", sid="sid")
        with mock.patch.dict(
            sys.modules,
            {"frappe.core.doctype.user.user": eligible or _eligible("Doctor")},
        ), mock.patch.object(
            finish.owner_doctor_access, "practitioner_scope",
            return_value=(view, "Clinic"),
        ) as scope, mock.patch.object(
            finish.doctor_hours, "check_field_authority",
        ), mock.patch.object(
            finish.doctor_hours, "_check_fields",
        ), mock.patch.object(
            finish.owner_doctor_profile, "check_field_authority",
        ):
            return finish._gate(gateway, "csrf", **kwargs), scope

    def test_gate_uses_selected_native_scope_not_owner_identity(self):
        gateway = self.gateway()
        with mock.patch.object(finish.owner_doctor_access, "owner_context") as owner:
            result, scope = self.gate(gateway, write=True)
        self.assertEqual(result, ("Clinic", "Doctor", "nurse@example.test"))
        scope.assert_called_once_with(gateway, "csrf", write=True)
        owner.assert_not_called()
        gateway.frappe.get_list.assert_not_called()
        gateway.owner_role_choices.assert_not_called()

    def test_gate_denies_cross_mapped_or_multiple_doctor_roles(self):
        for role_map in (
            {"DOC": ("Doctor", "Nurse")},
            {"DOC": (), },
            {"DOC": ("Doctor",), "REC": ("Doctor",)},
            {"DOC": ("Doctor",), "REC": ("dOCTOR",)},
        ):
            with self.subTest(role_map=role_map):
                gateway = self.gateway()
                gateway._staff_role_map.return_value = role_map
                with self.assertRaises(PermissionDenied):
                    self.gate(gateway)

    def test_gate_denies_unresolvable_role_map(self):
        for role_map in (None, "DOC=Doctor"):
            with self.subTest(role_map=role_map):
                gateway = self.gateway()
                gateway._staff_role_map.return_value = role_map
                with self.assertRaises(PermissionDenied):
                    self.gate(gateway)

    def test_gate_accepts_eligible_doctor_role_without_sensitive_permissions(self):
        role = "Clinic Doctor System Administration Manager"
        gateway = self.gateway()
        gateway._staff_role_map.return_value = {"DOC": (role,)}
        workspace = SimpleNamespace(istable=0, permissions=[{"role": role, "read": 1}])
        gateway.frappe.get_meta.side_effect = lambda parent: (
            workspace if parent == "Workspace" else gateway.frappe.get_meta.return_value
        )
        gateway.frappe.flags = SimpleNamespace(in_patch=False, in_install=False)
        gateway.frappe.db.get_value.return_value = 0

        def exists(doctype, filters):
            if doctype == "Custom DocPerm" and "set_user_permissions" in filters:
                raise ValueError("Optional flag absent from native schema")
            return doctype == "Custom DocPerm" and filters == {"parent": "Workspace"}

        gateway.frappe.db.exists.side_effect = exists
        result, _ = self.gate(gateway, eligible=_eligible(role), write=True)
        self.assertEqual(result, ("Clinic", role, "nurse@example.test"))

    def test_gate_denies_exact_protected_or_automatic_doctor_roles(self):
        for role in ("Owner", "Healthcare Administrator", "system manager",
                     "Workspace Manager", "Stock Manager", "Desk User", "All", "Guest"):
            with self.subTest(role=role):
                gateway = self.gateway()
                gateway._staff_role_map.return_value = {"DOC": (role,)}
                with self.assertRaises(PermissionDenied):
                    self.gate(gateway, eligible=_eligible(role))

    def test_gate_denies_role_outside_native_eligibility(self):
        for eligible in (_eligible("Nurse"), _eligible(""), _eligible()):
            with self.subTest(eligible=eligible):
                gateway = self.gateway()
                with self.assertRaises(PermissionDenied):
                    self.gate(gateway, eligible=eligible)

    def test_gate_denies_sensitive_doctor_role_rights(self):
        role = "Clinic Doctor Manager"
        for parent, right in (("User", "write"), ("DocType", "write"),
                              ("Module Def", "write"), ("Workspace", "write"),
                              ("User", "import"), ("User Permission", "set_user_permissions")):
            with self.subTest(parent=parent, right=right):
                gateway = self.gateway()
                gateway._staff_role_map.return_value = {"DOC": (role,)}
                restricted = SimpleNamespace(permissions=[{"role": role, right: 1}])
                gateway.frappe.get_meta.side_effect = lambda doctype: (
                    restricted if doctype == parent else gateway.frappe.get_meta.return_value
                )
                with self.assertRaises(PermissionDenied):
                    self.gate(gateway, eligible=_eligible(role))

    def test_gate_denies_generic_create_authority_alone(self):
        gateway = self.gateway()
        gateway.owner_staff_create_authorized.return_value = False
        with self.assertRaises(PermissionDenied):
            self.gate(gateway)


class DoctorFinishMutationTests(unittest.TestCase):
    """Every mutation happens after the current actor and evidence are rechecked."""

    def setUp(self):
        self.gateway = mock.Mock()
        self.gateway.site = "site"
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
        self.gateway._staff_create_fields_authorized.return_value = True
        meta = self.gateway.frappe.get_meta.return_value
        meta.get_permlevel_access.return_value = [0]
        meta.get_masked_fields.return_value = []
        meta.get_field.return_value = SimpleNamespace(permlevel=0, fieldtype="Link", options="Medical Department")
        self.doc = SimpleNamespace(
            name="doc", modified="p1", first_name="A", last_name="", status="Disabled",
            user_id=None, show_in_portal=0, department="dept", practitioner_schedules=[],
            check_permission=mock.Mock(), save=mock.Mock())
        self.source = SimpleNamespace(
            name="schedule", modified="s1", disabled=0, allow_video_conferencing=0,
            check_permission=mock.Mock(), save=mock.Mock(), insert=mock.Mock())
        self.permission = SimpleNamespace(
            user="doctor@example.test", allow="Healthcare Practitioner", for_value="doc",
            apply_to_all_doctypes=1, is_default=0, applicable_for=None, hide_descendants=0, check_permission=mock.Mock())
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
        self.gate_calls = [
            mock.call(self.gateway, "csrf", write=True, reuse=True),
            mock.call(self.gateway, "csrf", write=True, reuse=True),
        ]
        self.gate = mock.patch.object(
            finish, "_gate", side_effect=[("company", "Doctor", "owner")] * 2)
        self.prepare = mock.patch.object(
            finish.owner_doctor_reuse, "prepare_review", return_value={"slots": self.slots})
        self.normalized = mock.patch.object(
            finish.owner_doctor_reuse, "normalized_slots", return_value=self.slots)
        self.current = mock.patch.object(finish, "staff_creation_current", return_value=True)
        self.target_current = mock.patch.object(finish, "doctor_finish_current", return_value=True)
        self.preflight = mock.patch.object(finish, "_check_permission_insert")
        for patch in (self.gate, self.prepare, self.normalized, self.current, self.target_current, self.preflight):
            patch.start()
            self.addCleanup(patch.stop)
        self.gateway.owner_doctor_finish_propose.side_effect = self.propose
        self.gateway.owner_doctor_finish_save_practitioner.side_effect = lambda practitioner: practitioner.save()

    def get_doc(self, kind, *args, **kwargs):
        if isinstance(kind, dict):
            return self.user
        return {"Healthcare Practitioner": self.doc, "Practitioner Schedule": self.source,
                "User Permission": self.permission, "Medical Department": SimpleNamespace(name="dept"),
                "Healthcare Service Unit": SimpleNamespace(name="unit", check_permission=mock.Mock())}[kind]

    def propose(self, doc, email, schedule, unit, *, reuse):
        doc.user_id = email
        doc.status = "Active"
        doc.practitioner_schedules.append(SimpleNamespace(schedule=schedule, service_unit=unit))

    def test_completion_uses_current_account_evidence(self):
        self.assertEqual(finish.finish(self.gateway, self.body, "csrf"), {
            "practitioner": "doc", "userId": "doctor@example.test", "schedule": "schedule",
            "serviceUnit": "unit", "slots": self.slots, "enabled": True,
        })
        finish._gate.assert_has_calls(self.gate_calls)
        finish.staff_creation_current.assert_called_once_with(
            self.gateway, self.gateway.frappe.db._conn, "owner", ("Doctor",))
        self.gateway.owner_doctor_finish_insert_user.assert_called_once_with(self.user)
        self.gateway.commit.assert_called_once()
        self.gateway.rollback.assert_not_called()

    def test_revoked_actor_evidence_denies_before_mutation(self):
        finish.staff_creation_current.return_value = False
        with self.assertRaises(PermissionDenied):
            finish.finish(self.gateway, self.body, "csrf")
        self.gateway.owner_doctor_finish_insert_user.assert_not_called()
        self.gateway.owner_doctor_finish_propose.assert_not_called()
        self.gateway.commit.assert_not_called()

    def test_second_gate_with_other_company_denies_before_mutation(self):
        finish._gate.side_effect = [
            ("company", "Doctor", "owner"), ("other", "Doctor", "owner"),
        ]
        with self.assertRaises(PermissionDenied):
            finish.finish(self.gateway, self.body, "csrf")
        self.gateway.owner_doctor_finish_insert_user.assert_not_called()

    def test_second_gate_switched_actor_denies_before_mutation(self):
        finish._gate.side_effect = [
            ("company", "Doctor", "owner"), ("company", "Doctor", "other"),
        ]
        with self.assertRaises(PermissionDenied):
            finish.finish(self.gateway, self.body, "csrf")
        self.gateway.owner_doctor_finish_insert_user.assert_not_called()

    def test_revoked_second_gate_denies_before_mutation(self):
        finish._gate.side_effect = [("company", "Doctor", "owner"), PermissionDenied()]
        with self.assertRaises(PermissionDenied):
            finish.finish(self.gateway, self.body, "csrf")
        self.gateway.owner_doctor_finish_insert_user.assert_not_called()

    def test_existing_email_is_not_adopted(self):
        self.gateway.frappe.db.exists.side_effect = lambda doctype, name=None: doctype == "User"
        self.assertEqual(finish.finish(self.gateway, self.body, "csrf"),
                         (409, {"code": "EMAIL_IN_USE"}))
        self.gateway.owner_doctor_finish_insert_user.assert_not_called()
        self.gateway.commit.assert_not_called()

    def assert_visible_target_session_denies_finish(self, body):
        target = "doctor@example.test"
        session_queries = []

        def sql(query, params=()):
            if "`tabSessions`" in query:
                session_queries.append(params)
                if "where user = %s" in query.lower() and params == (target,):
                    return [(1,)]
            return []

        self.gateway.frappe.db.sql.side_effect = sql
        result = finish.finish(self.gateway, {**body, "email": "  DOCTOR@EXAMPLE.TEST  "}, "csrf")

        self.assertEqual(session_queries, [(target,)])
        self.assertEqual(result, (422, {"code": "VALIDATION"}))
        self.gateway.rollback.assert_called_once_with()
        self.gateway.owner_doctor_finish_insert_user.assert_not_called()
        self.gateway.owner_doctor_finish_propose.assert_not_called()
        self.gateway.owner_doctor_finish_publish.assert_not_called()
        self.gateway.owner_doctor_finish_save_practitioner.assert_not_called()
        self.gateway.commit.assert_not_called()

    def test_visible_target_session_denies_reuse_finish_before_mutation(self):
        self.assert_visible_target_session_denies_finish(self.body)

    def test_visible_target_session_denies_draft_finish_before_mutation(self):
        body = {key: value for key, value in self.body.items() if key not in {"mode", "serviceUnit"}}
        body["slotDigest"] = finish._slot_digest("schedule", "unit", self.slots)
        with mock.patch.object(finish, "_draft", return_value=(
            self.doc, self.source, SimpleNamespace(name="unit"), self.slots,
        )):
            self.assert_visible_target_session_denies_finish(body)

    def test_unexpected_role_readback_is_uncertain_without_commit(self):
        for roles in (["Doctor", "Nurse"], ["Doctor", "Doctor"], []):
            with self.subTest(roles=roles):
                finish._gate.side_effect = [("company", "Doctor", "owner")] * 2
                self.doc.practitioner_schedules = []
                self.doc.user_id, self.doc.status, self.doc.modified = None, "Disabled", "p1"
                self.gateway.owner_doctor_finish_insert_user.reset_mock()
                self.gateway.owner_doctor_finish_save_practitioner.reset_mock()
                self.gateway.owner_role_readback.reset_mock()
                self.gateway.rollback.reset_mock()
                self.gateway.commit.reset_mock()
                self.gateway.owner_role_readback.return_value = (self.saved_user, roles)
                self.assertEqual(finish.finish(self.gateway, self.body, "csrf"),
                                 (409, {"code": "WRITE_UNCERTAIN"}))
                self.gateway.owner_doctor_finish_insert_user.assert_called_once()
                self.gateway.owner_doctor_finish_save_practitioner.assert_called_once_with(self.doc)
                self.gateway.owner_role_readback.assert_called_once_with("doctor@example.test")
                self.gateway.rollback.assert_called_once_with()
                self.gateway.commit.assert_not_called()

    def test_uncertain_insert_is_not_retried(self):
        self.gateway.owner_doctor_finish_insert_user.side_effect = RuntimeError("unknown")
        self.assertEqual(finish.finish(self.gateway, self.body, "csrf"),
                         (409, {"code": "WRITE_UNCERTAIN"}))
        self.gateway.owner_doctor_finish_insert_user.assert_called_once()
        self.doc.save.assert_not_called()
        self.gateway.commit.assert_not_called()

    def test_duplicate_entry_reports_the_existing_account(self):
        self.gateway.owner_doctor_finish_insert_user.side_effect = DuplicateEntry(
            "User", "doctor@example.test")
        self.assertEqual(finish.finish(self.gateway, self.body, "csrf"),
                         (409, {"code": "EMAIL_IN_USE"}))
        self.gateway.owner_doctor_finish_insert_user.assert_called_once()
        self.gateway.owner_doctor_finish_save_practitioner.assert_not_called()
        self.gateway.rollback.assert_called_once_with()
        self.gateway.commit.assert_not_called()


if __name__ == "__main__":
    unittest.main()
