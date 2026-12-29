import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from clinic_ui.core import production_enrollment
from clinic_ui.core.epoch import session_epoch
from clinic_ui.endpoints import appointments, session
from clinic_ui.runtime.frappe_gateway import Gateway
from .fake_gateway import Denied, SECRET, session_view
from .test_production_read_adapter import CREATION, gateway

ROW = {
    "patient": "080-555-0100", "patient_name": "Same Patient",
    "company": "Clinic", "service_unit": "Room A",
    "appointment_date": "2026-11-25", "appointment_time": "09:30",
    "status": "Open", "modified": "2026-11-25 09:00:00",
}

APPOINTMENT_FIELDS = {
    "appointment_for": ("Select", "\nPractitioner\nDepartment\nService Unit"),
    "practitioner": ("Link", "Healthcare Practitioner"),
    "practitioner_name": ("Data", ""),
    "department": ("Link", "Medical Department"),
    "service_unit": ("Link", "Healthcare Service Unit"),
}


class FakeMeta:
    def __init__(self, fields, *, levels=None, masks=None):
        self.fields = {
            name: SimpleNamespace(
                fieldname=name, fieldtype=fieldtype, options=options, permlevel=0,
            )
            for name, (fieldtype, options) in fields.items()
        }
        self.levels = [0] if levels is None else list(levels)
        self.masks = [] if masks is None else [SimpleNamespace(fieldname=name) for name in masks]

    def get_field(self, name):
        return self.fields.get(name)

    def get_permlevel_access(self, permission_type="read", parenttype=None, *, user=None):
        return list(self.levels)

    def get_masked_fields(self, parenttype=None):
        return list(self.masks)


def reception_gateway(
    *,
    roles=("Reception",),
    cached_roles=None,
    role_bundles=None,
    appointment_for="Practitioner",
    appointment_values=None,
    metas=None,
    doc_values=None,
):
    profile = {
        "site": "client.example", "company": "Clinic", "service_units": ["Room A"],
        "role_bundles": role_bundles or [["Reception"], ["Reception", "Clinic Reception Patient Editor"]],
        "patient_identity_mode": "native",
    }
    fake = gateway(
        clinic_ui_production_role_map={"REC": ["Reception"]},
        clinic_ui_production_reception_appointment_read=profile,
    )
    fake.current_session = session_view(roles=roles)
    request = fake.frappe.local.request
    request.cookies = {"sid": fake.current_session.sid}
    request.headers = {
        "X-Clinic-Workspace": "REC",
        "X-Clinic-Session-Epoch": session_epoch(
            SECRET.encode(), fake.site, fake.current_session.sid
        ),
    }
    fake.frappe.session = SimpleNamespace(user=fake.current_session.user)
    cached = list(roles if cached_roles is None else cached_roles)
    fake.frappe.permissions = SimpleNamespace(
        get_roles=lambda actor, *, with_standard: cached if not with_standard else None,
    )
    fake.readable_appointments = ["APT-1"]
    fake.readable_patients = ["PAT-1"]
    fake.patient_authority = {"PAT-1": "Patient One"}
    fake.list_readable_appointments_for_date = Mock(return_value=["APT-1"])
    fake.site_today = Mock(return_value="2026-11-25")
    fake.native_reception_appointment_profile_valid = Mock(return_value=True)
    fake.queue_patient_creation = Mock(return_value=CREATION)
    fake.native_reception_appointment = Mock(return_value=dict(ROW))
    fake.appointment_detail_map = {"APT-1": {
        "patient": "PAT-1", "appointment_date": "2026-11-25",
        "appointment_time": "09:30", "status": "Open",
        "modified": "2026-11-25 09:00:00",
    }}

    fake._text_value = Gateway._text_value
    fake._time_value = Gateway._time_value
    meta_map = {
        "Patient Appointment": FakeMeta(APPOINTMENT_FIELDS),
        "Medical Department": FakeMeta({"department": ("Data", "")}),
        "Healthcare Service Unit": FakeMeta(
            {"healthcare_service_unit_name": ("Data", "")}
        ),
    }
    if metas:
        meta_map.update(metas)
    fake.metas = meta_map
    fake.frappe.get_meta = lambda doctype: meta_map.get(doctype)

    appointment_doc = SimpleNamespace(
        name="APT-1", modified=ROW["modified"], patient=ROW["patient"],
        patient_name=ROW["patient_name"], company="Clinic", service_unit="Room A",
        appointment_date="2026-11-25", appointment_time="09:30", status="Open",
        appointment_for=appointment_for,
        practitioner="PR-1", practitioner_name="Dr One",
        department="MED-1",
    )
    for key, value in (appointment_values or {}).items():
        setattr(appointment_doc, key, value)
    docs = {
        ("Patient Appointment", "APT-1"): appointment_doc,
        ("Medical Department", "MED-1"): SimpleNamespace(name="MED-1", department="Cardiology"),
        ("Healthcare Service Unit", "Room A"): SimpleNamespace(
            name="Room A", healthcare_service_unit_name="Front Room"
        ),
    }
    for key, value in (doc_values or {}).items():
        docs[key] = value
    fake.docs = docs

    def get_doc(doctype, name, **kwargs):
        try:
            return docs[(doctype, name)]
        except KeyError:
            raise AssertionError(f"unexpected document read: {doctype} {name}")

    fake.frappe.get_doc = Mock(side_effect=get_doc)
    fake.frappe.has_permission = Mock(return_value=True)
    return fake


