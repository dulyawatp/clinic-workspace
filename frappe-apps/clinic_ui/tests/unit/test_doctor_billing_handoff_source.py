"""Offline tests for the native Doctor billing handoff source adapter."""

import os
import subprocess
import sys
import types
import unittest
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from unittest.mock import Mock, patch

from clinic_ui.core.cashier_billing_handoff import cashier_projection
from clinic_ui.endpoints.linked_encounter import LinkedEncounterError
from clinic_ui.runtime import doctor_billing_handoff_source as source, production_linked
from clinic_ui.runtime.frappe_gateway import Gateway
from .test_cashier_billing_handoff import NATIVE_PROCEDURE_NAMES


class DoctorBillingHandoffSourceTests(unittest.TestCase):
    def test_revision_timestamp_accepts_frappe_datetime_and_valid_timestamp_string(self):
        value = datetime(2026, 12, 11, 9, 1, 2, 345678)
        self.assertEqual(
            source._revision_timestamp(value), "2026-12-11 09:01:02.345678"
        )
        self.assertEqual(
            source._revision_timestamp("2026-12-11T09:01:02.345678"),
            "2026-12-11 09:01:02.345678",
        )
        self.assertIsNone(source._revision_timestamp("not-a-timestamp"))
        self.assertIsNone(source._revision_timestamp("2026-12-11"))
        self.assertIsNone(source._revision_timestamp(
            datetime.fromisoformat("2026-12-11T09:01:02+00:00")
        ))

    def test_projection_checks_business_docfields_but_accepts_known_system_columns(self):
        gateway = Mock()
        with patch.object(source, "_projected_fields_readable", return_value=True) as check:
            self.assertTrue(source._source_fields_readable(
                gateway, source.ENCOUNTER_DOCTYPE,
                ("appointment", "patient", "modified", "creation"),
            ))
        check.assert_called_once_with(
            gateway, source.ENCOUNTER_DOCTYPE, ("appointment", "patient")
        )

    def test_child_permission_check_excludes_only_explicit_system_columns(self):
        gateway = Mock()
        meta = gateway.frappe.get_meta.return_value
        meta.get_masked_fields.return_value = []
        business_fields = ("service_request", "lab_test_code", "observation_template")
        gateway._fields_readable.side_effect = lambda _meta, fields, parenttype=None: (
            tuple(fields) == business_fields
            and parenttype == source.ENCOUNTER_DOCTYPE
        )
        self.assertTrue(source._child_fields_readable(
            gateway, source.LAB_CHILD_DOCTYPE, source.ENCOUNTER_DOCTYPE,
            ("name", "service_request", "lab_test_code", "parent",
             "parenttype", "parentfield", "observation_template"),
        ))
        gateway._fields_readable.assert_called_once_with(
            meta, business_fields, parenttype=source.ENCOUNTER_DOCTYPE
        )

    def _shared_source_rows_fixture(self, labels=("CBC",)):
        children = [
            types.SimpleNamespace(
                doctype="Lab Prescription",
                name=f"CHILD-{index}",
                service_request=f"SR-{index}",
                lab_test_code=f"TPL-{index}",
                parent="ENC-1",
                parenttype="Patient Encounter",
                parentfield="lab_test_prescription",
                observation_template=None,
            )
            for index, _label in enumerate(labels, start=1)
        ]
        appointment = types.SimpleNamespace(
            name="APT-1", patient="PAT-1", practitioner="HP-1", company="Clinic"
        )
        encounter = types.SimpleNamespace(
            name="ENC-1",
            lab_test_prescription=children,
            procedure_prescription=[],
            therapies=[],
        )
        doctor = types.SimpleNamespace(op_consulting_charge_item="ITEM-CONSULT")
        requests = {
            f"SR-{index}": types.SimpleNamespace(
                name=f"SR-{index}", item_code=f"ITEM-{index}",
                template_dn=f"TPL-{index}", modified="2026-12-11 09:00:00",
                quantity=1, qty_invoiced=0, billing_status="Pending",
                status="Active",
            )
            for index, _label in enumerate(labels, start=1)
        }
        templates = {
            f"TPL-{index}": types.SimpleNamespace(
                doctype="Lab Test Template", name=f"TPL-{index}",
                item=f"ITEM-{index}", is_billable=1,
                lab_test_name=label, modified="2026-12-11 09:00:00",
                check_permission=Mock(),
            )
            for index, label in enumerate(labels, start=1)
        }
        gateway = Mock()
        gateway.frappe.session.user = "doctor@example.test"
        gateway.frappe.has_permission.return_value = True
        gateway.frappe.get_doc.side_effect = lambda _doctype, name: templates[name]
        return gateway, appointment, encounter, doctor, requests, templates

    def test_shared_catalogue_uses_template_lab_test_name_and_generic_consultation_label(self):
        fixture = self._shared_source_rows_fixture()
        gateway, appointment, encounter, doctor, requests, templates = fixture
        with patch.object(source, "_source_fields_readable", return_value=True) as fields_readable, \
             patch.object(source, "_child_fields_readable", return_value=True), \
             patch.object(source, "_service_request",
                          side_effect=lambda _g, name, *_args: requests[name]):
            result = source._read_source_rows(
                gateway, appointment, encounter, doctor, shared=True
            )
        self.assertIsNotNone(result)
        rows, item_refs, _revisions, entries = result
        self.assertEqual(item_refs, ("ITEM-CONSULT", "ITEM-1"))
        self.assertEqual(
            entries,
            (
                {"item_ref": "ITEM-1", "service_display": "CBC",
                 "source": "authorized_billing_catalogue"},
                {"item_ref": "ITEM-CONSULT", "service_display": "Consultation",
                 "source": "authorized_billing_catalogue"},
            ),
        )
        self.assertEqual(rows[0]["state"], "unknown")
        self.assertEqual(rows[0]["billing_status"], None)
        self.assertIn(
            unittest.mock.call(
                gateway, source.LAB_TEMPLATE_DOCTYPE,
                ("item", "is_billable", "modified", "lab_test_name"),
            ),
            fields_readable.call_args_list,
        )
        gateway.frappe.get_doc.assert_called_once_with("Lab Test Template", "TPL-1")
        gateway.validate_procedure_template.assert_not_called()
        templates["TPL-1"].check_permission.assert_called_once_with("read")

    def test_shared_catalogue_rejects_unsafe_template_label_and_item_collision(self):
        for labels in (("CBC\nprivate note",), ("CBC", "CBC")):
            with self.subTest(labels=labels):
                gateway, appointment, encounter, doctor, requests, _templates = (
                    self._shared_source_rows_fixture(labels)
                )
                if len(labels) > 1:
                    requests["SR-2"].item_code = "ITEM-1"
                with patch.object(source, "_source_fields_readable", return_value=True), \
                     patch.object(source, "_child_fields_readable", return_value=True), \
                     patch.object(source, "_service_request",
                                  side_effect=lambda _g, name, *_args: requests[name]):
                    self.assertIsNone(source._read_source_rows(
                        gateway, appointment, encounter, doctor, shared=True
                    ))

        gateway, appointment, encounter, doctor, requests, _templates = (
            self._shared_source_rows_fixture()
        )
        requests["SR-1"].item_code = "ITEM-CONSULT"
        with patch.object(source, "_source_fields_readable", return_value=True), \
             patch.object(source, "_child_fields_readable", return_value=True), \
             patch.object(source, "_service_request",
                          side_effect=lambda _g, name, *_args: requests[name]):
            self.assertIsNone(source._read_source_rows(
                gateway, appointment, encounter, doctor, shared=True
            ))

    def test_adapter_imports_without_unshipped_cashier_billing_runtime(self):
        script = """
import importlib.abc
import sys
import types
from unittest.mock import Mock, patch
class BlockUnshippedCashierRuntime(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname == "clinic_ui.runtime.cashier_appointment_billing":
            raise ModuleNotFoundError(fullname)
sys.meta_path.insert(0, BlockUnshippedCashierRuntime())
from clinic_ui.runtime import doctor_billing_handoff_source
assert callable(doctor_billing_handoff_source._native_evidence)
encounter = types.SimpleNamespace(
    doctype="Patient Encounter", name="ENC-1", docstatus=1,
    appointment="APT-1", patient="PAT-1", practitioner="HP-1",
    company="Clinic", modified="2026-12-11 09:00:00",
    creation="2026-12-11 09:00:00", drug_prescription=[],
    procedure_prescription=[], therapies=[], check_permission=Mock(),
)
seen = []
def sql(statement, args):
    seen.append((statement, args))
    return [(0,)]
frappe = types.SimpleNamespace(
    get_list=lambda *args, **kwargs: [{"name": "ENC-1"}],
    get_doc=lambda *args, **kwargs: encounter,
    db=types.SimpleNamespace(sql=sql),
)
gateway = types.SimpleNamespace(frappe=frappe)
with patch.object(doctor_billing_handoff_source, "_projected_fields_readable", return_value=True):
    assert doctor_billing_handoff_source._submitted_encounter(
        gateway, "APT-1", "PAT-1", "HP-1", "Clinic"
    ) is encounter
assert len(seen) == 1
assert "EXISTS" in seen[0][0] and "Medication Request" in seen[0][0]
assert "order_group = %s" in seen[0][0] and seen[0][1] == ("ENC-1",)
"""
        env = os.environ.copy()
        package_root = Path(__file__).resolve().parents[2]
        inherited_path = env.get("PYTHONPATH")
        env["PYTHONPATH"] = (
            str(package_root)
            if not inherited_path
            else str(package_root) + os.pathsep + inherited_path
        )
        result = subprocess.run(
            [sys.executable, "-c", script],
            capture_output=True,
            text=True,
            env=env,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_two_ordinary_doctors_can_only_select_their_own_completed_visit(self):
        assigned = {
            "APT-A": "doctor-a@example.test",
            "APT-B": "doctor-b@example.test",
        }
        visited = []

        def evidence(_gateway, appointment_number, doctor, recipient_user):
            visited.append((appointment_number, doctor, recipient_user))
            if assigned.get(appointment_number) != doctor:
                return None
            revision = f"revision-{appointment_number}"
            source_facts = {
                "site": "clinic.local",
                "company": "Clinic",
                "appointment_number": appointment_number,
                "source_revision": revision,
                "event_id": f"reprojection-{appointment_number}",
                "event": "authorized_reprojection",
                "native_submit_succeeded": False,
                "reprojection_authorized": True,
                "sources": [{
                    "source_ref": appointment_number,
                    "appointment_number": appointment_number,
                    "kind": "consultation",
                    "item_ref": "ITEM-CONSULT",
                    "quantity": 1,
                    "billing_status": None,
                    "state": "unknown",
                }],
                "catalogue": {
                    "site": "clinic.local",
                    "company": "Clinic",
                    "authorized": True,
                    "entries": [{
                        "item_ref": "ITEM-CONSULT",
                        "service_display": "Consultation",
                        "source": "authorized_billing_catalogue",
                    }],
                },
            }
            producer = {
                "user": doctor,
                "role_code": "DOC",
                "site": "clinic.local",
                "company": "Clinic",
                "assigned_appointment_number": appointment_number,
                "authorized": True,
            }
            recipient = {
                "user": recipient_user,
                "role_code": "CAS",
                "site": "clinic.local",
                "company": "Clinic",
                "authorized": True,
            }
            return source_facts, producer, recipient, revision

        doctor_a = Mock()
        doctor_a.site = "clinic.local"
        doctor_a.current_session.user = "doctor-a@example.test"
        doctor_b = Mock()
        doctor_b.site = "clinic.local"
        doctor_b.current_session.user = "doctor-b@example.test"

        def selected(gateway, allowed, **_kwargs):
            actor = gateway.current_session.user
            role = "DOC" if actor.startswith("doctor-") else "CAS"
            return (object(), types.SimpleNamespace(user=actor), role)

        with patch.object(
            source.production_read, "authorize_if_selected", side_effect=selected
        ), patch.object(source, "_native_evidence", side_effect=evidence):
            handoff_a = source.reproject_completed_encounter(
                doctor_a, "APT-A", "cashier@example.test"
            )
            handoff_b = source.reproject_completed_encounter(
                doctor_b, "APT-B", "cashier@example.test"
            )
            with self.assertRaises(LinkedEncounterError):
                source.reproject_completed_encounter(
                    doctor_b, "APT-A", "cashier@example.test"
                )

        self.assertEqual(handoff_a.producer_user, "doctor-a@example.test")
        self.assertEqual(handoff_a.appointment_number, "APT-A")
        self.assertEqual(handoff_b.producer_user, "doctor-b@example.test")
        self.assertEqual(handoff_b.appointment_number, "APT-B")
        self.assertEqual(visited, [
            ("APT-A", "doctor-a@example.test", "cashier@example.test"),
            ("APT-B", "doctor-b@example.test", "cashier@example.test"),
            ("APT-A", "doctor-b@example.test", "cashier@example.test"),
        ])

    def test_requires_strict_current_doc_session_before_loading_native_sources(self):
        gateway = Mock()
        with patch.object(source.production_read, "authorize_if_selected", return_value=None):
            with self.assertRaises(LinkedEncounterError):
                source.reproject_completed_encounter(
                    gateway, "APT-1", "cashier@example.test"
                )
        gateway.frappe.get_doc.assert_not_called()

    def test_does_not_infer_reprojection_authority_from_client_values(self):
        gateway = Mock()
        with patch.object(
            source.production_read, "authorize_if_selected",
            return_value=(object(), types.SimpleNamespace(user="doctor@example.test"), "DOC"),
        ), patch.object(source, "_native_evidence", side_effect=AssertionError("must fail early")):
            with self.assertRaises(LinkedEncounterError):
                source.reproject_completed_encounter(
                    gateway,
                    "APT-1",
                    "cashier@example.test",
                    native_submit_succeeded=True,
                    reprojection_authorized=True,
                )

    def test_recipient_is_unresolved_on_multicompany_site_without_company_binding(self):
        gateway = Mock()
        gateway.site = "clinic.local"
        gateway.setting.return_value = {
            "DOC": ["Doctor"],
            "CAS": ["Cashier"],
        }
        gateway.frappe.db.get_value.return_value = {
            "name": "cashier@example.test",
            "enabled": 1,
            "user_type": "System User",
        }
        gateway.frappe.db.get_values.return_value = [("Cashier",)]
        gateway.frappe.get_all.side_effect = lambda doctype, **kwargs: (
            [
                {"name": "Clinic", "is_group": 0},
                {"name": "Other Clinic", "is_group": 0},
            ]
            if doctype == "Company"
            else []
        )
        gateway.frappe.has_permission.side_effect = lambda doctype, **kwargs: True

        self.assertIsNone(
            source._recipient_evidence(
                gateway, "cashier@example.test", "Clinic"
            )
        )
        gateway.frappe.db.get_value.assert_called_once()

    def test_recipient_is_unresolved_without_native_sales_invoice_read(self):
        gateway = Mock()
        gateway.setting.return_value = {"CAS": ["Cashier"]}
        gateway.frappe.db.get_value.return_value = {
            "name": "cashier@example.test",
            "enabled": 1,
            "user_type": "System User",
        }
        gateway.frappe.db.get_values.return_value = [("Cashier",)]
        gateway.frappe.get_all.side_effect = lambda doctype, **kwargs: (
            [{"name": "Clinic", "is_group": 0}] if doctype == "Company" else []
        )
        gateway.frappe.get_doc.return_value = types.SimpleNamespace(
            name="Clinic", is_group=0
        )
        gateway.frappe.has_permission.side_effect = lambda doctype, **kwargs: (
            doctype == "Company"
        )

        self.assertIsNone(
            source._recipient_evidence(
                gateway, "cashier@example.test", "Clinic"
            )
        )
        self.assertIn(
            "Sales Invoice",
            [call.args[0] for call in gateway.frappe.has_permission.call_args_list],
        )

    def test_company_read_and_cas_role_without_financial_read_are_not_enough(self):
        gateway = Mock()
        gateway.setting.return_value = {"CAS": ["Cashier"]}
        gateway.frappe.db.get_value.return_value = {
            "name": "cashier@example.test",
            "enabled": 1,
            "user_type": "System User",
        }
        gateway.frappe.db.get_values.return_value = [("Cashier",)]
        gateway.frappe.get_all.side_effect = lambda doctype, **kwargs: (
            [{"name": "Clinic", "is_group": 0}] if doctype == "Company" else []
        )
        gateway.frappe.get_doc.return_value = types.SimpleNamespace(
            name="Clinic", is_group=0
        )
        gateway.frappe.has_permission.side_effect = lambda doctype, **kwargs: (
            doctype == "Company"
        )

        self.assertIsNone(
            source._recipient_evidence(
                gateway, "cashier@example.test", "Clinic"
            )
        )

    def test_inactive_system_user_is_not_a_handoff_recipient(self):
        gateway = Mock()
        gateway.setting.return_value = {"CAS": ["Cashier"]}
        gateway.frappe.db.get_value.return_value = {
            "name": "cashier@example.test",
            "enabled": 0,
            "user_type": "System User",
        }
        gateway.frappe.db.get_values.return_value = [("Cashier",)]
        self.assertIsNone(
            source._recipient_evidence(
                gateway, "cashier@example.test", "Clinic"
            )
        )
        gateway.frappe.get_all.assert_not_called()
        gateway.frappe.has_permission.assert_not_called()

    def test_recipient_is_unresolved_for_company_scope_mismatch(self):
        gateway = Mock()
        gateway.setting.return_value = {
            "DOC": ["Doctor"],
            "CAS": ["Cashier"],
        }
        gateway.frappe.db.get_value.return_value = {
            "name": "cashier@example.test",
            "enabled": 1,
            "user_type": "System User",
        }
        gateway.frappe.db.get_values.return_value = [("Cashier",)]
        gateway.frappe.get_all.side_effect = lambda doctype, **kwargs: (
            [{"name": "Clinic", "is_group": 0}]
            if doctype == "Company"
            else [{
                "name": "USER-PERM-OTHER",
                "user": "cashier@example.test",
                "allow": "Company",
                "for_value": "Other Clinic",
                "apply_to_all_doctypes": 0,
                "applicable_for": "Sales Invoice",
            }]
        )
        gateway.frappe.get_doc.return_value = types.SimpleNamespace(
            name="Clinic", is_group=0
        )
        gateway.frappe.has_permission.return_value = True

        self.assertIsNone(
            source._recipient_evidence(
                gateway, "cashier@example.test", "Clinic"
            )
        )
        gateway.frappe.get_doc.assert_not_called()

    def test_recipient_evidence_uses_financial_company_scope_not_clinical_access(self):
        gateway = Mock()
        gateway.site = "clinic.local"
        gateway.setting.return_value = {
            "DOC": ["Doctor"],
            "CAS": ["Cashier"],
        }
        gateway.frappe.db.get_value.return_value = {
            "name": "cashier@example.test",
            "enabled": 1,
            "user_type": "System User",
        }
        gateway.frappe.db.get_values.return_value = [("Cashier",)]
        gateway.frappe.get_all.side_effect = lambda doctype, **kwargs: (
            [
                {"name": "Clinic", "is_group": 0},
                {"name": "Other Clinic", "is_group": 0},
            ]
            if doctype == "Company"
            else [{
                "name": "USER-PERM-1",
                "user": "cashier@example.test",
                "allow": "Company",
                "for_value": "Clinic",
                "apply_to_all_doctypes": 0,
                "applicable_for": "Sales Invoice",
            }]
        )
        gateway.frappe.get_doc.return_value = types.SimpleNamespace(
            name="Clinic", is_group=0
        )
        gateway.frappe.has_permission.return_value = True

        self.assertEqual(
            source._recipient_evidence(
                gateway, "cashier@example.test", "Clinic"
            ),
            {
                "user": "cashier@example.test",
                "role_code": "CAS",
                "site": "clinic.local",
                "company": "Clinic",
                "authorized": True,
            },
        )
        gateway.frappe.get_doc.assert_called_once_with("Company", "Clinic")
        self.assertEqual(gateway.frappe.get_all.call_count, 2)
        self.assertEqual(
            gateway.frappe.has_permission.call_args.args[0], "Company"
        )
        self.assertEqual(
            [call.args[0] for call in gateway.frappe.has_permission.call_args_list],
            ["Sales Invoice", "Company"],
        )

    def test_single_company_site_needs_no_redundant_user_permission(self):
        gateway = Mock()
        gateway.setting.return_value = {"CAS": ["Cashier"]}
        gateway.frappe.db.get_value.return_value = {
            "name": "cashier@example.test",
            "enabled": 1,
            "user_type": "System User",
        }
        gateway.frappe.db.get_values.return_value = [("Cashier",)]
        gateway.frappe.get_all.side_effect = lambda doctype, **kwargs: (
            [{"name": "Clinic", "is_group": 0}] if doctype == "Company" else []
        )
        gateway.frappe.get_doc.return_value = types.SimpleNamespace(
            name="Clinic", is_group=0
        )
        gateway.frappe.has_permission.return_value = True

        self.assertIsNotNone(
            source._recipient_evidence(
                gateway, "cashier@example.test", "Clinic"
            )
        )
        self.assertEqual(
            [call.args[0] for call in gateway.frappe.has_permission.call_args_list],
            ["Sales Invoice", "Company"],
        )

    def test_current_recipient_read_revalidates_exact_cas_session_and_company(self):
        gateway = Mock()
        expected = {
            "user": "cashier@example.test",
            "role_code": "CAS",
            "site": "clinic.local",
            "company": "Clinic",
            "authorized": True,
        }
        with patch.object(
            source.production_read, "authorize_if_selected",
            return_value=(object(), types.SimpleNamespace(user="cashier@example.test"), "CAS"),
        ) as auth, patch.object(
            source, "_recipient_evidence", return_value=expected
        ) as verify:
            self.assertEqual(
                source.authorize_handoff_recipient(
                    gateway, "cashier@example.test", "Clinic"
                ),
                expected,
            )
        auth.assert_called_once_with(
            gateway, frozenset({"CAS"}), strict_selection=True
        )
        verify.assert_called_once_with(
            gateway, "cashier@example.test", "Clinic"
        )

    def test_current_recipient_read_denies_if_session_is_not_exact_handoff_recipient(self):
        gateway = Mock()
        with patch.object(
            source.production_read, "authorize_if_selected",
            return_value=(object(), types.SimpleNamespace(user="other@example.test"), "CAS"),
        ), patch.object(source, "_recipient_evidence") as verify:
            with self.assertRaises(LinkedEncounterError):
                source.authorize_handoff_recipient(
                    gateway, "cashier@example.test", "Clinic"
                )
        verify.assert_not_called()

    def test_company_bound_cashier_receives_only_sanitized_snapshot_and_no_client_facts(self):
        gateway = Mock()
        gateway.site = "clinic.local"
        gateway.frappe.session.user = "doctor@example.test"
        gateway.linked_context.return_value = {
            "appointment": "APT-1",
            "patient": "PAT-1",
            "practitioner": "HP-1",
            "status": "Closed",
            "_alternative": False,
        }
        gateway.setting.return_value = {
            "DOC": ["Doctor"],
            "CAS": ["Cashier"],
        }
        gateway.frappe.db.get_value.return_value = {
            "name": "cashier@example.test",
            "enabled": 1,
            "user_type": "System User",
        }
        gateway.frappe.db.get_values.return_value = [("Cashier",)]
        gateway.frappe.db.sql.return_value = [(0,)]
        gateway.frappe.get_all.side_effect = lambda doctype, **kwargs: (
            [{"name": "Clinic", "is_group": 0}] if doctype == "Company" else []
        )
        appointment = types.SimpleNamespace(
            doctype="Patient Appointment",
            name="APT-1", patient="PAT-1", practitioner="HP-1",
            company="Clinic", status="Closed", invoiced=0,
            modified="2026-12-11 09:00:00", check_permission=Mock(),
        )
        encounter = types.SimpleNamespace(
            doctype="Patient Encounter",
            name="ENC-1", docstatus=1, appointment="APT-1", patient="PAT-1",
            practitioner="HP-1", company="Clinic",
            modified="2026-12-11 09:01:00",
            creation="2026-12-11 09:01:00",
            drug_prescription=[],
            lab_test_prescription=[],
            procedure_prescription=[],
            therapies=[],
            check_permission=Mock(),
        )
        practitioner = types.SimpleNamespace(
            doctype="Healthcare Practitioner",
            name="HP-1", user_id="doctor@example.test", status="Active",
            op_consulting_charge_item="ITEM-CONSULT",
            modified="2026-12-11 08:00:00", check_permission=Mock(),
        )
        item_docs = {
            "ITEM-CONSULT": types.SimpleNamespace(
                doctype="Item",
                name="ITEM-CONSULT", item_code="ITEM-CONSULT",
                item_name="Consultation", modified="2026-12-11 08:00:00",
                check_permission=Mock(),
            ),
            "ITEM-LAB": types.SimpleNamespace(
                doctype="Item",
                name="ITEM-LAB", item_code="ITEM-LAB",
                item_name="CBC", modified="2026-12-11 08:30:00",
                check_permission=Mock(),
            ),
        }
        company_doc = types.SimpleNamespace(
            name="Clinic", is_group=0, check_permission=Mock()
        )
        service_request = types.SimpleNamespace(
            doctype="Service Request", docstatus=1,
            name="SR-1", order_group="ENC-1",
            source_doc="Patient Encounter", practitioner="HP-1",
            patient="PAT-1", company="Clinic",
            template_dt="Lab Test Template", template_dn="LAB-TEMPLATE-1",
            item_code="ITEM-LAB", modified="2026-12-11 09:02:00",
            quantity=2, qty_invoiced=0, billing_status="Pending",
            status="Active", insurance_coverage=None,
            check_permission=Mock(),
        )
        child = types.SimpleNamespace(
            doctype="Lab Prescription",
            name="LAB-CHILD-1",
            service_request="SR-1",
            lab_test_code="LAB-TEMPLATE-1",
            parent="ENC-1",
            parenttype="Patient Encounter",
            parentfield="lab_test_prescription",
            observation_template=None,
        )
        encounter.lab_test_prescription = [child]
        template = types.SimpleNamespace(
            doctype="Lab Test Template",
            name="LAB-TEMPLATE-1",
            item="ITEM-LAB",
            is_billable=1,
            modified="2026-12-11 09:01:30",
            check_permission=Mock(),
        )
        def get_doc(doctype, name):
            if doctype == "Patient Appointment" and name == "APT-1":
                return appointment
            if doctype == "Healthcare Practitioner" and name == "HP-1":
                return practitioner
            if doctype == "Patient Encounter" and name == "ENC-1":
                return encounter
            if doctype == "Service Request" and name == "SR-1":
                return service_request
            if doctype == "Lab Test Template" and name == "LAB-TEMPLATE-1":
                return template
            if doctype == "Item":
                return item_docs[name]
            if doctype == "Company" and name == "Clinic":
                return company_doc
            raise AssertionError(f"unexpected native read: {doctype} {name}")

        def has_permission(doctype, *, ptype, user, doc=None, **kwargs):
            if user == "cashier@example.test":
                assert doctype in ("Sales Invoice", "Company"), (
                    "CAS must not need clinical access"
                )
                return ptype == "read"
            assert user == "doctor@example.test"
            return True

        def get_list(doctype, **kwargs):
            if doctype == "Patient Appointment":
                return [{"name": "APT-1"}]
            if doctype == "Healthcare Practitioner":
                return [{
                    "name": "HP-1",
                    "user_id": "doctor@example.test",
                    "status": "Active",
                }]
            if doctype == "Patient Encounter":
                return [{"name": "ENC-1"}]
            raise AssertionError(f"unexpected native list: {doctype}")

        gateway.frappe.get_doc.side_effect = get_doc
        gateway.frappe.get_list.side_effect = get_list
        gateway.frappe.has_permission.side_effect = has_permission
        with patch.object(
            source.production_read, "authorize_if_selected"
        ) as auth, patch.object(
            production_linked, "_projected_fields_readable", return_value=True
        ), patch.object(
            source, "_projected_fields_readable", return_value=True
        ), patch.object(
            source, "_child_fields_readable", return_value=True
        ):
            auth.return_value = (
                object(), types.SimpleNamespace(user="doctor@example.test"), "DOC"
            )
            handoff = source.reproject_completed_encounter(
                gateway, "APT-1", "cashier@example.test"
            )
        recipient = {
            "user": "cashier@example.test",
            "role_code": "CAS",
            "site": "clinic.local",
            "company": "Clinic",
            "authorized": True,
        }
        projection = cashier_projection(handoff, recipient)
        self.assertEqual(
            projection["rows"],
            [
                {
                    "kind": "consultation",
                    "service_display": "Consultation",
                    "quantity": 1,
                    "billing_status_at_snapshot": None,
                    "state": "unknown",
                },
                {
                    "kind": "lab",
                    "service_display": "CBC",
                    "quantity": 2,
                    "billing_status_at_snapshot": "Pending",
                    "state": "snapshot",
                },
            ],
        )
        self.assertFalse(
            {"source_ref", "item_ref", "patient", "notes", "clinical_result"}
            & set(projection)
        )
        auth.assert_called_once_with(
            gateway, frozenset({"DOC"}), strict_selection=True
        )
        gateway.linked_context.assert_called_once_with("APT-1")
        cashier_acl_checks = [
            call.args[0]
            for call in gateway.frappe.has_permission.call_args_list
            if call.kwargs.get("user") == "cashier@example.test"
        ]
        self.assertEqual(cashier_acl_checks, ["Sales Invoice", "Company"])
        appointment.check_permission.assert_called_once_with("read")
        practitioner.check_permission.assert_called_once_with("read")
        encounter.check_permission.assert_called_once_with("read")
        service_request.check_permission.assert_called_once_with("read")
        template.check_permission.assert_called_once_with("read")
        gateway.frappe.db.sql.assert_called_once()
        sql, args = gateway.frappe.db.sql.call_args.args
        self.assertIn("EXISTS", sql)
        self.assertIn("`tabMedication Request`", sql)
        self.assertIn("order_group = %s", sql)
        self.assertEqual(args, ("ENC-1",))
        self.assertFalse(
            any(
                call.args and call.args[0] == "Medication Request"
                for call in gateway.frappe.get_doc.call_args_list
            )
        )
        self.assertFalse(
            any(
                "note" in key.lower() or "result" in key.lower()
                for row in projection["rows"]
                for key in row
            )
        )
        with self.assertRaises(LinkedEncounterError):
            source.reproject_completed_encounter(
                gateway,
                "APT-1",
                "cashier@example.test",
                notes="requester-supplied clinical notes",
            )

    def test_catalogue_label_uses_exact_readable_item_name_and_never_price(self):
        gateway = Mock()
        item = Mock()
        item.doctype = "Item"
        item.name = "ITEM-1"
        item.item_code = "ITEM-1"
        item.item_name = "Consultation"
        item.check_permission.return_value = None
        with patch.object(source, "_projected_fields_readable", return_value=True):
            gateway.frappe.get_doc.return_value = item
            self.assertEqual(
                source._catalogue_entry(gateway, "ITEM-1"),
                {
                    "item_ref": "ITEM-1",
                    "service_display": "Consultation",
                    "source": "authorized_billing_catalogue",
                },
            )
        gateway.frappe.get_doc.assert_called_once_with("Item", "ITEM-1")
        self.assertNotIn("price", gateway.frappe.get_doc.call_args.kwargs)

    def test_submitted_encounter_requires_one_permission_filtered_exact_match(self):
        gateway = Mock()
        gateway.frappe.get_list.return_value = [
            {"name": "ENC-1"},
            {"name": "ENC-2"},
        ]
        with patch.object(source, "_projected_fields_readable", return_value=True):
            self.assertIsNone(
                source._submitted_encounter(
                    gateway, "APT-1", "PAT-1", "HP-1", "Clinic"
                )
            )
        gateway.frappe.get_doc.assert_not_called()

    def test_submitted_encounter_rejects_cross_visit_document_fields(self):
        encounter = types.SimpleNamespace(
            doctype="Patient Encounter",
            name="ENC-1",
            docstatus=1,
            appointment="APT-OTHER",
            patient="PAT-1",
            practitioner="HP-1",
            company="Clinic",
            modified="2026-12-11 09:00:00",
            creation="2026-12-11 09:00:00",
            drug_prescription=[],
            procedure_prescription=[],
            therapies=[],
            check_permission=Mock(),
        )
        gateway = Mock()
        gateway.frappe.get_list.return_value = [{"name": "ENC-1"}]
        gateway.frappe.get_doc.return_value = encounter
        gateway.frappe.db.sql.return_value = [(0,)]
        with patch.object(source, "_projected_fields_readable", return_value=True):
            self.assertIsNone(
                source._submitted_encounter(
                    gateway, "APT-1", "PAT-1", "HP-1", "Clinic"
                )
            )
        encounter.check_permission.assert_called_once_with("read")

    def test_submitted_encounter_requires_native_creation_witness(self):
        encounter = types.SimpleNamespace(
            doctype="Patient Encounter",
            name="ENC-1",
            docstatus=1,
            appointment="APT-1",
            patient="PAT-1",
            practitioner="HP-1",
            company="Clinic",
            modified="2026-12-11 09:00:00",
            creation=None,
            drug_prescription=[],
            procedure_prescription=[],
            therapies=[],
            check_permission=Mock(),
        )
        gateway = Mock()
        gateway.frappe.get_list.return_value = [{"name": "ENC-1"}]
        gateway.frappe.get_doc.return_value = encounter
        gateway.frappe.db.sql.return_value = [(0,)]
        with patch.object(source, "_projected_fields_readable", return_value=True):
            self.assertIsNone(
                source._submitted_encounter(
                    gateway, "APT-1", "PAT-1", "HP-1", "Clinic"
                )
            )

    def _submitted_encounter_gateway(self, medication_state="empty", sql_result=(0,)):
        encounter = types.SimpleNamespace(
            doctype="Patient Encounter",
            name="ENC-1",
            docstatus=1,
            appointment="APT-1",
            patient="PAT-1",
            practitioner="HP-1",
            company="Clinic",
            modified="2026-12-11 09:00:00",
            creation="2026-12-11 09:00:00",
            drug_prescription=(
                [] if medication_state == "empty" else [types.SimpleNamespace(
                    doctype="Drug Prescription", name="DP-1", parent="ENC-1",
                    parenttype="Patient Encounter",
                    parentfield="drug_prescription",
                    medication_request="MR-1",
                )]
            ),
            lab_test_prescription=[],
            procedure_prescription=[],
            therapies=[],
            check_permission=Mock(),
        )
        gateway = Mock()
        gateway.frappe.get_list.return_value = [{"name": "ENC-1"}]
        gateway.frappe.get_doc.return_value = encounter
        gateway.frappe.db.sql.return_value = [sql_result]
        return gateway, encounter

    def test_submitted_encounter_requires_readable_drug_prescription_table(self):
        gateway, encounter = self._submitted_encounter_gateway()
        with patch.object(
            source,
            "_projected_fields_readable",
            side_effect=lambda _gateway, _doctype, fields: (
                "drug_prescription" not in tuple(fields)
            ),
        ):
            self.assertIsNone(
                source._submitted_encounter(
                    gateway, "APT-1", "PAT-1", "HP-1", "Clinic"
                )
            )
        gateway.frappe.get_doc.assert_not_called()
        encounter.check_permission.assert_not_called()

    def test_submitted_encounter_requires_proven_empty_drug_prescription_child_collection(self):
        for value in (None, "rows", {"row": 1}, [object()], (object(),)):
            with self.subTest(value=value):
                gateway, encounter = self._submitted_encounter_gateway()
                encounter.drug_prescription = value
                with patch.object(
                    source, "_projected_fields_readable", return_value=True
                ):
                    self.assertIsNone(
                        source._submitted_encounter(
                            gateway, "APT-1", "PAT-1", "HP-1", "Clinic"
                        )
                    )

    def test_submitted_encounter_rejects_any_medication_request_for_order_group(self):
        for result in ((1,), (2,), (True,), ("1",), (None,)):
            with self.subTest(result=result):
                gateway, _encounter = self._submitted_encounter_gateway(
                    sql_result=result
                )
                with patch.object(
                    source, "_projected_fields_readable", return_value=True
                ):
                    self.assertIsNone(
                        source._submitted_encounter(
                            gateway, "APT-1", "PAT-1", "HP-1", "Clinic"
                        )
                    )
        gateway, _encounter = self._submitted_encounter_gateway()
        gateway.frappe.db.sql.return_value = []
        with patch.object(
            source, "_projected_fields_readable", return_value=True
        ):
            self.assertIsNone(
                source._submitted_encounter(
                    gateway, "APT-1", "PAT-1", "HP-1", "Clinic"
                )
            )
        gateway, _encounter = self._submitted_encounter_gateway()
        gateway.frappe.db.sql.side_effect = RuntimeError("ledger unavailable")
        with patch.object(
            source, "_projected_fields_readable", return_value=True
        ):
            self.assertIsNone(
                source._submitted_encounter(
                    gateway, "APT-1", "PAT-1", "HP-1", "Clinic"
                )
            )

    def test_submitted_encounter_reads_only_scoped_medication_request_existence(self):
        gateway, encounter = self._submitted_encounter_gateway()
        with patch.object(
            source, "_projected_fields_readable", return_value=True
        ):
            self.assertIs(
                source._submitted_encounter(
                    gateway, "APT-1", "PAT-1", "HP-1", "Clinic"
                ),
                encounter,
            )
        gateway.frappe.db.sql.assert_called_once()
        statement, params = gateway.frappe.db.sql.call_args.args
        self.assertIn("EXISTS", statement)
        self.assertIn("`tabMedication Request`", statement)
        self.assertIn("order_group = %s", statement)
        self.assertEqual(params, ("ENC-1",))
        self.assertNotIn("medication_item", statement)
        self.assertNotIn("patient", statement)
        self.assertFalse(
            any(
                "Medication Request" in call.args
                for call in gateway.frappe.get_doc.call_args_list
            )
        )

    def test_medication_encounter_never_publishes_partial_service_handoff(self):
        appointment = types.SimpleNamespace(
            doctype="Patient Appointment",
            name="APT-1",
            patient="PAT-1",
            practitioner="HP-1",
            company="Clinic",
            status="Closed",
            invoiced=0,
            modified="2026-12-11 09:00:00",
            check_permission=Mock(),
        )
        practitioner = types.SimpleNamespace(
            doctype="Healthcare Practitioner",
            name="HP-1",
            user_id="doctor@example.test",
            status="Active",
            op_consulting_charge_item="ITEM-CONSULT",
            modified="2026-12-11 08:00:00",
            check_permission=Mock(),
        )
        item = types.SimpleNamespace(
            doctype="Item", name="ITEM-CONSULT", item_code="ITEM-CONSULT",
            item_name="Consultation", modified="2026-12-11 08:00:00",
            check_permission=Mock(),
        )
        selected = (
            object(),
            types.SimpleNamespace(user="doctor@example.test"),
            "DOC",
        )
        recipient = {
            "user": "cashier@example.test", "role_code": "CAS",
            "site": "clinic.local", "company": "Clinic", "authorized": True,
        }
        for case, medication_state, sql_result in (
            ("child", "child", (0,)),
            ("orphan request", "empty", (1,)),
            ("no medication", "empty", (0,)),
        ):
            for publish, args, role in (
                (source.reproject_completed_encounter, ("cashier@example.test",), "CAS"),
                (source.publish_shared_completed_encounter, (), "CAS_SHARED"),
            ):
                with self.subTest(case=case, role=role):
                    gateway, encounter = self._submitted_encounter_gateway(
                        medication_state=medication_state, sql_result=sql_result
                    )
                    gateway.site = "clinic.local"
                    gateway.frappe.session.user = "doctor@example.test"
                    gateway.frappe.get_doc.side_effect = lambda doctype, name: {
                        (source.APPOINTMENT_DOCTYPE, "APT-1"): appointment,
                        (source.PRACTITIONER_DOCTYPE, "HP-1"): practitioner,
                        (source.ENCOUNTER_DOCTYPE, "ENC-1"): encounter,
                        (source.ITEM_DOCTYPE, "ITEM-CONSULT"): item,
                    }[doctype, name]
                    with patch.object(
                        source, "billing_appointment", return_value="APT-1"
                    ), patch.object(
                        source, "_projected_fields_readable", return_value=True
                    ), patch.object(
                        source.production_read, "authorize_if_selected", return_value=selected
                    ), patch.object(
                        source, "_recipient_evidence", return_value=recipient
                    ), patch.object(
                        source, "_read_source_rows", wraps=source._read_source_rows
                    ) as read_rows, patch.object(
                        source, "produce_handoff", wraps=source.produce_handoff
                    ) as produce:
                        if case == "no medication":
                            handoff = publish(gateway, "APT-1", *args)
                            self.assertEqual(handoff.recipient_role_code, role)
                            self.assertEqual([row.kind for row in handoff.rows], ["consultation"])
                            read_rows.assert_called_once()
                            produce.assert_called_once()
                        else:
                            with self.assertRaisesRegex(
                                LinkedEncounterError, "^billing handoff source unavailable$"
                            ):
                                publish(gateway, "APT-1", *args)
                            read_rows.assert_not_called()
                            produce.assert_not_called()
                    if case == "child":
                        gateway.frappe.db.sql.assert_not_called()
                    else:
                        gateway.frappe.db.sql.assert_called_once()
                        statement, params = gateway.frappe.db.sql.call_args.args
                        self.assertIn("EXISTS", statement)
                        self.assertIn("`tabMedication Request`", statement)
                        self.assertIn("order_group = %s", statement)
                        self.assertEqual(params, ("ENC-1",))
                    if case != "no medication":
                        self.assertEqual(
                            [call.args[0] for call in gateway.frappe.get_doc.call_args_list],
                            [
                                source.APPOINTMENT_DOCTYPE,
                                source.PRACTITIONER_DOCTYPE,
                                source.ENCOUNTER_DOCTYPE,
                            ],
                        )

    def _medication_publication(
        self, *, state="recorded", extra_request=False, with_medications=True,
        with_procedures=False, procedure_name="ทำแผลที่แขน",
    ):
        from clinic_ui.runtime import doctor_medication_billing as medications

        gateway, encounter = self._submitted_encounter_gateway("child")
        gateway.site = "clinic.local"
        actor = "doctor@example.test"
        frappe = gateway.frappe
        frappe.session.user = actor
        doc = types.SimpleNamespace
        child = encounter.drug_prescription[0]
        child.medication, child.drug_code, child.docstatus = "MED-1", "ITEM-MED", 1
        if not with_medications:
            encounter.drug_prescription = []
        appointment = doc(
            doctype="Patient Appointment", name="APT-1", patient="PAT-1",
            practitioner="HP-1", company="Clinic", status="Closed", invoiced=0,
            modified=encounter.modified, check_permission=Mock(),
        )
        practitioner = doc(
            doctype="Healthcare Practitioner", name="HP-1", user_id=actor,
            status="Active", op_consulting_charge_item="ITEM-CONSULT",
            modified=encounter.modified, check_permission=Mock(),
        )
        patient = doc(
            doctype="Patient", name="PAT-1", status="Active",
            customer="CUST-1", check_permission=Mock(),
        )
        item = doc(
            doctype="Item", name="ITEM-MED", item_code="ITEM-MED",
            item_name="Tablet pack", is_stock_item=1, is_sales_item=1,
            disabled=0, stock_uom="Box", modified=encounter.modified,
            check_permission=Mock(),
        )
        request = doc(
            doctype="Medication Request", name="MR-1", docstatus=1,
            patient="PAT-1", practitioner="HP-1", company="Clinic", order_group="ENC-1",
            status="active-Medication Request Status", billing_status="Pending",
            medication="MED-1", medication_item="ITEM-MED", quantity=2, qty_invoiced=0,
            number_of_repeats_allowed=0.0, total_dispensable_quantity=2.0,
            modified=encounter.modified, check_permission=Mock(),
        )
        documents = {
            (row.doctype, row.name): row
            for row in (appointment, practitioner, encounter, patient, item, request)
        }
        service_requests = []
        if with_procedures:
            service_item = doc(doctype="Item", name="ITEM-SVC", item_code="ITEM-SVC",
                               modified=encounter.modified)
            for index, doctype, label in (
                (1, "Lab Test Template", "CBC"),
                (2, "Clinical Procedure Template", procedure_name),
                (3, "Clinical Procedure Template", "Dressing change"),
            ):
                template = doc(
                    doctype=doctype, name=label, template=label, lab_test_name=label,
                    item=service_item.name, modified=f"2026-12-11 09:00:0{index}",
                    is_billable=1, check_permission=Mock(),
                )
                request_id = f"SR-{index}"
                is_lab = index == 1
                parentfield = "lab_test_prescription" if is_lab else "procedure_prescription"
                getattr(encounter, parentfield).append(doc(
                    doctype="Lab Prescription" if is_lab else "Procedure Prescription",
                    name=f"CHILD-{index}", service_request=request_id, lab_test_code=label,
                    procedure=label, no_of_sessions=1, docstatus=1, parent=encounter.name,
                    parenttype=encounter.doctype, parentfield=parentfield,
                ))
                documents[doctype, label] = template
                documents["Service Request", request_id] = doc(
                    doctype="Service Request", name=request_id, docstatus=1, patient="PAT-1",
                    practitioner="HP-1", company="Clinic", order_group="ENC-1",
                    source_doc="Patient Encounter", template_dt=doctype, template_dn=label,
                    item_code=service_item.name, quantity=1.0, qty_invoiced=0,
                    billing_status="Pending", status="active-Request Status",
                    modified=f"2026-12-11T10:00:0{index}", check_permission=Mock(),
                )
                service_requests.append({"name": request_id})
            gateway.validate_procedure_template.side_effect = lambda name: (
                documents["Clinical Procedure Template", name], service_item,
            )
            frappe.service_requests = service_requests
        masks = {}
        frappe.get_doc.side_effect = lambda doctype, name: documents[doctype, name]
        frappe.has_permission.return_value = True
        frappe.get_list.side_effect = lambda doctype, **_kwargs: {
            "Patient Encounter": [{"name": "ENC-1"}],
            "Medication Request": [{"name": "MR-1"}],
            "Service Request": service_requests,
        }[doctype]
        frappe.db.count.side_effect = lambda doctype, **_kwargs: {
            "Medication Request": 2 if extra_request else 1,
        }[doctype]
        frappe.get_meta.side_effect = lambda doctype: doc(
            get_field=lambda name: doc(fieldname=name, permlevel=0),
            get_permlevel_access=lambda *_args, **_kwargs: [0],
            get_masked_fields=lambda **_kwargs: [
                doc(fieldname=name) for name in masks.get(doctype, ())
            ],
        )
        gateway._fields_readable = Gateway._fields_readable.__get__(gateway)
        review = {
            "state": state, "appointment_number": "APT-1",
            "request": "MR-1", "version": request.modified,
        }
        evidence = {
            "request": "MR-1", "medication": "MED-1", "item_code": "ITEM-MED",
            "billable": True, "stock_uom": "Box", "medication_version": request.modified,
        }

        def publish():
            with patch.object(source, "billing_appointment", return_value="APT-1"), \
                 patch.object(source.production_read, "authorize_if_selected",
                              return_value=(object(), doc(user=actor), "DOC")), \
                 patch.object(medications.dispensing_authorization, "review_authorization",
                              return_value=review), \
                 patch.object(medications, "medication_billing_evidence", return_value=evidence):
                return source.reproject_completed_encounter(gateway, "APT-1", None)

        return publish, frappe, patient, item, masks

    def test_mixed_visit_keeps_request_labels(self):
        publish, frappe, _, _, _ = self._medication_publication(
            with_procedures=True, with_medications=False,
        )
        handoff = publish()
        projection = cashier_projection(handoff, {
            "user": "Clinic", "role_code": "CAS_SHARED", "site": handoff.site,
            "company": "Clinic", "authorized": True,
        })
        self.assertEqual(
            [(row["kind"], row["service_display"], row["quantity"]) for row in projection["rows"]],
            [("consultation", "Consultation", 1), ("lab", "CBC", 1),
             ("procedure", "ทำแผลที่แขน", 1), ("procedure", "Dressing change", 1)],
        )
        self.assertEqual([row.source_ref for row in handoff.rows], ["APT-1", "SR-1", "SR-2", "SR-3"])
        parts = [
            ("Healthcare Practitioner", "HP-1", "2026-12-11 09:00:00"),
            ("Patient Appointment", "APT-1", "2026-12-11 09:00:00"),
            ("Patient Encounter", "ENC-1", "2026-12-11 09:00:00"),
            ("Lab Test Template", "CBC", "2026-12-11 09:00:01"),
            ("Clinical Procedure Template", "ทำแผลที่แขน", "2026-12-11 09:00:02"),
            ("Clinical Procedure Template", "Dressing change", "2026-12-11 09:00:03"),
            ("Service Request", "SR-1", "2026-12-11 10:00:01"),
            ("Service Request", "SR-2", "2026-12-11 10:00:02"),
            ("Service Request", "SR-3", "2026-12-11 10:00:03"),
        ]
        revision = sha256("\0".join("\0".join(part) for part in sorted(parts)).encode()).hexdigest()
        self.assertEqual(handoff.source_revision, revision)
        self.assertEqual(
            handoff.event_id,
            "reprojection-" + sha256(f"APT-1\0ENC-1\0{revision}".encode()).hexdigest(),
        )
        frappe.get_doc("Service Request", "SR-2").modified = "2026-12-11 10:00:04"
        self.assertNotEqual(publish().source_revision, revision)
        frappe.get_doc("Service Request", "SR-2").modified = "2026-12-11 10:00:02"
        frappe.get_doc("Clinical Procedure Template", "ทำแผลที่แขน").modified = "2026-12-11 10:00:04"
        self.assertNotEqual(publish().source_revision, revision)

    def test_shared_publication_keeps_exact_native_procedure_names(self):
        for name in NATIVE_PROCEDURE_NAMES:
            with self.subTest(name=name):
                publish, frappe, _, _, _ = self._medication_publication(
                    with_procedures=True, with_medications=False, procedure_name=name,
                )
                row = next(row for row in publish().rows if row.source_ref == "SR-2")
                self.assertEqual(row.service_display, name)
                self.assertEqual(row.item_ref, "ITEM-SVC")
                request = frappe.get_doc("Service Request", "SR-2")
                self.assertEqual(request.template_dn, name)

    def test_procedure_publication_preserves_medication(self):
        publish, _, _, _, _ = self._medication_publication(with_procedures=True)
        self.assertEqual(
            [(row.source_ref, row.kind) for row in publish().rows],
            [("APT-1", "consultation"), ("SR-1", "lab"), ("MR-1", "medication"),
             ("SR-2", "procedure"), ("SR-3", "procedure")],
        )

    def test_shared_lab_publication_requires_explicit_procedure_collection(self):
        for case in ("missing", "null", "empty_list", "empty_tuple"):
            with self.subTest(case=case):
                publish, frappe, _, _, _ = self._medication_publication(
                    with_procedures=True, with_medications=False,
                )
                encounter = frappe.get_doc("Patient Encounter", "ENC-1")
                if case == "missing":
                    del encounter.procedure_prescription
                else:
                    encounter.procedure_prescription = {
                        "null": None, "empty_list": [], "empty_tuple": (),
                    }[case]
                frappe.service_requests[:] = [{"name": "SR-1"}]
                if case in ("missing", "null"):
                    with self.assertRaisesRegex(LinkedEncounterError, "^billing handoff source unavailable$"):
                        publish()
                else:
                    self.assertEqual(
                        [(row.kind, row.source_ref) for row in publish().rows],
                        [("consultation", "APT-1"), ("lab", "SR-1")],
                    )
                self.assertNotIn(
                    "Service Request", [call.args[0] for call in frappe.get_list.call_args_list]
                )

    def test_nonshared_submitted_encounter_still_accepts_absent_procedure_collection(self):
        for missing in (True, False):
            with self.subTest(missing=missing):
                gateway, encounter = self._submitted_encounter_gateway()
                if missing:
                    del encounter.procedure_prescription
                else:
                    encounter.procedure_prescription = None
                with patch.object(source, "_projected_fields_readable", return_value=True):
                    self.assertIs(source._submitted_encounter(
                        gateway, "APT-1", "PAT-1", "HP-1", "Clinic"
                    ), encounter)

    def test_draft_is_not_billable(self):
        publish, frappe, _, _, _ = self._medication_publication(
            with_procedures=True, with_medications=False,
        )
        frappe.get_doc("Patient Encounter", "ENC-1").docstatus = 0
        with self.assertRaisesRegex(LinkedEncounterError, "^billing handoff source unavailable$"):
            publish()

    def test_unlinked_or_cancelled_request_blocks_publication(self):
        for case in ("missing", "duplicate", "orphan", "cancelled", "revoked", "billed",
                     "template", "item", "sessions", "quantity", "masked", "unrepresentable"):
            with self.subTest(case=case):
                publish, frappe, _, _, masks = self._medication_publication(
                    with_procedures=True, with_medications=False,
                )
                child = frappe.get_doc("Patient Encounter", "ENC-1").procedure_prescription[0]
                request = frappe.get_doc("Service Request", "SR-2")
                if case == "missing":
                    child.service_request = None
                elif case == "duplicate":
                    child.service_request = "SR-1"
                elif case == "orphan":
                    frappe.service_requests.append({"name": "SR-orphan"})
                elif case == "cancelled":
                    request.docstatus = 2
                elif case == "revoked":
                    request.status = "revoked-Request Status"
                elif case == "billed":
                    request.billing_status, request.qty_invoiced = "Invoiced", 1
                elif case == "template":
                    request.template_dt = "Lab Test Template"
                elif case == "item":
                    request.item_code = "ITEM-OTHER"
                elif case == "sessions":
                    child.no_of_sessions = 2
                elif case == "quantity":
                    request.quantity = 2
                elif case == "unrepresentable":
                    request.template_dn = child.procedure = "Dressing <change>"
                else:
                    masks["Procedure Prescription"] = ("procedure",)
                with self.assertRaisesRegex(LinkedEncounterError, "^billing handoff source unavailable$"):
                    publish()

    def test_public_shared_reprojection_preserves_legacy_snapshot_without_medications(self):
        publish, frappe, _patient, _item, _masks = self._medication_publication(
            with_medications=False,
        )
        handoff = publish()
        self.assertEqual(handoff.recipient_role_code, "CAS_SHARED")
        self.assertEqual(
            [(row.kind, row.item_ref, row.service_display) for row in handoff.rows],
            [("consultation", "ITEM-CONSULT", "Consultation")],
        )
        self.assertEqual(handoff.source_revision, sha256(
            b"Healthcare Practitioner\0HP-1\0" b"2026-12-11 09:00:00\0"
            b"Patient Appointment\0APT-1\0" b"2026-12-11 09:00:00\0"
            b"Patient Encounter\0ENC-1\0" b"2026-12-11 09:00:00"
        ).hexdigest())
        self.assertEqual(
            {call.args[0] for call in frappe.get_doc.call_args_list},
            {"Patient Appointment", "Healthcare Practitioner", "Patient Encounter"},
        )

    def test_public_shared_reprojection_builds_complete_snapshot_without_pharmacy_reads(self):
        publish, frappe, patient, item, _masks = self._medication_publication()
        handoff = publish()
        self.assertEqual(handoff.recipient_role_code, "CAS_SHARED")
        self.assertEqual([row.kind for row in handoff.rows], ["consultation", "medication"])
        row = handoff.rows[1]
        self.assertEqual(
            (row.source_ref, row.item_ref, row.service_display, row.quantity, row.stock_uom),
            ("MR-1", "ITEM-MED", "Tablet pack", 2, "Box"),
        )
        self.assertEqual(
            {call.args[0] for call in frappe.get_doc.call_args_list},
            {"Patient Appointment", "Healthcare Practitioner", "Patient Encounter",
             "Medication Request", "Patient", "Item"},
        )
        self.assertEqual(
            {call.args[0] for call in frappe.get_list.call_args_list},
            {"Patient Encounter", "Medication Request"},
        )
        self.assertEqual(
            {call.args[0] for call in frappe.get_meta.call_args_list},
            {"Patient Appointment", "Healthcare Practitioner", "Patient Encounter",
             "Drug Prescription", "Medication Request", "Patient", "Item"},
        )
        frappe.get_all.assert_not_called()
        self.assertEqual(
            frappe.db.mock_calls,
            [unittest.mock.call.count("Medication Request", filters={"order_group": "ENC-1"})],
        )
        patient.check_permission.assert_called_once_with("read")
        item.check_permission.assert_called_once_with("read")
        self.assertEqual(publish().source_revision, handoff.source_revision)
        patient.customer = "CUST-2"
        self.assertNotEqual(publish().source_revision, handoff.source_revision)

    def test_public_shared_reprojection_rejects_invalid_patient_or_catalogue(self):
        for case in (
            "blank link", "wrong patient", "inactive patient", "masked customer",
            "masked status", "denied patient", "denied item", "masked label",
            "masked uom", "masked stock flag",
            "disabled item", "not sales", "not stock", "wrong uom",
        ):
            with self.subTest(case=case):
                publish, _frappe, patient, item, masks = self._medication_publication()
                if case == "blank link":
                    patient.customer = ""
                elif case == "wrong patient":
                    patient.name = "PAT-OTHER"
                elif case == "inactive patient":
                    patient.status = "Disabled"
                elif case == "masked customer":
                    masks["Patient"] = ("customer",)
                elif case == "masked status":
                    masks["Patient"] = ("status",)
                elif case == "denied patient":
                    patient.check_permission.side_effect = PermissionError()
                elif case == "denied item":
                    item.check_permission.side_effect = PermissionError()
                elif case == "masked label":
                    masks["Item"] = ("item_name",)
                elif case == "masked uom":
                    masks["Item"] = ("stock_uom",)
                elif case == "masked stock flag":
                    masks["Item"] = ("is_stock_item",)
                elif case == "disabled item":
                    item.disabled = 1
                elif case == "not sales":
                    item.is_sales_item = 0
                elif case == "not stock":
                    item.is_stock_item = 0
                elif case == "wrong uom":
                    item.stock_uom = "Tablet"
                with self.assertRaisesRegex(
                    LinkedEncounterError, "^billing handoff source unavailable$"
                ):
                    publish()

    def test_public_shared_reprojection_rejects_missing_release_and_extra_request(self):
        for kwargs in ({"state": "ready"}, {"extra_request": True}):
            with self.subTest(**kwargs):
                publish, _frappe, patient, item, _masks = self._medication_publication(**kwargs)
                with self.assertRaisesRegex(
                    LinkedEncounterError, "^billing handoff source unavailable$"
                ):
                    publish()
                patient.check_permission.assert_not_called()
                item.check_permission.assert_not_called()

    def test_service_request_requires_exact_encounter_patient_practitioner_company_and_template(self):
        base = {
            "doctype": "Service Request",
            "name": "SR-1",
            "docstatus": 1,
            "patient": "PAT-1",
            "company": "Clinic",
            "source_doc": "Patient Encounter",
            "order_group": "ENC-1",
            "template_dt": "Lab Test Template",
            "template_dn": "TPL-1",
            "quantity": 1,
            "qty_invoiced": 0,
            "billing_status": "Pending",
            "status": "Active",
            "practitioner": "HP-1",
            "item_code": "ITEM-1",
            "insurance_coverage": None,
            "modified": "2026-12-11 09:00:00",
        }
        invalid = {
            "patient": "PAT-OTHER",
            "company": "Other Clinic",
            "source_doc": "Patient Appointment",
            "order_group": "ENC-OTHER",
            "template_dt": "Other Template",
            "practitioner": "HP-OTHER",
            "docstatus": 0,
        }
        for field, value in invalid.items():
            with self.subTest(field=field):
                request = types.SimpleNamespace(
                    **{**base, field: value, "check_permission": Mock()}
                )
                gateway = Mock()
                gateway.frappe.get_doc.return_value = request
                with patch.object(
                    source, "_projected_fields_readable", return_value=True
                ):
                    self.assertIsNone(
                        source._service_request(
                            gateway,
                            "SR-1",
                            types.SimpleNamespace(
                                patient="PAT-1", company="Clinic"
                            ),
                            types.SimpleNamespace(name="ENC-1"),
                            "HP-1",
                        )
                    )
                request.check_permission.assert_called_once_with("read")

    def test_lab_child_template_must_match_its_service_request(self):
        child = types.SimpleNamespace(
            doctype="Lab Prescription",
            name="CHILD-1",
            service_request="SR-1",
            lab_test_code="TPL-1",
            parent="ENC-1",
            parenttype="Patient Encounter",
            parentfield="lab_test_prescription",
            observation_template=None,
        )
        appointment = types.SimpleNamespace(
            name="APT-1", patient="PAT-1", practitioner="HP-1", company="Clinic"
        )
        encounter = types.SimpleNamespace(
            name="ENC-1",
            lab_test_prescription=[child],
            procedure_prescription=[],
            therapies=[],
        )
        practitioner = types.SimpleNamespace(
            op_consulting_charge_item="ITEM-CONSULT"
        )
        request = types.SimpleNamespace(template_dn="TPL-OTHER")
        gateway = Mock()
        gateway.frappe.session.user = "doctor@example.test"
        with patch.object(source, "_projected_fields_readable", return_value=True), \
             patch.object(source, "_child_fields_readable", return_value=True), \
             patch.object(source, "_service_request", return_value=request):
            self.assertIsNone(
                source._read_source_rows(
                    gateway, appointment, encounter, practitioner
                )
            )

    def test_service_request_item_must_match_readable_template_item(self):
        child = types.SimpleNamespace(
            doctype="Lab Prescription",
            name="CHILD-1",
            service_request="SR-1",
            lab_test_code="TPL-1",
            parent="ENC-1",
            parenttype="Patient Encounter",
            parentfield="lab_test_prescription",
            observation_template=None,
        )
        appointment = types.SimpleNamespace(
            name="APT-1", patient="PAT-1", practitioner="HP-1", company="Clinic"
        )
        encounter = types.SimpleNamespace(
            name="ENC-1",
            lab_test_prescription=[child],
            procedure_prescription=[],
            therapies=[],
        )
        practitioner = types.SimpleNamespace(
            op_consulting_charge_item="ITEM-CONSULT"
        )
        request = types.SimpleNamespace(
            template_dn="TPL-1", item_code="ITEM-REQUEST"
        )
        template = types.SimpleNamespace(
            doctype="Lab Test Template",
            name="TPL-1",
            item="ITEM-TEMPLATE",
            is_billable=1,
            modified="2026-12-11 09:00:00",
            check_permission=Mock(),
        )
        gateway = Mock()
        gateway.frappe.session.user = "doctor@example.test"
        gateway.frappe.get_doc.return_value = template
        gateway.frappe.has_permission.return_value = True
        with patch.object(source, "_projected_fields_readable", return_value=True), \
             patch.object(source, "_child_fields_readable", return_value=True), \
             patch.object(source, "_service_request", return_value=request):
            self.assertIsNone(
                source._read_source_rows(
                    gateway, appointment, encounter, practitioner
                )
            )
        template.check_permission.assert_called_once_with("read")

    def test_unreadable_or_invalid_catalogue_item_fails_closed(self):
        gateway = Mock()
        with patch.object(source, "_projected_fields_readable", return_value=False):
            self.assertIsNone(source._catalogue_entry(gateway, "ITEM-1"))
        gateway.frappe.get_doc.assert_not_called()


if __name__ == "__main__":
    unittest.main()
