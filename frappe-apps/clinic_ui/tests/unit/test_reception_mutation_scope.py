import unittest
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from clinic_ui.endpoints import appointments, lab_reports, production_read


class ReceptionMutationScopeTests(unittest.TestCase):
    def setUp(self):
        locked = SimpleNamespace(name="A", patient="HLC-PAT-2026-00001", company="Clinic",
                                 service_unit="Room", appointment_date="2026-11-25",
                                 patient_name="Example", appointment_time="09:30", status="Open",
                                 check_permission=lambda action: None)
        self.locked = locked
        self.gateway = SimpleNamespace(site_today=lambda: "2026-11-25", _text_value=lambda v: v,
                                       _time_value=lambda v: v, _queue_fields_readable=lambda fields: True,
                                       frappe=SimpleNamespace(get_doc=lambda *a, **kw: locked,
                                                              has_permission=lambda *a, **kw: True,
                                                              session=SimpleNamespace(user="rec"),
                                                              db=SimpleNamespace(
                                                                  get_value=lambda doctype, *a, **kw: (
                                                                      1 if doctype == "User" else
                                                                      {"name": "Room", "company": "Clinic",
                                                                       "is_group": 0, "allow_appointments": 1}),
                                                                   get_values=lambda *a, **kw: [("Receptionist",)])))
        self.gateway.deny = lambda: (_ for _ in ()).throw(PermissionError())
        self.production = (SimpleNamespace(as_role_map=lambda: {"REC": ("Receptionist",)}),
                           SimpleNamespace(user="rec"), "REC", ("Receptionist",))
        self.profile = {"company": "Clinic", "service_units": ["Room"]}

    def require(self, *, production=None, profile=True, row=None):
        if production is None:
            production = self.production
        if row is None:
            row = {"appointment_id": "A", "appointment_date": "2026-11-25",
                   "patient_number": "HLC-PAT-2026-00001"}
        with patch.object(production_read, "authorize_if_selected", return_value=production), \
             patch.object(appointments, "_reception_profile", return_value=self.profile if profile else None), \
             patch.object(appointments, "_production_appointment", return_value=row):
            appointments.require_reception_mutation_scope(self.gateway, "A")

    def test_qualified_queue_row_allowed(self):
        self.require()

    def test_bad_date_missing_row_or_unmapped_role_denied(self):
        for profile, row in ((True, {}), (True, {"appointment_id": "A", "appointment_date": "2026-11-24"}),
                             (False, {"appointment_id": "A", "appointment_date": "2026-11-25"})):
            with self.subTest(profile=profile, row=row), self.assertRaises(PermissionError):
                self.require(profile=profile, row=row)

    def test_lab_calls_scope_before_insert_and_preserves_native_permission(self):
        appointment = SimpleNamespace(name="A", patient="P", check_permission=lambda action: None)
        gateway = SimpleNamespace()
        with patch.object(lab_reports, "_appointment", return_value=appointment), \
             patch.object(appointments, "require_reception_mutation_scope", side_effect=PermissionError), \
             self.assertRaises(PermissionError):
            lab_reports.upload(gateway, "A", "x.pdf", b"%PDF-1")

    def test_real_queue_row_predicate_rejects_company_unit_and_date(self):
        row = {"patient": "HLC-PAT-2026-00001", "patient_name": "Example",
               "company": "Clinic", "service_unit": "Room", "appointment_date": "2026-11-25",
               "appointment_time": "09:30", "status": "Open"}
        self.gateway.native_reception_appointment = lambda *a, **kw: row.copy()
        with patch.object(production_read, "authorize_if_selected", return_value=self.production), \
             patch.object(appointments, "_reception_profile", return_value=self.profile):
            appointments.require_reception_mutation_scope(self.gateway, "A")
            for field, value in (("company", "Other"), ("service_unit", "Other"),
                                 ("appointment_date", "2026-11-24")):
                original = getattr(self.locked, field)
                setattr(self.locked, field, value)
                with self.subTest(field=field), self.assertRaises(PermissionError):
                    appointments.require_reception_mutation_scope(self.gateway, "A")
                setattr(self.locked, field, original)

    def test_changed_locked_row_never_uses_stale_projection_for_scope(self):
        row = {"patient": "HLC-PAT-2026-00001", "patient_name": "Example",
               "company": "Clinic", "service_unit": "Room", "appointment_date": "2026-11-25",
               "appointment_time": "09:30", "status": "Open"}
        locked = SimpleNamespace(name="A", patient=row["patient"], company="Clinic",
                                 service_unit="Room", appointment_date="2026-11-25",
                                 patient_name="Example", appointment_time="09:30", status="Open")
        self.gateway.frappe.get_doc = lambda *a, **kw: locked
        self.gateway.native_reception_appointment = lambda *a, **kw: row.copy()
        with patch.object(production_read, "authorize_if_selected", return_value=self.production), \
             patch.object(appointments, "_reception_profile", return_value=self.profile):
            appointments.require_reception_mutation_scope(self.gateway, "A")
            for field, value in (("company", "Other"), ("service_unit", "Other"),
                                 ("appointment_date", "2026-11-24")):
                original = getattr(locked, field)
                setattr(locked, field, value)
                with self.subTest(field=field), self.assertRaises(PermissionError):
                    appointments.require_reception_mutation_scope(self.gateway, "A")
                setattr(locked, field, original)
            with self.assertRaises(PermissionError):
                appointments.require_reception_mutation_scope(
                    self.gateway, "A", authorized_patient="HLC-PAT-2026-00002"
                )

    def test_lab_patient_permission_rechecked_on_locked_patient(self):
        def get_doc(doctype, name, **kwargs):
            self.assertTrue(kwargs.get("for_update"))
            if doctype == "Patient":
                return SimpleNamespace(name=name, check_permission=lambda action: self.gateway.deny())
            return self.locked
        self.gateway.frappe.get_doc = get_doc
        with patch.object(production_read, "authorize_if_selected", return_value=self.production), \
             patch.object(appointments, "_reception_profile", return_value=self.profile), \
             self.assertRaises(PermissionError):
            appointments.require_reception_mutation_scope(
                self.gateway, "A", authorized_patient=self.locked.patient
            )

    def test_lab_write_permission_rechecked_on_locked_appointment(self):
        self.locked.check_permission = lambda action: self.gateway.deny()
        self.gateway.frappe.get_doc = lambda doctype, name, **kw: (
            self.locked if doctype == "Patient Appointment"
            else SimpleNamespace(name=name, check_permission=lambda action: None)
        )
        with patch.object(production_read, "authorize_if_selected", return_value=self.production), \
             patch.object(appointments, "_reception_profile", return_value=self.profile), \
             self.assertRaises(PermissionError):
            appointments.require_reception_mutation_scope(
                self.gateway, "A", authorized_patient=self.locked.patient
            )

    def test_lab_locks_user_roles_appointment_patient_then_unit(self):
        events = []
        patient = SimpleNamespace(name=self.locked.patient,
                                  check_permission=lambda action: events.append(("patient_permission", action)))
        def get_doc(doctype, name, **kwargs):
            self.assertTrue(kwargs.get("for_update"))
            events.append((doctype, name))
            return self.locked if doctype == "Patient Appointment" else patient
        def get_value(doctype, name, *args, **kwargs):
            self.assertTrue(kwargs.get("for_update"))
            events.append((doctype, name))
            if doctype == "User":
                return 1
            return {"name": "Room", "company": "Clinic", "is_group": 0, "allow_appointments": 1}
        def get_values(*args, **kwargs):
            events.append((args, kwargs))
            return [("Receptionist",)]
        self.gateway.frappe.get_doc = get_doc
        self.gateway.frappe.db.get_value = get_value
        self.gateway.frappe.db.get_values = get_values
        with patch.object(production_read, "authorize_if_selected", return_value=self.production), \
             patch.object(appointments, "_reception_profile", return_value=self.profile):
            appointments.require_reception_mutation_scope(
                self.gateway, "A", authorized_patient=self.locked.patient
            )
        self.assertEqual(events, [
            ("User", "rec"),
            (("Has Role", {"parent": "rec", "parenttype": "User"}, "role"),
             {"order_by": "name asc", "for_update": True, "cache": False}),
            ("Patient Appointment", "A"),
            ("Patient", self.locked.patient), ("patient_permission", "read"),
            ("Healthcare Service Unit", "Room"),
        ])

    def test_doc_and_legacy_do_not_apply_rec_scope(self):
        doc = (SimpleNamespace(as_role_map=lambda: {"DOC": ("Receptionist",)}),
               SimpleNamespace(user="rec"), "DOC", ("Receptionist",))
        for production in (None, doc):
            with self.subTest(production=production), \
                 patch.object(production_read, "authorize_if_selected", return_value=production), \
                 patch.object(appointments, "_reception_profile", side_effect=AssertionError):
                appointments.require_reception_mutation_scope(self.gateway, "A")

    def test_non_rec_lab_rejects_revoked_locked_role_or_failed_role_read(self):
        production = (SimpleNamespace(as_role_map=lambda: {"DOC": ("Doctor",)}),
                      SimpleNamespace(user="rec"), "DOC", ("Doctor",))
        for result in ([("Receptionist",)], [("Doctor", "extra")], RuntimeError("role read failed")):
            get_values = Mock(side_effect=[result])
            self.gateway.frappe.db = SimpleNamespace(get_value=lambda *a, **kw: 1, get_values=get_values)
            with self.subTest(result=result):
                with patch.object(production_read, "authorize_if_selected", return_value=production), \
                     self.assertRaises(PermissionError):
                    appointments.require_reception_mutation_scope(self.gateway, "A")
                get_values.assert_called_once_with(
                    "Has Role", {"parent": "rec", "parenttype": "User"}, "role",
                    order_by="name asc", for_update=True, cache=False,
                )

    def test_non_rec_role_locks_user_and_roles_and_rejects_disabled(self):
        production = (SimpleNamespace(as_role_map=lambda: {"DOC": ("Doctor",)}),
                      SimpleNamespace(user="rec"), "DOC", ("Doctor",))
        calls = []
        self.gateway.frappe.db.get_value = lambda *a, **kw: calls.append(("user", kw)) or 1
        self.gateway.frappe.db.get_values = lambda *a, **kw: calls.append(("roles", kw)) or [("Doctor",)]
        with patch.object(production_read, "authorize_if_selected", return_value=production):
            appointments.require_reception_mutation_scope(self.gateway, "A")
            self.assertEqual([call[0] for call in calls], ["user", "roles"])
            self.assertTrue(calls[0][1]["for_update"])
            self.assertTrue(calls[1][1]["for_update"])
            self.gateway.frappe.db.get_value = lambda *a, **kw: 0
            with self.assertRaises(PermissionError):
                appointments.require_reception_mutation_scope(self.gateway, "A")
            self.assertEqual(len(calls), 2)

    def test_rec_scope_rechecks_current_selected_unit_under_lock(self):
        for unit in ({"name": "Room", "company": "Other", "is_group": 0, "allow_appointments": 1},
                     {"name": "Room", "company": "Clinic", "is_group": 0, "allow_appointments": 0}):
            calls = []
            def get_value(doctype, name, *a, **kw):
                calls.append((doctype, name, kw))
                return 1 if doctype == "User" else unit
            self.gateway.frappe.db.get_value = get_value
            with self.subTest(unit=unit), \
                 patch.object(production_read, "authorize_if_selected", return_value=self.production), \
                 patch.object(appointments, "_reception_profile", return_value=self.profile), \
                 self.assertRaises(PermissionError):
                appointments.require_reception_mutation_scope(self.gateway, "A")
            self.assertEqual([(name, kw["for_update"]) for doctype, name, kw in calls
                              if doctype == "Healthcare Service Unit"], [("Room", True)])

    def test_intake_uses_locked_row_and_refuses_changed_selected_role(self):
        self.gateway.frappe.get_doc = lambda *a, **kw: self.fail("unexpected second appointment read")
        with patch.object(production_read, "authorize_if_selected", return_value=self.production), \
             patch.object(appointments, "_reception_profile", return_value=self.profile):
            self.assertEqual(appointments.require_reception_mutation_scope(
                self.gateway, "A", locked=self.locked, require_rec=True
            ), ("2026-11-25", "Clinic"))
        for production in (None, (None, None, "DOC", ("Doctor",))):
            with self.subTest(production=production), \
                 patch.object(production_read, "authorize_if_selected", return_value=production), \
                 self.assertRaises(PermissionError):
                appointments.require_reception_mutation_scope(
                    self.gateway, "A", locked=self.locked, require_rec=True
                )

    def test_mixed_roles_rec_selection_cannot_escape_scope(self):
        from clinic_ui.core import production_enrollment
        from .fake_gateway import Denied
        from .test_production_read_adapter import ProductionReadTests
        fake = ProductionReadTests().queue_gateway(True)
        fake.fresh_roles = ("Reception", "Doctor")
        fake.frappe.get_doc = lambda *a, **kw: self.locked
        fake.frappe.has_permission = lambda *a, **kw: True
        fake.frappe.session = SimpleNamespace(user=fake.current_session.user)
        fake.frappe.db.get_value = lambda doctype, *a, **kw: (
            1 if doctype == "User" else
            {"name": "Room", "company": "Clinic", "is_group": 0, "allow_appointments": 1})
        fake.frappe.db.get_values = lambda *a, **kw: [("Reception",), ("Doctor",)]
        fake._text_value = lambda value: value
        fake._time_value = lambda value: value
        fake._queue_fields_readable = lambda fields: True
        self.locked.company = "Other"
        with patch.object(production_enrollment, "verify_production_enrollment", return_value=True), \
             patch.object(appointments, "_reception_profile", return_value=self.profile):
            with self.assertRaises(Denied):
                appointments.require_reception_mutation_scope(fake, "A")
            fake.frappe.local.request.headers["X-Clinic-Workspace"] = "DOC"
            appointments.require_reception_mutation_scope(fake, "A")
            fake.frappe.local.request.headers["X-Clinic-Session-Epoch"] = "stale"
            with self.assertRaises(Denied):
                appointments.require_reception_mutation_scope(fake, "A")

    def test_worker_rechecks_locked_scope_and_exact_role_bundle(self):
        from clinic_ui.runtime import production_site
        profile = {"site": "site.test", "company": "Clinic", "service_units": ["Room"],
                   "role_bundles": [["Receptionist"]], "patient_naming_series": "HLC-PAT-.YYYY.-"}
        settings = {"clinic_ui_production_read_enabled": True,
                    "clinic_ui_production_role_map": {"REC": ["Receptionist"], "DOC": ["Doctor"]},
                    "clinic_ui_production_reception_appointment_read": profile}
        self.gateway.setting = settings.get
        self.gateway.site = "site.test"
        self.gateway.frappe.local = SimpleNamespace(site="site.test")
        self.gateway.frappe.conf = settings
        self.gateway.fresh_user_roles = lambda user: ("Receptionist",)
        db = self.gateway.frappe.db = Mock(spec=["get_values", "get_value"])
        db.get_values.return_value = [("Receptionist",)]
        db.get_value.return_value = {"name": "Room", "company": "Clinic",
                                     "is_group": 0, "allow_appointments": 1}
        self.gateway.native_reception_appointment_profile_valid = lambda p: True
        scope = SimpleNamespace(clinic_date="2026-11-25", company="Clinic")
        with patch.object(production_site, "enrolled", return_value=True):
            appointments.require_reception_worker_scope(self.gateway, self.locked, scope)
            role_read = call.get_values(
                "Has Role", {"parent": "rec", "parenttype": "User"}, "role",
                order_by="name asc", for_update=True, cache=False,
            )
            self.assertEqual(db.mock_calls, [
                role_read,
                call.get_value("Healthcare Service Unit", "Room",
                               ["name", "company", "is_group", "allow_appointments"],
                               as_dict=True, for_update=True),
            ])
            db.get_value.return_value["allow_appointments"] = 0
            with self.assertRaises(PermissionError):
                appointments.require_reception_worker_scope(self.gateway, self.locked, scope)
            db.get_value.return_value["allow_appointments"] = 1
            for field, value in (("company", "Other"), ("service_unit", "Other"),
                                 ("appointment_date", "2026-11-24")):
                original = getattr(self.locked, field)
                setattr(self.locked, field, value)
                with self.subTest(field=field), self.assertRaises(PermissionError):
                    appointments.require_reception_worker_scope(self.gateway, self.locked, scope)
                setattr(self.locked, field, original)
            for result in ([("Doctor",)], [("Receptionist",), ("Doctor",)],
                           [("Receptionist", "extra")], RuntimeError("role read failed")):
                db.reset_mock()
                db.get_values.side_effect = [result]
                with self.subTest(result=result):
                    with self.assertRaises(PermissionError):
                        appointments.require_reception_worker_scope(self.gateway, self.locked, scope)
                    self.assertEqual(db.mock_calls, [role_read])
            db.get_values.side_effect = None
            db.get_values.return_value = [("Receptionist",), ("Doctor",)]
            profile["role_bundles"].append(["Receptionist", "Doctor"])
            appointments.require_reception_worker_scope(self.gateway, self.locked, scope)
            settings["clinic_ui_production_role_map"] = {
                "REC": ["Healthcare Administrator"], "CAS": ["Accounts User"]}
            profile["role_bundles"].append(["Healthcare Administrator", "Accounts User"])
            db.get_values.return_value = [
                ("Healthcare Administrator",), ("Accounts User",)]
            appointments.require_reception_worker_scope(self.gateway, self.locked, scope)


if __name__ == "__main__":
    unittest.main()