def patch_enrollment():
    return patch.object(production_enrollment, "verify_production_enrollment", return_value=True)


class ReceptionAppointmentChangesTests(unittest.TestCase):
    def test_editor_bundle_preserves_intake_and_scope(self):
        for roles in (("Reception",), ("Reception", "Clinic Reception Patient Editor")):
            with self.subTest(roles=roles):
                fake = reception_gateway(roles=roles)
                with patch_enrollment():
                    queue = appointments.synthetic_appointments(
                        fake, projection="reception_queue"
                    )
                    detail = appointments.appointment_detail(fake, "APT-1")
                    caps = session.bootstrap(fake, "REC")["capabilities"]
                self.assertEqual(queue, {
                    "projection": "reception_queue",
                    "clinic_date": "2026-11-25",
                    "items": [{
                        "appointment_id": "APT-1",
                        "appointment_date": "2026-11-25",
                        "appointment_time": "09:30",
                        "status": "Open",
                        "patient_number": None,
                        "patient_display_name": "Same Patient",
                    }],
                })
                self.assertEqual(detail, {
                    "appointment_id": "APT-1",
                    "appointment_date": "2026-11-25",
                    "appointment_time": "09:30",
                    "status": "Open",
                    "patient_number": None,
                    "patient_display_name": "Same Patient",
                    "modified": "2026-11-25 09:00:00",
                    "can_reschedule": True,
                    "can_checkin": False,
                    "can_cancel": True,
                    "reception_intake_eligible": True,
                    "appointment_for": "Practitioner",
                    "practitioner": {"id": "PR-1", "label": "Dr One"},
                    "department": {"id": "MED-1", "label": "Cardiology"},
                    "service_unit": {"id": "Room A", "label": "Front Room"},
                    "site_today": "2026-11-25",
                })
                self.assertEqual(caps["write.appointment.reschedule"], "enabled")
                self.assertEqual(caps["write.appointment.cancel"], "enabled")

        # An extra unrelated role is not an exact profile bundle and gets no
        # reception action fields or capabilities.
        fake = reception_gateway(roles=("Reception", "Cashier"))
        with patch_enrollment():
            detail = appointments.appointment_detail(fake, "APT-1")
            caps = session.bootstrap(fake, "REC")["capabilities"]
        self.assertIs(detail["can_reschedule"], False)
        self.assertIs(detail["can_checkin"], False)
        self.assertNotIn("can_cancel", detail)
        self.assertNotIn("appointment_for", detail)
        self.assertNotIn("reception_intake_eligible", detail)
        self.assertEqual(caps["write.appointment.reschedule"], "read_only")
        self.assertEqual(caps["write.appointment.cancel"], "read_only")

        # An implicit workspace request is denied for the limited detail path.
        fake = reception_gateway()
        del fake.frappe.local.request.headers["X-Clinic-Workspace"]
        del fake.frappe.local.request.headers["X-Clinic-Session-Epoch"]
        with patch_enrollment(), self.assertRaises(Denied):
            appointments.appointment_detail(fake, "APT-1")

        # Mismatched company or unit does not gain actions.
        for change in ({"company": "Other"}, {"service_unit": "Other"}):
            with self.subTest(change=change):
                fake = reception_gateway()
                fake.native_reception_appointment.return_value = {**ROW, **change}
                with patch_enrollment(), self.assertRaises(Denied):
                    appointments.appointment_detail(fake, "APT-1")

        # Revoked Write leaves the detail readable with metadata, but disables
        # both actions and capabilities.
        fake = reception_gateway()
        fake.appointment_can_write = False
        with patch_enrollment():
            detail = appointments.appointment_detail(fake, "APT-1")
            caps = session.bootstrap(fake, "REC")["capabilities"]
        self.assertEqual(detail["practitioner"], {"id": "PR-1", "label": "Dr One"})
        self.assertIs(detail["can_reschedule"], False)
        self.assertIs(detail["can_cancel"], False)
        self.assertIs(detail["can_checkin"], False)
        self.assertIs(detail["reception_intake_eligible"], True)
        self.assertEqual(caps["write.appointment.reschedule"], "read_only")
        self.assertEqual(caps["write.appointment.cancel"], "read_only")

        # A cached role that is no longer in fresh natively stored roles must
        # not authorize a change, while the detail remains readable.
        fake = reception_gateway(
            roles=("Reception",),
            cached_roles=("Reception", "Clinic Reception Patient Editor"),
        )
        with patch_enrollment():
            detail = appointments.appointment_detail(fake, "APT-1")
            caps = session.bootstrap(fake, "REC")["capabilities"]
        self.assertIs(detail["can_reschedule"], False)
        self.assertIs(detail["can_cancel"], False)
        self.assertIs(detail["can_checkin"], False)
        self.assertIs(detail["reception_intake_eligible"], True)
        self.assertEqual(detail["patient_display_name"], "Same Patient")
        for key in ("appointment_for", "practitioner", "department", "service_unit", "site_today"):
            self.assertNotIn(key, detail)
        fake.frappe.get_doc.assert_not_called()
        self.assertEqual(caps["write.appointment.reschedule"], "read_only")
        self.assertEqual(caps["write.appointment.cancel"], "read_only")

    def test_implicit_single_role_bootstrap_does_not_advertise_actions(self):
        fake = reception_gateway()
        request = fake.frappe.local.request
        del request.headers["X-Clinic-Workspace"]
        del request.headers["X-Clinic-Session-Epoch"]
        with patch_enrollment():
            implicit = session.bootstrap(fake)["capabilities"]
            explicit = session.bootstrap(fake, "REC")["capabilities"]
        self.assertEqual(implicit["write.appointment.reschedule"], "read_only")
        self.assertEqual(implicit["write.appointment.cancel"], "read_only")
        self.assertEqual(explicit["write.appointment.reschedule"], "enabled")
        self.assertEqual(explicit["write.appointment.cancel"], "enabled")

    def test_action_metadata_falls_back_read_only_when_appointment_metadata_unavailable(self):
        cases = (
            ("missing-meta", {"Patient Appointment": None}),
            ("missing-field", {"Patient Appointment": FakeMeta({
                "appointment_for": ("Select", "\nPractitioner\nDepartment\nService Unit"),
            })}),
            ("masked-field", {"Patient Appointment": FakeMeta(
                APPOINTMENT_FIELDS, masks=["appointment_for"]
            )}),
            ("denied-level", {"Patient Appointment": FakeMeta(
                APPOINTMENT_FIELDS, levels=[]
            )}),
        )
        for name, metas in cases:
            with self.subTest(case=name):
                fake = reception_gateway(metas=metas)
                with patch_enrollment():
                    detail = appointments.appointment_detail(fake, "APT-1")
                    caps = session.bootstrap(fake)["capabilities"]
                self.assertIs(detail["can_reschedule"], False)
                self.assertIs(detail["can_cancel"], False)
                self.assertIs(detail["can_checkin"], False)
                self.assertNotIn("appointment_for", detail)
                self.assertNotIn("practitioner", detail)
                self.assertNotIn("department", detail)
                self.assertNotIn("service_unit", detail)
                self.assertNotIn("site_today", detail)
                self.assertEqual(caps["write.appointment.reschedule"], "read_only")
                self.assertEqual(caps["write.appointment.cancel"], "read_only")

    def test_action_metadata_uses_readable_selected_links_only(self):
        fake = reception_gateway(
            appointment_for="Department",
            appointment_values={
                "practitioner": None, "practitioner_name": None,
                "department": "MED-1",
            },
        )
        fake.doctype_reads = {"Medical Department": False}
        with patch_enrollment():
            detail = appointments.appointment_detail(fake, "APT-1")
        self.assertEqual(detail["appointment_for"], "Department")
        self.assertNotIn("practitioner", detail)
        self.assertNotIn("department", detail)
        self.assertEqual(detail["service_unit"], {"id": "Room A", "label": "Front Room"})
        self.assertEqual(detail["site_today"], "2026-11-25")
        self.assertIs(detail["can_reschedule"], True)
        self.assertIs(detail["can_cancel"], True)

        fake = reception_gateway(
            appointment_for="Service Unit",
            appointment_values={
                "practitioner": None, "practitioner_name": None,
                "department": None,
            },
            metas={
                "Healthcare Service Unit": FakeMeta(
                    {"healthcare_service_unit_name": ("Data", "")},
                    masks=["healthcare_service_unit_name"],
                )
            },
        )
        with patch_enrollment():
            detail = appointments.appointment_detail(fake, "APT-1")
        self.assertEqual(detail["service_unit"], {"id": "Room A", "label": "Room A"})
        self.assertIs(detail["can_reschedule"], True)
        self.assertIs(detail["can_cancel"], True)

    def test_action_metadata_requires_concrete_row_snapshot_fields(self):
        fields = (
            "company", "service_unit", "patient", "status",
            "appointment_date", "appointment_time", "modified",
        )
        for field in fields:
            with self.subTest(missing=field):
                fake = reception_gateway()
                delattr(fake.docs[("Patient Appointment", "APT-1")], field)
                with patch_enrollment():
                    detail = appointments.appointment_detail(fake, "APT-1")
                self.assertIs(detail["can_reschedule"], False)
                self.assertIs(detail["can_cancel"], False)
                self.assertNotIn("appointment_for", detail)
                self.assertNotIn("site_today", detail)
        for field, value in (
            ("company", "Other"), ("service_unit", "Other"), ("patient", "OTHER"),
            ("status", "Closed"), ("appointment_date", "2026-11-26"),
            ("appointment_time", "10:00"), ("modified", "2026-11-25 10:00:00"),
        ):
            with self.subTest(mismatch=field):
                fake = reception_gateway()
                setattr(fake.docs[("Patient Appointment", "APT-1")], field, value)
                with patch_enrollment():
                    detail = appointments.appointment_detail(fake, "APT-1")
                self.assertIs(detail["can_reschedule"], False)
                self.assertIs(detail["can_cancel"], False)
                self.assertNotIn("appointment_for", detail)
                self.assertNotIn("site_today", detail)

    def test_closed_status_is_read_only_but_metadata_remains(self):
        for status in ("Closed", "Cancelled", "No Show", "Checked Out"):
            with self.subTest(status=status):
                fake = reception_gateway()
                fake.native_reception_appointment.return_value = {**ROW, "status": status}
                fake.docs[("Patient Appointment", "APT-1")].status = status
                with patch_enrollment():
                    detail = appointments.appointment_detail(fake, "APT-1")
                self.assertIs(detail["can_reschedule"], False)
                self.assertIs(detail["can_cancel"], False)
                self.assertEqual(detail["practitioner"], {"id": "PR-1", "label": "Dr One"})

    def test_checked_in_status_remains_actionable(self):
        fake = reception_gateway()
        fake.native_reception_appointment.return_value = {**ROW, "status": "Checked In"}
        fake.docs[("Patient Appointment", "APT-1")].status = "Checked In"
        with patch_enrollment():
            detail = appointments.appointment_detail(fake, "APT-1")
        self.assertIs(detail["can_reschedule"], True)
        self.assertIs(detail["can_cancel"], True)
        self.assertIs(detail["can_checkin"], False)
