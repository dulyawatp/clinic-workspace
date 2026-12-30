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
        self.submit()
        self.encounter.submit.assert_called_once_with()
        self.assertEqual(self.gateway.frappe.mock_calls, [])

    def set_up_procedure_submit(self):
        first = {"name": "PROC-ROW-1", "procedure": "PEEL", "no_of_sessions": 1}
        second = {"name": "PROC-ROW-2", "procedure": "WRAP", "no_of_sessions": 1}
        self.encounter.procedure_prescription = [first, second]
        self.encounter.lab_test_prescription = [{"lab_test_code": "LAB-1"}]
        persisted = SimpleNamespace(
            **dict(vars(self.encounter), docstatus=1, modified="enc-v2",
                   procedure_prescription=[
                       dict(first, service_request="SR-1"),
                       dict(second, service_request="SR-2"),
                   ]),
        )
        requests = {
            ref: SimpleNamespace(
                doctype="Service Request", name=ref, docstatus=1, patient="PAT-1",
                practitioner="DOC-1", company="CO-1", source_doc="Patient Encounter",
                order_group="ENC-1", template_dt="Clinical Procedure Template",
                template_dn=template, item_code="SERVICE", quantity=1,
                check_permission=Mock(),
            )
            for ref, template in (("SR-1", "PEEL"), ("SR-2", "WRAP"))
        }
        self.gateway.frappe.PermissionError = PermissionError
        self.gateway.frappe.DoesNotExistError = KeyError
        self.gateway._linked_fields = Mock()
        self.gateway._linked_procedure_schema = Mock()
        self.template = SimpleNamespace(consume_stock=0)
        item = SimpleNamespace(name="SERVICE")

        def eligible(name):
            if self.template.consume_stock:
                raise LinkedEncounterError("procedure template unavailable")
            return self.template, item

        self.gateway.validate_procedure_template = Mock(side_effect=eligible)

        def get_doc(doctype, ref):
            self.encounter.submit.assert_called_once_with()
            if (doctype, ref) == ("Patient Encounter", "ENC-1"):
                return persisted
            if doctype == "Service Request":
                return requests[ref]
            raise AssertionError((doctype, ref))

        self.gateway.frappe.get_doc.side_effect = get_doc
        return persisted, requests

    def test_consumption_enabled_after_save_preserves_draft(self):
        self.set_up_procedure_submit()
        self.template.consume_stock = 1
        before = [dict(row) for row in self.encounter.procedure_prescription]
        with self.assertRaisesRegex(LinkedEncounterError, "procedure template unavailable"):
            self.submit()
        self.encounter.submit.assert_not_called()
        self.assertEqual(self.encounter.docstatus, 0)
        self.assertEqual(self.encounter.procedure_prescription, before)

    def test_mixed_native_submit_verifies_persisted_requests_even_for_shared_item(self):
        _, requests = self.set_up_procedure_submit()
        # A native save-time order may already exist; native submit keeps its link.
        self.encounter.procedure_prescription[0]["service_request"] = "SR-1"
        self.submit()
        self.assertEqual(
            [call.args for call in self.gateway.frappe.get_doc.call_args_list],
            [("Patient Encounter", "ENC-1"), ("Service Request", "SR-1"),
             ("Service Request", "SR-2")],
        )
        for request in requests.values():
            request.check_permission.assert_called_once_with("read")

    def test_wire_unsafe_procedure_name_is_denied_before_native_submit(self):
        self.gateway._linked_fields = Mock()
        self.gateway._linked_procedure_schema = Mock()
        self.gateway._verify_submitted_procedure_orders = Mock()
        for name in ("Wound\x85care", "Wound\u200bcare", "Wound\ue000care", "A < B", "𐐀" * 141):
            with self.subTest(name=name):
                self.gateway.frappe.get_doc.side_effect = lambda doctype, ref: {
                    ("Clinical Procedure Template", name): SimpleNamespace(
                        name=name, disabled=0, is_billable=1, consume_stock=0, item="SERVICE",
                        check_permission=Mock(),
                    ),
                    ("Item", "SERVICE"): SimpleNamespace(
                        name="SERVICE", disabled=0, is_sales_item=1, is_stock_item=0,
                        check_permission=Mock(),
                    ),
                }[doctype, ref]
                draft = {"name": "PROC-ROW-1", "procedure": name, "no_of_sessions": 1}
                self.encounter.procedure_prescription = [draft.copy()]
                with self.assertRaisesRegex(LinkedEncounterError, "^procedure template unavailable$"):
                    self.submit()
                self.gateway.frappe.get_doc.assert_not_called()
                self.encounter.submit.assert_not_called()
                self.assertEqual(self.encounter.docstatus, 0)
                self.assertEqual(self.encounter.procedure_prescription, [draft])

    def test_multi_session_procedure_cannot_submit_and_keeps_original_draft(self):
        self.set_up_procedure_submit()
        self.encounter.procedure_prescription[0]["no_of_sessions"] = 2
        self.encounter.procedure_prescription[0]["service_request"] = "SR-1"
        before = [dict(row) for row in self.encounter.procedure_prescription]
        with self.assertRaisesRegex(
            LinkedEncounterError, "^procedure prescriptions require one session$",
        ):
            self.submit()
        self.encounter.submit.assert_not_called()
        self.assertEqual(self.encounter.docstatus, 0)
        self.assertEqual(self.encounter.procedure_prescription, before)

    def test_post_submit_request_or_child_mismatch_raises_for_rollback(self):
        for change in (
            lambda doc, _: doc.procedure_prescription[0].pop("service_request"),
            lambda doc, _: doc.procedure_prescription[0].update(service_request="SR-2"),
            lambda doc, _: doc.procedure_prescription[0].update(name="WRONG-ROW"),
            lambda doc, _: doc.procedure_prescription[0].update(no_of_sessions=2),
            lambda doc, _: doc.procedure_prescription.pop(),
            lambda _, requests: requests.pop("SR-1"),
            lambda _, requests: setattr(requests["SR-1"], "name", "SR-WRONG"),
            lambda _, requests: setattr(requests["SR-1"], "docstatus", 2),
            lambda _, requests: setattr(requests["SR-1"], "order_group", "ENC-2"),
            lambda _, requests: setattr(requests["SR-1"], "source_doc", "Clinical Procedure"),
            lambda _, requests: setattr(requests["SR-1"], "template_dt", "Lab Test Template"),
            lambda _, requests: setattr(requests["SR-1"], "template_dn", "WRAP"),
            lambda _, requests: setattr(requests["SR-1"], "item_code", "WRONG-ITEM"),
            lambda _, requests: setattr(requests["SR-1"], "quantity", 2),
            lambda _, requests: setattr(requests["SR-1"], "patient", "PAT-2"),
            lambda _, requests: setattr(requests["SR-1"], "company", "CO-2"),
            lambda _, requests: setattr(requests["SR-1"], "practitioner", "DOC-2"),
            lambda _, requests: setattr(
                requests["SR-1"].check_permission, "side_effect",
                PermissionError("private request detail"),
            ),
        ):
            with self.subTest(change=change):
                self.encounter.submit.reset_mock()
                persisted, requests = self.set_up_procedure_submit()
                change(persisted, requests)
                with self.assertRaisesRegex(LinkedEncounterError, "^procedure order unavailable$"):
                    self.submit()
                self.encounter.submit.assert_called_once_with()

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
