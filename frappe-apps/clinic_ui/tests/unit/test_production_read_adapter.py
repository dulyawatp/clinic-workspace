import os
import base64
import sys
import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import Mock, patch

from clinic_ui.core import production_enrollment, production_patient_ref
from clinic_ui.core.epoch import session_epoch
from clinic_ui.endpoints import appointments, directory, patients, session
from clinic_ui.runtime import production_read_gateway
from clinic_ui.runtime.frappe_gateway import Gateway
from .fake_gateway import Denied, FakeGateway, SECRET, session_view, settings
from .test_endpoints_patient_view import DETAIL

REF_KEY = bytes(range(64))
CREATION = datetime(2025, 1, 1, 12, 0, 0, 123456)


def patient_ref(name):
    return production_patient_ref.encode(REF_KEY, "client.example", name, CREATION)


def gateway(**changes):
    values = {
        "clinic_ui_production_read_enabled": True,
        "clinic_ui_production_site": "client.example",
        "clinic_ui_production_marker_sha256": "a" * 64,
        "clinic_ui_production_epoch_secret": SECRET,
        "clinic_ui_production_role_map": {"NUR": ["Nurse"]},
        "clinic_ui_production_patient_ref_key": base64.urlsafe_b64encode(REF_KEY).rstrip(b"=").decode("ascii"),
    }
    values.update(changes)
    fake = FakeGateway(site="client.example", settings=values,
                       current_session=session_view(roles=("Nurse",)),
                       csrf_token="csrf-token-value")
    fake.frappe = SimpleNamespace(
        local=SimpleNamespace(site="client.example", request=SimpleNamespace(headers={})),
        get_site_path=lambda *args: "sites/client.example/private",
    )
    fake.patient_authority = {"PAT-1": "Patient One"}
    fake.readable_patients = ["PAT-1"]
    fake.native_appointment_doctor_practitioner = lambda user: "DOC-1"
    fake.native_appointment_assigned_practitioner = lambda name: "DOC-1"
    def doctor_appointment(name, practitioner, *, detail=False):
        if fake.native_appointment_assigned_practitioner(name) != practitioner:
            return None
        return fake.native_appointment_detail(name) if detail else fake.native_appointment_view(name)
    fake.native_doctor_appointment = doctor_appointment
    def get_list(doctype, *, filters, fields, limit_page_length):
        assert fields == ["name"] and limit_page_length == 2
        names = fake.readable_patients if doctype == "Patient" else fake.readable_appointments
        return [{"name": name} for name in names if name == filters["name"]][:2]
    fake.frappe.get_list = get_list
    def get_value(doctype, filters, fields, **kwargs):
        assert doctype == "Patient" and fields == ["name", "creation"]
        assert kwargs == {"as_dict": True, "cache": False, "order_by": None}
        return {"name": filters["name"], "creation": CREATION}

    fake.frappe.db = SimpleNamespace(get_value=get_value)
    return fake


