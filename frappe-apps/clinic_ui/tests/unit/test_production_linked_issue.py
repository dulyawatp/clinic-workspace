import sqlite3
import unittest
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import Mock

from clinic_ui.endpoints.linked_encounter import LinkedEncounterError
from clinic_ui.runtime.frappe_gateway import Gateway
from clinic_ui.runtime.production_linked_issue import issue_capability, submit_locked_encounter


class ProductionLinkedIssueTests(unittest.TestCase):
    def setUp(self):
        self.context = {
            "appointment": "APT-1", "patient": "PAT-1", "practitioner": "DOC-1",
            "status": "Checked In", "_alternative": False,
        }
        self.appointment = SimpleNamespace(
            name="APT-1", patient="PAT-1", practitioner="DOC-1", company="CO-1",
        )
        self.encounter = SimpleNamespace(
            name="ENC-1", appointment="APT-1", patient="PAT-1", practitioner="DOC-1",
            company="CO-1", modified="enc-v1", docstatus=0, creation="created",
            check_permission=Mock(), submit=Mock(),
        )
        self.gateway = Gateway(frappe_module=Mock())

    def submit(self):
        return submit_locked_encounter(
            self.gateway, self.appointment, self.encounter, self.context, "ENC-1", "enc-v1",
        )

    def test_native_submit_owns_clinical_validation_and_order_generation(self):
        self.encounter.insurance_policy = "POLICY-1"
        self.encounter.lab_test_prescription = [{"lab_test_code": "LAB-1"}]
        self.encounter.procedure_prescription = [{"department": "DEPARTMENT-1"}]
        self.submit()
        self.encounter.submit.assert_called_once_with()
        self.assertEqual(self.gateway.frappe.mock_calls, [])

    def test_locked_encounter_must_match_appointment_ownership_and_version(self):
        for field, wrong in (
            ("name", "ENC-2"), ("appointment", "APT-2"), ("patient", "PAT-2"),
            ("practitioner", "DOC-2"), ("company", "CO-2"), ("docstatus", 1),
            ("modified", "enc-v2"), ("creation", None),
        ):
            with self.subTest(field=field):
                original = getattr(self.encounter, field)
                setattr(self.encounter, field, wrong)
                with self.assertRaisesRegex(LinkedEncounterError, "stale encounter"):
                    self.submit()
                setattr(self.encounter, field, original)
        self.encounter.submit.assert_not_called()

    def test_readiness_needs_rollout_matching_saved_draft_and_native_submit_permission(self):
        gateway = Mock()
        summary = {"id": "ENC-1", "modified": "enc-v1", "docstatus": 0}
        gateway.setting.return_value = False
        self.assertFalse(issue_capability(gateway, self.encounter, self.context, summary))
        gateway.setting.return_value = True
        self.assertFalse(issue_capability(
            gateway, self.encounter, self.context, dict(summary, modified="old"),
        ))
        self.assertFalse(issue_capability(
            gateway, self.encounter, dict(self.context, practitioner="DOC-2"), summary,
        ))
        self.encounter.check_permission.assert_not_called()
        self.assertTrue(issue_capability(gateway, self.encounter, self.context, summary))
        self.encounter.check_permission.assert_called_once_with("submit")
        self.encounter.check_permission.side_effect = PermissionError()
        self.assertFalse(issue_capability(gateway, self.encounter, self.context, summary))

    def test_native_exception_escapes_for_request_owned_rollback(self):
        failure = RuntimeError("native order creation failed")
        with closing(sqlite3.connect(":memory:")) as db:
            db.execute("CREATE TABLE encounter (docstatus INTEGER)")
            db.execute("CREATE TABLE orders (name TEXT)")
            db.execute("INSERT INTO encounter VALUES (0)")
            db.commit()

            def failed_native_submit():
                db.execute("UPDATE encounter SET docstatus = 1")
                db.execute("INSERT INTO orders VALUES ('NATIVE-1')")
                raise failure

            self.encounter.submit.side_effect = failed_native_submit
            with self.assertRaises(RuntimeError) as raised, db:
                self.submit()
            self.assertIs(raised.exception, failure)
            self.assertEqual(db.execute("SELECT docstatus FROM encounter").fetchone(), (0,))
            self.assertEqual(db.execute("SELECT COUNT(*) FROM orders").fetchone(), (0,))
        self.encounter.submit.assert_called_once_with()
        self.assertEqual(self.gateway.frappe.mock_calls, [])