class ProductionReadTests(unittest.TestCase):
    def test_queue_limited_real_adapter_denies_malformed_identity_but_skips_mask_and_cohort(self):
        from .test_gateway_adapter import DoctorAppointmentScopeAdapterTests

        fake = self.queue_gateway(True)
        fake.list_readable_appointments_for_date.return_value = ["APT-1"]
        fixture = DoctorAppointmentScopeAdapterTests()
        fixture.setUp()
        stub, adapter = fixture.stub, fixture.adapter
        stub.meta.permlevels.update({"patient_name": 0, "company": 0, "service_unit": 0})
        doc = stub.docs[("Patient Appointment", "APT-1")]
        doc.patient, doc.patient_name = "HLC-PAT-2026-00001", "Example"
        doc.company, doc.service_unit, doc.appointment_date = "Clinic", "Room A", "2026-11-25"
        fake.native_reception_appointment = adapter.native_reception_appointment
        with patch.object(production_enrollment, "verify_production_enrollment", return_value=True):
            for display in (" Example", "Example ", "Bad<name>", "Bad\x01name", "x" * 141):
                doc.patient_name = display
                with self.subTest(display=repr(display)), self.assertRaises(Denied):
                    appointments.synthetic_appointments(fake, projection="reception_queue")
            doc.patient_name = "XXXXXXXX"
            self.assertEqual(appointments.synthetic_appointments(fake, projection="reception_queue")["items"], [])
            doc.patient_name = "Example"
            doc.patient = "OTHER-123"
            self.assertEqual(appointments.synthetic_appointments(fake, projection="reception_queue")["items"], [])
            doc.patient = "HLC-PAT-2026-00001"
            doc.service_unit = "Other Room"
            self.assertEqual(appointments.synthetic_appointments(fake, projection="reception_queue")["items"], [])

    def test_queue_gateway_indeterminate_rows_deny_for_both_cohorts(self):
        for limited in (False, True):
            fake = self.queue_gateway(limited)
            fake.list_readable_appointments_for_date.return_value = ["A"]
            method = "native_reception_appointment" if limited else "native_appointment_view"
            setattr(fake, method, Mock(side_effect=ValueError("unavailable")))
            with self.subTest(limited=limited), patch.object(production_enrollment, "verify_production_enrollment", return_value=True):
                with self.assertRaises(Denied):
                    appointments.synthetic_appointments(fake, projection="reception_queue")
                self.assertGreater(fake.no_store_calls, 0)

    def test_queue_uses_real_gateway_strict_row_checks_for_both_cohorts(self):
        from .test_gateway_adapter import DoctorAppointmentScopeAdapterTests, NativeAppointmentViewAdapterTests

        for limited in (False, True):
            with self.subTest(limited=limited):
                fake = self.queue_gateway(limited)
                fake.list_readable_appointments_for_date.return_value = ["APT-1"]
                if limited:
                    fixture = DoctorAppointmentScopeAdapterTests()
                    fixture.setUp()
                    stub, adapter = fixture.stub, fixture.adapter
                    stub.meta.permlevels.update({"patient_name": 0, "company": 0, "service_unit": 0})
                    doc = stub.docs[("Patient Appointment", "APT-1")]
                    doc.patient, doc.patient_name, doc.company, doc.service_unit = "HLC-PAT-2026-00001", "Example", "Clinic", "Room A"
                    doc.appointment_date = "2026-11-25"
                    fake.native_reception_appointment = adapter.native_reception_appointment
                    corrupt = lambda: setattr(doc, "appointment_time", None)
                    deny = lambda: stub.db.values.__setitem__(("__perm__", "APT-1", "read"), False)
                else:
                    fixture = NativeAppointmentViewAdapterTests()
                    stub = fixture.stub_with_appointment(True)
                    stub.db.values[("__perm__", "APT-1", "read")] = True
                    for field, value in (("patient", "PAT-1"), ("appointment_date", "2026-11-25"),
                                         ("appointment_time", "09:30"), ("status", "Open")):
                        stub.db.values[("Patient Appointment", "APT-1", field)] = value
                    adapter = fixture.gateway(stub)
                    fake.native_appointment_view = adapter.native_appointment_view
                    corrupt = lambda: stub.db.values.__setitem__(("Patient Appointment", "APT-1", "appointment_time"), None)
                    deny = lambda: stub.db.values.__setitem__(("__perm__", "APT-1", "read"), False)
                with patch.object(production_enrollment, "verify_production_enrollment", return_value=True):
                    self.assertEqual(len(appointments.synthetic_appointments(fake, projection="reception_queue")["items"]), 1)
                    stub.meta.masked = ["status"]
                    self.assertEqual(appointments.synthetic_appointments(fake, projection="reception_queue")["items"], [])
                    stub.meta.masked = []
                    corrupt()
                    with self.assertRaises(Denied):
                        appointments.synthetic_appointments(fake, projection="reception_queue")
                    deny()
                    self.assertEqual(appointments.synthetic_appointments(fake, projection="reception_queue")["items"], [])
    def queue_gateway(self, limited=False):
        profile = {"site": "client.example", "company": "Clinic", "service_units": ["Room A"],
                   "role_bundles": [["Reception"]], "patient_naming_series": "HLC-PAT-.YYYY.-"}
        fake = gateway(clinic_ui_production_role_map={"REC": ["Reception"], "DOC": ["Doctor"]},
                       clinic_ui_production_reception_appointment_read=profile if limited else None)
        fake.current_session = session_view(roles=("Reception",))
        request = fake.frappe.local.request
        request.cookies = {"sid": fake.current_session.sid}
        request.headers = {"X-Clinic-Workspace": "REC",
                           "X-Clinic-Session-Epoch": session_epoch(SECRET.encode(), fake.site, fake.current_session.sid)}
        fake.site_today = Mock(return_value="2026-11-25")
        fake.list_readable_appointments_for_date = Mock(return_value=[])
        fake.native_reception_appointment_profile_valid = Mock(return_value=True)
        fake.queue_patient_creation = Mock(side_effect=lambda patient: CREATION if patient == "PAT-1" else None)
        return fake

    def native_reception_gateway(self):
        fake = self.queue_gateway(True)
        profile = fake.setting("clinic_ui_production_reception_appointment_read")
        del profile["patient_naming_series"]
        profile["patient_identity_mode"] = "native"
        fake.readable_appointments = ["APT-1"]
        fake.list_readable_appointments_for_date.return_value = ["APT-1"]
        fake.native_reception_appointment = Mock(return_value={
            "patient": "080-555-0100", "patient_name": "Same Patient",
            "company": "Clinic", "service_unit": "Room A",
            "appointment_date": "2026-11-25", "appointment_time": "09:30",
            "status": "Open", "modified": "2026-11-25 09:00:00",
        })
        fake.queue_patient_creation = Mock(return_value=CREATION)
        return fake, profile

    def test_native_reception_queue_and_detail_hide_phone_like_id(self):
        fake, _ = self.native_reception_gateway()
        with patch.object(production_enrollment, "verify_production_enrollment", return_value=True):
            item, = appointments.synthetic_appointments(fake, projection="reception_queue")["items"]
            detail = appointments.appointment_detail(fake, "APT-1")
        self.assertEqual(item, {
            "appointment_id": "APT-1", "appointment_date": "2026-11-25",
            "appointment_time": "09:30", "status": "Open",
            "patient_number": None, "patient_display_name": "Same Patient",
        })
        self.assertEqual(detail, {
            **item, "modified": "2026-11-25 09:00:00", "can_reschedule": False,
            "can_checkin": False, "can_cancel": False, "reception_intake_eligible": True,
        })
        self.assertEqual(fake.list_readable_appointments_for_date.call_args_list, [
            (("2026-11-25",), {"company": "Clinic", "service_units": ["Room A"]}),
        ] * 2)

    def test_reception_queue_and_detail_include_last_of_201_readable_appointments(self):
        fake, _ = self.native_reception_gateway()
        names = [f"APT-{i:03}" for i in range(201)]
        fake.readable_appointments = names
        fake.list_readable_appointments_for_date.return_value = names
        with patch.object(production_enrollment, "verify_production_enrollment", return_value=True):
            items = appointments.synthetic_appointments(fake, projection="reception_queue")["items"]
            self.assertEqual([item["appointment_id"] for item in items], names)
            self.assertEqual(fake.queue_patient_creation.call_count, len(names))
            detail = appointments.appointment_detail(fake, names[-1])
            self.assertEqual(detail["appointment_id"], names[-1])
            self.assertIs(detail["reception_intake_eligible"], True)

    def test_reception_rejects_late_invalid_names_before_queue_reads_or_detail_membership(self):
        fake, _ = self.native_reception_gateway()
        names = ["APT-1", *(f"APT-{i:03}" for i in range(199))]
        with patch.object(production_enrollment, "verify_production_enrollment", return_value=True):
            for tail in ("APT-1", "wsa1_alias", "APT-\n", None):
                with self.subTest(tail=tail):
                    fake.list_readable_appointments_for_date.return_value = [*names, tail]
                    fake.native_reception_appointment.reset_mock()
                    with self.assertRaises(Denied):
                        appointments.synthetic_appointments(fake, projection="reception_queue")
                    fake.native_reception_appointment.assert_not_called()
                    detail = appointments.appointment_detail(fake, "APT-1")
                    self.assertEqual(detail["appointment_id"], "APT-1")
                    self.assertNotIn("reception_intake_eligible", detail)
                    fake.native_reception_appointment.assert_called_once_with("APT-1", detail=True, strict=True)

    def test_native_reception_profile_requires_exact_opt_in(self):
        fake, profile = self.native_reception_gateway()
        native = dict(profile)
        legacy = {k: v for k, v in native.items() if k != "patient_identity_mode"}
        for shape in (legacy, {**native, "patient_naming_series": "HLC-PAT-.YYYY.-"},
                      {**native, "patient_identity_mode": "other"}, {**native, "extra": True}):
            with self.subTest(shape=shape):
                profile.clear()
                profile.update(shape)
                with self.assertRaises(Denied):
                    appointments._reception_profile_for_roles(fake, "REC", ("Reception",))
        profile.clear()
        profile.update({**legacy, "patient_naming_series": "HLC-PAT-.YYYY.-"})
        self.assertEqual(appointments._reception_profile_for_roles(fake, "REC", ("Reception",)), profile)

    def test_native_reception_detail_does_not_offer_intake_for_different_source_identity(self):
        fake, _ = self.native_reception_gateway()
        row = fake.native_reception_appointment.return_value
        with patch.object(production_enrollment, "verify_production_enrollment", return_value=True):
            for new_patient, second_creation in (("080-555-0101", CREATION),
                                                 (row["patient"], CREATION.replace(year=2026))):
                with self.subTest(new_patient=new_patient, second_creation=second_creation):
                    fake.queue_patient_creation.side_effect = [CREATION, second_creation]
                    fake.native_reception_appointment.side_effect = (
                        lambda name, **kwargs: row if kwargs.get("detail") else {**row, "patient": new_patient}
                    )
                    detail = appointments.appointment_detail(fake, "APT-1")
                    self.assertNotIn("reception_intake_eligible", detail)
                    self.assertIsNone(detail["patient_number"])
                    self.assertNotIn(row["patient"], repr(detail))

    def test_native_reception_omits_known_denials_but_does_not_hide_query_failure(self):
        fake, _ = self.native_reception_gateway()
        row = fake.native_reception_appointment.return_value
        with patch.object(production_enrollment, "verify_production_enrollment", return_value=True):
            for changes, creation in (({}, None), ({"patient_name": "XXXXXXXX"}, CREATION),
                                      ({"company": "Other"}, CREATION), ({"service_unit": "Other"}, CREATION)):
                fake.native_reception_appointment.return_value = {**row, **changes}
                fake.queue_patient_creation.return_value = creation
                self.assertEqual(appointments.synthetic_appointments(fake, projection="reception_queue")["items"], [])
                with self.assertRaises(Denied):
                    appointments.appointment_detail(fake, "APT-1")
            fake.native_reception_appointment.return_value = row
            fake.queue_patient_creation.side_effect = ValueError("patient unavailable")
            with self.assertRaises(Denied):
                appointments.synthetic_appointments(fake, projection="reception_queue")

    def test_native_reception_allows_name_derived_id_but_not_phone_echo(self):
        fake, _ = self.native_reception_gateway()
        row = fake.native_reception_appointment.return_value
        meta = SimpleNamespace(get_permlevel_access=Mock(return_value=[0]),
                               get_masked_fields=Mock(return_value=[]),
                               get_field=Mock(return_value=SimpleNamespace(permlevel=0)))
        fake.frappe.get_meta = Mock(return_value=meta)
        fake.frappe.session = SimpleNamespace(user=fake.current_session.user)
        fake.frappe.has_permission = Mock(return_value=True)
        fake.queue_patient_creation = Gateway(fake.frappe).queue_patient_creation
        patient_label = "ผู้ป่วย ตัวอย่าง"

        def get_value(doctype, filters, fields, **kwargs):
            generation = {"name": row["patient"], "creation": CREATION, "patient_name": patient_label}
            return {field: generation[field] for field in fields} if isinstance(fields, list) else CREATION

        fake.frappe.db.get_value = get_value
        with patch.object(production_enrollment, "verify_production_enrollment", return_value=True):
            row.update(patient="ผู้ป่วย ตัวอย่าง", patient_name="ผู้ป่วย ตัวอย่าง")
            fake.readable_patients = [row["patient"]]
            items = appointments.synthetic_appointments(fake, projection="reception_queue")["items"]
            self.assertEqual([item["patient_display_name"] for item in items], ["ผู้ป่วย ตัวอย่าง"])
            self.assertIsNone(items[0]["patient_number"])
            row.update(patient="MRN-123", patient_name="MRN-123")
            fake.readable_patients = [row["patient"]]
            self.assertEqual(appointments.synthetic_appointments(fake, projection="reception_queue")["items"], [])
            with self.assertRaises(Denied):
                appointments.appointment_detail(fake, "APT-1")
            patient_label = "MRN-123"
            meta.get_masked_fields.return_value = [SimpleNamespace(fieldname="patient_name")]
            self.assertEqual(appointments.synthetic_appointments(fake, projection="reception_queue")["items"], [])
            meta.get_masked_fields.return_value = []
            fake.frappe.has_permission.return_value = False
            self.assertEqual(appointments.synthetic_appointments(fake, projection="reception_queue")["items"], [])
            fake.frappe.has_permission.return_value = True
            row.update(patient="080-555-0100", patient_name="080-555-0100")
            fake.readable_patients = [row["patient"]]
            patient_label = row["patient_name"]
            self.assertEqual(appointments.synthetic_appointments(fake, projection="reception_queue")["items"], [])
            with self.assertRaises(Denied):
                appointments.appointment_detail(fake, "APT-1")

    def test_native_reception_resolves_exact_patient_named_like_doctype(self):
        fake, _ = self.native_reception_gateway()
        fake.native_reception_appointment.return_value["patient"] = "Patient"
        fake.readable_patients = ["Patient"]
        fake.frappe.session = SimpleNamespace(user=fake.current_session.user)
        fake.frappe.has_permission = Mock(return_value=True)
        fake.queue_patient_creation = Gateway(fake.frappe).queue_patient_creation
        generation = {"name": "Patient", "creation": CREATION}

        def get_value(doctype, filters, fields, **kwargs):
            if (doctype, filters, fields, kwargs) == (
                "Patient", {"name": "Patient"}, ["name", "creation"],
                {"as_dict": True, "cache": False, "order_by": None},
            ):
                return generation
            return None

        fake.frappe.db.get_value = get_value
        with patch.object(production_enrollment, "verify_production_enrollment", return_value=True):
            item, = appointments.synthetic_appointments(fake, projection="reception_queue")["items"]
            self.assertEqual(item["patient_display_name"], "Same Patient")
            self.assertIsNone(item["patient_number"])
            generation["name"] = "patient"
            with self.assertRaises(Denied):
                appointments.synthetic_appointments(fake, projection="reception_queue")

    def test_profiled_reception_detail_intake_eligibility_matches_queue(self):
        fake = self.queue_gateway(True)
        fake.readable_appointments = ["APT-1"]
        row = {"patient": "HLC-PAT-2026-00001", "patient_name": "Example",
               "company": "Clinic", "service_unit": "Room A",
               "appointment_date": "2026-11-25", "appointment_time": "09:30",
               "status": "Open", "modified": "2026-11-25 09:00:00"}
        fake.native_reception_appointment = Mock(return_value=row)
        fake.list_readable_appointments_for_date.return_value = ["APT-1"]
        with patch.object(production_enrollment, "verify_production_enrollment", return_value=True):
            result = appointments.appointment_detail(fake, "APT-1")
            fake.list_readable_appointments_for_date.assert_called_once_with("2026-11-25")
            self.assertIs(result["reception_intake_eligible"], True)
            self.assertNotIn("workspace_patient_id", result)
            fake.list_readable_appointments_for_date.return_value = []
            self.assertNotIn("reception_intake_eligible", appointments.appointment_detail(fake, "APT-1"))
            fake.list_readable_appointments_for_date.return_value = ["APT-1"]
            row["appointment_date"] = "2026-11-26"
            self.assertNotIn("reception_intake_eligible", appointments.appointment_detail(fake, "APT-1"))
            row["appointment_date"] = "2026-11-25"
            for strict_value in (None, {**row, "patient_name": "Other"}):
                fake.native_reception_appointment.side_effect = lambda name, **kw: strict_value if kw.get("strict") else row
                self.assertNotIn("reception_intake_eligible", appointments.appointment_detail(fake, "APT-1"))
            fake.native_reception_appointment.side_effect = lambda name, **kw: (_ for _ in ()).throw(ValueError()) if kw.get("strict") else row
            self.assertNotIn("reception_intake_eligible", appointments.appointment_detail(fake, "APT-1"))
            fake.list_readable_appointments_for_date.side_effect = ValueError()
            self.assertNotIn("reception_intake_eligible", appointments.appointment_detail(fake, "APT-1"))

    def test_reception_queue_marked_sorted_and_no_patient_reference(self):
        for limited in (False, True):
            with self.subTest(limited=limited):
                fake = self.queue_gateway(limited)
                fake.list_readable_appointments_for_date.return_value = ["B", "A", "MASKED"]
                row = {"patient": "PAT-1", "appointment_date": "2026-11-25",
                       "appointment_time": "09:30", "status": "Open"}
                fake.appointment_view_detail = {"A": row, "B": row}
                limited_row = dict(row, patient="HLC-PAT-2026-00001", patient_name="Example",
                                   company="Clinic", service_unit="Room A")
                fake.native_reception_appointment = Mock(side_effect=lambda name, **kw:
                    dict(limited_row, patient_name="XXXXXXXX") if name == "MASKED" else limited_row)
                with patch.object(production_enrollment, "verify_production_enrollment", return_value=True):
                    result = appointments.synthetic_appointments(fake, projection="reception_queue")
                    if limited:
                        fake.list_readable_appointments_for_date.assert_called_once_with(
                            "2026-11-25", company="Clinic", service_units=["Room A"])
                    else:
                        fake.list_readable_appointments_for_date.assert_called_once_with("2026-11-25")
                    self.assertEqual(result["clinic_date"], "2026-11-25")
                    self.assertEqual(result["projection"], "reception_queue")
                    self.assertEqual([item["appointment_id"] for item in result["items"]], ["A", "B"])
                    expected = {"appointment_id", "appointment_date", "appointment_time", "status"}
                    if limited:
                        expected |= {"patient_number", "patient_display_name"}
                    self.assertTrue(all(set(item) == expected for item in result["items"]))
                    fake.list_readable_appointments_for_date.return_value = []
                    self.assertEqual(appointments.synthetic_appointments(fake, projection="reception_queue"),
                                     {"projection": "reception_queue", "clinic_date": "2026-11-25", "items": []})

    def test_reception_queue_denies_bad_discovery_or_date_mismatch(self):
        fake = self.queue_gateway()
        row = {"patient": "PAT-1", "appointment_date": "2026-11-26",
               "appointment_time": "09:30", "status": "Open"}
        fake.appointment_view_detail = {"A": row}
        with patch.object(production_enrollment, "verify_production_enrollment", return_value=True):
            for names in (None, ["A", "A"], [""], ["A"]):
                with self.subTest(names=names):
                    fake.list_readable_appointments_for_date.return_value = names
                    with self.assertRaises(Denied):
                        appointments.synthetic_appointments(fake, projection="reception_queue")
            row["appointment_date"] = "not-a-date"
            fake.list_readable_appointments_for_date.return_value = ["A"]
            with self.assertRaises(Denied):
                appointments.synthetic_appointments(fake, projection="reception_queue")

    def test_reception_queue_requires_explicit_fresh_reception_context(self):
        fake = self.queue_gateway()
        with patch.object(production_enrollment, "verify_production_enrollment", return_value=True):
            for headers in ({}, {"X-Clinic-Workspace": "DOC", "X-Clinic-Session-Epoch": "stale"},
                            {"X-Clinic-Workspace": "REC", "X-Clinic-Session-Epoch": "stale"}):
                fake.frappe.local.request.headers = headers
                with self.assertRaises(Denied):
                    appointments.synthetic_appointments(fake, projection="reception_queue")
                self.assertGreater(fake.no_store_calls, 0)
            fake.list_readable_appointments_for_date.assert_not_called()

    def test_doctor_assigned_projection_preserves_scope_and_empty_marker(self):
        fake = gateway(clinic_ui_production_role_map={"DOC": ["Doctor"]})
        fake.current_session = session_view(roles=("Doctor",))
        fake.readable_appointments = ["APT-1", "APT-2"]
        row = {"patient": "PAT-1", "appointment_date": "2026-11-22",
               "appointment_time": "09:30:00", "status": "Open",
               "modified": "2026-11-22T09:00:00"}
        fake.appointment_view_detail = {"APT-1": row, "APT-2": row}
        fake.native_appointment_assigned_practitioner = lambda name: "DOC-1" if name == "APT-1" else "DOC-2"
        with patch.object(production_enrollment, "verify_production_enrollment", return_value=True):
            baseline = appointments.synthetic_appointments(fake)
            result = appointments.synthetic_appointments(fake, projection="doctor_assigned")
            self.assertEqual(result, {"projection": "doctor_assigned", "items": baseline["items"]})
            self.assertEqual(len(result["items"]), 1)
            fake.readable_appointments = []
            self.assertEqual(appointments.synthetic_appointments(fake, projection="doctor_assigned"),
                             {"projection": "doctor_assigned", "items": []})

    def test_general_appointment_discovery_keeps_200_row_overflow_guard(self):
        fake = self.queue_gateway()
        names = [f"APT-{i:03}" for i in range(201)]
        row = {"patient": "PAT-1", "appointment_date": "2026-11-25",
               "appointment_time": "09:30", "status": "Open"}
        fake.appointment_view_detail = dict.fromkeys(names, row)
        with patch.object(production_enrollment, "verify_production_enrollment", return_value=True):
            fake.readable_appointments = names[:-1]
            self.assertEqual(len(appointments.synthetic_appointments(fake)["items"]), 200)
            fake.readable_appointments = names
            with self.assertRaises(Denied):
                appointments.synthetic_appointments(fake)
        self.assertEqual(fake.readable_appointment_calls, [201, 201])
        fake.list_readable_appointments_for_date.assert_not_called()

    def test_qualified_projection_denies_before_discovery(self):
        for role, selector, enabled in (("Doctor", "unknown", True), ("Doctor", "", True),
                                        ("Reception", "doctor_assigned", True),
                                        ("Doctor", "doctor_assigned", False)):
            with self.subTest(role=role, selector=selector, enabled=enabled):
                fake = gateway(clinic_ui_production_role_map={"DOC": ["Doctor"], "REC": ["Reception"]},
                               clinic_ui_production_read_enabled=enabled)
                fake.current_session = session_view(roles=(role,))
                fake.list_readable_appointments = Mock(side_effect=AssertionError("discovery"))
                with patch.object(production_enrollment, "verify_production_enrollment", return_value=True):
                    with self.assertRaises(Denied):
                        appointments.synthetic_appointments(fake, projection=selector)
                fake.list_readable_appointments.assert_not_called()

    def test_doctor_assigned_projection_respects_workspace_and_epoch(self):
        fake = gateway(clinic_ui_production_role_map={"DOC": ["Doctor"], "REC": ["Reception"]})
        fake.current_session = session_view(roles=("Doctor", "Reception"))
        request = fake.frappe.local.request
        request.cookies = {"sid": fake.current_session.sid}
        epoch = session_epoch(SECRET.encode(), fake.site, fake.current_session.sid)
        fake.readable_appointments = []
        with patch.object(production_enrollment, "verify_production_enrollment", return_value=True):
            for workspace, supplied_epoch in (("REC", epoch), ("DOC", "stale")):
                request.headers = {"X-Clinic-Workspace": workspace, "X-Clinic-Session-Epoch": supplied_epoch}
                with self.assertRaises(Denied):
                    appointments.synthetic_appointments(fake, projection="doctor_assigned")
            request.headers = {"X-Clinic-Workspace": "DOC", "X-Clinic-Session-Epoch": epoch}
            self.assertEqual(appointments.synthetic_appointments(fake, projection="doctor_assigned"),
                             {"projection": "doctor_assigned", "items": []})

    def test_reception_create_authority_preserves_independent_booking_and_limited_reads(self):
        profile = {"site": "client.example", "company": "Clinic", "service_units": ["Room A"],
                   "role_bundles": [["Reception"]], "patient_naming_series": "HLC-PAT-.YYYY.-"}
        fake = gateway(clinic_ui_production_role_map={"REC": ["Reception"]},
                       clinic_ui_production_reception_appointment_read=profile,
                       clinic_ui_production_booking_enabled=True)
        fake.current_session = session_view(roles=("Reception",))
        fake.readable_appointments = ["APT-1"]
        fake.frappe.local.request.cookies = {"sid": fake.current_session.sid}
        fake.frappe.local.request.headers = {"X-Clinic-Workspace": "REC",
            "X-Clinic-Session-Epoch": session_epoch(SECRET.encode(), fake.site, fake.current_session.sid)}
        fake.native_reception_appointment_profile_valid = Mock(return_value=True)
        fake.native_appointment_can_create = Mock(return_value=True)
        fake.native_reception_appointment = Mock(return_value={
            "patient": "HLC-PAT-2026-00001", "patient_name": "Example", "company": "Clinic",
            "service_unit": "Room A", "appointment_date": "2026-11-22",
            "appointment_time": "09:30:00", "status": "Open", "modified": "2026-11-22T09:00:00"})
        fake.native_patient_can_read = Mock(side_effect=AssertionError("Patient lookup"))
        with patch.object(production_enrollment, "verify_production_enrollment", return_value=True), \
             patch.object(fake, "native_appointment_boundary_problem", return_value=None), \
             patch.object(fake, "healthcare_appointment_side_effects_unsafe", return_value=False), \
             patch.object(fake, "native_doctype_can_read", return_value=True):
            try:
                listing = appointments.synthetic_appointments(fake)
            except Denied:
                self.fail("native create authority incorrectly denied limited read")
            self.assertEqual(listing["projection"], "reception_read_only")
            self.assertNotIn("workspace_patient_id", listing["items"][0])
            detail = appointments.appointment_detail(fake, "APT-1")
            self.assertEqual((detail["can_reschedule"], detail["can_checkin"]), (False, False))
            self.assertNotIn("workspace_patient_id", detail)
            self.assertEqual(session.bootstrap(fake)["capabilities"]["write.appointment.book"], "enabled")
            fake._settings["clinic_ui_production_reception_appointment_read"] = "invalid"
            self.assertEqual(session.bootstrap(fake)["capabilities"]["write.appointment.book"], "enabled")
            fake._settings["clinic_ui_production_booking_enabled"] = False
            self.assertEqual(session.bootstrap(fake)["capabilities"]["write.appointment.book"], "read_only")

    def test_malformed_profile_nonmember_preserves_legacy_reads_and_booking(self):
        profile = {"site": "client.example", "company": None, "service_units": ["Room A"],
                   "role_bundles": [["Other"]], "patient_naming_series": "HLC-PAT-.YYYY.-"}
        fake = gateway(clinic_ui_production_role_map={"REC": ["Reception"]},
                       clinic_ui_production_reception_appointment_read=profile)
        fake.current_session = session_view(roles=("Reception",))
        fake.fresh_user_roles = Mock(return_value=("Reception",))
        fake.readable_appointments = ["APT-1"]
        row = {"patient": "PAT-1", "appointment_date": "2026-11-22",
               "appointment_time": "09:30:00", "status": "Open", "modified": "2026-11-22T09:00:00"}
        fake.appointment_view_detail = {"APT-1": row}
        fake.appointment_detail_map = {"APT-1": row}
        with patch.object(production_enrollment, "verify_production_enrollment", return_value=True), \
             patch.object(session, "_production_booking_enabled", return_value=True):
            try:
                bootstrap = session.bootstrap(fake)
            except Denied:
                self.fail("nonmember bootstrap denied")
            self.assertEqual(bootstrap["capabilities"]["write.appointment.book"], "enabled")
            listing = appointments.synthetic_appointments(fake)
            self.assertEqual(set(listing), {"items"})
            self.assertIn("workspace_patient_id", listing["items"][0])
            self.assertIn("workspace_patient_id", appointments.appointment_detail(fake, "APT-1"))
            self.assertEqual(fake.fresh_user_roles.call_count, 3)
            fake._settings["clinic_ui_production_reception_appointment_read"] = {"role_bundles": [["Other"]]}
            self.assertEqual(session.bootstrap(fake)["capabilities"]["write.appointment.book"], "enabled")
            self.assertEqual(set(appointments.synthetic_appointments(fake)), {"items"})

    def test_malformed_matching_or_unknown_profile_preserves_bootstrap_and_denies_reads(self):
        profile = {"site": "client.example", "company": None, "service_units": ["Room A"],
                   "role_bundles": [["Reception"]], "patient_naming_series": "HLC-PAT-.YYYY.-"}
        fake = gateway(clinic_ui_production_role_map={"REC": ["Reception"]},
                       clinic_ui_production_reception_appointment_read=profile)
        fake.current_session = session_view(roles=("Reception",))
        fake.readable_appointments = ["APT-1"]
        with patch.object(production_enrollment, "verify_production_enrollment", return_value=True), \
             patch.object(session, "_production_booking_enabled", return_value=True):
            for value in (profile, {**profile, "role_bundles": "bad"},
                          {**profile, "role_bundles": [["Other"], []]},
                          {"role_bundles": [["Reception"]]}, "bad"):
                fake._settings["clinic_ui_production_reception_appointment_read"] = value
                try:
                    bootstrap = session.bootstrap(fake)
                except Denied:
                    self.fail("matching or indeterminate bootstrap denied")
                self.assertEqual(bootstrap["capabilities"]["write.appointment.book"], "enabled")
                with self.assertRaises(Denied):
                    appointments.synthetic_appointments(fake)
                with self.assertRaises(Denied):
                    appointments.appointment_detail(fake, "APT-1")

    def test_reception_marker_roles_and_independent_bootstrap(self):
        profile = {"site": "client.example", "company": "Clinic", "service_units": ["Room A"],
                   "role_bundles": [["Reception"]], "patient_naming_series": "HLC-PAT-.YYYY.-"}
        fake = gateway(clinic_ui_production_role_map={"REC": ["Reception"]},
                       clinic_ui_production_reception_appointment_read=profile,
                       clinic_ui_production_booking_enabled=True)
        fake.current_session = session_view(roles=("Reception",))
        request = fake.frappe.local.request
        request.cookies = {"sid": fake.current_session.sid}
        request.headers = {"X-Clinic-Workspace": "REC",
                           "X-Clinic-Session-Epoch": session_epoch(SECRET.encode(), fake.site, fake.current_session.sid)}
        fake.native_reception_appointment_profile_valid = Mock(return_value=True)
        fake.fresh_user_roles = Mock(side_effect=[("Reception",), (), ("Reception",), ()])
        fake.readable_appointments = []
        with patch.object(production_enrollment, "verify_production_enrollment", return_value=True), \
             patch.object(session, "_production_booking_enabled", return_value=True):
            result = appointments.synthetic_appointments(fake)
            self.assertEqual(result, {"projection": "reception_read_only", "items": []})
            self.assertEqual(fake.fresh_user_roles.call_count, 1)
            fake.fresh_user_roles.reset_mock(side_effect=True)
            fake.fresh_user_roles.return_value = ("Reception",)
            fake.native_reception_appointment_profile_valid.return_value = False
            self.assertEqual(session.bootstrap(fake)["capabilities"]["write.appointment.book"], "enabled")
            self.assertEqual(fake.fresh_user_roles.call_count, 1)

    def test_nonmatching_reception_role_keeps_independent_booking(self):
        profile = {"site": "client.example", "company": "Clinic", "service_units": ["Room A"],
                   "role_bundles": [["Other"]], "patient_naming_series": "HLC-PAT-.YYYY.-"}
        fake = gateway(clinic_ui_production_role_map={"REC": ["Reception"]},
                       clinic_ui_production_reception_appointment_read=profile)
        fake.current_session = session_view(roles=("Reception",))
        with patch.object(production_enrollment, "verify_production_enrollment", return_value=True), \
             patch.object(session, "_production_booking_enabled", return_value=True):
            self.assertEqual(session.bootstrap(fake)["capabilities"]["write.appointment.book"], "enabled")

    def test_reception_rejects_unsafe_names(self):
        profile = {"site": "client.example", "company": "Clinic", "service_units": ["Room A"],
                   "role_bundles": [["Reception"]], "patient_naming_series": "HLC-PAT-.YYYY.-"}
        fake = gateway(clinic_ui_production_role_map={"REC": ["Reception"]},
                       clinic_ui_production_reception_appointment_read=profile)
        fake.current_session = session_view(roles=("Reception",))
        fake.frappe.local.request.cookies = {"sid": fake.current_session.sid}
        fake.frappe.local.request.headers = {"X-Clinic-Workspace": "REC",
            "X-Clinic-Session-Epoch": session_epoch(SECRET.encode(), fake.site, fake.current_session.sid)}
        fake.readable_appointments = ["APT-1"]
        fake.native_reception_appointment_profile_valid = Mock(return_value=True)
        fake.native_reception_appointment = Mock(return_value={
            "patient": "HLC-PAT-2026-00001", "patient_name": "Example", "company": "Clinic",
            "service_unit": "Room A", "appointment_date": "2026-11-22",
            "appointment_time": "09:30:00", "status": "Open"})
        with patch.object(production_enrollment, "verify_production_enrollment", return_value=True):
            for name in ("XXXXXXXX", "<script>", "A\u200bB", "A\x01B", "A\ud800B"):
                fake.native_reception_appointment.return_value["patient_name"] = name
                self.assertEqual(appointments.synthetic_appointments(fake)["items"], [])

    def test_reception_profile_fail_closed_and_no_row_fallback(self):
        profile = {"site": "client.example", "company": "Clinic", "service_units": ["Room A"],
                   "role_bundles": [["Reception", "Cashier"]], "patient_naming_series": "HLC-PAT-.YYYY.-"}
        fake = gateway(clinic_ui_production_role_map={"REC": ["Reception"], "CAS": ["Cashier"]},
                       clinic_ui_production_reception_appointment_read=profile)
        fake.current_session = session_view(roles=("Reception", "Cashier"))
        fake.readable_appointments = ["APT-1"]
        request = fake.frappe.local.request
        request.cookies = {"sid": fake.current_session.sid}
        epoch = session_epoch(SECRET.encode(), fake.site, fake.current_session.sid)
        request.headers = {"X-Clinic-Workspace": "REC", "X-Clinic-Session-Epoch": epoch}
        fake.native_reception_appointment_profile_valid = Mock(return_value=True)
        row = {"patient": "HLC-PAT-2026-00001", "patient_name": "Example", "company": "Clinic",
               "service_unit": "Room A", "appointment_date": "2026-11-22",
               "appointment_time": "09:30:00", "status": "Open", "modified": "2026-11-22T09:00:00"}
        fake.native_reception_appointment = Mock(return_value=row)
        fake.native_appointment_view = Mock(side_effect=AssertionError("legacy fallback"))
        with patch.object(production_enrollment, "verify_production_enrollment", return_value=True):
            for key, value in (("company", "Other"), ("service_unit", "Other"),
                               ("patient", "HLC-PAT-2026-1"), ("patient_name", "")):
                with self.subTest(key=key):
                    fake.native_reception_appointment.return_value = {**row, key: value}
                    self.assertEqual(appointments.synthetic_appointments(fake)["items"], [])
                    with self.assertRaises(Denied):
                        appointments.appointment_detail(fake, "APT-1")
            fake.native_reception_appointment.return_value = row
            fake.native_reception_appointment_profile_valid.return_value = False
            with self.assertRaises(Denied):
                appointments.synthetic_appointments(fake)
            fake.native_reception_appointment_profile_valid.return_value = True
            for headers in ({}, {"X-Clinic-Workspace": "REC", "X-Clinic-Session-Epoch": "stale"}):
                request.headers = headers
                with self.assertRaises(Denied):
                    appointments.synthetic_appointments(fake)

    def test_opted_in_reception_uses_snapshot_without_patient_authority(self):
        profile = {
            "site": "client.example", "company": "Clinic",
            "service_units": ["Room A"], "role_bundles": [["Reception"]],
            "patient_naming_series": "HLC-PAT-.YYYY.-",
        }
        fake = gateway(clinic_ui_production_role_map={"REC": ["Reception"]},
                       clinic_ui_production_reception_appointment_read=profile)
        fake.current_session = session_view(roles=("Reception",))
        fake.readable_appointments = ["APT-1"]
        request = fake.frappe.local.request
        request.cookies = {"sid": fake.current_session.sid}
        request.headers = {
            "X-Clinic-Workspace": "REC",
            "X-Clinic-Session-Epoch": session_epoch(SECRET.encode(), fake.site, fake.current_session.sid),
        }
        fake.native_reception_appointment_profile_valid = Mock(return_value=True)
        fake.native_reception_appointment = Mock(return_value={
            "patient": "HLC-PAT-2026-00001", "patient_name": "Example Patient",
            "company": "Clinic", "service_unit": "Room A",
            "appointment_date": "2026-11-22", "appointment_time": "09:30:00",
            "status": "Open", "modified": "2026-11-22T09:00:00",
        })
        fake.native_patient_can_read = Mock(side_effect=AssertionError("Patient lookup"))
        with patch.object(production_enrollment, "verify_production_enrollment", return_value=True):
            rows = appointments.synthetic_appointments(fake)["items"]
            self.assertEqual(len(rows), 1)
            row = rows[0]
            detail = appointments.appointment_detail(fake, "APT-1")
        self.assertEqual(row, {
            "appointment_id": "APT-1", "appointment_date": "2026-11-22",
            "appointment_time": "09:30:00", "status": "Open",
            "patient_number": "HLC-PAT-2026-00001", "patient_display_name": "Example Patient",
        })
        self.assertEqual(detail, {**row, "modified": "2026-11-22T09:00:00",
                                  "can_reschedule": False, "can_checkin": False,
                                  "can_cancel": False})

    def test_doctor_list_and_detail_project_only_authorized_snapshot(self):
        fake = gateway(clinic_ui_production_role_map={"DOC": ["Doctor"]})
        fake.current_session = session_view(roles=("Doctor",))
        fake.readable_appointments = ["APT-1"]
        row = {"patient": "PAT-1", "appointment_date": "2026-11-22",
               "appointment_time": "09:30:00", "status": "Open",
               "modified": "2026-11-22T09:00:00"}
        fake.native_doctor_appointment = Mock(return_value=row)
        fake.native_appointment_view = Mock(side_effect=AssertionError("second read"))
        fake.native_appointment_detail = Mock(side_effect=AssertionError("second read"))
        with patch.object(production_enrollment, "verify_production_enrollment", return_value=True):
            self.assertEqual(len(appointments.synthetic_appointments(fake)["items"]), 1)
            detail = appointments.appointment_detail(fake, "APT-1")
            self.assertEqual(detail["native_appointment_id"], "APT-1")
            self.assertNotIn("reception_intake_eligible", detail)
            with self.assertRaises(Denied):
                appointments.appointment_detail(fake, "APT-1", "other")
            self.assertEqual(appointments.appointment_detail(fake, "APT-1", "1")["encounter_launch_policy"], "production")
            self.assertEqual(fake.native_doctor_appointment.call_count, 3)
        fake.native_appointment_view.assert_not_called()
        fake.native_appointment_detail.assert_not_called()

    def test_explicit_single_role_headers_and_fresh_role_revocation(self):
        for role, native in (("REC", "Reception"), ("DOC", "Doctor")):
            with self.subTest(role=role):
                fake = gateway(clinic_ui_production_role_map={role: [native]})
                fake.current_session = session_view(roles=(native,))
                fake.readable_appointments = ["APT-1"]
                row = {"patient": "PAT-1", "appointment_date": "2026-11-22",
                       "appointment_time": "09:30:00", "status": "Open",
                       "modified": "2026-11-22T09:00:00"}
                fake.appointment_view_detail = {"APT-1": row}
                fake.appointment_detail_map = {"APT-1": row}
                request = fake.frappe.local.request
                request.cookies = {"sid": fake.current_session.sid}
                request.headers = {
                    "X-Clinic-Workspace": role,
                    "X-Clinic-Session-Epoch": session_epoch(SECRET.encode(), fake.site, fake.current_session.sid),
                }
                with patch.object(production_enrollment, "verify_production_enrollment", return_value=True):
                    self.assertEqual(len(appointments.synthetic_appointments(fake)["items"]), 1)
                    self.assertEqual(appointments.appointment_detail(fake, "APT-1")["native_appointment_id"], "APT-1")
                    fake.fresh_roles = ()
                    fake.readable_appointment_calls.clear()
                    fake.appointment_views.clear()
                    fake.appointment_detail_calls.clear()
                    with self.assertRaises(Denied):
                        appointments.synthetic_appointments(fake)
                    with self.assertRaises(Denied):
                        appointments.appointment_detail(fake, "APT-1")
                    self.assertEqual(fake.readable_appointment_calls, [])
                    self.assertEqual(fake.appointment_views, [])
                    self.assertEqual(fake.appointment_detail_calls, [])

    def test_appointment_discovery_exact_cap_is_complete(self):
        fake = gateway(clinic_ui_production_role_map={"REC": ["Reception"]})
        fake.current_session = session_view(roles=("Reception",))
        fake.readable_appointments = [f"APT-{i}" for i in range(appointments.MAX_NATIVE_APPOINTMENTS)]
        row = {"patient": "PAT-1", "appointment_date": "2026-11-22",
               "appointment_time": "09:30:00", "status": "Open"}
        fake.appointment_view_detail = {name: row for name in fake.readable_appointments}
        with patch.object(production_enrollment, "verify_production_enrollment", return_value=True):
            result = appointments.synthetic_appointments(fake)
        self.assertEqual(len(result["items"]), appointments.MAX_NATIVE_APPOINTMENTS)
        self.assertEqual(fake.readable_appointment_calls, [appointments.MAX_NATIVE_APPOINTMENTS + 1])

    def test_appointment_discovery_cap_plus_one_denies_before_projection(self):
        fake = gateway(clinic_ui_production_role_map={"REC": ["Reception"]})
        fake.current_session = session_view(roles=("Reception",))
        fake.readable_appointments = [f"APT-{i}" for i in range(appointments.MAX_NATIVE_APPOINTMENTS + 1)]
        row = {"patient": "PAT-1", "appointment_date": "2026-11-22",
               "appointment_time": "09:30:00", "status": "Open"}
        fake.appointment_view_detail = {name: row for name in fake.readable_appointments}
        with patch.object(production_enrollment, "verify_production_enrollment", return_value=True):
            with self.assertRaises(Denied):
                appointments.synthetic_appointments(fake)
        self.assertEqual(fake.readable_appointment_calls, [appointments.MAX_NATIVE_APPOINTMENTS + 1])
        self.assertEqual(fake.appointment_views, [])

    def test_reception_cashier_workspace_and_epoch_gate_appointment_reads(self):
        fake = gateway(clinic_ui_production_role_map={"REC": ["Reception"], "CAS": ["Cashier"]})
        fake.current_session = session_view(roles=("Reception", "Cashier"))
        fake.readable_appointments = ["APT-1"]
        row = {"patient": "PAT-1", "appointment_date": "2026-11-22",
               "appointment_time": "09:30:00", "status": "Open",
               "modified": "2026-11-22T09:00:00"}
        fake.appointment_view_detail = {"APT-1": row}
        fake.appointment_detail_map = {"APT-1": row}
        request = fake.frappe.local.request
        request.cookies = {"sid": fake.current_session.sid}
        epoch = session_epoch(SECRET.encode(), fake.site, fake.current_session.sid)
        request.headers = {"X-Clinic-Workspace": "REC", "X-Clinic-Session-Epoch": epoch}
        with patch.object(production_enrollment, "verify_production_enrollment", return_value=True):
            self.assertEqual(len(appointments.synthetic_appointments(fake)["items"]), 1)
            self.assertEqual(appointments.appointment_detail(fake, "APT-1")["native_appointment_id"], "APT-1")
            for workspace, supplied_epoch in (("CAS", epoch), ("REC", "stale")):
                request.headers.update({"X-Clinic-Workspace": workspace, "X-Clinic-Session-Epoch": supplied_epoch})
                with self.subTest(workspace=workspace, epoch=supplied_epoch):
                    with self.assertRaises(Denied):
                        appointments.synthetic_appointments(fake)
                    with self.assertRaises(Denied):
                        appointments.appointment_detail(fake, "APT-1")
            request.headers.update({"X-Clinic-Workspace": "REC", "X-Clinic-Session-Epoch": epoch})
            fake.readable_appointments = []
            self.assertEqual(appointments.synthetic_appointments(fake)["items"], [])
            with self.assertRaises(Denied):
                appointments.appointment_detail(fake, "APT-1")

    def test_doctor_appointment_list_and_detail_exclude_foreign_assignment(self):
        fake = gateway(clinic_ui_production_role_map={"DOC": ["Doctor"]})
        fake.current_session = session_view(roles=("Doctor",))
        fake.readable_appointments = ["APT-1", "APT-2"]
        row = {
            "patient": "PAT-1", "appointment_date": "2026-11-22",
            "appointment_time": "09:30:00", "status": "Open",
            "modified": "2026-11-22T09:00:00",
        }
        fake.appointment_view_detail = {"APT-1": row, "APT-2": row}
        fake.appointment_detail_map = {"APT-1": row, "APT-2": row}
        fake.native_appointment_doctor_practitioner = Mock(return_value="DOC-1")
        fake.native_appointment_assigned_practitioner = lambda name: (
            "DOC-1" if name == "APT-1" else "DOC-2"
        )
        with patch.object(production_enrollment, "verify_production_enrollment", return_value=True):
            result = appointments.synthetic_appointments(fake)
            self.assertEqual(len(result["items"]), 1)
            fake.native_appointment_doctor_practitioner.assert_called_once_with(fake.current_session.user)
            self.assertEqual(appointments.appointment_detail(fake, "APT-1")["native_appointment_id"], "APT-1")

    def test_doctor_appointment_detail_excludes_foreign_assignment(self):
        fake = gateway(clinic_ui_production_role_map={"DOC": ["Doctor"]})
        fake.current_session = session_view(roles=("Doctor",))
        fake.readable_appointments = ["APT-2"]
        fake.appointment_detail_map = {"APT-2": {
            "patient": "PAT-1", "appointment_date": "2026-11-22",
            "appointment_time": "09:30:00", "status": "Open",
            "modified": "2026-11-22T09:00:00",
        }}
        fake.native_appointment_doctor_practitioner = lambda user: "DOC-1"
        fake.native_appointment_assigned_practitioner = lambda name: "DOC-2"
        with patch.object(production_enrollment, "verify_production_enrollment", return_value=True):
            with self.assertRaises(Denied):
                appointments.appointment_detail(fake, "APT-2")

    def test_doctor_mapping_missing_or_assignment_unset_fails_closed(self):
        fake = gateway(clinic_ui_production_role_map={"DOC": ["Doctor"]})
        fake.current_session = session_view(roles=("Doctor",))
        fake.readable_appointments = ["APT-1"]
        row = {
            "patient": "PAT-1", "appointment_date": "2026-11-22",
            "appointment_time": "09:30:00", "status": "Open",
            "modified": "2026-11-22T09:00:00",
        }
        fake.appointment_view_detail = {"APT-1": row}
        fake.appointment_detail_map = {"APT-1": row}
        with patch.object(production_enrollment, "verify_production_enrollment", return_value=True):
            fake.native_appointment_doctor_practitioner = lambda user: None
            with self.assertRaises(Denied):
                appointments.synthetic_appointments(fake)
            with self.assertRaises(Denied):
                appointments.appointment_detail(fake, "APT-1")
            fake.native_appointment_doctor_practitioner = lambda user: "DOC-1"
            fake.native_appointment_assigned_practitioner = lambda name: None
            self.assertEqual(appointments.synthetic_appointments(fake)["items"], [])
            with self.assertRaises(Denied):
                appointments.appointment_detail(fake, "APT-1")

    def test_doctor_reception_active_workspace_controls_assignment_scope(self):
        fake = gateway(clinic_ui_production_role_map={"DOC": ["Doctor"], "REC": ["Reception"]})
        fake.current_session = session_view(roles=("Doctor", "Reception"))
        fake.readable_appointments = ["APT-1"]
        row = {
            "patient": "PAT-1", "appointment_date": "2026-11-22",
            "appointment_time": "09:30:00", "status": "Open",
            "modified": "2026-11-22T09:00:00",
        }
        fake.appointment_view_detail = {"APT-1": row}
        fake.appointment_detail_map = {"APT-1": row}
        fake.native_appointment_assigned_practitioner = lambda name: "DOC-OTHER"
        request = fake.frappe.local.request
        request.cookies = {"sid": fake.current_session.sid}
        request.headers = {
            "X-Clinic-Workspace": "DOC",
            "X-Clinic-Session-Epoch": session_epoch(SECRET.encode(), fake.site, fake.current_session.sid),
        }
        with patch.object(production_enrollment, "verify_production_enrollment", return_value=True):
            self.assertEqual(appointments.synthetic_appointments(fake)["items"], [])
            with self.assertRaises(Denied):
                appointments.appointment_detail(fake, "APT-1")
            request.headers["X-Clinic-Workspace"] = "REC"
            self.assertEqual(len(appointments.synthetic_appointments(fake)["items"]), 1)
            self.assertEqual(appointments.appointment_detail(fake, "APT-1")["native_appointment_id"], "APT-1")

    def test_reception_appointment_detail_only_includes_readable_patient_name(self):
        fake = gateway(clinic_ui_production_role_map={"REC": ["Reception"]})
        fake.current_session = session_view(roles=("Reception",))
        fake.readable_appointments = ["APT-1"]
        fake.appointment_detail_map = {"APT-1": {
            "patient": "PAT-1", "patient_name": "Stale Appointment Name",
            "appointment_date": "2026-11-22", "appointment_time": "09:30:00",
            "status": "Open", "modified": "2026-11-22T09:00:00",
        }}
        with patch.object(production_enrollment, "verify_production_enrollment", return_value=True), \
             patch.object(fake, "native_patient_display_name", return_value="Patient One") as name:
            result = appointments.appointment_detail(fake, "APT-1")
            self.assertEqual(result["patient_display_name"], "Patient One")
            name.assert_called_once_with("PAT-1")
            for value in (None, "", "  ", 123, "x" * 141, "PAT-1"):
                name.return_value = value
                self.assertNotIn("patient_display_name", appointments.appointment_detail(fake, "APT-1"))
            fake._settings["clinic_ui_production_role_map"] = {"DOC": ["Reception"]}
            fake.native_appointment_doctor_practitioner = lambda user: "DOC-1"
            fake.native_appointment_assigned_practitioner = lambda name: "DOC-1"
            name.reset_mock()
            self.assertNotIn("patient_display_name", appointments.appointment_detail(fake, "APT-1"))
            name.assert_not_called()

    def test_production_detail_never_advertises_legacy_raw_checkin(self):
        fake = gateway(clinic_ui_production_checkin_enabled=True,
                       clinic_ui_production_role_map={"REC": ["Reception"]})
        fake.current_session = session_view(roles=("Reception",))
        fake.readable_appointments = ["APT-1"]
        row = {"patient": "PAT-1", "appointment_date": "2026-11-22",
               "appointment_time": "09:30:00", "status": "Open",
               "modified": "2026-11-22T09:00:00"}
        fake.appointment_detail_map = {"APT-1": row}
        with patch.object(production_enrollment, "verify_production_enrollment", return_value=True):
            self.assertIs(appointments.appointment_detail(fake, "APT-1")["native_checkin_enabled"], False)
            fake._settings["clinic_ui_production_checkin_enabled"] = 1
            self.assertIs(appointments.appointment_detail(fake, "APT-1")["native_checkin_enabled"], False)
            fake._settings["clinic_ui_production_checkin_enabled"] = True
            fake._settings["clinic_ui_production_booking_enabled"] = False
            self.assertIs(appointments.appointment_detail(fake, "APT-1")["native_checkin_enabled"], False)
            fake._settings["clinic_ui_production_role_map"] = {"DOC": ["Reception"]}
            self.assertIs(appointments.appointment_detail(fake, "APT-1")["native_checkin_enabled"], False)

    def test_production_booking_only_advertised_for_opted_in_reception_with_safe_probes(self):
        fake = gateway(clinic_ui_production_booking_enabled=True,
                       clinic_ui_production_role_map={"REC": ["Reception"]})
        fake.current_session = session_view(roles=("Reception",))
        with patch.object(production_enrollment, "verify_production_enrollment", return_value=True), \
             patch.object(fake, "native_appointment_boundary_problem", return_value=None), \
             patch.object(fake, "healthcare_appointment_side_effects_unsafe", return_value=False), \
             patch.object(fake, "native_appointment_can_create", return_value=True), \
             patch.object(fake, "native_doctype_can_read", return_value=True):
            enabled = session.bootstrap(fake)["capabilities"]
            fake._settings["clinic_ui_production_booking_enabled"] = False
            disabled = session.bootstrap(fake)["capabilities"]
        self.assertEqual(enabled["write.appointment.book"], "enabled")
        self.assertEqual(disabled["write.appointment.book"], "read_only")
        self.assertEqual({k: v for k, v in enabled.items() if k != "write.appointment.book"},
                         {k: v for k, v in disabled.items() if k != "write.appointment.book"})

    def test_production_booking_fails_closed_on_config_role_and_probe_failures(self):
        cases = (
            ("config", 1), ("config", None), ("role", "NUR"),
            ("boundary", "unknown"), ("effects", None), ("effects", True),
            ("create", False), ("create", None), ("read", False), ("read", None),
            ("create", RuntimeError("probe unavailable")),
        )
        for kind, value in cases:
            with self.subTest(kind=kind, value=value):
                role = value if kind == "role" else "REC"
                fake = gateway(
                    clinic_ui_production_booking_enabled=value if kind == "config" else True,
                    clinic_ui_production_role_map={role: ["Staff"]},
                )
                fake.current_session = session_view(roles=("Staff",))
                results = {"boundary": None, "effects": False, "create": True, "read": True}
                if kind in results:
                    results[kind] = value
                def probe(name):
                    result = results[name]
                    if isinstance(result, Exception):
                        raise result
                    return result
                with patch.object(production_enrollment, "verify_production_enrollment", return_value=True), \
                     patch.object(fake, "native_appointment_boundary_problem", side_effect=lambda: probe("boundary")), \
                     patch.object(fake, "healthcare_appointment_side_effects_unsafe", side_effect=lambda: probe("effects")), \
                     patch.object(fake, "native_appointment_can_create", side_effect=lambda: probe("create")), \
                     patch.object(fake, "native_doctype_can_read", side_effect=lambda *_: probe("read")):
                    self.assertEqual(session.bootstrap(fake)["capabilities"]["write.appointment.book"], "read_only")

    def test_patient_contacts_discovery_is_ordinary_reception_only(self):
        from clinic_ui.endpoints import patient_registration_gate

        rec = gateway(clinic_ui_production_role_map={"REC": ["Nurse"]})
        with patch.object(production_enrollment, "verify_production_enrollment", return_value=True):
            payload = session.bootstrap(rec)
            self.assertIs(payload.get("patientContacts"), True)
            self.assertEqual(payload["capabilities"]["write.patient.register"], "read_only")
            self.assertNotIn("patientContacts", session.bootstrap(gateway()))
            with patch.object(patient_registration_gate, "U1_SITE", rec.site):
                self.assertNotIn("patientContacts", session.bootstrap(rec))

    def test_bootstrap_and_directory_use_enrollment_without_synthetic_settings(self):
        fake = gateway()
        with patch.dict(os.environ, {"CLINIC_UI_PRODUCTION_MARKER_PATH": "/proof/marker"}), \
             patch.object(production_enrollment, "verify_production_enrollment", return_value=True) as verify, \
             patch.object(session, "_patient_write_flags", side_effect=AssertionError("write probe")):
            payload = session.bootstrap(fake)
            listing = directory.synthetic_patients(fake)
        self.assertEqual(set(payload["capabilities"].values()), {"read_only"})
        self.assertEqual(listing["items"][0]["workspace_patient_id"], patient_ref("PAT-1"))
        self.assertEqual(verify.call_args.args[1], os.path.abspath("sites/client.example/private"))

    def test_invalid_enrollment_does_not_fall_back(self):
        fake = gateway()
        with patch.object(production_enrollment, "verify_production_enrollment", return_value=False):
            with self.assertRaises(Denied):
                session.bootstrap(fake)
            with self.assertRaises(Denied):
                directory.synthetic_patients(fake)

    def test_missing_marker_is_denied_by_real_verifier(self):
        fake = gateway()
        with patch.dict(os.environ, {"CLINIC_UI_PRODUCTION_MARKER_PATH": "/nonexistent/clinic-ui-proof"}):
            with self.assertRaises(Denied):
                session.bootstrap(fake)

    def test_production_opt_in_requires_literal_boolean(self):
        fake = gateway(clinic_ui_production_read_enabled=1)
        with self.assertRaises(Denied):
            session.bootstrap(fake)

    def test_invalid_production_intent_does_not_fall_back_to_valid_legacy_site(self):
        fake = FakeGateway(
            site="marley.test",
            settings=settings(clinic_ui_production_read_enabled=1),
            current_session=session_view(),
            csrf_token="csrf-token-value",
        )
        with self.assertRaises(Denied):
            session.bootstrap(fake)
        with self.assertRaises(Denied):
            directory.synthetic_patients(fake)

    def test_wrong_resolved_site_denies_even_if_verifier_would_accept(self):
        fake = gateway()
        fake.frappe.local.site = "other.example"
        with patch.object(production_enrollment, "verify_production_enrollment", return_value=True):
            with self.assertRaises(Denied):
                directory.synthetic_patients(fake)

    def test_directory_omits_denied_native_display_fields(self):
        fake = gateway()
        fake.patient_authority = {}
        with patch.object(production_enrollment, "verify_production_enrollment", return_value=True):
            self.assertEqual(directory.synthetic_patients(fake)["items"], [])

    def test_patient_profile_requires_discovery_and_native_field_read(self):
        fake = gateway()
        fake.patient_view_detail = {"PAT-1": dict(DETAIL)}
        with patch.object(production_enrollment, "verify_production_enrollment", return_value=True):
            self.assertFalse(patients.view(fake, patient_ref("PAT-1"))["editable"])
            with self.assertRaises(Denied):
                patients.view(fake, patient_ref("PAT-2"))
            self.assertNotIn("PAT-2", fake.patient_views)
            fake.readable_patients = ["PAT-1", "PAT-1"]
            with self.assertRaises(Denied):
                patients.view(fake, patient_ref("PAT-1"))
            fake.readable_patients = ["PAT-1"]
            fake.patient_view_detail = {}
            with self.assertRaises(Denied):
                patients.view(fake, patient_ref("PAT-1"))

    def test_receipt_to_profile_reads_literal_patient_through_native_projection(self):
        from clinic_ui.runtime.patient_registration_receipt import read_receipt_reference
        from .test_gateway_adapter import FakeMeta

        fake = gateway()
        fake.readable_patients = ["Patient"]
        meta = FakeMeta()
        fake.frappe.session = SimpleNamespace(user="reception@example.test")
        fake.frappe.get_meta = Mock(return_value=meta)
        fake.frappe.has_permission = Mock(return_value=True)
        fake.native_patient_view = Gateway(fake.frappe).native_patient_view
        generation = {"name": "Patient", "creation": CREATION}
        valid_detail = {"name": "Patient", **DETAIL}
        detail = dict(valid_detail)
        generation_fields = ["name", "creation"]
        detail_fields = ["name", *DETAIL]
        docfields = detail_fields[1:-1]

        def get_value(doctype, filters, fields, **kwargs):
            if filters == "Patient":
                return None
            self.assertEqual((doctype, filters), ("Patient", {"name": "Patient"}))
            self.assertEqual(kwargs, {"as_dict": True, "cache": False, "order_by": None})
            self.assertEqual(fake.patient_read_calls[-1], "Patient")
            if fields == generation_fields:
                return generation
            self.assertEqual(fields, detail_fields)
            fake.frappe.has_permission.assert_called_with(
                "Patient", ptype="read", doc="Patient", user="reception@example.test",
            )
            self.assertEqual(meta.field_calls[-len(docfields):], docfields)
            self.assertGreater(meta.masked_calls, 0)
            return detail

        fake.frappe.db.get_value = Mock(side_effect=get_value)

        def read_receipt():
            return read_receipt_reference(fake, native_patient_id="Patient", saved_creation=CREATION)

        with patch.object(production_enrollment, "verify_production_enrollment", return_value=True):
            ref = read_receipt()
            self.assertEqual(ref, patient_ref("Patient"))
            payload = patients.view(fake, ref)
            self.assertEqual(payload["workspace_patient_id"], ref)
            self.assertEqual(payload["display_name"], DETAIL["patient_name"])
            self.assertNotIn("Patient", payload["workspace_patient_id"])
            self.assertNotIn("name", payload)
            self.assertNotIn("patient_id", payload)
            self.assertIs(payload["editable"], False)
            self.assertEqual(
                [call.args[2] for call in fake.frappe.db.get_value.call_args_list],
                [generation_fields, detail_fields] * 2,
            )
            for row in (
                {"name": "other-native-patient", "creation": CREATION},
                {"name": "Patient", "creation": CREATION.replace(microsecond=0)},
            ):
                with self.subTest(row=row), self.assertRaises(Denied):
                    generation.update(row)
                    patients.view(fake, ref)
            generation.update(name="Patient", creation=CREATION)
            for row in (
                {},
                {"name": "Patient"},
                {**valid_detail, "name": "other-native-patient"},
                {**valid_detail, "patient_name": "  "},
                {**valid_detail, "patient_name": CREATION},
                {**valid_detail, "unexpected": "unprojected"},
            ):
                with self.subTest(row=row):
                    detail.clear()
                    detail.update(row)
                    self.assertIsNone(read_receipt())
                    with self.assertRaises(Denied):
                        patients.view(fake, ref)
            detail.clear()
            detail.update(valid_detail)
            meta.masked = ["sex"]
            fake.frappe.db.get_value.reset_mock()
            self.assertIsNone(read_receipt())
            with self.assertRaises(Denied):
                patients.view(fake, ref)
            self.assertEqual(
                [call.args[2] for call in fake.frappe.db.get_value.call_args_list],
                [generation_fields, generation_fields],
            )

    def test_appointments_discovery_and_detail_are_read_only(self):
        fake = gateway(clinic_ui_production_role_map={"DOC": ["Physician"]})
        fake.current_session = session_view(roles=("Physician",))
        fake.readable_appointments = ["APT-1"]
        row = {"patient": "PAT-1", "appointment_date": "2026-11-22",
               "appointment_time": "09:30:00", "status": "Open"}
        fake.appointment_view_detail = {"APT-1": row}
        fake.appointment_detail_map = {"APT-1": dict(row, modified="2026-11-22T09:00:00")}
        with patch.object(production_enrollment, "verify_production_enrollment", return_value=True):
            listing = appointments.synthetic_appointments(fake)
            detail = appointments.appointment_detail(fake, "APT-1")
            self.assertEqual(len(listing["items"]), 1)
            self.assertEqual(detail["native_appointment_id"], "APT-1")
            self.assertFalse(detail["is_fixture"])
            self.assertIs(detail["native_checkin_enabled"], False)
            self.assertNotIn("native_checkin_enabled", listing["items"][0])
            with self.assertRaises(Denied):
                appointments.appointment_detail(fake, "APT-2")
            self.assertNotIn("APT-2", fake.appointment_detail_calls)
            fake.readable_appointments = ["APT-1", "APT-1"]
            with self.assertRaises(Denied):
                appointments.appointment_detail(fake, "APT-1")
            fake.readable_appointments = ["APT-1"]
            fake.appointment_detail_map = {}
            with self.assertRaises(Denied):
                appointments.appointment_detail(fake, "APT-1")
            fake.appointment_detail_map = {"APT-1": dict(row, modified="2026-11-22T09:00:00")}
            fake.patient_read_authority = set()
            with self.assertRaises(Denied):
                appointments.appointment_detail(fake, "APT-1")
            self.assertEqual(appointments.synthetic_appointments(fake)["items"], [])

    def test_proof_denial_blocks_profile_and_appointments(self):
        fake = gateway(clinic_ui_production_role_map={"DOC": ["Physician"]})
        fake.current_session = session_view(roles=("Physician",))
        with patch.object(production_enrollment, "verify_production_enrollment", return_value=False):
            for call in (
                lambda: patients.view(fake, "PAT-1"),
                lambda: appointments.synthetic_appointments(fake),
                lambda: appointments.appointment_detail(fake, "APT-1"),
            ):
                with self.assertRaises(Denied):
                    call()
        self.assertEqual(fake.patient_views, [])
        self.assertEqual(fake.appointment_views, [])

    def test_production_alias_prefixes_and_unmapped_appointment_role_are_denied(self):
        fake = gateway()
        fake.readable_patients = ["wpa1_invalid"]
        fake.readable_appointments = ["wsa1_invalid"]
        with patch.object(production_enrollment, "verify_production_enrollment", return_value=True):
            with self.assertRaises(Denied):
                patients.view(fake, "wpa1_invalid")
            with self.assertRaises(Denied):
                appointments.synthetic_appointments(fake)
            fake = gateway(clinic_ui_production_role_map={"DOC": ["Physician"]})
            fake.current_session = session_view(roles=("Physician",))
            fake.readable_appointments = ["wsa1_invalid"]
            with self.assertRaises(Denied):
                appointments.appointment_detail(fake, "wsa1_invalid")

    def test_host_marker_presence_requires_explicit_true_opt_in(self):
        for enabled in (None, False):
            for marker in ("", "/invalid"):
                fake = FakeGateway(site="marley.test", settings=settings(
                    clinic_ui_production_read_enabled=enabled
                ), current_session=session_view(), csrf_token="csrf-token-value")
                with patch.dict(os.environ, {"CLINIC_UI_PRODUCTION_MARKER_PATH": marker}):
                    for call in (lambda: session.bootstrap(fake),
                                 lambda: directory.synthetic_patients(fake),
                                 lambda: patients.view(fake, "WS-1"),
                                 lambda: appointments.synthetic_appointments(fake),
                                 lambda: appointments.appointment_detail(fake, "APT-1")):
                        with self.assertRaises(Denied):
                            call()

    def test_directory_failure_denies_but_empty_list_succeeds(self):
        fake = gateway()
        with patch.object(production_enrollment, "verify_production_enrollment", return_value=True):
            fake.readable_patients = None
            with self.assertRaises(Denied):
                directory.synthetic_patients(fake)
            fake.readable_patients = []
            self.assertEqual(directory.synthetic_patients(fake)["items"], [])
            with patch.object(fake, "list_readable_patients", side_effect=RuntimeError("query failed")):
                with self.assertRaises(Denied):
                    directory.synthetic_patients(fake)

    def test_details_use_exact_filtered_query_not_first_page(self):
        fake = gateway(clinic_ui_production_role_map={"DOC": ["Physician"]})
        fake.current_session = session_view(roles=("Physician",))
        fake.readable_patients = [f"P-{n}" for n in range(200)] + ["PAT-1"]
        fake.readable_appointments = [f"A-{n}" for n in range(200)] + ["APT-1"]
        fake.patient_view_detail = {"PAT-1": dict(DETAIL)}
        row = {"patient": "PAT-1", "appointment_date": "2026-11-22",
               "appointment_time": "09:30:00", "status": "Open"}
        fake.appointment_detail_map = {"APT-1": dict(row, modified="2026-11-22T09:00:00")}
        with patch.object(production_enrollment, "verify_production_enrollment", return_value=True):
            self.assertFalse(patients.view(fake, patient_ref("PAT-1"))["editable"])
            self.assertEqual(appointments.appointment_detail(fake, "APT-1")["native_appointment_id"], "APT-1")

    def test_appointment_excludes_patient_denied_by_query_filter(self):
        fake = gateway(clinic_ui_production_role_map={"DOC": ["Physician"]})
        fake.current_session = session_view(roles=("Physician",))
        fake.readable_patients = []
        fake.readable_appointments = ["APT-1"]
        row = {"patient": "PAT-1", "appointment_date": "2026-11-22",
               "appointment_time": "09:30:00", "status": "Open"}
        fake.appointment_view_detail = {"APT-1": row}
        fake.appointment_detail_map = {"APT-1": dict(row, modified="2026-11-22T09:00:00")}
        with patch.object(production_enrollment, "verify_production_enrollment", return_value=True):
            self.assertEqual(appointments.synthetic_appointments(fake)["items"], [])
            with self.assertRaises(Denied):
                appointments.appointment_detail(fake, "APT-1")

    def test_automatic_framework_roles_cannot_be_production_staff_roles(self):
        for role in ("All", " Guest ", "desk user", "Administrator"):
            fake = gateway(clinic_ui_production_role_map={"DOC": [role]})
            fake.current_session = session_view(roles=(role.strip(),))
            with patch.object(production_enrollment, "verify_production_enrollment", return_value=True):
                with self.assertRaises(Denied):
                    session.bootstrap(fake)

    def test_exact_query_malformed_and_failed_results_deny(self):
        fake = gateway()
        fake.patient_view_detail = {"PAT-1": dict(DETAIL)}
        with patch.object(production_enrollment, "verify_production_enrollment", return_value=True):
            for rows in ([{"name": "pat-1"}], [{"name": "PAT-1", "extra": 1}], None):
                fake.frappe.get_list = lambda *args, **kwargs: rows
                with self.assertRaises(Denied):
                    patients.view(fake, patient_ref("PAT-1"))
            fake.frappe.get_list = lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError())
            with self.assertRaises(Denied):
                patients.view(fake, patient_ref("PAT-1"))

    def test_patient_search_uses_bounded_permission_filtered_literal_query(self):
        fake = Gateway()
        calls = []
        fake._frappe = SimpleNamespace(
            get_list=lambda doctype, **kwargs: (
                calls.append((doctype, kwargs)) or [{"name": "PAT-1"}]
            )
        )
        self.assertEqual(
            fake.search_readable_patients(r"a%_b\\c", 21, 40), ["PAT-1"]
        )
        doctype, kwargs = calls[0]
        self.assertEqual(doctype, "Patient")
        self.assertEqual(
            kwargs,
            {
                "filters": {"patient_name": ["like", r"%a\%\_b\\\\c%"]},
                "fields": ["name"],
                "order_by": "name asc",
                "limit_start": 40,
                "limit_page_length": 21,
            },
        )
        self.assertNotIn("ignore_permissions", kwargs)
        self.assertNotIn("ignore_user_permissions", kwargs)

    def test_contact_search_keeps_names_and_only_authorized_literal_terms(self):
        gateway = Gateway()
        calls = []
        gateway._frappe = SimpleNamespace(
            get_list=lambda doctype, **kwargs: calls.append((doctype, kwargs)) or [{"name": "PAT-1"}]
        )
        self.assertEqual(gateway.search_readable_patients(
            "a_%@example.test", 21, 40, contact_fields=("email",)
        ), ["PAT-1"])
        self.assertEqual(calls, [("Patient", {
            "or_filters": [
                ["patient_name", "like", r"%a\_\%@example.test%"],
                ["email", "like", r"%a\_\%@example.test%"],
            ],
            "fields": ["name"], "order_by": "name asc", "limit_start": 40, "limit_page_length": 21,
        })])
        self.assertIsNone(gateway.search_readable_patients("test", 1, 0, contact_fields=("medical_history",)))
        self.assertEqual(len(calls), 1)

    def test_contact_search_matches_formatted_and_compact_phone_digits_in_one_page(self):
        gateway = Gateway()
        calls = []
        gateway._frappe = SimpleNamespace(
            get_list=lambda doctype, **kwargs: calls.append(kwargs["or_filters"]) or []
        )
        self.assertEqual(gateway.search_readable_patients(
            "(02) 123-4567", 20, 0, contact_fields=("phone", "mobile", "email")
        ), [])
        self.assertEqual(len(calls), 1)
        self.assertCountEqual(calls[0], [
            [field, "like", "%(02) 123-4567%"] for field in ("patient_name", "mobile", "phone", "email")
        ] + [[field, "like", "%021234567%"] for field in ("mobile", "phone")])

    def test_patient_search_rejects_bad_bounds_and_bad_query_results(self):
        fake = Gateway()
        calls = []
        fake._frappe = SimpleNamespace(
            get_list=lambda *args, **kwargs: calls.append((args, kwargs)) or [{"name": ""}]
        )
        self.assertIsNone(fake.search_readable_patients("x", 101, 0))
        self.assertIsNone(fake.search_readable_patients("x", 1, 1000))
        self.assertEqual(calls, [])
        self.assertIsNone(fake.search_readable_patients("x", 1, 0))

    def _patient_reference_gateway(self):
        class PermissionDenied(Exception):
            pass

        local = SimpleNamespace(site="client.example", response={"message_log": []})

        def throw(message, exception_type):
            local.response["message_log"].append(message)
            raise exception_type(message)

        fake = Gateway()
        fake._site_config = {
            "clinic_ui_production_patient_ref_key":
                base64.urlsafe_b64encode(REF_KEY).rstrip(b"=").decode("ascii")
        }
        fake._frappe = SimpleNamespace(
            local=local,
            PermissionError=PermissionDenied,
            throw=throw,
        )
        return fake

    def test_optional_patient_reference_denial_does_not_emit_frappe_message(self):
        fake = self._patient_reference_gateway()
        with patch.object(production_read_gateway, "exact_readable", return_value=True), \
             patch.object(fake, "native_patient_can_read", return_value=True), \
             patch.object(fake, "native_patient_view", return_value=None), \
             patch.object(production_read_gateway, "patient_creation", return_value=CREATION), \
             patch("clinic_ui.endpoints.production_read.patient_ref_key", return_value=REF_KEY):
            self.assertIsNone(fake._production_patient_ref_optional("PAT-1"))
        self.assertEqual(fake.frappe.local.response, {"message_log": []})

    def test_optional_patient_reference_propagates_unexpected_adapter_error(self):
        fake = self._patient_reference_gateway()
        with patch.object(production_read_gateway, "exact_readable", return_value=True), \
             patch.object(fake, "native_patient_can_read", return_value=True), \
             patch.object(fake, "native_patient_view", side_effect=RuntimeError("adapter failed")):
            with self.assertRaisesRegex(RuntimeError, "adapter failed"):
                fake._production_patient_ref_optional("PAT-1")
        self.assertEqual(fake.frappe.local.response, {"message_log": []})

    def test_strict_encounter_reference_still_denies_and_success_is_unchanged(self):
        fake = self._patient_reference_gateway()
        with patch.object(production_read_gateway, "exact_readable", return_value=True), \
             patch.object(fake, "native_patient_can_read", return_value=True), \
             patch.object(fake, "native_patient_view", return_value=None):
            with self.assertRaises(fake.frappe.PermissionError):
                fake._production_encounter_patient_ref("PAT-1")
        self.assertEqual(
            fake.frappe.local.response["message_log"], ["Not permitted"]
        )

        fake.frappe.local.response["message_log"].clear()
        with patch.object(production_read_gateway, "exact_readable", return_value=True), \
             patch.object(fake, "native_patient_can_read", return_value=True), \
             patch.object(fake, "native_patient_view", return_value=dict(DETAIL)), \
             patch.object(production_read_gateway, "patient_creation", return_value=CREATION), \
             patch("clinic_ui.endpoints.production_read.patient_ref_key", return_value=REF_KEY):
            reference = fake._production_encounter_patient_ref("PAT-1")
        self.assertEqual(
            reference, production_patient_ref.encode(
                REF_KEY, "client.example", "PAT-1", CREATION
            )
        )
        self.assertEqual(fake.frappe.local.response, {"message_log": []})
